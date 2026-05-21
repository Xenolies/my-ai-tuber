from __future__ import annotations

from pathlib import Path

import yaml

from src.core import PluginManager, build_system_prompt, load_persona

BASE_DIR = Path(__file__).resolve().parent.parent.parent
CONFIG_DIR = BASE_DIR / "config"
CONFIG_PATH = CONFIG_DIR / "config.yaml"
PERSONA_PATH = CONFIG_DIR / "persona_config.yaml"

_pm: PluginManager | None = None


def _load_yaml(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _save_yaml(path: Path, data: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump(data, f, allow_unicode=True, default_flow_style=False)


def get_full_config() -> dict:
    return _load_yaml(CONFIG_PATH)


def get_plugin_config() -> dict:
    return get_full_config().get("Plugin", {})


def get_llm_config() -> dict:
    return get_plugin_config().get("llm", {}).get("params", {})


def get_persona_config() -> dict:
    return load_persona(PERSONA_PATH)


def save_llm_config(data: dict) -> None:
    config = get_full_config()
    config.setdefault("Plugin", {}).setdefault("llm", {})["params"] = data
    _save_yaml(CONFIG_PATH, config)


def save_persona_config(data: dict) -> None:
    _save_yaml(PERSONA_PATH, data)


def init_plugin_manager() -> None:
    global _pm
    config = get_full_config()
    plugin_cfg = config.get("Plugin", {}) or {}

    persona = get_persona_config()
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

    _pm = PluginManager()
    _pm.register_from_config(plugin_cfg)


def get_pm() -> PluginManager:
    if _pm is None:
        raise RuntimeError("PluginManager 未初始化")
    return _pm


def first_plugin_of(pm: PluginManager, kind: str) -> str:
    plugins = pm.get_by_kind(kind)
    if not plugins:
        raise RuntimeError(f"未注册 {kind} 插件")
    return plugins[0].name
