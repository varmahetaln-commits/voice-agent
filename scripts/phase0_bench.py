#!/usr/bin/env python3
"""Phase 0 benchmark: LLM (Ollama), STT (whisper.cpp), TTS (Piper) and memory on the M1.

Run from the project folder:  .venv/bin/python scripts/phase0_bench.py
Results are printed and saved to logs/phase0_results.json.
"""
import difflib
import json
import re
import shutil
import statistics
import subprocess
import sys
import time
import wave
from pathlib import Path

import psutil
import requests

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "config" / "config.json").read_text())
OLLAMA = CFG["ollama_url"]
MEM_CAP_GB = CFG["memory_cap_gb"]

SYSTEM_PROMPT = (
    "You extract intent for a restaurant phone assistant in Johns Creek, GA. "
    "Reply with JSON only, keys: intent, cuisine, area, open_now, restaurant_name. "
    "intent is one of: find, details, phone, address, send_details, human, out_of_scope. "
    "Use null for unknown values."
)
QUESTIONS = [
    "Is there a Thai place open now near Medlock Bridge?",
    "What time does Sushi Palace close tonight?",
    "Give me the phone number for the Italian restaurant on State Bridge Road.",
    "Somewhere vegetarian friendly for lunch in Johns Creek.",
    "Can I talk to a real person please?",
]


def mem_snapshot():
    vm = psutil.virtual_memory()
    ollama_rss = 0
    # Ollama runs the model in a separate runner process ("llama-server" /
    # "ollama runner"), not the parent "ollama" process. Match all of them,
    # otherwise the loaded-model memory (the bulk of the footprint) is missed.
    for p in psutil.process_iter(["name", "memory_info"]):
        name = (p.info["name"] or "").lower()
        if ("ollama" in name or "llama-server" in name) and p.info["memory_info"]:
            ollama_rss += p.info["memory_info"].rss
    free_pct = None
    if shutil.which("memory_pressure"):
        out = subprocess.run(["memory_pressure"], capture_output=True, text=True).stdout
        m = re.search(r"free percentage:\s*(\d+)%", out)
        if m:
            free_pct = int(m.group(1))
    return {
        "used_gb": round((vm.total - vm.available) / 1e9, 2),
        "available_gb": round(vm.available / 1e9, 2),
        "ollama_rss_gb": round(ollama_rss / 1e9, 2),
        "system_free_pct": free_pct,
        "swap_used_gb": round(psutil.swap_memory().used / 1e9, 2),
    }


def bench_llm(model):
    print(f"\n== LLM: {model}")
    rows = []
    valid_json = 0
    for i, q in enumerate([QUESTIONS[0]] + QUESTIONS):  # first run is warm-up
        body = {
            "model": model,
            "stream": True,
            "format": "json",
            "keep_alive": "30m",
            "options": {"num_ctx": CFG["num_ctx"], "temperature": 0},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": q},
            ],
        }
        start = time.perf_counter()
        first = None
        text = ""
        final = {}
        with requests.post(f"{OLLAMA}/api/chat", json=body, stream=True, timeout=300) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line:
                    continue
                chunk = json.loads(line)
                piece = chunk.get("message", {}).get("content", "")
                if piece and first is None:
                    first = time.perf_counter() - start
                text += piece
                if chunk.get("done"):
                    final = chunk
        total = time.perf_counter() - start
        tps = None
        if final.get("eval_duration"):
            tps = final["eval_count"] / (final["eval_duration"] / 1e9)
        if i == 0:
            print(f"  warm-up: load+first run {total:.2f}s")
            continue
        ok = False
        try:
            json.loads(text)
            ok = True
        except Exception:
            pass
        valid_json += ok
        rows.append({"question": q, "ttft_s": first, "total_s": total, "tokens_per_s": tps, "valid_json": ok})
        print(f"  ttft {first:.2f}s  total {total:.2f}s  {tps:.1f} tok/s  json={'ok' if ok else 'BAD'}")
    res = {
        "model": model,
        "median_ttft_s": round(statistics.median(r["ttft_s"] for r in rows), 3),
        "median_total_s": round(statistics.median(r["total_s"] for r in rows), 3),
        "median_tokens_per_s": round(statistics.median(r["tokens_per_s"] for r in rows), 1),
        "valid_json": f"{valid_json}/{len(rows)}",
        "memory": mem_snapshot(),
        "runs": rows,
    }
    print(f"  median ttft {res['median_ttft_s']}s, {res['median_tokens_per_s']} tok/s, json {res['valid_json']}")
    print(f"  memory: {res['memory']}")
    return res


