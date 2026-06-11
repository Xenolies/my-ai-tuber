"""音频播放组件：TTS 合成 + sounddevice 播放 + 设备管理。

从 LiveSession 拆分出来，负责所有音频相关逻辑：
  - TTS 合成（通过 PluginManager 调用 tts 插件）
  - 输出设备选择与降级（多 host API 候选）
  - 播放期间的 ASR 静音/恢复
"""
from __future__ import annotations

import io
import logging
import threading
import time
from typing import Any

import numpy as np  # noqa: F401  保留以便日后做包络/重采样

from ..message import Message
from ..plugin_manager import PluginManager

logger = logging.getLogger(__name__)


class AudioPlayer:
    """音频播放器：TTS 合成 + 设备播放。

    不持有 LiveSession 引用；通过构造器注入 PluginManager 和设备配置。
    ASR 暂停/恢复由调用方传入插件实例（可选）。
    """

    def __init__(
        self,
        pm: PluginManager,
        audio_output_device: str | int | None = None,
    ) -> None:
        self._pm = pm
        # sounddevice 设备选择：字符串子串匹配 / 索引 / None=系统默认
        # 纯数字字符串归一化为 int
        if (
            isinstance(audio_output_device, str)
            and audio_output_device.strip().lstrip("-").isdigit()
        ):
            audio_output_device = int(audio_output_device.strip())
        self._audio_output_device = audio_output_device
        # 设备多匹配降级列表：当字符串名匹配到多个设备时，按优先级排序的候选索引
        self._audio_device_candidates: list[int] = []
        # 播放期间禁止重入（sounddevice.play 不抢断也不混音）
        self._play_lock = threading.Lock()

    # ---- TTS 合成 ----

    def synthesize(self, text: str) -> bytes | None:
        """调用 TTS 插件合成音频字节（一般是 mp3）。"""
        tts_name = self._pm.first_of_kind("tts")
        if tts_name is None or not text:
            return None
        try:
            out = self._pm.dispatch(Message(
                type="tts.synthesize",
                payload=text,
                source="live",
                target=tts_name,
            ))
            audio = out.payload or None
            if audio is None:
                logger.warning(
                    "TTS 返回空音频 text_len=%d text=%.40s... tts=%s",
                    len(text), text, tts_name,
                )
            return audio
        except Exception as e:
            logger.warning(
                "TTS 合成异常 text_len=%d text=%.40s... tts=%s err=%s",
                len(text), text, tts_name, e,
            )
            return None

    # ---- 音频播放 ----

    def play_chunks(
        self,
        chunks: list[bytes],
        asr_plugin: Any | None = None,
    ) -> None:
        """播放多个 TTS 音频块，单次 ASR mute 窗口。

        多个 chunk 之间不做 ASR pause/resume，避免片段间出现静音间隙。
        所有 chunk 共享一个连续的 mute 窗口。
        """
        if not chunks:
            return
        try:
            import sounddevice as sd
            import soundfile as sf
        except ImportError as e:
            logger.warning("缺少音频依赖，跳过播放: %s", e)
            return

        # 解码所有 chunk → [(data, sr), ...]
        decoded: list[tuple] = []
        for audio in chunks:
            if not audio:
                continue
            try:
                data, sr = sf.read(io.BytesIO(audio), dtype="float32")
                decoded.append((data, sr))
            except Exception as e:
                logger.warning("解码 TTS 音频失败: %s", e)

        if not decoded:
            return

        self._resolve_output_device(sd)

        with self._play_lock:
            if asr_plugin is not None:
                try:
                    asr_plugin.pause()
                except Exception as e:
                    logger.debug("ASR pause 失败（忽略）: %s", e)
            try:
                for data, sr in decoded:
                    self._play_on_device(data, sr, sd)
            finally:
                if asr_plugin is not None:
                    time.sleep(0.05)
                    try:
                        asr_plugin.resume()
                    except Exception as e:
                        logger.debug("ASR resume 失败（忽略）: %s", e)

    # ---- 内部 ----

    def _resolve_output_device(self, sd) -> None:
        """若 audio_output_device 是字符串且会产生多匹配，按 host API 优先级排序全部候选并缓存。

        首选 DirectSound，播放失败时自动降级试下一个候选，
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
        # DirectSound > MME > WASAPI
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
        self._audio_device_candidates = [m[0] for m in matches]

    def _play_on_device(self, data, sr, sd) -> None:
        """在候选设备上尝试播放，首选失败时自动降级到下一个候选。

        设备名称字符串匹配往往命中多个 host API（DirectSound/MME/WASAPI），
        某个 API 可能临时不可用。WASAPI 采样率不匹配时尝试用 numpy 线性插值重采样。
        """
        candidates = list(self._audio_device_candidates)
        current = self._audio_output_device
        if current not in candidates:
            candidates.insert(0, current)

        last_error = None
        for i, dev_idx in enumerate(candidates):
            try:
                sd.play(data, sr, device=dev_idx)
                sd.wait()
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
                            old_indices = np.linspace(0, len(data) - 1, n_samples)
                            if data.ndim == 1:
                                resampled = np.interp(
                                    old_indices, np.arange(len(data)), data,
                                ).astype(np.float32)
                            else:
                                resampled = np.column_stack([
                                    np.interp(old_indices, np.arange(len(data)), data[:, ch])
                                    for ch in range(data.shape[1])
                                ]).astype(np.float32)
                            sd.play(resampled, target_sr, device=dev_idx)
                            sd.wait()
                            if dev_idx != current:
                                self._audio_output_device = dev_idx
                            logger.info(
                                "重采样播放成功: %dHz→%dHz device=%s",
                                sr, target_sr, dev_idx,
                            )
                            return
                    except Exception as resample_err:
                        logger.debug(
                            "重采样播放也失败 device=%s: %s", dev_idx, resample_err,
                        )
                last_error = e
                if i == 0:
                    logger.debug("首选音频设备 %s 失败，尝试降级候选: %s", dev_idx, e)
                continue

        logger.warning(
            "所有音频设备候选均失败 (candidates=%s): %s",
            candidates, last_error,
        )
