#!/usr/bin/env python3
"""Phase 5 latency benchmark: measure speech-end -> first-audio per turn, offline.

Runs representative turns through the real stages (resident whisper STT on the Phase 0
sample + the re-architected router's single LLM call + resident Piper TTS of the first
sentence) and writes one metrics record per turn. Then summarise with metrics_summary.py.

STT time is content-independent for a fixed clip, so we transcribe the real sample each
turn (realistic cost) but drive the router with the intended utterance text.
"""
import asyncio
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import pipeline  # noqa: E402
import router  # noqa: E402
from metrics import TurnMetrics  # noqa: E402

SAMPLE = ROOT / "data" / "samples" / "s8.wav"

# Representative single + follow-up turns (what a real caller does).
TURNS = [
    ("What are the hours for Mellow Mushroom?", False),
    ("What's the phone number for Five Guys?", False),
    ("Where is Dreamland BBQ?", False),
    ("Any good Thai places?", False),
    ("Indian restaurants nearby", False),
    ("are there any others?", True),           # follow-up (reuses conversation)
    ("where is the first one?", True),
    ("Is Mellow Mushroom open right now?", False),
    ("What are the hours for Panera Bread?", False),  # chain -> disambiguate
    ("the one on State Bridge Road", True),
    ("What's the weather?", False),
    ("What are the hours for the Golden Dragon Buffet?", False),  # trap
]


async def main():
    await pipeline.warmup()
    w = wave.open(str(SAMPLE))
    sample_pcm = w.readframes(w.getnframes())

    conv = router.Conversation(caller_number="+16785551234")
    for text, is_followup in TURNS:
        if not is_followup:
            conv = router.Conversation(caller_number="+16785551234")
        t_end = time.perf_counter()
        m = TurnMetrics("CAbench", t_end)
        # STT (real resident whisper on the sample clip)
        await pipeline.transcribe(sample_pcm)
        m.stage("transcript")
        # Understand + lookup (the single LLM call + routing)
        result = await conv.handle(text)
        m.stage("understanding")
        m.set(action=result["action"])
        # TTS first frame of the first sentence
        first_sentence = result["reply"].split(". ")[0]
        async for _frame in pipeline.synth_frames(first_sentence):
            m.stage("first_audio")
            break
        rec = m.emit()
        print(f"  {rec['first_audio_ms']:>5}ms  [{result['action']:14}] {text!r}")


if __name__ == "__main__":
    asyncio.run(main())
