"""TTS 插件基类。消息：``tts.synthesize`` → ``tts.audio``。"""
from __future__ import annotations

from abc import abstractmethod

from ...core import BasePlugin, Message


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
