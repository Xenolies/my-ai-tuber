"""自言自语组件：空闲监视线程 + 独白触发。

从 LiveSession 拆分出来，独立管理自言自语的生命周期：
  - 空闲计时 + 随机抖动（避免节奏过于规律）
  - 独白生成（LLM 流式 + TTS 并行合成 + VTS 动作 + 音频播放）
  - 输入忙碌期自动暂停（_mono_paused 事件）
"""
from __future__ import annotations

import io
import logging
import random
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from .sentence_utils import pop_complete_sentences
from ..message import Message
from ..plugin_manager import PluginManager

logger = logging.getLogger(__name__)


def _gpu_memory_snapshot() -> str:
    """查询当前进程 GPU 显存峰值使用；不可用或非 CUDA 环境返回空字符串。"""
    try:
        import torch
        if not torch.cuda.is_available():
            return ""
        alloc = torch.cuda.max_memory_allocated() / (1024 ** 3)
        reserved = torch.cuda.max_memory_reserved() / (1024 ** 3)
        return f" GPU_alloc_peak={alloc:.2f}GiB GPU_reserved_peak={reserved:.2f}GiB"
    except Exception:
        return ""


def _reset_gpu_peak_stats() -> None:
    """重置 CUDA 峰值统计计数器，为下一轮测量做准备。"""
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.reset_peak_memory_stats()
    except Exception:
        pass


def _audio_duration(audio_bytes: bytes) -> float:
    """从 mp3/wav 字节估算音频时长（秒），解码失败返回 0。"""
    try:
        import soundfile as sf
        info = sf.info(io.BytesIO(audio_bytes))
        return float(info.duration)
    except Exception:
        return 0.0


