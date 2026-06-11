"""直播编排层。

把"输入源（弹幕或 ASR）→ LLM → Filter → VTS 表情 → TTS → 音频输出"
这条流水线串起来，作为一个长跑后台任务。FastAPI lifespan 持有单例，
通过 /live/start /live/stop 显式控制。

设计要点：
  - 单 worker 线程串行处理，避免 LLM/TTS 互踩或叠音
  - 输入来自插件 set_callback 注入的回调（弹幕/ASR 都是主动推送源）
  - 短期记忆：滑动窗口 history_turns 轮（默认 6），防止上下文膨胀
  - 长期记忆：由 MemoryBridge 组件封装；写入走后台线程不阻塞主路径；
    召回采用异步缓存（每轮结束后刷新），主路径 _build_messages 零延迟读
  - 口型同步走虚拟声卡（VB-CABLE）方案：后端只播音频，VTS 自己用
    "麦克风口型同步"驱动嘴巴，因此本文件不直接推 MouthOpenY 参数
  - 自言自语**独立生命周期**：由 MonologueRunner 组件独立管理，可单独 start/stop。
    不再随 live.start/stop 一起启停——避免"必须先连弹幕才能让她说话"的耦合。

组件拆分（均为 live/ 子包）：
  - AudioPlayer      — TTS 合成 + sounddevice 播放 + 设备管理
  - MemoryBridge     — 长期记忆存储/召回/上下文渲染
  - MonologueRunner  — 自言自语空闲监控 + 独白触发
  - AdminCommandHandler — /xxx 命令分发
"""
from __future__ import annotations

import itertools
import logging
import threading
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from queue import Empty, PriorityQueue
from typing import Any, Literal

from .live.admin_commands import AdminCommandHandler
from .live.audio_player import AudioPlayer
from .live.memory_manager import MemoryManager, is_explicit_memory_cmd
from .live.monologue import MonologueRunner
from .live.sentence_utils import pop_complete_sentences
from .message import Message
from .permission import Role
from .plugin_manager import PluginManager

logger = logging.getLogger(__name__)

# 输入源类型：语音识别（ASR）或直播弹幕
Source = Literal["asr", "danmaku"]

