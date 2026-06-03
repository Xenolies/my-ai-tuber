"""人设配置加载与 system_prompt 构建。

把 ``config/persona_config.yaml`` 渲染成一段中文 system prompt，
注入到 LLM 插件的 ``system_prompt`` 参数里。
"""
from __future__ import annotations

import logging
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

DEFAULT_PERSONA_PATH = (
    Path(__file__).resolve().parent.parent.parent / "config" / "persona_config.yaml"
)


def load_persona(path: Path | str | None = None) -> dict:
    """读取 persona 配置；未指定路径时使用项目根下默认路径。"""
    p = Path(path) if path else DEFAULT_PERSONA_PATH
    logger.info("加载人设配置: %s", p)
    with open(p, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def build_system_prompt(persona: dict) -> str:
    """把 persona dict 渲染为多行中文 system prompt。

    输入结构（来自 persona_config.yaml）：
      - owner: developer/relationship/admin_commands_note
      - identity: name/age/occupation/background/personality_type
      - permission_awareness: role_hierarchy/admin_interaction/guard_interaction/user_interaction
      - language_style: vocabulary/sentence_pattern/emotional_tone/taboos
      - output_format: rules/allowed_emotion_tags/examples{good,bad}
      - behavior_patterns: response_strategy/interaction_style/special_skills
      - knowledge_domains: expertise/limitations

    缺字段会被静默跳过，不会抛错。
    """
    owner = persona.get("owner", {}) or {}
    identity = persona.get("identity", {}) or {}
    perm = persona.get("permission_awareness", {}) or {}
    style = persona.get("language_style", {}) or {}
    output_fmt = persona.get("output_format", {}) or {}
    behavior = persona.get("behavior_patterns", {}) or {}
    knowledge = persona.get("knowledge_domains", {}) or {}

    lines: list[str] = []

    # 开发者 / 所有者信息
    if owner:
        dev = owner.get("developer", "")
        dev_label = owner.get("developer_label", "开发者")
        relationship = owner.get("relationship", "")
        admin_note = owner.get("admin_commands_note", "")
        if dev:
            lines.append(f"【所有者】你的{dev_label}是 {dev}。{relationship}")
        if admin_note:
            lines.append(admin_note)

    # 基本身份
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

    # 权限感知
    if perm:
        lines.append("【用户权限层级】")
        hierarchy = perm.get("role_hierarchy", "")
        admin_inter = perm.get("admin_interaction", "")
        guard_inter = perm.get("guard_interaction", "")
        user_inter = perm.get("user_interaction", "")
        if hierarchy:
            lines.append(f"- {hierarchy}")
        if admin_inter:
            lines.append(f"- 管理员：{admin_inter}")
        if guard_inter:
            lines.append(f"- 舰长：{guard_inter}")
        if user_inter:
            lines.append(f"- 观众：{user_inter}")

    # 说话风格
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

    # 输出格式硬约束（情绪 tag、禁止 emoji 等由这里指定）
    rules = output_fmt.get("rules") or []
    if rules:
        lines.append("【输出格式硬约束】")
        lines.extend(f"- {r}" for r in rules)

    tags = output_fmt.get("allowed_emotion_tags") or []
    if tags:
        lines.append(f"【允许的情绪标签】{ '、'.join(tags) }")

    # 正反例：给 LLM 看一眼期望的输出形态，对齐效果比单纯写规则好
    examples = output_fmt.get("examples") or {}
    good = examples.get("good") or []
    bad = examples.get("bad") or []
    if good:
        lines.append("【正例】")
        lines.extend(f"- {g}" for g in good)
    if bad:
        lines.append("【反例（禁止这样输出）】")
        lines.extend(f"- {b}" for b in bad)

    # 行为模式
    if behavior:
        if behavior.get("response_strategy"):
            lines.append(f"【应答策略】{behavior['response_strategy']}")
        if behavior.get("interaction_style"):
            lines.append(f"【互动风格】{behavior['interaction_style']}")
        skills = behavior.get("special_skills") or []
        if skills:
            lines.append(f"【擅长】{ '、'.join(skills) }")

    # 知识领域 / 能力边界
    if knowledge:
        expertise = knowledge.get("expertise") or []
        limitations = knowledge.get("limitations") or []
        if expertise:
            lines.append(f"【知识领域】{ '、'.join(expertise) }")
        if limitations:
            lines.append("【边界】")
            lines.extend(f"- {lim}" for lim in limitations)

    return "\n".join(lines)
