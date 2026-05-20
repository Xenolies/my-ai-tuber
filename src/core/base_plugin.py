from __future__ import annotations

from abc import ABC, abstractmethod

from .message import Message


class BasePlugin(ABC):
    name: str = ""
    kind: str = ""

    def __init__(self, name: str | None = None):
        if name:
            self.name = name
        if not self.name:
            raise ValueError(f"{type(self).__name__} 必须指定 name")

    def on_register(self) -> None:
        pass

    def on_unregister(self) -> None:
        pass

    @abstractmethod
    def handle(self, msg: Message) -> Message:
        ...