# worker 退出哨兵：用极小的优先级元组确保 shutdown 总能立即出队
_SHUTDOWN = object()
_SHUTDOWN_PRIORITY = (-1, -1)
# 历史轮次默认值（一轮 = 一对 user/assistant，所以 deque 实际容量是 *2）
_DEFAULT_HISTORY_TURNS = 6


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
        motion_refresh_seconds: float = 3.0,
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
        memory_data_dir: str = "data/memory",
        memory_compress_after_turns: int = 20,
        memory_promotion_min_age_days: float = 1.0,
    ) -> None:
        self._pm = pm

        # MotionGenerator（延迟导入避免循环依赖）
        from ..plugins.vts.motion_generator import MotionGenerator as MG
        vts_name = pm.first_of_kind("vts")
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

        # 动作刷新节流：连续输入时跳过过频的动作生成
        self._motion_refresh_seconds = float(motion_refresh_seconds)
        self._last_motion_ts = 0.0

        # 输入排队：弹幕高峰时不丢消息（除非超过 maxsize）。
        self._queue: PriorityQueue = PriorityQueue(maxsize=200)
        self._seq = itertools.count()
        self._worker: threading.Thread | None = None
        self._running = threading.Event()
        self._lock = threading.Lock()

        self._source: Source | None = None
        self._history_turns = max(0, int(history_turns))
        self._history: deque[dict] = deque(maxlen=self._history_turns * 2)
        self._recent_inputs: deque[dict] = deque(maxlen=50)
        self._last_reply: dict | None = None

        # ---- 子组件 ----

        # 音频播放
        self._audio = AudioPlayer(pm, audio_output_device)

        # 长期记忆（L1→L2→L3 三层）
        self._memory: MemoryManager | None = None
        if memory_enabled:
            self._memory = MemoryManager(
                pm,
                enabled=True,
                data_dir=memory_data_dir,
                top_k=memory_top_k,
                threshold=memory_threshold,
                max_chars=memory_max_chars,
                refresh_on_turn=memory_refresh_on_turn,
                auto_pick_enabled=memory_auto_pick_enabled,
                compress_after_turns=memory_compress_after_turns,
                promotion_min_age_days=memory_promotion_min_age_days,
            )

        # 自言自语（独立生命周期）
        self._mono = MonologueRunner(
            pm,
            self._audio,
            self._motion_gen,
            idle_seconds=monologue_idle_seconds,
            jitter_seconds=monologue_jitter_seconds,
            history_size=monologue_history_size,
            get_history=lambda n: list(self._history)[-n * 2:],
            on_complete=self._on_monologue_complete,
        )

        # 管理员命令
        self._admin = AdminCommandHandler(pm, self._history, self._memory)

    # ---- monologue 回调 ----

    def _on_monologue_complete(
        self, raw: str, clean_text: str, marks: list[dict],
    ) -> None:
        """MonologueRunner 完成一句独白后，回填 LiveSession 状态。"""
        self._history.append({"role": "assistant", "content": raw})
        self._last_reply = {
            "input": {"source": "monologue", "user": "自言自语", "text": ""},
            "raw": raw,
            "clean_text": clean_text,
            "emotions": marks,
        }

    # ---- 状态查询 ----

    def status(self) -> dict[str, Any]:
        """供 /live/status 返回，被管理后台轮询。"""
        return {
            "running": self._running.is_set(),
            "source": self._source,
            "queue_size": self._queue.qsize(),
            "asr_available": self._asr_supports_push(),
            "danmaku_available": self._pm.first_of_kind("danmaku") is not None,
            "monologue_running": self._mono.running,
            "monologue_available": self._pm.first_of_kind("monologue") is not None,
            "recent_inputs": list(self._recent_inputs)[-10:],
            "last_reply": self._last_reply,
        }

    def _asr_supports_push(self) -> bool:
        """检测 ASR 插件是否覆写了 start 方法（即能主动监听麦克风）。"""
        name = self._pm.first_of_kind("asr")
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
            if self._pm.first_of_kind("danmaku") is None:
                raise RuntimeError("未注册 danmaku 插件")
            return "danmaku"
        if self._asr_supports_push():
            return "asr"
        if self._pm.first_of_kind("danmaku") is not None:
            return "danmaku"
        raise RuntimeError("既无可用 ASR 推送源也无 danmaku 插件")

    # ---- 输入源生命周期 ----

    def start(self, source: Source | None = None) -> dict[str, Any]:
        """启动直播会话：拉起 worker 线程并连上输入源插件。

        本方法只负责输入源（弹幕/ASR）。自言自语通过
        ``start_monologue`` / ``stop_monologue`` 独立管理。
        """
        with self._lock:
            if self._running.is_set():
                return self.status()
            chosen = self._decide_source(source)
            self._source = chosen
            self._running.set()

            self._worker = threading.Thread(
                target=self._worker_main, name="live-session", daemon=True,
            )
            self._worker.start()

            # 注入回调 + 启动输入源；失败回滚 _running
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
        """停止输入源 + worker 线程。不传 monologue。"""
        with self._lock:
            if not self._running.is_set():
                return self.status()
            self._running.clear()

            if self._source is not None:
                self._stop_input_source(self._source)

            # 哨兵唤醒 worker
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
            self._mono.paused.clear()
            return self.status()

    # ---- 自言自语生命周期（委托给 MonologueRunner） ----

    def start_monologue(
        self,
        idle_seconds: float | None = None,
        jitter_seconds: float | None = None,
        history_size: int | None = None,
    ) -> dict[str, Any]:
        """启动独立的自言自语后台线程。"""
        if self._pm.first_of_kind("monologue") is None:
            raise RuntimeError("未注册 monologue 插件")
        self._mono.start(idle_seconds, jitter_seconds, history_size)
        return self.status()

    def stop_monologue(self) -> dict[str, Any]:
        """停止自言自语后台线程；不影响输入源 worker。"""
        self._mono.stop()
        return self.status()

    def _stop_input_source(self, source: Source) -> None:
        """停止指定输入源插件并清掉回调。"""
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
        self._enqueue({
            "source": "asr",
            "user": "主播",
            "text": text,
            "role": Role.ADMIN.name.lower(),
        })

    def _enqueue(self, item: dict) -> None:
        """投入处理队列；队列满则丢最新一条并打日志。"""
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
            self._mono.paused.set()
        except Exception:
            logger.warning("live session 队列已满，丢弃: %s", item)

    def inject_text(self, text: str, user: str = "管理员") -> None:
        """管理后台手动注入文本，以 admin 身份走完整流水线。"""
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
            self._enqueue(item)
        else:
            t = threading.Thread(
                target=self._inject_worker, args=(item,),
                name="live-inject", daemon=True,
            )
            t.start()

    def _inject_worker(self, item: dict) -> None:
        try:
            self._process_one(item)
        except Exception as e:
            logger.exception("[inject] 处理注入文本失败: %s", e)

    # ---- worker 线程 ----

    def _worker_main(self) -> None:
        """单线程消费循环；异常不让线程退出（保证直播长跑）。"""
        while True:
            try:
                _priority, item = self._queue.get(timeout=1.0)
            except Empty:
                self._mono.paused.clear()
                if not self._running.is_set():
                    return
                continue
            if item is _SHUTDOWN:
                self._mono.paused.clear()
                return
            try:
                self._process_one(item)
            except Exception as e:
                logger.exception("处理输入失败: %s", e)

    # ---- 核心流水线 ----

    def _process_one(self, item: dict) -> None:
        """单条输入的完整流水线（流式 LLM + 低延迟 TTS）。

        流水线阶段：
          1) 长期记忆召回（sync）
          2) LLM 流式生成 + 逗号级 TTS 并行合成
          3) Filter 情绪标签 + VTS 动作（与 TTS 等待并行）
          4) 音频顺序播放
          5) 长期记忆写入（后台线程）
        """
        text = (item.get("text") or "").strip()
        role_name = item.get("role") or Role.USER.name.lower()
        if text.startswith("/") and role_name == Role.ADMIN.name.lower():
            self._admin.handle(text, item)
            return

        pm = self._pm
        prompt = self._render_prompt(item)
        t0 = time.perf_counter()
        logger.info(
            "[live] 处理输入 source=%s user=%s uid=%s role=%s text=%.40s...",
            item.get("source"), item.get("user"), item.get("uid"),
            role_name, item.get("text"),
        )

        llm_name = pm.first_of_kind("llm")
        if llm_name is None:
            return

        # 0) 长期记忆：后台异步召回（不阻塞 LLM 首 token）
        if self._memory is not None:
            self._memory.refresh_cache_async(prompt)

        # 1) LLM 流式生成 + 逗号级 TTS 并行合成
        messages = self._build_messages(prompt)
        tts_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="live-tts")
        motion_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="live-motion")
        tts_futures: list[Future] = []
        text_buf: list[str] = [""]

        def _submit_tts(sent: str) -> None:
            tts_futures.append(tts_executor.submit(self._audio.synthesize, sent))

        def on_delta(delta: str) -> None:
            text_buf[0] += delta
            complete, remaining = pop_complete_sentences(text_buf[0])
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
        filter_name = pm.first_of_kind("filter")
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

        # 4) VTS 动作：fire-and-forget（不再阻塞音频播放）
        now = time.monotonic()
        if now - self._last_motion_ts >= self._motion_refresh_seconds:
            self._last_motion_ts = now
            logger.info("[live] VTS 动作触发 (fire-and-forget)")
            motion_executor.submit(
                self._trigger_vts_motion,
                text=clean_text,
                context=f"用户: {prompt}\n回复: {clean_text}",
                marks=marks,
            )
        else:
            logger.debug(
                "[live] 动作跳过（距上次 %.1fs < %.1fs）",
                now - self._last_motion_ts, self._motion_refresh_seconds,
            )

        audio_chunks: list[bytes] = []
        for fut in tts_futures:
            try:
                audio = fut.result()
                if audio:
                    audio_chunks.append(audio)
            except Exception as e:
                logger.warning("[live] TTS future 失败: %s", e)

        tts_executor.shutdown(wait=False)
        motion_executor.shutdown(wait=False)

        # 5) 分段播放
        asr_name = pm.first_of_kind("asr")
        asr_plugin = pm.get(asr_name) if asr_name else None
        self._audio.play_chunks(audio_chunks, asr_plugin)

        # 重置 idle 计时（通过 MonologueRunner）
        self._mono.note_activity()

        # 6) 长期记忆：写入（后台线程）
        if self._memory is not None:
            self._memory.record_turn(item, prompt, clean_text)
            if is_explicit_memory_cmd(prompt):
                self._memory.record_manual(
                    content=f"用户要求记住: {prompt}\n回复: {clean_text}",
                    user=item.get("user") or "",
                )
                logger.info("[live] 检测到显式记忆指令，已写入 manual 记录")
            if self._memory.auto_pick_enabled:
                self._memory.record_auto_pick(prompt, clean_text)

        elapsed = time.perf_counter() - t0
        logger.info(
            "[live] 一条处理完成 user=%s total=%.2fs reply=%d chars",
            item.get("user"), elapsed, len(reply),
        )

    # ---- 上下文拼装 ----

    def _render_prompt(self, item: dict) -> str:
        """把输入项渲染成喂给 LLM 的用户消息。"""
        if item["source"] == "danmaku":
            user = item.get("user") or "观众"
            role_name = item.get("role") or Role.USER.name.lower()
            try:
                role = Role[role_name.upper()]
            except KeyError:
                role = Role.USER
            _ROLE_LABELS = {Role.ADMIN: "管理员", Role.GUARD: "舰长", Role.SC: "SC"}
            tag = (
                f"[弹幕·{_ROLE_LABELS.get(role, role.name)}]"
                if role != Role.USER else "[弹幕]"
            )
            return f"{tag} {user}: {item['text']}"
        return item["text"]

    def _build_messages(self, prompt: str) -> list[dict]:
        """拼装 OpenAI 风格 messages：system + [长期记忆] + 历史 + 本轮 user。"""
        msgs: list[dict] = []
        if self._system_prompt:
            msgs.append({"role": "system", "content": self._system_prompt})
        if self._memory is not None:
            memory_block = self._memory.render_memory_block()
            if memory_block:
                msgs.append({"role": "system", "content": memory_block})
        msgs.extend(self._history)
        msgs.append({"role": "user", "content": prompt})
        return msgs

    # ---- VTS 动作 ----

    def _trigger_vts_motion(
        self,
        text: str = "",
        context: str = "",
        marks: list[dict] | None = None,
    ) -> None:
        """触发 VTS 动作：优先动态 LLM 生成参数，fallback 到静态表情映射。"""
        vts_name = self._pm.first_of_kind("vts")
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
                    logger.info(
                        "[live] VTS 动态动作已注入 params=%d",
                        len(frames[0].parameters),
                    )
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
