"""测试用 LLM：原样回声，用于不联网时验证插件链路。"""
from __future__ import annotations

import logging

from .base import BaseLLM

logger = logging.getLogger(__name__)


class MockLLM(BaseLLM):
    name = "llm.mock"

    def chat(self, prompt: str, **kwargs) -> str:
        logger.info("MockLLM 对话 prompt_len=%d", len(prompt))
        return f"[MockLLM] 收到「{prompt}」，这是一段模拟回复。"
