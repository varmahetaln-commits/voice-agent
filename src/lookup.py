"""Read-only lookups over the Johns Creek restaurant dictionary.

Facts come only from the SQLite dictionary, never model memory. A field that is missing (or
has confidence 'missing') is returned as None so the caller can say "I don't have that". A
name that does not resolve returns None so the caller can say "I don't know" (trap safety).
"open now" is computed here in America/New_York.
"""
import re
import sqlite3
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from metaphone import doublemetaphone
from rapidfuzz import fuzz, process

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "dictionary.db"
TZ = ZoneInfo("America/New_York")

# Below this fuzzy score we treat the name as "not found" (protects trap questions).
# token_set_ratio is used (not WRatio): WRatio's partial-substring matching inflates
# multi-word trap queries ("Johns Creek Lobster Palace" -> "Papa John's" = 86), which
# would defeat trap safety. token_set keeps traps low while matching real/misheard names.
NAME_MATCH_CUTOFF = 80
# A restaurant mentioned earlier in this call matches more loosely: the caller is most likely
# referring back to it, and the alternative ("I couldn't find Lonyu") strands them.
CONTEXT_MATCH_CUTOFF = 65
# Sound-alike codes this short ("Lon U" -> LN, "Thai 2" -> 0, also "the") collide with
# ordinary words, so outside the call's own restaurants they never match by sound alone.
MIN_SOUND_CODE = 4

# Words that say what kind of place it is, not which one. A fuzzy match that overlaps ONLY on
# these is not a name match: "Lawn U Thai" must not resolve to "Thai 2" via the word "thai".
_GENERIC_WORDS = {
    "the", "and", "of", "s", "co", "company", "restaurant", "restaurants", "place", "food",
    "house", "grill", "kitchen", "cafe", "bar", "bistro", "diner", "eatery", "express", "tap",
    "taco", "tacos", "taqueria", "cuisine", "spot", "shop",
}


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    return con


def _normalize(q: str) -> str:
    s = q.lower().replace("&", " and ").replace("'", "")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


# A closed restaurant is only reported when the spoken name is a close match (traps stay safe).
CLOSED_MATCH_CUTOFF = 85


def find_closed(query: str):
    """{name, note, replaced_by} if `query` names a restaurant marked closed in overrides.json,
    else None. Lets the agent say "X has closed" instead of "I couldn't find X"."""
    q = _normalize(query)
    if not q:
        return None
    con = connect()
    try:
        rows = con.execute("SELECT name, note, replaced_by FROM closed").fetchall()
    except sqlite3.OperationalError:      # dictionary built before the closed table existed
        rows = []
    con.close()
    best = max(rows, key=lambda r: fuzz.ratio(q, _normalize(r["name"])), default=None)
    if best and fuzz.ratio(q, _normalize(best["name"])) >= CLOSED_MATCH_CUTOFF:
        return dict(best)
    return None


@lru_cache(maxsize=1)
def _name_index():
    """Build {searchable_string: restaurant_id} from names + aliases (cached)."""
    con = connect()
    idx: dict[str, int] = {}
    for r in con.execute("SELECT id, name FROM restaurants"):
        idx.setdefault(_normalize(r["name"]), r["id"])
    for a in con.execute("SELECT restaurant_id, alias FROM aliases"):
        idx.setdefault(a["alias"], a["restaurant_id"])
    con.close()
    return idx


@lru_cache(maxsize=1)
def _food_words() -> frozenset:
    """Generic words plus every cuisine word in the dictionary's tags (thai, pizza, ...)."""
    con = connect()
    words = set(_GENERIC_WORDS)
    for (v,) in con.execute("SELECT DISTINCT value FROM tags WHERE key='cuisine'"):
        words.update(w for w in re.split(r"[;_\s]+", v.lower()) if w)
    con.close()
    return frozenset(words)


def _strip_food(q: str) -> str:
    """Normalized query minus food/generic words (kept whole if that would empty it)."""
    kept = [w for w in q.split() if w not in _food_words()]
    return " ".join(kept) or q


