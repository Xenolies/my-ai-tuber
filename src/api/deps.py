"""API 层依赖注入与全局状态。

整个进程持有两个单例：
  - ``_pm``: PluginManager
  - ``_live``: LiveSession

由 ``init_plugin_manager()`` 在 FastAPI lifespan 启动时构造，``shutdown()``
退出时停掉直播。所有路由通过 ``get_pm()`` / ``get_live()`` 取实例。

配置 IO（YAML 读写）也集中在这里，路由层不直接读盘——这样改存储后端
（如换成 sqlite）只用动一个文件。
"""
from __future__ import annotations

import logging
from pathlib import Path

import yaml
from fastapi import HTTPException

from src.core import PluginManager, LiveSession, build_plugin_manager, load_persona

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent.parent
CONFIG_DIR = BASE_DIR / "config"
CONFIG_PATH = CONFIG_DIR / "config.yaml"
PERSONA_PATH = CONFIG_DIR / "persona_config.yaml"

_pm: PluginManager | None = None
_live: LiveSession | None = None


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
    """写回 LLM params；保留其他段不动。"""
    config = get_full_config()
    config.setdefault("Plugin", {}).setdefault("llm", {})["params"] = data
    _save_yaml(CONFIG_PATH, config)


def save_persona_config(data: dict) -> None:
    _save_yaml(PERSONA_PATH, data)


def get_danmaku_config() -> dict:
    """返回 Plugin.danmaku.params；用于 /config/danmaku GET。"""
    return get_plugin_config().get("danmaku", {}).get("params", {}) or {}


def save_danmaku_config(data: dict) -> None:
    """写回 Plugin.danmaku.params；保留 class 不动。"""
    config = get_full_config()
    section = config.setdefault("Plugin", {}).setdefault("danmaku", {})
    # 没设过 class 时给个默认（B 站实现）
    section.setdefault("class", "src.plugins.danmaku.bilibili.BilibiliDanmaku")
    section["params"] = data
    _save_yaml(CONFIG_PATH, config)


def get_live_section() -> dict:
    """返回顶层 LiveSession 段（含 audio_output_device 等）。"""
    return get_full_config().get("LiveSession", {}) or {}


def save_live_section(data: dict) -> None:
    config = get_full_config()
    config["LiveSession"] = data
    _save_yaml(CONFIG_PATH, config)


def get_asr_config() -> dict:
    """返回 Plugin.asr 完整段（含 class + params），便于切换 mock/whisper。"""
    return get_plugin_config().get("asr", {}) or {}


def save_asr_config(data: dict) -> None:
    """写回 Plugin.asr 完整段。data 形如 ``{class: ..., params: {...}}``。"""
    config = get_full_config()
    config.setdefault("Plugin", {})["asr"] = data
    _save_yaml(CONFIG_PATH, config)


def get_monologue_config() -> dict:
    """返回顶层 Monologue 段。"""
    return get_full_config().get("Monologue", {}) or {}


def save_monologue_config(data: dict) -> None:
    config = get_full_config()
    config["Monologue"] = data
    _save_yaml(CONFIG_PATH, config)


def get_memory_config() -> dict:
    """返回顶层 Memory 段（短期窗口 + 长期记忆运行参数，不含 milvus 插件 params）。"""
    return get_full_config().get("Memory", {}) or {}


def save_memory_config(data: dict) -> None:
    config = get_full_config()
    config["Memory"] = data
    _save_yaml(CONFIG_PATH, config)


def get_motion_config() -> dict:
    """返回顶层 Motion 段（MotionGenerator 独立 LLM 配置）。"""
    return get_full_config().get("Motion", {}) or {}


def save_motion_config(data: dict) -> None:
    config = get_full_config()
    config["Motion"] = data
    _save_yaml(CONFIG_PATH, config)


