---
description: Run Phase 0 for the voice agent: install, benchmark, choose models, write the Phase 0 report
---

Execute Phase 0 from CLAUDE.md on this machine. Work through these steps in order and stop at the end for my go-ahead.

1. Run `RUN_BENCH=n bash scripts/setup_phase0.sh` to check the system, install Ollama and whisper.cpp, pull the two candidate models, download the speech models, and create the Python environment. If any step fails, diagnose it, fix the script, rerun, and note the fix.
2. Before benchmarking, check memory pressure and tell me if other heavy apps appear to be open. Then run `.venv/bin/python scripts/phase0_bench.py`.
3. Read `logs/phase0_results.json`. Choose the LLM (3B unless the 1.5B is clearly sufficient on valid-JSON rate and the 3B is too slow or too large) and the whisper size (base unless tiny is needed for latency). Update `config/config.json` so the chosen models come first.
4. Write `docs/phase0_report.md` with: machine details, a results table for LLM, STT, TTS and memory, the choices with one-sentence reasons, a pass or fail line for each Phase 0 gate, and any fixes you made.
5. Draft 30 to 50 evaluation questions in `data/eval_questions.md` grouped as: name lookups including mispronounced names (8 to 10), cuisine and area searches (8), hours and open-now (6), phone and address with follow-ups (5), dietary filters (4), vague requests (4), out-of-scope (3), trap questions about restaurants that do not exist (4), human transfer and SMS (3). Use placeholder restaurant names marked TODO until the dictionary exists in Phase 3.
6. Create `.env.example` with placeholders for the Twilio account SID, auth token, phone number, and tunnel URL, and make sure `.gitignore` excludes `.env`, `models/`, `.venv/`, `logs/` and `data/samples/`.
7. Finish with the Phase 0 report summary and the manual steps still open for me: create the Twilio account and buy a local number, and install a tunnel.
