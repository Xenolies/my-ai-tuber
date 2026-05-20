from __future__ import annotations

from abc import abstractmethod

from ...core import BasePlugin, Message


class BaseLLM(BasePlugin):
    kind = "llm"

    @abstractmethod
    def chat(self, prompt: str, **kwargs) -> str:
        ...

    def handle(self, msg: Message) -> Message:
        if msg.type != "llm.chat":
            raise ValueError(f"{self.name} 不支持消息类型: {msg.type}")
        reply = self.chat(msg.payload, **(msg.meta.get("kwargs") or {}))
        return msg.reply("llm.reply", payload=reply)