def init_plugin_manager() -> None:
    """启动期一次性装配 PM 与 LiveSession。

    流程：
      1) 读 config.yaml + persona.yaml
      2) 调用 build_plugin_manager 装配（内部完成 system_prompt 与 allowed_tags 注入）
      3) 构造 LiveSession 单例（不自动启动输入源）
      4) 如果 ``Monologue.enabled = true``，调用 ``start_monologue()`` 拉起独立线程
         ——此时即便没接弹幕/ASR，自言自语也能独立工作
    """
    global _pm, _live
    logger.info("初始化 PluginManager & LiveSession...")
    config = get_full_config()
    plugin_cfg = config.get("Plugin", {}) or {}

    persona = get_persona_config()
    _pm, system_prompt = build_plugin_manager(plugin_cfg, persona)

    live_cfg = config.get("LiveSession", {}) or {}
    mono_cfg = config.get("Monologue", {}) or {}
    mem_cfg = config.get("Memory", {}) or {}
    motion_cfg = config.get("Motion", {}) or {}
    # 短期窗口默认 6 轮；长期记忆默认关，需手动开启
    history_turns = int(mem_cfg.get("history_turns", live_cfg.get("history_turns", 6)))
    memory_enabled = bool(mem_cfg.get("enabled", False)) and (
        plugin_cfg.get("memory") is not None
    )
    _live = LiveSession(
        _pm,
        system_prompt=system_prompt,
        motion_config=motion_cfg,
        motion_refresh_seconds=float(motion_cfg.get("motion_refresh_seconds", 3.0)),
        audio_output_device=live_cfg.get("audio_output_device"),
        monologue_enabled=bool(mono_cfg.get("enabled", False)),
        monologue_idle_seconds=float(mono_cfg.get("idle_seconds", 30)),
        monologue_jitter_seconds=float(mono_cfg.get("jitter_seconds", 10)),
        monologue_history_size=int(mono_cfg.get("history_size", 3)),
        history_turns=history_turns,
        memory_enabled=memory_enabled,
        memory_top_k=int(mem_cfg.get("recall_top_k", 5)),
        memory_threshold=float(mem_cfg.get("recall_threshold", 0.6)),
        memory_max_chars=int(mem_cfg.get("recall_max_chars", 600)),
        memory_refresh_on_turn=bool(mem_cfg.get("recall_refresh_on_turn", True)),
        memory_auto_pick_enabled=bool(mem_cfg.get("auto_pick_enabled", False)),
        memory_data_dir=str(mem_cfg.get("data_dir", "data/memory")),
        memory_compress_after_turns=int(mem_cfg.get("l2_compress_after_turns", 20)),
        memory_promotion_min_age_days=float(mem_cfg.get("l2_promotion_min_age_days", 1.0)),
    )

    # 自言自语：与输入源解耦，按配置独立启动
    if bool(mono_cfg.get("enabled", False)) and plugin_cfg.get("monologue") is not None:
        try:
            _live.start_monologue()
        except Exception as e:
            # 启动失败不致命：用户后续可通过 /monologue/start 重试
            logger.warning("自言自语自动启动失败: %s", e)


def get_pm() -> PluginManager:
    if _pm is None:
        raise RuntimeError("PluginManager 未初始化")
    return _pm


def get_live() -> LiveSession:
    if _live is None:
        raise RuntimeError("LiveSession 未初始化")
    return _live


def shutdown() -> None:
    """lifespan 退出时调用：停掉直播 + 卸载插件 + 关闭 GPT-SoVITS 等后台子进程。"""
    global _pm, _live
    logger.info("正在关闭服务...")
    if _live is not None:
        try:
            _live.stop_monologue()
        except Exception as e:
            logger.warning("停止自言自语异常: %s", e)
        try:
            _live.stop()
        except Exception as e:
            logger.warning("停止 LiveSession 异常: %s", e)

    # 卸载所有插件，触发 on_unregister（关闭 HTTP 连接、终止子进程等）
    if _pm is not None:
        for name in list(_pm._plugins.keys()):
            try:
                _pm.unregister(name)
            except Exception as e:
                logger.warning("卸载插件 %s 异常: %s", name, e)

    logger.info("服务关闭完成")


