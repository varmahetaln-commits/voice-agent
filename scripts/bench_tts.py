"""Offline TTS comparison: Piper (current) vs Kokoro-82M int8.

Synthesizes typical agent replies, pushes them through the same telephone path a
call uses (resample to 8 kHz -> mu-law -> back to PCM), saves WAVs for listening,
and records first-sentence latency and memory. Run one engine per process so the
memory numbers are clean:

    .venv/bin/python scripts/bench_tts.py piper
    .venv/bin/python scripts/bench_tts.py kokoro [--voice af_heart]

Output: logs/tts_bench/<engine>[_<voice>]/NN.wav and results.json
"""
import argparse
import json
import re
import resource
import statistics
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from audio import mulaw_to_pcm8k, pcm_to_mulaw, resample  # noqa: E402

CFG = json.loads((ROOT / "config" / "config.json").read_text())

REPLIES = [
    "Seasons 52 is open until 10 tonight.",
    "The phone number for Ray's at Killer Creek is 770-555-0142.",
    "I found three Thai places nearby: Thai Chili, Basil Leaf, and Lemongrass.",
    "Sorry, I don't have the hours for that one.",
    "It's at 3630 Peachtree Parkway, in the Medley shopping center.",
    "Yes, they're open right now, and they close at 9.",
    "Would you like me to text you the address?",
    "Okay, I've sent the details to your phone.",
    "I'm not sure which one you mean. Was it the sushi place or the ramen place?",
    "I can only help with restaurants in Johns Creek, but I'm happy to look one up.",
]


def rss_mb() -> float:
    """Peak resident set size so far (macOS reports bytes)."""
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6


def first_sentence(text: str) -> str:
    return re.split(r"(?<=[.?!])\s+", text, maxsplit=1)[0]


def phone_path(pcm16: bytes, rate: int) -> bytes:
    """What the caller actually hears: 8 kHz mu-law, decoded back to PCM16."""
    return mulaw_to_pcm8k(pcm_to_mulaw(resample(pcm16, rate, 8000)))


def load_piper():
    from piper import PiperVoice
    path = str(ROOT / "models" / f"{CFG['tts_voice']}.onnx")
    voice = PiperVoice.load(path)
    rate = json.loads(Path(path + ".json").read_text())["audio"]["sample_rate"]

    def synth(text: str) -> bytes:
        return b"".join(ch.audio_int16_bytes for ch in voice.synthesize(text))
    return synth, rate


def load_kokoro(voice_name: str):
    from kokoro_onnx import Kokoro
    d = ROOT / "models" / "kokoro"
    k = Kokoro(str(d / "kokoro-v1.0.int8.onnx"), str(d / "voices-v1.0.bin"))

    def synth(text: str) -> bytes:
        samples, _ = k.create(text, voice=voice_name, speed=1.0, lang="en-us")
        return (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
    return synth, 24000


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("engine", choices=["piper", "kokoro"])
    ap.add_argument("--voice", default="af_heart", help="Kokoro voice name")
    args = ap.parse_args()

    base_mb = rss_mb()
    t0 = time.perf_counter()
    synth, rate = load_piper() if args.engine == "piper" else load_kokoro(args.voice)
    load_s = time.perf_counter() - t0
    synth("warm up")  # same warmup the service does
    loaded_mb = rss_mb()

    tag = args.engine if args.engine == "piper" else f"kokoro_{args.voice}"
    out = ROOT / "logs" / "tts_bench" / tag
    out.mkdir(parents=True, exist_ok=True)

    first_ms, rtf = [], []
    for i, text in enumerate(REPLIES, 1):
        t = time.perf_counter()
        synth(first_sentence(text))
        first_ms.append((time.perf_counter() - t) * 1000)

        t = time.perf_counter()
        pcm = synth(text)
        dur = len(pcm) / 2 / rate
        rtf.append((time.perf_counter() - t) / dur)

        with wave.open(str(out / f"{i:02d}.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(phone_path(pcm, rate))

    res = {
        "engine": tag,
        "load_s": round(load_s, 2),
        "first_sentence_ms_p50": round(statistics.median(first_ms)),
        "first_sentence_ms_max": round(max(first_ms)),
        "real_time_factor_p50": round(statistics.median(rtf), 3),
        "rss_peak_mb": round(rss_mb()),
        "rss_model_mb": round(loaded_mb - base_mb),
        "first_sentence_ms": [round(x) for x in first_ms],
    }
    (out / "results.json").write_text(json.dumps(res, indent=2))
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
