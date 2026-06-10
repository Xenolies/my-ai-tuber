"""/ws WebSocket 路由：全双工 ASR + LLM + TTS 通道。

协议（JSON 文本帧）：

客户端 → 服务端:
  {"type":"chat",      "message":"...", "history":[...]}
  {"type":"chat_tts",  "message":"...", "history":[...]}
  {"type":"asr_audio", "data":"<base64_pcm>"}
  {"type":"asr_end"}

服务端 → 客户端:
  {"type":"text",      "delta":"..."}
  {"type":"emotion",   "tag":"开心"}
  {"type":"audio",     "data":"<base64>", "text":"..."}
  {"type":"transcript","text":"..."}
  {"type":"done",      "reply":"...", "clean_text":"...", "emotions":[...]}
  {"type":"error",     "message":"..."}
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re as _re
import time
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from src.core import Message
from src.plugins.tts.base import split_sentences_aggressive
from ..deps import first_plugin_of, get_pm, safe_first

logger = logging.getLogger(__name__)

router = APIRouter()

_SENTINEL = object()
_AGGRESSIVE_MAX_CHARS = 20
_AGGRESSIVE_END_RE = _re.compile(r"[。！？!?\.，,；;：:]$")


# ── 工具函数 ────────────────────────────────────────────────


def _pop_complete_sentences(
    text: str, max_chars: int = _AGGRESSIVE_MAX_CHARS,
) -> tuple[list[str], str]:
    """低延迟句子提取：逗号即 flush 边界，超 max_chars 强制切分。"""
    if not text or not text.strip():
        return [], ""
    sents = split_sentences_aggressive(text, max_chars=max_chars)
    if not sents:
        return [], ""
    if _AGGRESSIVE_END_RE.search(text.rstrip()):
        return sents, ""
    if len(sents) == 1:
        return (sents, "") if len(sents[0]) >= max_chars else ([], sents[0])
    return (sents, "") if len(sents[-1]) >= max_chars else (sents[:-1], sents[-1])


def _build_messages(pm, prompt: str, history: list[dict] | None) -> list[dict]:
    llm = pm.get(first_plugin_of(pm, "llm"))
    msgs: list[dict] = []
    sys_prompt = getattr(llm, "system_prompt", "") or ""
    if sys_prompt:
        msgs.append({"role": "system", "content": sys_prompt})
    for turn in history or []:
        if turn.get("role") in ("user", "assistant") and turn.get("content"):
            msgs.append({"role": turn["role"], "content": turn["content"]})
    msgs.append({"role": "user", "content": prompt})
    return msgs


def _run_filter(pm, text: str) -> tuple[str, list[dict]]:
    try:
        target = first_plugin_of(pm, "filter")
    except RuntimeError:
        return text, []
    msg = Message(type="filter.process", payload=text, source="ws", target=target)
    out = pm.dispatch(msg).payload or {}
    return out.get("clean_text", text), out.get("marks", [])


# ── WebSocket 端点 ───────────────────────────────────────────


@router.websocket("/ws/chat")
async def ws_chat(ws: WebSocket):
    await ws.accept()
    pm = get_pm()
    logger.info("[ws] 客户端已连接")

    asr_buffer = bytearray()

    try:
        while True:
            raw = await ws.receive_text()
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                await ws.send_json({"type": "error", "message": "JSON 解析失败"})
                continue

            msg_type = data.get("type", "")

            if msg_type == "chat":
                await _run_chat(ws, pm, data, with_tts=False)
            elif msg_type == "chat_tts":
                await _run_chat(ws, pm, data, with_tts=True)
            elif msg_type == "asr_audio":
                try:
                    chunk = base64.b64decode(data.get("data", ""))
                    asr_buffer.extend(chunk)
                except Exception as e:
                    await ws.send_json({"type": "error", "message": f"音频解码失败: {e}"})
            elif msg_type == "asr_end":
                await _run_asr_end(ws, pm, asr_buffer)
                asr_buffer.clear()
            else:
                await ws.send_json({"type": "error", "message": f"未知消息类型: {msg_type}"})

    except WebSocketDisconnect:
        logger.info("[ws] 客户端断开连接")
    except Exception as e:
        logger.exception("[ws] 未预期错误: %s")


# ── 处理函数 ─────────────────────────────────────────────────


async def _run_chat(ws: WebSocket, pm, data: dict, *, with_tts: bool):
    prompt = (data.get("message") or "").strip()
    history = data.get("history")
    if not prompt:
        await ws.send_json({"type": "error", "message": "message 不能为空"})
        return

    llm_target = safe_first(pm, "llm")
    messages = _build_messages(pm, prompt, history)

    # filter + streamer
    try:
        filter_plugin = pm.get(first_plugin_of(pm, "filter"))
    except RuntimeError:
        filter_plugin = None
    streamer = filter_plugin.make_streamer() if filter_plugin else None

    queue: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def emit(item) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, item)

    if with_tts:
        await _chat_tts(ws, pm, prompt, messages, llm_target, streamer, queue, emit)
    else:
        await _chat_stream(ws, pm, prompt, messages, llm_target, streamer, queue, emit)


async def _chat_stream(
    ws: WebSocket, pm, prompt: str, messages: list[dict],
    llm_target: str, streamer, queue: asyncio.Queue, emit,
):
    """纯流式对话（无 TTS）。"""
    t_start = time.perf_counter()
    _first_text = True

    def on_delta(delta: str) -> None:
        nonlocal _first_text
        if streamer is None:
            if _first_text and delta:
                _first_text = False
                logger.info("[ws] TTFT=%.3fs (stream, e2e 首字)", time.perf_counter() - t_start)
            emit({"type": "text", "delta": delta})
            return
        for ev in streamer.feed(delta):
            emit(ev.to_dict())
            if _first_text and ev.type == "text" and ev.text:
                _first_text = False
                logger.info("[ws] TTFT=%.3fs (stream, e2e 首字)", time.perf_counter() - t_start)

    def runner() -> str:
        try:
            out = pm.dispatch(Message(
                type="llm.chat.stream",
                payload=prompt,
                source="ws",
                target=llm_target,
                meta={"on_delta": on_delta, "kwargs": {"messages": messages}},
            ))
            if streamer is not None:
                for ev in streamer.flush():
                    emit(ev.to_dict())
            return out.payload or ""
        except Exception as e:
            emit({"type": "error", "message": f"{type(e).__name__}: {e}"})
            raise
        finally:
            emit(_SENTINEL)

    task = asyncio.create_task(asyncio.to_thread(runner))

    try:
        while True:
            item = await queue.get()
            if item is _SENTINEL:
                break
            await ws.send_json(item)
        reply = await task
    except Exception as e:
        await ws.send_json({"type": "error", "message": f"{type(e).__name__}: {e}"})
        return

    clean_text, marks = await asyncio.to_thread(_run_filter, pm, reply)
    await ws.send_json({
        "type": "done",
        "reply": reply,
        "clean_text": clean_text,
        "emotions": marks,
    })


async def _chat_tts(
    ws: WebSocket, pm, prompt: str, messages: list[dict],
    llm_target: str, streamer, queue: asyncio.Queue, emit,
):
    """流式对话 + 实时 TTS（按逗号/句号边界即时合成）。

    关键：TTS 合成是异步提交到线程池的，runner 在发出 _SENTINEL 前
    必须等待所有 TTS future 完成，否则音频事件会被丢弃。
    """
    from concurrent.futures import Future

    tts_target = safe_first(pm, "tts")
    tts_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ws-tts")

    t_start = time.perf_counter()
    # 用 list 作可变容器（LLM 子线程写入）
    buf: list[str] = [""]
    # 收集所有异步提交的 TTS future（on_delta 与 runner 在同一线程，无线程安全问题）
    tts_futures: list[Future] = []
    _first_text = True

    def synthesize_and_emit(text: str):
        try:
            out = pm.dispatch(Message(
                type="tts.synthesize",
                payload=text,
                source="ws",
                target=tts_target,
            ))
            if out.payload:
                emit({
                    "type": "audio",
                    "data": base64.b64encode(out.payload).decode(),
                    "text": text,
                })
        except Exception as e:
            emit({"type": "error", "message": f"TTS 合成失败: {e}"})

    def on_delta(delta: str) -> None:
        nonlocal _first_text
        # 1) 情绪标签 + 文本增量
        if streamer is None:
            if _first_text and delta:
                _first_text = False
                logger.info("[ws] TTFT=%.3fs (chat_tts, e2e 首字)", time.perf_counter() - t_start)
            emit({"type": "text", "delta": delta})
            buf[0] += delta
        else:
            for ev in streamer.feed(delta):
                emit(ev.to_dict())
                if _first_text and ev.type == "text" and ev.text:
                    _first_text = False
                    logger.info("[ws] TTFT=%.3fs (chat_tts, e2e 首字)", time.perf_counter() - t_start)
                if ev.type == "text" and ev.text:
                    buf[0] += ev.text

        # 2) 按句边界触发 TTS（低延迟：逗号即边界）
        complete, remaining = _pop_complete_sentences(buf[0])
        buf[0] = remaining
        for sent in complete:
            tts_futures.append(tts_executor.submit(synthesize_and_emit, sent))

    def runner() -> str:
        try:
            out = pm.dispatch(Message(
                type="llm.chat.stream",
                payload=prompt,
                source="ws",
                target=llm_target,
                meta={"on_delta": on_delta, "kwargs": {"messages": messages}},
            ))
            # flush streamer 残余
            if streamer is not None:
                for ev in streamer.flush():
                    emit(ev.to_dict())
            # 合成缓冲区剩余文本（同步，在当前线程）
            if buf[0].strip():
                synthesize_and_emit(buf[0].strip())
            # 等待所有异步 TTS 任务完成，确保音频事件先于 _SENTINEL 入队
            for fut in tts_futures:
                try:
                    fut.result()
                except Exception:
                    pass
            return out.payload or ""
        except Exception as e:
            emit({"type": "error", "message": f"{type(e).__name__}: {e}"})
            raise
        finally:
            emit(_SENTINEL)

    task = asyncio.create_task(asyncio.to_thread(runner))

    try:
        while True:
            item = await queue.get()
            if item is _SENTINEL:
                break
            await ws.send_json(item)
        reply = await task
    except Exception as e:
        await ws.send_json({"type": "error", "message": f"{type(e).__name__}: {e}"})
        return
    finally:
        tts_executor.shutdown(wait=False)

    clean_text, marks = await asyncio.to_thread(_run_filter, pm, reply)
    await ws.send_json({
        "type": "done",
        "reply": reply,
        "clean_text": clean_text,
        "emotions": marks,
    })


async def _run_asr_end(ws: WebSocket, pm, asr_buffer: bytearray):
    """触发 ASR 转写。"""
    if not asr_buffer:
        await ws.send_json({"type": "error", "message": "没有累积的音频数据"})
        return

    asr_target = safe_first(pm, "asr")
    audio_bytes = bytes(asr_buffer)
    logger.info("[ws] ASR 转写 %d 字节", len(audio_bytes))

    try:
        text = await asyncio.to_thread(
            lambda: pm.dispatch(Message(
                type="asr.transcribe",
                payload=audio_bytes,
                source="ws",
                target=asr_target,
            )).payload or ""
        )
        await ws.send_json({"type": "transcript", "text": text})
        logger.info("[ws] ASR 结果: %s", text)
    except Exception as e:
        await ws.send_json({"type": "error", "message": f"ASR 转写失败: {e}"})
