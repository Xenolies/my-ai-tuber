"""直播编排层。

把"输入源（弹幕或 ASR）→ LLM → Filter → VTS 表情 → TTS → 音频输出"
这条流水线串起来，作为一个长跑后台任务。FastAPI lifespan 持有单例，
通过 /live/start /live/stop 显式控制。

设计要点：
  - 单 worker 线程串行处理，避免 LLM/TTS 互踩或叠音
  - 输入来自插件 set_callback 注入的回调（弹幕/ASR 都是主动推送源）
  - 短期记忆：滑动窗口 history_turns 轮（默认 6），防止上下文膨胀
  - 长期记忆：由 memory 插件提供；写入走后台线程不阻塞主路径；
    召回采用异步缓存（每轮结束后刷新），主路径 _build_messages 零延迟读
  - 口型同步走虚拟声卡（VB-CABLE）方案：后端只播音频，VTS 自己用
    "麦克风口型同步"驱动嘴巴，因此本文件不直接推 MouthOpenY 参数
  - 自言自语**独立生命周期**：自带 _mono_running 状态机，可单独 start/stop。
    不再随 live.start/stop 一起启停——避免"必须先连弹幕才能让她说话"的耦合。
"""
from __future__ import annotations

import itertools
import logging
import random
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, Future
from queue import Empty, PriorityQueue
from typing import Any, Literal

from .message import Message
from .permission import Role
from .plugin_manager import PluginManager

logger = logging.getLogger(__name__)

# 匹配用户显式要求记忆的指令（记住 / 记下 / 别忘了 等）
_MEMORY_CMD_RE = re.compile(
    r"记(?:住|一下|下来|着|好了|牢|得|了)"
    r"|别忘了|不要忘|帮我记|帮忙记|给[你我]记"
    r"|记到.*记忆|存到.*记忆|写进.*记忆"
)

# 输入源类型：语音识别（ASR）或直播弹幕
Source = Literal["asr", "danmaku"]

# worker 退出哨兵：用极小的优先级元组确保 shutdown 总能立即出队
_SHUTDOWN = object()
_SHUTDOWN_PRIORITY = (-1, -1)
# 历史轮次默认值（一轮 = 一对 user/assistant，所以 deque 实际容量是 *2）
_DEFAULT_HISTORY_TURNS = 6

# 激进 TTS 切句：逗号即 flush 边界，最大缓冲 20 字强制切分
_SENT_SPLIT_AGGRESSIVE = re.compile(r"(?<=[。！？!?\.\n，,；;：:])\s*")
_AGGRESSIVE_END_RE = re.compile(r"[。！？!?\.，,；;：:]$")
_AGGRESSIVE_MAX_CHARS = 20


def _split_sentences_aggressive(text: str, max_chars: int = _AGGRESSIVE_MAX_CHARS) -> list[str]:
    """低延迟切句：逗号也是 flush 边界，超 max_chars 强制切分。"""
    if not text:
        return []
    out: list[str] = []
    for part in _SENT_SPLIT_AGGRESSIVE.split(text):
        part = part.strip()
        if not part:
            continue
        if len(part) <= max_chars:
            out.append(part)
            continue
        for i in range(0, len(part), max_chars):
            chunk = part[i:i + max_chars].strip()
            if chunk:
                out.append(chunk)
    return out


def _pop_complete_sentences(text: str, max_chars: int = _AGGRESSIVE_MAX_CHARS) -> tuple[list[str], str]:
    """低延迟句子提取：逗号即 flush 边界，返回 (完整句列表, 剩余片段)。"""
    if not text or not text.strip():
        return [], ""
    sents = _split_sentences_aggressive(text, max_chars=max_chars)
    if not sents:
        return [], ""
    if _AGGRESSIVE_END_RE.search(text.rstrip()):
        return sents, ""
    if len(sents) == 1:
        return (sents, "") if len(sents[0]) >= max_chars else ([], sents[0])
    return (sents, "") if len(sents[-1]) >= max_chars else (sents[:-1], sents[-1])


def _first_of(pm: PluginManager, kind: str) -> str | None:
    """薄包装：兼容旧调用点，统一委托给 PluginManager.first_of_kind。"""
    return pm.first_of_kind(kind)


