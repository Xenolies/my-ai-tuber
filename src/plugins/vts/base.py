"""VTube Studio 插件基类。

VTS 公开 API 走 WebSocket（默认 ws://127.0.0.1:8001），插件作为客户端，
既能读追踪参数也能发命令（表情切换 / 参数注入 / 快捷键触发）。

消息类型：
  - 读：``vts.get_params`` → ``vts.params``
  - 写：``vts.expression.activate`` / ``vts.expression.deactivate`` /
    ``vts.expression.list`` / ``vts.inject_params`` /
    ``vts.hotkey.trigger`` / ``vts.hotkey.list`` → ``vts.command_result``
  - 高层：``vts.emotion.apply`` —— 输入情绪标签，按
    ``config/vts_expression_map.yaml`` 自动选择 hotkey/表情，
    超过 ``expression_duration`` 秒后自动解除表情；``vts.emotion.clear``
    主动撤销当前激活的表情。

快捷键触发比 expression 文件名激活更灵活：VTS 端任何 hotkey（表情/动画/
参数/截图等）只要拿到 hotkeyID 都能触发，不局限于 .exp3.json 文件。
"""
from __future__ import annotations

import logging

import threading
from abc import abstractmethod
from typing import Any

from ...core import BasePlugin, Message
from .expression_mapper import ExpressionMapper, default_mapper

logger = logging.getLogger(__name__)