def reload() -> dict:
    """热重载：重新读取配置文件，重建 PluginManager 和 LiveSession。

    流程：
      1) 停掉当前 monologue + live session
      2) 卸载旧 PluginManager 中所有插件（触发 on_unregister 释放资源）
      3) 重读 config.yaml + persona.yaml
      4) 重建 PM + LiveSession
      5) 若配置里 monologue.enabled=true 则自动拉起

    返回新配置摘要。注意：正在排队的输入会丢失（队列清空）。
    """
    global _pm, _live
    logger.info("[reload] 开始热重载配置...")

    # 1) 停掉当前运行中的一切
    if _live is not None:
        try:
            _live.stop_monologue()
        except Exception as e:
            logger.warning("[reload] 停止自言自语异常: %s", e)
        try:
            _live.stop()
        except Exception as e:
            logger.warning("[reload] 停止 LiveSession 异常: %s", e)

    # 2) 卸载旧插件
    if _pm is not None:
        for name in list(_pm._plugins.keys()):
            try:
                _pm.unregister(name)
            except Exception as e:
                logger.warning("[reload] 卸载插件 %s 异常: %s", name, e)

    # 3) 重建
    config = get_full_config()
    plugin_cfg = config.get("Plugin", {}) or {}
    persona = get_persona_config()
    _pm, system_prompt = build_plugin_manager(plugin_cfg, persona)

    live_cfg = config.get("LiveSession", {}) or {}
    mono_cfg = config.get("Monologue", {}) or {}
    mem_cfg = config.get("Memory", {}) or {}
    motion_cfg = config.get("Motion", {}) or {}
    history_turns = int(mem_cfg.get("history_turns", live_cfg.get("history_turns", 6)))
    memory_enabled = bool(mem_cfg.get("enabled", False)) and (
        plugin_cfg.get("memory") is not None
    )
    _live = LiveSession(
        _pm,
        system_prompt=system_prompt,
        motion_config=motion_cfg,
        motion_refresh_seconds=float(motion_cfg.get("motion_refresh_seconds", 3.0)),
        audio_output_device=live_cfg.get("audio_output_device"),
        monologue_enabled=bool(mono_cfg.get("enabled", False)),
        monologue_idle_seconds=float(mono_cfg.get("idle_seconds", 30)),
        monologue_jitter_seconds=float(mono_cfg.get("jitter_seconds", 10)),
        monologue_history_size=int(mono_cfg.get("history_size", 3)),
        history_turns=history_turns,
        memory_enabled=memory_enabled,
        memory_top_k=int(mem_cfg.get("recall_top_k", 5)),
        memory_threshold=float(mem_cfg.get("recall_threshold", 0.6)),
        memory_max_chars=int(mem_cfg.get("recall_max_chars", 600)),
        memory_refresh_on_turn=bool(mem_cfg.get("recall_refresh_on_turn", True)),
        memory_auto_pick_enabled=bool(mem_cfg.get("auto_pick_enabled", False)),
        memory_data_dir=str(mem_cfg.get("data_dir", "data/memory")),
        memory_compress_after_turns=int(mem_cfg.get("l2_compress_after_turns", 20)),
        memory_promotion_min_age_days=float(mem_cfg.get("l2_promotion_min_age_days", 1.0)),
    )

    # 4) 自言自语自动拉起
    if bool(mono_cfg.get("enabled", False)) and plugin_cfg.get("monologue") is not None:
        try:
            _live.start_monologue()
        except Exception as e:
            logger.warning("[reload] 自言自语自动启动失败: %s", e)

    logger.info("[reload] 热重载完成")
    return {
        "plugins": list(_pm._plugins.keys()),
        "monologue_running": _live._mono.running,
    }


def first_plugin_of(pm: PluginManager, kind: str) -> str:
    """取该 kind 下"第一个"插件 name；没有时抛 RuntimeError。

    薄包装，统一委托给 PluginManager.first_of_kind(required=True)。保留这个
    函数是因为 router 里 from ..deps import first_plugin_of 已经普及。
    """
    return pm.first_of_kind(kind, required=True)


def safe_first(pm: PluginManager, kind: str) -> str:
    """供 router 用：把 first_plugin_of 的 RuntimeError 翻译成 HTTP 500。

    各 router 之前各自复制了一份本函数；统一到这里避免分叉。
    """
    try:
        return first_plugin_of(pm, kind)
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))
