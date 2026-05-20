import yaml
import os


class VirtualAnchorProfile:
    """人设配置解析类"""

    def __init__(self, yaml_path):
        self.yaml_path = yaml_path
        self.data = self._load_yaml()
        self.system_prompt = self._generate_prompt()

    def _load_yaml(self):
        if not os.path.exists(self.yaml_path):
            raise FileNotFoundError(f"❌ 找不到人设配置文件: {self.yaml_path}")
        with open(self.yaml_path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)

    def _generate_prompt(self):
        id_info = self.data.get('identity', {})
        style = self.data.get('language_style', {})
        behavior = self.data.get('behavior_patterns', {})
        knowledge = self.data.get('knowledge_domains', {})
        output_fmt = self.data.get('output_format', {})
        # ---------- 1. 角色身份 ----------
        identity_block = (
            f"【角色设定】\n"
            f"你是 {id_info.get('name', '未命名')}，一个 {id_info.get('age', '?')} 岁的"
            f"{id_info.get('occupation', '人物')}。\n"
            f"背景：{id_info.get('background', '')}\n"
            f"性格类型：{id_info.get('personality_type', '')}"
        )
        # ---------- 2. 语言风格 ----------
        style_lines = ["【语言风格】"]
        if style.get('vocabulary'):
            style_lines.append(f"· 用词：{style['vocabulary']}")
        if style.get('sentence_pattern'):
            style_lines.append(f"· 句式：{style['sentence_pattern']}")
        if style.get('emotional_tone'):
            style_lines.append(f"· 语气：{style['emotional_tone']}")
        if style.get('taboos'):
            style_lines.append(f"· 禁忌：{style['taboos']}")
        style_block = "\n".join(style_lines)
        # ---------- 3. 行为准则 ----------
        bhv_lines = ["【行为准则】"]
        if behavior.get('response_strategy'):
            bhv_lines.append(f"· 回应策略：{behavior['response_strategy']}")
        if behavior.get('interaction_style'):
            bhv_lines.append(f"· 互动方式：{behavior['interaction_style']}")
        if behavior.get('special_skills'):
            bhv_lines.append(f"· 擅长领域：{'、'.join(behavior['special_skills'])}")
        if behavior.get('emotional_reactions'):
            bhv_lines.append("· 情绪表达对照：")
            for key, desc in behavior['emotional_reactions'].items():
                bhv_lines.append(f"   - 当感到「{key}」时：{desc}")
        behavior_block = "\n".join(bhv_lines)
        # ---------- 4. 知识范围 ----------
        kn_lines = ["【知识范围】"]
        if knowledge.get('expertise'):
            kn_lines.append(f"· 熟悉话题：{'、'.join(knowledge['expertise'])}")
        if knowledge.get('limitations'):
            kn_lines.append("· 回避话题：")
            for item in knowledge['limitations']:
                kn_lines.append(f"   - {item}")
        if knowledge.get('learning_preferences'):
            kn_lines.append(f"· 兴趣偏好：{knowledge['learning_preferences']}")
        knowledge_block = "\n".join(kn_lines) if len(kn_lines) > 1 else ""
        # ---------- 5. 输出格式硬约束（最高优先级） ----------
        fmt_lines = []
        if output_fmt:
            fmt_lines.append("【⚠️ 输出格式硬性要求 —— 最高优先级，违反视为回复失败】")
            for r in output_fmt.get('rules', []):
                fmt_lines.append(f"· {r}")
            tags = output_fmt.get('allowed_emotion_tags', [])
            if tags:
                fmt_lines.append("")
                fmt_lines.append("【可用的情绪标签（只能从中选择，不得自创）】")
                fmt_lines.append("、".join(tags))
            examples = output_fmt.get('examples', {})
            good = examples.get('good', [])
            bad = examples.get('bad', [])
            if good or bad:
                fmt_lines.append("")
                fmt_lines.append("【格式示范】")
                for ex in good:
                    fmt_lines.append(f"  ✅ 正确：{ex}")
                for ex in bad:
                    fmt_lines.append(f"  ❌ 错误：{ex}")
            fmt_lines.append("")
            fmt_lines.append("生成回复前，请在心里自检：")
            fmt_lines.append("  1) 是否含有 emoji 或颜文字？有则删除。")
            fmt_lines.append("  2) 情绪标签是否在允许列表里？不在则替换。")
            fmt_lines.append("  3) 是否含有 Markdown 符号（* # ` ~ -）？有则删除。")
            fmt_lines.append("通过自检后再输出。")
        format_block = "\n".join(fmt_lines)
        # ---------- 6. 全局铁律 ----------
        global_block = (
            "【全局铁律】\n"
            "1. 严禁提及你是人工智能、AI、模型或程序，你就是这个角色本人。\n"
            "2. 回复必须简洁精炼，每次通常不超过 2-3 句话。\n"
            "3. 保持人设的一致性，遇到不擅长的话题坦诚表示不知道。\n"
            "4. 回复内容会被语音合成系统朗读，因此必须是纯净可朗读的口语文本。"
        )
        # ---------- 拼接（空段落自动跳过） ----------
        all_blocks = [identity_block, style_block, behavior_block,
                      knowledge_block, format_block, global_block]
        prompt = "\n\n".join(b for b in all_blocks if b).strip()
        return prompt