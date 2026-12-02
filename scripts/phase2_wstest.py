#!/usr/bin/env python3
"""Offline integration test: pretend to be Twilio Media Streams against the voice service.

Sends the Phase 0 sample as 20 ms mu-law frames, then silence to trigger end-of-speech,
and measures end-of-speech -> first outbound audio. Then tests barge-in: while the reply
is streaming back, it sends fresh speech and checks the service emits a Twilio `clear`.
"""
import asyncio
import base64
import json
import sys
import time
import wave
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from audio import pcm_to_mulaw  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
URL = "ws://localhost:8080/stream"
FRAME = 160  # bytes of mu-law per 20 ms


def sample_frames():
    w = wave.open(str(ROOT / "data" / "samples" / "s8.wav"))
    pcm = w.readframes(w.getnframes())
    mulaw = pcm_to_mulaw(pcm)
    return [mulaw[i:i + FRAME] for i in range(0, len(mulaw) - FRAME, FRAME)]


SILENCE = b"\xff" * FRAME


async def send_frame(ws, payload):
    await ws.send_str(json.dumps({"event": "media", "streamSid": "MZtest",
                                  "media": {"payload": base64.b64encode(payload).decode()}}))


async def run():
    frames = sample_frames()
    async with aiohttp.ClientSession() as s:
        async with s.ws_connect(URL) as ws:
            await ws.send_str(json.dumps({"event": "start",
                                          "start": {"streamSid": "MZtest", "callSid": "CAtest"}}))
            # --- turn 1: speak, then go silent to end the turn ---
            for f in frames:
                await send_frame(ws, f)
                await asyncio.sleep(0.02)
            t_end = time.perf_counter()
            for _ in range(45):  # ~900 ms silence > 600 ms endpoint
                await send_frame(ws, SILENCE)
                await asyncio.sleep(0.02)

            first_audio = None
            out_frames = 0

            async def drain_until(deadline):
                nonlocal first_audio, out_frames
                while time.perf_counter() < deadline:
                    try:
                        msg = await asyncio.wait_for(ws.receive(), timeout=deadline - time.perf_counter())
                    except asyncio.TimeoutError:
                        return None
                    d = json.loads(msg.data)
                    if d.get("event") == "media":
                        out_frames += 1
                        if first_audio is None:
                            first_audio = time.perf_counter() - t_end
                    elif d.get("event") == "clear":
                        return "clear"
                return None

            await drain_until(time.perf_counter() + 4.0)
            print(f"TURN 1: first audio +{first_audio * 1000:.0f}ms, {out_frames} outbound frames"
                  if first_audio else "TURN 1: NO AUDIO RECEIVED (FAIL)")

            # --- barge-in: start talking again, expect a clear ---
            got_clear = False
            for f in frames[:40]:  # ~0.8s of fresh speech
                await send_frame(ws, f)
                await asyncio.sleep(0.02)
            res = await drain_until(time.perf_counter() + 2.0)
            got_clear = res == "clear"
            print(f"BARGE-IN: clear received = {got_clear}" + ("" if got_clear else "  (FAIL)"))
            await ws.close()


asyncio.run(run())
