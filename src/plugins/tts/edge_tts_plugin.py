from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor

import edge_tts

from .base import BaseTTS


class EdgeTTS(BaseTTS):
    name = "tts.edge"

    def __init__(
        self,
        voice: str = "zh-CN-XiaoxiaoNeural",
        rate: str = "+0%",
        volume: str = "+0%",
    ) -> None:
        self.voice = voice
        self.rate = rate
        self.volume = volume
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="edge-tts")

    async def _synthesize_async(self, text: str, voice: str, rate: str, volume: str) -> bytes:
        communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate, volume=volume)
        chunks: list[bytes] = []
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                chunks.append(chunk["data"])
        return b"".join(chunks)

    def _run_in_new_loop(self, text: str, voice: str, rate: str, volume: str) -> bytes:
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(self._synthesize_async(text, voice, rate, volume))
        finally:
            loop.close()

    def synthesize(self, text: str, **kwargs) -> bytes:
        voice = kwargs.get("voice", self.voice)
        rate = kwargs.get("rate", self.rate)
        volume = kwargs.get("volume", self.volume)
        future = self._executor.submit(self._run_in_new_loop, text, voice, rate, volume)
        return future.result()

    def on_unregister(self) -> None:
        self._executor.shutdown(wait=False)
