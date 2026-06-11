"""live 子包：LiveSession 的组件拆分。

各组件独立管理自身状态，通过构造器注入依赖，不反向引用 LiveSession。
保持向后兼容：``from src.core.live_session import LiveSession`` 不受影响。
"""
from __future__ import annotations

from .admin_commands import AdminCommandHandler
from .audio_player import AudioPlayer
from .memory_manager import MemoryManager, is_explicit_memory_cmd
from .monologue import MonologueRunner
from .sentence_utils import split_sentences_aggressive, pop_complete_sentences

__all__ = [
    "split_sentences_aggressive",
    "pop_complete_sentences",
    "AudioPlayer",
    "MemoryManager",
    "is_explicit_memory_cmd",
    "MonologueRunner",
    "AdminCommandHandler",
]
