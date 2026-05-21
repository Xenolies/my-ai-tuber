from __future__ import annotations

from abc import abstractmethod
from typing import Any

from ...core import BasePlugin, Message


class BaseFilter(BasePlugin):
    """文本/数据后处理插件基类。

    约定：process(text) 返回任意 dict（由具体实现自描述结构）。
    消息：filter.process → filter.result
    """

    kind = "filter"

    @abstractmethod
    def process(self, text: str, **kwargs) -> dict[str, Any]:
        ...

    def handle(self, msg: Message) -> Message:
        if msg.type != "filter.process":
            raise ValueError(f"{self.name} 不支持消息类型: {msg.type}")
        result = self.process(msg.payload, **(msg.meta.get("kwargs") or {}))
        return msg.reply("filter.result", payload=result)
