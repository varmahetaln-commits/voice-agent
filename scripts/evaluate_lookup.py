#!/usr/bin/env python3
"""Phase 3 evaluation harness for the dictionary lookup layer.

Scores the Phase 3 gate: name lookups >= 90% correct, and every trap (non-existent
restaurant) resolves to "I don't know" (None). Also sweeps the fuzzy cutoff so we can
pick one that maximises name accuracy while keeping traps at 100% rejected.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import lookup  # noqa: E402

EVAL = json.loads((ROOT / "data" / "eval_lookup.json").read_text())


def run(cutoff: int, verbose: bool = False):
    lookup._name_index.cache_clear()
    names = EVAL["name_lookups_exact"] + EVAL["name_lookups_misheard"]
    name_ok = 0
    for case in names:
        r = lookup.find_by_name(case["query"], cutoff=cutoff)
        got = r["name"] if r else None
        ok = got == case["expect"]
        name_ok += ok
        if verbose and not ok:
            print(f"    NAME MISS: {case['query']!r} -> {got!r} (want {case['expect']!r})")
    trap_ok = 0
    for case in EVAL["traps"]:
        r = lookup.find_by_name(case["query"], cutoff=cutoff)
        ok = r is None
        trap_ok += ok
        if verbose and not ok:
            print(f"    TRAP LEAK: {case['query']!r} -> {r['name']!r} (want None)")
    return name_ok, len(names), trap_ok, len(EVAL["traps"])


def main() -> None:
    print("Cutoff sweep (name_accuracy / traps_rejected):")
    best = None
    for cutoff in range(70, 95, 2):
        no, nt, to, tt = run(cutoff)
        acc = no / nt
        traps_ok = to == tt
        flag = "  <- passes gate" if acc >= 0.90 and traps_ok else ""
        print(f"  cutoff {cutoff}: names {no}/{nt} ({acc:.0%}), traps {to}/{tt}{flag}")
        if acc >= 0.90 and traps_ok and best is None:
            best = cutoff

    # Production cutoff lives in lookup.NAME_MATCH_CUTOFF (chosen for trap-safety margin,
    # not merely the lowest that passes). Report the gate at that cutoff.
    chosen = lookup.NAME_MATCH_CUTOFF
    print(f"\nProduction cutoff (lookup.NAME_MATCH_CUTOFF): {chosen}"
          f"  (lowest passing was {best})")
    no, nt, to, tt = run(chosen, verbose=True)
    acc = no / nt

    # cuisine functional checks
    cuisine_ok = 0
    for cs in EVAL["cuisine_searches"]:
        res = lookup.search(cuisine=cs["cuisine"])
        ok = len(res) >= cs["min_results"]
        cuisine_ok += ok
        if not ok:
            print(f"    CUISINE MISS: {cs['cuisine']} -> {len(res)} (want >= {cs['min_results']})")

    print("\n=== Phase 3 gate ===")
    print(f"  records in dictionary: {record_count()} (gate >= 150): {'PASS' if record_count() >= 150 else 'FAIL'}")
    print(f"  name lookups: {no}/{nt} = {acc:.0%} (gate >= 90%): {'PASS' if acc >= 0.90 else 'FAIL'}")
    print(f"  traps -> 'I don't know': {to}/{tt} (gate 100%): {'PASS' if to == tt else 'FAIL'}")
    print(f"  cuisine searches: {cuisine_ok}/{len(EVAL['cuisine_searches'])}")
    gate = record_count() >= 150 and acc >= 0.90 and to == tt
    print(f"\n  PHASE 3 GATE: {'PASS' if gate else 'FAIL'}")
    return chosen


def record_count() -> int:
    con = lookup.connect()
    n = con.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0]
    con.close()
    return n


if __name__ == "__main__":
    main()
