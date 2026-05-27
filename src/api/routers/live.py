"""/live 路由：直播会话开关与状态查询。

LiveSession 实例在 lifespan 已构造好（未启动）；这里只是薄薄的 HTTP 包装。
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..deps import get_live

router = APIRouter(prefix="/live", tags=["直播"])


class StartRequest(BaseModel):
    # None = 自动选源（ASR 优先，回退弹幕）
    source: Literal["asr", "danmaku"] | None = None


@router.post("/start")
def start(req: StartRequest):
    try:
        return get_live().start(req.source)
    except RuntimeError as e:
        # 输入源不可用（如未注册弹幕插件、ASR 不支持推送）翻译成 400
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/stop")
def stop():
    return get_live().stop()


@router.get("/status")
def status():
    return get_live().status()
