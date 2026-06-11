"""低延迟切句工具（纯函数，无状态）。

用于 LLM 流式输出时按逗号/句号等边界拆分为可播小句，
配合 TTS 并行合成降低首音延迟。
"""
from __future__ import annotations

import re

# 激进 TTS 切句：逗号即 flush 边界，最大缓冲 20 字强制切分
_SENT_SPLIT_AGGRESSIVE = re.compile(r"(?<=[。！？!?\.\n，,；;：:])\s*")
_AGGRESSIVE_END_RE = re.compile(r"[。！？!?\.，,；;：:]$")
_AGGRESSIVE_MAX_CHARS = 20


def split_sentences_aggressive(
    text: str, max_chars: int = _AGGRESSIVE_MAX_CHARS,
) -> list[str]:
    """低延迟切句：逗号也是 flush 边界，超 max_chars 强制切分。"""
    if not text:
        return []
    out: list[str] = []
    for part in _SENT_SPLIT_AGGRESSIVE.split(text):
        part = part.strip()
        if not part:
            continue
        if len(part) <= max_chars:
            out.append(part)
            continue
        for i in range(0, len(part), max_chars):
            chunk = part[i : i + max_chars].strip()
            if chunk:
                out.append(chunk)
    return out


def pop_complete_sentences(
    text: str, max_chars: int = _AGGRESSIVE_MAX_CHARS,
) -> tuple[list[str], str]:
    """低延迟句子提取：逗号即 flush 边界，返回 (完整句列表, 剩余片段)。"""
    if not text or not text.strip():
        return [], ""
    sents = split_sentences_aggressive(text, max_chars=max_chars)
    if not sents:
        return [], ""
    if _AGGRESSIVE_END_RE.search(text.rstrip()):
        return sents, ""
    if len(sents) == 1:
        return (sents, "") if len(sents[0]) >= max_chars else ([], sents[0])
    return (sents, "") if len(sents[-1]) >= max_chars else (sents[:-1], sents[-1])
