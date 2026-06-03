"""/devices 路由：枚举本地音频设备（麦克风 / 音响），供前端下拉选择。

通过 sounddevice (PortAudio) 查询本地设备。Windows 下同一物理设备在多个
hostapi（MME / DirectSound / WASAPI / WDM-KS）下会重复出现，这里只保留
WASAPI；非 Windows 平台不做过滤。
"""
from __future__ import annotations

import logging

import asyncio
import sys
from typing import Any

from fastapi import APIRouter, HTTPException

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/devices", tags=["设备"])


def _query_audio_devices() -> dict[str, Any]:
    import sounddevice as sd

    hostapis = sd.query_hostapis()
    devices = sd.query_devices()
    default_in, default_out = sd.default.device

    wasapi_idx: int | None = None
    if sys.platform == "win32":
        for i, h in enumerate(hostapis):
            if h.get("name") == "Windows WASAPI":
                wasapi_idx = i
                break

    inputs: list[dict[str, Any]] = []
    outputs: list[dict[str, Any]] = []
    for idx, dev in enumerate(devices):
        if wasapi_idx is not None and dev["hostapi"] != wasapi_idx:
            continue
        item = {
            "index": idx,
            "name": dev["name"],
            "hostapi": hostapis[dev["hostapi"]]["name"],
            "default_samplerate": dev["default_samplerate"],
        }
        if dev["max_input_channels"] > 0:
            inputs.append({**item, "channels": dev["max_input_channels"], "is_default": idx == default_in})
        if dev["max_output_channels"] > 0:
            outputs.append({**item, "channels": dev["max_output_channels"], "is_default": idx == default_out})

    return {"inputs": inputs, "outputs": outputs}


@router.get("/audio")
async def list_audio_devices():
    """返回本地麦克风（inputs）与音响（outputs）列表。"""
    logger.info("GET /devices/audio")
    try:
        return await asyncio.to_thread(_query_audio_devices)
    except ImportError as e:
        raise HTTPException(500, f"sounddevice 未安装: {e}")
    except Exception as e:
        raise HTTPException(500, f"枚举音频设备失败: {e}")
