"""测试用 LLM：原样回声，用于不联网时验证插件链路。"""
from __future__ import annotations

from .base import BaseLLM


class MockLLM(BaseLLM):
    name = "llm.mock"

    def chat(self, prompt: str, **kwargs) -> str:
        return f"[MockLLM] 收到「{prompt}」，这是一段模拟回复。"
