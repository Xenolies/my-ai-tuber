from __future__ import annotations

from abc import abstractmethod

from ...core import BasePlugin, Message


class BaseTTS(BasePlugin):
    kind = "tts"

    @abstractmethod
    def synthesize(self, text: str, **kwargs) -> bytes:
        ...

    def handle(self, msg: Message) -> Message:
        if msg.type != "tts.synthesize":
            raise ValueError(f"{self.name} 不支持消息类型: {msg.type}")
        audio = self.synthesize(msg.payload, **(msg.meta.get("kwargs") or {}))
        return msg.reply("tts.audio", payload=audio)
