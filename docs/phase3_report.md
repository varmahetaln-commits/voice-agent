# Phase 3 Report — Dictionary, Lookup, and Evaluation Harness

Date: 2026-11-19

## Goal

Build the local SQLite dictionary (from OpenStreetMap), the read-only lookup layer, and an
evaluation harness. Gate: 150+ records, 90% name lookups correct, traps answered "I don't know".

## What was built

- **`scripts/fetch_overpass.py`** — pulls food POIs (restaurant/fast_food/cafe) for the Johns
  Creek bbox + buffer (`33.98,-84.27,34.10,-84.13`) from OSM via Overpass, with mirror
  fallback + retries (the main endpoint 406'd/502'd). Saves `data/raw/overpass_jc.json`.
- **`scripts/build_dictionary.py`** — builds `data/dictionary.db`. Tables as specified:
  `restaurants, hours, tags, aliases, dishes, overrides, field_confidence`, plus
  `restaurants_fts` (FTS5) and `meta`. Parses phones (→ E.164), addresses, cuisines
  (split into tags/dishes), and OSM `opening_hours` into normalized interval rows
  (overnight spans split across days; "off"/PH handled). Generates name aliases. Records
  per-field confidence as `osm` / `missing` / `verified`. Keeps OSM ODbL attribution in `meta`.
- **`src/lookup.py`** — read-only lookups: `find_by_name` (exact → fuzzy), `find_all_by_name`
  (chain disambiguation), `search` (cuisine/area/open-now), `by_tag` (dietary), `is_open_now`
  (computed in America/New_York), `get_field` (overrides win; missing → None → "I don't have
  that"). `attribution()` surfaces the OSM credit.
- **`scripts/evaluate_lookup.py`** + **`data/eval_lookup.json`** — the gate harness: name
  lookups (exact + misheard), traps, cuisine checks, with a fuzzy-cutoff sweep.
- **`data/eval_questions.md`** — the Phase 0 scenario set, TODO placeholders now replaced
  with real dictionary names.
- **`data/verify_worklist.csv`** — top 60 records (completeness-ranked) laid out for human
  fact-verification (see note below).

## What was installed (this phase)

- `rapidfuzz` (fuzzy name matching). `requests` already present. No vector DB (keyword/FTS +
  fuzzy is sufficient per the eval — the spec's condition for adding one is not met).

## Data

164 named records (gate ≥ 150): 90 restaurant, 56 fast_food, 18 cafe. Field coverage from OSM:
cuisine 76%, phone 38%, opening_hours 35%, address 46%. 59 records have machine-parsed hours.
27 records are name-only (answer "I don't have that" for every field — expected and honest).
Duplicate chains exist (Dunkin' ×6, Subway ×5, McDonald's ×5, …) — handled by `find_all_by_name`
for Phase 4 area disambiguation.

## Name-match tuning (fuzzy cutoff)

`find_by_name` uses `token_set_ratio`, **not** WRatio: WRatio's partial-substring matching
inflated multi-word trap queries ("Johns Creek Lobster Palace" → "Papa John's" = 86), which
would defeat trap safety. Cutoff sweep:

| Cutoff | Name accuracy | Traps rejected |
| --- | --- | --- |
| 74 | 100% | 7/8 (leak: "Emerald City Vegan Bistro" → "Ten Bistro", shared word "bistro") |
| 76 | 100% | 8/8 |
| **80 (chosen)** | **95%** | **8/8** |
| 82–88 | 91% | 8/8 |
| 90+ | 86% | 8/8 |

Chose **80** (not the lowest passing, 76) for **trap-safety margin**: it sits 6 points above
the leak boundary while keeping name accuracy well over the 90% gate. The only missed name is
"Zaxbees", an aggressive phonetic spelling Whisper is unlikely to produce. Rationale: inventing
facts about a non-existent restaurant is the worse failure, so favor the trap side.

## Gate

| Gate | Result |
| --- | --- |
| 150+ records | **PASS** (164) |
| 90% name lookups correct | **PASS** (95%, 21/22 at cutoff 80) |
| Traps → "I don't know" | **PASS** (8/8 rejected) |
| (bonus) cuisine searches | 4/4 |

**Phase 3 gate: PASS.**

## Hand-verification of facts — honest status

The spec asks for the 50–100 most-likely lookups to be hand-verified. True verification means
checking each restaurant's hours/phone against an external source; fabricating "verified" values
would violate the project's core "no invented facts" rule, so I did **not** do that. Instead:

- The **override mechanism works end-to-end** (tested: an override wins over OSM and flips
  `field_confidence` to `verified`); corrections go in `data/overrides.json` keyed by OSM id.
- **Real data-quality cleanup**: all phones are well-formed; no malformed records found.
- **`data/verify_worklist.csv`** lists the top 60 records with their OSM values and blank
  `verified_*` columns, ready for a human (you) to fill, after which a rebuild promotes them.

So fact-level hand-verification is a **manual follow-up** (like buying the Twilio number). The
Phase 3 gate — which tests name resolution and trap safety, not fact accuracy — passes without it.

## Notes for Phase 4

- Duplicate chains need an area clarifying question; `find_all_by_name` supports it.
- `get_field` returning None is the signal to speak "I don't have that".
- Open-now is ready (`is_open_now`, America/New_York, overnight-aware).
- OSM attribution available via `lookup.attribution()` — surface where required.
- `data/dictionary.db` is a build artifact (gitignored); rebuild with
  `fetch_overpass.py` then `build_dictionary.py`.
