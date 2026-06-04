"""/live 路由：直播会话开关与状态查询。

LiveSession 实例在 lifespan 已构造好（未启动）；这里只是薄薄的 HTTP 包装。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..deps import get_live

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/live", tags=["直播"])


class StartRequest(BaseModel):
    source: Literal["asr", "danmaku"] | None = None


class InjectRequest(BaseModel):
    """管理员从后台手动注入文本（更正 ASR / 直接文字对话）。"""
    text: str
    user: str = "管理员"


@router.post("/start")
async def start(req: StartRequest):
    logger.info("POST /live/start source=%s", req.source)
    try:
        return await asyncio.to_thread(get_live().start, req.source)
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/stop")
async def stop():
    logger.info("POST /live/stop")
    return await asyncio.to_thread(get_live().stop)


@router.post("/inject")
async def inject(req: InjectRequest):
    """管理员从后台注入文本，走完整 live 流水线（LLM→TTS→播放）。

    不要求 live session 已启动——只要 worker 在跑就能处理；
    若未启动则临时塞入队列，等下次 start 时处理。
    """
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="文本不能为空")
    logger.info("POST /live/inject user=%s text=%s", req.user, text[:60])
    live = get_live()
    live.inject_text(text, user=req.user)
    return {"ok": True, "text": text}


@router.get("/status")
def status():
    return get_live().status()
