# Phase 6 Report — Hardening and Pilot

Date: 2026-12-01 (work from 2026-11-20 to 2026-12-01). Closed at the user's request.

## Gate

Official gate: **pilot complete, no invented facts, memory green.** The p95 ≤ 2.5 s latency
target from Phase 5 / `config.json` is also reported, because the Phase 6 changes moved it.

| Criterion | Measured | Result |
| --- | --- | --- |
| Pilot complete | 3 pilot days of live phone calls: 2026-11-20 (3 calls, 12 turns), 2026-11-30 (Kokoro/Piper A/B + fix verification calls), 2026-12-01 (4 calls, 24 turns) | **PASS** |
| No invented facts | 0 invented facts in every live turn; facts audit 0 violations / 144 checks (phone, address, website for 40 restaurants + 8 trap names × 3 questions) | **PASS** |
| Memory green | Pressure level normal (1) in every check; agent ≈ 3.5 GB (service 0.86 GB + llama3.2:3b 2.32 GB + Ollama 0.37 GB) vs 4.5 GB cap; 10-min loaded soak: free 22–35 %, swap 0 MB until the last sample (171 MB) | **PASS, with caveat** — swap stays near zero only with Brave closed (0.4–1.3 GB swap with Brave open) |
| p95 first audio ≤ 2.5 s (carried from Phase 5) | Clean soak (288 turns) p50 2.14 s / p95 2.84 s; live 2026-12-01 (24 turns) p50 2.06 s / p95 2.83 s | **NOT MET** — cause known, fixes proposed (see Open issues) |

## 1. Hardening

