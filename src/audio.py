"""Audio helpers for the voice agent.

Twilio Media Streams carry 8 kHz mu-law in 20 ms frames (160 bytes). whisper wants
16 kHz PCM16; Piper (lessac-medium) emits 22050 Hz PCM16. These helpers convert
between those domains. audioop is deprecated (removed in 3.13) but present on our
3.11 venv and is the cheapest option; revisit if we ever move to 3.13.
"""
import audioop

MULAW_FRAME_BYTES = 160  # 20 ms of 8 kHz mu-law
SAMPLE_RATE_IN = 8000
SAMPLE_RATE_WHISPER = 16000


def mulaw_to_pcm8k(mulaw: bytes) -> bytes:
    """Twilio mu-law -> 16-bit PCM at 8 kHz."""
    return audioop.ulaw2lin(mulaw, 2)


def pcm_to_mulaw(pcm16: bytes) -> bytes:
    """16-bit PCM -> mu-law (same rate)."""
    return audioop.lin2ulaw(pcm16, 2)


def resample(pcm16: bytes, in_rate: int, out_rate: int) -> bytes:
    """Resample 16-bit mono PCM. One-shot (state not carried across calls)."""
    if in_rate == out_rate:
        return pcm16
    converted, _ = audioop.ratecv(pcm16, 2, 1, in_rate, out_rate, None)
    return converted


def pcm8k_to_whisper_wav_bytes(pcm8k: bytes) -> bytes:
    """8 kHz PCM -> a complete 16 kHz mono 16-bit WAV file (in memory)."""
    import io
    import wave

    pcm16k = resample(pcm8k, SAMPLE_RATE_IN, SAMPLE_RATE_WHISPER)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE_WHISPER)
        w.writeframes(pcm16k)
    return buf.getvalue()


def frame_mulaw(mulaw: bytes, frame_bytes: int = MULAW_FRAME_BYTES):
    """Yield fixed-size mu-law frames; pad the final short frame with silence (0xFF)."""
    for i in range(0, len(mulaw), frame_bytes):
        chunk = mulaw[i : i + frame_bytes]
        if len(chunk) < frame_bytes:
            chunk = chunk + b"\xff" * (frame_bytes - len(chunk))
        yield chunk
