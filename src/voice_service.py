#!/usr/bin/env python3
"""Phase 4 voice service: VAD -> STT -> router -> TTS with barge-in.

One lean aiohttp process (the second of the two processes; Ollama is the other). Models are
loaded resident at startup so turns are warm. The router (src/router.py) understands the
caller, answers from the SQLite dictionary (facts never from model memory), and sends SMS
only after confirmation. Human transfer is not supported (graceful decline).

Run:  .venv/bin/python src/voice_service.py   (PORT env overrides 8080)
"""
import asyncio
import base64
import json
import logging
import os
import re
import time
from collections import deque
from pathlib import Path

import aiohttp
import numpy as np
from aiohttp import WSMsgType, web
from silero_vad import VADIterator, load_silero_vad

import pipeline
import router
from audio import mulaw_to_pcm8k
from metrics import TurnMetrics

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "config" / "config.json").read_text())
PORT = int(os.environ.get("PORT", "8080"))
SILENCE_MS = CFG["end_of_turn_silence_ms"]
# After the goodbye has been heard (Twilio echoes our mark), wait this long; any caller
# speech in that window cancels the hang-up.
HANGUP_GRACE_S = CFG.get("hangup_grace_ms", 1500) / 1000
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


def _load_env() -> dict:
    """Minimal .env reader (Twilio creds for outbound SMS); never logged."""
    env = {}
    envf = ROOT / ".env"
    if envf.exists():
        for line in envf.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


_ENV = _load_env()


def make_sms_sender():
    """Return async fn(to, body) -> bool that sends SMS via Twilio REST, or None if unconfigured."""
    sid = _ENV.get("TWILIO_ACCOUNT_SID")
    token = _ENV.get("TWILIO_AUTH_TOKEN")
    frm = _ENV.get("TWILIO_PHONE_NUMBER")
    if not (sid and token and frm):
        return None

    async def send(to: str, body: str) -> bool:
        url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
        auth = aiohttp.BasicAuth(sid, token)
        data = {"To": to, "From": frm, "Body": body}
        try:
            async with aiohttp.ClientSession() as s:
                async with s.post(url, data=data, auth=auth) as r:
                    ok = r.status in (200, 201)
                    if not ok:
                        log.info(f"SMS send failed: HTTP {r.status}")
                    return ok
        except Exception as e:
            log.info(f"SMS send error: {type(e).__name__}")
            return False

    return send


_SMS_SENDER = make_sms_sender()

# VAD runs at 8 kHz; Silero wants fixed 256-sample windows there.
VAD_WINDOW = 256
VAD_WINDOW_BYTES = VAD_WINDOW * 2
FRAME_MS = 20
PACE_S = 0.019  # per-frame send pacing (just under real time to avoid underruns)
PREBUF_MS = 300  # pre-speech audio kept so utterances are not clipped at the front
MIN_UTTER_BYTES = 8000 * 2 * 0.3  # ignore <300 ms blips (false VAD triggers)

LOG_DIR = ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s.%(msecs)03d %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
    handlers=[logging.StreamHandler(), logging.FileHandler(LOG_DIR / "phase2_voice.log")],
)
log = logging.getLogger("voice")

_vad_model = load_silero_vad(onnx=True)


def redact(num: str) -> str:
    return num[:5] + "XXXXXXX" if num and len(num) > 5 else "unknown"


def redact_digits(text: str) -> str:
    """Mask phone-number-like digit runs (7+ digits, spaces/dashes allowed) in transcripts."""
    return re.sub(r"\d(?:[\s\-.]?\d){6,}", "[number]", text or "")


