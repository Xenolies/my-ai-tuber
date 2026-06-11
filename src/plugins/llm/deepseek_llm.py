"""DeepSeek API 接入。OpenAI 兼容协议（``/v1/chat/completions``）。"""
from __future__ import annotations

import json
import logging
import time
from typing import Iterator

import httpx

from .base import BaseLLM

logger = logging.getLogger(__name__)


class DeepSeekLLM(BaseLLM):
    name = "llm.deepseek"

    def __init__(
        self,
        api_base: str = "https://api.deepseek.com",
        api_key: str = "",
        model: str = "deepseek-v4-pro",
        system_prompt: str = "",
        timeout: float = 30.0,
        name: str | None = None,
    ):
        super().__init__(name)
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.model = model
        # 注：deps.py 启动期会用 persona 渲染好的 system_prompt 覆盖这里
        self.system_prompt = system_prompt
        self.timeout = timeout
        self._client: httpx.Client | None = None

    def on_register(self) -> None:
        logger.info("DeepSeek 连接 %s timeout=%.0fs", self.api_base, self.timeout)
        # 分层超时：connect 10s / read+write 用配置值 / pool 5s
        self._client = httpx.Client(
            base_url=self.api_base,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            timeout=httpx.Timeout(
                connect=10.0,
                read=self.timeout,
                write=self.timeout,
                pool=5.0,
            ),
        )

    def on_unregister(self) -> None:
        logger.info("DeepSeek 断开连接")
        if self._client:
            self._client.close()
            self._client = None

    def _build_body(self, prompt: str, kwargs: dict, stream: bool) -> dict:
        """构造 OpenAI 风格请求体。

        若调用方在 ``kwargs["messages"]`` 显式传了完整 messages 数组（含历史），
        会覆盖默认的 [system, user] 结构；用于多轮对话场景。
        """
        messages = []
        if self.system_prompt:
            messages.append({"role": "system", "content": self.system_prompt})
        messages.append({"role": "user", "content": prompt})
        body = {
            "model": kwargs.get("model", self.model),
            "messages": kwargs.get("messages", messages),
            "temperature": kwargs.get("temperature", 0.7),
            "max_tokens": kwargs.get("max_tokens", 1024),
            "stream": stream,
        }
        # 透传 response_format（如 {"type": "json_object"}），用于 JSON 强制输出场景
        rf = kwargs.get("response_format")
        if rf:
            body["response_format"] = rf
        return body

    def chat(self, prompt: str, **kwargs) -> str:
        t0 = time.perf_counter()
        body = self._build_body(prompt, kwargs, stream=False)
        resp = self._client.post("/v1/chat/completions", json=body)
        resp.raise_for_status()
        data = resp.json()
        reply = data["choices"][0]["message"]["content"]
        elapsed = time.perf_counter() - t0
        chars = len(reply)
        logger.info(
            "[llm] 同步完成 %.2fs, %d chars, %.1f chars/s",
            elapsed, chars, chars / elapsed if elapsed > 0 else 0,
        )
        return reply

    def chat_stream(self, prompt: str, **kwargs) -> Iterator[str]:
        """SSE 流式：逐 token 解析 ``data: {...}`` 行。

        记录 TTFT（首 token 延迟）和 token 速率日志。
        """
        t0 = time.perf_counter()
        first_token = True
        token_count = 0
        char_count = 0

        body = self._build_body(prompt, kwargs, stream=True)
        with self._client.stream("POST", "/v1/chat/completions", json=body) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines():
                if not line:
                    continue
                if line.startswith("data:"):
                    line = line[5:].strip()
                if line == "[DONE]":
                    break
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    continue
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                content = delta.get("content")
                if content:
                    if first_token:
                        ttft = time.perf_counter() - t0
                        logger.info("[llm] TTFT=%.3fs (首 token 延迟)", ttft)
                        first_token = False
                    token_count += 1
                    char_count += len(content)
                    yield content

        elapsed = time.perf_counter() - t0
        tps = token_count / elapsed if elapsed > 0 else 0
        cps = char_count / elapsed if elapsed > 0 else 0
        logger.info(
            "[llm] 流式完成 %.2fs, %d tokens (%d chars), %.1f tok/s (%.1f chars/s)",
            elapsed, token_count, char_count, tps, cps,
        )
