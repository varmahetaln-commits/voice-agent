#!/usr/bin/env python3
"""Summarize logs/metrics.jsonl: latency percentiles + outcome mix.

Usage: .venv/bin/python scripts/metrics_summary.py [--save baseline.json]
The Phase 5 gate is p95 end-of-speech -> first audio <= 2.5 s.
"""
import json
import statistics
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MET = ROOT / "logs" / "metrics.jsonl"


def pct(values, p):
    if not values:
        return None
    vs = sorted(values)
    k = min(len(vs) - 1, int(round(p / 100 * (len(vs) - 1))))
    return vs[k]


def main():
    if not MET.exists():
        sys.exit("no metrics yet")
    rows = [json.loads(l) for l in MET.read_text().splitlines() if l.strip()]
    fa = [r["first_audio_ms"] for r in rows if "first_audio_ms" in r]
    stages = ["transcript", "understanding", "first_audio"]
    print(f"turns: {len(rows)} | with first-audio timing: {len(fa)}")
    print("\nstage latencies (ms, p50 / p95 / max):")
    for st in stages:
        vals = [r["stages_ms"].get(st) for r in rows if r.get("stages_ms", {}).get(st) is not None]
        if vals:
            print(f"  {st:14} p50={pct(vals,50):>5} p95={pct(vals,95):>5} max={max(vals):>5}")
    print("\noutcomes:")
    for action, n in Counter(r.get("action", "?") for r in rows).most_common():
        print(f"  {action:16} {n}")

    # Speech-to-text confidence per turn, lowest first: use this to see whether misheard
    # turns separate from clean ones before choosing any "please repeat" threshold.
    conf_rows = [r for r in rows if r.get("stt_conf") is not None]
    if conf_rows:
        print("\nspeech-to-text confidence (lowest first):")
        for r in sorted(conf_rows, key=lambda r: r["stt_conf"]):
            print(f"  {r['stt_conf']:.3f} (min {r['stt_conf_min']:.3f})  "
                  f"[{r.get('action', '?')}] {r.get('transcript', '')!r}")

    summary = {
        "turns": len(rows),
        "first_audio_ms": {"p50": pct(fa, 50), "p95": pct(fa, 95), "max": max(fa) if fa else None},
        "gate_p95_le_2500ms": (pct(fa, 95) or 1e9) <= 2500,
    }
    print(f"\nfirst-audio p50={summary['first_audio_ms']['p50']}ms "
          f"p95={summary['first_audio_ms']['p95']}ms (gate p95<=2500ms): "
          f"{'PASS' if summary['gate_p95_le_2500ms'] else 'FAIL'}")

    if "--save" in sys.argv:
        out = ROOT / "logs" / sys.argv[sys.argv.index("--save") + 1]
        out.write_text(json.dumps(summary, indent=2))
        print(f"saved baseline -> {out}")


if __name__ == "__main__":
    main()
