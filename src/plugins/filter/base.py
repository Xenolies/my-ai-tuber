"""Filter 插件基类。消息：``filter.process`` → ``filter.result``。

filter 用于对 LLM 文本做后处理，目前主用例是从文本中提取 ``[情绪]`` 标签。
"""
from __future__ import annotations

import logging

from abc import abstractmethod
from typing import Any

from ...core import BasePlugin, Message

logger = logging.getLogger(__name__)


class BaseFilter(BasePlugin):
    """文本/数据后处理插件基类。

    约定：``process(text)`` 返回任意 dict（由具体实现自描述结构，
    如 EmotionFilter 返回 ``{"clean_text", "marks"}``）。
    """

    kind = "filter"

    @abstractmethod
    def process(self, text: str, **kwargs) -> dict[str, Any]:
        ...

    def handle(self, msg: Message) -> Message:
        logger.debug("Filter handle %s", msg.type)
        if msg.type != "filter.process":
            raise ValueError(f"{self.name} 不支持消息类型: {msg.type}")
        result = self.process(msg.payload, **(msg.meta.get("kwargs") or {}))
        return msg.reply("filter.result", payload=result)
