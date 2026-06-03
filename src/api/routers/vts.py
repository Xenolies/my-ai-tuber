"""/vts 路由：从 VTube Studio 拉面部追踪参数（SSE）。

历史背景：曾用于把 VTS 追踪数据推给 web 端 Live2D 模型做"镜像渲染"；
现在 web 端废弃，本路由仅作为调试工具保留。直播链路里 VTS 的写命令
（表情切换）走 ``vts.expression.activate`` 消息，由 LiveSession 直接发起。
"""
from __future__ import annotations

import logging

import asyncio
import json

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from src.core import Message
from ..deps import first_plugin_of, get_pm

logger = logging.getLogger(__name__)

router = APIRouter(tags=["vts"])


@router.get("/vts/stream")
async def vts_stream():
    logger.info("GET /vts/stream 已连接")
    """SSE 推送 VTube Studio 面部追踪参数（约 20fps）。"""
    pm = get_pm()
    vts_name = first_plugin_of(pm, "vts")

    async def event_generator():
        while True:
            msg = Message(type="vts.get_params", target=vts_name)
            reply = await asyncio.to_thread(pm.dispatch, msg)
            params = reply.payload or {}
            yield f"data: {json.dumps(params, ensure_ascii=False)}\n\n"
            # 50ms ≈ 20fps，与 VTS 内部追踪刷新率匹配
            await asyncio.sleep(0.05)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/vts/hotkeys")
async def vts_hotkeys():
    logger.debug("GET /vts/hotkeys")
    """列出 VTS 当前模型可用的所有 hotkey，供用户填到 vts_expression_map.yaml。

    返回的 hotkeyID 可粘到 ``hotkeys.{tag}: "<id>"`` 段，由表情标签触发。
    """
    pm = get_pm()
    vts_name = first_plugin_of(pm, "vts")
    msg = Message(
        type="vts.hotkey.list",
        payload={},
        source="api",
        target=vts_name,
    )
    out = await asyncio.to_thread(pm.dispatch, msg)
    return out.payload or {}
