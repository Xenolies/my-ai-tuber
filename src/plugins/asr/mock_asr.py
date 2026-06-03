"""测试用 ASR：返回固定字符串，用于不接 Whisper 时验证 /pipeline。"""
from __future__ import annotations

import logging

from .base import BaseASR

logger = logging.getLogger(__name__)


class MockASR(BaseASR):
    name = "asr.mock"

    def transcribe(self, audio: bytes, **kwargs) -> str:
        size = len(audio) if audio else 0
        logger.info("MockASR 转写 audio_size=%d", size)
        return f"（模拟转写：来自 {size} 字节音频的一句话）你好，今天天气不错。"
