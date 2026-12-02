"""STT / LLM / TTS stages for the voice agent.

Each stage is async so the whole turn (STT -> LLM -> TTS) can run as one cancellable
task and be torn down instantly on barge-in. No restaurant knowledge in Phase 2 -- the
LLM just phrases a short generic reply so we can measure the full latency path.
"""
import asyncio
import json
import os
import re
import threading
from pathlib import Path

import aiohttp
import numpy as np
from piper import PiperVoice
from pywhispercpp.model import Model as WhisperModel

from audio import (
    SAMPLE_RATE_IN,
    SAMPLE_RATE_WHISPER,
    frame_mulaw,
    pcm_to_mulaw,
    resample,
)

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "config" / "config.json").read_text())

WHISPER_MODEL_PATH = str(ROOT / "models" / f"ggml-{CFG['stt_models'][0]}.bin")
# TTS engine: "kokoro" (Kokoro-82M int8, 24 kHz) or "piper" (lessac-medium, 22.05 kHz).
TTS_ENGINE = CFG.get("tts_engine", "piper")
PIPER_VOICE_PATH = str(ROOT / "models" / f"{CFG['tts_voice']}.onnx")
KOKORO_DIR = ROOT / "models" / "kokoro"
KOKORO_VOICE = CFG.get("kokoro_voice", "af_heart")

OLLAMA = CFG["ollama_url"]
LLM_MODEL = os.environ.get("LLM_MODEL") or CFG["llm_models"][0]  # env override for benchmarks

# Both models loaded ONCE and kept resident in-process (keeps us to two processes:
# Ollama + this service). Spawning whisper-cli / the Piper CLI per turn cost ~0.8 s and
# ~1.4 s of cold start respectively; resident, STT is ~0.18 s and TTS first-chunk ~0.06 s.
if TTS_ENGINE == "kokoro":
    from kokoro_onnx import Kokoro
    _KOKORO = Kokoro(str(KOKORO_DIR / "kokoro-v1.0.int8.onnx"), str(KOKORO_DIR / "voices-v1.0.bin"))
    TTS_RATE = 24000
else:
    _VOICE = PiperVoice.load(PIPER_VOICE_PATH)
    TTS_RATE = json.loads(Path(PIPER_VOICE_PATH + ".json").read_text())["audio"]["sample_rate"]
# Prime STT with domain vocabulary so phone-quality audio of cuisines and restaurant names
# ("Thai", "Johns Creek", chain names) transcribes more reliably.
STT_PROMPT = (
    "Johns Creek, Georgia restaurants. Cuisines: Thai, Mexican, Indian, Korean, Chinese, "
    "Italian, pizza, burgers, barbecue, sushi. Places: Zaxby's, Mellow Mushroom, Panera "
    "Bread, Chick-fil-A, Dunkin', Five Guys, Dreamland BBQ, Panda Express."
)
_WHISPER = WhisperModel(
    WHISPER_MODEL_PATH, n_threads=4, print_progress=False, print_realtime=False,
    redirect_whispercpp_logs_to=False, initial_prompt=STT_PROMPT,
)


def _transcribe_with_conf(pcm8k: bytes):
    """Blocking: resident-whisper transcript of an 8 kHz PCM utterance, plus confidence.

    Returns (text, conf_mean, conf_min). Confidence per segment is whisper's geometric mean
    of token probabilities (0..1); we keep the mean and the weakest segment. Logged only --
    it does not change behaviour (yet); it's data for deciding when to ask the caller to
    repeat a misheard line.
    """
    pcm16k = resample(pcm8k, SAMPLE_RATE_IN, SAMPLE_RATE_WHISPER)
    audio = np.frombuffer(pcm16k, dtype=np.int16).astype(np.float32) / 32768.0
    segs = _WHISPER.transcribe(audio, extract_probability=True)
    text = "".join(s.text for s in segs).strip()
    text = re.sub(r"\[.*?\]", "", text).strip()  # drop [BLANK_AUDIO] etc.
    probs = [s.probability for s in segs if s.probability == s.probability]  # skip NaN
    if not probs:
        return text, None, None
    return text, round(sum(probs) / len(probs), 3), round(min(probs), 3)


def _transcribe_pcm8k(pcm8k: bytes) -> str:
    """Blocking: transcript text only (unchanged interface for existing callers)."""
    return _transcribe_with_conf(pcm8k)[0]


# One synthesis at a time. A sentence prefetched for overlap can't be interrupted once its
# worker thread starts, so after a barge-in it may still be running when the next turn begins;
# the lock keeps the two from running the TTS engine (and espeak) concurrently.
_SYNTH_LOCK = threading.Lock()


