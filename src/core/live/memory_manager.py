"""L1→L2→L3 三层记忆编排器。

从 MemoryBridge 升级而来，实现完整记忆生命周期：

  L1 — 短期上下文：LiveSession._history 滑动窗口（已有，本模块不管理）
  L2 — 中期 JSONL：turns.jsonl（原始对话）→ facts.jsonl（压缩事实卡）
  L3 — 长期向量库：Milvus（已有，可重建）

生命周期：  写入 → 压缩 → 晋升 → 归档 → 向量索引重建

通过 ``PluginManager`` 与 memory 插件交互；L3 操作走 ``memory.recall`` /
``memory.store`` 消息协议，L2 操作直写本地 JSONL。
"""
from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path

from ..message import Message
from ..plugin_manager import PluginManager

logger = logging.getLogger(__name__)

# 匹配显式记忆指令
_MEMORY_CMD_RE = re.compile(
    r"记(?:住|一下|下来|着|好了|牢|得|了)"
    r"|别忘了|不要忘|帮我记|帮忙记|给[你我]记"
    r"|记到.*记忆|存到.*记忆|写进.*记忆"
)


def is_explicit_memory_cmd(text: str) -> bool:
    """检测用户是否明确要求记忆。"""
    return bool(_MEMORY_CMD_RE.search(text))


