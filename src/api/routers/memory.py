"""/memory 路由：长期记忆查询与维护。

只用于管理后台调试 / 手动写入。运行期长期记忆的写入与召回由 LiveSession
内部 hook 完成，路由不参与主流程。
"""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from src.core import Message
from ..deps import get_live, get_pm, safe_first

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/memory", tags=["memory"])


class MemoryEntry(BaseModel):
    id: str
    content: str
    kind: str
    ts: int
    source_user: str
    score: float | None = None


class StoreRequest(BaseModel):
    content: str
    kind: str = "manual"
    user: str | None = None


class StoreResponse(BaseModel):
    id: str


class SearchRequest(BaseModel):
    query: str
    top_k: int = 5
    threshold: float = 0.6


class ClearRequest(BaseModel):
    kind: str | None = None  # None=全清；指定 kind 只清那一类


class ClearResponse(BaseModel):
    deleted: int


@router.get("/recent", response_model=list[MemoryEntry])
async def list_recent(limit: int = 20):
    logger.debug("GET /memory/recent limit=%s", limit)
    """按时间倒序列出最近 N 条记忆，便于管理后台浏览。"""
    pm = get_pm()
    target = safe_first(pm, "memory")
    msg = Message(
        type="memory.list",
        payload={"limit": int(limit)},
        source="api",
        target=target,
    )
    out = await asyncio.to_thread(pm.dispatch, msg)
    return out.payload or []


@router.post("/search", response_model=list[MemoryEntry])
async def search(req: SearchRequest):
    logger.info("POST /memory/search query=%.50s...", req.query)
    """向量相似度检索；用于排查"模型应该想起来这条但没想起来"的情况。"""
    pm = get_pm()
    target = safe_first(pm, "memory")
    msg = Message(
        type="memory.recall",
        payload=req.model_dump(),
        source="api",
        target=target,
    )
    out = await asyncio.to_thread(pm.dispatch, msg)
    return out.payload or []


@router.post("/store", response_model=StoreResponse)
async def store(req: StoreRequest):
    logger.info("POST /memory/store kind=%s", req.kind)
    """手动写入一条记忆。kind 不限于 manual，但默认 manual 表示运营手填。"""
    if not req.content.strip():
        raise HTTPException(status_code=400, detail="content 不能为空")
    pm = get_pm()
    target = safe_first(pm, "memory")
    msg = Message(
        type="memory.store",
        payload={
            "content": req.content,
            "kind": req.kind,
            "meta": {"user": req.user or "api"},
        },
        source="api",
        target=target,
    )
    out = await asyncio.to_thread(pm.dispatch, msg)
    return out.payload or {"id": ""}


@router.post("/clear", response_model=ClearResponse)
async def clear(req: ClearRequest):
    logger.info("POST /memory/clear kind=%s", req.kind)
    """删除全部或某一 kind 的记忆。慎用，不可恢复。"""
    pm = get_pm()
    target = safe_first(pm, "memory")
    msg = Message(
        type="memory.clear",
        payload=req.model_dump(),
        source="api",
        target=target,
    )
    out = await asyncio.to_thread(pm.dispatch, msg)
    return out.payload or {"deleted": 0}


class UpdateRequest(BaseModel):
    content: str


@router.put("/{memory_id}")
async def update_memory(memory_id: str, req: UpdateRequest):
    logger.info("PUT /memory/%s", memory_id)
    """编辑单条记忆的文本内容。"""
    if not req.content.strip():
        raise HTTPException(status_code=400, detail="content 不能为空")
    pm = get_pm()
    target = safe_first(pm, "memory")
    msg = Message(
        type="memory.update",
        payload={"id": memory_id, "content": req.content},
        source="api",
        target=target,
    )
    out = await asyncio.to_thread(pm.dispatch, msg)
    payload = out.payload or {}
    if not payload.get("ok"):
        raise HTTPException(status_code=404, detail="记忆不存在或更新失败")
    return payload


@router.delete("/{memory_id}")
async def delete_memory(memory_id: str):
    logger.info("DELETE /memory/%s", memory_id)
    """删除单条记忆。"""
    pm = get_pm()
    target = safe_first(pm, "memory")
    msg = Message(
        type="memory.delete",
        payload={"id": memory_id},
        source="api",
        target=target,
    )
    out = await asyncio.to_thread(pm.dispatch, msg)
    payload = out.payload or {}
    if not payload.get("ok"):
        raise HTTPException(status_code=404, detail="记忆不存在或删除失败")
    return payload


# ---------------------------------------------------------------------------
# L2/L3 管理端点（压缩 / 晋升 / 重建索引 / 统计）
# ---------------------------------------------------------------------------


class MemoryStatsResponse(BaseModel):
    enabled: bool
    l2_turns: int
    l2_facts: int
    l2_events: int
    l2_archived: int
    l2_uncompressed: int
    l3_cache_hits: int
    compress_after_turns: int
    promotion_min_age_days: float


@router.get("/stats", response_model=MemoryStatsResponse)
async def memory_stats():
    """返回 L1/L2/L3 三层记忆统计信息。"""
    live = get_live()
    if live._memory is None:
        raise HTTPException(status_code=503, detail="记忆模块未启用")
    return live._memory.get_stats()


class CompressRequest(BaseModel):
    pass  # 暂无参数，占位便于后续扩展


@router.post("/compress")
async def memory_compress():
    """手动触发 L2 压缩：将 turns.jsonl 中未压缩的对话轮次批量压缩为事实卡。"""
    live = get_live()
    if live._memory is None:
        raise HTTPException(status_code=503, detail="记忆模块未启用")
    result = await asyncio.to_thread(live._memory.compress_turns)
    return result


@router.post("/promote")
async def memory_promote():
    """手动触发 L2→L3 晋升：将 facts.jsonl 中符合条件的活跃事实写入 Milvus 向量库。"""
    live = get_live()
    if live._memory is None:
        raise HTTPException(status_code=503, detail="记忆模块未启用")
    result = await asyncio.to_thread(live._memory.promote_facts)
    return result


@router.post("/rebuild-index")
async def memory_rebuild_index():
    """从 L2 facts.jsonl 重建 L3 Milvus 向量索引（清空后全量重嵌）。"""
    live = get_live()
    if live._memory is None:
        raise HTTPException(status_code=503, detail="记忆模块未启用")
    result = await asyncio.to_thread(live._memory.rebuild_index)
    return result


@router.post("/archive")
async def memory_archive(before_days: float = 30.0):
    """将超过 before_days 天的已归档事实移入 archive.jsonl。"""
    live = get_live()
    if live._memory is None:
        raise HTTPException(status_code=503, detail="记忆模块未启用")
    result = await asyncio.to_thread(live._memory.archive_facts, before_days)
    return result