class MonologueRunner:
    """自言自语运行器：空闲监控 + 独白生成。

    通过构造器注入依赖，不反向引用 LiveSession。
    共享状态（history 片段、活动时间戳）通过回调获取。

    回调约定：
      - ``get_history(n)`` → 最近 n 轮历史（list[dict]）
      - ``on_complete(raw, clean_text, marks)`` → 完成回调，LiveSession 更新内部状态
    """

    def __init__(
        self,
        pm: PluginManager,
        audio_player: Any,           # AudioPlayer 实例
        motion_gen: Any,             # MotionGenerator 实例
        *,
        idle_seconds: float = 30.0,
        jitter_seconds: float = 10.0,
        history_size: int = 3,
        get_history: Callable[[int], list[dict]] | None = None,
        on_complete: Callable[[str, str, list[dict]], None] | None = None,
    ) -> None:
        self._pm = pm
        self._audio = audio_player
        self._motion_gen = motion_gen
        self._mono_idle = float(idle_seconds)
        self._mono_jitter = float(jitter_seconds)
        self._mono_history_size = int(history_size)
        self._get_history = get_history or (lambda _n: [])
        self._on_complete = on_complete or (lambda _r, _c, _m: None)

        # 独立生命周期
        self._mono_running = threading.Event()
        self._mono_paused = threading.Event()  # 由 LiveSession 设置
        self._mono_lock = threading.Lock()
        self._mono_thread: threading.Thread | None = None

        # 空闲计时（LiveSession 的 _process_one 通过 note_activity() 更新）
        self._last_activity_ts = time.monotonic()
        self._next_idle_threshold = self._roll_threshold()

    # ---- 公共接口 ----

    @property
    def running(self) -> bool:
        return self._mono_running.is_set()

    @property
    def paused(self) -> threading.Event:
        return self._mono_paused

    def note_activity(self) -> None:
        """LiveSession 在每次处理完输入后调用，重置空闲计时基线。"""
        self._last_activity_ts = time.monotonic()
        self._next_idle_threshold = self._roll_threshold()

    def start(
        self,
        idle_seconds: float | None = None,
        jitter_seconds: float | None = None,
        history_size: int | None = None,
    ) -> None:
        """启动独白后台线程。参数可选——不传沿用构造期默认值。"""
        with self._mono_lock:
            if self._mono_running.is_set():
                return
            if idle_seconds is not None:
                self._mono_idle = float(idle_seconds)
            if jitter_seconds is not None:
                self._mono_jitter = float(jitter_seconds)
            if history_size is not None:
                self._mono_history_size = int(history_size)
            self._mono_running.set()
            self._last_activity_ts = time.monotonic()
            self._next_idle_threshold = self._roll_threshold()
            self._mono_thread = threading.Thread(
                target=self._loop, name="live-monologue", daemon=True,
            )
            self._mono_thread.start()
            logger.info(
                "[live] 自言自语已启用 idle=%.0fs ±%.0f",
                self._mono_idle, self._mono_jitter,
            )

    def stop(self) -> None:
        """停止独白后台线程。"""
        with self._mono_lock:
            if not self._mono_running.is_set():
                return
            self._mono_running.clear()
            if self._mono_thread is not None:
                try:
                    self._mono_thread.join(timeout=5)
                except Exception as e:
                    logger.warning("monologue 线程 join 失败: %s", e)
                self._mono_thread = None
            logger.info("[live] 自言自语已停止")

    # ---- 内部 ----

    def _roll_threshold(self) -> float:
        """每次重置时随机抖动，避免独白节奏过于规律。"""
        if self._mono_jitter <= 0:
            return self._mono_idle
        return max(
            5.0,
            self._mono_idle + random.uniform(-self._mono_jitter, self._mono_jitter),
        )

    def _loop(self) -> None:
        """空闲监视线程：每秒看一眼，超阈值就触发一句独白。

        独白生成与播放直接在本线程内完成（不走输入源 worker 队列）。
        音频播放走 AudioPlayer 内部锁，与输入源 worker 互斥，保证不叠音。
        """
        while self._mono_running.is_set():
            time.sleep(1.0)
            if not self._mono_running.is_set():
                return
            if self._mono_paused.is_set():
                # 输入处理期间不触发；把基线推到当下，恢复后从零计时
                self._last_activity_ts = time.monotonic()
                continue
            idle = time.monotonic() - self._last_activity_ts
            if idle < self._next_idle_threshold:
                continue
            # 抢占式重置：先更新时间戳，避免触发慢导致连发
            self._last_activity_ts = time.monotonic()
            self._next_idle_threshold = self._roll_threshold()
            try:
                self._trigger()
            except Exception as e:
                logger.exception("自言自语触发失败: %s", e)

    def _trigger(self) -> None:
        """生成并播放一句自言自语（流式 LLM + 并行 TTS/VTS）。"""
        pm = self._pm
        mono_name = pm.first_of_kind("monologue")
        if mono_name is None:
            return

        t0 = time.perf_counter()
        _reset_gpu_peak_stats()
        history = self._get_history(self._mono_history_size)
        logger.info("[live] 自言自语触发 history=%d", len(history))

        tts_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mono-tts")
        motion_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mono-motion")
        tts_futures: list[Future] = []
        text_buf: list[str] = [""]
        # 首 token 时间戳：首个非空白 delta 到达时赋值
        _ftl_ts: list[float] = [0.0]

        def _submit_tts(sent: str) -> None:
            tts_futures.append(tts_executor.submit(self._audio.synthesize, sent))

        def on_delta(delta: str) -> None:
            if _ftl_ts[0] == 0.0 and delta.strip():
                _ftl_ts[0] = time.perf_counter()
            text_buf[0] += delta
            complete, remaining = pop_complete_sentences(text_buf[0])
            text_buf[0] = remaining
            for sent in complete:
                _submit_tts(sent)

        try:
            out = pm.dispatch(Message(
                type="monologue.generate",
                payload=history,
                source="live",
                target=mono_name,
                meta={"kwargs": {"on_delta": on_delta}},
            ))
        except Exception as e:
            logger.warning("monologue 生成失败: %s", e)
            tts_executor.shutdown(wait=False)
            motion_executor.shutdown(wait=False)
            return

        result = out.payload or {}
        raw = (result.get("raw") or "").strip()
        clean_text = (result.get("clean_text") or raw).strip()
        marks = result.get("marks") or []
        if not clean_text:
            tts_executor.shutdown(wait=False)
            motion_executor.shutdown(wait=False)
            return

        # 合成缓冲区剩余文本
        if text_buf[0].strip():
            _submit_tts(text_buf[0].strip())

        # 通知 LiveSession 更新状态（history / last_reply）
        self._on_complete(raw, clean_text, marks)

        # VTS 动作与 TTS 等待并行
        motion_fut = motion_executor.submit(
            self._trigger_vts,
            text=clean_text,
            context=f"自言自语\n回复: {clean_text}",
            marks=marks,
        )

        audio_chunks: list[bytes] = []
        for fut in tts_futures:
            try:
                audio = fut.result()
                if audio:
                    audio_chunks.append(audio)
            except Exception as e:
                logger.warning("[live] mono TTS future 失败: %s", e)

        try:
            motion_fut.result()
        except Exception as e:
            logger.warning("[live] mono VTS future 失败: %s", e)

        tts_executor.shutdown(wait=False)
        motion_executor.shutdown(wait=False)

        t_play_start = time.perf_counter()
        self._audio.play_chunks(audio_chunks)
        t_play_end = time.perf_counter()

        elapsed = t_play_end - t0

        # ---- 性能指标 ----
        ftl = (_ftl_ts[0] - t0) if _ftl_ts[0] > 0 else None
        # TTS 总音频时长 & RTF
        total_audio_dur = sum(_audio_duration(c) for c in audio_chunks)
        tts_rtf = (elapsed / total_audio_dur) if total_audio_dur > 0 else None
        play_time = t_play_end - t_play_start
        gpu = _gpu_memory_snapshot()

        logger.info(
            "[live] 自言自语完成 字=%d chunks=%d total=%.2fs "
            "FTL=%s RTF=%s audio_dur=%.2fs play=%.2fs%s",
            len(clean_text), len(audio_chunks), elapsed,
            f"{ftl:.3f}s" if ftl is not None else "N/A",
            f"{tts_rtf:.2f}" if tts_rtf is not None else "N/A",
            total_audio_dur, play_time, gpu,
        )

    def _trigger_vts(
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
