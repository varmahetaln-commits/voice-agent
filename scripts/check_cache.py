#!/usr/bin/env python3
"""Measure Ollama prompt-prefix KV cache behaviour for the router's understand() prompt.

Read-only: builds the same system + few-shot prefix router.understand() uses and reports
prompt_eval_count per call. If the prefix caches, repeated/subsequent calls process far
fewer prompt tokens than the first.
"""
import asyncio
import sys
from pathlib import Path

import aiohttp

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import router  # noqa: E402


def build_messages(user_text):
    msgs = [{"role": "system", "content": router.UNDERSTAND_SYSTEM}]
    for u, a in router._FEWSHOT:
        msgs.append({"role": "user", "content": u})
        msgs.append({"role": "assistant", "content": a})
    msgs.append({"role": "user", "content": user_text})
    return msgs


async def call(session, user_text):
    body = {
        "model": router.LLM_MODEL, "stream": False, "format": "json", "keep_alive": "30m",
        "options": {"num_ctx": router.CFG["num_ctx"], "temperature": 0},
        "messages": build_messages(user_text),
    }
    async with session.post(f"{router.OLLAMA_URL}/api/chat", json=body) as r:
        d = await r.json()
    return {
        "prompt_tokens": d.get("prompt_eval_count"),
        "prompt_ms": round(d.get("prompt_eval_duration", 0) / 1e6),
        "gen_tokens": d.get("eval_count"),
        "total_ms": round(d.get("total_duration", 0) / 1e6),
    }


async def main():
    async with aiohttp.ClientSession() as s:
        # warm the model
        await call(s, "warm up")

        print("== Method A: identical request twice ==")
        a1 = await call(s, "[no context] where is Five Guys?")
        a2 = await call(s, "[no context] where is Five Guys?")
        print(f"  call 1 (cold): prompt_eval={a1['prompt_tokens']} tok, {a1['prompt_ms']}ms  total {a1['total_ms']}ms")
        print(f"  call 2 (warm): prompt_eval={a2['prompt_tokens']} tok, {a2['prompt_ms']}ms  total {a2['total_ms']}ms")
        print("  -> cache HIT" if (a2['prompt_tokens'] or 999) < (a1['prompt_tokens'] or 0) else "  -> no reuse")

        print("\n== Method B: different caller lines, same system+few-shot prefix ==")
        turns = [
            "[no context] any good thai places?",
            "[discussing Thai Spice] and what's their phone number?",
            "[last list: 1 Thai 2, 2 Thai Spice, 3 Lon U] where is the third one?",
            "[discussing Lon U] are they open right now?",
        ]
        for i, t in enumerate(turns):
            r = await call(s, t)
            print(f"  turn {i}: prompt_eval={r['prompt_tokens']} tok  prompt {r['prompt_ms']}ms  total {r['total_ms']}ms")
        print("  (prompt_eval staying small while lines vary = few-shot prefix cached)")


if __name__ == "__main__":
    asyncio.run(main())
