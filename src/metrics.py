"""Phase 5 observability: one structured JSON record per turn.

Appended to logs/metrics.jsonl. A turn record captures the stage latencies the plan
requires (speech end -> transcript -> understanding -> first audio), plus what the agent
understood and did, so we can compute p50/p95 and outcome mixes offline (see
scripts/metrics_summary.py) without reparsing free-text logs. Phone numbers are never stored.
"""
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
METRICS_FILE = ROOT / "logs" / "metrics.jsonl"


class TurnMetrics:
    """Collects timings for one turn; .stage() marks a stage, .emit() writes the record."""

    def __init__(self, call_sid: str, t_speech_end: float):
        self.rec = {"call_sid": call_sid, "stages_ms": {}}
        self._t0 = t_speech_end

    def stage(self, name: str) -> None:
        self.rec["stages_ms"][name] = round((time.perf_counter() - self._t0) * 1000)

    def set(self, **fields) -> None:
        self.rec.update(fields)

    def emit(self) -> dict:
        s = self.rec["stages_ms"]
        # convenience: total speech-end -> first audio, the gate metric
        if "first_audio" in s:
            self.rec["first_audio_ms"] = s["first_audio"]
        METRICS_FILE.parent.mkdir(exist_ok=True)
        with METRICS_FILE.open("a") as f:
            f.write(json.dumps(self.rec) + "\n")
        return self.rec
