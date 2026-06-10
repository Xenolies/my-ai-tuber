"""Qwen3-TTS 语音克隆插件。

使用 Qwen3-TTS-12Hz-1.7B-Base 等 Base 模型进行 voice clone 合成。
模型在 on_register 时加载到 GPU/CPU，合成时复用已构建的 voice clone prompt。
"""
from __future__ import annotations

import io
import logging
import os
import re
import time
from typing import Iterator

import soundfile as sf
import torch

from .base import BaseTTS, split_sentences

logger = logging.getLogger(__name__)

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
        dtype:      模型精度，默认 float16，支持 torch dtype 字符串（如 "bfloat16"）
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
            self.dtype: torch.dtype = torch.float16
        elif isinstance(dtype, str):
            self.dtype = getattr(torch, dtype)
        else:
            self.dtype = dtype

        self._model = None
        self._prompt = None

    def on_register(self) -> None:
        logger.info("加载 Qwen3-TTS 模型: %s", self.model_path)
        from qwen_tts import Qwen3TTSModel

        # 转为绝对路径，避免 Windows 反斜杠被 HF 误判为 repo id
        model_path = os.path.abspath(os.path.join(self.model_path))

        self._model = Qwen3TTSModel.from_pretrained(
            model_path,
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

        gen_kwargs = self._filter_gen_kwargs(kwargs)
        return self._synth_one(text, language, gen_kwargs)

    def synthesize_stream(self, text: str, **kwargs) -> Iterator[tuple[str, bytes]]:
        """按句流式合成：复用已构建的 voice clone prompt 与过滤后的 gen_kwargs，
        逐句调用底层 ``generate_voice_clone`` 并 yield ``(句子, wav 字节)``。

        相比基类默认实现，省去每句重复构造 gen_kwargs / 语言检测的开销；
        语言固定为 Auto 时会按句单独检测，混合中英时更稳。
        """
        if self._model is None:
            raise RuntimeError("QwenTTS 模型未加载，请检查 on_register 是否已调用")

        sents = split_sentences(text)
        if not sents and text and text.strip():
            sents = [text.strip()]
        if not sents:
            return

        default_lang = kwargs.get("language", self.default_language)
        gen_kwargs = self._filter_gen_kwargs(kwargs)

        for sent in sents:
            lang = _detect_language(sent) if default_lang == "Auto" else default_lang
            t0 = time.perf_counter()
            audio = self._synth_one(sent, lang, gen_kwargs)
            self._log_rtf(sent, audio, time.perf_counter() - t0)
            if audio:
                yield sent, audio

    @staticmethod
    def _filter_gen_kwargs(kwargs: dict) -> dict:
        # 过滤掉非生成参数，只向 generate_voice_clone 透传未知 kwargs
        return {
            k: v for k, v in kwargs.items()
            if k not in ("language", "voice", "rate", "volume")
        }

    def _synth_one(self, text: str, language: str, gen_kwargs: dict) -> bytes:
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
        logger.info("卸载 Qwen3-TTS 模型")
        if self._model is not None:
            del self._model
            self._model = None
            self._prompt = None
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
