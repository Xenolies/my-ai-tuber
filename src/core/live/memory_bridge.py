"""记忆桥接组件：长期记忆的存储/召回/上下文渲染。

从 LiveSession 拆分出来，封装所有与 memory 插件的交互：
  - 显式记忆指令检测
  - 回合记忆写入（turn / manual / auto_pick）
  - 异步召回缓存刷新
  - LLM 上下文中的记忆块渲染
"""
from __future__ import annotations

import logging
import re
import threading
from typing import Any

from ..message import Message
from ..plugin_manager import PluginManager

logger = logging.getLogger(__name__)

# 匹配用户显式要求记忆的指令（记住 / 记下 / 别忘了 等）
_MEMORY_CMD_RE = re.compile(
    r"记(?:住|一下|下来|着|好了|牢|得|了)"
    r"|别忘了|不要忘|帮我记|帮忙记|给[你我]记"
    r"|记到.*记忆|存到.*记忆|写进.*记忆"
)


def is_explicit_memory_cmd(text: str) -> bool:
    """检测用户是否明确要求记忆（如"记住 X""别忘了 Y"）。"""
    return bool(_MEMORY_CMD_RE.search(text))


class MemoryBridge:
    """长期记忆桥接：存储 / 召回 / 上下文渲染。

    不持有 LiveSession 引用；所有需要的外部数据（system_prompt、history）
    由调用方通过方法参数传入。
    """

    def __init__(
        self,
        pm: PluginManager,
        enabled: bool = False,
        top_k: int = 5,
        threshold: float = 0.6,
        max_chars: int = 600,
        refresh_on_turn: bool = True,
        auto_pick_enabled: bool = False,
    ) -> None:
        self._pm = pm
        self._enabled = bool(enabled)
        self._top_k = int(top_k)
        self._threshold = float(threshold)
        self._max_chars = int(max_chars)
        self._refresh_on_turn = bool(refresh_on_turn)
        self._auto_pick_enabled = bool(auto_pick_enabled)
        # 缓存读多写少：用 RLock；写线程独占快照替换
        self._cache: list[dict] = []
        self._cache_lock = threading.RLock()
        # 同时只允许一个召回任务在跑，避免高频对话时堆任务
        self._refresh_inflight = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def auto_pick_enabled(self) -> bool:
        return self._auto_pick_enabled

    # ---- 写入 ----

    def emit_store_turn(self, item: dict, prompt: str, reply: str) -> None:
        """后台线程把一轮对话写入长期记忆（kind=turn）。"""
        name = self._plugin_name()
        if name is None:
            return
        payload: dict[str, Any] = {
            "content": f"用户: {prompt}\n回复: {reply}",
            "kind": "turn",
            "meta": {
                "user": item.get("user") or "",
                "user_text": prompt,
                "assistant_text": reply,
            },
        }
        threading.Thread(
            target=self._dispatch_store, args=(name, payload),
            name="memory-store-turn", daemon=True,
        ).start()

    def emit_store_manual(self, content: str, user: str) -> None:
        """后台线程写入一条手动记忆（kind=manual）。"""
        name = self._plugin_name()
        if name is None:
            return
        payload: dict[str, Any] = {
            "content": content,
            "kind": "manual",
            "meta": {"user": user},
        }
        threading.Thread(
            target=self._dispatch_store, args=(name, payload),
            name="memory-store-manual", daemon=True,
        ).start()

    def emit_auto_pick(self, prompt: str, reply: str) -> None:
        """触发 LLM 后处理判断（kind=auto_pick）。

        memory 插件内部用 summarizer.judge_and_summarize 决定是否存储。
        """
        name = self._plugin_name()
        if name is None:
            return
        payload: dict[str, Any] = {
            "content": f"用户: {prompt}\n回复: {reply}",
            "kind": "auto_pick",
            "meta": {
                "user_text": prompt,
                "assistant_text": reply,
            },
        }
        threading.Thread(
            target=self._dispatch_store, args=(name, payload),
            name="memory-store-auto", daemon=True,
        ).start()

    def _dispatch_store(self, target: str, payload: dict) -> None:
        try:
            self._pm.dispatch(Message(
                type="memory.store",
                payload=payload,
                source="live",
                target=target,
            ))
        except Exception as e:
            logger.warning(
                "[live] memory.store 失败 kind=%s: %s",
                payload.get("kind"), e,
            )

    # ---- 召回 ----

    def refresh_cache_async(self, query: str) -> None:
        """非阻塞投递一次召回任务；同时只允许一个在跑，避免堆积。"""
        if not self._enabled or not query:
            return
        if not self._refresh_inflight.acquire(blocking=False):
            return
        threading.Thread(
            target=self._refresh_cache_worker, args=(query,),
            name="memory-recall", daemon=True,
        ).start()

    def _refresh_cache_worker(self, query: str) -> None:
        try:
            self._refresh_cache(query)
        finally:
            try:
                self._refresh_inflight.release()
            except Exception:
                pass

    def _refresh_cache(self, query: str) -> None:
        name = self._plugin_name()
        if name is None:
            return
        try:
            out = self._pm.dispatch(Message(
                type="memory.recall",
                payload={
                    "query": query,
                    "top_k": self._top_k,
                    "threshold": self._threshold,
                },
                source="live",
                target=name,
            ))
        except Exception as e:
            logger.warning("[live] memory.recall 失败: %s", e)
            return
        hits = out.payload or []
        with self._cache_lock:
            self._cache = list(hits)
        logger.info(
            "[live] memory 召回缓存已刷新 hits=%d query=%r",
            len(hits), query[:40],
        )

    # ---- 上下文渲染 ----

    def render_memory_block(self) -> str:
        """把召回缓存渲染成一段 system 文本；超长截断保护。"""
        if not self._enabled:
            return ""
        with self._cache_lock:
            snapshot = list(self._cache)
        if not snapshot:
            return ""
        lines = ["以下是与当前对话可能相关的长期记忆，仅供参考："]
        used = len(lines[0])
        for h in snapshot:
            content = (h.get("content") or "").strip()
            if not content:
                continue
            piece = f"- {content}"
            if used + len(piece) + 1 > self._max_chars:
                break
            lines.append(piece)
            used += len(piece) + 1
        if len(lines) <= 1:
            return ""
        return "\n".join(lines)

    # ---- 内部 ----

    def _plugin_name(self) -> str | None:
        if not self._enabled:
            return None
        return self._pm.first_of_kind("memory")
