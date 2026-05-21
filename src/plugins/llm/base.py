from __future__ import annotations

from abc import abstractmethod
from typing import Iterator

from ...core import BasePlugin, Message


class BaseLLM(BasePlugin):
    kind = "llm"

    @abstractmethod
    def chat(self, prompt: str, **kwargs) -> str:
        ...

    def chat_stream(self, prompt: str, **kwargs) -> Iterator[str]:
        """默认实现：回退到非流式 chat，整段一次性产出。
        子类可重写为真正的增量产出。"""
        yield self.chat(prompt, **kwargs)

    def handle(self, msg: Message) -> Message:
        kwargs = msg.meta.get("kwargs") or {}
        if msg.type == "llm.chat":
            reply = self.chat(msg.payload, **kwargs)
            return msg.reply("llm.reply", payload=reply)
        if msg.type == "llm.chat.stream":
            on_delta = msg.meta.get("on_delta")
            chunks: list[str] = []
            for delta in self.chat_stream(msg.payload, **kwargs):
                if not delta:
                    continue
                chunks.append(delta)
                if callable(on_delta):
                    on_delta(delta)
            return msg.reply("llm.reply", payload="".join(chunks))
        raise ValueError(f"{self.name} 不支持消息类型: {msg.type}")