class MemoryManager:
    """L1→L2→L3 三层记忆编排器。

    不持有 LiveSession 引用；构造器注入 PM 与配置。
    system_prompt / history 由调用方通过参数传入。

    配置项（均在 config.yaml 的 Memory 段）：
      - ``enabled`` / ``recall_top_k`` / ``recall_threshold`` / ``recall_max_chars``
        兼容旧 MemoryBridge 配置
      - ``l2_compress_after_turns`` — 积累多少条 turn 后触发后台压缩（默认 20）
      - ``l2_promotion_min_age_days`` — L2→L3 晋升的最小天数（默认 1）
      - ``l2_auto_pick_enabled`` — 是否启用 LLM 后处理判断
    """

    def __init__(
        self,
        pm: PluginManager,
        *,
        enabled: bool = False,
        data_dir: str = "data/memory",
        top_k: int = 5,
        threshold: float = 0.6,
        max_chars: int = 600,
        refresh_on_turn: bool = True,
        auto_pick_enabled: bool = False,
        compress_after_turns: int = 20,
        promotion_min_age_days: float = 1.0,
    ) -> None:
        self._pm = pm
        self._enabled = bool(enabled)
        self._top_k = int(top_k)
        self._threshold = float(threshold)
        self._max_chars = int(max_chars)
        self._refresh_on_turn = bool(refresh_on_turn)
        self._auto_pick_enabled = bool(auto_pick_enabled)
        self._compress_after_turns = max(5, int(compress_after_turns))
        self._promotion_min_age_secs = float(promotion_min_age_days) * 86400.0

        # L2 JSONL 存储
        base = Path(data_dir)
        from src.plugins.memory.jsonl_store import JsonlStore
        self._turns = JsonlStore(base / "turns.jsonl")
        self._facts = JsonlStore(base / "facts.jsonl")
        self._events = JsonlStore(base / "events.jsonl")
        self._archive = JsonlStore(base / "archive.jsonl")

        # L2 未压缩 turn 计数（用于触发后台压缩）
        self._uncompressed_count = self._turns.count()
        self._compress_lock = threading.Lock()

        # L3 召回缓存（兼容旧 MemoryBridge 接口）
        self._cache: list[dict] = []
        self._cache_lock = threading.RLock()
        self._refresh_inflight = threading.Lock()

    # ---- 属性（兼容旧 MemoryBridge） ----

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def auto_pick_enabled(self) -> bool:
        return self._auto_pick_enabled

    # ---- L2 写入 ----

    def record_turn(self, item: dict, prompt: str, reply: str) -> None:
        """写一条对话轮到 L2 turns.jsonl（后台线程）。"""
        if not self._enabled:
            return
        payload = {
            "scene": item.get("source", "chat"),
            "speaker": item.get("user") or "",
            "speaker_kind": "owner" if item.get("role") == "admin" else "viewer",
            "user_text": prompt,
            "assistant_text": reply,
        }
        threading.Thread(
            target=self._turns.append, args=(payload,),
            name="mem-l2-turn", daemon=True,
        ).start()

        # 写入后检查是否触发压缩
        self._uncompressed_count += 1
        if self._uncompressed_count >= self._compress_after_turns:
            self._maybe_trigger_compression()

    def record_manual(self, content: str, user: str) -> None:
        """写一条手动记忆到 L2 facts.jsonl。"""
        if not self._enabled:
            return
        payload = {
            "content": content,
            "source": "manual",
            "speaker": user,
            "importance": 1.0,
            "status": "active",
            "promoted_to_l3": False,
        }
        self._facts.append(payload)
        # 手动写入的事实直接尝试晋升到 L3
        threading.Thread(
            target=self._promote_one, args=(payload,),
            name="mem-promote-manual", daemon=True,
        ).start()

    def record_auto_pick(self, prompt: str, reply: str) -> None:
        """LLM 后处理判断是否值得记（kind=auto_pick）。"""
        if not self._enabled or not self._auto_pick_enabled:
            return
        memory_name = self._pm.first_of_kind("memory")
        if memory_name is None:
            return
        threading.Thread(
            target=self._dispatch_store,
            args=(memory_name, {
                "content": f"用户: {prompt}\n回复: {reply}",
                "kind": "auto_pick",
                "meta": {"user_text": prompt, "assistant_text": reply},
            }),
            name="mem-auto-pick", daemon=True,
        ).start()

    def _dispatch_store(self, target: str, payload: dict) -> None:
        try:
            self._pm.dispatch(Message(
                type="memory.store", payload=payload,
                source="live", target=target,
            ))
        except Exception as e:
            logger.warning("[mem] memory.store 失败: %s", e)

    # ---- 压缩 ----

    def _maybe_trigger_compression(self) -> None:
        """非阻塞投递压缩任务。"""
        if not self._compress_lock.acquire(blocking=False):
            return
        threading.Thread(
            target=self._compress_worker, name="mem-compress", daemon=True,
        ).start()

    def _compress_worker(self) -> None:
        try:
            result = self.compress_turns()
            logger.info("[mem] 后台压缩完成: %s", result)
        except Exception as e:
            logger.warning("[mem] 后台压缩失败: %s", e)
        finally:
            try:
                self._compress_lock.release()
            except Exception:
                pass

    def compress_turns(self) -> dict:
        """读取 turns.jsonl 中未压缩的 turn，调 helper LLM 压缩为事实卡。

        返回: ``{"compressed": N, "facts": M, "errors": [...]}``
        """
        all_turns = self._turns.read_all()
        if not all_turns:
            return {"compressed": 0, "facts": 0, "errors": []}

        # 已压缩过的 turn 不再参与（通过检查 facts 中记录的 source_turns）
        existing_facts = self._facts.read_all()
        compressed_ids: set[str] = set()
        for f in existing_facts:
            for tid in (f.get("source_turns") or []):
                compressed_ids.add(tid)

        pending = [t for t in all_turns if t.get("id") not in compressed_ids]
        if len(pending) < self._compress_after_turns:
            return {"compressed": 0, "facts": 0, "errors": []}

        # 用 LLM 批量压缩（复用 conversation LLM）
        facts = self._llm_compress(pending)

        if facts:
            source_ids = [t.get("id") for t in pending if t.get("id")]
            for fact_text in facts:
                self._facts.append({
                    "content": fact_text,
                    "source": "compressed",
                    "source_turns": source_ids,
                    "importance": 0.5,
                    "status": "active",
                    "promoted_to_l3": False,
                })
            self._uncompressed_count = max(
                0, self._uncompressed_count - len(pending),
            )
            return {"compressed": len(pending), "facts": len(facts), "errors": []}

        return {"compressed": 0, "facts": 0, "errors": ["llm_returned_empty"]}

    def _llm_compress(self, turns: list[dict]) -> list[str]:
        """调用 LLM 将对话轮次压缩为事实列表。失败返回空 list。"""
        llm_name = self._pm.first_of_kind("llm")
        if llm_name is None:
            logger.warning("[mem] 无 LLM 插件，跳过压缩")
            return []

        # 构建压缩 prompt
        lines: list[str] = []
        for t in turns[-50:]:  # 最多取最近 50 条
            user = t.get("speaker", "?")
            u_text = (t.get("user_text") or "")[:200]
            a_text = (t.get("assistant_text") or "")[:200]
            lines.append(f"[{user}]: {u_text}")
            lines.append(f"[助手]: {a_text}")
        dialogue = "\n".join(lines)

        prompt = (
            "你是一个记忆压缩助手。请从以下对话中提取 1-5 条值得长期记住的事实，"
            "每条用一句简短的中文概括（15字以内）。只输出事实，每行一条，不要编号。"
            "如果没有值得记住的内容，输出空。\n\n"
            f"{dialogue}"
        )

        try:
            out = self._pm.dispatch(Message(
                type="llm.chat",
                payload=prompt,
                source="memory",
                target=llm_name,
                meta={"kwargs": {"messages": [
                    {"role": "system", "content": "你是记忆压缩助手。"},
                    {"role": "user", "content": prompt},
                ]}},
            ))
            raw = (out.payload or "").strip()
            if not raw:
                return []
            return [ln.strip() for ln in raw.splitlines() if ln.strip()]
        except Exception as e:
            logger.warning("[mem] 压缩 LLM 调用失败: %s", e)
            return []

    # ---- 晋升 L2 → L3 ----

    def promote_facts(self) -> dict:
        """扫描 facts.jsonl 中符合条件的活跃事实，写入 L3 Milvus。

        条件：``status=active`` + ``promoted_to_l3=False`` +
        ``ts`` 距今 ≥ promotion_min_age_secs。

        返回: ``{"promoted": N, "skipped": M}``
        """
        all_facts = self._facts.read_all()
        now = time.time()
        promoted = 0
        updated_facts: list[dict] = []

        for f in all_facts:
            if f.get("status") != "active":
                updated_facts.append(f)
                continue
            if f.get("promoted_to_l3"):
                updated_facts.append(f)
                continue
            age = now - float(f.get("ts", 0))
            if age < self._promotion_min_age_secs:
                updated_facts.append(f)
                continue

            # 写入 L3
            if self._promote_one(f):
                f["promoted_to_l3"] = True
                promoted += 1
            updated_facts.append(f)

        if promoted > 0:
            self._facts.replace_all(updated_facts)
            logger.info("[mem] 晋升完成 promoted=%d", promoted)

        return {"promoted": promoted, "skipped": len(all_facts) - promoted}

    def _promote_one(self, fact: dict) -> bool:
        """将单条事实写入 L3 Milvus。成功返回 True。"""
        memory_name = self._pm.first_of_kind("memory")
        if memory_name is None:
            return False
        try:
            self._pm.dispatch(Message(
                type="memory.store",
                payload={
                    "content": fact.get("content", ""),
                    "kind": "promoted",
                    "meta": {"source": "l2_promotion"},
                },
                source="memory",
                target=memory_name,
            ))
            return True
        except Exception as e:
            logger.warning("[mem] 晋升写入 L3 失败: %s", e)
            return False

    # ---- 归档 ----

    def archive_facts(self, before_days: float = 30.0) -> dict:
        """将超过 before_days 天的非 active 事实移入归档。"""
        all_facts = self._facts.read_all()
        now = time.time()
        cutoff = now - before_days * 86400.0
        archived: list[dict] = []
        kept: list[dict] = []

        for f in all_facts:
            if f.get("status") == "archived" and float(f.get("ts", 0)) < cutoff:
                archived.append(f)
            else:
                kept.append(f)

        if archived:
            self._archive.append_many(archived)
            self._facts.replace_all(kept)
            logger.info("[mem] 归档完成 archived=%d", len(archived))

        return {"archived": len(archived), "remaining": len(kept)}

    # ---- L3 向量索引重建 ----

    def rebuild_index(self) -> dict:
        """从 L2 facts.jsonl 重建 L3 向量索引。

        清空现有 Milvus collection，将所有 active 事实重新嵌入并写入。
        返回: ``{"rebuild": True, "indexed": N, "errors": [...]}``
        """
        memory_name = self._pm.first_of_kind("memory")
        if memory_name is None:
            return {"rebuild": False, "indexed": 0, "errors": ["no_memory_plugin"]}

        all_facts = self._facts.read_all()
        active_facts = [f for f in all_facts if f.get("status") == "active"]

        # 清空旧索引
        try:
            out = self._pm.dispatch(Message(
                type="memory.clear", payload={},
                source="memory", target=memory_name,
            ))
            deleted = (out.payload or {}).get("deleted", 0)
            logger.info("[mem] 重建索引：已清空 %d 条旧向量", deleted)
        except Exception as e:
            return {"rebuild": False, "indexed": 0, "errors": [str(e)]}

        # 逐条重新嵌入并写入
        errors: list[str] = []
        indexed = 0
        for f in active_facts:
            content = f.get("content", "")
            if not content:
                continue
            try:
                self._pm.dispatch(Message(
                    type="memory.store",
                    payload={
                        "content": content,
                        "kind": "promoted",
                        "meta": {"source": "index_rebuild"},
                    },
                    source="memory",
                    target=memory_name,
                ))
                indexed += 1
            except Exception as e:
                errors.append(str(e))

        # 更新 promoted 标记
        for f in active_facts:
            f["promoted_to_l3"] = True
        self._facts.replace_all(all_facts)

        logger.info("[mem] 索引重建完成 indexed=%d errors=%d", indexed, len(errors))
        return {"rebuild": True, "indexed": indexed, "errors": errors}

    # ---- 召回（L2 recent + L3 vector） ----

    def refresh_cache_async(self, query: str) -> None:
        """非阻塞投递召回任务。"""
        if not self._enabled or not query:
            return
        if not self._refresh_inflight.acquire(blocking=False):
            return
        threading.Thread(
            target=self._refresh_worker, args=(query,),
            name="mem-recall", daemon=True,
        ).start()

    def _refresh_worker(self, query: str) -> None:
        try:
            self._refresh_cache(query)
        finally:
            try:
                self._refresh_inflight.release()
            except Exception:
                pass

    def _refresh_cache(self, query: str) -> None:
        """合并 L2 最近事实 + L3 向量召回结果。"""
        hits: list[dict] = []

        # L2: 取最近 10 条 active 事实
        all_facts = self._facts.read_all()
        recent_facts = [
            f for f in all_facts
            if f.get("status") == "active"
        ][-10:]
        for f in recent_facts:
            hits.append({
                "content": f.get("content") or "",
                "score": 0.5,
                "kind": "l2_fact",
                "ts": f.get("ts", 0),
                "source_user": f.get("speaker", ""),
            })

        # L3: 向量召回
        memory_name = self._pm.first_of_kind("memory")
        if memory_name:
            try:
                out = self._pm.dispatch(Message(
                    type="memory.recall",
                    payload={
                        "query": query,
                        "top_k": self._top_k,
                        "threshold": self._threshold,
                    },
                    source="memory",
                    target=memory_name,
                ))
                l3_hits = out.payload or []
                for h in l3_hits:
                    h["kind"] = h.get("kind", "l3_vector")
                hits.extend(l3_hits)
            except Exception as e:
                logger.warning("[mem] L3 recall 失败: %s", e)

        # 去重 + 按分数排序 + 截断
        seen: set[str] = set()
        deduped: list[dict] = []
        for h in sorted(hits, key=lambda x: float(x.get("score", 0)), reverse=True):
            c = (h.get("content") or "").strip()
            if c and c not in seen:
                seen.add(c)
                deduped.append(h)
                if len(deduped) >= self._top_k * 2:
                    break

        with self._cache_lock:
            self._cache = deduped
        logger.info("[mem] 召回缓存刷新 L2=%d L3=%d merged=%d",
                    len(recent_facts), len(hits) - len(recent_facts), len(deduped))

    # ---- 上下文渲染 ----

    def render_memory_block(self) -> str:
        """渲染召回缓存为 LLM system 消息块。"""
        if not self._enabled:
            return ""
        with self._cache_lock:
            snapshot = list(self._cache)
        if not snapshot:
            return ""
        lines = ["以下是与当前对话可能相关的记忆："]
        used = len(lines[0])
        for h in snapshot:
            content = (h.get("content") or "").strip()
            if not content:
                continue
            piece = f"- [{h.get('kind', '?')}] {content}"
            if used + len(piece) + 1 > self._max_chars:
                break
            lines.append(piece)
            used += len(piece) + 1
        if len(lines) <= 1:
            return ""
        return "\n".join(lines)

    # ---- 统计 ----

    def get_stats(self) -> dict:
        """返回记忆系统统计信息。"""
        return {
            "enabled": self._enabled,
            "l2_turns": self._turns.count(),
            "l2_facts": self._facts.count(),
            "l2_events": self._events.count(),
            "l2_archived": self._archive.count(),
            "l2_uncompressed": self._uncompressed_count,
            "l3_cache_hits": len(self._cache),
            "compress_after_turns": self._compress_after_turns,
            "promotion_min_age_days": self._promotion_min_age_secs / 86400.0,
        }