def _sound(q: str) -> set:
    """Double Metaphone codes of a normalized string, spaces and digits ignored."""
    letters = re.sub(r"[^a-z]", "", q)
    return {c for c in doublemetaphone(letters) if c} if letters else set()


@lru_cache(maxsize=1)
def _sound_index() -> dict:
    """{sound code: {restaurant ids}} over names and aliases (food words stripped)."""
    idx: dict[str, set] = {}
    for key, rid in _name_index().items():
        for code in _sound(_strip_food(key)):
            idx.setdefault(code, set()).add(rid)
    return idx


def _only_food_overlap(q: str, key: str) -> bool:
    """True when the query and a name share words, but only food/generic ones, and the
    query also has its own name words the candidate lacks ("lawn u thai" vs "thai 2")."""
    qw, kw = set(q.split()), set(key.split())
    shared = qw & kw
    own = {w for w in qw - kw if w not in _food_words()}
    return bool(shared) and shared <= _food_words() and bool(own)


def _fuzzy(q: str, cutoff: int):
    """Best dictionary match at or above cutoff, skipping food-word-only overlaps."""
    idx = _name_index()
    for key, score, _ in process.extract(q, idx.keys(), scorer=fuzz.token_set_ratio, limit=5):
        if score < cutoff:
            break
        if not _only_food_overlap(q, key):
            return idx[key], score
    return None, 0


def _context_score(q: str, row: dict) -> int:
    """How well a spoken name fits a restaurant already mentioned in this call."""
    a = _strip_food(q).replace(" ", "")
    b = _strip_food(_normalize(row["name"])).replace(" ", "")
    if _sound(a) & _sound(b):
        return 100
    return round(fuzz.ratio(a, b))


def find_by_name(query: str, cutoff: int = NAME_MATCH_CUTOFF):
    """Resolve a spoken name to a restaurant row, or None if nothing matches well."""
    q = _normalize(query)
    if not q:
        return None
    idx = _name_index()
    if q in idx:
        return get(idx[q])
    rid, _ = _fuzzy(q, cutoff)
    return get(rid) if rid is not None else None


def _all_branches(row: dict, limit: int):
    con = connect()
    rows = [dict(r) for r in con.execute(
        "SELECT * FROM restaurants WHERE name=? ORDER BY street", (row["name"],))]
    con.close()
    return rows[:limit]


def find_all_by_name(query: str, cutoff: int = NAME_MATCH_CUTOFF, limit: int = 6):
    """All restaurants matching a name (chains like Dunkin' appear many times).

    Phase 4's router uses this to disambiguate by area ("which one — on State Bridge
    or Peachtree Parkway?"). Returns [] when nothing matches (trap safety).
    """
    first = find_by_name(query, cutoff=cutoff)
    return _all_branches(first, limit) if first else []


def resolve_name(query: str, mentioned=None, limit: int = 6):
    """Resolve a spoken name using the call's context. Returns (rows, how):

      exact   - name or alias matched exactly (all branches of that name)
      context - fits a restaurant already mentioned this call (that one branch)
      fuzzy   - close dictionary match (all branches)
      sound   - only sounds like one restaurant: the caller must confirm before we use it
      none    - no match -> "I couldn't find..." (trap safety)

    `mentioned` is the list of restaurant rows read out or discussed in this call.
    """
    q = _normalize(query)
    if not q:
        return [], "none"
    idx = _name_index()
    if q in idx:
        return _all_branches(get(idx[q]), limit), "exact"

    best_ctx, ctx_score = None, 0
    for row in mentioned or []:
        s = _context_score(q, row)
        if s > ctx_score:
            best_ctx, ctx_score = row, s
    rid, fz_score = _fuzzy(q, NAME_MATCH_CUTOFF)

    # A strong dictionary match beats a weaker fit to the call's restaurants.
    if rid is not None and fz_score > ctx_score:
        return _all_branches(get(rid), limit), "fuzzy"
    if best_ctx is not None and ctx_score >= CONTEXT_MATCH_CUTOFF:
        return [best_ctx], "context"
    if rid is not None:
        return _all_branches(get(rid), limit), "fuzzy"

    codes = {c for c in _sound(_strip_food(q)) if len(c) >= MIN_SOUND_CODE}
    ids = set().union(*(_sound_index().get(c, set()) for c in codes)) if codes else set()
    if len(ids) == 1:
        return [get(next(iter(ids)))], "sound"
    return [], "none"


