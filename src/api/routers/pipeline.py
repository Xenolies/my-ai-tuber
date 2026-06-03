"""/pipeline 与 /tts 路由：音频相关接口。

  - /pipeline: 上传音频→ASR→LLM→filter→TTS，整条链路一次走完，返回最终音频
  - /tts: 直接合成（可选先经 filter 剥离情绪标签）
"""
from __future__ import annotations

import logging

import asyncio
import json
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, UploadFile, File
from fastapi.responses import Response
from pydantic import BaseModel

from src.core import Message
from ..deps import first_plugin_of, get_pm, safe_first

logger = logging.getLogger(__name__)

router = APIRouter(tags=["音频"])


class TTSRequest(BaseModel):
    text: str
    voice: str | None = None
    rate: str | None = None
    volume: str | None = None
    apply_filter: bool = True   # 是否走 filter 剥离 [tag]；默认 True


def _build_tts_msg(text: str, target: str, req: TTSRequest | None) -> Message:
    """把 TTSRequest 的可选字段透传到 meta.kwargs。"""
    kwargs: dict = {}
    if req is not None:
        if req.voice:
            kwargs["voice"] = req.voice
        if req.rate:
            kwargs["rate"] = req.rate
        if req.volume:
            kwargs["volume"] = req.volume
    meta = {"kwargs": kwargs} if kwargs else {}
    return Message(type="tts.synthesize", payload=text, source="api", target=target, meta=meta)


def _run_filter(pm, text: str) -> tuple[str, list[dict]]:
    try:
        target = first_plugin_of(pm, "filter")
    except RuntimeError:
        return text, []
    msg = Message(type="filter.process", payload=text, source="api", target=target)
    out = pm.dispatch(msg).payload or {}
    return out.get("clean_text", text), out.get("marks", [])


def _audio_response(audio: bytes, marks: list[dict], filename: str) -> Response:
    """返回 mp3 + 把情绪标签塞进 X-Emotions 头。

    HTTP 头只允许 latin-1，中文 tag 需 percent-encoding；
    跨域时还得让浏览器能读到这个自定义头（CORS expose_headers 已配）。
    """
    emotions_header = quote(json.dumps(marks, ensure_ascii=False), safe="")
    headers = {
        "Content-Disposition": f'inline; filename="{filename}"',
        "X-Emotions": emotions_header,
        "Access-Control-Expose-Headers": "X-Emotions",
    }
    return Response(content=audio, media_type="audio/mpeg", headers=headers)


@router.post("/pipeline")
async def pipeline(file: UploadFile = File(...)):
    logger.info("POST /pipeline")
    """端到端：上传音频 → ASR → LLM → filter → TTS。

    每步独立 try/except：失败时 500 错误明确指出在哪一步挂掉，
    方便前端/调试人员定位（比单一 500 'something went wrong' 友好得多）。
    """
    pm = get_pm()
    audio = await file.read()

    try:
        asr_msg = Message(
            type="asr.transcribe", payload=audio, source="api", target=safe_first(pm, "asr")
        )
        asr_out = await asyncio.to_thread(pm.dispatch, asr_msg)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"ASR 失败: {type(e).__name__}: {e}")

    try:
        llm_msg = Message(
            type="llm.chat", payload=asr_out.payload, source="api", target=safe_first(pm, "llm")
        )
        llm_out = await asyncio.to_thread(pm.dispatch, llm_msg)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"LLM 失败: {type(e).__name__}: {e}")

    try:
        clean_text, marks = await asyncio.to_thread(_run_filter, pm, llm_out.payload or "")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Filter 失败: {type(e).__name__}: {e}")

    try:
        tts_msg = _build_tts_msg(clean_text, safe_first(pm, "tts"), req=None)
        tts_out = await asyncio.to_thread(pm.dispatch, tts_msg)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"TTS 失败: {type(e).__name__}: {e}")

    return _audio_response(tts_out.payload, marks, "reply.mp3")


@router.post("/tts")
async def tts(req: TTSRequest):
    logger.info("POST /tts apply_filter=%s", req.apply_filter)
    """文本转语音。``apply_filter=False`` 用于已经清洗过的文本（比如 /chat/stream 的 done.clean_text）。"""
    pm = get_pm()
    if req.apply_filter:
        clean_text, marks = await asyncio.to_thread(_run_filter, pm, req.text)
    else:
        clean_text, marks = req.text, []
    msg = _build_tts_msg(clean_text, safe_first(pm, "tts"), req=req)
    out = await asyncio.to_thread(pm.dispatch, msg)
    return _audio_response(out.payload, marks, "tts.mp3")
