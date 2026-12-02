# Johns Creek Restaurant Voice Agent

A phone-callable voice agent. A caller dials a Twilio number and asks about restaurants in Johns Creek, GA; the agent answers in one to three spoken sentences. Everything runs locally on one Apple M1 laptop with 8 GB unified memory. Twilio is the only external service.

## Hard constraints

- Total voice-agent footprint at or under 4.5 GB. Memory pressure in Activity Monitor stays green; swap stays near zero.
- Local LLM through Ollama only. No hosted AI services.
- Facts (hours, phone, address) come from the local SQLite dictionary, never from model memory. A missing field is spoken as "I don't have that".
- One call at a time. English only. Read-only lookups, plus optional SMS of details and transfer to a human, both only after caller confirmation.
- Keep it small: two processes only (Ollama and one lean Python voice service). No Pipecat or other heavy frameworks, no vector database unless the evaluation set proves keyword search is not enough.

## Architecture

Caller phone -> Twilio -> public tunnel -> Python voice service (Silero VAD -> whisper.cpp STT -> router -> SQLite lookup -> reply templates or LLM phrasing -> Piper TTS -> back to Twilio). Ollama runs separately and does only two jobs: extract intent and slots as JSON, and phrase short replies. Common answers (hours, phone, address) use templates and skip the LLM.

Audio from Twilio is 8 kHz mu-law in 20 ms frames over a WebSocket. Barge-in cancels TTS and generation, sends Twilio's clear message, and trims history to what was spoken.

## Data

One SQLite file with full-text search, built from OpenStreetMap (Overpass API) for Johns Creek plus a small buffer, then hand-verified for the 50 to 100 most likely lookups. Tables: restaurants, hours, tags, aliases, dishes, overrides, field_confidence. "Open now" is computed in code in America/New_York. OpenStreetMap attribution must be kept.

## Phases and gates (do not start a phase until the previous gate passes)

| Phase | Work | Gate |
| --- | --- | --- |
| 0 | Setup, benchmarks, Twilio number, question set | Memory measured under 4.5 GB, models chosen, Twilio number live |
| 1 | Twilio echo loop with timing logs | Clean echo call from a real phone |
| 2 | VAD, STT, Ollama, TTS, barge-in, no knowledge | p50 end-of-speech to first audio at or under 1.5 s, memory at or under 4.5 GB over 10 minutes |
| 3 | Dictionary build, lookup, evaluation harness | 150+ records, 90% name lookups correct, traps answered "I don't know" |
| 4 | Router, state, SMS, human transfer | 85% of scripted scenarios pass, no action without confirmation |
| 5 | Observability, evaluation, tuning | Baseline saved, p95 at or under 2.5 s |
| 6 | Hardening and pilot | Pilot complete, no invented facts, memory green |

Full design: https://claude.ai/code/artifact/6d9faa10-508d-4f96-adae-a29d13f82bf7

## Layout

- `config/config.json` settings and targets; `.env` for secrets (never committed)
- `scripts/` setup and benchmark scripts; `src/` voice service code
- `data/` dictionary, samples, evaluation questions; `models/` downloaded model files (not committed)
- `logs/` per-call logs and benchmark results; `docs/` reports

## Working rules

- Log timestamps for every stage from the first commit: speech end, transcript final, intent done, first LLM token, first audio frame sent.
- Never put Twilio credentials or phone numbers in committed files; use `.env` and keep `.env.example` current.
- Never buy a Twilio number or create accounts; list those as manual steps for the user.
- Do not install anything beyond what the current phase needs. State what you installed in the phase report.
- If a command or download fails, diagnose and fix the script, then record the fix in the phase report.
- Redact phone numbers in logs.
- Stop at each phase gate and report measured results against it; do not move on without the user's go-ahead.
- Response style: Problem, Reason, Solution, Pros and Cons. When analyzing or debugging code, describe fixes in prose unless asked to implement them.