def _synth_pcm(sentence: str) -> bytes:
    """Blocking: synthesize a sentence to 16-bit PCM at TTS_RATE."""
    with _SYNTH_LOCK:
        if TTS_ENGINE == "kokoro":
            samples, _ = _KOKORO.create(sentence, voice=KOKORO_VOICE, speed=1.0, lang="en-us")
            return (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
        return b"".join(ch.audio_int16_bytes for ch in _VOICE.synthesize(sentence))


async def warmup() -> None:
    """Prime both models so the first real turn is not a cold start.

    Loads the LLM into Ollama (keep_alive 30m) and runs one tiny Piper synth.
    """
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, _synth_pcm, "warm up")
    await loop.run_in_executor(None, _transcribe_pcm8k, b"\x00" * (SAMPLE_RATE_IN * 2))
    body = {
        "model": LLM_MODEL, "stream": False, "keep_alive": "30m",
        "options": {"num_ctx": CFG["num_ctx"]},
        "messages": [{"role": "user", "content": "hi"}],
    }
    async with aiohttp.ClientSession() as s:
        async with s.post(f"{OLLAMA}/api/chat", json=body) as r:
            await r.read()

SYSTEM_PROMPT = (
    "You are a friendly phone assistant. Reply in ONE short spoken sentence, "
    "plain words only, no lists or markdown."
)
# Full-sentence boundary, and a looser clause boundary used only for the FIRST chunk so
# audio starts ~a second sooner (speak "Sure, one moment," then keep going naturally).
_SENTENCE_END = re.compile(r"[.!?]+(?:\s|$)")
_CLAUSE_END = re.compile(r"[,;:.!?]+(?:\s|$)")
_FIRST_CHUNK_MIN_WORDS = 3


async def transcribe(pcm8k: bytes) -> str:
    """Resident whisper.cpp transcript of the utterance (runs in a worker thread)."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _transcribe_pcm8k, pcm8k)


async def transcribe_with_conf(pcm8k: bytes):
    """Like transcribe(), but returns (text, conf_mean, conf_min)."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _transcribe_with_conf, pcm8k)


async def stream_sentences(user_text: str, history: list):
    """Stream the LLM reply from Ollama, yielding complete sentences as they form.

    Yields (sentence, is_first_token_marker). The first yielded item is the special
    tuple (None, True) emitted the instant the first token arrives, so the caller can
    timestamp first-LLM-token without waiting for a full sentence.
    """
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, *history,
                {"role": "user", "content": user_text}]
    body = {
        "model": LLM_MODEL, "stream": True, "keep_alive": "30m",
        "options": {"num_ctx": CFG["num_ctx"], "temperature": 0.3},
        "messages": messages,
    }
    buf = ""
    first = True
    first_chunk_sent = False
    async with aiohttp.ClientSession() as s:
        async with s.post(f"{OLLAMA}/api/chat", json=body) as r:
            async for line in r.content:
                if not line.strip():
                    continue
                chunk = json.loads(line)
                piece = chunk.get("message", {}).get("content", "")
                if piece and first:
                    first = False
                    yield (None, True)  # first-token marker
                buf += piece
                # First chunk: flush at the earliest clause break (>= a few words) to
                # start audio fast. Later chunks: wait for full sentences.
                while True:
                    pat = _SENTENCE_END if first_chunk_sent else _CLAUSE_END
                    m = pat.search(buf)
                    if not m:
                        break
                    cand = buf[: m.end()].strip()
                    if not first_chunk_sent and len(cand.split()) < _FIRST_CHUNK_MIN_WORDS:
                        break  # too short to speak alone; keep accumulating
                    buf = buf[m.end():]
                    first_chunk_sent = True
                    if cand:
                        yield (cand, False)
                if chunk.get("done"):
                    break
    tail = buf.strip()
    if tail:
        yield (tail, False)


async def synth_frames(sentence: str):
    """Synthesize one sentence with the resident TTS voice and yield 20 ms mu-law
    frames (8 kHz). Synthesis runs in a thread so the event loop keeps reading inbound
    audio (needed for barge-in). Per-sentence granularity is the cancellation point.
    """
    for f in await synth_mulaw_frames(sentence):
        yield f


async def synth_mulaw_frames(sentence: str) -> list:
    """Synthesize one sentence (in a worker thread) and return all its 20 ms 8 kHz mu-law
    frames. Returning the whole list lets the caller start the NEXT sentence while this one
    is still being sent, so multi-sentence replies have no synthesis gap between sentences."""
    loop = asyncio.get_running_loop()
    pcm = await loop.run_in_executor(None, _synth_pcm, sentence)
    return list(frame_mulaw(pcm_to_mulaw(resample(pcm, TTS_RATE, SAMPLE_RATE_IN))))
