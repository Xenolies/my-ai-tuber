from __future__ import annotations

import asyncio
import json
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, UploadFile, File
from fastapi.responses import Response
from pydantic import BaseModel

from src.core import Message
from ..deps import first_plugin_of, get_pm

router = APIRouter(tags=["音频"])


class TTSRequest(BaseModel):
    text: str
    voice: str | None = None
    rate: str | None = None
    volume: str | None = None
    apply_filter: bool = True   # 是否走 filter 剥离 [tag]；默认 True


def _safe_first(pm, kind: str) -> str:
    try:
        return first_plugin_of(pm, kind)
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))


def _build_tts_msg(text: str, target: str, req: TTSRequest | None) -> Message:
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
    # HTTP 头只允许 latin-1，中文 tag 必须做 percent-encoding
    emotions_header = quote(json.dumps(marks, ensure_ascii=False), safe="")
    headers = {
        "Content-Disposition": f'inline; filename="{filename}"',
        "X-Emotions": emotions_header,
        "Access-Control-Expose-Headers": "X-Emotions",
    }
    return Response(content=audio, media_type="audio/mpeg", headers=headers)


@router.post("/pipeline")
async def pipeline(file: UploadFile = File(...)):
    pm = get_pm()
    audio = await file.read()

    asr_msg = Message(
        type="asr.transcribe", payload=audio, source="api", target=_safe_first(pm, "asr")
    )
    asr_out = await asyncio.to_thread(pm.dispatch, asr_msg)

    llm_msg = Message(
        type="llm.chat", payload=asr_out.payload, source="api", target=_safe_first(pm, "llm")
    )
    llm_out = await asyncio.to_thread(pm.dispatch, llm_msg)

    clean_text, marks = await asyncio.to_thread(_run_filter, pm, llm_out.payload or "")

    tts_msg = _build_tts_msg(clean_text, _safe_first(pm, "tts"), req=None)
    tts_out = await asyncio.to_thread(pm.dispatch, tts_msg)

    return _audio_response(tts_out.payload, marks, "reply.mp3")


@router.post("/tts")
async def tts(req: TTSRequest):
    pm = get_pm()
    if req.apply_filter:
        clean_text, marks = await asyncio.to_thread(_run_filter, pm, req.text)
    else:
        clean_text, marks = req.text, []
    msg = _build_tts_msg(clean_text, _safe_first(pm, "tts"), req=req)
    out = await asyncio.to_thread(pm.dispatch, msg)
    return _audio_response(out.payload, marks, "tts.mp3")
