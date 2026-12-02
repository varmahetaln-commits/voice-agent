"""Router: the LLM understands the caller, code owns the facts and the actions.

Each turn, ONE LLM call classifies the caller's line (search, fact, pick, more, sms, ratings,
human, out_of_scope, clarify) and extracts slots. The context it sees describes the
conversation state WITHOUT restaurant names, so it has nothing to copy into `restaurant`;
any name it returns must actually appear in what the caller said. Code then executes against
the SQLite dictionary: facts are templated from the DB (never free text from the model), an
unknown restaurant gets "I couldn't find", SMS is sent only after an explicit yes, and if the
model is unavailable the caller hears a short apology.
"""
import json
import os
import re
from zoneinfo import ZoneInfo

import aiohttp
from rapidfuzz import fuzz

import lookup

CFG = json.loads((lookup.ROOT / "config" / "config.json").read_text())
OLLAMA_URL = CFG["ollama_url"]
LLM_MODEL = os.environ.get("LLM_MODEL") or CFG["llm_models"][0]  # env override for benchmarks
TZ = ZoneInfo("America/New_York")

# Phase 6: the LLM classifies the turn AND extracts slots, from a context that contains NO
# restaurant names. Earlier versions put "[discussing Biryani House; last list: ...]" next to
# the caller's words, and the model copied that name into `restaurant` on turns like "yes" or
# "how is it rated" -- a hallucination caused by context building. Now the context only
# describes the conversation state ("assistant just read out a list of 3 ..."), the caller's
# line is clearly marked, and the prompt + examples teach the model to take a name only from
# that line. Code keeps the guarantees (facts from SQLite, unknown name -> "I couldn't find",
# SMS only after confirmation) and maps ordinals/follow-ups to the right record itself.
UNDERSTAND_SYSTEM = (
    "You read one line from a caller to a restaurant phone assistant in Johns Creek, GA, and "
    "output compact JSON only. Always include intent, restaurant, field and ordinal (use null "
    "when empty); include cuisine and area only when they have a value.\n"
    "intent is one of:\n"
    "  search: looking for places by food type or area\n"
    "  fact: asking about one restaurant (hours, phone, address, open now, or general details)\n"
    "  pick: pointing at an item in the list the assistant just read out using ONLY position "
    "words (the first one, the third one, the last one). If the caller says a restaurant "
    "name, it is fact, not pick, even right after a list.\n"
    "  more: wants more results from that list ('any more', 'other options', 'I need more restaurants', or 'yes' right "
    "after the assistant asked if they want more options)\n"
    "  sms: wants details sent to their phone by text ('text it to me', 'send me that')\n"
    "  ratings: asks how good or highly rated a restaurant is, its reviews or stars, which one "
    "is best or most popular, its prices, its menu, or whether it serves a specific dish -- "
    "still ratings when a restaurant is named (put the name in restaurant)\n"
    "  human: explicitly asks for a real person, a human, an agent, an operator or a manager\n"
    "  thanks: only thanks the assistant ('thank you', 'thanks so much') and does not say "
    "they are done; if they also ask something, use that intent instead\n"
    "  goodbye: says they are done or ends the call ('no thanks', 'that's all', 'nothing else', "
    "'bye'), especially 'no' right after the assistant asked if they need anything else\n"
    "  repeat: ONLY when the caller explicitly asks to hear the assistant's last answer again "
    "('can you repeat that', 'say that again'); a request for help with anything, even garbled, "
    "is never repeat\n"
    "  out_of_scope: not about restaurants at all (weather, hotels, movies, traffic)\n"
    "  clarify: about food but too vague to act on ('what do you recommend', 'I'm hungry'), "
    "or a garbled line with no restaurant name in it. Any word that could be a restaurant "
    "name, even an unusual or misspelled one ('Zorvo', 'Kaltana'), goes in restaurant and the "
    "intent is fact.\n"
    "restaurant: a name ONLY if the caller says it in the 'Caller now' line. Never fill it from "
    "the State line; for follow-ups like 'their phone' or 'is it open', leave it out. Names can "
    "contain food words (Taco Bell, Pizza Hut, Dutch Bros Coffee): if the caller names a "
    "specific restaurant, intent is fact, not search.\n"
    "cuisine: a food type if said, else null. area: a street or neighborhood the caller "
    "wants to search IN ('near Medlock Bridge', 'on State Bridge Road'), else null. "
    "'Where is X' or 'where is X located' asks for the address of restaurant X: put X in "
    "restaurant, intent fact, field address, never in area.\n"
    "field: what they want to know: hours (opening or closing times), open_now (is it open "
    "right now), phone (phone number), address (where it is, its location), website (its "
    "website or web address), menu (its menu, dishes, "
    "food items or prices), details (general "
    "info), else null.\n"
    "ordinal: for pick, the list position (1-based; last = -1), else null."
)

