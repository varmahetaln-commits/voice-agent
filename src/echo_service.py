#!/usr/bin/env python3
"""Phase 1 echo service for the Johns Creek restaurant voice agent.

One lean aiohttp process with two endpoints:
  POST/GET /voice   -> returns TwiML that opens a Twilio Media Stream
  WS       /stream  -> echoes inbound 8 kHz mu-law frames straight back to Twilio

No intelligence yet. The only goal is a clean audio round-trip from a real phone
and honest per-stage timing logs, which every later phase builds on.

Run:  .venv/bin/python src/echo_service.py   (PORT env overrides the default 8080)
"""
import json
import logging
import os
import time
from pathlib import Path

from aiohttp import WSMsgType, web

ROOT = Path(__file__).resolve().parent.parent
PORT = int(os.environ.get("PORT", "8080"))
LOG_DIR = ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)


def redact(num: str) -> str:
    """Keep country/area context, hide the subscriber digits (CLAUDE.md rule)."""
    if not num:
        return "unknown"
    return num[:5] + "XXXXXXX" if len(num) > 5 else "REDACTED"


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s.%(msecs)03d %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOG_DIR / "phase1_echo.log"),
    ],
)
log = logging.getLogger("echo")


async def voice(request: web.Request) -> web.Response:
    """Return TwiML telling Twilio to open a bidirectional media stream back to us.

    The wss URL is derived from the inbound Host header, so it works through any
    cloudflared quick tunnel without hardcoding the URL.
    """
    form = await request.post() if request.method == "POST" else request.query
    frm = redact(form.get("From", ""))
    call_sid = form.get("CallSid", "?")
    host = request.headers.get("X-Forwarded-Host") or request.host
    wss_url = f"wss://{host}/stream"
    log.info(f"[{call_sid}] incoming call from {frm} -> stream {wss_url}")
    twiml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        "<Say>Connected. Say something and you will hear it echoed back.</Say>"
        f'<Connect><Stream url="{wss_url}"/></Connect>'
        "</Response>"
    )
    return web.Response(text=twiml, content_type="text/xml")


async def stream(request: web.Request) -> web.WebSocketResponse:
    """Handle the Twilio Media Stream: echo each inbound frame straight back."""
    ws = web.WebSocketResponse()
    await ws.prepare(request)

    t_connect = time.perf_counter()
    stream_sid = None
    call_sid = "?"
    first_in = None
    first_out = None
    frames_in = 0
    frames_out = 0

    async for msg in ws:
        if msg.type != WSMsgType.TEXT:
            if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE, WSMsgType.CLOSING):
                break
            continue
        data = json.loads(msg.data)
        event = data.get("event")

        if event == "connected":
            log.info("[stream] connected")
        elif event == "start":
            start = data["start"]
            stream_sid = start["streamSid"]
            call_sid = start.get("callSid", "?")
            fmt = start.get("mediaFormat", {})
            t_start = time.perf_counter()
            log.info(
                f"[{call_sid}] stream start sid={stream_sid} "
                f"format={fmt.get('encoding')}@{fmt.get('sampleRate')}Hz "
                f"(+{(t_start - t_connect) * 1000:.0f}ms from connect)"
            )
        elif event == "media":
            frames_in += 1
            now = time.perf_counter()
            if first_in is None:
                first_in = now
                log.info(f"[{call_sid}] first inbound frame (+{(now - t_connect) * 1000:.0f}ms)")
            # Echo: send the same mu-law payload back on the outbound track.
            await ws.send_str(
                json.dumps(
                    {
                        "event": "media",
                        "streamSid": stream_sid,
                        "media": {"payload": data["media"]["payload"]},
                    }
                )
            )
            frames_out += 1
            if first_out is None:
                first_out = time.perf_counter()
                log.info(
                    f"[{call_sid}] first outbound frame "
                    f"(+{(first_out - first_in) * 1000:.0f}ms after first inbound)"
                )
        elif event == "stop":
            log.info(f"[{call_sid}] stream stop")
            break

    log.info(f"[{call_sid}] closed: {frames_in} in / {frames_out} out frames")
    return ws


def main() -> None:
    app = web.Application()
    app.add_routes(
        [
            web.get("/voice", voice),
            web.post("/voice", voice),
            web.get("/stream", stream),
            web.get("/health", lambda r: web.Response(text="ok")),
        ]
    )
    log.info(f"echo service listening on http://0.0.0.0:{PORT} (POST /voice, WS /stream)")
    web.run_app(app, host="0.0.0.0", port=PORT, print=None)


if __name__ == "__main__":
    main()
