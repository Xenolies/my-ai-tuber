"""Microsoft Edge 在线 TTS 接入。

edge-tts 是基于 Edge 浏览器朗读功能的免费 TTS 库，免 API key、音质不错。
内部走 WebSocket 实时合成。
"""
from __future__ import annotations

import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor

import edge_tts

from .base import BaseTTS

logger = logging.getLogger(__name__)

# 流式合成 worker 线程拿不到东西可以退出的哨兵
_END = object()


class EdgeTTS(BaseTTS):
    """Edge TTS 同步包装。

    edge-tts 是 asyncio API；BasePlugin.handle 是同步的，所以把异步调用扔到
    专属子线程的独立 event loop 里跑。**不要** 把 edge-tts 的 async API
    直接 await 到 FastAPI 主 loop 上——edge-tts 内部用了它自己的
    aiohttp session，跨 loop 共享会出问题。
    """

    name = "tts.edge"

    def __init__(
        self,
        voice: str = "zh-CN-XiaoxiaoNeural",
        rate: str = "+0%",
        volume: str = "+0%",
        name: str | None = None,
    ) -> None:
        super().__init__(name)
        self.voice = voice
        self.rate = rate
        self.volume = volume
        # 单 worker 串行：保证一次只有一个 event loop 运行 edge-tts
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="edge-tts")
        # 复用单个 event loop（max_workers=1，无线程安全问题）
        self._loop: asyncio.AbstractEventLoop | None = None

    async def _synthesize_async(self, text: str, voice: str, rate: str, volume: str) -> bytes:
        """edge-tts 原生异步流式接口；把所有 audio chunk 拼成完整 mp3。"""
        communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate, volume=volume)
        chunks: list[bytes] = []
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                chunks.append(chunk["data"])
        audio = b"".join(chunks)
        if not audio:
            raise RuntimeError(
                f"No audio received from EdgeTTS (text_len={len(text)}, voice={voice})"
            )
        return audio

    def _run_in_loop(self, text: str, voice: str, rate: str, volume: str) -> bytes:
        # 复用 loop：max_workers=1 保证只有本线程访问，无需锁
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
        return self._loop.run_until_complete(self._synthesize_async(text, voice, rate, volume))

    def synthesize(self, text: str, **kwargs) -> bytes:
        voice = kwargs.get("voice", self.voice)
        rate = kwargs.get("rate", self.rate)
        volume = kwargs.get("volume", self.volume)
        logger.debug("EdgeTTS 合成: voice=%s text=%.50s...", voice, text)

        max_retries = 2
        last_err: Exception | None = None
        for attempt in range(max_retries):
            try:
                future = self._executor.submit(self._run_in_loop, text, voice, rate, volume)
                return future.result()
            except Exception as e:
                last_err = e
                if attempt < max_retries - 1:
                    logger.debug(
                        "EdgeTTS 第 %d/%d 次失败，1s 后重试: %s",
                        attempt + 1, max_retries, e,
                    )
                    time.sleep(1.0)
        raise last_err  # type: ignore[misc]

    def on_unregister(self) -> None:
        logger.info("EdgeTTS 线程池关闭")
        if self._loop is not None:
            self._loop.close()
            self._loop = None
        # wait=False：进程退出时不阻塞，未完成的合成会被丢弃
        self._executor.shutdown(wait=False)
