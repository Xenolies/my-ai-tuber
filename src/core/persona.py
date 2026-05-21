from __future__ import annotations

from pathlib import Path

import yaml

DEFAULT_PERSONA_PATH = (
    Path(__file__).resolve().parent.parent.parent / "config" / "persona_config.yaml"
)


def load_persona(path: Path | str | None = None) -> dict:
    p = Path(path) if path else DEFAULT_PERSONA_PATH
    with open(p, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def build_system_prompt(persona: dict) -> str:
    identity = persona.get("identity", {}) or {}
    style = persona.get("language_style", {}) or {}
    output_fmt = persona.get("output_format", {}) or {}
    behavior = persona.get("behavior_patterns", {}) or {}
    knowledge = persona.get("knowledge_domains", {}) or {}

    lines: list[str] = []

    name = identity.get("name", "")
    age = identity.get("age", "")
    occupation = identity.get("occupation", "")
    background = identity.get("background", "")
    ptype = identity.get("personality_type", "")
    lines.append(f"你是{name}，{age}岁，{occupation}。")
    if background:
        lines.append(f"性格背景：{background}")
    if ptype:
        lines.append(f"人格类型：{ptype}")

    if style:
        lines.append("【说话风格】")
        if style.get("vocabulary"):
            lines.append(f"- 用词：{style['vocabulary']}")
        if style.get("sentence_pattern"):
            lines.append(f"- 句式：{style['sentence_pattern']}")
        if style.get("emotional_tone"):
            lines.append(f"- 语气：{style['emotional_tone']}")
        if style.get("taboos"):
            lines.append(f"- 禁忌：{style['taboos']}")

    rules = output_fmt.get("rules") or []
    if rules:
        lines.append("【输出格式硬约束】")
        lines.extend(f"- {r}" for r in rules)

    tags = output_fmt.get("allowed_emotion_tags") or []
    if tags:
        lines.append(f"【允许的情绪标签】{ '、'.join(tags) }")

    examples = output_fmt.get("examples") or {}
    good = examples.get("good") or []
    bad = examples.get("bad") or []
    if good:
        lines.append("【正例】")
        lines.extend(f"- {g}" for g in good)
    if bad:
        lines.append("【反例（禁止这样输出）】")
        lines.extend(f"- {b}" for b in bad)

    if behavior:
        if behavior.get("response_strategy"):
            lines.append(f"【应答策略】{behavior['response_strategy']}")
        if behavior.get("interaction_style"):
            lines.append(f"【互动风格】{behavior['interaction_style']}")
        skills = behavior.get("special_skills") or []
        if skills:
            lines.append(f"【擅长】{ '、'.join(skills) }")

    if knowledge:
        expertise = knowledge.get("expertise") or []
        limitations = knowledge.get("limitations") or []
        if expertise:
            lines.append(f"【知识领域】{ '、'.join(expertise) }")
        if limitations:
            lines.append("【边界】")
            lines.extend(f"- {lim}" for lim in limitations)

    return "\n".join(lines)