- LLM call bounded at 8 s; Ollama down/timeout → spoken "Sorry, I'm having trouble right now".
  The old ~75-line keyword fallback was deleted (user's choice).
- Malformed Twilio frames ignored; one-call-at-a-time guard deflects a second caller.
- Eval runner made sequential (concurrent runs queued behind Ollama, hit the timeout and
  silently measured the fallback).

## 2. Understanding fixes (context/prompt first, code only for guarantees)

| Problem seen live | Fix |
| --- | --- |
| Model echoed restaurant names from context | State line carries no names; caller line marked "Caller now:"; `_grounded()` drops names the caller didn't say |
| Wrong restaurant ("menu from Lon U Thai" → Thai 2), misheard names | `lookup.resolve_name`: exact → call context (fuzzy or Double Metaphone) → dictionary fuzzy ≥ 80 skipping food-word-only overlaps → sound-only match asks "Did you mean X?" |
| Name after a list treated as a position | Prompt: pick = position words only; a spoken name is fact |
| "Thank you" had no intent | `thanks` intent; `human` narrowed to explicit person/agent requests |
| Menu questions → clarify | `ratings` covers menu/dishes/prices; field `menu`; honest "I don't have menus or ratings" |
| Details reply was "Lon U — thai." | `_details_text`: "Tadka is an Indian place at 11105 State Bridge Road." plus what is missing |
| "Do you have a website?" repeated the details (2026-12-01) | Field `website` (63/164 restaurants have one), spoken as host: "tadkarestaurant dot com" |
| "No, thanks" looped back to "Anything else?" | `goodbye` intent, State "assistant just asked if the caller needs anything else" |
| Line stayed open after goodbye | Hang-up after goodbye: Twilio mark confirms the goodbye was heard, then 1.5 s grace (`hangup_grace_ms`); caller speech pauses/cancels it; TwiML ends with `<Hangup/>` |
| Same unhelpful reply said 2–3 times | No-verbatim-repeat rule: 2nd off-topic/not-understood → "Could you ask it a different way?", 3rd → what I can help with; repeated answer → first sentence + rephrase prompt; `repeat` intent replays exactly what was heard |

## 3. Speech

- **STT: whisper base.en → small.en-q5_1** (`config.json` `stt_models`). Benchmark on 568
  synthetic phone clips: WER 18.9 % → 12.5 %, names heard 66 % → 75 %, +~330 ms, +164 MB.
  Live 2026-12-01: 22 of 24 transcripts correct ("Subway" → "suburb"; one garbled "Addition, Bukhara is open").
- **TTS: Piper → Kokoro-82M int8** (`tts_engine: kokoro`, voice `af_heart`), chosen after a
  live A/B. Piper kept as fallback.
- **No gaps between sentences:** sentence N+1 is synthesized while N plays; prefetch is
  cancelled on barge-in; synthesis serialized by a lock. Offline: gaps 367/337 ms → none > 50 ms.
- STT confidence logged per turn (clean 0.56–0.87 vs garbled 0.52–0.73: they overlap, so a
  confidence threshold alone cannot decide "please repeat").

## 4. Evaluation (final)

| Eval | Result |
| --- | --- |
| Router scenarios (`scripts/evaluate_router.py`) | **81/81** (from 47 at Phase 6 start; live failures added as scenarios) |
| Facts audit (`scripts/audit_facts.py`) | **0 / 144** violations |
| Name lookup + traps (`scripts/evaluate_lookup.py`) | 21/22 (95 %) + 8/8 |

## 5. Latency detail (clean soak, small.en + Kokoro, 288 back-to-back turns)

Stage medians: STT 555 ms, LLM 0.9–1.0 s, Kokoro first sentence ~600 ms. The tail comes from
two causes:

1. **First turn of every call** (2.6–2.8 s live): warmup sends "hi", so the first real turn
   evaluates the whole router prompt (LLM 1.4–1.6 s vs ~0.9 s later).
2. **Digit-heavy sentences**: Kokoro synthesizes the whole sentence before the first frame;
   "The number for Five Guys is 678-455-8669." takes 1.3–1.4 s, addresses ~0.75–0.95 s.

Without phone turns the soak p95 is 2.33 s. Latency also drifted +220 ms over 10 minutes of
continuous load.

## Installed in Phase 6

- `kokoro-onnx` 0.6.1 (pulls `onnxruntime` 1.31.0, `espeakng-loader` 0.2.4) + model files
  `models/kokoro/kokoro-v1.0.int8.onnx` (92 MB), `voices-v1.0.bin` (28 MB)
- `Metaphone` 0.6 (BSD, no dependencies) for sound-alike name matching
- whisper `ggml-small.en-q5_1.bin` (190 MB, downloaded for the benchmark)
- `scripts/setup_phase0.sh` updated: config template (small.en, Kokoro, `hangup_grace_ms`),
  `kokoro-onnx` install, small.en + Kokoro downloads

## Problems hit and fixes

- Ollama quit under 1.7 GB swap mid-session (2026-11-30) → every turn became `llm_unavailable`;
  restarted with `open -a Ollama`. Check Ollama first if evals collapse.
- Cold Ollama reload after idle can exceed the 8 s timeout on the first turn.
- Latency measured while Brave/Dropbox ran was ~0.35 s worse; all gate numbers re-measured
  with them closed.
- The offline hang-up test wrote 6 `CAtest` rows into `logs/metrics.jsonl`; removed.
- A 502 right after a service restart is the tunnel reaching the port before it listens;
  it clears in a few seconds.

## Open issues (not fixed, proposed)

1. **Latency p95 > 2.5 s** — (a) warm up with the real router prompt; (b) speak phone/address
   as two sentences ("Here's the number for Firebirds. 770-225-4662.") so prefetch covers the
   digits.
2. **Chains spoken in lowercase** ("do we have a subway somewhere?") — the model puts "subway"
   in cuisine; `_do_find`'s cuisine-as-name fallback returns ONE branch of 5. Fix: prompt rule
   (brand names go in restaurant even lowercase) + fallback uses all branches; list locations
   by house number + street (today's `_disambiguate` repeats "Peachtree Parkway").
3. "Is there only one X?" / "any other X?" has no intent.
4. Menu reply offers "hours, address, or phone" but not the website.
5. Barge-in does not trim router state (`last_action`, `list_shown`) to what was spoken.
6. Hang-up cancel-by-speech verified offline only (5/5), not on a live call.
7. 78 of 164 restaurants have no street, phone or hours.

## Manual steps for the user

- Fill `data/verify_worklist.csv` (verified address/phone/hours for Lon U and Thai 2 first).
- The cloudflared quick-tunnel URL changes on every restart; re-point the Twilio voice webhook
  (`https://<tunnel>/voice`, HTTP POST) each time.
- Keep Brave closed while the agent serves calls to keep swap near zero.

## Files

- Code: `src/router.py`, `src/voice_service.py`, `src/pipeline.py`, `src/lookup.py`
- Config: `config/config.json` (small.en, Kokoro, `hangup_grace_ms`)
- Eval: `data/eval_scenarios.json` (81), `scripts/audit_facts.py` (website checks)
- Logs: `logs/phase6_memsoak3.log`, `logs/phase6_soak3_metrics.jsonl`,
  `logs/phase6_live_2026-12-01.log`, earlier `logs/phase6_*`
