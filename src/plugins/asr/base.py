from __future__ import annotations

from abc import abstractmethod

from ...core import BasePlugin, Message


class BaseASR(BasePlugin):
    kind = "asr"

    @abstractmethod
    def transcribe(self, audio: bytes, **kwargs) -> str:
        ...

    def handle(self, msg: Message) -> Message:
        if msg.type != "asr.transcribe":
            raise ValueError(f"{self.name} 不支持消息类型: {msg.type}")
        text = self.transcribe(msg.payload, **(msg.meta.get("kwargs") or {}))
        return msg.reply("asr.text", payload=text)
