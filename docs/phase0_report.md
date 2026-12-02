# Phase 0 Report — Johns Creek Restaurant Voice Agent

Date: 2026-10-13

## Machine

| Item | Value |
| --- | --- |
| Model | MacBook Air (MacBookAir10,1) |
| Chip | Apple M1 (arm64) |
| Cores | 8 |
| Memory | 8 GB unified |
| OS | macOS 26.6.2 (build 25G83) |

## What was installed

- Homebrew packages: `ollama`, `whisper-cpp` (provides `whisper-cli`)
- Ollama models pulled: `llama3.2:3b` (2.0 GB), `qwen2.5:1.5b` (986 MB)
- Python venv at `.venv` with `requests`, `psutil`, `piper-tts`
- Model files in `models/`: `ggml-base.en.bin` (141 MB), `ggml-tiny.en.bin` (74 MB), `en_US-lessac-medium.onnx` (60 MB) + `.json`

Not installed (deferred to later phases per "install only what the phase needs"): tunnel (cloudflared/ngrok), Twilio — both manual steps for the user.

## Results

### LLM (Ollama, num_ctx 2048, temperature 0, 5 scored questions each)

| Model | Median TTFT | Median total | Tokens/s | Valid JSON | Ollama RSS | Est. footprint* |
| --- | --- | --- | --- | --- | --- | --- |
| **llama3.2:3b** (chosen) | 0.156 s | 1.43 s | 27.8 | 5/5 | 2.33 GB | 2.92 GB |
| qwen2.5:1.5b | 0.081 s | 0.96 s | 50.7 | 5/5 | 1.19 GB | 1.79 GB |

\* Est. footprint = Ollama runner RSS + 0.6 GB estimate for the voice service (Python, whisper resident, Piper, VAD).

### STT (whisper.cpp, 4 threads, median of 3 runs)

| Model | Median latency | Word match | Transcript |
| --- | --- | --- | --- |
| **base.en** (chosen) | 0.37 s | 1.00 | "Is there a Thai restaurant open now near Medlock Bridge?" |
| tiny.en | 0.27 s | 1.00 | "Is there a Thai restaurant open now near Medlock Bridge?" |

Reference audio was a `say`-generated utterance downsampled to 8 kHz mu-law telephone quality, then back to 16 kHz for whisper — representative of the Twilio pipeline.

### TTS (Piper, en_US-lessac-medium, median of 3 runs)

| Metric | Value |
| --- | --- |
| Synthesis time | 1.13 s |
| Audio produced | 3.95 s |
| Real-time factor | 0.29 (≈3.4× faster than real time) |

### Memory

| Reading | used | available | Ollama RSS | swap |
| --- | --- | --- | --- | --- |
| Baseline (model unloaded) | 6.90 GB | 1.69 GB | — | 0.83 GB |
| llama3.2:3b resident | 6.95 GB | 1.64 GB | 2.33 GB | 0.83 GB |
| qwen2.5:1.5b resident | 6.08 GB | 2.51 GB | 1.19 GB | 0.83 GB |

Estimated voice-agent footprint with llama3.2:3b loaded: **2.92 GB** against the 4.5 GB cap.

Caveat on absolute readings: the benchmark ran with Brave, the Claude desktop app, and a background VM open, plus ~0.8 GB pre-existing swap. This inflates system-wide `used`/`swap` and is why `available` looks tight, but it does not affect the per-model footprint figures (Ollama runner RSS + fixed estimate), which are what the gate is judged on. The Phase 2 10-minute memory gate should be run with those apps closed for a clean swap-near-zero reading.

## Choices

- **LLM: llama3.2:3b.** The plan defaults to 3B unless the 1.5B is clearly sufficient *and* 3B is too slow or too large; 3B is neither (0.16 s TTFT, 2.92 GB footprint), so the larger model's better phrasing/intent headroom wins.
- **STT: base.en.** base is accurate and fast enough (0.37 s, well under budget), so tiny's small speed edge isn't needed.
- **TTS: en_US-lessac-medium.** Only voice benchmarked; 0.29 real-time factor leaves ample latency headroom.

Config (`config/config.json`) already lists both chosen models first (`llm_models[0] = llama3.2:3b`, `stt_models[0] = base.en`); no reordering was required.

## Phase 0 gates

| Gate | Target | Result | Status |
| --- | --- | --- | --- |
| Memory footprint | ≤ 4.5 GB with chosen model loaded | 2.92 GB | **PASS** |
| Models chosen | LLM + STT + TTS selected with evidence | llama3.2:3b / base.en / lessac-medium | **PASS** |
| Twilio number live | A real number purchased | Local number purchased by user | **PASS** |

All three Phase 0 gates pass. The user purchased a local Twilio number (Voice + SMS) on 2026-10-14.

## Fixes made during Phase 0

- **Benchmark memory undercount.** `mem_snapshot()` in `scripts/phase0_bench.py` summed RSS only for processes named `ollama`, but Ollama loads the model in a separate runner process (`llama-server`). The first run therefore reported a ~0.03 GB Ollama RSS and a misleading 0.63 GB footprint. Fixed the matcher to also include `llama-server`; the re-run reported the correct 2.33 GB RSS / 2.92 GB footprint. (`ollama ps` independently confirmed 2.3 GB resident.)

## Manual steps — status

1. **Twilio:** ✅ Done. User purchased a local number (Voice + SMS capable) on 2026-10-14.
2. **Tunnel:** ✅ Done. `cloudflared` 2026.10.0 installed via Homebrew. Will be used as an on-demand quick tunnel (`cloudflared tunnel --url http://localhost:PORT`) in Phase 1 — no background service, no Cloudflare account needed.

Remaining before Phase 1:
- Populate `.env` from `.env.example` with the real Account SID, Auth Token, and `+1770…` number. `PUBLIC_TUNNEL_URL` is left blank intentionally — the quick tunnel generates a fresh URL at launch, which gets pasted into Twilio's "A call comes in" webhook each run.
