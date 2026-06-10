"""测试 Qwen3-TTS-12Hz-1.7B-Base 语音克隆模型（含 RTF 指标）。"""
from __future__ import annotations

import os
import sys
import time

import pytest
import soundfile as sf
import torch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from qwen_tts import Qwen3TTSModel

MODEL_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "models", "tts", "Qwen3-TTS-12Hz-1.7B-Base"))
OUTPUT_DIR = os.path.join("tests", "output")
REF_AUDIO_URL = "https://qianwen-res.oss-cn-beijing.aliyuncs.com/Qwen3-TTS-Repo/clone.wav"
REF_TEXT = "Okay. Yeah. I resent you. I love you. I respect you. But you know what? You blew it! And thanks to you."

# ---- 可切换的模型加载配置 ----
# dtype: "auto" 表示 CUDA 下用 bfloat16，CPU 下用 float32；也可写死如 torch.float16 / torch.bfloat16 / torch.float32
MODEL_DTYPE: str | torch.dtype = "float16"
# attn 实现: "sdpa" (兼容性好) / "flash_attention_2" (需安装 flash-attn，更快省显存)
ATTN_IMPLEMENTATION = "sdpa"
# torch.compile: 小模型（1.7B）kernel launch overhead 严重，compile 可显著提升 GPU 利用率
USE_TORCH_COMPILE = True

# ---- 生成参数（控制 generate_voice_clone 行为） ----
# 默认 max_new_tokens=2048 对短句浪费严重，调小可减少无效生成
GEN_KWARGS = {
    "max_new_tokens": 600,    # 短句够用即可（约 1s 音频 ≈ 50 tokens @ 12Hz）
    "do_sample": True,
    "temperature": 0.9,
    "top_k": 50,
    "top_p": 1.0,
}


def _resolve_dtype(use_cuda: bool) -> torch.dtype:
    """根据配置解析实际 dtype。"""
    if MODEL_DTYPE != "auto":
        return MODEL_DTYPE if isinstance(MODEL_DTYPE, torch.dtype) else getattr(torch, MODEL_DTYPE)
    return torch.bfloat16 if use_cuda else torch.float32


def _compute_rtf(process_time_s: float, audio_duration_s: float) -> float:
    """计算实时因子（Real-Time Factor）。

    RTF < 1   → 快于实时（适合流式）
    RTF = 1   → 刚好实时
    RTF > 1   → 慢于实时
    """
    return process_time_s / audio_duration_s if audio_duration_s > 0 else float("inf")


def _format_rtf(rtf: float) -> str:
    """格式化 RTF 为可读字符串。"""
    if rtf < 0.1:
        return f"{rtf:.4f} (🚀 极快)"
    elif rtf < 0.5:
        return f"{rtf:.3f} (✅ 良好)"
    elif rtf < 1.0:
        return f"{rtf:.3f} (⚠️ 偏慢，仍可流式)"
    elif rtf == float("inf"):
        return "∞ (无音频)"
    else:
        return f"{rtf:.3f} (❌ 慢于实时)"


def _format_ttfb(ttfb_s: float) -> str:
    """格式化 TTFB（首字节时间）为可读字符串。

    TTFB 指从收到文本到第一块音频可播放的时长。
    当前 generate_voice_clone 为整段生成 API，TTFB ≈ 总耗时；
    接入流式生成后，TTFB 会远小于总耗时。
    """
    ms = ttfb_s * 1000
    if ms < 200:
        return f"{ms:.0f}ms (🚀 可交互)"
    elif ms < 500:
        return f"{ms:.0f}ms (✅ 可接受)"
    elif ms < 1000:
        return f"{ms:.0f}ms (⚠️ 偏慢)"
    else:
        return f"{ms:.0f}ms (❌ 迟缓)"


@pytest.fixture(scope="module")
def model():
    """加载模型（模块级别，复用）。"""
    use_cuda = torch.cuda.is_available()
    print(f"\n设备: {'CUDA' if use_cuda else 'CPU'}")
    t0 = time.time()
    m = Qwen3TTSModel.from_pretrained(
        MODEL_PATH,
        device_map="cuda:0" if use_cuda else "cpu",
        dtype=_resolve_dtype(use_cuda),
        attn_implementation=ATTN_IMPLEMENTATION,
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
    elapsed = time.time() - t0

    wav = wavs[0]
    duration = len(wav) / sr
    rtf = _compute_rtf(elapsed, duration)
    out_path = os.path.join(OUTPUT_DIR, "test_zh.wav")
    sf.write(out_path, wav, sr)
    ttfb = elapsed  # 整段生成，TTFB = 总耗时；流式时可改为首个 chunk 到达时间
    print(f"中文 TTFB: {_format_ttfb(ttfb)} | 总耗时: {elapsed:.2f}s | 音频: {duration:.2f}s | RTF: {_format_rtf(rtf)}")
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
    elapsed = time.time() - t0

    wav = wavs[0]
    duration = len(wav) / sr
    rtf = _compute_rtf(elapsed, duration)
    out_path = os.path.join(OUTPUT_DIR, "test_en.wav")
    sf.write(out_path, wav, sr)
    ttfb = elapsed  # 整段生成，TTFB = 总耗时
    print(f"英文 TTFB: {_format_ttfb(ttfb)} | 总耗时: {elapsed:.2f}s | 音频: {duration:.2f}s | RTF: {_format_rtf(rtf)}")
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
    total_duration = sum(len(w) / sr for w in wavs)
    overall_rtf = _compute_rtf(elapsed, total_duration)
    avg_per_item = elapsed / len(texts)

    print(f"batch={len(texts)} TTFB(avg): {_format_ttfb(avg_per_item)} | "
          f"总耗时: {elapsed:.2f}s | 总音频: {total_duration:.2f}s | "
          f"RTF: {_format_rtf(overall_rtf)} (平均 {avg_per_item:.2f}s/句)")

    for wav, filename in zip(wavs, filenames):
        duration = len(wav) / sr
        out_path = os.path.join(OUTPUT_DIR, filename)
        sf.write(out_path, wav, sr)
        print(f"  → {out_path}  ({duration:.2f}s, {sr}Hz)")
        assert len(wav) > 0

    assert sr > 0