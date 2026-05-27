"""VTube Studio 插件基类。

VTS 公开 API 走 WebSocket（默认 ws://127.0.0.1:8001），插件作为客户端，
既能读追踪参数也能发命令（表情切换 / 参数注入 / 快捷键触发）。

消息类型：
  - 读：``vts.get_params`` → ``vts.params``
  - 写：``vts.expression.activate`` / ``vts.expression.deactivate`` /
    ``vts.expression.list`` / ``vts.inject_params`` /
    ``vts.hotkey.trigger`` / ``vts.hotkey.list`` → ``vts.command_result``

快捷键触发比 expression 文件名激活更灵活：VTS 端任何 hotkey（表情/动画/
参数/截图等）只要拿到 hotkeyID 都能触发，不局限于 .exp3.json 文件。
"""
from __future__ import annotations

from abc import abstractmethod

from ...core import BasePlugin, Message


class BaseVTS(BasePlugin):
    kind = "vts"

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

        raise ValueError(f"{self.name} 不支持消息类型: {msg.type}")
