"""Monologue 插件基类。消息：``monologue.generate`` → ``monologue.result``。

"自言自语" = CLI 空闲一段时间或 /monologue 主动调用时，让 LLM 基于人设
和最近对话生成一句独白。
"""
from __future__ import annotations

import logging

from abc import abstractmethod
from typing import Any

from ...core import BasePlugin, Message

logger = logging.getLogger(__name__)


class BaseMonologue(BasePlugin):
    """自言自语插件基类。

    约定：``generate(history)`` 返回 dict，至少包含 ``raw / clean_text / marks``。
    """

    kind = "monologue"

    @abstractmethod
    def generate(self, history: list[dict] | None = None, **kwargs) -> dict[str, Any]:
        ...

    def handle(self, msg: Message) -> Message:
        logger.debug("Monologue handle %s", msg.type)
        if msg.type != "monologue.generate":
            raise ValueError(f"{self.name} 不支持消息类型: {msg.type}")
        history = msg.payload or []
        kwargs = msg.meta.get("kwargs") or {}
        result = self.generate(history, **kwargs)
        return msg.reply("monologue.result", payload=result)
