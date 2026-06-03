"""PluginManager：插件注册表 + 消息分发中枢。

整个进程只持有一个 PM 单例（见 ``src/api/deps.py``）。
"""
from __future__ import annotations

import importlib
import logging

from .base_plugin import BasePlugin
from .message import Message

logger = logging.getLogger(__name__)


class PluginManager:
    """插件注册表与消息分发器。

    使用方式：
      - 启动时调用 ``register_from_config(plugin_cfg)`` 一次性装配所有插件
      - 运行期通过 ``dispatch(msg)`` 按 ``msg.target`` 路由到对应插件
      - 业务代码通过 ``get(name)`` / ``get_by_kind(kind)`` 拿插件实例

    重要约束：
      - ``dispatch`` 是 **同步** 的；FastAPI 路由里必须包 ``asyncio.to_thread``，
        否则会阻塞整个事件循环。
      - 没有错误隔离：插件 ``handle`` 抛异常会原样冒泡到调用方，
        不稳定的插件应在自己 ``handle`` 内做降级。
    """

    def __init__(self):
        self._plugins: dict[str, BasePlugin] = {}

    def register(self, plugin: BasePlugin) -> None:
        """注册一个插件实例；name 冲突会抛 ValueError。"""
        if plugin.name in self._plugins:
            raise ValueError(f"插件已注册: {plugin.name}")
        self._plugins[plugin.name] = plugin
        plugin._manager = self
        plugin.on_register()
        logger.info("插件注册完成: %s (kind=%s)", plugin.name, plugin.kind)

    def unregister(self, name: str) -> None:
        """按 name 移除插件，并触发其 on_unregister。"""
        plugin = self._plugins.pop(name, None)
        if plugin:
            plugin.on_unregister()
            logger.info("插件已注销: %s", name)

    def get(self, name: str) -> BasePlugin:
        if name not in self._plugins:
            raise KeyError(f"未注册的插件: {name}")
        return self._plugins[name]

    def get_by_kind(self, kind: str) -> list[BasePlugin]:
        """返回某 kind 下所有插件；顺序为注册顺序。"""
        return [p for p in self._plugins.values() if p.kind == kind]

    def first_of_kind(self, kind: str, required: bool = False) -> str | None:
        """取该 kind 下"第一个"插件 name。

        - required=False（默认）：没有时返回 None
        - required=True：没有时抛 RuntimeError，路由层会翻译成 HTTP 500
        """
        plugins = self.get_by_kind(kind)
        if plugins:
            return plugins[0].name
        if required:
            raise RuntimeError(f"未注册 {kind} 插件")
        return None

    def dispatch(self, msg: Message) -> Message:
        """按 ``msg.target`` 路由到对应插件的 handle，同步返回响应。"""
        if not msg.target:
            raise ValueError("消息缺少 target，无法路由")
        logger.debug("dispatch %s → %s", msg.type, msg.target)
        return self.get(msg.target).handle(msg)

    def list(self) -> list[str]:
        return list(self._plugins.keys())

    def register_from_config(self, plugin_config: dict) -> None:
        """从 ``config.yaml`` 的 ``Plugin`` 段批量装配。

        每个 kind 段形如::

            llm:
              class: src.plugins.llm.deepseek_llm.DeepSeekLLM
              params: {api_base: ..., api_key: ...}

        ``class`` 使用完整 import 路径，``params`` 透传给构造函数。
        """
        for kind, cfg in plugin_config.items():
            if not isinstance(cfg, dict):
                raise ValueError(
                    f"插件配置 [{kind}] 必须是 dict，实际是 {type(cfg).__name__}"
                )
            class_path = cfg.get("class")
            if not class_path:
                raise ValueError(
                    f"插件配置 [{kind}] 缺少 class 字段（应为完整 import 路径，如 src.plugins.llm.deepseek_llm.DeepSeekLLM）"
                )
            params = cfg.get("params", {})
            module_path, class_name = class_path.rsplit(".", 1)
            try:
                module = importlib.import_module(module_path)
            except ImportError as e:
                raise ImportError(
                    f"无法导入插件模块 [{kind}] {module_path!r}：{e}"
                ) from e
            try:
                cls = getattr(module, class_name)
            except AttributeError as e:
                raise AttributeError(
                    f"模块 {module_path!r} 中找不到插件类 [{kind}] {class_name!r}"
                ) from e
            plugin = cls(**params)
            self.register(plugin)
