"""TTS 插件基类。消息：``tts.synthesize`` → ``tts.audio``。"""
from __future__ import annotations

import io
import logging
import struct
import time

import re
from abc import abstractmethod
from typing import Iterator

import soundfile as sf

from ...core import BasePlugin, Message

logger = logging.getLogger(__name__)

# 切句标点：中英文常见的句末符号。逗号/顿号不算，避免把一句话切得太碎导致 TTS 韵律抖
_SENT_SPLIT_RE = re.compile(r"(?<=[。！？!?\.\n])\s*")
# 单句超过这个字数还没碰到句末符时，按次级标点（逗号/分号/冒号）再切一刀
_MAX_SOFT_CHARS = 60
_SOFT_SPLIT_RE = re.compile(r"(?<=[，,；;：:])\s*")

# 激进切句模式：逗号也算 flush 边界，大幅降低首音延迟
_AGGRESSIVE_SPLIT_RE = re.compile(r"(?<=[。！？!?\.\n，,；;：:])\s*")
# 激进模式每段最大字数（超过则强制切分，即使没有标点）
_AGGRESSIVE_MAX_CHARS = 20


def split_sentences(text: str, max_chars: int = _MAX_SOFT_CHARS) -> list[str]:
    """按句末标点切句；过长的句子再按次级标点软切一刀。空段会被丢掉。

    句级流式 TTS 的"句"边界——首句越短首音越快，但太短会牺牲韵律，
    所以一级切到句末符，二级仅在超长时启用。
    """
    if not text:
        return []
    out: list[str] = []
    for part in _SENT_SPLIT_RE.split(text):
        part = part.strip()
        if not part:
            continue
        if len(part) <= max_chars:
            out.append(part)
            continue
        # 长句二次软切
        buf = ""
        for sub in _SOFT_SPLIT_RE.split(part):
            sub = sub.strip()
            if not sub:
                continue
            if len(buf) + len(sub) > max_chars and buf:
                out.append(buf)
                buf = sub
            else:
                buf = (buf + " " + sub).strip() if buf else sub
        if buf:
            out.append(buf)
    return out


def split_sentences_aggressive(text: str, max_chars: int = _AGGRESSIVE_MAX_CHARS) -> list[str]:
    """低延迟切句：逗号也是 flush 边界，超长强制切分。

    与 ``split_sentences`` 的区别：
      - 一级切分：所有标点（。！？!?.  + ，,；;：:）都算句边界
      - 二级兜底：超过 max_chars 仍无标点 → 在第 max_chars 个字符处强制切开

    用于流式 TTS 场景（/chat/stream-tts、WebSocket），把首音延迟从
    "等句号（2-5s）"降到"等逗号（<1s）"。
    """
    if not text:
        return []
    out: list[str] = []
    for part in _AGGRESSIVE_SPLIT_RE.split(text):
        part = part.strip()
        if not part:
            continue
        if len(part) <= max_chars:
            out.append(part)
            continue
        # 长片段：在 max_chars 处强制切分（硬切，不找标点）
        for i in range(0, len(part), max_chars):
            chunk = part[i:i + max_chars].strip()
            if chunk:
                out.append(chunk)
    return out


# ── 音频时长检测 ────────────────────────────────────────────

# MPEG1 Layer3 比特率表 (kbps)
_MP3_BITRATES = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0]


def _get_audio_duration(audio: bytes) -> float:
    """从音频字节中检测格式并返回时长（秒）。WAV 用 soundfile，MP3 按首帧比特率估算。"""
    if not audio:
        return 0.0
    if audio[:4] == b"RIFF":
        return _wav_duration(audio)
    if len(audio) >= 2 and audio[0] == 0xFF and (audio[1] & 0xE0) == 0xE0:
        return _mp3_duration(audio)
    return 0.0


def _wav_duration(data: bytes) -> float:
    try:
        return sf.info(io.BytesIO(data)).duration  # type: ignore[no-any-return]
    except Exception:
        return 0.0


def _mp3_duration(data: bytes) -> float:
    """按首帧比特率近似估算 MP3 时长：duration ≈ (file_size * 8) / bitrate。"""
    for pos in range(min(len(data) - 4, 4096)):
        if data[pos] == 0xFF and (data[pos + 1] & 0xE0) == 0xE0:
            break
    else:
        return 0.0
    header = struct.unpack(">I", data[pos:pos + 4])[0]
    version_idx = (header >> 19) & 0x3   # 11=MPEG1
    layer_idx = (header >> 17) & 0x3     # 01=Layer3
    bitrate_idx = (header >> 12) & 0xF
    if version_idx != 3 or layer_idx != 1:
        return 0.0
    bitrate = _MP3_BITRATES[bitrate_idx] * 1000  # bps
    if bitrate == 0:
        return 0.0
    return (len(data) * 8) / bitrate


class BaseTTS(BasePlugin):
    """TTS 抽象基类。子类实现 ``synthesize(text) -> bytes``（一般是 mp3 或 wav）。

    流式：基类提供默认 ``synthesize_stream``（按句切分后逐句合成），子类如有
    更高效的实现可覆盖。消息 ``tts.synthesize.stream`` → ``tts.audio.stream``。
    """

    kind = "tts"

    @abstractmethod
    def synthesize(self, text: str, **kwargs) -> bytes:
        """合成音频字节。``kwargs`` 可包含 voice/rate/volume 等覆盖参数。"""
        ...

    def synthesize_stream(self, text: str, **kwargs) -> Iterator[tuple[str, bytes]]:
        """流式合成：默认按句切分后逐句调用 ``synthesize`` 并 yield ``(text, audio)``。

        子类若有更高效实现（复用模型上下文、批处理等）可覆盖此方法。
        """
        sents = split_sentences(text)
        if not sents and text and text.strip():
            sents = [text.strip()]
        for sent in sents:
            audio = self._timed_synthesize(sent, **kwargs)
            if audio:
                yield sent, audio

    def _timed_synthesize(self, text: str, **kwargs) -> bytes:
        t0 = time.perf_counter()
        audio = self.synthesize(text, **kwargs)
        elapsed = time.perf_counter() - t0
        self._log_rtf(text, audio, elapsed)
        return audio

    def _log_rtf(self, text: str, audio: bytes, elapsed: float) -> None:
        duration = _get_audio_duration(audio)
        if duration <= 0:
            return
        rtf = elapsed / duration
        if rtf <= 1:
            logger.info("TTS RTF=%.3f (%.1fx real-time) text=%d chars → %.2fs audio in %.2fs",
                        rtf, 1 / rtf, len(text), duration, elapsed)
        else:
            logger.warning("TTS RTF=%.3f (%.1fx real-time) text=%d chars → %.2fs audio in %.2fs — 慢于实时",
                           rtf, 1 / rtf, len(text), duration, elapsed)

    def handle(self, msg: Message) -> Message:
        logger.debug("TTS handle %s", msg.type)
        kwargs = msg.meta.get("kwargs") or {}
        if msg.type == "tts.synthesize":
            audio = self._timed_synthesize(msg.payload, **kwargs)
            return msg.reply("tts.audio", payload=audio)
        if msg.type == "tts.synthesize.stream":
            on_chunk = msg.meta.get("on_chunk")
            chunks: list[tuple[str, bytes]] = []
            for sent, audio in self.synthesize_stream(msg.payload, **kwargs):
                chunks.append((sent, audio))
                if on_chunk is not None:
                    on_chunk(sent, audio)
            return msg.reply("tts.audio.stream", payload=chunks)
        raise ValueError(f"{self.name} 不支持消息类型: {msg.type}")