_NONE = "No prior context."
_LIST3_MORE = ("The assistant just read out a numbered list of 3 restaurants and asked if the "
               "caller wants more options.")
_ONE = "The assistant just answered a question about one specific restaurant."
_ASKED_ELSE = "The assistant just asked if the caller needs anything else."


def _ex(intent, restaurant=None, cuisine=None, area=None, field=None, ordinal=None):
    # Compact: output tokens are the main latency cost (~38 ms each), so cuisine/area are left
    # out when empty. intent/restaurant/field/ordinal always appear -- when those were optional
    # too, the 3B model started dropping field and ordinal it actually needed.
    d = {"intent": intent, "restaurant": restaurant}
    if cuisine:
        d["cuisine"] = cuisine
    if area:
        d["area"] = area
    d["field"], d["ordinal"] = field, ordinal
    return json.dumps(d, separators=(",", ":"))


_FEWSHOT = [
    (f"State: {_NONE}\nCaller now: any good thai places?", _ex("search", cuisine="thai")),
    (f"State: {_NONE}\nCaller now: where is Five Guys?",
     _ex("fact", restaurant="Five Guys", field="address")),
    (f"State: {_NONE}\nCaller now: is Taco Bell open right now?",
     _ex("fact", restaurant="Taco Bell", field="open_now")),
    (f"State: {_NONE}\nCaller now: what are the hours for Johns Creek Lobster Palace?",
     _ex("fact", restaurant="Johns Creek Lobster Palace", field="hours")),
    (f"State: {_ONE}\nCaller now: and what's their phone number?", _ex("fact", field="phone")),
    (f"State: {_ONE}\nCaller now: do you have their website?", _ex("fact", field="website")),
    (f"State: {_LIST3_MORE}\nCaller now: where is the third one?",
     _ex("pick", field="address", ordinal=3)),
    (f"State: {_LIST3_MORE}\nCaller now: Tadka.", _ex("fact", restaurant="Tadka", field="details")),
    (f"State: {_LIST3_MORE}\nCaller now: yes please", _ex("more")),
    (f"State: {_LIST3_MORE}\nCaller now: which one is highly rated?", _ex("ratings")),
    (f"State: {_NONE}\nCaller now: can I see the menu for Taco Bell?",
     _ex("ratings", restaurant="Taco Bell", field="menu")),
    (f"State: {_NONE}\nCaller now: does Taco Bell serve burritos?",
     _ex("ratings", restaurant="Taco Bell", field="menu")),
    (f"State: {_ONE}\nCaller now: can you text me that?", _ex("sms")),
    (f"State: {_NONE}\nCaller now: what's the weather like?", _ex("out_of_scope")),
    (f"State: {_ONE}\nCaller now: repeat that please", _ex("repeat")),
    (f"State: {_NONE}\nCaller now: can I talk to a person?", _ex("human")),
    (f"State: {_ONE}\nCaller now: thank you", _ex("thanks")),
    (f"State: {_LIST3_MORE}\nCaller now: no thanks, that's all", _ex("goodbye")),
    (f"State: {_ASKED_ELSE}\nCaller now: no, thanks.", _ex("goodbye")),
    (f"State: {_ONE}\nCaller now: thanks, and what's their address?", _ex("fact", field="address")),
    (f"State: {_NONE}\nCaller now: I'm hungry, what's good?", _ex("clarify")),
]