class LiveSession:
    """直播编排层（单例）。

    输入源选择规则：
      - 显式传 source 时按显式（找不到对应插件则抛 RuntimeError）
      - 否则：若 ASR 插件覆写了 ``start``（即支持主动监听），用 ASR；
        否则用弹幕

    流水线（串行处理，避免 LLM/TTS 互踩）：
      input → LLM(.chat) → Filter → VTS 表情 → TTS → sounddevice 播放
    """

    def __init__(
        self,
        pm: PluginManager,
        system_prompt: str = "",
        motion_config: dict | None = None,
        audio_output_device: str | int | None = None,
        monologue_enabled: bool = False,
        monologue_idle_seconds: float = 30.0,
        monologue_jitter_seconds: float = 10.0,
        monologue_history_size: int = 3,
        history_turns: int = _DEFAULT_HISTORY_TURNS,
        memory_enabled: bool = False,
        memory_top_k: int = 5,
        memory_threshold: float = 0.6,
        memory_max_chars: int = 600,
        memory_refresh_on_turn: bool = True,
        memory_auto_pick_enabled: bool = False,
    ) -> None:
        self._pm = pm
        # 延迟导入避免循环依赖（live_session → motion_generator → core）
        from ..plugins.vts.motion_generator import MotionGenerator as MG
        vts_name = _first_of(pm, "vts")
        vtube_cfg_path = ""
        if vts_name:
            vts_plugin = pm.get(vts_name)
            vtube_cfg_path = getattr(vts_plugin, "vtube_config_path", "") or ""
        motion_cfg = motion_config or {}
        self._motion_gen = MG(
            pm,
            motion_api_base=motion_cfg.get("api_base", "https://api.deepseek.com"),
            motion_api_key=motion_cfg.get("api_key", ""),
            motion_model=motion_cfg.get("model", "deepseek-v4-pro"),
            motion_timeout=float(motion_cfg.get("timeout", 10)),
            vtube_config_path=vtube_cfg_path,
        )
        self._system_prompt = system_prompt
        # sounddevice 设备选择：字符串子串匹配 / 索引 / None=系统默认
        # 纯数字字符串归一化为 int：sounddevice 对 str 按设备名子串匹配，对 int 按索引；
        # admin 表单/手填常见 "21" 这种形式，统一在入口转一次避免误匹配。
        if isinstance(audio_output_device, str) and audio_output_device.strip().lstrip("-").isdigit():
            audio_output_device = int(audio_output_device.strip())
        self._audio_output_device = audio_output_device
        # 设备多匹配降级列表：当字符串名匹配到多个设备时，按优先级排序的候选索引
        # （例如 CABLE Input 同时有 DirectSound/MME/WASAPI 三份），
        # 当前首选不可用时自动降级试下一个
        self._audio_device_candidates: list[int] = []

        # 输入排队：弹幕高峰时不丢消息（除非超过 maxsize）。
        # 用 PriorityQueue 让 admin/guard 插队到普通观众前面；同优先级按入队序号
        # FIFO（_seq 保证 PriorityQueue 在 priority 相同时不会去比较 item 本身——
        # item 是 dict，dict 不可比较，会抛 TypeError）。
        self._queue: PriorityQueue = PriorityQueue(maxsize=200)
        self._seq = itertools.count()
        self._worker: threading.Thread | None = None
        self._running = threading.Event()
        # start/stop 互斥；与 _running 配合避免重复启停
        self._lock = threading.Lock()
        # 播放期间禁止重入（sounddevice.play 不抢断也不混音）
        self._play_lock = threading.Lock()

        self._source: Source | None = None
        # 短期记忆：滑动窗口，容量 = 轮次 * 2（user + assistant），由配置决定
        self._history_turns = max(0, int(history_turns))
        self._history: deque[dict] = deque(maxlen=self._history_turns * 2)
        # 给 /live/status 展示最近输入（管理后台调试用）
        self._recent_inputs: deque[dict] = deque(maxlen=50)
        self._last_reply: dict | None = None

        # 长期记忆配置 + 召回缓存
        self._memory_enabled = bool(memory_enabled)
        self._memory_top_k = int(memory_top_k)
        self._memory_threshold = float(memory_threshold)
        self._memory_max_chars = int(memory_max_chars)
        self._memory_refresh_on_turn = bool(memory_refresh_on_turn)
        self._memory_auto_pick_enabled = bool(memory_auto_pick_enabled)
        # 缓存读多写少：用 RLock 即可；写线程独占快照替换
        self._memory_cache: list[dict] = []
        self._memory_cache_lock = threading.RLock()
        # 同时只允许一个召回任务在跑，避免高频对话时堆任务
        self._memory_refresh_inflight = threading.Lock()

        # 自言自语触发器
        self._mono_enabled = bool(monologue_enabled)
        self._mono_idle = float(monologue_idle_seconds)
        self._mono_jitter = float(monologue_jitter_seconds)
        self._mono_history_size = int(monologue_history_size)
        self._last_activity_ts = time.monotonic()
        self._mono_thread: threading.Thread | None = None
        self._next_idle_threshold = self._mono_idle
        # monologue 独立生命周期：与 _running（输入源生命周期）解耦
        self._mono_running = threading.Event()
        self._mono_lock = threading.Lock()
        # 输入忙碌标志：输入源有未处理输入或正在处理时置位，monologue 据此暂停触发。
        # _enqueue set，worker 在 Empty 分支（队列彻底排空）clear，stop() 兜底 clear。
        self._mono_paused = threading.Event()

    # ---- 状态查询 ----

    def status(self) -> dict[str, Any]:
        """供 /live/status 返回，被管理后台轮询。

        ``monologue_running`` 与 ``running`` 是两个独立状态——前者反映自言自语
        后台线程是否在跑，后者反映输入源（弹幕/ASR）是否在跑。两者可任意组合。
        """
        return {
            "running": self._running.is_set(),
            "source": self._source,
            "queue_size": self._queue.qsize(),
            "asr_available": self._asr_supports_push(),
            "danmaku_available": _first_of(self._pm, "danmaku") is not None,
            "monologue_running": self._mono_running.is_set(),
            "monologue_available": _first_of(self._pm, "monologue") is not None,
            "recent_inputs": list(self._recent_inputs)[-10:],
            "last_reply": self._last_reply,
        }

    def _asr_supports_push(self) -> bool:
        """检测 ASR 插件是否覆写了 start 方法（即能主动监听麦克风）。

        BaseASR 的 ``start`` 默认抛 NotImplementedError，仅 WhisperASR
        这类实现会真正覆写。这样 LiveSession 不用关心具体 ASR 是哪个。
        """
        name = _first_of(self._pm, "asr")
        if name is None:
            return False
        plugin = self._pm.get(name)
        from src.plugins.asr.base import BaseASR
        return type(plugin).start is not BaseASR.start

    def _decide_source(self, requested: Source | None) -> Source:
        """根据显式请求与插件能力决定输入源。"""
        if requested == "asr":
            if not self._asr_supports_push():
                raise RuntimeError("ASR 插件未实现 set_callback，无法作为主动输入源")
            return "asr"
        if requested == "danmaku":
            if _first_of(self._pm, "danmaku") is None:
                raise RuntimeError("未注册 danmaku 插件")
            return "danmaku"
        # 自动模式：ASR 可用则优先
        if self._asr_supports_push():
            return "asr"
        if _first_of(self._pm, "danmaku") is not None:
            return "danmaku"
        raise RuntimeError("既无可用 ASR 推送源也无 danmaku 插件")

    # ---- 生命周期 ----

    def start(self, source: Source | None = None) -> dict[str, Any]:
        """启动直播会话：拉起 worker 线程并连上输入源插件。

        注意：本方法**只负责输入源**（弹幕/ASR）。自言自语有自己的
        ``start_monologue`` / ``stop_monologue``，两者生命周期独立。
        """
        with self._lock:
            if self._running.is_set():
                return self.status()
            chosen = self._decide_source(source)
            self._source = chosen
            self._running.set()

            self._worker = threading.Thread(
                target=self._worker_main, name="live-session", daemon=True
            )
            self._worker.start()

            # idle 计时器同时被输入源消息与 monologue 共用，启动时重置一次
            self._last_activity_ts = time.monotonic()

            # 注入回调 + 启动输入源；弹幕 start 可能抛（房间号错、网络问题），
            # 失败时回滚 _running，避免 status 谎报 running=True
            if chosen == "danmaku":
                plugin = self._pm.get(_first_of(self._pm, "danmaku"))
                plugin.set_callback(self._on_danmaku_event)
                try:
                    plugin.start()
                except Exception:
                    self._running.clear()
                    plugin.set_callback(None)
                    raise
            else:
                plugin = self._pm.get(_first_of(self._pm, "asr"))
                plugin.set_callback(self._on_asr_text)
                plugin.start()
            return self.status()

    def stop(self) -> dict[str, Any]:
        """停止输入源 + worker 线程。

        **不**停 monologue——monologue 由 ``stop_monologue`` 单独管理。
        即使 stop() 后 monologue 仍可能在跑，反之亦然。
        """
        with self._lock:
            if not self._running.is_set():
                return self.status()
            self._running.clear()

            # 停输入源并清回调（防止异常残留导致重复触发）
            if self._source is not None:
                self._stop_input_source(self._source)

            # 哨兵唤醒 worker（即使队列为空也能立刻退出）。
            # 用 _SHUTDOWN_PRIORITY 让哨兵排到所有正常项前面，避免还在排队的
            # 普通用户输入推迟了 worker 退出。
            try:
                self._queue.put((_SHUTDOWN_PRIORITY, _SHUTDOWN))
            except Exception as e:
                logger.warning("投递 SHUTDOWN 哨兵失败: %s", e)
            if self._worker is not None:
                try:
                    self._worker.join(timeout=10)
                except Exception as e:
                    logger.warning("worker join 失败: %s", e)
            self._worker = None
            self._source = None
            self._mono_paused.clear()
            return self.status()

    # ---- 自言自语：独立生命周期 ----

    def start_monologue(
        self,
        idle_seconds: float | None = None,
        jitter_seconds: float | None = None,
        history_size: int | None = None,
    ) -> dict[str, Any]:
        """启动独立的自言自语后台线程。

        参数全部可选——不传则用构造期传入的默认值。已在运行时直接返回。
        monologue 插件未注册时抛 RuntimeError。

        与 ``start`` 的关系：完全独立。可以只 start_monologue 不 start，
        或反之，或都开。idle 计时器在两种输入（输入源消息 + 触发后自身）
        间共用一个 ``_last_activity_ts``，因此即便输入源没开，自言自语
        每次触发后也会重置自己的下一次计时。
        """
        with self._mono_lock:
            if self._mono_running.is_set():
                return self.status()
            if _first_of(self._pm, "monologue") is None:
                raise RuntimeError("未注册 monologue 插件")
            if idle_seconds is not None:
                self._mono_idle = float(idle_seconds)
            if jitter_seconds is not None:
                self._mono_jitter = float(jitter_seconds)
            if history_size is not None:
                self._mono_history_size = int(history_size)
            self._mono_enabled = True
            self._mono_running.set()
            self._last_activity_ts = time.monotonic()
            self._next_idle_threshold = self._roll_idle_threshold()
            self._mono_thread = threading.Thread(
                target=self._monologue_loop, name="live-monologue", daemon=True
            )
            self._mono_thread.start()
            logger.info("[live] 自言自语已启用 idle=%.0fs ±%.0f",
                        self._mono_idle, self._mono_jitter)
            return self.status()

    def stop_monologue(self) -> dict[str, Any]:
        """停止自言自语后台线程；不影响输入源 worker。"""
        with self._mono_lock:
            if not self._mono_running.is_set():
                return self.status()
            self._mono_running.clear()
            if self._mono_thread is not None:
                try:
                    self._mono_thread.join(timeout=5)
                except Exception as e:
                    logger.warning("monologue 线程 join 失败: %s", e)
                self._mono_thread = None
            self._mono_enabled = False
            logger.info("[live] 自言自语已停止")
            return self.status()

    def _stop_input_source(self, source: Source) -> None:
        """停止指定输入源插件（danmaku / asr），并清掉回调。

        任何异常都吞掉并日志化——stop 必须能把状态机推进到"已停"，否则
        ``_worker`` 句柄清不掉，下一次 start 会拒绝。
        """
        name = _first_of(self._pm, source)
        if name is None:
            return
        plugin = self._pm.get(name)
        try:
            plugin.stop()
        except Exception as e:
            logger.warning("停止 %s 插件失败: %s", source, e)
        finally:
            try:
                plugin.set_callback(None)
            except Exception as e:
                logger.warning("清除 %s 回调失败: %s", source, e)

    # ---- 输入回调（由插件后台线程调用） ----

    def _on_danmaku_event(self, event: dict) -> None:
        # role 由 danmaku 插件在源头打好（admin/guard/sc/user）；缺省按 user。
        item = {
            "source": "danmaku",
            "user": event.get("user", ""),
            "text": event.get("text", ""),
            "role": event.get("role") or Role.USER.name.lower(),
            "uid": event.get("uid", 0),
        }
        self._enqueue(item)

    def _on_asr_text(self, text: str) -> None:
        if not text:
            return
        # ASR = 主播自己，永远 admin（插队 + 命令权限）
        self._enqueue({
            "source": "asr",
            "user": "主播",
            "text": text,
            "role": Role.ADMIN.name.lower(),
        })

    def _enqueue(self, item: dict) -> None:
        """投入处理队列；队列满则丢最新一条并打日志（不阻塞推送线程）。

        优先级元组：``(role_value, seq)``。role_value 来自 ``Role`` 枚举的整数值
        （admin=0 最先出队）；seq 单调递增，保证同优先级按 FIFO，并避免
        PriorityQueue 在 priority 撞车时尝试比较 dict（会 TypeError）。
        """
        if not item.get("text"):
            return
        self._recent_inputs.append(item)
        try:
            role = Role[item.get("role", "user").upper()]
        except KeyError:
            role = Role.USER
        priority = (int(role), next(self._seq))
        try:
            self._queue.put_nowait((priority, item))
            self._mono_paused.set()
        except Exception:
            logger.warning("live session 队列已满，丢弃: %s", item)

    def inject_text(self, text: str, user: str = "管理员") -> None:
        """管理后台手动注入文本，以 admin 身份走完整流水线。

        与 ASR 输入等价，但来源标记为 ``admin_inject``，方便日志区分。
        若 worker 线程在跑（live session 已启动），走队列；
        否则直接起一个临时线程跑 _process_one，不必等 start。
        """
        if not text or not text.strip():
            return
        item = {
            "source": "admin_inject",
            "user": user,
            "text": text.strip(),
            "role": Role.ADMIN.name.lower(),
        }
        self._recent_inputs.append(item)
        if self._running.is_set():
            # worker 在跑，走正常队列
            self._enqueue(item)
        else:
            # worker 没跑，起临时线程直接处理
            t = threading.Thread(
                target=self._inject_worker, args=(item,),
                name="live-inject", daemon=True,
            )
            t.start()

    def _inject_worker(self, item: dict) -> None:
        """临时线程：处理单条注入文本（worker 未运行时使用）。"""
        try:
            self._process_one(item)
        except Exception as e:
            logger.exception("[inject] 处理注入文本失败: %s", e)

    # ---- worker 线程 ----

    def _worker_main(self) -> None:
        """单线程消费循环；异常不让线程退出（保证直播长跑）。"""
        while True:
            try:
                # 1s 超时让 stop 信号有机会被检查到
                _priority, item = self._queue.get(timeout=1.0)
            except Empty:
                # 队列彻底排空：解除 monologue 暂停
                self._mono_paused.clear()
                if not self._running.is_set():
                    return
                continue
            if item is _SHUTDOWN:
                self._mono_paused.clear()
                return
            try:
                self._process_one(item)
            except Exception as e:
                logger.exception("处理输入失败: %s", e)

    def _process_one(self, item: dict) -> None:
        """单条输入的完整流水线（流式 LLM + 低延迟 TTS）。

        流水线阶段：
          1) 长期记忆召回（sync）
          2) LLM 流式生成 + 逗号级 TTS 并行合成
          3) Filter 情绪标签 + VTS 动作（与 TTS 等待并行）
          4) 音频顺序播放
          5) 长期记忆写入（后台线程）
        """
        # admin 命令拦截
        text = (item.get("text") or "").strip()
        role_name = item.get("role") or Role.USER.name.lower()
        if text.startswith("/") and role_name == Role.ADMIN.name.lower():
            self._handle_admin_command(text, item)
            return

        pm = self._pm
        prompt = self._render_prompt(item)
        t0 = time.perf_counter()
        logger.info(
            "[live] 处理输入 source=%s user=%s uid=%s role=%s text=%.40s...",
            item.get("source"), item.get("user"), item.get("uid"),
            role_name, item.get("text"),
        )

        llm_name = _first_of(pm, "llm")
        if llm_name is None:
            return

        # 0) 长期记忆：在 LLM 调用前同步召回
        if self._memory_enabled:
            self._refresh_memory_cache(prompt)

        # 1) LLM 流式生成 + 逗号级 TTS 并行合成
        messages = self._build_messages(prompt)
        tts_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="live-tts")
        motion_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="live-motion")
        tts_futures: list[Future] = []
        text_buf: list[str] = [""]  # 可变容器，on_delta 写入

        def _submit_tts(sent: str) -> None:
            fut = tts_executor.submit(self._synthesize, sent)
            tts_futures.append(fut)

        def on_delta(delta: str) -> None:
            text_buf[0] += delta
            complete, remaining = _pop_complete_sentences(text_buf[0])
            text_buf[0] = remaining
            for sent in complete:
                _submit_tts(sent)

        logger.info("[live] LLM 流式开始 name=%s", llm_name)
        reply_msg = pm.dispatch(Message(
            type="llm.chat.stream",
            payload=prompt,
            source="live",
            target=llm_name,
            meta={"on_delta": on_delta, "kwargs": {"messages": messages}},
        ))
        reply = (reply_msg.payload or "").strip()
        if not reply:
            tts_executor.shutdown(wait=False)
            motion_executor.shutdown(wait=False)
            return

        # 合成缓冲区剩余文本
        if text_buf[0].strip():
            _submit_tts(text_buf[0].strip())

        # 2) Filter 剥离情绪标签
        clean_text = reply
        marks: list[dict] = []
        filter_name = _first_of(pm, "filter")
        if filter_name:
            f_out = pm.dispatch(Message(
                type="filter.process",
                payload=reply,
                source="live",
                target=filter_name,
            )).payload or {}
            clean_text = f_out.get("clean_text", reply)
            marks = f_out.get("marks", [])

        # 3) 更新历史与状态快照
        self._history.append({"role": "user", "content": prompt})
        self._history.append({"role": "assistant", "content": reply})
        self._last_reply = {
            "input": item,
            "raw": reply,
            "clean_text": clean_text,
            "emotions": marks,
        }

        # 4) VTS 动作 与 TTS 等待 并行（各自独立线程池，互不阻塞）
        logger.info("[live] VTS 动作触发 (与 TTS 等待并行)")
        motion_fut = motion_executor.submit(
            self._trigger_vts_motion,
            text=clean_text,
            context=f"用户: {prompt}\n回复: {clean_text}",
            marks=marks,
        )

        # 收集所有 TTS 音频（按提交顺序）
        audio_chunks: list[bytes] = []
        for fut in tts_futures:
            try:
                audio = fut.result()
                if audio:
                    audio_chunks.append(audio)
            except Exception as e:
                logger.warning("[live] TTS future 失败: %s", e)

        # 等 VTS motion 完成
        try:
            motion_fut.result()
        except Exception as e:
            logger.warning("[live] VTS motion future 失败: %s", e)

        tts_executor.shutdown(wait=False)
        motion_executor.shutdown(wait=False)

        # 5) 播放音频（合并所有 chunk 后一次播放，保证 ASR mute 连贯）
        logger.info(
            "[live] TTS 完成 chunks=%d bytes=%d",
            len(audio_chunks), sum(len(c) for c in audio_chunks),
        )
        merged = b"".join(audio_chunks) if audio_chunks else None
        self._play_audio(merged)

        # 重置 idle 计时
        self._last_activity_ts = time.monotonic()
        self._next_idle_threshold = self._roll_idle_threshold()

        # 6) 长期记忆：写入（后台线程）
        self._emit_memory_store_turn(item, prompt, clean_text)
        if self._is_explicit_memory_cmd(prompt):
            self._emit_memory_store_manual(
                content=f"用户要求记住: {prompt}\n回复: {clean_text}",
                user=item.get("user") or "",
            )
            logger.info("[live] 检测到显式记忆指令，已写入 manual 记录")
        if self._memory_auto_pick_enabled:
            self._emit_memory_auto_pick(prompt, clean_text)

        elapsed = time.perf_counter() - t0
        logger.info(
            "[live] 一条处理完成 user=%s total=%.2fs reply=%d chars",
            item.get("user"), elapsed, len(reply),
        )

    # ---- admin 命令分发 ----

    def _handle_admin_command(self, text: str, item: dict) -> None:
        """处理 admin 发送的 ``/xxx [arg]`` 命令。

        当前只是占位框架：识别命令名 + 参数，分派到 ``_cmd_*`` 方法。
        要加新命令就实现一个 ``_cmd_<name>(self, args: str, item: dict) -> None``
        方法即可，无需改主流程。已内置示例：
          - ``/skip``：跳过本条输入（其实命令本身就被跳过了，仅留作示例）
          - ``/clear_history``：清空 LLM 历史窗口

        不识别的命令打 warn 日志后忽略；不会喂给 LLM。
        """
        # 拆 "/cmd rest..."；命令名标准化成小写
        parts = text[1:].split(None, 1)
        cmd_name = parts[0].lower() if parts else ""
        args = parts[1] if len(parts) > 1 else ""
        logger.info("[live] admin 命令 cmd=%s args=%r from=%s",
                    cmd_name, args, item.get("user"))

        handler = getattr(self, f"_cmd_{cmd_name}", None)
        if handler is None:
            logger.warning("[live] 未识别的 admin 命令: /%s", cmd_name)
            return
        try:
            handler(args, item)
        except Exception as e:
            logger.exception("[live] 命令 /%s 执行失败: %s", cmd_name, e)

    # 内置命令示例：清空历史。再加命令只需要新增 _cmd_<name> 方法。
    def _cmd_clear_history(self, args: str, item: dict) -> None:
        self._history.clear()
        logger.info("[live] 历史已清空")

    def _cmd_skip(self, args: str, item: dict) -> None:
        # 本条已经在 _process_one 入口被识别为命令并跳过，这里只是把名字注册上
        logger.info("[live] /skip 收到（本条不会进 LLM）")

    def _cmd_remember(self, args: str, item: dict) -> None:
        """``/remember <内容>``：admin 手动写入一条长期记忆。

        admin 校验已在 _process_one 入口完成（role==admin 才进 admin 命令分支）。
        """
        content = (args or "").strip()
        if not content:
            logger.warning("[live] /remember 缺少内容，已忽略")
            return
        self._emit_memory_store_manual(content, item.get("user") or "admin")
        logger.info("[live] /remember 已投递 %d 字 from=%s",
                    len(content), item.get("user"))

    def _cmd_forget_all(self, args: str, item: dict) -> None:
        """``/forget_all``：清空长期记忆。慎用。"""
        memory_name = _first_of(self._pm, "memory")
        if memory_name is None:
            logger.warning("[live] /forget_all 无 memory 插件")
            return
        try:
            out = self._pm.dispatch(Message(
                type="memory.clear",
                payload={},
                source="live",
                target=memory_name,
            ))
            deleted = (out.payload or {}).get("deleted", 0)
            logger.info("[live] /forget_all 已删除 %d 条", deleted)
        except Exception as e:
            logger.warning("[live] /forget_all 失败: %s", e)

    # ---- 长期记忆 hooks ----

    @staticmethod
    def _is_explicit_memory_cmd(text: str) -> bool:
        """检测用户是否明确要求记忆（如"记住 X""别忘了 Y"）。"""
        return bool(_MEMORY_CMD_RE.search(text))

    def _memory_plugin_name(self) -> str | None:
        if not self._memory_enabled:
            return None
        return _first_of(self._pm, "memory")

    def _emit_memory_store_turn(self, item: dict, prompt: str, reply: str) -> None:
        """后台线程把一轮对话写入长期记忆（kind=turn）。"""
        name = self._memory_plugin_name()
        if name is None:
            return
        payload = {
            "content": f"用户: {prompt}\n回复: {reply}",
            "kind": "turn",
            "meta": {
                "user": item.get("user") or "",
                "user_text": prompt,
                "assistant_text": reply,
            },
        }
        threading.Thread(
            target=self._dispatch_memory_store, args=(name, payload),
            name="memory-store-turn", daemon=True,
        ).start()

    def _emit_memory_store_manual(self, content: str, user: str) -> None:
        name = self._memory_plugin_name()
        if name is None:
            return
        payload = {
            "content": content,
            "kind": "manual",
            "meta": {"user": user},
        }
        threading.Thread(
            target=self._dispatch_memory_store, args=(name, payload),
            name="memory-store-manual", daemon=True,
        ).start()

    def _emit_memory_auto_pick(self, prompt: str, reply: str) -> None:
        """触发 LLM 后处理判断；判断本身在 memory 插件内（用其 summarizer）。

        这里偷一个懒：直接把"判断 + 总结"打包进 content 让 memory 插件自己用
        summarizer.judge_and_summarize 决定要不要存。为避免 memory base 协议
        膨胀，复用 kind=auto_pick 让 MilvusMemory 内部识别。
        """
        name = self._memory_plugin_name()
        if name is None:
            return
        payload = {
            "content": f"用户: {prompt}\n回复: {reply}",
            "kind": "auto_pick",
            "meta": {
                "user_text": prompt,
                "assistant_text": reply,
            },
        }
        threading.Thread(
            target=self._dispatch_memory_store, args=(name, payload),
            name="memory-store-auto", daemon=True,
        ).start()

    def _dispatch_memory_store(self, target: str, payload: dict) -> None:
        try:
            self._pm.dispatch(Message(
                type="memory.store",
                payload=payload,
                source="live",
                target=target,
            ))
        except Exception as e:
            logger.warning("[live] memory.store 失败 kind=%s: %s",
                           payload.get("kind"), e)

    def _refresh_memory_cache_async(self, query: str) -> None:
        """非阻塞投递一次召回任务；同时只允许一个在跑，避免堆积。"""
        if not self._memory_enabled or not query:
            return
        if not self._memory_refresh_inflight.acquire(blocking=False):
            return
        threading.Thread(
            target=self._refresh_memory_cache_worker, args=(query,),
            name="memory-recall", daemon=True,
        ).start()

    def _refresh_memory_cache_worker(self, query: str) -> None:
        try:
            self._refresh_memory_cache(query)
        finally:
            try:
                self._memory_refresh_inflight.release()
            except Exception:
                pass

    def _refresh_memory_cache(self, query: str) -> None:
        name = self._memory_plugin_name()
        if name is None:
            return
        try:
            out = self._pm.dispatch(Message(
                type="memory.recall",
                payload={
                    "query": query,
                    "top_k": self._memory_top_k,
                    "threshold": self._memory_threshold,
                },
                source="live",
                target=name,
            ))
        except Exception as e:
            logger.warning("[live] memory.recall 失败: %s", e)
            return
        hits = out.payload or []
        with self._memory_cache_lock:
            self._memory_cache = list(hits)
        logger.info("[live] memory 召回缓存已刷新 hits=%d query=%r",
                    len(hits), query[:40])

    def _render_prompt(self, item: dict) -> str:
        """把输入项渲染成喂给 LLM 的用户消息。

        弹幕加 [弹幕] 前缀和昵称，让模型知道这是观众发言（人设可据此区分对待）；
        ASR 是主播说话，直接传原文。

        身份标记：admin/舰长 弹幕的前缀里多带一个角色标签，让 LLM 在回应时
        意识到对方身份；普通用户不打标，避免 prompt 噪声。ASR 永远是主播本人，
        无需身份标记。
        """
        if item["source"] == "danmaku":
            user = item.get("user") or "观众"
            role_name = item.get("role") or Role.USER.name.lower()
            try:
                role = Role[role_name.upper()]
            except KeyError:
                role = Role.USER
            _ROLE_LABELS = {Role.ADMIN: "管理员", Role.GUARD: "舰长", Role.SC: "SC"}
            tag = f"[弹幕·{_ROLE_LABELS.get(role, role.name)}]" if role != Role.USER else "[弹幕]"
            return f"{tag} {user}: {item['text']}"
        return item["text"]

    def _build_messages(self, prompt: str) -> list[dict]:
        """拼装 OpenAI 风格 messages：system + [长期记忆] + 历史 + 本轮 user。

        长期记忆段落（如果有）以"system"角色插在原 system_prompt 之后、历史之前；
        这样模型能把它当背景知识看待，不会与历史对话内容混淆。
        """
        msgs: list[dict] = []
        if self._system_prompt:
            msgs.append({"role": "system", "content": self._system_prompt})
        memory_block = self._render_memory_block()
        if memory_block:
            msgs.append({"role": "system", "content": memory_block})
        msgs.extend(self._history)
        msgs.append({"role": "user", "content": prompt})
        return msgs

    def _render_memory_block(self) -> str:
        """把召回缓存渲染成一段 system 文本；超长截断保护。"""
        if not self._memory_enabled:
            return ""
        with self._memory_cache_lock:
            snapshot = list(self._memory_cache)
        if not snapshot:
            return ""
        lines = ["以下是与当前对话可能相关的长期记忆，仅供参考："]
        used = len(lines[0])
        for h in snapshot:
            content = (h.get("content") or "").strip()
            if not content:
                continue
            piece = f"- {content}"
            if used + len(piece) + 1 > self._memory_max_chars:
                break
            lines.append(piece)
            used += len(piece) + 1
        if len(lines) <= 1:
            return ""
        return "\n".join(lines)

    def _trigger_vts_motion(
        self,
        text: str = "",
        context: str = "",
        marks: list[dict] | None = None,
    ) -> None:
        """触发 VTS 动作：优先动态 LLM 生成参数，fallback 到静态表情映射。

        策略：
        1. 若提供了 text + context，调用 MotionGenerator 动态生成 Live2D 参数并注入 VTS。
           这是主要路径——参数组合更丰富、更贴合上下文。
        2. 若动态生成失败或无 text，回退到静态映射（hotkey > expression file）。
           兼容旧配置，确保即使 LLM 暂时不可用也能有基本表情。
        """
        vts_name = _first_of(self._pm, "vts")
        if vts_name is None:
            return

        # 路径 1：动态 LLM 动作生成（优先）
        if text and text.strip():
            try:
                frames = self._motion_gen.generate(
                    text=text,
                    context=context,
                    duration_ms=max(1500, len(text) * 100),
                )
                if frames:
                    self._motion_gen.inject_to_vts(frames)
                    logger.info("[live] VTS 动态动作已注入 params=%d",
                                len(frames[0].parameters))
                    return
            except Exception as e:
                logger.warning("[live] 动态动作生成失败，回退静态映射: %s", e)

        # 路径 2：静态表情映射（fallback）
        marks = marks or []
        if not marks:
            return
        tag = marks[0].get("tag", "")
        if not tag:
            return
        try:
            self._pm.dispatch(Message(
                type="vts.emotion.apply",
                payload={"tag": tag},
                source="live",
                target=vts_name,
            ))
        except Exception as e:
            logger.warning("触发 VTS 表情失败 tag=%s: %s", tag, e)

    def _synthesize(self, text: str) -> bytes | None:
        """调用 TTS 插件合成音频字节（一般是 mp3）。"""
        tts_name = _first_of(self._pm, "tts")
        if tts_name is None or not text:
            return None
        try:
            out = self._pm.dispatch(Message(
                type="tts.synthesize",
                payload=text,
                source="live",
                target=tts_name,
            ))
            return out.payload or None
        except Exception as e:
            logger.warning("TTS 合成失败: %s", e)
            return None

    def _drive_mouth(self, audio: bytes | None) -> None:
        """口型同步由 VTS 自带麦克风同步驱动，后端不推参数。"""
        return

    def _resolve_output_device(self, sd) -> None:
        """若 audio_output_device 是字符串且会产生多匹配（同一虚拟声卡在 MME/DirectSound/WASAPI
        各注册一份是常见情况），按 host API 优先级排序全部候选并缓存。

        首选 DirectSound，播放失败时 `_play_audio` 自动降级试下一个候选，
        避免 DirectSound 偶发 -2004287478 错误导致后续全部静音。
        """
        dev = self._audio_output_device
        if not isinstance(dev, str):
            return
        needle = dev.strip().lower()
        if not needle:
            return
        try:
            hostapis = sd.query_hostapis()
            devices = sd.query_devices()
        except Exception as e:
            logger.debug("query_devices 失败，保留原 device 配置: %s", e)
            return
        matches = [
            (idx, d) for idx, d in enumerate(devices)
            if needle in d["name"].lower() and d["max_output_channels"] > 0
        ]
        if len(matches) <= 1:
            return
        # WASAPI 共享模式不做自动重采样，对采样率不匹配直接报 -9997；
        # DirectSound/MME 走 Windows 音频引擎能自动重采样。所以默认优先级
        # DirectSound > MME > WASAPI，最大化"配字符串名也能播得响"的概率。
        priority = ("windows directsound", "mme", "wasapi")

        def rank(item: tuple) -> int:
            host_name = hostapis[item[1]["hostapi"]]["name"].lower()
            for i, p in enumerate(priority):
                if p in host_name:
                    return i
            return len(priority)

        matches.sort(key=rank)
        chosen_idx, chosen = matches[0]
        host_name = hostapis[chosen["hostapi"]]["name"]
        logger.info(
            "音频输出设备 %r 多匹配 (%d 个)，按 host API 优先级选 [%d] %s (%s)",
            dev, len(matches), chosen_idx, chosen["name"], host_name,
        )
        self._audio_output_device = chosen_idx
        # 存储全部候选用以降级重试（当前首选也在列表首位）
        self._audio_device_candidates = [m[0] for m in matches]

    def _play_audio(self, audio: bytes | None) -> None:
        """把 TTS 音频播放到配置的输出设备（直播场景指向 VB-CABLE Input）。

        同步阻塞到播放结束，与 worker 单线程配合实现串行：
        即使弹幕高峰也不会出现叠音（旧句没说完新句已经响）。

        外放场景下扬声器声音会被麦克风录回去导致 ASR 把自己说的话又识别一遍；
        播放期间临时把 ASR 静音（`pause`/`resume`），结尾再多 sleep 一小段
        让扬声器尾音衰减完再恢复采集。
        """
        if not audio:
            return
        try:
            # 这些是可选依赖；缺了就只是没声音，不影响其他流程
            import io
            import numpy as np  # noqa: F401  保留以便日后做包络/重采样
            import sounddevice as sd
            import soundfile as sf
        except ImportError as e:
            logger.warning("缺少音频依赖，跳过播放: %s", e)
            return
        try:
            # soundfile 直接吃 mp3 字节；输出 float32 numpy 数组与采样率
            data, sr = sf.read(io.BytesIO(audio), dtype="float32")
        except Exception as e:
            logger.warning("解码 TTS 音频失败: %s", e)
            return
        # 首次播放时把可能多匹配的字符串解析为具体索引（解析后下次 isinstance 检查直接 return）
        self._resolve_output_device(sd)
        asr_name = _first_of(self._pm, "asr")
        asr_plugin = self._pm.get(asr_name) if asr_name else None
        with self._play_lock:
            if asr_plugin is not None:
                try:
                    asr_plugin.pause()
                except Exception as e:
                    logger.debug("ASR pause 失败（忽略）: %s", e)
            try:
                self._play_audio_on_device(data, sr, sd)
            finally:
                if asr_plugin is not None:
                    # 尾音衰减余量：避免扬声器残响被立刻识别成"半句"
                    time.sleep(0.2)
                    try:
                        asr_plugin.resume()
                    except Exception as e:
                        logger.debug("ASR resume 失败（忽略）: %s", e)

    def _play_audio_on_device(self, data, sr, sd) -> None:
        """在候选设备上尝试播放，首选失败时自动降级到下一个候选。

        设备名称字符串匹配往往命中多个 host API（DirectSound/MME/WASAPI），
        某个 API 可能临时不可用（DirectSound -2004287478 是常见现象），
        此时不应直接静音，而应自动切到下一个候选。

        WASAPI 共享模式不做自动重采样，若采样率不匹配会报 -9997；
        此时尝试用 scipy/numpy 重采样到设备原生采样率后重试。
        """
        import numpy as np

        candidates = list(self._audio_device_candidates)
        # 确保当前首选在候选列表首位
        current = self._audio_output_device
        if current not in candidates:
            candidates.insert(0, current)

        last_error = None
        for i, dev_idx in enumerate(candidates):
            try:
                sd.play(data, sr, device=dev_idx)
                sd.wait()
                # 成功：将下次首选设为此可用的设备
                if dev_idx != current:
                    logger.info(
                        "音频设备降级成功: 从 %s 切换到 %s",
                        current, dev_idx,
                    )
                    self._audio_output_device = dev_idx
                return
            except Exception as e:
                err_str = str(e)
                # WASAPI 采样率不匹配：尝试重采样后重试
                if "sample rate" in err_str.lower() or "-9997" in err_str:
                    try:
                        dev_info = sd.query_devices(dev_idx)
                        target_sr = int(dev_info["default_samplerate"])
                        if target_sr != sr and target_sr > 0:
                            ratio = target_sr / sr
                            n_samples = int(len(data) * ratio)
                            # 线性插值重采样（轻量，不需要 scipy）
                            old_indices = np.linspace(0, len(data) - 1, n_samples)
                            if data.ndim == 1:
                                resampled = np.interp(old_indices, np.arange(len(data)), data).astype(np.float32)
                            else:
                                resampled = np.column_stack([
                                    np.interp(old_indices, np.arange(len(data)), data[:, ch])
                                    for ch in range(data.shape[1])
                                ]).astype(np.float32)
                            sd.play(resampled, target_sr, device=dev_idx)
                            sd.wait()
                            if dev_idx != current:
                                self._audio_output_device = dev_idx
                            logger.info("重采样播放成功: %dHz→%dHz device=%s", sr, target_sr, dev_idx)
                            return
                    except Exception as resample_err:
                        logger.debug("重采样播放也失败 device=%s: %s", dev_idx, resample_err)
                last_error = e
                if i == 0:
                    logger.debug("首选音频设备 %s 失败，尝试降级候选: %s", dev_idx, e)
                continue

        logger.warning(
            "所有音频设备候选均失败 (candidates=%s): %s",
            candidates, last_error,
        )

    # ---- 自言自语触发器 ----

    def _roll_idle_threshold(self) -> float:
        """每次重置时随机抖动一下，避免独白节奏过于规律。"""
        if self._mono_jitter <= 0:
            return self._mono_idle
        return max(5.0, self._mono_idle + random.uniform(-self._mono_jitter, self._mono_jitter))


    def _monologue_loop(self) -> None:
        """空闲监视线程：每秒看一眼，超阈值就触发一句独白。

        独白生成与播放直接在本线程内完成（不走输入源 worker 队列）——这样
        即使 ``self._running`` 没开，独白也能独立工作。音频播放走 ``_play_lock``
        与输入源 worker 互斥，保证不会叠音。

        输入忙碌时（``_mono_paused`` 置位）跳过本轮并重置计时基线，避免输入
        处理完后立刻紧跟一句独白。
        """
        while self._mono_running.is_set():
            time.sleep(1.0)
            if not self._mono_running.is_set():
                return
            if self._mono_paused.is_set():
                # 输入处理期间不触发；同时把基线推到当下，恢复后从零计时
                self._last_activity_ts = time.monotonic()
                continue
            idle = time.monotonic() - self._last_activity_ts
            if idle < self._next_idle_threshold:
                continue
            # 抢占式重置：先更新时间戳，避免触发慢导致连发
            self._last_activity_ts = time.monotonic()
            self._next_idle_threshold = self._roll_idle_threshold()
            try:
                self._trigger_monologue()
            except Exception as e:
                logger.exception("自言自语触发失败: %s", e)

    def _trigger_monologue(self) -> None:
        """生成并播放一句自言自语。"""
        pm = self._pm
        mono_name = _first_of(pm, "monologue")
        if mono_name is None:
            return
        # 取最近 N 轮历史给 monologue 做上下文
        history = list(self._history)[-self._mono_history_size * 2:]
        logger.info("[live] 自言自语触发 history=%d", len(history))
        try:
            out = pm.dispatch(Message(
                type="monologue.generate",
                payload=history,
                source="live",
                target=mono_name,
            ))
        except Exception as e:
            logger.warning("monologue 生成失败: %s", e)
            return
        result = out.payload or {}
        raw = (result.get("raw") or "").strip()
        clean_text = (result.get("clean_text") or raw).strip()
        marks = result.get("marks") or []
        if not clean_text:
            return

        # 独白也写进历史，让后续对话能回应
        self._history.append({"role": "assistant", "content": raw})
        self._last_reply = {
            "input": {"source": "monologue", "user": "自言自语", "text": ""},
            "raw": raw,
            "clean_text": clean_text,
            "emotions": marks,
        }

        self._trigger_vts_motion(
            text=clean_text,
            context=f"自言自语\n回复: {clean_text}",
            marks=marks,
        )
        audio = self._synthesize(clean_text)
        self._play_audio(audio)
        logger.info("[live] 自言自语播放完成 %d 字", len(clean_text))