class CallSession:
    """State machine for one call: listen -> (speech end) -> respond, with barge-in."""

    def __init__(self, ws: web.WebSocketResponse):
        self.ws = ws
        self.vad = VADIterator(_vad_model, sampling_rate=8000,
                               min_silence_duration_ms=SILENCE_MS, speech_pad_ms=100)
        self.vad_buf = bytearray()       # accumulates pcm until a full VAD window
        self.prebuf = deque(maxlen=int(PREBUF_MS / FRAME_MS))  # recent pcm frames
        self.utter = bytearray()         # current utterance pcm (8 kHz)
        self.in_speech = False
        self.proc_task: asyncio.Task | None = None
        self.stream_sid = None
        self.call_sid = "?"
        self.conv = router.Conversation(caller_number=None, sms_sender=_SMS_SENDER)
        self.goodbye_heard = False       # Twilio confirmed the goodbye audio finished playing
        self.goodbye_sent = False        # goodbye audio + mark sent, waiting for the echo
        self.hangup_task: asyncio.Task | None = None

    # ---- inbound audio -------------------------------------------------------
    def feed(self, pcm: bytes) -> None:
        self.prebuf.append(pcm)
        if self.in_speech:
            self.utter += pcm
        self.vad_buf += pcm
        while len(self.vad_buf) >= VAD_WINDOW_BYTES:
            window = bytes(self.vad_buf[:VAD_WINDOW_BYTES])
            del self.vad_buf[:VAD_WINDOW_BYTES]
            samples = np.frombuffer(window, dtype=np.int16).astype(np.float32) / 32768.0
            evt = self.vad(samples)
            if evt and "start" in evt:
                self._on_speech_start()
            elif evt and "end" in evt:
                self._on_speech_end()

    def _on_speech_start(self) -> None:
        if self.hangup_task and not self.hangup_task.done():
            self.hangup_task.cancel()
            log.info(f"[{self.call_sid}] hang-up paused (caller speaking)")
        if self.proc_task and not self.proc_task.done():
            self._barge_in()
        self.in_speech = True
        self.utter = bytearray(b"".join(self.prebuf))  # include pre-speech pad
        log.info(f"[{self.call_sid}] speech start")

    def _on_speech_end(self) -> None:
        if not self.in_speech:
            return
        self.in_speech = False
        t_end = time.perf_counter()
        utter = bytes(self.utter)
        self.utter = bytearray()
        if len(utter) < MIN_UTTER_BYTES:
            log.info(f"[{self.call_sid}] speech end ignored (too short)")
            if self.goodbye_heard:          # a blip, not a new request: re-arm the hang-up
                self._arm_hangup()
            return
        self.goodbye_heard = self.goodbye_sent = False   # caller said something real: stay on
        log.info(f"[{self.call_sid}] speech end -> responding ({len(utter) / 16000:.1f}s audio)")
        self.proc_task = asyncio.create_task(self._respond(utter, t_end))

    def _barge_in(self) -> None:
        log.info(f"[{self.call_sid}] BARGE-IN: cancelling response")
        self.proc_task.cancel()
        if self.stream_sid:
            asyncio.create_task(self._send_json({"event": "clear", "streamSid": self.stream_sid}))

    # ---- hang-up after goodbye -------------------------------------------------
    def on_mark(self, name: str) -> None:
        """Twilio echoes a mark once all audio sent before it has played to the caller."""
        if name == "goodbye" and self.goodbye_sent:
            self.goodbye_sent, self.goodbye_heard = False, True
            self._arm_hangup()

    def _arm_hangup(self) -> None:
        if self.hangup_task and not self.hangup_task.done():
            self.hangup_task.cancel()
        self.hangup_task = asyncio.create_task(self._hangup_after_grace())

    async def _hangup_after_grace(self) -> None:
        await asyncio.sleep(HANGUP_GRACE_S)
        if self.in_speech:
            return
        log.info(f"[{self.call_sid}] HANG-UP after goodbye ({HANGUP_GRACE_S:.1f}s silence)")
        await self.ws.close()   # ends <Connect><Stream>; TwiML continues to <Hangup/>

    # ---- the turn ------------------------------------------------------------
    async def _respond(self, utter: bytes, t_end: float) -> None:
        m = TurnMetrics(self.call_sid, t_end)
        try:
            text, conf, conf_min = await pipeline.transcribe_with_conf(utter)
            m.stage("transcript")
            # Logged for analysis only (behaviour unchanged): data to choose a "please repeat"
            # threshold for misheard lines later.
            m.set(transcript=redact_digits(text), stt_conf=conf, stt_conf_min=conf_min)
            log.info(f"[{self.call_sid}] transcript (+{m.rec['stages_ms']['transcript']}ms, "
                     f"conf {conf}): {redact_digits(text)!r}")
            if len(text) < 2:
                m.set(action="unintelligible"); m.emit()
                return
            result = await self.conv.handle(text)  # understand + lookup + action
            reply = result["reply"]
            m.stage("understanding")
            m.set(action=result["action"])
            log.info(f"[{self.call_sid}] intent done [{result['action']}] "
                     f"(+{m.rec['stages_ms']['understanding']}ms): {reply!r}")
            # Speak sentence-by-sentence so first audio starts fast, and synthesize sentence N+1
            # while sentence N is being sent so there is no silent gap between sentences.
            sentences = [x for x in _SENTENCE_SPLIT.split(reply) if x.strip()]
            first_audio = False
            nxt = asyncio.create_task(pipeline.synth_mulaw_frames(sentences[0])) if sentences else None
            try:
                for i in range(len(sentences)):
                    frames = await nxt
                    nxt = (asyncio.create_task(pipeline.synth_mulaw_frames(sentences[i + 1]))
                           if i + 1 < len(sentences) else None)
                    for frame in frames:
                        await self._send_media(frame)
                        if not first_audio:
                            first_audio = True
                            m.stage("first_audio")
                            log.info(f"[{self.call_sid}] FIRST AUDIO (+{m.rec['stages_ms']['first_audio']}ms)")
                        await asyncio.sleep(PACE_S)
            finally:
                if nxt and not nxt.done():
                    nxt.cancel()   # barge-in or error: drop the prefetched sentence
            if result["action"] == "goodbye":
                # Hang up only after Twilio reports the goodbye was actually heard.
                self.goodbye_sent = True
                await self._send_json({"event": "mark", "streamSid": self.stream_sid,
                                       "mark": {"name": "goodbye"}})
            m.emit()
        except asyncio.CancelledError:
            log.info(f"[{self.call_sid}] response cancelled (barge-in)")
            m.set(action="barge_in"); m.emit()
            raise
        except Exception as e:
            # Never let one turn's failure kill the call; apologise and keep listening.
            log.warning(f"[{self.call_sid}] turn error: {type(e).__name__}: {e}")
            m.set(action="error"); m.emit()
            try:
                async for frame in pipeline.synth_frames(
                        "Sorry, I had a problem with that. Could you say it again?"):
                    await self._send_media(frame)
                    await asyncio.sleep(PACE_S)
            except Exception:
                pass

    # ---- outbound ------------------------------------------------------------
    async def _send_media(self, mulaw_frame: bytes) -> None:
        await self._send_json({
            "event": "media",
            "streamSid": self.stream_sid,
            "media": {"payload": base64.b64encode(mulaw_frame).decode("ascii")},
        })

    async def _send_json(self, obj: dict) -> None:
        try:
            await self.ws.send_str(json.dumps(obj))
        except ConnectionResetError:
            pass


