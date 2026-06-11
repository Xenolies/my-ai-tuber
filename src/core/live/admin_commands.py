"""管理员命令分发组件。

处理 admin 发送的 ``/xxx [arg]`` 命令。
要加新命令只需新增 ``_cmd_<name>`` 方法即可，无需改主流程。
"""
from __future__ import annotations

import logging
from collections import deque
from typing import Any

from ..message import Message
from ..plugin_manager import PluginManager

logger = logging.getLogger(__name__)


class AdminCommandHandler:
    """管理员命令分发器。

    通过构造器注入依赖：
      - ``pm``: PluginManager
      - ``history``: LiveSession._history（可变引用，支持 _cmd_clear_history）
      - ``memory``: MemoryBridge（支持 _cmd_remember / _cmd_forget_all）
    """

    def __init__(
        self,
        pm: PluginManager,
        history: deque[dict],
        memory: Any | None = None,
    ) -> None:
        self._pm = pm
        self._history = history
        self._memory = memory

    def handle(self, text: str, item: dict) -> None:
        """解析 ``/cmd arg`` 并分派到对应 ``_cmd_*`` 方法。

        不识别的命令打 warn 日志后忽略；不会喂给 LLM。
        """
        parts = text[1:].split(None, 1)
        cmd_name = parts[0].lower() if parts else ""
        args = parts[1] if len(parts) > 1 else ""
        logger.info(
            "[live] admin 命令 cmd=%s args=%r from=%s",
            cmd_name, args, item.get("user"),
        )

        handler = getattr(self, f"_cmd_{cmd_name}", None)
        if handler is None:
            logger.warning("[live] 未识别的 admin 命令: /%s", cmd_name)
            return
        try:
            handler(args, item)
        except Exception as e:
            logger.exception("[live] 命令 /%s 执行失败: %s", cmd_name, e)

    # ---- 内置命令 ----

    def _cmd_clear_history(self, args: str, item: dict) -> None:
        self._history.clear()
        logger.info("[live] 历史已清空")

    def _cmd_skip(self, args: str, item: dict) -> None:
        # 本条已在 _process_one 入口被识别为命令并跳过，这里只是把名字注册上
        logger.info("[live] /skip 收到（本条不会进 LLM）")

    def _cmd_remember(self, args: str, item: dict) -> None:
        """``/remember <内容>``：admin 手动写入一条长期记忆。"""
        content = (args or "").strip()
        if not content:
            logger.warning("[live] /remember 缺少内容，已忽略")
            return
        if self._memory is not None:
            self._memory.emit_store_manual(content, item.get("user") or "admin")
            logger.info(
                "[live] /remember 已投递 %d 字 from=%s",
                len(content), item.get("user"),
            )

    def _cmd_forget_all(self, args: str, item: dict) -> None:
        """``/forget_all``：清空长期记忆。慎用。"""
        memory_name = self._pm.first_of_kind("memory")
        if memory_name is None:
            logger.warning("[live] /forget_all 无 memory 插件")
            return
        try:
            out = self._pm.dispatch(Message(
                type="memory.clear",
                payload={},
                source="live",
                target=memory_name,
            ))
            deleted = (out.payload or {}).get("deleted", 0)
            logger.info("[live] /forget_all 已删除 %d 条", deleted)
        except Exception as e:
            logger.warning("[live] /forget_all 失败: %s", e)
