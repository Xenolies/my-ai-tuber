"""/monologue 路由：自言自语生成（LLM + filter + 可选 TTS）。"""
from __future__ import annotations

import logging

import asyncio
import base64

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from src.core import Message
from ..deps import get_live, get_pm, safe_first

logger = logging.getLogger(__name__)

router = APIRouter(tags=["自言自语"])


class HistoryTurn(BaseModel):
    role: str
    content: str


class MonologueRequest(BaseModel):
    history: list[HistoryTurn] | None = None
    with_audio: bool = True


class EmotionMarkModel(BaseModel):
    tag: str
    offset: int


class MonologueResponse(BaseModel):
    raw: str
    clean_text: str
    emotions: list[EmotionMarkModel]
    audio_base64: str | None = None


class MonologueStartRequest(BaseModel):
    """全部可选。不传走 LiveSession 构造时的默认值（来自 Monologue 段配置）。"""
    idle_seconds: float | None = None
    jitter_seconds: float | None = None
    history_size: int | None = None


@router.post("/monologue", response_model=MonologueResponse)
async def monologue(req: MonologueRequest):
    logger.info("POST /monologue with_audio=%s", req.with_audio)
    """生成一句自言自语（单次调用，与后台守望线程独立）。

    monologue 插件内部会自己调 LLM + filter，所以这里只 dispatch 一次；
    然后按需补一次 TTS 把音频以 base64 嵌入响应（前端可直接解码播放）。
    """
    pm = get_pm()
    target = safe_first(pm, "monologue")
    history = [t.model_dump() for t in (req.history or [])]
    msg = Message(
        type="monologue.generate",
        payload=history,
        source="api",
        target=target,
    )
    out = await asyncio.to_thread(pm.dispatch, msg)
    result = out.payload or {}
    raw = result.get("raw", "")
    clean_text = result.get("clean_text", raw)
    marks = result.get("marks", [])

    audio_b64: str | None = None
    if req.with_audio and clean_text.strip():
        tts_target = safe_first(pm, "tts")
        tts_msg = Message(
            type="tts.synthesize",
            payload=clean_text,
            source="api",
            target=tts_target,
        )
        tts_out = await asyncio.to_thread(pm.dispatch, tts_msg)
        if tts_out.payload:
            audio_b64 = base64.b64encode(tts_out.payload).decode("ascii")

    return MonologueResponse(
        raw=raw,
        clean_text=clean_text,
        emotions=marks,
        audio_base64=audio_b64,
    )


# ---- 自言自语后台线程的独立启停 ----
# 与 /live/start /live/stop 完全解耦：
#   - 只开自言自语：POST /monologue/start，输入源 worker 不动
#   - 只开输入源：POST /live/start，自言自语线程不动
# 两者可任意组合。

@router.post("/monologue/start")
async def monologue_start(req: MonologueStartRequest | None = None):
    logger.info("POST /monologue/start")
    """启动自言自语后台守望线程；已运行时直接返回当前状态。"""
    live = get_live()
    payload = (req or MonologueStartRequest()).model_dump(exclude_none=True)
    try:
        # start_monologue 内部用 _mono_lock 同步，可直接在线程外调
        return await asyncio.to_thread(live.start_monologue, **payload)
    except RuntimeError as e:
        # monologue 插件未注册：HTTP 400 比 500 更直观
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/monologue/stop")
async def monologue_stop():
    logger.info("POST /monologue/stop")
    """停止自言自语后台守望线程；未运行时返回当前状态（幂等）。"""
    live = get_live()
    return await asyncio.to_thread(live.stop_monologue)


@router.get("/monologue/status")
async def monologue_status():
    """轻量查询：只返回 monologue 相关字段，避免管理后台轮询时拉全部。"""
    live = get_live()
    full = live.status()
    return {
        "running": full.get("monologue_running", False),
        "available": full.get("monologue_available", False),
    }
