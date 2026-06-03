"""CLI 入口：最小可玩的对话环境（不走 HTTP）。

直播场景已迁到 FastAPI + LiveSession，这个文件主要用于：
  - 不开服务时快速本地测试 LLM/TTS/filter 链路
  - 看流式打字 + 情绪标签实时切换效果（控制台彩色输出）

支持空闲一段时间后自动 monologue（自言自语），可在 config.yaml 的
``Monologue`` 段调整间隔与抖动。

注意：与 ``src/api/__init__.py`` 中的装配是独立的两套 PluginManager；
跑 CLI 不影响 HTTP 服务，反之亦然。
"""
from __future__ import annotations

import json
import logging
import random
import sys
import threading
import time
from pathlib import Path
from queue import Empty, Queue

import yaml

from src.core import Message, PluginManager, build_plugin_manager, load_persona

logger = logging.getLogger(__name__)

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "config.yaml"
OUTPUT_DIR = Path(__file__).resolve().parent.parent / "output"


def build_manager_and_config() -> tuple[PluginManager, dict]:
    """读 config.yaml + persona.yaml，调用公共 bootstrap 装配 PM。

    与 ``api/deps.py:init_plugin_manager`` 共享 ``core.bootstrap`` 的注入逻辑，
    避免 system_prompt / allowed_tags 注入规则分叉。
    """
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}

    plugin_cfg = config.get("Plugin", {}) or {}
    persona = load_persona()
    pm, _system_prompt = build_plugin_manager(plugin_cfg, persona)
    return pm, config


def _run_tts_and_save(pm: PluginManager, text: str, out_path: Path) -> float:
    """合成 TTS 并落盘到 ``output/``，返回耗时（秒）。"""
    tts_plugin = pm.get_by_kind("tts")[0]
    tts_in = Message(
        type="tts.synthesize", payload=text, source="main", target=tts_plugin.name
    )
    t0 = time.perf_counter()
    tts_out = pm.dispatch(tts_in)
    t_tts = time.perf_counter() - t0
    OUTPUT_DIR.mkdir(exist_ok=True)
    out_path.write_bytes(tts_out.payload)
    print(f"[TTS -> 音频] {len(tts_out.payload)}B  已保存 {out_path}  耗时 {t_tts*1000:.0f}ms")
    return t_tts


def run_once(pm: PluginManager, text: str, index: int, history: list[dict]) -> None:
    """单轮对话：流式 LLM → filter 增量 → 完整 filter → TTS 落盘 → 更新 history。"""
    logger.info("CLI 第 %d 轮对话: %.50s...", index, text)
    t_start = time.perf_counter()

    llm_plugin = pm.get_by_kind("llm")[0]
    filter_plugins = pm.get_by_kind("filter")
    emotion_filter = filter_plugins[0] if filter_plugins else None
    streamer = emotion_filter.make_streamer() if emotion_filter else None

    first_token_at: float | None = None
    raw_chunks: list[str] = []
    sys.stdout.write("[LLM -> 回复] ")
    sys.stdout.flush()

    def on_delta(delta: str) -> None:
        nonlocal first_token_at
        if first_token_at is None:
            first_token_at = time.perf_counter()
        raw_chunks.append(delta)
        if streamer is None:
            sys.stdout.write(delta)
            sys.stdout.flush()
            return
        # filter 状态机解析 [tag]：emotion 用青色 ANSI 高亮，普通文本直出
        for ev in streamer.feed(delta):
            if ev.type == "emotion":
                sys.stdout.write(f"\033[36m<{ev.tag}>\033[0m")
            else:
                sys.stdout.write(ev.text)
            sys.stdout.flush()

    llm_in = Message(
        type="llm.chat.stream",
        payload=text,
        source="main",
        target=llm_plugin.name,
        meta={"on_delta": on_delta},
    )
    t_llm0 = time.perf_counter()
    llm_out = pm.dispatch(llm_in)
    t_llm = time.perf_counter() - t_llm0
    t_first = (first_token_at - t_llm0) if first_token_at else t_llm

    # 流结束后冲刷 streamer 中的尾部缓冲（如未闭合的 [）
    if streamer is not None:
        for ev in streamer.flush():
            if ev.type == "emotion":
                sys.stdout.write(f"\033[36m<{ev.tag}>\033[0m")
            else:
                sys.stdout.write(ev.text)
    sys.stdout.write("\n")
    sys.stdout.flush()

    raw_reply = llm_out.payload or "".join(raw_chunks)

    # 再做一次完整 filter 拿稳定的 marks（流式 streamer 的 marks 不带 offset）
    if emotion_filter is not None:
        filter_msg = Message(
            type="filter.process",
            payload=raw_reply,
            source="main",
            target=emotion_filter.name,
        )
        filter_out = pm.dispatch(filter_msg).payload
        clean_text = filter_out["clean_text"]
        marks = filter_out["marks"]
    else:
        clean_text = raw_reply
        marks = []

    print(f"[情绪] {json.dumps(marks, ensure_ascii=False)}")

    _run_tts_and_save(pm, clean_text, OUTPUT_DIR / f"reply_{index:03d}.mp3")

    history.append({"role": "user", "content": text})
    history.append({"role": "assistant", "content": clean_text})

    t_total = time.perf_counter() - t_start
    print(
        f"[耗时] 总 {t_total*1000:.0f}ms"
        f" | LLM首token {t_first*1000:.0f}ms"
        f" | LLM全文 {t_llm*1000:.0f}ms"
    )


