from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from .base import BaseFilter


@dataclass
class EmotionMark:
    tag: str
    offset: int  # 在 clean_text 中的字符位置

    def to_dict(self) -> dict:
        return {"tag": self.tag, "offset": self.offset}


@dataclass
class EmotionEvent:
    """流式输出事件。type 为 'emotion' 或 'text'。"""
    type: str
    tag: str | None = None
    text: str | None = None

    def to_dict(self) -> dict:
        if self.type == "emotion":
            return {"type": "emotion", "tag": self.tag}
        return {"type": "text", "delta": self.text}


_TAG_RE = re.compile(r"\[([^\[\]\n]+)\]")


def _parse(text: str, allowed: set[str] | None) -> tuple[str, list[EmotionMark]]:
    """提取所有合法 [tag]，返回 (clean_text, marks)。
    未通过 allowed 校验的方括号原样保留。"""
    parts: list[str] = []
    marks: list[EmotionMark] = []
    clean_len = 0
    i = 0
    for m in _TAG_RE.finditer(text):
        tag = m.group(1).strip()
        if allowed is not None and tag not in allowed:
            continue
        segment = text[i:m.start()]
        parts.append(segment)
        clean_len += len(segment)
        marks.append(EmotionMark(tag=tag, offset=clean_len))
        i = m.end()
    parts.append(text[i:])
    return "".join(parts), marks


class EmotionStreamer:
    """流式情绪状态机。
    每次 feed(delta) 返回若干 EmotionEvent，保证事件顺序与原文本顺序一致。
    会把可能"卡在标签中间"的尾部字符暂存到下一次。
    """

    def __init__(self, allowed: set[str] | None = None) -> None:
        self.allowed = allowed
        self._buf: str = ""
        self._current_tag: str | None = None

    def feed(self, delta: str) -> list[EmotionEvent]:
        if not delta:
            return []
        self._buf += delta
        return self._drain(final=False)

    def flush(self) -> list[EmotionEvent]:
        return self._drain(final=True)

    @property
    def current_tag(self) -> str | None:
        return self._current_tag

    def _drain(self, final: bool) -> list[EmotionEvent]:
        events: list[EmotionEvent] = []
        i = 0
        buf = self._buf
        n = len(buf)
        while i < n:
            lb = buf.find("[", i)
            if lb == -1:
                # 没有标签起始，剩余全部当文本
                events.append(EmotionEvent(type="text", text=buf[i:]))
                i = n
                break
            # 把 lb 前面的纯文本先吐出
            if lb > i:
                events.append(EmotionEvent(type="text", text=buf[i:lb]))
            rb = buf.find("]", lb + 1)
            if rb == -1:
                # 标签未闭合
                if final:
                    # 流结束了也没等到 ]，把残片当文本吐出
                    events.append(EmotionEvent(type="text", text=buf[lb:]))
                    i = n
                else:
                    # 留作下一次 feed
                    i = lb
                break
            tag = buf[lb + 1:rb].strip()
            if self.allowed is None or tag in self.allowed:
                if tag != self._current_tag:
                    self._current_tag = tag
                    events.append(EmotionEvent(type="emotion", tag=tag))
                # 标签本身不进文本
            else:
                # 不是合法 emotion，原样作为文本
                events.append(EmotionEvent(type="text", text=buf[lb:rb + 1]))
            i = rb + 1
        self._buf = buf[i:]
        return events


class EmotionFilter(BaseFilter):
    """从文本中提取情绪标签 [xx]，输出纯文本 + 标签位置序列。"""

    name = "filter.emotion"

    def __init__(self, allowed_tags: Iterable[str] | None = None) -> None:
        super().__init__()
        self.allowed: set[str] | None = (
            {self._normalize(t) for t in allowed_tags} if allowed_tags else None
        )

    @staticmethod
    def _normalize(tag: str) -> str:
        # 配置里可能写成 "[开心]"，标准化掉外层方括号
        s = tag.strip()
        if s.startswith("[") and s.endswith("]"):
            s = s[1:-1].strip()
        return s

    def process(self, text: str, **kwargs) -> dict[str, Any]:
        clean_text, marks = _parse(text, self.allowed)
        return {
            "clean_text": clean_text,
            "marks": [m.to_dict() for m in marks],
        }

    def make_streamer(self) -> EmotionStreamer:
        return EmotionStreamer(allowed=self.allowed)
