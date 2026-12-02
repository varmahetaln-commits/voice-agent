#!/usr/bin/env python3
"""Build the Johns Creek restaurant dictionary (SQLite + FTS) from OSM Overpass data.

Reads data/raw/overpass_jc.json (see fetch_overpass.py) and writes data/dictionary.db.
Facts come only from OSM here; a missing field is recorded as confidence 'missing' so the
agent can say "I don't have that". Hand-verified corrections live in data/overrides.json
and win over OSM. OSM is ODbL -- attribution is stored in the `meta` table.

overrides.json (hand-edited):
  "node/123": {"phone": "...", "housenumber": "...", "street": "...", "opening_hours": "...",
               "name": "...", "aliases": ["..."], "note": "..."}
                                       field corrections (null removes a value); aliases are
                                       extra names callers may say ("Thai Square").
    Applied to the OSM tags BEFORE the record is built, so the spoken answer, the hours
    table, name/street search and the SMS text all use the corrected value.
  "node/123": {"closed": true, "note": "...", "replaced_by": "..."}  closed -> left out;
                                     the name is kept in table `closed` so callers hear it closed
  "_added": [{"name": ..., "cuisine": ..., "phone": ..., "website": ...,
              "housenumber": ..., "street": ..., "city": ..., "postcode": ...,
              "opening_hours": ..., "lat": ..., "lon": ..., "note": ...}]
    restaurants missing from OSM (source 'manual'); ids follow the OSM ones.
Closed records keep their id slot so other records' ids don't shift.

Tables: restaurants, hours, tags, aliases, dishes, overrides, field_confidence,
restaurants_fts (FTS5), meta.
"""
import json
import re
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw" / "overpass_jc.json"
DB = ROOT / "data" / "dictionary.db"
OVERRIDES = ROOT / "data" / "overrides.json"
ATTRIBUTION = "© OpenStreetMap contributors (ODbL)"

DAYS = {"Mo": 0, "Tu": 1, "We": 2, "Th": 3, "Fr": 4, "Sa": 5, "Su": 6}
DAY_ORDER = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]

# cuisine tokens we also treat as speakable "dishes"
DISH_WORDS = {"burger", "pizza", "sushi", "sandwich", "taco", "donut", "chicken",
              "noodle", "ramen", "bbq", "barbecue", "wings", "pancake", "bagel", "steak"}

SCHEMA = """
CREATE TABLE restaurants (
  id INTEGER PRIMARY KEY,
  osm_type TEXT, osm_id INTEGER,
  name TEXT NOT NULL,
  amenity TEXT,
  cuisine TEXT,
  phone TEXT,
  website TEXT,
  housenumber TEXT, street TEXT, city TEXT, postcode TEXT,
  lat REAL, lon REAL,
  opening_hours_raw TEXT,
  source TEXT DEFAULT 'osm',
  attribution TEXT
);
CREATE TABLE hours (             -- normalized, overnight spans split across days
  restaurant_id INTEGER, dow INTEGER, open_min INTEGER, close_min INTEGER
);
CREATE TABLE tags (restaurant_id INTEGER, key TEXT, value TEXT);
CREATE TABLE aliases (restaurant_id INTEGER, alias TEXT, kind TEXT);
CREATE TABLE dishes (restaurant_id INTEGER, dish TEXT);
CREATE TABLE overrides (restaurant_id INTEGER, field TEXT, value TEXT, note TEXT);
CREATE TABLE field_confidence (restaurant_id INTEGER, field TEXT, confidence TEXT, source TEXT);
CREATE TABLE meta (key TEXT, value TEXT);
CREATE TABLE closed (name TEXT, osm_key TEXT, note TEXT, replaced_by TEXT);
CREATE VIRTUAL TABLE restaurants_fts USING fts5(name, aliases, cuisine, content='');
CREATE INDEX idx_hours_r ON hours(restaurant_id);
CREATE INDEX idx_tags_r ON tags(restaurant_id);
CREATE INDEX idx_alias_r ON aliases(restaurant_id);
CREATE INDEX idx_fc_r ON field_confidence(restaurant_id);
"""


def norm_phone(raw: str) -> str | None:
    if not raw:
        return None
    digits = re.sub(r"[^\d+]", "", raw)
    d = re.sub(r"\D", "", digits)
    if len(d) == 10:
        return "+1" + d
    if len(d) == 11 and d.startswith("1"):
        return "+" + d
    return digits or None


def normalize_name(name: str) -> str:
    s = name.lower()
    s = s.replace("&", " and ").replace("'", "")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def gen_aliases(name: str) -> set[str]:
    out = set()
    base = normalize_name(name)
    out.add(base)
    out.add(base.replace(" ", ""))               # chickfila
    # drop trailing generic words to help partial matches
    generic = {"restaurant", "grill", "kitchen", "cafe", "bar", "and", "the",
               "co", "company", "house", "bistro", "diner"}
    toks = [t for t in base.split() if t not in generic]
    if toks and " ".join(toks) != base:
        out.add(" ".join(toks))
    return {a for a in out if a}


