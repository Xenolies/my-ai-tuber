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
# 纯标点/空白片段不单独 flush（如 "..." "——" 等），留待与后续文本合并
_PUNCT_ONLY = re.compile(r"^[\s。！？!?.，,；;：:…—\-——·]+$")
_MIN_FLUSH_CHARS = 2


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
    """低延迟句子提取：逗号即 flush 边界，返回 (完整句列表, 剩余片段)。

    过短的纯标点片段（如 ``...`` ``——``）不会单独 flush，
    会留在剩余片段中等待与后续文本合并，避免 EdgeTTS 收到无法合成的单字符文本。
    """
    if not text or not text.strip():
        return [], ""
    sents = split_sentences_aggressive(text, max_chars=max_chars)
    if not sents:
        return [], ""

    # 过滤纯标点 / 过短片段：它们留在剩余文本中等待合并
    complete: list[str] = []
    remaining_parts: list[str] = []
    for s in sents:
        if len(s) < _MIN_FLUSH_CHARS or _PUNCT_ONLY.match(s):
            remaining_parts.append(s)
        else:
            complete.append(s)

    remaining_extra = "".join(remaining_parts)

    if _AGGRESSIVE_END_RE.search(text.rstrip()):
        # 文本以标点结尾：本次 flush 所有完整句，短标点片段也一并带走
        return complete + remaining_parts, ""
    if not complete:
        # 全是短标点片段：全留在剩余中
        return [], text.rstrip()
    if remaining_extra:
        return complete, remaining_extra
    # 原始逻辑：最后一截不满 max_chars 且不以标点结尾 → 留在剩余
    if len(sents) == 1:
        return (sents, "") if len(sents[0]) >= max_chars else ([], sents[0])
    return (sents, "") if len(sents[-1]) >= max_chars else (sents[:-1], sents[-1])
