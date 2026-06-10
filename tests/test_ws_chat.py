"""Quick WebSocket chat test — runs against localhost:8000/ws/chat.

Usage: python tests/test_ws_chat.py
"""
from __future__ import annotations

import asyncio
import json

import websockets


async def test_chat():
    uri = "ws://localhost:8000/ws/chat"
    async with websockets.connect(uri) as ws:
        # Send a chat request
        await ws.send(json.dumps({
            "type": "chat",
            "message": "你好，用一句话介绍你自己",
            "history": None,
        }))

        # Read events
        while True:
            raw = await ws.recv()
            event = json.loads(raw)
            t = event.get("type", "?")
            if t == "text":
                delta = event.get("delta", "")
                print(delta, end="", flush=True)
            elif t == "emotion":
                print(f"\n[emotion: {event['tag']}]", flush=True)
            elif t == "done":
                print(f"\n\n[DONE] reply={len(event.get('reply',''))} chars, clean_text={len(event.get('clean_text',''))} chars")
                break
            elif t == "error":
                print(f"\n[ERROR] {event['message']}")
                break


async def test_chat_tts():
    uri = "ws://localhost:8000/ws/chat"
    async with websockets.connect(uri) as ws:
        await ws.send(json.dumps({
            "type": "chat_tts",
            "message": "你好呀，今天天气真不错，适合出去玩",
            "history": None,
        }))

        audio_count = 0
        while True:
            raw = await ws.recv()
            event = json.loads(raw)
            t = event.get("type", "?")
            if t == "text":
                delta = event.get("delta", "")
                print(delta, end="", flush=True)
            elif t == "emotion":
                print(f"\n[emotion: {event['tag']}]", flush=True)
            elif t == "audio":
                audio_count += 1
                text = event.get("text", "")
                data_len = len(event.get("data", ""))
                print(f"\n[AUDIO #{audio_count}] text=\"{text}\" base64={data_len} bytes", flush=True)
            elif t == "done":
                print(f"\n\n[DONE] total audio chunks: {audio_count}")
                break
            elif t == "error":
                print(f"\n[ERROR] {event['message']}")
                break


if __name__ == "__main__":
    print("=== Test 1: chat (streaming text) ===")
    asyncio.run(test_chat())

    print("\n=== Test 2: chat_tts (streaming text + audio) ===")
    asyncio.run(test_chat_tts())
