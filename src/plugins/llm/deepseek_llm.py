"""DeepSeek API 接入。OpenAI 兼容协议（``/v1/chat/completions``）。"""
from __future__ import annotations

import logging

import json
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
        timeout: float = 60.0,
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
        logger.info("DeepSeek 连接 %s", self.api_base)
        # 共用一个 Client，复用连接池
        self._client = httpx.Client(
            base_url=self.api_base,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            timeout=self.timeout,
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
        body = self._build_body(prompt, kwargs, stream=False)
        resp = self._client.post("/v1/chat/completions", json=body)
        resp.raise_for_status()
        data = resp.json()
        return data["choices"][0]["message"]["content"]

    def chat_stream(self, prompt: str, **kwargs) -> Iterator[str]:
        """SSE 流式：逐 token 解析 ``data: {...}`` 行。"""
        body = self._build_body(prompt, kwargs, stream=True)
        with self._client.stream("POST", "/v1/chat/completions", json=body) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines():
                if not line:
                    continue
                # SSE 协议：内容行以 "data:" 开头
                if line.startswith("data:"):
                    line = line[5:].strip()
                if line == "[DONE]":
                    break
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    # 忽略心跳/注释行
                    continue
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                content = delta.get("content")
                if content:
                    yield content
