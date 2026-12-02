#!/usr/bin/env python3
"""Fetch Johns Creek (+ buffer) food POIs from OpenStreetMap via Overpass.

Tries several Overpass mirrors with retries (the main endpoint is often busy) and
saves the raw JSON to data/raw/overpass_jc.json. OSM data is ODbL; attribution is kept
in the built database and spoken/credited where required.
"""
import json
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "raw" / "overpass_jc.json"
OUT.parent.mkdir(parents=True, exist_ok=True)

# Johns Creek, GA bbox + buffer (catches neighboring Alpharetta/Duluth/Suwanee edges).
BBOX = "33.98,-84.27,34.10,-84.13"
QUERY = f"""[out:json][timeout:90];
(
  node["amenity"~"^(restaurant|fast_food|cafe)$"]({BBOX});
  way["amenity"~"^(restaurant|fast_food|cafe)$"]({BBOX});
);
out center tags;"""

ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
HEADERS = {"User-Agent": "JohnsCreekVoiceAgent/0.1 (+https://github.com/varmahetaln-commits/voice-agent)"}


def fetch() -> dict:
    for attempt in range(2):
        for url in ENDPOINTS:
            try:
                r = requests.post(url, data={"data": QUERY}, headers=HEADERS, timeout=120)
                if r.status_code == 200 and r.text.lstrip().startswith("{"):
                    print(f"  ok from {url} ({len(r.content)} bytes)")
                    return r.json()
                print(f"  {url} -> HTTP {r.status_code}")
            except Exception as e:
                print(f"  {url} -> {type(e).__name__}: {e}")
            time.sleep(2)
        print(f"  all endpoints failed (attempt {attempt + 1}); backing off")
        time.sleep(10)
    sys.exit("Could not fetch Overpass data from any mirror.")


def main() -> None:
    print("Fetching OSM food POIs for Johns Creek + buffer...")
    data = fetch()
    OUT.write_text(json.dumps(data))
    named = [e for e in data["elements"] if e.get("tags", {}).get("name")]
    print(f"Saved {OUT} | {len(data['elements'])} elements, {len(named)} named")


if __name__ == "__main__":
    main()
