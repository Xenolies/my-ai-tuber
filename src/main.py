from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import yaml

from src.core import Message, PluginManager, build_system_prompt, load_persona

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "config.yaml"
OUTPUT_DIR = Path(__file__).resolve().parent.parent / "output"


def build_manager() -> PluginManager:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    plugin_cfg = config.get("Plugin", {}) or {}

    persona = load_persona()
    system_prompt = build_system_prompt(persona)
    llm_section = plugin_cfg.get("llm")
    if llm_section is not None:
        params = llm_section.setdefault("params", {})
        params["system_prompt"] = system_prompt

    filter_section = plugin_cfg.get("filter")
    if filter_section is not None:
        params = filter_section.setdefault("params", {})
        params.setdefault(
            "allowed_tags",
            (persona.get("output_format") or {}).get("allowed_emotion_tags") or [],
        )

    pm = PluginManager()
    pm.register_from_config(plugin_cfg)
    return pm


def run_once(pm: PluginManager, text: str, index: int) -> Path:
    t_start = time.perf_counter()

    llm_plugin = pm.get_by_kind("llm")[0]
    filter_plugins = pm.get_by_kind("filter")
    emotion_filter = filter_plugins[0] if filter_plugins else None
    streamer = emotion_filter.make_streamer() if emotion_filter else None

    # —— LLM 流式 + 实时情绪解析 ——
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

    if streamer is not None:
        for ev in streamer.flush():
            if ev.type == "emotion":
                sys.stdout.write(f"\033[36m<{ev.tag}>\033[0m")
            else:
                sys.stdout.write(ev.text)
    sys.stdout.write("\n")
    sys.stdout.flush()

    raw_reply = llm_out.payload or "".join(raw_chunks)

    # —— filter 非流式（拿到 clean_text 喂 TTS + 提供 marks）——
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

    # —— TTS ——
    tts_plugin = pm.get_by_kind("tts")[0]
    tts_in = Message(
        type="tts.synthesize", payload=clean_text, source="main", target=tts_plugin.name
    )
    t0 = time.perf_counter()
    tts_out = pm.dispatch(tts_in)
    t_tts = time.perf_counter() - t0
    print(f"[TTS -> 音频] 字节数 = {len(tts_out.payload)}")

    OUTPUT_DIR.mkdir(exist_ok=True)
    out_path = OUTPUT_DIR / f"reply_{index:03d}.mp3"
    t0 = time.perf_counter()
    out_path.write_bytes(tts_out.payload)
    t_io = time.perf_counter() - t0
    print(f"[已保存] {out_path}")

    t_total = time.perf_counter() - t_start
    print(
        f"[耗时] 总 {t_total*1000:.0f}ms"
        f" | LLM首token {t_first*1000:.0f}ms"
        f" | LLM全文 {t_llm*1000:.0f}ms"
        f" | TTS {t_tts*1000:.0f}ms"
        f" | 落盘 {t_io*1000:.0f}ms"
    )
    return out_path


def main() -> None:
    pm = build_manager()
    print(f"[已注册插件] {pm.list()}")
    print("-" * 40)
    print("输入文字与模型对话（输入 /quit 或 /exit 退出，空行忽略）")
    print("-" * 40)

    index = 0
    while True:
        try:
            text = input("你> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n[退出]")
            break

        if not text:
            continue
        if text in {"/quit", "/exit", ":q"}:
            print("[退出]")
            break

        index += 1
        try:
            run_once(pm, text, index)
        except Exception as e:
            print(f"[错误] {type(e).__name__}: {e}")
        print("-" * 40)


if __name__ == "__main__":
    main()
