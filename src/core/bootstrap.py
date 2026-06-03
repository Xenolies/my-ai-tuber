"""装配 PluginManager 的公共逻辑。

CLI 入口（``src/main.py``）和 FastAPI lifespan（``src/api/deps.py``）都需要：
  1. 读 ``config.yaml`` 的 Plugin 段
  2. 用 ``persona`` 渲染 ``system_prompt`` 并注入到 ``llm.params``
  3. 把 ``allowed_emotion_tags`` 注入到 ``filter.params.allowed_tags``
  4. 构造 PM 并按 Plugin 段装配

抽到这里避免两边逻辑分叉（之前 CLAUDE.md 已经标注过这个技术债）。
"""
from __future__ import annotations

import logging

from .persona import build_system_prompt
from .plugin_manager import PluginManager

logger = logging.getLogger(__name__)


def inject_prompt_and_tags(plugin_cfg: dict, persona: dict) -> str:
    """就地修改 plugin_cfg：把 system_prompt 注入到 llm 段、allowed_tags 注入到 filter 段。

    返回渲染好的 system_prompt（LiveSession 也需要拿来构造）。

    ``plugin_cfg`` 是 ``config.yaml`` 的 ``Plugin`` 段（dict）。
    """
    system_prompt = build_system_prompt(persona)

    llm_section = plugin_cfg.get("llm")
    if llm_section is not None:
        params = llm_section.setdefault("params", {})
        params["system_prompt"] = system_prompt

    filter_section = plugin_cfg.get("filter")
    if filter_section is not None:
        params = filter_section.setdefault("params", {})
        params.setdefault(
            "allowed_tags",
            (persona.get("output_format") or {}).get("allowed_emotion_tags") or [],
        )

    return system_prompt


def build_plugin_manager(plugin_cfg: dict, persona: dict) -> tuple[PluginManager, str]:
    """读 Plugin 段 + persona，装配 PM。

    返回 ``(pm, system_prompt)``——后者供 LiveSession 等上层复用，避免再渲一次。
    """
    logger.info("开始装配插件管理器，kinds=%s", list(plugin_cfg.keys()))
    system_prompt = inject_prompt_and_tags(plugin_cfg, persona)
    pm = PluginManager()
    pm.register_from_config(plugin_cfg)
    logger.info("插件管理器装配完成，已注册: %s", pm.list())
    return pm, system_prompt
