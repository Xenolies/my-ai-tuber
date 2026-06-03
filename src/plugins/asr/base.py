"""ASR 插件基类。消息：``asr.transcribe`` → ``asr.text``。

支持两种使用形态（同一个插件可以同时支持）：
  - 被动：``transcribe(audio_bytes) -> str``，喂一段音频拿一段文本
    （/pipeline 上传音频用例）
  - 主动：``set_callback`` + ``start/stop``，长跑监听麦克风、识别完一句推一条文本
    （直播 LiveSession 用例）
"""
from __future__ import annotations

import logging

import threading
from abc import abstractmethod
from typing import Callable

from ...core import BasePlugin, Message

logger = logging.getLogger(__name__)

ASRCallback = Callable[[str], None]


class BaseASR(BasePlugin):
    """ASR 抽象基类。

    主动接口默认未实现：``start`` 抛 ``NotImplementedError``，
    ``stop`` 是 no-op。具体实现（如 WhisperASR）若不支持麦克风长跑可仅实现 transcribe。
    LiveSession 通过检测子类是否覆写了 ``start`` 来决定能否走 ASR 输入源。
    """

    kind = "asr"

    def __init__(self, name: str | None = None) -> None:
        super().__init__(name)
        self._callback: ASRCallback | None = None
        self._muted = threading.Event()

    @abstractmethod
    def transcribe(self, audio: bytes, **kwargs) -> str:
        """被动转写：给一段音频字节，返回一段文本。"""
        ...

    def set_callback(self, callback: ASRCallback | None) -> None:
        """注入文本回调；传 None 解除。由 LiveSession 在 start 时调用。"""
        self._callback = callback

    def start(self) -> None:
        logger.info("ASR 启动监听: %s", self.name)
        """开始监听麦克风、持续识别。默认不支持，子类需覆写。"""
        raise NotImplementedError(f"{self.name} 不支持主动监听麦克风")

    def stop(self) -> None:
        logger.info("ASR 停止监听: %s", self.name)
        """停止监听。默认 no-op；子类按需覆写。"""
        return
    def pause(self) -> None:
        """临时静音：监听线程继续跑，但识别结果不再 _emit；
        子类应在采集环节判断 ``is_muted()`` 主动丢帧，避免 TTS 回声被拼成一句。"""
        self._muted.set()

    def resume(self) -> None:
        """解除静音。"""
        self._muted.clear()

    def is_muted(self) -> bool:
        return self._muted.is_set()

    def _emit(self, text: str) -> None:
        if self._muted.is_set():
            return
        cb = self._callback
        if cb is None or not text:
            return
        try:
            cb(text)
        except Exception:
            pass

    def handle(self, msg: Message) -> Message:
        logger.debug("ASR handle %s", msg.type)
        if msg.type != "asr.transcribe":
            raise ValueError(f"{self.name} 不支持消息类型: {msg.type}")
        text = self.transcribe(msg.payload, **(msg.meta.get("kwargs") or {}))
        return msg.reply("asr.text", payload=text)
