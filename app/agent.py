"""The TrailTrain agent: keywords -> 2-3 day-trip plans that are verified to get you home.

  1. llm.suggest_places     the AI reads the keywords and suggests up to 8 real places
  2. places.*               each place must exist on Wikipedia or OpenStreetMap (else dropped)
  3. plan_trip()            nearest Metro-North / LIRR station, trains there and back on that
                            date, and the latest time to leave; no way home = dropped
  4. photos + website       Wikimedia Commons photos, an official website that really loads
  5. fallback               if nothing passes, ask the AI once more for different places,
                            telling it what failed and why; if that fails too, say so honestly

Rules decide every time; the AI only picks places and suggests activities.
"""

import math
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import llm
import places
import transit as tr

MAX_RESULTS = 3
BUFFER_MIN = 15          # spare minutes before the train home
MIN_ON_SITE = 90         # a trip with less time there is not worth recommending
WALK_MAX_KM = 2.0        # straight-line distance; beyond this, take a taxi
TAXI_MAX_RIDE_MIN = 30   # a place can be up to a 30-minute taxi ride from the station
TAXI_KMH = 40            # average taxi speed on suburban roads (estimate)
TAXI_WAIT_MIN = 10       # time to get a taxi, added to every taxi step
DETOUR = 1.4             # road distance / straight-line distance
TAXI_MAX_KM = math.floor(TAXI_MAX_RIDE_MIN / 60 * TAXI_KMH / DETOUR * 10) / 10  # 14.2 km straight line
DEFAULT_DEPARTURE = "08:00"
MAX_OSM_LOOKUPS = 4      # Nominatim allows 1 request/second


