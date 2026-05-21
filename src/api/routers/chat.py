from __future__ import annotations

import asyncio
import json
from queue import Empty, Queue

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from src.core import Message
from ..deps import first_plugin_of, get_pm

router = APIRouter(prefix="/chat", tags=["对话"])

_SENTINEL = object()


class ChatRequest(BaseModel):
    message: str


class EmotionMarkModel(BaseModel):
    tag: str
    offset: int


class ChatResponse(BaseModel):
    reply: str                          # LLM 原文（含 [tag]）
    clean_text: str                     # 去标签后的纯文本
    emotions: list[EmotionMarkModel]    # 情绪标签序列


def _safe_first(pm, kind: str) -> str:
    try:
        return first_plugin_of(pm, kind)
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))


def _run_filter(pm, text: str) -> tuple[str, list[dict]]:
    """通过 filter 插件解析情绪标签。无 filter 时直接返回原文。"""
    try:
        target = first_plugin_of(pm, "filter")
    except RuntimeError:
        return text, []
    msg = Message(type="filter.process", payload=text, source="api", target=target)
    out = pm.dispatch(msg).payload or {}
    return out.get("clean_text", text), out.get("marks", [])


@router.post("", response_model=ChatResponse)
async def chat(req: ChatRequest):
    pm = get_pm()
    llm_msg = Message(
        type="llm.chat", payload=req.message, source="api", target=_safe_first(pm, "llm")
    )
    llm_out = await asyncio.to_thread(pm.dispatch, llm_msg)
    reply = llm_out.payload or ""
    clean_text, marks = await asyncio.to_thread(_run_filter, pm, reply)
    return ChatResponse(reply=reply, clean_text=clean_text, emotions=marks)


@router.post("/stream")
async def chat_stream(req: ChatRequest):
    """SSE 流式对话。事件协议：
      - data: {"type":"emotion", "tag":"开心"}        切换情绪
      - data: {"type":"text",    "delta":"..."}      文本增量
      - data: {"type":"done", "reply":"原文", "clean_text":"...", "emotions":[...]}
    顺序与原文一致；标签会被状态机识别后从文本流中剥离。
    """
    pm = get_pm()
    llm_target = _safe_first(pm, "llm")

    try:
        filter_target = first_plugin_of(pm, "filter")
        filter_plugin = pm.get(filter_target)
    except RuntimeError:
        filter_plugin = None
    streamer = filter_plugin.make_streamer() if filter_plugin else None

    queue: Queue = Queue()
    loop = asyncio.get_running_loop()

    def emit(item) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, item)

    def on_delta(delta: str) -> None:
        if streamer is None:
            emit({"type": "text", "delta": delta})
            return
        for ev in streamer.feed(delta):
            emit(ev.to_dict())

    def runner() -> str:
        try:
            msg = Message(
                type="llm.chat.stream",
                payload=req.message,
                source="api",
                target=llm_target,
                meta={"on_delta": on_delta},
            )
            out = pm.dispatch(msg)
            if streamer is not None:
                for ev in streamer.flush():
                    emit(ev.to_dict())
            return out.payload or ""
        finally:
            emit(_SENTINEL)

    task = asyncio.create_task(asyncio.to_thread(runner))

    async def gen():
        while True:
            try:
                item = queue.get_nowait()
            except Empty:
                await asyncio.sleep(0.01)
                continue
            if item is _SENTINEL:
                break
            yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
        reply = await task
        clean_text, marks = await asyncio.to_thread(_run_filter, pm, reply)
        done = {
            "type": "done",
            "reply": reply,
            "clean_text": clean_text,
            "emotions": marks,
        }
        yield f"data: {json.dumps(done, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
