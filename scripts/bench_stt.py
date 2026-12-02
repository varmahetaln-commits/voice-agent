#!/usr/bin/env python3
"""Phase 6 speech-to-text benchmark on phone-quality audio.

Builds a test set once: the eval-scenario sentences plus pilot trouble lines, spoken by
several macOS voices, converted to 8 kHz and round-tripped through mu-law (what Twilio
sends), in two conditions: clean phone audio and phone audio + noise (10 dB SNR).

Then, for ONE whisper model per run (separate processes keep memory readings clean),
reports word error rate, restaurant-name accuracy (the thing that matters most here),
latency and memory. Uses the same initial_prompt as production.

  .venv/bin/python scripts/bench_stt.py --model models/ggml-base.en.bin --out base.json
  .venv/bin/python scripts/bench_stt.py --compare base.json small.json
"""
import argparse
import ast
import audioop
import json
import os
import re
import sqlite3
import statistics
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np
from rapidfuzz import fuzz

ROOT = Path(__file__).resolve().parent.parent
# Generated test clips live under data/samples/ (gitignored); override with BENCH_DIR.
SCRATCH = Path(os.environ.get("BENCH_DIR", ROOT / "data" / "samples" / "stt_testset"))
VOICES = ["Samantha", "Daniel", "Aman", "Karen"]
EXTRA = [  # pilot trouble spots and hard names
    "Where is it located?", "Where is the third one located?", "Is Lon U open right now?",
    "What are the hours for Tadka?", "Is Bukharaa still open?", "Do you have menu items?",
    "What's the phone number for Madras Chetinaad?", "Where is Biryani House?",
    "Tell me about Mom's Indian Kitchen", "Is Zyka open today?",
]


def stt_prompt():
    """Read STT_PROMPT from src/pipeline.py without importing it (import loads models)."""
    tree = ast.parse((ROOT / "src" / "pipeline.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "STT_PROMPT" for t in node.targets):
            return ast.literal_eval(node.value)
    return None


def norm(s):
    s = s.lower().replace("&", " and ").replace("'", "").replace("’", "")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def wer(ref, hyp):
    r, h = norm(ref).split(), norm(hyp).split()
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = d[j]
            d[j] = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev = cur
    return d[len(h)], len(r)


def names_in(sentence, all_names):
    s = f" {norm(sentence)} "
    return [n for n in all_names if len(norm(n)) >= 4 and f" {norm(n)} " in s]


def name_heard(name, hyp):
    toks = [t for t in norm(name).split() if len(t) >= 2]
    hw = norm(hyp).split()
    return bool(toks) and all(any(fuzz.ratio(t, w) >= 75 for w in hw) for t in toks)


def build_testset():
    manifest = SCRATCH / "manifest.json"
    if manifest.exists():
        return json.loads(manifest.read_text())
    SCRATCH.mkdir(parents=True, exist_ok=True)
    scen = json.loads((ROOT / "data" / "eval_scenarios.json").read_text())["scenarios"]
    sents = []
    for sc in scen:
        for t in sc["turns"]:
            if t["say"] not in sents:
                sents.append(t["say"])
    sents += [e for e in EXTRA if e not in sents]
    rng = np.random.default_rng(7)
    items = []
    for vi, voice in enumerate(VOICES):
        for si, text in enumerate(sents):
            base = SCRATCH / f"{voice}_{si}"
            subprocess.run(["say", "-v", voice, "-o", f"{base}.aiff", text], check=True)
            subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@8000", f"{base}.aiff",
                            f"{base}_8k.wav"], check=True)
            with wave.open(f"{base}_8k.wav") as w:
                pcm = w.readframes(w.getnframes())
            x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
            sig = np.sqrt(np.mean(x ** 2)) or 1.0
            noisy = np.clip(x + rng.normal(0, sig / (10 ** (10 / 20)), x.shape), -32768, 32767)
            for cond, arr in (("clean", x), ("noisy", noisy)):
                lin = arr.astype(np.int16).tobytes()
                phone = audioop.ulaw2lin(audioop.lin2ulaw(lin, 2), 2)  # Twilio mu-law path
                (SCRATCH / f"{voice}_{si}_{cond}.pcm").write_bytes(phone)
                items.append({"voice": voice, "text": text, "cond": cond,
                              "pcm": str(SCRATCH / f"{voice}_{si}_{cond}.pcm")})
            os.remove(f"{base}.aiff")
            os.remove(f"{base}_8k.wav")
    manifest.write_text(json.dumps(items))
    return items


