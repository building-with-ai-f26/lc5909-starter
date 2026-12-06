"""The TrailTrain agent: keywords -> 2-3 day-trip plans that are verified to get you home.

  1. llm.suggest_places     the AI reads the keywords and suggests up to 8 real places
  2. places.*               each place must exist on Wikipedia or OpenStreetMap (else dropped)
  3. plan_trip()            nearest Metro-North / LIRR station, trains there and back on that
                            date, and the latest time to leave; no way home = dropped
  4. photos + website       Wikimedia Commons photos, an official website that really loads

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
TAXI_MAX_KM = 15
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
    return {"mode": "taxi", "km": round(km * 1.4, 1), "minutes": math.ceil(km * 1.4 / 35 * 60) + 10}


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
        return {"ok": False, "reason": f"No Metro-North or LIRR station within {TAXI_MAX_KM} km."}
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
    """Attach coordinates and facts. Returns (found, names that could not be found)."""
    try:
        wiki = places.wikipedia([c["wikipedia_title"] for c in cands if c["wikipedia_title"]])
    except Exception:  # network trouble: fall back to OpenStreetMap only
        wiki = {}
    try:
        sites = places.wikidata_websites([w["wikidata"] for w in wiki.values()])
    except Exception:
        sites = {}
    found, missing, osm_left = [], [], MAX_OSM_LOOKUPS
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
        if osm_left <= 0:  # no Wikipedia match: try OpenStreetMap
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
    return found, missing


def enrich(c):
    p = c["place"]
    try:
        p["photos"] = places.commons_photos(p["lat"], p["lon"], p["lead_file"])
    except Exception:
        p["photos"] = []
    if not p["website"] and c["website"] and places.website_loads(c["website"]):
        p["website"], p["website_source"] = c["website"], "AI suggestion, checked that it loads"
    return c


def search(text, origin_id, transit, now=None, day=None, suggest=None):
    """Run the whole agent. Returns {"results": [...], "rejected": [...], ...}."""
    now = now or now_ny()
    today = now.date()
    s = (suggest or llm.suggest_places)(text, today)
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
            "follow_up": s["follow_up"], "notes": notes, "results": [], "rejected": []}
    if not s["candidates"]:
        return base
    if not any(f.covers(day) for f in transit.feeds.values()):
        base["notes"].append("The MTA timetable does not cover that date yet.")
        return base

    source = f"MTA GTFS timetable, downloaded {transit.loaded_on} (scheduled times, not live)"
    results = []
    found, missing = resolve(s["candidates"])
    for c in found:
        plan = plan_trip(transit, day, origin_id, c["place"], c["visit_minutes"], earliest)
        if not plan["ok"]:
            base["rejected"].append({"name": c["name"], "reason": plan["reason"]})
            continue
        plan["timeline"] = timeline(plan, c, source)
        feed = transit.feeds[plan["station"]["agency"]]
        plan["schedule_url"], plan["railroad"] = feed.schedule_url, feed.name
        results.append(dict(c, plan=plan))
        if len(results) >= MAX_RESULTS:
            break
    base["rejected"] += [{"name": n, "reason": "Not found on Wikipedia or OpenStreetMap, so not recommended."}
                         for n in missing]
    with ThreadPoolExecutor(max_workers=3) as ex:
        base["results"] = list(ex.map(enrich, results))
    base["source"] = source
    return base