def now_ny():
    """Current time in New York (servers such as Render run on UTC)."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/New_York"))
    except Exception:  # no tz database: fall back to Eastern Standard Time
        return datetime.now(timezone(timedelta(hours=-5)))


def access(km):
    """Station -> place estimate. Straight-line km times a detour factor."""
    if km <= WALK_MAX_KM:
        return {"mode": "walk", "km": round(km * 1.3, 1), "minutes": max(3, math.ceil(km * 1.3 / 4.8 * 60))}
    road = km * DETOUR
    return {"mode": "taxi", "km": round(road, 1), "minutes": math.ceil(road / TAXI_KMH * 60) + TAXI_WAIT_MIN}


def _journey(j):
    return {
        "dep": tr.to_hhmm(j["dep"]), "arr": tr.to_hhmm(j["arr"]), "dep_min": j["dep"], "arr_min": j["arr"],
        "legs": [{"train": l["train"], "line": l["line"], "headsign": l["headsign"], "from": l["from"],
                  "to": l["to"], "dep": tr.to_hhmm(l["dep"]), "arr": tr.to_hhmm(l["arr"])} for l in j["legs"]],
    }


def rank(plan):
    """Lower is better: enough time for the visit first, then the shortest trip there."""
    if plan["enough_time"]:
        return (0, plan["travel_minutes"])
    return (1, -plan["on_site_minutes"])


def plan_trip(transit, day, origin_id, place, visit_minutes, earliest):
    """Best plan to one place, or {"ok": False, "reason": ...}."""
    stations = transit.nearest(place["lat"], place["lon"], limit=3, max_km=TAXI_MAX_KM)
    if not stations:
        return {"ok": False, "reason": f"Too far from the trains: more than a {TAXI_MAX_RIDE_MIN}-minute taxi ride "
                                       "from any Metro-North or LIRR station."}
    best, reason = None, "No train runs there and back that day."
    for st in stations:
        start, note = transit.start_for(origin_id, st["agency"])
        if start is None or start["id"] == st["id"]:
            continue
        acc = access(st["km"])
        out = [j for j in transit.journeys(day, start, st) if j["dep"] >= tr.to_min(earliest)]
        back = transit.journeys(day, st, start)
        if not out or not back:
            continue
        go = out[0]
        at_place = go["arr"] + acc["minutes"]
        target = back[-2] if len(back) >= 2 else back[-1]  # aim for the second-to-last train; the last is the backup
        latest_leave = target["dep"] - acc["minutes"] - BUFFER_MIN
        on_site = latest_leave - at_place
        if on_site < MIN_ON_SITE:
            reason = (f"Last trains home from {st['name']} leave at "
                      f"{', '.join(tr.to_hhmm(b['dep']) for b in back[-2:])}: only {max(on_site, 0)} min there.")
            continue
        wanted = at_place + visit_minutes + acc["minutes"]
        rec = next((b for b in back if b["dep"] >= wanted and b["dep"] <= target["dep"]), target)
        cand = {
            "ok": True, "station": st, "start": start, "start_note": note, "access": acc,
            "outbound": _journey(go), "at_place": tr.to_hhmm(at_place), "at_place_min": at_place,
            "latest_leave": tr.to_hhmm(latest_leave), "on_site_minutes": on_site,
            "recommended_return": _journey(rec),
            "last_two": [_journey(b) for b in back[-2:]],
            "travel_minutes": go["arr"] - go["dep"] + acc["minutes"],
        }
        cand["enough_time"] = on_site >= visit_minutes
        if best is None or rank(cand) < rank(best):
            best = cand
    return best or {"ok": False, "reason": reason}


def timeline(plan, cand, source):
    """The day as an ordered list of steps. Train steps are timetable facts; activities are AI suggestions."""
    steps = []
    for leg in plan["outbound"]["legs"]:
        steps.append({"kind": "train", "time": leg["dep"], "end": leg["arr"],
                      "title": f"Train {leg['train']} · {leg['from']} → {leg['to']}",
                      "detail": f"{leg['line']} line toward {leg['headsign']}", "source": source})
    acc = plan["access"]
    steps.append({"kind": acc["mode"], "time": plan["outbound"]["arr"], "end": plan["at_place"],
                  "title": f"{'Walk' if acc['mode'] == 'walk' else 'Taxi'} {acc['km']} km to {cand['name']}",
                  "detail": f"About {acc['minutes']} min", "source": "Estimate from map distance"})
    t = plan["at_place_min"]
    for a in cand["activities"] or [{"title": f"Explore {cand['name']}", "minutes": cand["visit_minutes"]}]:
        steps.append({"kind": "activity", "time": tr.to_hhmm(t), "end": tr.to_hhmm(t + a["minutes"]),
                      "minutes": a["minutes"], "title": a["title"], "detail": "",
                      "source": "AI suggestion, check the official website"})
        t += a["minutes"]
    rec = plan["recommended_return"]
    steps.append({"kind": acc["mode"], "time": tr.to_hhmm(rec["dep_min"] - acc["minutes"] - BUFFER_MIN),
                  "end": tr.to_hhmm(rec["dep_min"] - BUFFER_MIN),
                  "title": f"Head back to {plan['station']['name']} station",
                  "detail": f"{BUFFER_MIN} min spare at the station", "source": "Estimate from map distance"})
    for leg in rec["legs"]:
        steps.append({"kind": "train", "time": leg["dep"], "end": leg["arr"],
                      "title": f"Train {leg['train']} · {leg['from']} → {leg['to']}",
                      "detail": f"{leg['line']} line toward {leg['headsign']}", "source": source})
    return steps


def resolve(cands):
    """Attach coordinates and facts. Returns (found, names not found, names not checked)."""
    try:
        wiki = places.wikipedia([c["wikipedia_title"] for c in cands if c["wikipedia_title"]])
    except Exception:  # network trouble: fall back to OpenStreetMap only
        wiki = {}
    try:
        sites = places.wikidata_websites([w["wikidata"] for w in wiki.values()])
    except Exception:
        sites = {}
    found, missing, skipped, osm_left = [], [], [], MAX_OSM_LOOKUPS
    for c in cands:
        w = wiki.get(c["wikipedia_title"]) if c["wikipedia_title"] else None
        if w:  # found on Wikipedia
            site = sites.get(w["wikidata"])
            found.append(dict(c, place={
                "lat": w["lat"], "lon": w["lon"], "title": w["title"], "summary": w["summary"],
                "wiki_url": w["wiki_url"], "lead_file": w["lead_file"], "found_on": "Wikipedia",
                "website": site or w["infobox_website"],
                "website_source": "Wikidata" if site else ("Wikipedia" if w["infobox_website"] else None),
            }))
            continue
        if osm_left <= 0:  # no Wikipedia match and no OpenStreetMap lookups left: say so, don't drop it silently
            skipped.append(c["name"])
            continue
        osm_left -= 1
        try:
            o = places.nominatim(c["name"], c["town"])
        except Exception:
            o = None
        if not o:
            missing.append(c["name"])
        else:
            found.append(dict(c, place={
                "lat": o["lat"], "lon": o["lon"], "title": o["title"], "summary": "", "wiki_url": None,
                "osm_url": o["osm_url"], "lead_file": None, "found_on": "OpenStreetMap",
                "website": o["website"], "website_source": "OpenStreetMap" if o["website"] else None,
            }))
    return found, missing, skipped


def enrich(c):
    p = c["place"]
    try:
        p["photos"] = places.commons_photos(p["lat"], p["lon"], p["lead_file"])
    except Exception:
        p["photos"] = []
    if not p["website"] and c["website"] and places.website_loads(c["website"]):
        p["website"], p["website_source"] = c["website"], "AI suggestion, checked that it loads"
    return c


NOT_FOUND = "Not found near New York City on Wikipedia or OpenStreetMap, so not recommended."
NOT_CHECKED = "Not checked: no Wikipedia article, and the OpenStreetMap lookup limit for one search was reached."


def check(cands, transit, day, origin_id, earliest, source, room):
    """Verify candidates and plan each one. Returns (results, rejected); at most `room` results."""
    results, rejected = [], []
    found, missing, skipped = resolve(cands)
    for c in found:
        if len(results) >= room:
            break
        plan = plan_trip(transit, day, origin_id, c["place"], c["visit_minutes"], earliest)
        if not plan["ok"]:
            rejected.append({"name": c["name"], "reason": plan["reason"]})
            continue
        plan["timeline"] = timeline(plan, c, source)
        feed = transit.feeds[plan["station"]["agency"]]
        plan["schedule_url"], plan["railroad"] = feed.schedule_url, feed.name
        results.append(dict(c, plan=plan))
    rejected += [{"name": n, "reason": NOT_FOUND} for n in missing]
    rejected += [{"name": n, "reason": NOT_CHECKED} for n in skipped]
    return results, rejected


def search(text, origin_id, transit, now=None, day=None, suggest=None, may_retry=lambda: True):
    """Run the whole agent. Returns {"results": [...], "rejected": [...], ...}.

    may_retry() is asked before the second AI call (the server passes its daily AI budget).
    """
    now = now or now_ny()
    today = now.date()
    suggest = suggest or llm.suggest_places
    s = suggest(text, today)
    notes = list(s["notes"])
    if day is None:
        if s["date"]:
            day = date.fromisoformat(s["date"])
        else:
            day = today + timedelta(days=1)
            notes.append(f"No date given, so this plans for tomorrow, {day.strftime('%A %b %-d')}.")
    earliest = s["earliest_departure"] or DEFAULT_DEPARTURE
    if day == today:  # can't catch a train that already left
        soon = now.hour * 60 + now.minute + 15
        earliest = max(earliest, tr.to_hhmm(min(soon, 23 * 60 + 59)))
    origin = transit.stop(origin_id)
    base = {"date": day.isoformat(), "date_label": day.strftime("%A, %b %-d"), "theme": s["theme"],
            "earliest_departure": earliest, "origin": origin["name"] if origin else None,
            "follow_up": s["follow_up"], "notes": notes, "results": [], "rejected": [], "retried": False}
    if not s["candidates"]:
        return base
    if not any(f.covers(day) for f in transit.feeds.values()):
        base["notes"].append("The MTA timetable does not cover that date yet.")
        return base

    source = f"MTA GTFS timetable, downloaded {transit.loaded_on} (scheduled times, not live)"
    results, rejected = check(s["candidates"], transit, day, origin_id, earliest, source, MAX_RESULTS)

    if not results and rejected and may_retry():
        # Fallback: one more AI call that knows what failed, so it can pick reachable places instead.
        base["retried"] = True
        try:
            s2 = suggest(text, today, avoid=rejected)
        except llm.LLMError:
            s2 = {"candidates": []}
        seen = {c["name"].lower() for c in s["candidates"]}
        fresh = [c for c in s2["candidates"] if c["name"].lower() not in seen]
        more, rejected2 = check(fresh, transit, day, origin_id, earliest, source, MAX_RESULTS)
        results, rejected = more, rejected + rejected2
        if results:
            notes.append("The first ideas could not be reached by train that day, so I asked the AI for different places.")

    base["rejected"] = rejected
    with ThreadPoolExecutor(max_workers=3) as ex:
        base["results"] = list(ex.map(enrich, results))
    base["source"] = source
    return base
