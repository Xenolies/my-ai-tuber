from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.core import Message, PluginManager
from src.plugins.asr.mock_asr import MockASR
from src.plugins.llm.mock_llm import MockLLM
from src.plugins.tts.mock_tts import MockTTS


def build_manager() -> PluginManager:
    pm = PluginManager()
    pm.register(MockASR())
    pm.register(MockLLM())
    pm.register(MockTTS())
    return pm


def run_pipeline(pm: PluginManager, audio: bytes) -> bytes:
    print(f"[输入] 音频字节数 = {len(audio)}")

    asr_in = Message(type="asr.transcribe", payload=audio, source="main", target="asr.mock")
    asr_out = pm.dispatch(asr_in)
    print(f"[ASR -> 文本] {asr_out.payload}")

    llm_in = Message(type="llm.chat", payload=asr_out.payload, source="main", target="llm.mock")
    llm_out = pm.dispatch(llm_in)
    print(f"[LLM -> 回复] {llm_out.payload}")

    tts_in = Message(type="tts.synthesize", payload=llm_out.payload, source="main", target="tts.mock")
    tts_out = pm.dispatch(tts_in)
    print(f"[TTS -> 音频] {tts_out.payload!r}")

    return tts_out.payload


def main() -> None:
    pm = build_manager()
    print(f"[已注册插件] {pm.list()}")
    print("-" * 40)
    run_pipeline(pm, audio=b"\x00\x01\x02fake-audio-bytes")


if __name__ == "__main__":
    main()
