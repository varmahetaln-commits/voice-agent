# Phase 4 Report — Router, State, SMS (no human transfer)

Date: 2026-11-19

## Goal

Turn the pipeline into a conversational assistant: understand intent, answer from the
dictionary, remember context, and take outward actions only on confirmation. Gate: 85% of
scripted scenarios pass, and no action (SMS) without confirmation. Human transfer was
dropped at the user's request (graceful decline instead).

## What was built

- **`src/router.py`** — per-turn flow: Ollama JSON intent extraction (intent + restaurant +
  cuisine + area, few-shot prompted) → resolve restaurant (with follow-up context) → dispatch
  to a template answer built from the SQLite dictionary. Common answers (hours/phone/address/
  open-now) skip LLM phrasing. Facts only from the dictionary; missing field → "I don't have
  that"; unknown name → "I don't know". `Conversation` state tracks the last restaurant,
  chain disambiguation, the last result list (ordinals / "any more"), and a pending SMS
  confirmation. SMS sends only after an affirmative; a "text me…" keyword override makes the
  action path robust. Human request → graceful decline.
- **Integration** into `src/voice_service.py` — `_respond` now calls the router; the caller's
  number is passed via a `<Stream><Parameter>` so SMS can target it; SMS sends via Twilio REST.
- **`scripts/evaluate_router.py` + `data/eval_scenarios.json`** — 32 scripted scenarios
  (single- and multi-turn) asserting the action per turn and that SMS never fires without
  confirmation.

## Gate

| Gate | Result |
| --- | --- |
| ≥ 85% scripted scenarios pass | **PASS** — 32/32 = 100% |
| No SMS without confirmation | **PASS** — verified (decline and no-ask scenarios send nothing) |

**Phase 4 gate: PASS.**

## Live testing — honest findings

Multiple live calls were made. On **clean, canonical phrasings the agent works well**:
"Thai/Indian/pizza places in Johns Creek" → correct lists; follow-ups ("and the phone
number?") carry context; chain disambiguation (Dunkin') works; ordinal references ("the
third one") resolve; "any more?" continues the same cuisine; traps and garbled input never
invent facts; barge-in fired live repeatedly; SMS asked-then-sent correctly.

But live calls also exposed **real robustness gaps** that scripted scenarios miss:

1. **Brittle intent routing.** The router forces every utterance into one of ten fixed
   intents via a 3B model + regex. Free-form phrasings ("give me the next three", "any other
   one", "send me details for where I'm at") that don't fit fall through to
   misclassifications (e.g. "other one" → human decline; unknown phrase → out-of-scope).
   This is architectural, not a set of isolated bugs — there is a long tail of phrasings.
2. **STT quality on narrowband/casual speech.** whisper base.en at 8 kHz mangled casual
   speech and unusual names ("Lon U" → "the law on you"; "Thai" → "the piece" before a domain
   prompt was added). A domain-vocabulary `initial_prompt` helped materially with "Thai" and
   chain names but did not fix casual conversational speech.
3. **Meta-questions** ("are there only three?") aren't handled.
4. **Latency** rose to ~1.9–2.2 s perceived (the non-streaming intent-extraction call adds
   ~1 s over Phase 2's streaming chat).

Fixes applied this phase from live feedback: find→name fallback; "Johns Creek"/locality words
no longer over-filter area; ordinal list memory; "more results" with cuisine-topic retention
and an exhausted-list reply; STT domain prompt. All verified at the text level and locked into
the scenario eval (which stayed at 100%).

## Decision: defer conversational naturalness + STT to Phase 5

The scripted gate passes and the core logic + safety guarantees are correct, but the
regex/10-intent architecture will not converge to natural phone conversation by patching. The
agreed path (option B) is to finalize Phase 4 here and **re-architect in Phase 5** so the LLM
owns the dialogue — given dictionary results as grounded context, handling phrasing,
follow-ups and meta-questions naturally — while code keeps the hard guarantees (facts only
from SQLite, no SMS without confirmation, traps → "I don't know"). This should be designed
against a much larger, messier eval set, offline, not live. STT quality (better model / path,
per-turn re-prompting) is Phase 5 tuning too.

## Safety properties held throughout

- Facts come only from the dictionary; missing → "I don't have that".
- Non-existent restaurants → "I don't know" (never invented), even on garbled STT.
- SMS never sends without an explicit affirmative.
- Human transfer not attempted (graceful decline), per scope decision.

## Notes for Phase 5

- Re-architect router to LLM-owns-dialogue with dictionary grounding + code-enforced guards.
- Expand the eval set with free-form/messy phrasings and multi-turn topic tracking.
- STT: evaluate a stronger model or per-turn `initial_prompt`; measure WER on real call audio.
- Latency: intent extraction is the new long pole (~1 s); consider a fast keyword path for
  common lookups, or streaming.
- Build the "more/meta" handling (counts, "which are open", price) into the new design.
