"""Milvus 长期记忆实现。

设计要点：
  - 后端：MilvusClient，支持本地文件（Milvus Lite）、远程服务器（Docker/K8s）、
    Zilliz Cloud 三种模式
  - embedder：支持本地 sentence-transformers 模型（local）或远程 OpenAI 兼容
    Embedding API（remote，如 DeepSeek / OpenAI）
  - summarizer：可选，lazy load；turn 类入库前过一道摘要，manual/auto_pick 直接入库
  - 并发：所有 store/recall 走单 Lock 串行
  - 启动维度检查：collection 已存在但维度与配置 mismatch 时直接抛错
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

from .base import BaseMemory
from .embedder import LocalEmbedder, RemoteEmbedder
from .summarizer import LocalSummarizer

logger = logging.getLogger(__name__)


class MilvusMemory(BaseMemory):
    name = "memory.milvus"

    def __init__(
        self,
        db_path: str = "./data/memory.db",
        uri: str | None = None,
        token: str | None = None,
        consistency_level: str = "Bounded",
        collection: str = "long_term",
        # Embedder 配置
        embed_backend: str = "local",
        embed_model_path: str | None = None,
        embed_model_repo: str | None = None,
        embed_cache_dir: str | None = None,
        embed_dim: int = 512,
        embed_device: str = "cpu",
        embed_api_base: str | None = None,
        embed_api_key: str | None = None,
        embed_api_model: str = "deepseek-chat",
        # Summarizer 配置
        summarize_enabled: bool = True,
        summarizer_model_path: str | None = None,
        summarizer_model_repo: str | None = None,
        summarizer_cache_dir: str | None = None,
        summarizer_device: str = "cpu",
        summarizer_max_new_tokens: int = 80,
        summary_min_chars: int = 80,
        max_content_chars: int = 2048,
        name: str | None = None,
    ) -> None:
        super().__init__(name)
        # uri 优先于 db_path；uri 填远程地址则走 Milvus 服务器模式
        self._uri = uri if uri else db_path
        self._token = token
        self._is_remote = bool(uri and uri.startswith(("http://", "https://")))
        self._consistency_level = consistency_level
        self._collection = collection
        self._embed_dim = int(embed_dim)
        self._embed_backend = embed_backend
        # summarize 启用条件：开关打开 + 至少配了 path 或 repo 之一
        self._summarize_enabled = bool(summarize_enabled) and bool(
            summarizer_model_path or summarizer_model_repo
        )
        self._summary_min_chars = int(summary_min_chars)
        self._max_content_chars = int(max_content_chars)

        if embed_backend == "remote":
            if not embed_api_base or not embed_api_key:
                raise ValueError(
                    "embed_backend=remote 必须提供 embed_api_base 和 embed_api_key"
                )
            self._embedder = RemoteEmbedder(
                api_base=embed_api_base,
                api_key=embed_api_key,
                model=embed_api_model,
            )
        else:
            self._embedder = LocalEmbedder(
                model_path=embed_model_path,
                model_repo=embed_model_repo,
                cache_dir=embed_cache_dir,
                device=embed_device,
            )

        self._summarizer: LocalSummarizer | None = None
        if self._summarize_enabled:
            self._summarizer = LocalSummarizer(
                model_path=summarizer_model_path,
                model_repo=summarizer_model_repo,
                cache_dir=summarizer_cache_dir,
                device=summarizer_device,
                max_new_tokens=summarizer_max_new_tokens,
            )

        self._client = None
        self._lock = threading.Lock()

    # ---- 生命周期 ----

    def on_register(self) -> None:
        """打开 Milvus 连接 + 建 collection + 加载 embedder。

        summarizer 故意不在这里 load——它体积大、加载慢，lazy 到首次用时再加载，
        避免阻塞 uvicorn 启动。

        连接模式：
          - 本地文件（uri 不含协议头）→ Milvus Lite，自动建目录
          - 远程服务器（http/https）→ MilvusClient 直连，可选 token 鉴权（Zilliz Cloud）
        """
        try:
            from pymilvus import DataType, MilvusClient
        except ImportError as e:
            raise RuntimeError(
                "pymilvus 未安装；memory.milvus 插件需要 Milvus Lite。"
                "请 pip install -r requirements.txt"
            ) from e

        # 本地文件模式：自动建上层目录 + 清理残留 .tmp 文件
        # milvus-lite 在 Windows 上用 os.rename 写 manifest，崩溃/杀进程会留 .tmp；
        # 下次 flush 时 os.rename(.tmp → .json) 因目标已存在抛 FileExistsError (WinError 183)
        if not self._is_remote:
            import os
            db_dir = os.path.dirname(os.path.abspath(self._uri))
            if db_dir:
                os.makedirs(db_dir, exist_ok=True)
                self._cleanup_milvus_tmp(db_dir)

        self._embedder.load()
        if self._embedder.dim and self._embedder.dim != self._embed_dim:
            logger.warning(
                "[memory] 配置 embed_dim=%d 与模型实际维度 %d 不一致，按模型实际值走",
                self._embed_dim, self._embedder.dim,
            )
            self._embed_dim = self._embedder.dim

        # 连接：远程模式传 token，本地模式只传 uri
        client_kwargs: dict = {"uri": self._uri}
        if self._token:
            client_kwargs["token"] = self._token
        client = MilvusClient(**client_kwargs)

        # ---- Monkey-patch milvus_lite manifest.save（Windows os.rename 修复） ----
        # milvus-lite 用 os.rename(.tmp → .json) 写 manifest，Windows 上目标已存在
        # 时抛 FileExistsError (WinError 183)。os.replace 跨平台原子替换，根治此问题。
        if not self._is_remote:
            try:
                self._patch_milvus_manifest()
            except Exception:
                pass

        if not client.has_collection(collection_name=self._collection):
            schema = client.create_schema(auto_id=True, enable_dynamic_field=False)
            schema.add_field("id", DataType.INT64, is_primary=True)
            schema.add_field("content", DataType.VARCHAR, max_length=self._max_content_chars)
            schema.add_field("kind", DataType.VARCHAR, max_length=32)
            schema.add_field("ts", DataType.INT64)
            schema.add_field("source_user", DataType.VARCHAR, max_length=64)
            schema.add_field("embedding", DataType.FLOAT_VECTOR, dim=self._embed_dim)
            index_params = client.prepare_index_params()
            index_params.add_index(
                field_name="embedding",
                index_type="AUTOINDEX",
                metric_type="IP",
            )
            client.create_collection(
                collection_name=self._collection,
                schema=schema,
                index_params=index_params,
                consistency_level=self._consistency_level,
            )
            logger.info("[memory] 已建 collection=%s dim=%d consistency=%s",
                        self._collection, self._embed_dim, self._consistency_level)
        else:
            # 维度漂移检测：用户改了 embed_model_path 但旧库还在
            try:
                desc = client.describe_collection(collection_name=self._collection)
                fields = desc.get("fields") or []
                for f in fields:
                    if f.get("name") == "embedding":
                        params = f.get("params") or {}
                        existing_dim = int(params.get("dim", 0))
                        if existing_dim and existing_dim != self._embed_dim:
                            raise RuntimeError(
                                f"Milvus collection {self._collection!r} 已存在但维度"
                                f"={existing_dim} 与当前 embed_dim={self._embed_dim} 不一致；"
                                f"请手动删除后重启"
                            )
                        break
            except RuntimeError:
                raise
            except Exception as e:
                logger.debug("[memory] 跳过维度检查: %s", e)

        # 本地模式需显式 load；远程服务端自行管理
        if not self._is_remote:
            try:
                client.load_collection(collection_name=self._collection)
            except Exception as e:
                logger.warning("[memory] load_collection 失败: %s", e)

        self._client = client
        mode = "remote" if self._is_remote else "lite"
        logger.info("[memory] MilvusMemory 就绪 mode=%s uri=%s collection=%s",
                    mode, self._uri, self._collection)

    def on_unregister(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None

    @staticmethod
    def _patch_milvus_manifest() -> None:
        """Monkey-patch milvus_lite.storage.manifest.Manifest.save。

        milvus-lite 第 125 行用 ``os.rename(.tmp → .json)`` 做原子提交，
        Windows 上目标已存在时抛 FileExistsError (WinError 183)。
        将 os.rename 替换为跨平台原子覆盖的 os.replace。
        """
        import milvus_lite.storage.manifest as _mf
        import os as _os

        _save_orig = _mf.Manifest.save
        if getattr(_save_orig, "_patched_replace", False):
            return

        # 在 milvus_lite.storage.manifest 模块作用域注入 os_replace
        _mf._os_rename = _os.rename   # 保留原始引用（调试用）
        _mf.os.rename = _os.replace   # 替换模块内的 os.rename → os.replace

        def _patched_save(self: Any) -> None:
            """与原始 save() 完全一致，仅 os.rename → os.replace。

            添加详细调试日志，便于排查 Windows 上的 manifest 写入问题。
            """
            _os.makedirs(self._data_dir, exist_ok=True)
            new_version = self._version + 1
            payload = self._to_payload()
            payload["version"] = new_version
            target_path = _os.path.join(self._data_dir, _mf.MANIFEST_FILENAME)
            prev_path = _os.path.join(self._data_dir, _mf.MANIFEST_PREV_FILENAME)
            tmp_path = _os.path.join(self._data_dir, _mf.MANIFEST_TMP_FILENAME)

            logger.debug("[mem-manifest] save v%d target=%s", new_version, target_path)
            try:
                # 1. dump tmp + fsync
                with open(tmp_path, "w", encoding="utf-8") as f:
                    import json as _json
                    _json.dump(payload, f, indent=2, sort_keys=True, ensure_ascii=False)
                    f.flush()
                    _os.fsync(f.fileno())
                logger.debug("[mem-manifest] tmp written: %s (%d bytes)", tmp_path, _os.path.getsize(tmp_path))

                # 2. copy current → prev (best-effort)
                if _os.path.exists(target_path):
                    try:
                        import shutil as _shutil
                        _shutil.copy2(target_path, prev_path)
                        logger.debug("[mem-manifest] .prev backup ok: %s", prev_path)
                    except OSError as e:
                        _mf.logger.warning("manifest: failed to create .prev backup: %s", e)
                        logger.debug("[mem-manifest] .prev backup skipped: %s", e)

                # 3. ★ os.replace（跨平台原子覆盖）
                logger.debug("[mem-manifest] commit: os.replace(%s → %s)", tmp_path, target_path)
                _os.replace(tmp_path, target_path)
                logger.debug("[mem-manifest] commit ok v%d", new_version)
            except BaseException:
                logger.debug("[mem-manifest] save FAILED, cleaning tmp: %s", tmp_path, exc_info=True)
                try:
                    _os.remove(tmp_path)
                except OSError:
                    pass
                raise

            # 4. bump version
            self._version = new_version

            # 5. fsync dir
            try:
                dir_fd = _os.open(self._data_dir, _os.O_RDONLY)
                try:
                    _os.fsync(dir_fd)
                finally:
                    _os.close(dir_fd)
            except OSError:
                pass

        _patched_save._patched_replace = True  # type: ignore[attr-defined]
        _mf.Manifest.save = _patched_save
        logger.info("[memory] 已对 milvus_lite manifest.save 应用 os.replace 补丁")

    @staticmethod
    def _cleanup_milvus_tmp(db_dir: str) -> None:
        """清理 milvus-lite 残留的 .tmp 文件（Windows 崩溃/杀进程所致）。

        milvus-lite 的 manifest.save() 用 os.rename(.tmp → 目标)，Windows 上
        目标已存在时抛 FileExistsError。启动时扫一遍删掉 .tmp 可避免此问题。
        """
        import os
        cleaned = 0
        for root, _dirs, files in os.walk(db_dir):
            for f in files:
                if f.endswith(".tmp"):
                    path = os.path.join(root, f)
                    try:
                        os.remove(path)
                        cleaned += 1
                        logger.info("[memory] 清理残留 tmp: %s", path)
                    except OSError:
                        pass
        if cleaned:
            logger.info("[memory] 启动清理完成，移除 %d 个残留 .tmp 文件", cleaned)

    # ---- 写入 / 召回 ----

    _last_flush_ts: float = 0.0  # 类级别：上次成功 flush 的时间戳

    def _safe_flush(self) -> None:
        """节流 + 重试 flush，兼容 Windows milvus-lite 的 os.rename 竞态。

        Windows 的 os.rename 不支持原子覆盖（不像 POSIX），两个 flush 间隔过短
        或上次崩溃留 .tmp 时都会撞 FileExistsError (WinError 183)。

        注：milvus_lite 的 OSError 被 pymilvus 包装为 MilvusException，
        因此需同时 catch 两种异常类型（monkey-patch 已从根因修复，此处兜底）。
        """
        now = time.perf_counter()
        if now - self._last_flush_ts < 1.0:
            return

        def _do_flush() -> None:
            self._client.flush(collection_name=self._collection)

        for _attempt in range(2):
            try:
                _do_flush()
                MilvusMemory._last_flush_ts = now
                return
            except OSError as e:
                if getattr(e, "winerror", None) != 183:
                    logger.debug("[memory] flush 跳过: %s", e)
                    return
                logger.debug("[memory] flush 遇到 WinError 183（OSError），清理残留后重试")
            except Exception as e:
                # pymilvus 将 milvus_lite 的 OSError 包装为 MilvusException
                msg = str(e)
                if "WinError 183" not in msg and "FileExistsError" not in msg:
                    logger.debug("[memory] flush 跳过: %s", e)
                    return
                logger.debug("[memory] flush 遇到 WinError 183（包装异常），清理残留后重试")

            # 清理残留 .tmp 后重试
            import os as _os
            db_dir = _os.path.dirname(_os.path.abspath(self._uri))
            col_dir = _os.path.join(db_dir, "collections", self._collection)
            if _os.path.isdir(col_dir):
                for entry in _os.listdir(col_dir):
                    if entry.endswith(".tmp") or entry.endswith(".prev"):
                        p = _os.path.join(col_dir, entry)
                        try:
                            _os.remove(p)
                        except OSError:
                            pass

        # 第二次尝试（_attempt=1 已执行，此处是第三次也失败后的兜底）
        try:
            _do_flush()
            MilvusMemory._last_flush_ts = now
        except Exception as e2:
            logger.debug("[memory] flush 重试仍失败: %s", e2)

    def store(self, content: str, kind: str = "turn", meta: dict | None = None) -> str:
        if self._client is None:
            return ""
        content = (content or "").strip()
        if not content:
            return ""

        t0 = time.perf_counter()
        meta = meta or {}
        text = content
        original_len = len(content)
        summarized = False

        # auto_pick：LLM 后处理判断"值得记吗"，不值得直接丢
        if kind == "auto_pick":
            if self._summarizer is None:
                logger.info("[memory] auto_pick 收到但 summarizer 未配置，丢弃")
                return ""
            summary = self._summarizer.judge_and_summarize(
                user=meta.get("user_text", ""),
                assistant=meta.get("assistant_text", ""),
            )
            if not summary:
                logger.info("[memory] auto_pick 判定不值得记忆，丢弃 (原文 %d 字)", original_len)
                return ""
            text = summary
            summarized = True

        # turn 类且开启摘要：过 summarizer。短对话或 summarizer 不可用时直接原文存。
        elif (
            kind == "turn"
            and self._summarizer is not None
            and len(content) >= self._summary_min_chars
        ):
            summary = self._summarizer.summarize_turn(
                user=meta.get("user_text", ""),
                assistant=meta.get("assistant_text", ""),
            )
            if summary:
                text = summary
                summarized = True
        # 截断保护：Milvus VARCHAR 长度限制
        truncated = False
        if len(text) > self._max_content_chars:
            text = text[: self._max_content_chars]
            truncated = True

        try:
            vec = self._embedder.encode([text])[0]
        except Exception as e:
            logger.warning("[memory] 向量化失败，丢弃本条: %s", e)
            return ""

        row = {
            "content": text,
            "kind": kind,
            "ts": int(time.time()),
            "source_user": (meta.get("user") or "")[:64],
            "embedding": vec.tolist(),
        }
        with self._lock:
            try:
                res = self._client.insert(
                    collection_name=self._collection, data=[row],
                )
                # 本地模式 flush 确保数据立即可搜索
                # Windows 上并发 flush 可能因 os.rename 竞态报 WinError 183，
                # 加重试兜底（底层只是 manifest.json 写入冲突，数据已 insert 成功）
                if not self._is_remote:
                    self._safe_flush()
            except Exception as e:
                logger.warning("[memory] insert 失败: %s", e)
                return ""
        ids = res.get("ids") if isinstance(res, dict) else None
        if ids:
            return str(ids[0])
        return ""

    def recall(self, query: str, top_k: int = 5, threshold: float = 0.6) -> list[dict]:
        if self._client is None or not query:
            return []
        t0 = time.perf_counter()
        try:
            vec = self._embedder.encode([query])[0]
        except Exception as e:
            logger.warning("[memory] 召回向量化失败: %s", e)
            return []
        with self._lock:
            try:
                # 本地模式用 Strong 一致性确保新写入的数据立即可搜索
                search_kwargs: dict = {
                    "collection_name": self._collection,
                    "data": [vec.tolist()],
                    "anns_field": "embedding",
                    "limit": int(top_k),
                    "output_fields": ["content", "kind", "ts", "source_user"],
                }
                if not self._is_remote:
                    search_kwargs["consistency_level"] = "Strong"
                res = self._client.search(**search_kwargs)
            except Exception as e:
                logger.warning("[memory] search 失败: %s", e)
                return []
        hits: list[dict] = []
        raw_count = len(res[0]) if res else 0
        if not res:
            logger.info(
                "[memory] recall ok query=%r top_k=%d threshold=%.2f raw=0 kept=0 %.1fms",
                query[:40], top_k, threshold, (time.perf_counter() - t0) * 1000,
            )
            return hits
        top_score = None
        for h in res[0]:
            score = float(h.get("distance", 0.0))
            if top_score is None:
                top_score = score
            if score < threshold:
                continue
            entity = h.get("entity") or {}
            hits.append({
                "id": str(h.get("id", "")),
                "score": score,
                "content": entity.get("content", ""),
                "kind": entity.get("kind", ""),
                "ts": int(entity.get("ts", 0)),
                "source_user": entity.get("source_user", ""),
            })
        elapsed_ms = (time.perf_counter() - t0) * 1000
        logger.info(
            "[memory] recall ok query=%r top_k=%d threshold=%.2f raw=%d kept=%d top_score=%s %.1fms",
            query[:40], top_k, threshold, raw_count, len(hits),
            f"{top_score:.3f}" if top_score is not None else "-",
            elapsed_ms,
        )
        return hits

    def list_recent(self, limit: int = 20) -> list[dict]:
        if self._client is None:
            return []
        t0 = time.perf_counter()
        with self._lock:
            try:
                # Milvus Lite 不支持 ORDER BY，先 query 拿一批再内存排序
                query_kwargs: dict = {
                    "collection_name": self._collection,
                    "filter": "ts > 0",
                    "output_fields": ["id", "content", "kind", "ts", "source_user"],
                    "limit": max(int(limit) * 4, 100),
                }
                if not self._is_remote:
                    query_kwargs["consistency_level"] = "Strong"
                rows: list[dict] = self._client.query(**query_kwargs)
            except Exception as e:
                logger.warning("[memory] list_recent 失败: %s", e)
                return []
        rows.sort(key=lambda r: int(r.get("ts", 0)), reverse=True)
        out = [
            {
                "id": str(r.get("id", "")),
                "content": r.get("content", ""),
                "kind": r.get("kind", ""),
                "ts": int(r.get("ts", 0)),
                "source_user": r.get("source_user", ""),
            }
            for r in rows[:limit]
        ]
        logger.info(
            "[memory] list_recent ok limit=%d scanned=%d returned=%d %.1fms",
            limit, len(rows), len(out), (time.perf_counter() - t0) * 1000,
        )
        return out

    def clear(self, kind: str | None = None) -> int:
        if self._client is None:
            return 0
        t0 = time.perf_counter()
        with self._lock:
            try:
                if kind:
                    expr = f'kind == "{kind}"'
                else:
                    expr = "ts > 0"  # all
                res = self._client.delete(
                    collection_name=self._collection, filter=expr,
                )
            except Exception as e:
                logger.warning("[memory] clear 失败: %s", e)
                return 0
        deleted = 0
        if isinstance(res, dict):
            deleted = int(res.get("delete_count", 0) or len(res.get("ids", []) or []))
        logger.info(
            "[memory] clear ok kind=%s deleted=%d %.1fms",
            kind or "*", deleted, (time.perf_counter() - t0) * 1000,
        )
        return deleted

    def update(self, memory_id: str, content: str) -> bool:
        """更新单条记忆的文本 + 重新向量化。"""
        if self._client is None or not memory_id or not content.strip():
            return False
        content = content.strip()
        if len(content) > self._max_content_chars:
            content = content[: self._max_content_chars]
        t0 = time.perf_counter()
        try:
            vec = self._embedder.encode([content])[0]
        except Exception as e:
            logger.warning("[memory] update 向量化失败: %s", e)
            return False
        try:
            int_id = int(memory_id)
        except ValueError:
            return False
        with self._lock:
            try:
                rows = self._client.get(
                    collection_name=self._collection,
                    ids=[int_id],
                    output_fields=["kind", "ts", "source_user"],
                )
                if not rows:
                    logger.info("[memory] update 目标不存在 id=%s", memory_id)
                    return False
                row = rows[0]
                new_row = {
                    "id": int_id,
                    "content": content,
                    "kind": row.get("kind", "manual"),
                    "ts": int(row.get("ts", time.time())),
                    "source_user": str(row.get("source_user", ""))[:64],
                    "embedding": vec.tolist(),
                }
                self._client.upsert(collection_name=self._collection, data=[new_row])
            except Exception as e:
                logger.warning("[memory] update 失败: %s", e)
                return False
        logger.info("[memory] update ok id=%s %.1fms",
                    memory_id, (time.perf_counter() - t0) * 1000)
        return True

    def delete(self, memory_id: str) -> bool:
        """删除单条记忆。"""
        if self._client is None or not memory_id:
            return False
        t0 = time.perf_counter()
        try:
            int_id = int(memory_id)
        except ValueError:
            return False
        with self._lock:
            try:
                # 先确认记录存在
                rows = self._client.get(
                    collection_name=self._collection,
                    ids=[int_id],
                )
                if not rows:
                    logger.info("[memory] delete 目标不存在 id=%s", memory_id)
                    return False
                # 用 ids 参数删除（Milvus Lite filter 删除的 delete_count 不可靠）
                self._client.delete(
                    collection_name=self._collection,
                    ids=[int_id],
                )
            except Exception as e:
                logger.warning("[memory] delete 失败: %s", e)
                return False
        logger.info("[memory] delete ok id=%s %.1fms",
                    memory_id, (time.perf_counter() - t0) * 1000)
        return True

    def status(self) -> dict[str, Any]:
        return {
            "uri": self._uri,
            "mode": "remote" if self._is_remote else "lite",
            "collection": self._collection,
            "embed_dim": self._embed_dim,
            "embed_backend": self._embed_backend,
            "consistency_level": self._consistency_level,
            "summarize_enabled": self._summarize_enabled,
            "ready": self._client is not None,
        }
