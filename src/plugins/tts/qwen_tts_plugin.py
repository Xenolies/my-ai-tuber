"""Qwen3-TTS 语音克隆插件。

使用 Qwen3-TTS-12Hz-1.7B-Base 等 Base 模型进行 voice clone 合成。
模型在 on_register 时加载到 GPU/CPU，合成时复用已构建的 voice clone prompt。
"""
from __future__ import annotations

import io
import re

import numpy as np
import soundfile as sf
import torch

from .base import BaseTTS

_CN_RE = re.compile(r"[一-鿿]")


def _detect_language(text: str) -> str:
    """简单按是否包含中文字符返回 Chinese 或 English。"""
    return "Chinese" if _CN_RE.search(text) else "English"


class QwenTTS(BaseTTS):
    """Qwen3-TTS Base 模型语音克隆插件。

    参数：
        model_path: 模型目录路径（相对于仓库根目录或绝对路径）
        ref_audio:  参考音频（本地路径 / URL / base64 字符串）
        ref_text:   参考音频对应的文本（ICL 模式必需）
        x_vector_only_mode: 仅用 speaker embedding，不启用 ICL
        device_map: torch 设备映射，如 "cuda:0" / "cpu"
        dtype:      模型精度，默认 CUDA 用 bfloat16，CPU 用 float32
        attn_implementation: 注意力实现，"sdpa" 或 "flash_attention_2"
        language:   默认合成语言，"Auto" 表示按文本自动检测
    """

    name = "tts.qwen"

    def __init__(
        self,
        model_path: str,
        ref_audio: str,
        ref_text: str,
        x_vector_only_mode: bool = False,
        device_map: str = "cuda:0",
        dtype: str | torch.dtype | None = None,
        attn_implementation: str = "sdpa",
        language: str = "Auto",
        name: str | None = None,
    ) -> None:
        super().__init__(name)
        self.model_path = model_path
        self.ref_audio = ref_audio
        self.ref_text = ref_text
        self.x_vector_only_mode = x_vector_only_mode
        self.device_map = device_map
        self.attn_implementation = attn_implementation
        self.default_language = language

        if dtype is None:
            self.dtype: torch.dtype = (
                torch.bfloat16 if device_map.startswith("cuda") else torch.float32
            )
        elif isinstance(dtype, str):
            self.dtype = getattr(torch, dtype)
        else:
            self.dtype = dtype

        self._model = None
        self._prompt = None

    def on_register(self) -> None:
        from qwen_tts import Qwen3TTSModel

        self._model = Qwen3TTSModel.from_pretrained(
            self.model_path,
            device_map=self.device_map,
            dtype=self.dtype,
            attn_implementation=self.attn_implementation,
        )
        self._prompt = self._model.create_voice_clone_prompt(
            ref_audio=self.ref_audio,
            ref_text=self.ref_text,
            x_vector_only_mode=self.x_vector_only_mode,
        )

    def synthesize(self, text: str, **kwargs) -> bytes:
        if self._model is None:
            raise RuntimeError("QwenTTS 模型未加载，请检查 on_register 是否已调用")

        language = kwargs.get("language", self.default_language)
        if language == "Auto":
            language = _detect_language(text)

        # 过滤掉非生成参数，只向 generate_voice_clone 透传未知 kwargs
        gen_kwargs = {
            k: v for k, v in kwargs.items()
            if k not in ("language", "voice", "rate", "volume")
        }

        wavs, sr = self._model.generate_voice_clone(
            text=[text],
            language=[language],
            voice_clone_prompt=self._prompt,
            **gen_kwargs,
        )

        buf = io.BytesIO()
        sf.write(buf, wavs[0], sr, format="WAV")
        return buf.getvalue()

    def on_unregister(self) -> None:
        if self._model is not None:
            del self._model
            self._model = None
            self._prompt = None
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
