"""插件基类。所有 kind 的基类（BaseLLM/BaseTTS/...）都继承自这里。"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod

from .message import Message

logger = logging.getLogger(__name__)


class BasePlugin(ABC):
    """插件抽象基类。

    子类约定：
      - 类属性 ``kind`` 由各 kind 基类（BaseLLM 等）设置，标识插件大类。
      - 类属性 ``name`` 由具体实现设置，格式 ``{kind}.{impl}``，
        例如 ``llm.deepseek`` / ``tts.edge``，用作注册表的唯一键。
      - 生命周期：``__init__`` → ``on_register``（PM 注册后调用，可建外部连接）
        → ``handle`` 处理消息（同步） → ``on_unregister``（释放资源）。
      - ``handle`` 必须按 type 路由并返回 ``Message``，未识别 type 应抛 ValueError。
    """

    name: str = ""
    kind: str = ""

    def __init__(self, name: str | None = None):
        if name:
            self.name = name
        if not self.name:
            raise ValueError(f"{type(self).__name__} 必须指定 name")
        # PluginManager.register 时回填，便于插件之间通过 manager 互相调用
        self._manager = None
        logger.debug("插件初始化: %s", self.name)

    @property
    def manager(self):
        """指向所属 PluginManager；未注册时为 None。"""
        return self._manager

    def on_register(self) -> None:
        """注册完成钩子：建立外部连接、启动后台线程等。默认 no-op。"""
        logger.info("插件注册完成: %s", self.name)

    def on_unregister(self) -> None:
        """注销前钩子：关闭连接、停止线程等。默认 no-op。"""
        logger.info("插件注销: %s", self.name)

    @abstractmethod
    def handle(self, msg: Message) -> Message:
        """处理一条 Message 并返回响应 Message。子类必须实现。"""
        ...
