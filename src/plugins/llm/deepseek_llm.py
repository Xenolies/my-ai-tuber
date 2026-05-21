from __future__ import annotations

import json
from typing import Iterator

import httpx

from .base import BaseLLM


class DeepSeekLLM(BaseLLM):
    name = "llm.deepseek"

    def __init__(
        self,
        api_base: str = "https://api.deepseek.com",
        api_key: str = "",
        model: str = "deepseek-v4-pro",
        system_prompt: str = "",
        timeout: float = 60.0,
    ):
        super().__init__()
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.system_prompt = system_prompt
        self.timeout = timeout
        self._client: httpx.Client | None = None

    def on_register(self) -> None:
        self._client = httpx.Client(
            base_url=self.api_base,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            timeout=self.timeout,
        )

    def on_unregister(self) -> None:
        if self._client:
            self._client.close()
            self._client = None

    def _build_body(self, prompt: str, kwargs: dict, stream: bool) -> dict:
        messages = []
        if self.system_prompt:
            messages.append({"role": "system", "content": self.system_prompt})
        messages.append({"role": "user", "content": prompt})
        return {
            "model": kwargs.get("model", self.model),
            "messages": kwargs.get("messages", messages),
            "temperature": kwargs.get("temperature", 0.7),
            "max_tokens": kwargs.get("max_tokens", 1024),
            "stream": stream,
        }

    def chat(self, prompt: str, **kwargs) -> str:
        body = self._build_body(prompt, kwargs, stream=False)
        resp = self._client.post("/v1/chat/completions", json=body)
        resp.raise_for_status()
        data = resp.json()
        return data["choices"][0]["message"]["content"]

    def chat_stream(self, prompt: str, **kwargs) -> Iterator[str]:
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
                    yield content
