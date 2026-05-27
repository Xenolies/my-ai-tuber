"""跨插件通信的统一消息载体。

设计原则：所有插件之间不直接调用，只通过 `Message` 对象通过
`PluginManager.dispatch` 路由；这样新增一个插件 kind 时 core 层完全无感知。
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Message:
    """跨插件通信消息。

    字段约定：
      - type: 消息类型字符串，约定形如 ``{kind}.{动作}``，
        例如 ``llm.chat`` / ``llm.chat.stream`` / ``tts.synthesize``；
        基类用它判断该如何 handle。
      - payload: 消息主体，类型由 type 决定（文本、音频字节、字典等）。
      - source: 发送方插件 name 或 "api" / "main" / "live" 等模块标识。
      - target: 目标插件 name（``{kind}.{impl}``），PluginManager 据此路由。
      - meta: 附加元信息，常用键：
          * ``meta["kwargs"]``: dict，会被透传给底层方法（如 TTS 的 voice、LLM 的 temperature）
          * ``meta["on_delta"]``: callable，仅 ``llm.chat.stream`` 使用，回调增量文本
      - id / ts: 调试与追踪用。
    """

    type: str
    payload: Any = None
    source: str = ""
    target: str = ""
    meta: dict = field(default_factory=dict)
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    ts: float = field(default_factory=time.time)

    def reply(self, type_: str, payload: Any = None, **meta) -> "Message":
        """构造一条回复消息，自动把 source/target 互换并继承原 meta。"""
        return Message(
            type=type_,
            payload=payload,
            source=self.target,
            target=self.source,
            meta={**self.meta, **meta},
        )
