"""LLM 情绪标签 → VTS 表情/快捷键的映射读取器。

由 ``config/vts_expression_map.yaml`` 维护映射规则，三段并列：

  - ``hotkeys.{tag}: "<hotkeyID>"``：触发对应的 VTS 快捷键（**优先级最高**）
  - ``mappings.{tag}: "21.exp3.json"``：按文件名激活表情（fallback）
  - ``expression_duration: 5.0``：表情激活后自动解除的秒数；<=0 表示不自动解除
  - 任一值为 null：跳过本次命令（用于"平静"清除场景）

hotkeys 比 mappings 更灵活：VTS 端任何动作（表情/动画/参数/截图）都能绑 hotkey，
不只是 .exp3.json 文件。推荐用户优先用 hotkey 方案。

实现要点：
  - ``ExpressionMapper`` 缓存解析后的配置，按文件 mtime 自动重载，避免每次调用
    都重新 ``yaml.safe_load``；线程安全，可被 VTS 插件后台线程并发访问。
  - 模块级 ``load_mapping`` / ``get_hotkey`` / ``get_expression`` 仍保留，
    内部走默认单例，调用方不必感知缓存机制。
"""
from __future__ import annotations

import logging

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml

logger = logging.getLogger(__name__)

DEFAULT_MAPPING_FILE = (
    Path(__file__).resolve().parent.parent.parent.parent / "config" / "vts_expression_map.yaml"
)

# 解析后的单条规则：("hotkey", "<id>") / ("expression", "21.exp3.json") / ("skip", None)
ResolveKind = Literal["hotkey", "expression", "skip"]


@dataclass(frozen=True)
class Resolution:
    """单个标签的映射结果。

    Attributes:
        kind: ``hotkey`` / ``expression`` / ``skip``
        value: 对应的 hotkeyID 或表情文件名；``skip`` 时为 None
    """
    kind: ResolveKind
    value: str | None


class ExpressionMapper:
    """yaml 映射读取器，按文件 mtime 懒加载并缓存。

    线程安全：``_lock`` 保护 ``_cache`` / ``_mtime`` 的读改写。
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self._path: Path = Path(path) if path else DEFAULT_MAPPING_FILE
        self._cache: dict = {}
        self._mtime: float | None = None
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def load(self, force: bool = False) -> dict:
        """读取并缓存 yaml；按 mtime 自动判断是否需要刷新。

        force=True 时绕过 mtime 检查，强制重读（管理后台保存映射后调用）。
        文件不存在时返回空映射，调用方按"未配置"处理即可。
        """
        with self._lock:
            if not self._path.exists():
                if force or self._cache:
                    self._cache = self._empty()
                    self._mtime = None
                elif not self._cache:
                    self._cache = self._empty()
                return dict(self._cache)

            mtime = self._path.stat().st_mtime
            if not force and self._mtime == mtime and self._cache:
                return dict(self._cache)

            with open(self._path, "r", encoding="utf-8") as f:
                raw = yaml.safe_load(f) or {}
            self._cache = self._normalize(raw)
            self._mtime = mtime
            return dict(self._cache)

    def reload(self) -> dict:
        """强制重读，等价于 ``load(force=True)``。"""
        return self.load(force=True)

    def resolve(self, tag: str) -> Resolution:
        """把情绪标签翻译成具体动作；未配置该 tag 时也按 ``skip`` 处理。

        优先级：hotkeys > mappings > 未配置。任意一段中显式 ``null`` → ``skip``。
        """
        cfg = self.load()
        if not tag:
            return Resolution("skip", None)

        hotkeys = cfg.get("hotkeys") or {}
        if tag in hotkeys:
            val = hotkeys[tag]
            if val is None or val == "":
                return Resolution("skip", None)
            return Resolution("hotkey", str(val))

        mappings = cfg.get("mappings") or {}
        if tag in mappings:
            val = mappings[tag]
            if val is None or val == "":
                return Resolution("skip", None)
            return Resolution("expression", str(val))

        return Resolution("skip", None)

    def expression_duration(self) -> float:
        """表情激活后自动解除的秒数；<=0 视为禁用自动解除。"""
        cfg = self.load()
        try:
            return float(cfg.get("expression_duration") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _empty() -> dict:
        return {"hotkeys": {}, "mappings": {}, "expression_duration": 0.0}

    @staticmethod
    def _normalize(raw: dict) -> dict:
        # 保证三个键都存在，避免调用方再做 None 判断
        return {
            "hotkeys": raw.get("hotkeys") or {},
            "mappings": raw.get("mappings") or {},
            "expression_duration": raw.get("expression_duration") or 0.0,
        }


# 默认单例：模块级 API 都走它
_default_mapper = ExpressionMapper()


def load_mapping(path: str | Path | None = None) -> dict:
    """加载表情映射配置；文件不存在时返回空映射的默认值。

    传 ``path`` 时绕过默认单例，每次都新建解析（用于一次性脚本/测试）。
    """
    if path is not None:
        return ExpressionMapper(path).load(force=True)
    return _default_mapper.load()


def get_hotkey(emotion_tag: str, mapping: dict | None = None) -> str | None:
    """根据情绪标签查找 VTS hotkeyID；显式 null 或未配置都返回 None。"""
    if mapping is not None:
        hotkeys = mapping.get("hotkeys") or {}
        return hotkeys.get(emotion_tag) if emotion_tag in hotkeys else None
    res = _default_mapper.resolve(emotion_tag)
    return res.value if res.kind == "hotkey" else None


def get_expression(emotion_tag: str, mapping: dict | None = None) -> str | None:
    """根据情绪标签查找 VTS 表情文件名；显式 null 或未配置都返回 None。"""
    if mapping is not None:
        mappings = mapping.get("mappings") or {}
        return mappings.get(emotion_tag) if emotion_tag in mappings else None
    res = _default_mapper.resolve(emotion_tag)
    return res.value if res.kind == "expression" else None


def default_mapper() -> ExpressionMapper:
    """供 BaseVTS 等内部模块复用同一缓存实例。"""
    return _default_mapper
