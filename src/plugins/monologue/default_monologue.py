"""默认自言自语实现：复用已注册的 LLM + filter。"""
from __future__ import annotations

import logging

from typing import Any

from ...core import Message
from .base import BaseMonologue

logger = logging.getLogger(__name__)

# 默认指令：让 LLM 基于人设说一句独白；明确禁掉 emoji/markdown 与人设硬约束保持一致
_DEFAULT_INSTRUCTION = (
    "你现在独自一人，没人和你说话。请基于自己的人设，"
    "说一句简短的内心独白或闲聊（一两句话即可），"
    "可以是吐槽、感慨、回忆刚才的对话、或者随便说点什么。"
    "保持人设要求的输出格式（情绪用 [tag]，禁止 emoji 与 markdown）。"
)


class DefaultMonologue(BaseMonologue):
    """复用已注册的 LLM + filter 完成自言自语生成。"""

    name = "monologue.default"

    def __init__(
        self,
        instruction: str = _DEFAULT_INSTRUCTION,
        llm_name: str | None = None,
        filter_name: str | None = None,
        name: str | None = None,
    ) -> None:
        super().__init__(name)
        self.instruction = instruction
        # 同 kind 多实现时可指定具体 name；不指定则用第一个
        self.llm_name = llm_name
        self.filter_name = filter_name

    def _resolve(self, kind: str, prefer: str | None):
        """按 kind 找一个插件；prefer 优先，找不到回退到 first。"""
        pm = self.manager
        if pm is None:
            return None
        if prefer:
            try:
                return pm.get(prefer)
            except KeyError:
                pass
        plugins = pm.get_by_kind(kind)
        return plugins[0] if plugins else None

    def _build_prompt(self, history: list[dict]) -> str:
        """把最近对话拼成参考上下文，让独白能回应"刚才说过什么"。"""
        if not history:
            return self.instruction
        lines = ["最近的对话："]
        for turn in history:
            role = turn.get("role", "user")
            content = turn.get("content", "")
            speaker = "用户" if role == "user" else "你"
            lines.append(f"{speaker}：{content}")
        lines.append("")
        lines.append(self.instruction)
        return "\n".join(lines)

    def generate(self, history: list[dict] | None = None, **kwargs) -> dict[str, Any]:
        logger.debug("生成独白 history_size=%s", len(history or []))
        pm = self.manager
        llm = self._resolve("llm", self.llm_name)
        if pm is None or llm is None:
            raise RuntimeError("monologue 需要 PluginManager 与 llm 插件")

        prompt = self._build_prompt(history or [])
        # CLI 调用时通常带 on_delta 看实时打字效果；HTTP 调用一般不带
        on_delta = kwargs.pop("on_delta", None)

        if on_delta is not None:
            llm_msg = Message(
                type="llm.chat.stream",
                payload=prompt,
                source=self.name,
                target=llm.name,
                meta={"on_delta": on_delta, "kwargs": kwargs},
            )
        else:
            llm_msg = Message(
                type="llm.chat",
                payload=prompt,
                source=self.name,
                target=llm.name,
                meta={"kwargs": kwargs} if kwargs else {},
            )
        raw = pm.dispatch(llm_msg).payload or ""

        # 没 filter 也能返回（clean_text 直接等于原文）
        flt = self._resolve("filter", self.filter_name)
        if flt is None:
            return {"raw": raw, "clean_text": raw, "marks": []}

        flt_msg = Message(
            type="filter.process",
            payload=raw,
            source=self.name,
            target=flt.name,
        )
        result = pm.dispatch(flt_msg).payload or {}

        return {
            "raw": raw,
            "clean_text": result.get("clean_text", raw),
            "marks": result.get("marks", []),
        }