def parse_hours(spec: str):
    """Yield (dow, open_min, close_min) rows; overnight spans are split across days."""
    if not spec:
        return
    spec = spec.strip()
    if spec in ("24/7", "24/7; PH off", "Mo-Su 00:00-24:00"):
        for d in range(7):
            yield (d, 0, 1440)
        return
    for rule in spec.split(";"):
        rule = rule.strip()
        if not rule or "off" in rule.lower() or "closed" in rule.lower():
            continue
        m = re.match(r"^((?:[A-Za-z]{2}(?:-[A-Za-z]{2})?(?:,[A-Za-z]{2}(?:-[A-Za-z]{2})?)*)?)\s*(.*)$", rule)
        if not m:
            continue
        dayspec, timespec = m.group(1).strip(), m.group(2).strip()
        dows = expand_days(dayspec) if dayspec else list(range(7))
        for tr in re.findall(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})", timespec):
            oh, om, ch, cm = map(int, tr)
            o, c = oh * 60 + om, ch * 60 + cm
            if c == 0:
                c = 1440
            for d in dows:
                if c > o:
                    yield (d, o, c)
                else:  # overnight: split
                    yield (d, o, 1440)
                    yield ((d + 1) % 7, 0, c)


def expand_days(dayspec: str):
    result = set()
    for part in dayspec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-")
            if a in DAYS and b in DAYS:
                i, j = DAYS[a], DAYS[b]
                seq = list(range(i, 7)) + list(range(0, j + 1)) if j < i else list(range(i, j + 1))
                result.update(seq)
        elif part in DAYS:
            result.add(DAYS[part])
    return sorted(result)


def area_from(tags: dict) -> str | None:
    """Rough 'area' for area searches: the street, else the city."""
    return tags.get("addr:street") or tags.get("addr:city")


# overrides.json field -> OSM tag it corrects
_TAG_FIELDS = {"name": "name", "cuisine": "cuisine", "phone": "phone", "website": "website",
               "housenumber": "addr:housenumber", "street": "addr:street", "city": "addr:city",
               "postcode": "addr:postcode", "opening_hours": "opening_hours"}
# overrides.json field -> field_confidence field
_CONF_FIELD = {"opening_hours": "opening_hours"}


