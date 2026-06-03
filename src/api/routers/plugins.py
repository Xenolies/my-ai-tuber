"""/plugins 路由：列出已注册插件，调试用。"""
from __future__ import annotations

import logging

from fastapi import APIRouter

from ..deps import get_pm

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/plugins", tags=["插件"])


@router.get("")
async def list_plugins():
    pm = get_pm()
    logger.info("GET /plugins")
    return {"plugins": pm.list()}
