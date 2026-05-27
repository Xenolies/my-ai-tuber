"""LLM 情绪标签 → VTS 表情文件或快捷键的映射读取器。

由 ``config/vts_expression_map.yaml`` 维护映射规则，两条路径并列：

  - ``hotkeys.{tag}: "<hotkeyID>"``：触发对应的 VTS 快捷键（**优先级更高**）
  - ``mappings.{tag}: "21.exp3.json"``：按文件名激活表情（fallback）
  - 任一值为 null：跳过本次命令（用于"平静"清除场景，配合现有
    ExpressionActivationRequest 自动关闭机制）

hotkeys 比 mappings 更灵活：VTS 端任何动作（表情/动画/参数/截图）都能绑 hotkey，
不只是 .exp3.json 文件。推荐用户优先用 hotkey 方案。
"""
from __future__ import annotations

from pathlib import Path

import yaml

DEFAULT_MAPPING_FILE = (
    Path(__file__).resolve().parent.parent.parent.parent / "config" / "vts_expression_map.yaml"
)


def load_mapping(path: str | Path | None = None) -> dict:
    """加载表情映射配置；文件不存在时给出空映射的默认值，避免 LiveSession 报错。"""
    filepath = Path(path) if path else DEFAULT_MAPPING_FILE
    if not filepath.exists():
        return {"hotkeys": {}, "mappings": {}, "expression_duration": 5.0}
    with open(filepath, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def get_hotkey(emotion_tag: str, mapping: dict | None = None) -> str | None:
    """根据情绪标签查找对应的 VTS hotkeyID。

    返回 None 含义同 ``get_expression``：未配置或显式 null，调用方跳过。
    """
    if mapping is None:
        mapping = load_mapping()
    hotkeys = mapping.get("hotkeys") or {}
    if emotion_tag not in hotkeys:
        return None
    return hotkeys[emotion_tag]


def get_expression(emotion_tag: str, mapping: dict | None = None) -> str | None:
    """根据情绪标签查找对应的 VTS 表情文件名。

    返回 None 表示"清除表情"或"未配置该 tag"——调用方据此跳过 VTS 命令。
    """
    if mapping is None:
        mapping = load_mapping()
    mappings = mapping.get("mappings", {})
    if emotion_tag not in mappings:
        return None
    return mappings[emotion_tag]
