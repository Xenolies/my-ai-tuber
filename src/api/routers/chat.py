"""/chat 路由：同步、流式、流式+语音三种对话接口。"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from src.core import Message
from src.plugins.tts.base import split_sentences
from ..deps import first_plugin_of, get_pm, safe_first

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["对话"])

# SSE 流结束哨兵（区别于真正的事件 dict）
_SENTINEL = object()


class HistoryTurn(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    message: str
    history: list[HistoryTurn] | None = None


class EmotionMarkModel(BaseModel):
    tag: str
    offset: int


class ChatResponse(BaseModel):
    reply: str                          # LLM 原文（含 [tag]）
    clean_text: str                     # 去标签后的纯文本
    emotions: list[EmotionMarkModel]    # 情绪标签序列


def _build_messages(pm, prompt: str, history: list[HistoryTurn] | None) -> list[dict]:
    """把前端传来的 history 拼到 LLM 的 messages 里。

    LLM 插件自己会附加 system_prompt（当 messages 未传时），
    这里我们手工拼装并保留 system 段，确保多轮对话上下文正确。
    """
    llm = pm.get(first_plugin_of(pm, "llm"))
    msgs: list[dict] = []
    sys_prompt = getattr(llm, "system_prompt", "") or ""
    if sys_prompt:
        msgs.append({"role": "system", "content": sys_prompt})
    for turn in history or []:
        if turn.role in ("user", "assistant") and turn.content:
            msgs.append({"role": turn.role, "content": turn.content})
    msgs.append({"role": "user", "content": prompt})
    return msgs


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
    """同步对话：等 LLM 整段回复，再走 filter 提取标签。"""
    pm = get_pm()
    logger.info("POST /chat 同步对话: %.50s...", req.message)
    messages = _build_messages(pm, req.message, req.history)
    llm_msg = Message(
        type="llm.chat",
        payload=req.message,
        source="api",
        target=safe_first(pm, "llm"),
        meta={"kwargs": {"messages": messages}},
    )
    # PM.dispatch 同步：必须 to_thread，否则会阻塞整个事件循环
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

    顺序与原文一致；标签会被 EmotionStreamer 状态机识别后从文本流中剥离，
    这样前端可以边收边渲染表情切换 + 字幕。
    """
    pm = get_pm()
    logger.info("POST /chat/stream 流式对话: %.50s...", req.message)
    llm_target = safe_first(pm, "llm")
    messages = _build_messages(pm, req.message, req.history)

    # filter 可选；缺了就退化成纯文本流（前端仍能正常显示）
    try:
        filter_target = first_plugin_of(pm, "filter")
        filter_plugin = pm.get(filter_target)
    except RuntimeError:
        filter_plugin = None
    streamer = filter_plugin.make_streamer() if filter_plugin else None

    # 跨线程通信：LLM 在子线程里调 on_delta；通过 asyncio.Queue 推到 SSE 协程
    queue: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def emit(item) -> None:
        # call_soon_threadsafe：从子线程安全地往主 loop 投递 put_nowait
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
                meta={"on_delta": on_delta, "kwargs": {"messages": messages}},
            )
            out = pm.dispatch(msg)
            # 流结束后还可能有缓冲在 streamer 里的字符（比如未闭合的 [）
            if streamer is not None:
                for ev in streamer.flush():
                    emit(ev.to_dict())
            return out.payload or ""
        except Exception as e:
            # 把错误透传给 SSE 协程，让前端能感知失败原因
            emit({"type": "error", "message": f"{type(e).__name__}: {e}"})
            raise
        finally:
            # 无论成功失败都投哨兵，确保 SSE 协程能退出
            emit(_SENTINEL)

    task = asyncio.create_task(asyncio.to_thread(runner))

    async def gen():
        while True:
            item = await queue.get()
            if item is _SENTINEL:
                break
            yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
        # LLM 已结束。若 runner 抛过异常，task 会重抛——这里捕获并发一条 error 事件
        # （error 事件可能已经在 runner 内 emit 过，再补一次也无害；前端按 type==error 处理即可）
        try:
            reply = await task
        except Exception as e:
            err = {"type": "error", "message": f"{type(e).__name__}: {e}"}
            yield f"data: {json.dumps(err, ensure_ascii=False)}\n\n"
            return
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
        # X-Accel-Buffering: no 关 Nginx 缓冲，保证 SSE 实时
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# 句子结束标点（用于判断 split_sentences 返回的最后一段是否完整）
_SENT_END_RE = re.compile(r"[。！？!?\.]$")


