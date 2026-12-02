# Phase 5 Report — Observability, Router Re-architecture, Evaluation, Latency Baseline

Date: 2026-11-19

## Goal

Official gate: **baseline saved, p95 end-of-speech → first audio ≤ 2.5 s.** Agreed added
scope (from the Phase 4 live findings): **re-architect the router** so it handles free-form,
multi-turn phone conversation robustly, plus observability and an expanded eval set.

## 1. Observability

- **`src/metrics.py`** — one structured JSON record per turn to `logs/metrics.jsonl`:
  stage latencies (transcript, understanding, first_audio), the action taken, call id. No
  phone numbers stored. Wired into `voice_service._respond` so real calls self-instrument.
- **`scripts/metrics_summary.py`** — computes p50/p95/max per stage and the outcome mix from
  the JSONL, checks the p95 ≤ 2.5 s gate, and can `--save` a baseline snapshot.

## 2. Router re-architecture

The Phase 4 router forced every utterance into one of ten intents via the 3B model and
misclassified free-form speech. The new design (`src/router.py`) splits the work where each
side is reliable:

- **LLM does slot extraction only** (restaurant, cuisine, area, field, ordinal) — with the
  conversation **context** (current restaurant, the last list, the topic cuisine) in the
  prompt, so follow-ups and references resolve. Asking the 3B model for an abstract *action*
  label was unreliable ("Where is Five Guys?" → clarify); extracting entities is not.
- **Code derives the action** from those slots plus keyword signals (field via
  where/hours/phone/open-now; cuisine list; `more`/`other`; `text me`; human; out-of-scope),
  and executes it against the dictionary.
- **Guarantees stay in code:** facts are templated from SQLite (never free-text from the
  model, so nothing is invented); a named restaurant that doesn't resolve → "I don't know"
  (no cuisine fallback that could answer a trap); SMS sends only after an explicit yes;
  human request → graceful decline.
- **New conversational abilities:** context-carried follow-ups ("and their phone?"), chain
  disambiguation, **ordinal references** ("the third one" — with range validation so a
  hallucinated ordinal falls through to "more"), **"any more?"** continuing the same cuisine,
  and an exhausted-list reply instead of a misfire.

Still **one LLM call per turn**, so latency stays close to Phase 4 (protecting the gate).

## 3. Expanded evaluation

`data/eval_scenarios.json` grew to **41 scenarios**, adding the messy, free-form, multi-turn
cases that broke live: topic retention across cuisine follow-ups, exhausted-list "any other
one?", ordinal-then-field chains, casual "where's X at?", named-place-as-question, mid-call
topic switches, and human-request mid-list.

`scripts/evaluate_router.py` result: **41/41 = 100%**, and **no SMS without confirmation**.
Every live failure mode from Phase 4 is now covered and passing.

## 4. Latency baseline (the gate)

`scripts/phase5_latency.py` runs 12 representative turns through the real resident stages
(whisper STT → router's single LLM call → Piper TTS first sentence) and records metrics.

| Stage | p50 | p95 | max |
| --- | --- | --- | --- |
| transcript (STT) | 193 ms | 194 ms | 196 ms |
| understanding (LLM + routing) | 1272 ms | 1340 ms | 1531 ms |
| **first audio (speech-end → audio)** | **1402 ms** | **1445 ms** | 1604 ms |

**Gate p95 ≤ 2.5 s: PASS** (1445 ms; ~2.0 s including the 600 ms endpointing wait). Baseline
saved to `logs/baseline_phase5.json`. Code-handled turns (e.g. disambiguation picks) are
~340 ms since they skip the LLM.

The understanding LLM call (~1.3 s) is the long pole. A keyword fast-path that skips the LLM
for clearly unambiguous "<field> for <known restaurant>" queries is the obvious next
optimization (documented, not implemented — the gate passes with margin and the fast-path
carries name-extraction risk without the LLM).

## Gate

| Gate | Result |
| --- | --- |
| Baseline saved | **PASS** (`logs/baseline_phase5.json`) |
| p95 end-of-speech → first audio ≤ 2.5 s | **PASS** (1445 ms processing; ~2.0 s perceived) |
| (added) scenario eval incl. messy multi-turn | **PASS** (41/41, no SMS without confirm) |

**Phase 5 gate: PASS.**

## Notes / remaining work

- **STT quality** on casual narrowband speech and unusual names ("Lon U") remains the main
  real-world weakness (the domain `initial_prompt` helped "Thai"/chains). A larger STT model
  or per-turn re-prompting is the lever; measure WER on real call audio in Phase 6.
- **Latency fast-path** for common lookups (skip LLM) if we want sub-second replies.
- **Live validation** of the re-architecture (eval covers it; a confirmation call is advised
  before the Phase 6 pilot).
- Meta-questions ("are there only three?") currently fall to clarify — minor.
