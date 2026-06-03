"""弹幕插件基类。消息：``danmaku.start / stop / status``。

与其他 kind 不同，弹幕是 **主动推送源**：
  - ``handle`` 仅响应控制消息
  - 真正的弹幕数据通过 ``set_callback`` 注入的回调向外投递

上层（LiveSession）在启动会话时注入回调，把弹幕事件转换成 LLM 输入。
"""
from __future__ import annotations

import logging

from abc import abstractmethod
from typing import Any, Callable, TypedDict

from ...core import BasePlugin, Message

logger = logging.getLogger(__name__)


class DanmakuEvent(TypedDict, total=False):
    """单条弹幕事件结构。具体实现可在 ``raw`` 里放平台原始字段。

    role 字段由 danmaku 插件在源头打标（见 ``core.permission.Role``），值为字符串
    （``admin`` / ``guard`` / ``sc`` / ``user``），缺省视为 ``user``。下游
    LiveSession 据此排队、prompt 注入身份、前端展示。
    """
    user: str
    uid: int
    text: str
    role: str
    raw: dict[str, Any]


DanmakuCallback = Callable[[DanmakuEvent], None]


class BaseDanmaku(BasePlugin):
    """弹幕源插件基类。

    生命周期：注册时不连接平台，``danmaku.start`` 才连接，避免启动时平台
    宕机阻塞整个服务。LiveSession.stop 时通过 ``danmaku.stop`` 断开。
    """

    kind = "danmaku"

    def __init__(self, name: str | None = None) -> None:
        super().__init__(name)
        self._callback: DanmakuCallback | None = None

    def set_callback(self, callback: DanmakuCallback | None) -> None:
        """注入弹幕事件回调；传 None 解除。"""
        self._callback = callback

    def _emit(self, event: DanmakuEvent) -> None:
        """子类收到弹幕时调用；无回调或异常时静默吃掉，避免拖垮后台线程。"""
        cb = self._callback
        if cb is None:
            return
        try:
            cb(event)
        except Exception:
            pass

    @abstractmethod
    def start(self) -> None:
        logger.info("弹幕源启动: %s", self.name)
        """连接弹幕服务器并开始接收。可能抛连接异常。"""
        ...

    @abstractmethod
    def stop(self) -> None:
        logger.info("弹幕源停止: %s", self.name)
        """断开连接、停止后台线程。需保证可重复调用。"""
        ...

    def status(self) -> dict[str, Any]:
        """供调试展示的状态快照。子类应覆写补充房间号等信息。"""
        return {"running": False}

    def handle(self, msg: Message) -> Message:
        if msg.type == "danmaku.start":
            self.start()
            return msg.reply("danmaku.status", payload=self.status())
        if msg.type == "danmaku.stop":
            self.stop()
            return msg.reply("danmaku.status", payload=self.status())
        if msg.type == "danmaku.status":
            return msg.reply("danmaku.status", payload=self.status())
        raise ValueError(f"{self.name} 不支持消息类型: {msg.type}")
