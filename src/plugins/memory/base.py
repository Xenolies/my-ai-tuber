"""Memory 插件基类。

消息类型契约（target 走具体 memory.{impl}）::

    memory.store  → memory.stored        payload {"id": str}
    memory.recall → memory.hits          payload [{"id","content","score","kind","ts","source_user"}, ...]
    memory.list   → memory.list.result   payload [...]
    memory.update → memory.updated       payload {"id": str}
    memory.delete → memory.deleted       payload {"id": str}
    memory.clear  → memory.cleared       payload {"deleted": int}

kind 字段语义：
  - ``turn``：每轮对话自动写入（user + reply 拼接，经 summarizer 缩成一句）
  - ``manual``：admin ``/remember <内容>`` 命令写入
  - ``auto_pick``：LLM 后处理判断"值得记"后写入
"""
from __future__ import annotations

import logging

from abc import abstractmethod
from typing import Any

from ...core import BasePlugin, Message

logger = logging.getLogger(__name__)


class BaseMemory(BasePlugin):
    """长期记忆插件基类。

    实现方约定：
      - ``store`` 必须写入持久化存储；返回的 id 字符串可用于后续 delete/audit
      - ``recall`` 返回结果按分数降序，阈值过滤后可能为空 list
      - 所有方法都是同步的；高耗时操作（如向量编码、Milvus 检索）由调用方
        放后台线程，handle 本身不做异步包装
    """

    kind = "memory"

    @abstractmethod
    def store(self, content: str, kind: str = "turn", meta: dict | None = None) -> str:
        """写入一条记忆，返回 id；空 id（""）表示被实现方判定为"不值得记"而丢弃。"""
        ...

    @abstractmethod
    def recall(self, query: str, top_k: int = 5, threshold: float = 0.6) -> list[dict]:
        """按相似度召回；threshold 是 [0,1] 区间的分数下限（cosine 归一化后）。"""
        ...

    @abstractmethod
    def list_recent(self, limit: int = 20) -> list[dict]:
        """按写入时间倒序列出最近 N 条，供管理后台查看。"""
        ...

    @abstractmethod
    def clear(self, kind: str | None = None) -> int:
        """删除全部或指定 kind 的记忆，返回删除条数。"""
        ...

    @abstractmethod
    def update(self, memory_id: str, content: str) -> bool:
        """更新单条记忆的文本内容；返回成功与否。"""
        ...

    @abstractmethod
    def delete(self, memory_id: str) -> bool:
        """删除单条记忆；返回成功与否。"""
        ...

    def handle(self, msg: Message) -> Message:
        logger.debug("Memory handle %s", msg.type)
        if msg.type == "memory.store":
            p = msg.payload or {}
            content = p.get("content", "")
            mid = self.store(
                content,
                kind=p.get("kind", "turn"),
                meta=p.get("meta"),
            )
            return msg.reply("memory.stored", payload={"id": mid})

        if msg.type == "memory.recall":
            p = msg.payload or {}
            query = p.get("query", "")
            hits = self.recall(
                query,
                top_k=int(p.get("top_k", 5)),
                threshold=float(p.get("threshold", 0.6)),
            )
            return msg.reply("memory.hits", payload=hits)

        if msg.type == "memory.list":
            p = msg.payload or {}
            return msg.reply(
                "memory.list.result",
                payload=self.list_recent(limit=int(p.get("limit", 20))),
            )

        if msg.type == "memory.clear":
            p = msg.payload or {}
            return msg.reply(
                "memory.cleared",
                payload={"deleted": self.clear(kind=p.get("kind"))},
            )

        if msg.type == "memory.update":
            p = msg.payload or {}
            ok = self.update(
                memory_id=str(p.get("id", "")),
                content=p.get("content", ""),
            )
            return msg.reply("memory.updated", payload={"id": p.get("id"), "ok": ok})

        if msg.type == "memory.delete":
            p = msg.payload or {}
            ok = self.delete(memory_id=str(p.get("id", "")))
            return msg.reply("memory.deleted", payload={"id": p.get("id"), "ok": ok})

        raise ValueError(f"{self.name} 不支持消息类型: {msg.type}")


class NoopMemory(BaseMemory):
    """开发期占位实现：所有写入丢弃、召回返回空。

    用法：在 Milvus 依赖未装好或想临时关掉记忆时，把 config 里 memory 段的
    class 切到这里，不必删掉整段配置。
    """

    name = "memory.noop"

    def store(self, content: str, kind: str = "turn", meta: dict | None = None) -> str:
        return ""

    def recall(self, query: str, top_k: int = 5, threshold: float = 0.6) -> list[dict]:
        return []

    def list_recent(self, limit: int = 20) -> list[dict]:
        return []

    def clear(self, kind: str | None = None) -> int:
        return 0

    def update(self, memory_id: str, content: str) -> bool:
        return False

    def delete(self, memory_id: str) -> bool:
        return False
