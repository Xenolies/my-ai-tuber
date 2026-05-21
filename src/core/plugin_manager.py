from __future__ import annotations

import importlib

from .base_plugin import BasePlugin
from .message import Message


class PluginManager:
    def __init__(self):
        self._plugins: dict[str, BasePlugin] = {}

    def register(self, plugin: BasePlugin) -> None:
        if plugin.name in self._plugins:
            raise ValueError(f"插件已注册: {plugin.name}")
        self._plugins[plugin.name] = plugin
        plugin.on_register()

    def unregister(self, name: str) -> None:
        plugin = self._plugins.pop(name, None)
        if plugin:
            plugin.on_unregister()

    def get(self, name: str) -> BasePlugin:
        if name not in self._plugins:
            raise KeyError(f"未注册的插件: {name}")
        return self._plugins[name]

    def get_by_kind(self, kind: str) -> list[BasePlugin]:
        return [p for p in self._plugins.values() if p.kind == kind]

    def dispatch(self, msg: Message) -> Message:
        if not msg.target:
            raise ValueError("消息缺少 target，无法路由")
        return self.get(msg.target).handle(msg)

    def list(self) -> list[str]:
        return list(self._plugins.keys())

    def register_from_config(self, plugin_config: dict) -> None:
        for kind, cfg in plugin_config.items():
            class_path = cfg["class"]
            params = cfg.get("params", {})
            module_path, class_name = class_path.rsplit(".", 1)
            module = importlib.import_module(module_path)
            cls = getattr(module, class_name)
            plugin = cls(**params)
            self.register(plugin)