_active_call = False  # one call at a time (CLAUDE.md constraint)


async def voice(request: web.Request) -> web.Response:
    form = await request.post() if request.method == "POST" else request.query
    host = request.headers.get("X-Forwarded-Host") or request.host
    caller = form.get("From", "")
    log.info(f"[{form.get('CallSid', '?')}] incoming call from {redact(caller)}")
    if _active_call:
        log.info(f"[{form.get('CallSid', '?')}] busy -> deflecting (one call at a time)")
        twiml = ('<?xml version="1.0" encoding="UTF-8"?><Response>'
                 "<Say>Sorry, I'm helping another caller right now. Please try again in a "
                 "few minutes.</Say><Hangup/></Response>")
        return web.Response(text=twiml, content_type="text/xml")
    # Pass the caller's number to the stream so the router can offer SMS to it.
    twiml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        "<Say>Hi! I can help with restaurants in Johns Creek. What would you like to know?</Say>"
        f'<Connect><Stream url="wss://{host}/stream">'
        f'<Parameter name="from" value="{caller}"/>'
        "</Stream></Connect>"
        "<Hangup/>"
        "</Response>"
    )
    return web.Response(text=twiml, content_type="text/xml")


async def stream(request: web.Request) -> web.WebSocketResponse:
    global _active_call
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    sess = CallSession(ws)
    _active_call = True
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE, WSMsgType.CLOSING):
                    break
                continue
            try:
                data = json.loads(msg.data)
            except (ValueError, TypeError):
                continue  # ignore malformed frames
            event = data.get("event")
            if event == "start":
                sess.stream_sid = data["start"]["streamSid"]
                sess.call_sid = data["start"].get("callSid", "?")
                params = data["start"].get("customParameters", {}) or {}
                sess.conv.caller_number = params.get("from") or None
                log.info(f"[{sess.call_sid}] stream start sid={sess.stream_sid} "
                         f"caller={redact(sess.conv.caller_number or '')}")
            elif event == "media":
                try:
                    sess.feed(mulaw_to_pcm8k(base64.b64decode(data["media"]["payload"])))
                except Exception as e:
                    log.warning(f"[{sess.call_sid}] bad media frame: {type(e).__name__}")
            elif event == "mark":
                sess.on_mark((data.get("mark") or {}).get("name", ""))
            elif event == "stop":
                break
    finally:
        if sess.proc_task and not sess.proc_task.done():
            sess.proc_task.cancel()
        if sess.hangup_task and not sess.hangup_task.done():
            sess.hangup_task.cancel()
        _active_call = False
        log.info(f"[{sess.call_sid}] call ended")
    return ws


async def on_startup(app: web.Application) -> None:
    log.info("warming up models (whisper + piper + ollama)...")
    t = time.perf_counter()
    await pipeline.warmup()
    log.info(f"warmup done in {time.perf_counter() - t:.1f}s; ready for calls")


def main() -> None:
    app = web.Application()
    app.add_routes([
        web.get("/voice", voice), web.post("/voice", voice),
        web.get("/stream", stream),
        web.get("/health", lambda r: web.Response(text="ok")),
    ])
    app.on_startup.append(on_startup)
    log.info(f"voice service listening on :{PORT}")
    web.run_app(app, host="0.0.0.0", port=PORT, print=None)


if __name__ == "__main__":
    main()