_INTENTS = {"search", "fact", "pick", "more", "sms", "ratings", "human", "out_of_scope",
            "clarify", "thanks", "goodbye", "repeat"}
_FIELDS = {"hours", "open_now", "phone", "address", "website", "details", "menu"}

AFFIRM = re.compile(r"\b(yes|yeah|yep|sure|ok|okay|please|go ahead|do it|sounds good|correct)\b", re.I)
DENY = re.compile(r"\b(no|nope|nah|don'?t|do not|cancel|never ?mind)\b", re.I)
# Not-understood handling: never say the same unhelpful thing twice in a row.
_FAIL = {"out_of_scope", "clarify"}
_NO_REWRITE = {"thanks", "goodbye", "repeat", "sms_confirm", "sms_need_number", "sms_sent",
               "sms_failed", "sms_declined", "confirm_name", "llm_unavailable", "noop"}
_REPHRASE = "Sorry, I don't understand the question. Could you ask it a different way?"
_REPHRASE_TAIL = "If you meant something else, could you ask it a different way?"
_GUIDE = ("You can ask me about restaurants in Johns Creek: their hours, address, phone number "
          "or website, or a type of food like Thai or pizza.")
_ASKED_REPHRASE = ("The assistant did not understand the caller's last line and asked them to "
                   "say it a different way.")
_FIRST_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")

_DEFAULT_AREA = re.compile(r"^\s*(johns?\s*creek(,?\s*(ga|georgia))?|georgia|ga|near\s*me|"
                           r"nearby|around\s*here|here|close\s*by)\s*$", re.I)


# Cuisine words spoken capitalized ("a Thai place", not "a thai place").
_NATIONAL = {"american", "arab", "asian", "chinese", "greek", "indian", "italian", "japanese",
             "korean", "lebanese", "mediterranean", "mexican", "thai", "vietnamese", "tex-mex"}


def _clean_area(area):
    return None if not area or _DEFAULT_AREA.match(area) else area


def _grounded(name: str, text: str) -> bool:
    """Anti-hallucination check: the restaurant the model returned must actually have been
    said this turn. At least half of the name's words must match a word the caller used
    (fuzzily, so "zaxbees" still grounds "Zaxby's"); a name the caller never said is dropped."""
    name_words = lookup._normalize(name).split()
    words = [w for w in name_words if len(w) >= 3] or name_words
    said = lookup._normalize(text).split()
    if not words or not said:
        return False
    hits = sum(1 for w in words if any(fuzz.ratio(w, s) >= 75 for s in said))
    return hits / len(words) >= 0.5


async def understand(text: str, state: str):
    """One LLM call -> {intent, restaurant, cuisine, area, field, ordinal}, or None if the
    model is unavailable (the caller then falls back to keyword routing)."""
    msgs = [{"role": "system", "content": UNDERSTAND_SYSTEM}]
    for ex_u, ex_a in _FEWSHOT:                       # stable prefix first
        msgs.append({"role": "user", "content": ex_u})
        msgs.append({"role": "assistant", "content": ex_a})
    msgs.append({"role": "user", "content": f"State: {state}\nCaller now: {text}"})
    body = {
        "model": LLM_MODEL, "stream": False, "format": "json", "keep_alive": "30m",
        "options": {"num_ctx": CFG["num_ctx"], "temperature": 0},
        "messages": msgs,
    }
    # Bounded so a slow/hung/down Ollama can't freeze a turn.
    try:
        timeout = aiohttp.ClientTimeout(total=8)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.post(f"{OLLAMA_URL}/api/chat", json=body) as r:
                data = await r.json()
        out = json.loads(data["message"]["content"])
    except Exception:
        return None

    def clean(v):
        if v is None:
            return None
        s = str(v).strip()
        return None if s.lower() in ("", "null", "none", "n/a") else s

    ordinal = out.get("ordinal")
    try:
        ordinal = int(ordinal) if ordinal not in (None, "null", "", "none") else None
    except (TypeError, ValueError):
        ordinal = None
    intent = (clean(out.get("intent")) or "clarify").lower()
    field = (clean(out.get("field")) or "").lower() or None
    return {
        "intent": intent if intent in _INTENTS else "clarify",
        "restaurant": clean(out.get("restaurant")),
        "cuisine": clean(out.get("cuisine")),
        "area": clean(out.get("area")),
        "field": field if field in _FIELDS else None,
        "ordinal": ordinal,
    }