class BaseVTS(BasePlugin):
    kind = "vts"

    def __init__(self, name: str | None = None) -> None:
        super().__init__(name)
        # 表情自动解除：记录"当前由本插件激活的表情文件名"以及定时器
        self._active_expr: str | None = None
        self._expr_timer: threading.Timer | None = None
        self._expr_lock = threading.Lock()

    # ---- 子类需实现 ----

    @abstractmethod
    def get_current_params(self) -> dict[str, float]:
        """返回最新的面部追踪参数副本（线程安全拷贝）。"""
        ...

    @abstractmethod
    def send_command(self, msg_type: str, data: dict) -> dict:
        """发送命令到 VTube Studio 并等待响应。

        ``msg_type`` 是 VTS 协议的 messageType（如 ``ExpressionActivationRequest``）。
        返回 ``{"success": bool, "data": ...}`` 或 ``{"success": False, "error": ...}``。
        """
        ...

    # ---- 配置访问（子类可覆盖以注入自定义 mapper） ----

    def expression_mapper(self) -> ExpressionMapper:
        """返回当前使用的 mapper；默认走模块级单例（带 mtime 缓存）。"""
        return default_mapper()

    # ---- 高层 emotion 调度 ----

    def apply_emotion(self, tag: str) -> dict:
        logger.debug("VTS 表情应用: tag=%s", tag)
        """根据情绪标签触发 VTS 命令。

        逻辑：
          1. 查 ``vts_expression_map.yaml``：hotkeys.{tag} > mappings.{tag}
          2. 命中 hotkey → ``HotkeyTriggerRequest``
          3. 命中表情文件 → ``ExpressionActivationRequest`` 激活，
             并在 ``expression_duration`` 秒后自动 deactivate
          4. 未配置或显式 null → 跳过（视为"清除当前表情"）

        返回结构：``{"success": bool, "action": "hotkey/expression/skip", ...}``
        """
        mapper = self.expression_mapper()
        res = mapper.resolve(tag)

        if res.kind == "skip":
            # 当前若有激活表情，清除掉
            cleared = self._clear_active_expression()
            return {"success": True, "action": "skip", "tag": tag, "cleared": cleared}

        if res.kind == "hotkey":
            result = self.send_command("HotkeyTriggerRequest", {
                "hotkeyID": res.value,
            })
            return {**result, "action": "hotkey", "tag": tag, "hotkey_id": res.value}

        # res.kind == "expression"
        # 切换前先关掉旧表情，避免叠加（多数 VTS 表情按设计是排他的，但稳妥起见显式清掉）
        self._clear_active_expression()
        result = self.send_command("ExpressionActivationRequest", {
            "expressionFileName": res.value,
            "active": True,
        })
        if result.get("success"):
            duration = mapper.expression_duration()
            self._schedule_auto_clear(res.value, duration)
        return {**result, "action": "expression", "tag": tag, "expression": res.value}

    def clear_emotion(self) -> dict:
        """主动清除当前激活的表情（无关 hotkey；hotkey 类动作由 VTS 自管理）。"""
        cleared = self._clear_active_expression()
        return {"success": True, "action": "clear", "cleared": cleared}

    # ---- 自动解除内部实现 ----

    def _schedule_auto_clear(self, expression_file: str, duration: float) -> None:
        """登记当前表情，并按需起一个 timer 在到期后自动 deactivate。"""
        with self._expr_lock:
            # 取消上一次的 timer（用户连续切表情时不重复触发）
            if self._expr_timer is not None:
                self._expr_timer.cancel()
                self._expr_timer = None
            self._active_expr = expression_file

            if duration <= 0:
                return
            timer = threading.Timer(
                duration,
                self._auto_clear_callback,
                args=(expression_file,),
            )
            timer.daemon = True
            self._expr_timer = timer
            timer.start()

    def _auto_clear_callback(self, expression_file: str) -> None:
        """timer 到期后回调：仅当当前激活的还是这张表情时才清除。"""
        with self._expr_lock:
            if self._active_expr != expression_file:
                # 期间被切换/清除过，timer 已失效
                return
        try:
            self.send_command("ExpressionActivationRequest", {
                "expressionFileName": expression_file,
                "active": False,
            })
        except Exception:
            pass
        with self._expr_lock:
            if self._active_expr == expression_file:
                self._active_expr = None
                self._expr_timer = None

    def _clear_active_expression(self) -> str | None:
        """同步清除当前激活的表情；返回被清除的文件名，若无则返回 None。"""
        with self._expr_lock:
            current = self._active_expr
            if self._expr_timer is not None:
                self._expr_timer.cancel()
                self._expr_timer = None
            self._active_expr = None
        if not current:
            return None
        try:
            self.send_command("ExpressionActivationRequest", {
                "expressionFileName": current,
                "active": False,
            })
        except Exception:
            pass
        return current

    def on_unregister(self) -> None:
        # 退出前停掉 timer，避免主进程退出后 callback 撞到已关闭的连接
        with self._expr_lock:
            if self._expr_timer is not None:
                self._expr_timer.cancel()
                self._expr_timer = None
            self._active_expr = None

    # ---- 消息分发 ----

    def handle(self, msg: Message) -> Message:
        # 读追踪数据：给 /vts/stream 用，需要高频
        if msg.type == "vts.get_params":
            return msg.reply("vts.params", payload=self.get_current_params())

        # 写命令：以下都是封装好的 VTS 协议
        if msg.type == "vts.expression.activate":
            result = self.send_command("ExpressionActivationRequest", {
                "expressionFileName": msg.payload["name"],
                "active": True,
            })
            return msg.reply("vts.command_result", payload=result)

        if msg.type == "vts.expression.deactivate":
            result = self.send_command("ExpressionActivationRequest", {
                "expressionFileName": msg.payload["name"],
                "active": False,
            })
            return msg.reply("vts.command_result", payload=result)

        if msg.type == "vts.expression.list":
            result = self.send_command("ExpressionStateRequest", {
                "details": True,
            })
            return msg.reply("vts.command_result", payload=result)

        # 直接注入任意参数（口型同步备用方案：推 MouthOpenY 等）
        if msg.type == "vts.inject_params":
            payload = msg.payload
            result = self.send_command("InjectParameterDataRequest", {
                "faceFound": payload.get("face_found", True),
                "mode": payload.get("mode", "add"),
                "parameterValues": payload["params"],
            })
            return msg.reply("vts.command_result", payload=result)

        # 触发已绑定的 hotkey：用户先在 VTS 客户端给某个表情/动画绑好快捷键，
        # 然后把 hotkeyID 配进 vts_expression_map.yaml.hotkeys 段。
        if msg.type == "vts.hotkey.trigger":
            result = self.send_command("HotkeyTriggerRequest", {
                "hotkeyID": msg.payload["hotkey_id"],
            })
            return msg.reply("vts.command_result", payload=result)

        # 列出当前模型可用的所有 hotkey（含 hotkeyID/name/type），
        # 供管理后台展示 + 用户填配置时复制 ID
        if msg.type == "vts.hotkey.list":
            result = self.send_command("HotkeysInCurrentModelRequest", {})
            return msg.reply("vts.command_result", payload=result)

        # 列出当前模型的所有 Live2D 参数（含 name/min/max/defaultValue），
        # 供 MotionGenerator 动态构建 LLM 提示词参数清单
        if msg.type == "vts.params.list":
            result = self.send_command("Live2DParameterListRequest", {})
            data = result.get("data") or {}
            params = data.get("parameters") or []
            normalized = []
            for p in params:
                try:
                    normalized.append({
                        "id": p.get("name", ""),
                        "min": float(p.get("min", -30)),
                        "max": float(p.get("max", 30)),
                        "default": float(p.get("defaultValue", 0)),
                    })
                except (TypeError, ValueError):
                    continue
            return msg.reply("vts.command_result", payload={
                "success": result.get("success", bool(normalized)),
                "model_name": data.get("modelName", ""),
                "model_loaded": data.get("modelLoaded", False),
                "parameters": normalized,
            })

        # 高层调度：标签 → yaml 配置 → 具体动作（hotkey 或 expression 自动解除）
        if msg.type == "vts.emotion.apply":
            payload = msg.payload or {}
            tag = payload.get("tag", "") if isinstance(payload, dict) else str(payload)
            result = self.apply_emotion(tag)
            return msg.reply("vts.command_result", payload=result)

        if msg.type == "vts.emotion.clear":
            return msg.reply("vts.command_result", payload=self.clear_emotion())

        # 强制重新加载映射（管理后台保存 yaml 后调用）
        if msg.type == "vts.emotion.reload":
            cfg = self.expression_mapper().reload()
            return msg.reply("vts.command_result", payload={"success": True, "config": cfg})

        raise ValueError(f"{self.name} 不支持消息类型: {msg.type}")