def main() -> None:
    data = json.loads(RAW.read_text())
    named = [e for e in data["elements"] if e.get("tags", {}).get("name")]
    overrides = json.loads(OVERRIDES.read_text()) if OVERRIDES.exists() else {}
    added = overrides.pop("_added", [])
    closed = {k for k, v in overrides.items() if isinstance(v, dict) and v.get("closed")}
    # Hand-added restaurants become pseudo-elements so they get the same hours/tags/aliases/FTS.
    for n, a in enumerate(added, 1):
        tags = {"name": a["name"]}
        for src, dst in (("cuisine", "cuisine"), ("phone", "phone"), ("website", "website"),
                         ("housenumber", "addr:housenumber"), ("street", "addr:street"),
                         ("city", "addr:city"), ("postcode", "addr:postcode"),
                         ("opening_hours", "opening_hours"), ("amenity", "amenity")):
            if a.get(src):
                tags[dst] = a[src]
        named.append({"type": "manual", "id": n, "lat": a.get("lat"), "lon": a.get("lon"),
                      "tags": tags})

    if DB.exists():
        DB.unlink()
    con = sqlite3.connect(DB)
    con.executescript(SCHEMA)
    cur = con.cursor()

    rid = 0
    n_closed = 0
    for e in named:
        t = e["tags"]
        rid += 1
        if f"{e['type']}/{e['id']}" in closed:
            n_closed += 1
            ov = overrides[f"{e['type']}/{e['id']}"]
            cur.execute("INSERT INTO closed(name,osm_key,note,replaced_by) VALUES(?,?,?,?)",
                        (t["name"], f"{e['type']}/{e['id']}", ov.get("note"), ov.get("replaced_by")))
            continue        # closed per overrides.json: not served (id slot kept)
        source = "manual" if e["type"] == "manual" else "osm"
        okey = f"{e['type']}/{e['id']}"
        fixes = {f: v for f, v in overrides.get(okey, {}).items() if f in _TAG_FIELDS}
        if fixes:
            t = dict(t)
            for f, v in fixes.items():
                tag = _TAG_FIELDS[f]
                if tag in ("phone", "website"):
                    t.pop(f"contact:{tag}", None)     # so the OSM fallback can't win
                if v is None:
                    t.pop(tag, None)
                else:
                    t[tag] = v
        lat = e.get("lat") or e.get("center", {}).get("lat")
        lon = e.get("lon") or e.get("center", {}).get("lon")
        phone = norm_phone(t.get("phone") or t.get("contact:phone"))
        website = t.get("website") or t.get("contact:website")
        cuisine = t.get("cuisine")
        oh_raw = t.get("opening_hours")
        cur.execute(
            """INSERT INTO restaurants(id,osm_type,osm_id,name,amenity,cuisine,phone,website,
               housenumber,street,city,postcode,lat,lon,opening_hours_raw,source,attribution)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (rid, e["type"], e["id"], t["name"], t.get("amenity"), cuisine, phone, website,
             t.get("addr:housenumber"), t.get("addr:street"), t.get("addr:city"),
             t.get("addr:postcode"), lat, lon, oh_raw, source,
             ATTRIBUTION if source == "osm" else "manual entry (overrides.json)"),
        )

        # hours
        for (dow, o, c) in parse_hours(oh_raw or ""):
            cur.execute("INSERT INTO hours(restaurant_id,dow,open_min,close_min) VALUES(?,?,?,?)",
                        (rid, dow, o, c))

        # cuisine -> tags + dishes
        ctoks = []
        if cuisine:
            for tok in re.split(r"[;,]", cuisine):
                tok = tok.strip().lower()
                if tok:
                    ctoks.append(tok)
                    cur.execute("INSERT INTO tags(restaurant_id,key,value) VALUES(?,?,?)",
                                (rid, "cuisine", tok))
                    if tok in DISH_WORDS:
                        cur.execute("INSERT INTO dishes(restaurant_id,dish) VALUES(?,?)", (rid, tok))
        # dietary + other useful tags
        for k in ("diet:vegetarian", "diet:vegan", "diet:halal", "diet:gluten_free",
                  "takeaway", "delivery", "outdoor_seating"):
            if t.get(k):
                cur.execute("INSERT INTO tags(restaurant_id,key,value) VALUES(?,?,?)", (rid, k, t[k]))

        # aliases
        als = gen_aliases(t["name"])
        for a in als:
            cur.execute("INSERT INTO aliases(restaurant_id,alias,kind) VALUES(?,?,?)", (rid, a, "auto"))
        for extra in overrides.get(okey, {}).get("aliases", []):   # hand-added spoken names
            for a in gen_aliases(extra) - als:
                als.add(a)
                cur.execute("INSERT INTO aliases(restaurant_id,alias,kind) VALUES(?,?,?)", (rid, a, "manual"))

        # field confidence
        fields = {
            "phone": phone, "opening_hours": oh_raw, "cuisine": cuisine, "website": website,
            "address": t.get("addr:street"),
        }
        for f, v in fields.items():
            cur.execute("INSERT INTO field_confidence(restaurant_id,field,confidence,source) VALUES(?,?,?,?)",
                        (rid, f, source if v else "missing", source if v else None))

        # record each correction (already applied to the tags above)
        for f, val in fixes.items():
            if f in ("housenumber", "street", "city", "postcode"):
                continue                          # recorded once as 'address' below
            cur.execute("INSERT INTO overrides(restaurant_id,field,value,note) VALUES(?,?,?,?)",
                        (rid, f, val, overrides[okey].get("note", "verified")))
            cur.execute("UPDATE field_confidence SET confidence='verified',source='manual' "
                        "WHERE restaurant_id=? AND field=?", (rid, _CONF_FIELD.get(f, f)))
        if any(f in fixes for f in ("housenumber", "street")):
            addr = " ".join(x for x in (t.get("addr:housenumber"), t.get("addr:street")) if x) or None
            cur.execute("INSERT INTO overrides(restaurant_id,field,value,note) VALUES(?,?,?,?)",
                        (rid, "address", addr, overrides[okey].get("note", "verified")))
            cur.execute("UPDATE field_confidence SET confidence='verified',source='manual' "
                        "WHERE restaurant_id=? AND field='address'", (rid,))

        # FTS row
        cur.execute("INSERT INTO restaurants_fts(rowid,name,aliases,cuisine) VALUES(?,?,?,?)",
                    (rid, t["name"], " ".join(als), cuisine or ""))

    cur.execute("INSERT INTO meta(key,value) VALUES('attribution',?)", (ATTRIBUTION,))
    cur.execute("INSERT INTO meta(key,value) VALUES('source',?)", ("OpenStreetMap via Overpass",))
    cur.execute("INSERT INTO meta(key,value) VALUES('bbox',?)", ("33.98,-84.27,34.10,-84.13",))
    con.commit()

    n = cur.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0]
    nh = cur.execute("SELECT COUNT(DISTINCT restaurant_id) FROM hours").fetchone()[0]
    print(f"Built {DB} with {n} restaurants ({len(added)} hand-added, {n_closed} closed left out), "
          f"{nh} with parsed hours")
    con.close()


if __name__ == "__main__":
    main()