def get(restaurant_id: int):
    con = connect()
    row = con.execute("SELECT * FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()
    con.close()
    return dict(row) if row else None


def _overrides(con, rid: int) -> dict:
    return {r["field"]: r["value"] for r in
            con.execute("SELECT field,value FROM overrides WHERE restaurant_id=?", (rid,))}


def get_field(restaurant_id: int, field: str):
    """Return a fact (overrides win), or None if missing -> caller says 'I don't have that'.

    `field` is a logical name: phone, website, address, cuisine, hours.
    """
    con = connect()
    ov = _overrides(con, rid=restaurant_id)
    if field in ov:
        con.close()
        return ov[field]
    r = con.execute("SELECT * FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()
    con.close()
    if not r:
        return None
    if field == "address":
        parts = [r["housenumber"], r["street"]]
        addr = " ".join(p for p in parts if p)
        return addr or None
    if field == "hours":
        return r["opening_hours_raw"]
    return r[field] if field in r.keys() else None


def is_open_now(restaurant_id: int, now: datetime | None = None):
    """True/False if hours are known, else None (-> 'I don't have that')."""
    con = connect()
    rows = con.execute("SELECT dow,open_min,close_min FROM hours WHERE restaurant_id=?",
                       (restaurant_id,)).fetchall()
    con.close()
    if not rows:
        return None
    now = now or datetime.now(TZ)
    dow, minutes = now.weekday(), now.hour * 60 + now.minute
    return any(r["dow"] == dow and r["open_min"] <= minutes < r["close_min"] for r in rows)


def hours_today(restaurant_id: int, now: datetime | None = None):
    """Today's open intervals as [(open_min, close_min), ...]; [] if none known."""
    now = now or datetime.now(TZ)
    con = connect()
    rows = con.execute(
        "SELECT open_min,close_min FROM hours WHERE restaurant_id=? AND dow=? ORDER BY open_min",
        (restaurant_id, now.weekday())).fetchall()
    con.close()
    return [(r["open_min"], r["close_min"]) for r in rows]


def has_hours(restaurant_id: int) -> bool:
    con = connect()
    n = con.execute("SELECT 1 FROM hours WHERE restaurant_id=? LIMIT 1", (restaurant_id,)).fetchone()
    con.close()
    return n is not None


def search(cuisine: str | None = None, area: str | None = None,
           open_now: bool | None = None, limit: int = 3):
    """Find restaurants by cuisine and/or area, optionally only those open now."""
    con = connect()
    sql = "SELECT DISTINCT r.* FROM restaurants r"
    where, args = [], []
    if cuisine:
        sql += " JOIN tags t ON t.restaurant_id=r.id AND t.key='cuisine'"
        where.append("t.value LIKE ?")
        args.append(f"%{cuisine.lower()}%")
    if area:
        where.append("(r.street LIKE ? OR r.city LIKE ?)")
        args += [f"%{area}%", f"%{area}%"]
    if where:
        sql += " WHERE " + " AND ".join(where)
    rows = [dict(r) for r in con.execute(sql, args).fetchall()]
    con.close()
    if open_now:
        rows = [r for r in rows if is_open_now(r["id"])]
    return rows[:limit]


def by_tag(tag_key: str, limit: int = 5):
    """Restaurants carrying a given tag key (e.g. diet:vegetarian)."""
    con = connect()
    rows = [dict(r) for r in con.execute(
        "SELECT DISTINCT r.* FROM restaurants r JOIN tags t ON t.restaurant_id=r.id "
        "WHERE t.key=? AND t.value NOT IN ('no','none') LIMIT ?", (tag_key, limit))]
    con.close()
    return rows


def attribution() -> str:
    con = connect()
    row = con.execute("SELECT value FROM meta WHERE key='attribution'").fetchone()
    con.close()
    return row["value"] if row else "© OpenStreetMap contributors"