def unload(model):
    requests.post(f"{OLLAMA}/api/generate", json={"model": model, "keep_alive": 0}, timeout=60)


def make_sample():
    """Spoken sample, downgraded to 8 kHz telephone quality, then up to 16 kHz for whisper."""
    out = ROOT / "data" / "samples"
    out.mkdir(parents=True, exist_ok=True)
    ref = "Is there a Thai restaurant open now near Medlock Bridge"
    if not shutil.which("say"):
        return None, ref
    aiff, w8, w16 = out / "s.aiff", out / "s8.wav", out / "s16.wav"
    subprocess.run(["say", "-o", str(aiff), ref], check=True)
    subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@8000", str(aiff), str(w8)], check=True)
    subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", str(w8), str(w16)], check=True)
    return w16, ref


def bench_stt():
    print("\n== STT: whisper.cpp")
    cli = shutil.which("whisper-cli")
    wav, ref = make_sample()
    if not cli or wav is None:
        print("  skipped (whisper-cli or sample audio not available)")
        return []
    results = []
    for name in CFG["stt_models"]:
        model = ROOT / "models" / f"ggml-{name}.bin"
        if not model.exists():
            print(f"  {name}: model file missing, skipped")
            continue
        times, text = [], ""
        for _ in range(3):
            t = time.perf_counter()
            out = subprocess.run([cli, "-m", str(model), "-f", str(wav), "-nt", "-t", "4"],
                                 capture_output=True, text=True)
            times.append(time.perf_counter() - t)
            text = out.stdout.strip()
        sim = difflib.SequenceMatcher(None, ref.lower().split(), re.sub(r"[^\w\s]", "", text.lower()).split()).ratio()
        res = {"model": name, "median_s": round(statistics.median(times), 2),
               "word_match": round(sim, 2), "text": text, "memory": mem_snapshot()}
        results.append(res)
        print(f"  {name}: {res['median_s']}s per utterance, word match {res['word_match']}  -> {text!r}")
    return results


def bench_tts():
    print("\n== TTS: Piper")
    piper = ROOT / ".venv" / "bin" / "piper"
    voice = ROOT / "models" / f"{CFG['tts_voice']}.onnx"
    if not piper.exists() or not voice.exists():
        print("  skipped (piper or voice file not available)")
        return {}
    out = ROOT / "data" / "samples" / "tts.wav"
    text = "Sure. Thai Orchid on Medlock Bridge Road is open until ten tonight."
    times = []
    for _ in range(3):
        t = time.perf_counter()
        subprocess.run([str(piper), "--model", str(voice), "--output_file", str(out)],
                       input=text, text=True, capture_output=True)
        times.append(time.perf_counter() - t)
    with wave.open(str(out)) as w:
        dur = w.getnframes() / w.getframerate()
    res = {"median_s": round(statistics.median(times), 2), "audio_s": round(dur, 2),
           "realtime_factor": round(statistics.median(times) / dur, 2), "memory": mem_snapshot()}
    print(f"  {res['median_s']}s to synthesize {res['audio_s']}s of speech (factor {res['realtime_factor']})")
    return res


def main():
    try:
        requests.get(OLLAMA, timeout=5)
    except Exception:
        sys.exit("Ollama is not running. Start it with: ollama serve")
    results = {"baseline_memory": mem_snapshot(), "llm": [], "stt": [], "tts": {}}
    print("Baseline memory:", results["baseline_memory"])
    for model in CFG["llm_models"]:
        results["llm"].append(bench_llm(model))
        unload(model)
    results["stt"] = bench_stt()
    results["tts"] = bench_tts()

    # Final check: keep the preferred model resident and read memory with it loaded.
    pick = CFG["llm_models"][0]
    bench_llm(pick)
    final_mem = mem_snapshot()
    results["resident_check"] = {"model": pick, "memory": final_mem}
    est = final_mem["ollama_rss_gb"] + CFG["other_components_estimate_gb"]
    print(f"\n== Resident check with {pick} loaded: {final_mem}")
    print(f"   Estimated voice-agent footprint: {est:.2f} GB (cap {MEM_CAP_GB} GB) -> "
          f"{'PASS' if est <= MEM_CAP_GB else 'OVER BUDGET'}")
    print("   Also open Activity Monitor: memory pressure should be green and swap near zero.")

    (ROOT / "logs").mkdir(exist_ok=True)
    (ROOT / "logs" / "phase0_results.json").write_text(json.dumps(results, indent=2))
    print("\nSaved logs/phase0_results.json")


if __name__ == "__main__":
    main()