def run_monologue(pm: PluginManager, index: int, history: list[dict], history_size: int) -> None:
    """空闲触发的自言自语；history_size 控制带几轮上下文给 LLM 参考。"""
    monologue_plugins = pm.get_by_kind("monologue")
    if not monologue_plugins:
        print("[monologue] 未注册 monologue 插件，跳过")
        return
    monologue = monologue_plugins[0]

    # 取最近 N 轮（一轮 = user + assistant，所以乘 2）
    recent = history[-history_size * 2 :] if history_size > 0 else []

    sys.stdout.write("[自言自语] ")
    sys.stdout.flush()

    filter_plugins = pm.get_by_kind("filter")
    streamer = filter_plugins[0].make_streamer() if filter_plugins else None

    def on_delta(delta: str) -> None:
        if streamer is None:
            sys.stdout.write(delta)
            sys.stdout.flush()
            return
        for ev in streamer.feed(delta):
            if ev.type == "emotion":
                sys.stdout.write(f"\033[36m<{ev.tag}>\033[0m")
            else:
                sys.stdout.write(ev.text)
            sys.stdout.flush()

    msg = Message(
        type="monologue.generate",
        payload=recent,
        source="main",
        target=monologue.name,
        meta={"kwargs": {"on_delta": on_delta}},
    )
    out = pm.dispatch(msg).payload or {}
    if streamer is not None:
        for ev in streamer.flush():
            if ev.type == "emotion":
                sys.stdout.write(f"\033[36m<{ev.tag}>\033[0m")
            else:
                sys.stdout.write(ev.text)
    sys.stdout.write("\n")
    sys.stdout.flush()

    clean_text = out.get("clean_text") or ""
    if not clean_text.strip():
        print("[monologue] 空输出，跳过 TTS")
        return

    _run_tts_and_save(pm, clean_text, OUTPUT_DIR / f"monologue_{index:03d}.mp3")
    # 把独白也加入历史，让下一次独白能顺承上文（避免反复说同一件事）
    history.append({"role": "assistant", "content": clean_text})


def _input_thread(q: Queue) -> None:
    """阻塞读 stdin 的子线程；主线程通过 queue 取行，方便同时跑空闲计时器。"""
    while True:
        try:
            line = input()
        except (EOFError, KeyboardInterrupt):
            q.put(None)
            return
        q.put(line)


def main() -> None:
    from .core.logging_setup import setup_logging
    setup_logging()

    pm, config = build_manager_and_config()
    mono_cfg = config.get("Monologue", {}) or {}
    mono_enabled = bool(mono_cfg.get("enabled", True))
    idle_seconds = float(mono_cfg.get("idle_seconds", 30))
    jitter = float(mono_cfg.get("jitter_seconds", 10))
    history_size = int(mono_cfg.get("history_size", 3))

    logger.info("CLI 启动: mono_enabled=%s idle=%.0fs jitter=%.0fs", mono_enabled, idle_seconds, jitter)
    print(f"[已注册插件] {pm.list()}")
    print("-" * 40)
    msg_idle = (
        f"空闲 {idle_seconds:.0f}±{jitter:.0f}s 后自动自言自语"
        if mono_enabled else "自言自语已关闭"
    )
    print(f"输入文字与模型对话（/quit 退出）  {msg_idle}")
    print("-" * 40)

    q: Queue = Queue()
    t = threading.Thread(target=_input_thread, args=(q,), daemon=True)
    t.start()

    chat_index = 0
    mono_index = 0
    history: list[dict] = []
    last_activity = time.monotonic()
    # 加抖动让自言自语显得没那么机械
    next_idle_threshold = idle_seconds + random.uniform(-jitter, jitter)

    sys.stdout.write("你> ")
    sys.stdout.flush()

    while True:
        try:
            # 0.5s 超时：没收到输入也能定期检查空闲计时
            item = q.get(timeout=0.5)
        except Empty:
            if mono_enabled and (time.monotonic() - last_activity) >= next_idle_threshold:
                sys.stdout.write("\n")
                mono_index += 1
                try:
                    run_monologue(pm, mono_index, history, history_size)
                except Exception as e:
                    logger.error("独白失败: %s", e, exc_info=True)
                    print(f"[错误] {type(e).__name__}: {e}")
                print("-" * 40)
                last_activity = time.monotonic()
                next_idle_threshold = idle_seconds + random.uniform(-jitter, jitter)
                sys.stdout.write("你> ")
                sys.stdout.flush()
            continue

        if item is None:
            print("\n[退出]")
            break
        text = item.strip()
        if not text:
            sys.stdout.write("你> ")
            sys.stdout.flush()
            continue
        if text in {"/quit", "/exit", ":q"}:
            print("[退出]")
            break

        chat_index += 1
        try:
            run_once(pm, text, chat_index, history)
        except Exception as e:
            print(f"[错误] {type(e).__name__}: {e}")
        print("-" * 40)
        last_activity = time.monotonic()
        next_idle_threshold = idle_seconds + random.uniform(-jitter, jitter)
        sys.stdout.write("你> ")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
