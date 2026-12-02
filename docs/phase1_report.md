# Phase 1 Report — Twilio Echo Loop

Date: 2026-11-16

## Goal

Prove the full audio round-trip (real phone → Twilio → public tunnel → local service
→ back to Twilio) works, with honest per-stage timing logs, before adding any
intelligence. Gate: a clean echo call from a real phone.

## What was built

- `src/echo_service.py` — one lean aiohttp process, two endpoints:
  - `POST/GET /voice` — returns TwiML (`<Connect><Stream>`) that opens a bidirectional
    Twilio Media Stream. The `wss://` URL is derived from the inbound forwarded Host
    header, so it works through any cloudflared quick tunnel with no hardcoded URL.
  - `GET /stream` — the Media Stream WebSocket; echoes each inbound 8 kHz mu-law frame
    straight back on the outbound track.
  - `GET /health` — liveness check.
- Per-stage timing logs to `logs/phase1_echo.log` (stream connect, start, first inbound
  frame, first outbound frame, stop, frame counts). Caller numbers are redacted.

## What was installed

- `aiohttp` 3.14.5 into the existing `.venv` (the only new dependency this phase).
- `cloudflared` 2026.10.0 (installed end of Phase 0) used as an on-demand quick tunnel.

## Run configuration

- Service: `PORT=8080 .venv/bin/python src/echo_service.py`
- Tunnel: `cloudflared tunnel --url http://localhost:8080` → ephemeral
  `https://brands-knife-multi-stuck.trycloudflare.com` (regenerated each run).
- Twilio number voice webhook pointed at `<tunnel>/voice` (POST) via the REST API.

## Test call result

Call `CAe7a8588…` from a real phone (`+1678…`):

| Stage | Timing |
| --- | --- |
| Incoming call → `/voice` fetched | ok |
| Stream start | +171 ms from WS connect; format `audio/x-mulaw @ 8000 Hz` |
| First inbound frame | +172 ms from connect |
| First outbound frame (echo) | **+1 ms** after first inbound |
| Stream stop / close | 768 frames in / **768 out** (perfect 1:1, ~15.4 s audio) |

The 1:1 frame count and ~1 ms echo turnaround confirm the bidirectional media path.

## Gate

| Gate | Result |
| --- | --- |
| Clean echo call from a real phone | PASS — data round-trip perfect (768/768); caller confirmed hearing own voice echoed back |

## Problems hit and fixes

1. **Inbound calls failed with Twilio error 21264.** Cause: the account is a Trial
   account with no verified caller IDs, so Twilio rejected the call before reaching our
   webhook (our log showed no `/voice` fetch). Fix (user, manual): verified the calling
   number under Console → Phone Numbers → Verified Caller IDs. Not a code issue.
2. **After verifying, the call connected but `/voice` was still never fetched.** Cause:
   the Trial preamble ("press any key to execute your code") requires a keypress before
   Twilio runs the webhook; without it the call ends after ~14 s. Fix (user): press any
   digit after the trial message. Both are Trial-account behaviors that disappear on
   upgrade (planned before the Phase 6 pilot).

## Notes for later phases

- The cloudflared quick-tunnel URL changes every launch; the webhook must be re-pointed
  each run. Consider a small helper script (start service + tunnel + update webhook) in a
  later phase, or a named tunnel once a domain is available.
- The Trial preamble + keypress will remain until the Twilio account is upgraded; fine for
  development, must be resolved before a real pilot.

## Manual steps for the user (recap)

- Twilio Trial account: either keep verifying tester numbers + pressing a key per call, or
  upgrade to paid (removes both frictions) before the Phase 6 pilot.