def _fmt_time(minutes: int) -> str:
    minutes %= 1440
    h, m = divmod(minutes, 60)
    ampm = "AM" if h < 12 else "PM"
    h12 = h % 12 or 12
    return f"{h12}:{m:02d} {ampm}" if m else f"{h12} {ampm}"


def _fmt_phone(p: str) -> str:
    d = re.sub(r"\D", "", p)
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return f"{d[0:3]}-{d[3:6]}-{d[6:]}" if len(d) == 10 else p


def _say_url(url: str) -> str:
    """Speakable web address: host only, no scheme/www/path ("tadkarestaurant dot com")."""
    host = re.sub(r"^[a-z]+://", "", url.strip(), flags=re.I).split("/")[0].split("?")[0]
    host = re.sub(r"^www\.", "", host, flags=re.I).lower()
    return host.replace(".", " dot ")


class Conversation:
    """Per-call dialogue state. The LLM understands; this object remembers and executes."""

    def __init__(self, caller_number=None, sms_sender=None):
        self.caller_number = caller_number
        self.sms_sender = sms_sender
        self.last_rid = None
        self.last_name = None
        self.last_list = None
        self.list_shown = 0
        self.last_cuisine = None
        self.pending = None           # {"kind":"sms","rid":..} or {"kind":"confirm_name",...}
        self.mentioned = {}           # id -> row of every restaurant named to the caller this call
        self.candidates = None        # chain disambiguation
        self.pending_intent = None
        self.last_action = None       # what the assistant did last turn (drives the State line)
        self.degraded_turns = 0       # turns where the LLM was unavailable (caller got an apology)
        self.fails = 0                # consecutive off-topic / not-understood turns
        self.repeats = 0              # consecutive turns whose answer was identical to the last
        self.last_answer = None       # last non-failure reply as built (before any rewrite)
        self.last_spoken = None       # what the caller actually heard last
        self.history = []

    # ---- main entry ----------------------------------------------------------
    async def handle(self, text: str) -> dict:
        text = (text or "").strip()
        if not text:
            return self._r("Sorry, I didn't catch that.", "noop", record=False)

        # 1) pending SMS confirmation is resolved in code (never trust the model to send)
        if self.pending and self.pending["kind"] == "sms":
            if AFFIRM.search(text) and not DENY.search(text):
                return self._log(text, await self._do_sms())
            if DENY.search(text):
                self.pending = None
                return self._log(text, self._r("Okay, I won't send it. Anything else?", "sms_declined"))

        # 1b) pending "Did you mean X?" (a name we only matched by sound) -- resolved in code
        if self.pending and self.pending["kind"] == "confirm_name":
            p, self.pending = self.pending, None
            if AFFIRM.search(text) and not DENY.search(text):
                return self._log(text, self._use_matches(lookup.find_all_by_name(p["name"]),
                                                         p["intent"], p["field"]))
            if DENY.search(text):
                return self._log(text, self._r("Okay. Which restaurant did you mean?", "clarify"))
            # anything else: drop the question and treat it as a new request

        # 2) pending chain disambiguation ("the one on State Bridge")
        if self.candidates:
            picked = self._pick_by_area(self.candidates, text)
            if picked:
                kind, self.candidates, self.pending_intent = self.pending_intent, None, None
                self._set_last(picked)
                res = self._offer_sms(picked["id"]) if kind == "sms" \
                    else self._answer_for(kind or "details", picked)
                return self._log(text, res)
            self.candidates = self.pending_intent = None

        plan = await understand(text, self._context())
        if plan is None:
            self.degraded_turns += 1
        return self._log(text, self._execute(plan, text))

    # ---- plan execution ------------------------------------------------------
    def _execute(self, plan, text: str) -> dict:
        """Act on the model's classified turn. Facts always come from the dictionary."""
        if plan is None:                      # model unavailable or timed out
            return self._r("Sorry, I'm having trouble right now. Please try again in a moment.",
                           "llm_unavailable")
        intent = plan["intent"]
        field = plan["field"] or "details"
        name = plan["restaurant"]
        if name and not _grounded(name, text):
            name = None                       # model echoed a name the caller didn't say
        if name and self.last_rid is not None and self._is_context_restaurant(name):
            name = None                       # same place we're already on -> keep that location
        clarify = self._r("Happy to help. What kind of food are you after, or which area?", "clarify")

        if intent == "thanks":
            return self._r("You're welcome! Anything else I can help with?", "thanks")
        if intent == "repeat" and self.last_spoken:   # exactly what was heard last; state unchanged
            return self._r(self.last_spoken, "repeat", record=False)
        if intent == "repeat":    # nothing said yet -> the line wasn't understood
            intent = "clarify"
        if intent == "goodbye":   # caller hangs up; no auto-hangup
            return self._r("You're welcome. Have a great day, goodbye!", "goodbye")
        if intent == "human":
            return self._r("I can't transfer you to a person, but I can give you hours, the "
                           "phone number or address, or text you the details.", "human_declined")
        if intent == "out_of_scope":
            return self._r("Sorry, I can only help with restaurants in Johns Creek.", "out_of_scope")
        # No rating/review/price/menu data in OSM -> say so. A "menu" field the model extracted
        # wins over its label ("does Tadka serve butter chicken?" can come back as fact).
        if intent == "ratings" or plan["field"] == "menu":
            row = None
            if name:              # name it only if the caller named it and it truly resolves
                matches, how = lookup.resolve_name(name, list(self.mentioned.values()))
                if how in ("exact", "context", "fuzzy") and len({m["name"] for m in matches}) == 1:
                    row = matches[0]
                    self._set_last(row)
            if row:
                return self._r(f"I don't have menus or ratings for {row['name']}. I can give you "
                               "its hours, address, or phone number.", "unsupported")
            return self._r("I don't have menus or ratings. I can give you hours, the address, "
                           "or the phone number.", "unsupported")
        # A list position the model extracted wins over its intent label ("phone number for
        # the second one" can come back as intent=fact with ordinal=2).
        o = plan["ordinal"]
        if o is not None and self.last_list and not name and self._valid_ordinal(o):
            return self._pick_from_list(o, field)
        # A restaurant the caller actually named (grounded above) means a question about that
        # place, whatever label the model chose ("where is Taco Bell" can come back as search;
        # a bare "Lonyu." right after a list can come back as pick).
        if name and intent in ("search", "clarify", "pick"):
            intent = "fact"
        if intent == "more":
            return self._more_results() if self.last_list else clarify
        if intent == "pick":
            return self._r("Which one do you mean?", "clarify")
        if intent == "search":
            if name and not plan["cuisine"]:
                return self._do_find({"restaurant": name})
            if plan["cuisine"] or _clean_area(plan["area"]):
                return self._do_find({"cuisine": plan["cuisine"], "area": plan["area"],
                                      "open_now": plan["field"] == "open_now"})
            return clarify
        if intent in ("fact", "sms"):
            if name:
                matches, how = lookup.resolve_name(name, list(self.mentioned.values()))
                if not matches:   # named a place we don't have -> never invent
                    gone = lookup.find_closed(name)
                    if gone:
                        return self._closed_reply(gone)
                    return self._r(f"I couldn't find a restaurant called {name}.", "not_found")
                if how == "sound":   # only sounds like it -> ask before using it
                    return self._confirm_name(matches[0], intent, field)
                area = _clean_area(plan["area"])
                if area:
                    loc = self._pick_by_area(matches, area)
                    if loc:
                        matches = [loc]
                return self._use_matches(matches, intent, field)
            elif self.last_rid is not None:   # follow-up about the current restaurant
                rid = self.last_rid
            elif plan["cuisine"]:
                return self._do_find({"cuisine": plan["cuisine"], "area": plan["area"]})
            else:
                return self._r("Which restaurant do you mean?", "clarify")
            return self._offer_sms(rid) if intent == "sms" else self._answer_for(field, rid)
        return clarify

    # ---- answers (facts templated from the DB) -------------------------------
    def _answer_for(self, field: str, rid_or_row) -> dict:
        rid = rid_or_row["id"] if isinstance(rid_or_row, dict) else rid_or_row
        name = lookup.get(rid)["name"]
        if field == "phone":
            p = lookup.get_field(rid, "phone")
            return self._r(f"The number for {name} is {_fmt_phone(p)}." if p
                           else f"I don't have a phone number for {name}.", "phone")
        if field == "address":
            a = lookup.get_field(rid, "address")
            return self._r(f"{name} is at {a}." if a else f"I don't have an address for {name}.", "address")
        if field == "website":
            w = lookup.get_field(rid, "website")
            return self._r(f"The website for {name} is {_say_url(w)}." if w
                           else f"I don't have a website for {name}.", "website")
        if field == "hours":
            return self._r(self._hours_text(rid, name), "hours")
        if field == "open_now":
            return self._r(self._open_text(rid, name), "open_now")
        return self._r(self._details_text(rid, name), "details")

    def _details_text(self, rid, name) -> str:
        """Spoken summary from the dictionary only: kind of place, where, and what's missing."""
        r = lookup.get(rid)
        kinds = [w.replace("_", " ").removesuffix(" shop") for w in (r["cuisine"] or "").split(";")]
        kinds = [k.title() if k in _NATIONAL else k for k in kinds if k and k != "shop"][:2]
        kind = " and ".join(kinds)
        if kind:
            article = "an" if kind[0].lower() in "aeiou" else "a"
            first = f"{name} is {article} {kind} place"
        else:
            first = f"{name} is a restaurant"
        addr = lookup.get_field(rid, "address")
        if addr:
            first += f" {'at' if addr[0].isdigit() else 'on'} {addr}"
        missing = [label for label, have in (("address", addr),
                                             ("phone number", lookup.get_field(rid, "phone")),
                                             ("hours", lookup.has_hours(rid))) if not have]
        if not missing:
            return first + "."
        gap = missing[0] if len(missing) == 1 else \
            ", ".join(missing[:-1]) + ("," if len(missing) > 2 else "") + f" or {missing[-1]}"
        return f"{first}. I don't have its {gap}."

    def _hours_text(self, rid, name):
        if not lookup.has_hours(rid):
            return f"I don't have the hours for {name}."
        today = lookup.hours_today(rid)
        if not today:
            return f"{name} appears to be closed today."
        spans = ", ".join(f"{_fmt_time(o)} to {_fmt_time(c)}" for o, c in today)
        return f"Today, {name} is open {spans}."

    def _open_text(self, rid, name):
        st = lookup.is_open_now(rid)
        if st is None:
            return f"I don't have the hours for {name}."
        if st:
            closing = max((c for _, c in lookup.hours_today(rid)), default=None)
            return f"Yes, {name} is open right now" + (f", until {_fmt_time(closing)}." if closing else ".")
        return f"No, {name} is closed right now."

    # ---- search / list -------------------------------------------------------
    def _do_find(self, plan: dict) -> dict:
        cuisine, area = plan.get("cuisine"), _clean_area(plan.get("area"))
        if plan.get("restaurant") and not cuisine:
            matches, how = lookup.resolve_name(plan["restaurant"], list(self.mentioned.values()))
            if how == "sound":
                return self._confirm_name(matches[0], "fact", "details")
            if matches:
                return self._use_matches(matches, "fact", "details")
        self.last_cuisine = cuisine
        if not cuisine and not area:
            return self._r("What kind of food are you after, or which area?", "clarify")
        open_now = plan.get("open_now") or None
        res = lookup.search(cuisine=cuisine, area=area, open_now=open_now, limit=8)
        if not res:
            if open_now and lookup.search(cuisine=cuisine, area=area, limit=1):
                return self._r(f"I don't see any {cuisine or 'matching'} places open right now.", "find_empty")
            if cuisine:
                named = lookup.find_by_name(cuisine)
                if named:
                    self._set_last(named)
                    return self._answer_for("details", named)
            where = f" near {area}" if area else ""
            return self._r(f"I couldn't find any {cuisine or 'matching'} places{where}.", "find_empty")
        self.last_list, self.list_shown = res, 0
        if len(res) == 1:
            self._set_last(res[0])
        return self._read_batch(first=True)

    def _read_batch(self, first: bool) -> dict:
        batch = self.last_list[self.list_shown:self.list_shown + 3]
        self.list_shown += len(batch)
        for r in batch:
            self.mentioned[r["id"]] = r
        names = [r["name"] for r in batch]
        listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + f", and {names[-1]}"
        more = self.list_shown < len(self.last_list)
        lead = "I found" if first else "There's also"
        return self._r(f"{lead} {listed}." + (" Want more options?" if more else ""),
                       "find" if first else "more")

    def _more_results(self) -> dict:
        if not self.last_list:
            return self._r("What are you looking for?", "clarify")
        if self.list_shown >= len(self.last_list):
            where = f" for {self.last_cuisine}" if self.last_cuisine else ""
            return self._r(f"That's all I have{where}.", "no_more")
        return self._read_batch(first=False)

    def _valid_ordinal(self, ordinal) -> bool:
        idx = ordinal - 1 if ordinal > 0 else ordinal
        return -len(self.last_list) <= idx < len(self.last_list)

    def _pick_from_list(self, ordinal, field) -> dict:
        if not self.last_list or ordinal is None:
            return self._r("Which one do you mean?", "clarify")
        idx = ordinal - 1 if ordinal > 0 else ordinal   # 1-based, -1 = last
        if not (-len(self.last_list) <= idx < len(self.last_list)):
            return self._r("I only had a few of those — which one?", "clarify")
        row = self.last_list[idx]
        self._set_last(row)
        return self._answer_for(field, row)

    # ---- disambiguation + SMS ------------------------------------------------
    def _disambiguate(self, matches, kind) -> dict:
        self.candidates, self.pending_intent = matches, kind
        streets = [m["street"] for m in matches if m["street"]][:3]
        opts = " or ".join(streets) if streets else "a few locations"
        return self._r(f"There are a few of those. Which one — on {opts}?", "disambiguate")

    def _use_matches(self, matches, intent, field) -> dict:
        """Answer (or offer SMS) for resolved restaurant rows; several branches -> ask which."""
        if not matches:
            return self._r("Which restaurant do you mean?", "clarify")
        if len(matches) > 1:
            return self._disambiguate(matches, "sms" if intent == "sms" else field)
        self._set_last(matches[0])
        rid = matches[0]["id"]
        return self._offer_sms(rid) if intent == "sms" else self._answer_for(field, rid)

    def _closed_reply(self, gone: dict) -> dict:
        """A restaurant marked closed in overrides.json. If something replaced it (and it is in
        the dictionary), say so and make it the current restaurant for follow-ups."""
        reply = f"{gone['name']} has closed."
        if gone.get("replaced_by"):
            new = lookup.find_all_by_name(gone["replaced_by"])
            if new:
                self._set_last(new[0])
                reply += f" {new[0]['name']} is now at that address."
        return self._r(reply, "closed")

    def _confirm_name(self, row, intent, field) -> dict:
        self.pending = {"kind": "confirm_name", "name": row["name"], "intent": intent,
                        "field": field}
        return self._r(f"Did you mean {row['name']}?", "confirm_name")

    def _offer_sms(self, rid) -> dict:
        self.pending = {"kind": "sms", "rid": rid}
        name = lookup.get(rid)["name"]
        if not self.caller_number:
            return self._r(f"What number should I text the details for {name} to?", "sms_need_number")
        return self._r(f"I can text you the details for {name}. Should I send it now?", "sms_confirm")

    async def _do_sms(self) -> dict:
        rid = self.pending["rid"]
        self.pending = None
        r = lookup.get(rid)
        ok = False
        if self.sms_sender and self.caller_number:
            ok = await self.sms_sender(self.caller_number, self._sms_body(r))
        return self._r("Sent! Anything else?" if ok else "I wasn't able to send the text, sorry.",
                       "sms_sent" if ok else "sms_failed")

    def _sms_body(self, r) -> str:
        parts = [r["name"]]
        addr = lookup.get_field(r["id"], "address")
        if addr:
            parts.append(addr)
        if r["phone"]:
            parts.append(_fmt_phone(r["phone"]))
        parts.append(lookup.attribution())
        return " | ".join(parts)

    # ---- helpers -------------------------------------------------------------
    def _context(self) -> str:
        """Describe the conversation state WITHOUT restaurant names, so there is nothing for
        the model to copy into `restaurant`. Code resolves follow-ups and ordinals itself."""
        a, parts = self.last_action, []
        if a in ("find", "more") and self.last_list:
            s = f"The assistant just read out a numbered list of {self.list_shown} restaurants"
            if self.list_shown < len(self.last_list):
                s += " and asked if the caller wants more options"
            parts.append(s + ".")
        elif a in ("hours", "phone", "address", "website", "open_now", "details", "closed") and self.last_rid:
            parts.append(_ONE)
        elif a in ("thanks", "sms_sent", "sms_declined"):
            parts.append(_ASKED_ELSE)
        elif a == "rephrase":
            parts.append(_ASKED_REPHRASE)
        if self.last_list and a not in ("find", "more"):
            parts.append(f"An earlier numbered list of {self.list_shown} restaurants is available.")
        return " ".join(parts) or _NONE

    def _is_context_restaurant(self, name: str) -> bool:
        if not self.last_name:
            return False
        a, b = lookup._normalize(name), lookup._normalize(self.last_name)
        return a in b or b in a

    @staticmethod
    def _pick_by_area(matches, text):
        t = text.lower()
        for m in matches:
            street = (m["street"] or "").lower()
            if street and any(w in t for w in street.split() if len(w) > 3):
                return m
        return None

    def _set_last(self, row):
        self.last_rid, self.last_name = row["id"], row["name"]
        self.mentioned[row["id"]] = row

    def _r(self, reply, action, record=True):
        return {"reply": reply, "action": action, "_record": record}

    def _avoid_repeat(self, result: dict) -> dict:
        """Never give the caller the same unhelpful reply twice in a row.
        Off-topic / not understood: 2nd in a row -> ask to rephrase; 3rd+ -> say what I can do.
        An answer identical to the last one -> its first sentence, then ask to rephrase
        (again -> say what I can do). Facts are kept, never altered. A rewrite that would
        match what the caller just heard switches to the other wording."""
        a, base = result["action"], result["reply"]
        if a in _NO_REWRITE:
            return result
        if a in _FAIL:
            self.fails += 1
            self.repeats, self.last_answer = 0, None
            if self.fails == 1:
                out = result
            else:
                reply = _REPHRASE if self.fails == 2 else "Sorry, I'm still not getting it. " + _GUIDE
                if reply == self.last_spoken:
                    reply = _GUIDE if reply == _REPHRASE else _REPHRASE
                out = self._r(reply, "rephrase")
            return out
        self.fails = 0
        repeated = base == self.last_answer
        self.last_answer = base
        if not repeated:
            self.repeats = 0
            return result
        self.repeats += 1
        short = _FIRST_SENTENCE.split(base, 1)[0]
        tail = _REPHRASE_TAIL if self.repeats == 1 else _GUIDE
        if f"{short} {tail}" == self.last_spoken:
            tail = _GUIDE if tail == _REPHRASE_TAIL else _REPHRASE_TAIL
        return {**result, "reply": f"{short} {tail}"}

    def _log(self, user_text: str, result: dict) -> dict:
        if result.get("_record", True):
            result = self._avoid_repeat(result)
            self.last_spoken = result["reply"]
            self.last_action = result["action"]
            self.history.append({"role": "user", "content": user_text})
            self.history.append({"role": "assistant", "content": result["reply"]})
            self.history = self.history[-8:]
        return {"reply": result["reply"], "action": result["action"]}
