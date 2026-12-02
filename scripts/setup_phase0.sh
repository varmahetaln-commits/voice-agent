#!/usr/bin/env bash
# Phase 0 setup for the Johns Creek restaurant voice agent (Apple M1, 8 GB).
# Usage: put this file and phase0_bench.py in the same folder, then run:  bash setup_phase0.sh
# Safe to re-run: every step skips work that is already done.

set -u
PROJECT="${PROJECT_DIR:-$HOME/voice-agent}"
HERE="$(cd "$(dirname "$0")" && pwd)"

say_step() { printf "\n\033[1m==> %s\033[0m\n" "$1"; }
warn() { printf "\033[33m  ! %s\033[0m\n" "$1"; }
ok() { printf "  ok: %s\n" "$1"; }

say_step "1. System check"
sw_vers 2>/dev/null | sed 's/^/  /'
ARCH="$(uname -m)"
MEM_GB=$(( $(sysctl -n hw.memsize) / 1073741824 ))
echo "  chip architecture: $ARCH"
echo "  installed memory: ${MEM_GB} GB"
[ "$ARCH" = "arm64" ] || warn "Not Apple silicon; benchmarks will not match the plan."
[ "$MEM_GB" -le 8 ] || echo "  (more than 8 GB found; the plan still targets a 4.5 GB footprint)"
if command -v memory_pressure >/dev/null; then
  memory_pressure | grep -i "free percentage" | sed 's/^/  /'
fi

say_step "2. Homebrew"
if ! command -v brew >/dev/null; then
  warn "Homebrew not found. Install it from https://brew.sh, then re-run this script."
  exit 1
fi
ok "brew $(brew --version | head -1)"

say_step "3. Ollama and models"
command -v ollama >/dev/null || brew install ollama
if ! curl -s http://localhost:11434 >/dev/null; then
  echo "  starting ollama server in the background"
  nohup ollama serve >/tmp/ollama.log 2>&1 &
  sleep 4
fi
curl -s http://localhost:11434 >/dev/null && ok "ollama server is running" || warn "ollama server not reachable; check /tmp/ollama.log"
for m in llama3.2:3b qwen2.5:1.5b; do
  ollama list | grep -q "^$m" && ok "$m already pulled" || ollama pull "$m"
done

say_step "4. Speech tools (whisper.cpp, Python)"
command -v whisper-cli >/dev/null || brew install whisper-cpp || warn "whisper-cpp install failed"
command -v python3 >/dev/null || brew install python
command -v cloudflared >/dev/null || echo "  (tunnel not installed yet; Twilio step will use ngrok or cloudflared)"

say_step "5. Project folder: $PROJECT"
mkdir -p "$PROJECT"/{config,data/samples,models,logs,scripts,src}
if [ -f "$PROJECT/scripts/phase0_bench.py" ]; then
  ok "benchmark script in place"
elif [ -f "$HERE/phase0_bench.py" ]; then
  cp "$HERE/phase0_bench.py" "$PROJECT/scripts/phase0_bench.py" && ok "benchmark script copied"
else
  warn "phase0_bench.py not found; copy it to $PROJECT/scripts/"
fi

if [ ! -f "$PROJECT/config/config.json" ]; then
cat > "$PROJECT/config/config.json" <<'EOF'
{
  "city": "Johns Creek, GA",
  "timezone": "America/New_York",
  "ollama_url": "http://localhost:11434",
  "llm_models": ["llama3.2:3b", "qwen2.5:1.5b"],
  "num_ctx": 2048,
  "stt_models": ["small.en-q5_1", "base.en"],
  "tts_voice": "en_US-lessac-medium",
  "tts_engine": "kokoro",
  "kokoro_voice": "af_heart",
  "memory_cap_gb": 4.5,
  "other_components_estimate_gb": 0.6,
  "latency_targets": {"p50_first_audio_s": 1.5, "p95_first_audio_s": 2.5},
  "end_of_turn_silence_ms": 600,
  "hangup_grace_ms": 1500,
  "max_concurrent_calls": 1
}
EOF
ok "config/config.json written"
fi

say_step "6. Python environment"
if [ ! -d "$PROJECT/.venv" ]; then python3 -m venv "$PROJECT/.venv"; fi
"$PROJECT/.venv/bin/pip" install --quiet --upgrade pip
"$PROJECT/.venv/bin/pip" install --quiet requests psutil piper-tts "kokoro-onnx==0.6.1" || warn "some Python packages failed to install"
ok "virtual environment ready"

say_step "7. Model files (whisper small.en-q5_1 and base.en, Kokoro-82M int8, one Piper voice as fallback)"
dl() { [ -s "$2" ] && ok "$(basename "$2") present" || curl -L --fail -o "$2" "$1" || warn "download failed: $1"; }
HF_W="https://huggingface.co/ggerganov/whisper.cpp/resolve/main"
dl "$HF_W/ggml-base.en.bin" "$PROJECT/models/ggml-base.en.bin"
dl "$HF_W/ggml-small.en-q5_1.bin" "$PROJECT/models/ggml-small.en-q5_1.bin"
HF_P="https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium"
dl "$HF_P/en_US-lessac-medium.onnx" "$PROJECT/models/en_US-lessac-medium.onnx"
dl "$HF_P/en_US-lessac-medium.onnx.json" "$PROJECT/models/en_US-lessac-medium.onnx.json"
mkdir -p "$PROJECT/models/kokoro"
KOKORO_REL="https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
dl "$KOKORO_REL/kokoro-v1.0.int8.onnx" "$PROJECT/models/kokoro/kokoro-v1.0.int8.onnx"
dl "$KOKORO_REL/voices-v1.0.bin" "$PROJECT/models/kokoro/voices-v1.0.bin"

say_step "8. Run the benchmark"
echo "  Close browsers and heavy apps first so the numbers are honest."
ans="${RUN_BENCH:-}"   # set RUN_BENCH=y or RUN_BENCH=n to skip the question (used by Claude Code)
if [ -z "$ans" ] && [ -t 0 ]; then read -r -p "  Run the benchmark now? [y/N] " ans; fi
if [ "${ans:-n}" = "y" ]; then
  "$PROJECT/.venv/bin/python" "$PROJECT/scripts/phase0_bench.py"
else
  echo "  Later, run:  $PROJECT/.venv/bin/python $PROJECT/scripts/phase0_bench.py"
fi

cat <<EOF

Remaining manual Phase 0 steps
  1. Twilio: create an account, buy a local number (770 or 678 area code suits Johns Creek).
  2. Tunnel: brew install cloudflared (or ngrok) so Twilio can reach your laptop in Phase 1.
  3. Write 30 to 50 evaluation questions in $PROJECT/data/eval_questions.md.
  4. Keep logs/phase0_results.json; the Phase 0 gate needs total memory under 4.5 GB.
EOF
