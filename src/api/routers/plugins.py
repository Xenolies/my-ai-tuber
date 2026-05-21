from __future__ import annotations

from fastapi import APIRouter

from ..deps import get_pm

router = APIRouter(prefix="/plugins", tags=["插件"])


@router.get("")
async def list_plugins():
    pm = get_pm()
    return {"plugins": pm.list()}