def footprint_mb():
    out = subprocess.run(["vmmap", "--summary", str(os.getpid())], capture_output=True, text=True).stdout
    m = re.search(r"Physical footprint:\s+([\d.]+)([KMG])", out)
    if not m:
        return None
    v, u = float(m.group(1)), m.group(2)
    return round(v / 1024 if u == "K" else v * 1024 if u == "G" else v)


def run_model(model_path, out_path):
    from pywhispercpp.model import Model
    items = build_testset()
    con = sqlite3.connect(ROOT / "data" / "dictionary.db")
    all_names = sorted({r[0] for r in con.execute("SELECT name FROM restaurants")}, key=len, reverse=True)
    before = footprint_mb()
    t = time.perf_counter()
    m = Model(model_path, n_threads=4, print_progress=False, print_realtime=False,
              redirect_whispercpp_logs_to=False, initial_prompt=stt_prompt())
    load_s = time.perf_counter() - t
    rows = []
    for it in items:
        pcm8 = Path(it["pcm"]).read_bytes()
        pcm16, _ = audioop.ratecv(pcm8, 2, 1, 8000, 16000, None)
        audio = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
        t = time.perf_counter()
        hyp = "".join(s.text for s in m.transcribe(audio)).strip()
        dt = (time.perf_counter() - t) * 1000
        hyp = re.sub(r"\[.*?\]", "", hyp).strip()
        errs, n = wer(it["text"], hyp)
        names = names_in(it["text"], all_names)
        rows.append({**{k: it[k] for k in ("voice", "text", "cond")}, "hyp": hyp, "ms": round(dt),
                     "errs": errs, "words": n,
                     "names": [{"name": nm, "heard": name_heard(nm, hyp)} for nm in names]})
    after = footprint_mb()
    res = {"model": model_path, "load_s": round(load_s, 2), "footprint_before_mb": before,
           "footprint_after_mb": after, "rows": rows}
    Path(out_path).write_text(json.dumps(res, indent=1))
    print(f"{model_path}: {len(rows)} utterances done -> {out_path}")


def summarize(res):
    out = {}
    for cond in ("clean", "noisy", "all"):
        rs = [r for r in res["rows"] if cond == "all" or r["cond"] == cond]
        e, w = sum(r["errs"] for r in rs), sum(r["words"] for r in rs)
        nm = [n for r in rs for n in r["names"]]
        ms = sorted(r["ms"] for r in rs)
        out[cond] = {"wer": e / w, "names_ok": sum(n["heard"] for n in nm), "names": len(nm),
                     "p50": statistics.median(ms), "p95": ms[int(0.95 * (len(ms) - 1))]}
    return out


def compare(paths):
    data = [json.loads(Path(p).read_text()) for p in paths]
    print(f"utterances per model: {len(data[0]['rows'])} "
          f"({len(VOICES)} voices x clean/noisy phone audio)\n")
    for cond in ("clean", "noisy", "all"):
        print(f"== {cond} ==")
        for d in data:
            s = summarize(d)[cond]
            print(f"  {Path(d['model']).name:26} WER {s['wer']:6.1%}   names heard "
                  f"{s['names_ok']}/{s['names']} ({s['names_ok'] / max(s['names'], 1):.0%})   "
                  f"latency p50 {s['p50']:.0f} ms  p95 {s['p95']:.0f} ms")
    print("\n== memory / load ==")
    for d in data:
        grow = (d["footprint_after_mb"] or 0) - (d["footprint_before_mb"] or 0)
        print(f"  {Path(d['model']).name:26} process footprint {d['footprint_after_mb']} MB "
              f"(+{grow} MB for the model)   load {d['load_s']} s")
    print("\n== names missed by each model (first 12) ==")
    for d in data:
        miss = [(r["voice"], r["cond"], n["name"], r["hyp"]) for r in d["rows"] for n in r["names"]
                if not n["heard"]]
        print(f"  {Path(d['model']).name}: {len(miss)} missed")
        for v, c, n, h in miss[:12]:
            print(f"    [{v}/{c}] {n!r} -> {h!r}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--model")
    ap.add_argument("--out")
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--compare", nargs="+")
    a = ap.parse_args()
    if a.build:
        print(f"{len(build_testset())} utterances in {SCRATCH}")
    elif a.compare:
        compare(a.compare)
    else:
        run_model(a.model, a.out)