def _pop_complete_sentences(text: str) -> tuple[list[str], str]:
    """从累积文本中提取完整句子，返回 ``(完整句列表, 剩余片段)``。

    依赖 ``split_sentences`` 做句边界切分，再根据原文是否以句末标点结尾
    来判断最后一段是否完整。不完整时退回缓冲区等待后续文本。
    """
    if not text or not text.strip():
        return [], ""
    sents = split_sentences(text)
    if not sents:
        return [], ""
    # 原文以句末标点结尾 → 所有句子都完整
    if _SENT_END_RE.search(text.rstrip()):
        return sents, ""
    # 只有一段且不以标点结尾 → 整段都不完整，留在缓冲区
    if len(sents) == 1:
        return [], sents[0]
    # 多段时最后一段可能不完整
    return sents[:-1], sents[-1]


@router.post("/stream-tts")
async def chat_stream_tts(req: ChatRequest):
    """SSE 流式对话 + 实时 TTS。

    在 /chat/stream 的基础上，对 LLM 输出的文本按句边界实时触发 TTS 合成，
    音频以 base64 随 SSE 返回。前端可以边收文本边播放语音，降低首音延迟。

    事件协议（/chat/stream 的超集）：
      - data: {"type":"emotion", "tag":"开心"}           切换情绪
      - data: {"type":"text",    "delta":"..."}         文本增量
      - data: {"type":"audio",   "data":"<base64_wav>", "text":"句子内容"}
      - data: {"type":"done", "reply":"原文", "clean_text":"...", "emotions":[...]}
      - data: {"type":"error", "message":"..."}
    """
    pm = get_pm()
    llm_target = safe_first(pm, "llm")
    tts_target = safe_first(pm, "tts")
    messages = _build_messages(pm, req.message, req.history)

    try:
        filter_target = first_plugin_of(pm, "filter")
        filter_plugin = pm.get(filter_target)
    except RuntimeError:
        filter_plugin = None
    streamer = filter_plugin.make_streamer() if filter_plugin else None

    queue: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()

    # TTS 线程池：并行合成相邻句子
    tts_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="tts-stream")

    # 累积文本缓冲区（只在 LLM 线程内读写，无线程安全问题）
    text_buffer = ""

    def emit(item) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, item)

    def on_delta(delta: str) -> None:
        nonlocal text_buffer
        # 1) 情绪标签 + 文本增量；同时收集纯文本用于 TTS
        if streamer is None:
            emit({"type": "text", "delta": delta})
            text_buffer += delta
        else:
            for ev in streamer.feed(delta):
                emit(ev.to_dict())
                if ev.type == "text" and ev.text:
                    text_buffer += ev.text

        # 2) 按句边界触发 TTS（只用 streamer 过滤后的纯文本）
        complete, text_buffer = _pop_complete_sentences(text_buffer)
        for sent in complete:
            tts_executor.submit(_synthesize_and_emit, sent)

    def _synthesize_and_emit(text: str) -> None:
        try:
            msg = Message(
                type="tts.synthesize",
                payload=text,
                source="api",
                target=tts_target,
            )
            out = pm.dispatch(msg)
            if out.payload:
                emit({
                    "type": "audio",
                    "data": base64.b64encode(out.payload).decode(),
                    "text": text,
                })
        except Exception as e:
            emit({"type": "error", "message": f"TTS 合成失败: {e}"})

    def runner() -> str:
        try:
            msg = Message(
                type="llm.chat.stream",
                payload=req.message,
                source="api",
                target=llm_target,
                meta={"on_delta": on_delta, "kwargs": {"messages": messages}},
            )
            out = pm.dispatch(msg)
            # 流结束后 flush streamer 残余
            if streamer is not None:
                for ev in streamer.flush():
                    emit(ev.to_dict())
            # 合成缓冲区剩余的文本
            if text_buffer.strip():
                _synthesize_and_emit(text_buffer.strip())
            return out.payload or ""
        except Exception as e:
            emit({"type": "error", "message": f"{type(e).__name__}: {e}"})
            raise
        finally:
            emit(_SENTINEL)

    task = asyncio.create_task(asyncio.to_thread(runner))

    async def gen():
        try:
            while True:
                item = await queue.get()
                if item is _SENTINEL:
                    break
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
            try:
                reply = await task
            except Exception as e:
                err = {"type": "error", "message": f"{type(e).__name__}: {e}"}
                yield f"data: {json.dumps(err, ensure_ascii=False)}\n\n"
                return
            clean_text, marks = await asyncio.to_thread(_run_filter, pm, reply)
            done = {
                "type": "done",
                "reply": reply,
                "clean_text": clean_text,
                "emotions": marks,
            }
            yield f"data: {json.dumps(done, ensure_ascii=False)}\n\n"
        finally:
            tts_executor.shutdown(wait=False)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
