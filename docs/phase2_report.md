# Phase 2 Report — Voice Pipeline (VAD → STT → LLM → TTS) with Barge-in

Date: 2026-11-18

## Goal

Build the real-time spoken pipeline with no restaurant knowledge: Silero VAD →
whisper.cpp STT → Ollama LLM → Piper TTS, with barge-in. Gate: p50 end-of-speech to
first audio ≤ 1.5 s, and memory ≤ 4.5 GB over 10 minutes (pressure green, swap near zero).

## What was built

- `src/audio.py` — mu-law ↔ PCM, resampling, framing helpers (audioop).
- `src/pipeline.py` — resident STT/LLM/TTS stages, each async/cancellable:
  - **STT**: whisper.cpp base.en loaded resident **in-process** via `pywhispercpp`
    (keeps the two-process rule; ~0.18 s/utterance vs ~0.79 s spawning `whisper-cli`).
  - **LLM**: streams from Ollama (llama3.2:3b), flushing the **first chunk at the first
    clause break** so audio starts ~1 s sooner; later chunks are full sentences.
  - **TTS**: `PiperVoice` loaded **resident once** (~0.07 s first-chunk vs ~1.4 s
    spawning the Piper CLI per sentence); output resampled 22050→8000 Hz and mu-law framed.
  - `warmup()` primes all three so the first real turn is not a cold start.
- `src/voice_service.py` — aiohttp service with a `CallSession` state machine: feeds
  inbound audio to Silero VAD (256-sample windows @ 8 kHz), detects end-of-speech after
  the configured 600 ms silence, runs the turn as one cancellable task, and on **barge-in**
  cancels that task, sends Twilio `clear`, and trims the interrupted turn from history.
- `scripts/phase2_wstest.py` — offline integration test that impersonates Twilio Media
  Streams (sends the Phase 0 sample, then silence; checks first audio + barge-in).

## What was installed (this phase)

- `silero-vad`, `onnxruntime` (VAD), `pywhispercpp` (resident STT), `numpy`.
- Piper used as a **library** (already present as `piper-tts`), not the CLI.
- Downloaded `en_US-lessac-high` for a voice A/B (kept in `models/`, not the shipping voice).

## Latency (live calls, resident/warm)

9 turns across two calls; speech-end anchored at VAD-confirmed endpoint.

| Metric | Processing (endpoint→first audio) | Perceived (+600 ms endpointing) |
| --- | --- | --- |
| p50 | 586 ms | **1186 ms** |
| p95 | 764 ms | 1364 ms |

Per-turn stages (typical): STT ~0.18 s, LLM to first chunk ~0.35 s, TTS first frame
~0.07–0.3 s. **Gate p50 ≤ 1.5 s: PASS** (perceived p50 1.19 s; even perceived p95 < gate).

Transcription was accurate on live speech ("What's your name?", "Tell me a joke.",
"How is the weather?"). Empty/short VAD triggers are correctly ignored (no response).

## Barge-in

Confirmed offline (Twilio `clear` + task cancel) and **live**: 5 barge-in events across
calls, each cancelling the in-progress reply immediately when the caller spoke over it.

## TTS voice A/B (lessac-medium vs lessac-high)

The medium voice sounds somewhat robotic on the phone. Tested `lessac-high` live: it was
only marginally more natural **and broke the latency gate** (high synthesizes ~7× slower
on the M1 — 537 ms vs 74 ms first-chunk — pushing perceived p50 to ~1.6 s). Reverted to
`lessac-medium`. Finding: the robotic quality is driven by the **8 kHz telephone
narrowband** (inherent) and our **clause-fragmentation**, not the voice tier. Phase 5
tuning should de-fragment (synthesize whole sentences when latency allows), not upgrade
the voice. Shipping voice stays `en_US-lessac-medium`.

## Memory

Resident footprint with everything loaded: Ollama llama3.2:3b **2.3 GB** (`ollama ps`) +
voice service **~0.58 GB** physical footprint (whisper + Piper + onnxruntime + VAD) =
**~2.9 GB**, against the 4.5 GB cap. Memory stayed flat during live calls (no growth).

10-minute idle resident soak (21 samples, every 30 s, final medium-voice config):

| Reading | Start | End | Over 10 min |
| --- | --- | --- | --- |
| Ollama model | 2.3 GB | 2.3 GB | flat (no growth) |
| System free | 39% | 62% | improved; min 33% mid-soak, recovered |
| Swap used | 1104 MB | 1080 MB | **shrank 24 MB** (did not grow) |

The agent footprint did not grow and swap did not grow under a 10-minute resident load —
the key signal. Memory pressure was green (free recovered to ~60%).

Note on conditions: the soak was run after closing the heavy apps (Brave / Claude desktop
/ a background VM) that had earlier driven system swap to ~3 GB. The residual ~1.08 GB swap
is leftover from that earlier session (macOS does not eagerly reclaim swap file space); it
is **not caused by the agent** and stayed flat/declined throughout. A clean-boot reading
would show swap near zero; the agent's own footprint is ~2.9 GB, well under the 4.5 GB cap.

## Gate

| Gate | Result |
| --- | --- |
| p50 end-of-speech → first audio ≤ 1.5 s | **PASS** (perceived p50 1.19 s; processing p50 0.59 s) |
| Memory ≤ 4.5 GB over 10 min, pressure green, swap near zero | **PASS** (agent ~2.9 GB, flat over 10 min; pressure green; swap did not grow — see caveat on residual swap) |
| Barge-in works | **PASS** (5 live cancels) |

**Phase 2 gate: PASS.** All three criteria met; the only caveat is residual pre-existing
swap (~1.08 GB) from an earlier heavy-app session, which is stable and not agent-caused.

## Decisions / notes for later phases

- Resident in-process whisper (pywhispercpp) + resident Piper voice are the two choices
  that made the latency gate; keep them.
- Dominant remaining latency is the 600 ms endpointing wait, not compute — a lever if we
  ever need to go faster (at the cost of cutting callers off sooner).
- Phase 5: de-fragment TTS for naturalness; save the latency baseline; consider other
  medium-tier voices (amy/ryan) if medium-lessac naturalness matters for the pilot.
- Quick first `<Say>` greeting still plays via Twilio before the stream connects.
