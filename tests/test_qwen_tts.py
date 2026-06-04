"""简单测试 Qwen3-TTS-12Hz-1.7B-Base 语音克隆模型。"""
from __future__ import annotations

import os
import sys
import time
import pytest
import torch
import soundfile as sf

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from qwen_tts import Qwen3TTSModel

MODEL_PATH = os.path.join("models", "tts", "Qwen3-TTS-12Hz-1.7B-Base")
OUTPUT_DIR = os.path.join("tests", "output")
REF_AUDIO_URL = "https://qianwen-res.oss-cn-beijing.aliyuncs.com/Qwen3-TTS-Repo/clone.wav"
REF_TEXT = "Okay. Yeah. I resent you. I love you. I respect you. But you know what? You blew it! And thanks to you."


@pytest.fixture(scope="module")
def model():
    """加载模型（模块级别，复用）。"""
    use_cuda = torch.cuda.is_available()
    print(f"\n设备: {'CUDA' if use_cuda else 'CPU'}")
    t0 = time.time()
    m = Qwen3TTSModel.from_pretrained(
        MODEL_PATH,
        device_map="cuda:0" if use_cuda else "cpu",
        dtype=torch.bfloat16 if use_cuda else torch.float32,
        attn_implementation="sdpa",
    )
    print(f"模型加载耗时: {time.time() - t0:.1f}s")
    return m


@pytest.fixture(scope="module")
def voice_clone_prompt(model):
    """构建 voice clone prompt（模块级别，复用）。"""
    t0 = time.time()
    prompt = model.create_voice_clone_prompt(
        ref_audio=REF_AUDIO_URL,
        ref_text=REF_TEXT,
        x_vector_only_mode=False,
    )
    print(f"Prompt 构建耗时: {time.time() - t0:.1f}s")
    return prompt


def test_chinese_tts(model, voice_clone_prompt):
    """中文语音合成。"""
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    t0 = time.time()
    wavs, sr = model.generate_voice_clone(
        text=["你好，欢迎使用Qwen3语音合成模型，今天天气真不错。"],
        language=["Chinese"],
        voice_clone_prompt=voice_clone_prompt,
    )
    print(f"中文合成耗时: {time.time() - t0:.1f}s")

    wav = wavs[0]
    out_path = os.path.join(OUTPUT_DIR, "test_zh.wav")
    sf.write(out_path, wav, sr)
    print(f"  → {out_path}  ({len(wav)/sr:.2f}s, {sr}Hz)")
    assert len(wav) > 0
    assert sr > 0


def test_english_tts(model, voice_clone_prompt):
    """英文语音合成。"""
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    t0 = time.time()
    wavs, sr = model.generate_voice_clone(
        text=["The quick brown fox jumps over the lazy dog. What a beautiful day!"],
        language=["English"],
        voice_clone_prompt=voice_clone_prompt,
    )
    print(f"英文合成耗时: {time.time() - t0:.1f}s")

    wav = wavs[0]
    out_path = os.path.join(OUTPUT_DIR, "test_en.wav")
    sf.write(out_path, wav, sr)
    print(f"  → {out_path}  ({len(wav)/sr:.2f}s, {sr}Hz)")
    assert len(wav) > 0
    assert sr > 0


def test_batch_tts(model, voice_clone_prompt):
    """中英文批量合成。"""
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    texts = [
        "你好，欢迎使用Qwen3语音合成模型。",
        "The quick brown fox jumps over the lazy dog.",
    ]
    languages = ["Chinese", "English"]
    filenames = ["batch_zh.wav", "batch_en.wav"]

    t0 = time.time()
    wavs, sr = model.generate_voice_clone(
        text=texts,
        language=languages,
        voice_clone_prompt=voice_clone_prompt,
    )
    elapsed = time.time() - t0
    print(f"batch={len(texts)} 合成耗时: {elapsed:.1f}s (平均 {elapsed/len(texts):.1f}s/句)")

    for wav, filename in zip(wavs, filenames):
        out_path = os.path.join(OUTPUT_DIR, filename)
        sf.write(out_path, wav, sr)
        print(f"  → {out_path}  ({len(wav)/sr:.2f}s, {sr}Hz)")
        assert len(wav) > 0

    assert sr > 0