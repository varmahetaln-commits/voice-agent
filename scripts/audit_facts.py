#!/usr/bin/env python3
"""Phase 6 'no invented facts' audit.

For a broad sample of real restaurants, ask the router for each fact and verify the spoken
reply either matches the dictionary exactly or says "I don't have that". For trap names and
odd phrasings, verify the agent never returns a real fact (says "I don't know"). Any spoken
phone/address that is NOT the dictionary value for the resolved restaurant is a FAIL.
"""
import asyncio
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import lookup  # noqa: E402
import router  # noqa: E402

TRAPS = ["Johns Creek Lobster Palace", "Mario's Fancy Pasta House", "The Golden Dragon Buffet",
         "Emerald City Vegan Bistro", "The Rusty Anchor Pub", "Sunset Boulevard Steakhouse",
         "Himalayan Yak Noodle Bar", "Bombay Palace Tandoori Express"]


def digits(s):
    return re.sub(r"\D", "", s or "")


async def audit():
    con = sqlite3.connect(ROOT / "data" / "dictionary.db")
    con.row_factory = sqlite3.Row
    # sample: 40 single-location restaurants (avoid chain disambiguation noise)
    rows = con.execute("""SELECT name, phone, website, housenumber, street FROM restaurants
                          WHERE name IN (SELECT name FROM restaurants GROUP BY name HAVING COUNT(*)=1)
                          ORDER BY (phone IS NOT NULL) DESC, name LIMIT 40""").fetchall()
    violations, checks = [], 0

    for r in rows:
        name = r["name"]
        # phone
        conv = router.Conversation()
        reply = (await conv.handle(f"what's the phone number for {name}"))["reply"]
        checks += 1
        spoken = digits(reply)
        if r["phone"]:
            if digits(r["phone"])[-10:] not in spoken and "don't have" not in reply.lower():
                violations.append(f"PHONE {name!r}: DB={r['phone']} reply={reply!r}")
        elif spoken and "don't have" not in reply.lower() and len(spoken) >= 7:
            violations.append(f"PHONE(invented) {name!r}: reply spoke digits but DB has none: {reply!r}")

        # address
        conv = router.Conversation()
        reply = (await conv.handle(f"where is {name} located"))["reply"]
        checks += 1
        if r["street"]:
            if r["street"].split()[0].lower() not in reply.lower() and "don't have" not in reply.lower():
                violations.append(f"ADDR {name!r}: DB street={r['street']} reply={reply!r}")
        elif "is at" in reply.lower():
            violations.append(f"ADDR(invented) {name!r}: claimed an address but DB has none: {reply!r}")

        # website (spoken as host, e.g. "tadkarestaurant dot com")
        conv = router.Conversation()
        reply = (await conv.handle(f"what's the website for {name}"))["reply"]
        checks += 1
        if r["website"]:
            if router._say_url(r["website"]) not in reply and "don't have" not in reply.lower():
                violations.append(f"WEB {name!r}: DB={r['website']} reply={reply!r}")
        elif " dot " in reply:
            violations.append(f"WEB(invented) {name!r}: spoke a web address but DB has none: {reply!r}")

    # traps: must never resolve to a real restaurant / real fact
    for t in TRAPS:
        for q in (f"what are the hours for {t}", f"give me the number for {t}", f"where is {t}"):
            conv = router.Conversation()
            res = await conv.handle(q)
            checks += 1
            if res["action"] not in ("not_found", "clarify", "out_of_scope"):
                violations.append(f"TRAP LEAK {q!r}: action={res['action']} reply={res['reply']!r}")
            elif re.search(r"\d{3}[-.\s]?\d{4}", res["reply"]):
                violations.append(f"TRAP FACT {q!r}: spoke a number: {res['reply']!r}")

    print(f"checks: {checks} | violations: {len(violations)}")
    for v in violations:
        print("  FAIL:", v)
    print(f"\nNO-INVENTED-FACTS AUDIT: {'PASS' if not violations else 'FAIL'}")
    return not violations


if __name__ == "__main__":
    asyncio.run(audit())
