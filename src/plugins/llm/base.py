"""LLM 插件基类。消息：``llm.chat`` / ``llm.chat.stream`` → ``llm.reply``。"""
from __future__ import annotations

import logging

from abc import abstractmethod
from typing import Iterator

from ...core import BasePlugin, Message

logger = logging.getLogger(__name__)


class BaseLLM(BasePlugin):
    """LLM 抽象基类。

    子类必须实现 ``chat``；如果支持真正流式，应覆写 ``chat_stream``，
    否则会回退到把整段输出一次性 yield 出来。
    """

    kind = "llm"

    @abstractmethod
    def chat(self, prompt: str, **kwargs) -> str:
        """同步对话，返回整段回复。"""
        ...

    def chat_stream(self, prompt: str, **kwargs) -> Iterator[str]:
        """默认实现：回退到非流式 chat，整段一次性产出。

        子类可重写为真正的增量产出（如 DeepSeek 的 SSE 流式）。
        """
        yield self.chat(prompt, **kwargs)

    def handle(self, msg: Message) -> Message:
        logger.debug("LLM handle %s", msg.type)
        """路由 llm.chat / llm.chat.stream；其他类型抛 ValueError。"""
        kwargs = msg.meta.get("kwargs") or {}
        if msg.type == "llm.chat":
            reply = self.chat(msg.payload, **kwargs)
            return msg.reply("llm.reply", payload=reply)
        if msg.type == "llm.chat.stream":
            # 流式调用方通过 meta["on_delta"] 接收增量；最终 reply.payload 是拼好的全文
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
