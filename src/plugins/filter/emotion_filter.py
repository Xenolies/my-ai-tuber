"""情绪标签提取 filter。

LLM 输出形如 ``[开心]今天天气真好[平静]，我们出去走走吧``，本插件把它
拆成 ``clean_text=`今天天气真好，我们出去走走吧` `` 与位置序列
``marks=[{"tag":"开心","offset":0}, {"tag":"平静","offset":7}]``。

支持两种使用形态：
  - 一次性：``process(full_text)`` 直接返回字典
  - 流式：``make_streamer()`` 返回状态机，对 LLM 增量逐块 feed，
    保证标签即使被切到两个 chunk 中间也能正确解析（用 buf 暂存可疑尾部）
"""
from __future__ import annotations

import logging

import re
from dataclasses import dataclass
from typing import Any, Iterable

from .base import BaseFilter

logger = logging.getLogger(__name__)


@dataclass
class EmotionMark:
    """一个情绪标签的位置标注。"""
    tag: str
    offset: int  # 在 clean_text 中的字符位置（不含标签本身）

    def to_dict(self) -> dict:
        return {"tag": self.tag, "offset": self.offset}


@dataclass
class EmotionEvent:
    """流式输出事件。``type`` 为 ``emotion`` 或 ``text``。"""
    type: str
    tag: str | None = None
    text: str | None = None

    def to_dict(self) -> dict:
        if self.type == "emotion":
            return {"type": "emotion", "tag": self.tag}
        return {"type": "text", "delta": self.text}


# 标签格式：[内容] 或 【内容】；不允许嵌套方括号
_TAG_RE = re.compile(r"[\[【]([^\[\]【】\n]+)[\]】]")


def _parse(text: str, allowed: set[str] | None) -> tuple[str, list[EmotionMark]]:
    """提取所有合法 ``[tag]``，返回 ``(clean_text, marks)``。

    未通过 allowed 校验的方括号原样保留——避免把非情绪用途的方括号
    （如 ``[1]`` 引用、``[备注]``）误删掉。
    连续相同 tag 只保留第一个（避免重复触发表情切换）。
    """
    parts: list[str] = []
    marks: list[EmotionMark] = []
    clean_len = 0
    i = 0
    last_tag: str | None = None
    for m in _TAG_RE.finditer(text):
        tag = m.group(1).strip()
        # 标签前的纯文本
        segment = text[i:m.start()]
        parts.append(segment)
        clean_len += len(segment)
        if allowed is None or tag in allowed:
            # 合法情绪标签：从 clean_text 移除，记录位置
            if tag != last_tag:
                marks.append(EmotionMark(tag=tag, offset=clean_len))
                last_tag = tag
            # tag 本身不进 clean_text
        else:
            # 非法标签：原样保留方括号文本
            parts.append(text[m.start():m.end()])
            clean_len += m.end() - m.start()
        i = m.end()
    parts.append(text[i:])
    return "".join(parts), marks


class EmotionStreamer:
    """流式情绪状态机。

    每次 ``feed(delta)`` 返回若干 EmotionEvent，保证事件顺序与原文本顺序一致。
    会把可能"卡在标签中间"的尾部字符暂存到下一次（比如某 chunk 末尾是 ``[开``，
    要等到下一 chunk 的 ``心]`` 才能确定）。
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
        """流结束时调用，把缓冲里的残片处理掉。"""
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
            # 查找最近的开括号（半角 [ 或全角 【）
            lb_half = buf.find("[", i)
            lb_full = buf.find("【", i)
            if lb_half == -1 and lb_full == -1:
                # 没有标签起始符，剩余全部当文本吐出
                events.append(EmotionEvent(type="text", text=buf[i:]))
                i = n
                break
            # 选更靠前的那个
            if lb_half == -1:
                lb = lb_full
                is_full = True
            elif lb_full == -1:
                lb = lb_half
                is_full = False
            else:
                if lb_full < lb_half:
                    lb = lb_full
                    is_full = True
                else:
                    lb = lb_half
                    is_full = False
            # 把开括号前面的纯文本先吐出
            if lb > i:
                events.append(EmotionEvent(type="text", text=buf[i:lb]))
            # 寻找对应的闭括号
            close_char = "】" if is_full else "]"
            rb = buf.find(close_char, lb + 1)
            if rb == -1:
                # 标签未闭合
                if final:
                    # 流结束了也没等到闭括号，把残片当文本吐出并清空缓冲
                    events.append(EmotionEvent(type="text", text=buf[lb:]))
                    self._buf = ""
                    return events
                # 留作下一次 feed 续上
                i = lb
                break
            tag = buf[lb + 1:rb].strip()
            if self.allowed is None or tag in self.allowed:
                # 只有切到不同 tag 时才发事件，避免重复触发表情切换
                if tag != self._current_tag:
                    self._current_tag = tag
                    events.append(EmotionEvent(type="emotion", tag=tag))
                # 标签本身不进文本
            else:
                # 不是合法 emotion，原样作为文本（保留 [...] 完整片段）
                events.append(EmotionEvent(type="text", text=buf[lb:rb + len(close_char)]))
            i = rb + len(close_char)
        self._buf = buf[i:]
        return events


class EmotionFilter(BaseFilter):
    """从文本中提取情绪标签 ``[xx]``，输出纯文本 + 标签位置序列。"""

    name = "filter.emotion"

    def __init__(self, allowed_tags: Iterable[str] | None = None, name: str | None = None) -> None:
        super().__init__(name)
        # 预先归一化、转 set 加速命中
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
        logger.debug("EmotionFilter process len=%s", len(text))
        clean_text, marks = _parse(text, self.allowed)
        return {
            "clean_text": clean_text,
            "marks": [m.to_dict() for m in marks],
        }

    def make_streamer(self) -> EmotionStreamer:
        """每次开新流式对话调用一次，得到独立状态机。"""
        return EmotionStreamer(allowed=self.allowed)
