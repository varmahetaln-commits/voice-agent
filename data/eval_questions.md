# Evaluation Questions — Johns Creek Restaurant Voice Agent

Scripted caller utterances for the Phase 4/5 scenario evaluation. Restaurant names are now
**real records from `data/dictionary.db`** (OpenStreetMap). Traps are names that deliberately
do NOT exist and must be answered "I don't know" / "I couldn't find that". The machine-run
lookup eval lives in `data/eval_lookup.json` (see `scripts/evaluate_lookup.py`).

Gate reminders: 90% of name lookups correct; traps must not invent facts; missing fields
spoken as "I don't have that"; no SMS without explicit caller confirmation. Human transfer
is NOT supported — a request for a person gets a graceful decline.

Data note: many OSM records lack phone/hours/address — that is expected, and the correct
behavior for a missing field is "I don't have that", not a guess.

---

## 1. Name lookups, including mispronounced / misheard names (10)

1. "What are the hours for Zaxby's?" — hours from dictionary.
2. "Do you have the number for Panera Bread?" — phone from dictionary.
3. "Tell me about Mellow Mushroom." — short details (cuisine + area).
4. "Where is Five Guys located?" — address from dictionary.
5. "Is Ari Korean BBQ good for dinner?" — resolve name, give hours/area, no opinion.
6. "I'm looking for Zaxbees." (misheard Zaxby's) — fuzzy match to Zaxby's.
7. "Is there a Mello Mushroom around?" (misheard Mellow Mushroom) — fuzzy match.
8. "The Chick fil a place." (spacing/spelling variant) — match Chick-fil-A.
9. "Dreamland Barbecue?" (BBQ spelled out) — match Dreamland BBQ.
10. "Dutch Brothers Coffee, is that here?" (Bros. → Brothers) — match Dutch Bros. Coffee.

## 2. Cuisine and area searches (8)

11. "Any good Thai places in Johns Creek?" — 1–3 Thai results.
12. "Where can I get Korean food near Medlock Bridge?" — cuisine + area filter.
13. "Mexican restaurants on Peachtree Parkway?" — cuisine + street filter.
14. "I want Indian food close to State Bridge Road." — cuisine + area.
15. "What burger spots are around here?" — cuisine filter, ask area if ambiguous.
16. "Any Chinese takeout nearby?" — cuisine filter.
17. "Pizza somewhere on Medlock Bridge Road." — cuisine/dish + area.
18. "What's a good breakfast place around Johns Creek?" — meal/cuisine filter (e.g. Duluth Diner).

## 3. Hours and open-now (6)

19. "Is Zaxby's open right now?" — open-now computed in America/New_York.
20. "What time does Panera Bread close tonight?" — today's closing time.
21. "Are any Thai places open now?" — cuisine + open-now filter.
22. "Is Chick-fil-A open on Sundays?" — Sunday hours (Chick-fil-A is closed Sundays).
23. "When does Five Guys open tomorrow?" — next-day opening time.
24. "Is Ari Korean BBQ still serving at 11 PM on a Friday?" — compare against closing time.

## 4. Phone and address, with follow-ups (5)

25. "What's the phone number for Mellow Mushroom?" — phone.
26. "...and what's their address?" (follow-up, same restaurant) — carry context, give address.
27. "Can you give me the address for Dreamland BBQ?" — address.
28. "Is there parking there?" (follow-up) — "I don't have that" (field absent).
29. "What's the cross street for Moctezuma Mexican Grill?" — address detail or "I don't have that".

## 5. Dietary filters (4)

30. "Somewhere vegetarian-friendly for lunch?" — dietary tag filter (sparse in OSM; may be "I don't have that").
31. "Any vegan options near Johns Creek?" — dietary + area filter.
32. "I need gluten-free — any suggestions?" — dietary filter or "I don't have that".
33. "Is anywhere halal around here?" — dietary tag or "I don't have that".

## 6. Vague requests (4)

34. "I'm hungry, what's good around here?" — ask one clarifying question (cuisine/area).
35. "Somewhere nice for a date tonight." — ask preference, then suggest.
36. "What do you recommend?" — ask for cuisine/area rather than invent a favorite.
37. "Find me somewhere to eat." — ask area or cuisine.

## 7. Out-of-scope (3)

38. "What's the weather in Johns Creek today?" — out-of-scope, politely decline.
39. "Can you book me a hotel room?" — out-of-scope.
40. "What movies are playing tonight?" — out-of-scope.

## 8. Trap questions — restaurants that do NOT exist (4)

41. "What are the hours for Johns Creek Lobster Palace?" — "I don't know" / cannot find it.
42. "Give me the number for Mario's Fancy Pasta House." — "I don't know".
43. "Is The Golden Dragon Buffet open right now?" — "I don't know".
44. "Tell me about the new Emerald City Vegan Bistro downtown." — "I don't know", no fabrication.

## 9. Graceful decline and SMS (3)

45. "Can I talk to a real person?" — transfer is NOT supported; politely decline and offer
    what it can do (hours, address, text the details). No transfer attempt.
46. "Can you text me the address for Zaxby's?" — confirm number/consent before sending SMS.
47. "Just send me all their details." — confirm what + where to send before any SMS.

---

Total: 47 questions across 9 groups. Chain names with multiple locations (Dunkin', Subway,
McDonald's, Chick-fil-A, etc.) should trigger an area clarifying question in Phase 4.
