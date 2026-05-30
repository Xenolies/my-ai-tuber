"""TTS 插件基类。消息：``tts.synthesize`` → ``tts.audio``。"""
from __future__ import annotations

import re
from abc import abstractmethod
from typing import Iterator

from ...core import BasePlugin, Message

# 切句标点：中英文常见的句末符号。逗号/顿号不算，避免把一句话切得太碎导致 TTS 韵律抖
_SENT_SPLIT_RE = re.compile(r"(?<=[。！？!?\.\n])\s*")
# 单句超过这个字数还没碰到句末符时，按次级标点（逗号/分号/冒号）再切一刀
_MAX_SOFT_CHARS = 60
_SOFT_SPLIT_RE = re.compile(r"(?<=[，,；;：:])\s*")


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


class BaseTTS(BasePlugin):
    """TTS 抽象基类。子类实现 ``synthesize(text) -> bytes``（一般是 mp3）。"""

    kind = "tts"

    @abstractmethod
    def synthesize(self, text: str, **kwargs) -> bytes:
        """合成音频字节。``kwargs`` 可包含 voice/rate/volume 等覆盖参数。"""
        ...

    def handle(self, msg: Message) -> Message:
        if msg.type != "tts.synthesize":
            raise ValueError(f"{self.name} 不支持消息类型: {msg.type}")
        audio = self.synthesize(msg.payload, **(msg.meta.get("kwargs") or {}))
        return msg.reply("tts.audio", payload=audio)
