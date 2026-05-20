from __future__ import annotations

from .base import BaseTTS


class MockTTS(BaseTTS):
    name = "tts.mock"

    def synthesize(self, text: str, **kwargs) -> bytes:
        return f"<AUDIO:{text}>".encode("utf-8")
