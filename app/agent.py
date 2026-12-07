"""The TrailTrain agent: keywords -> 2-3 day-trip or overnight plans that are verified to get you home.

  1. llm.suggest_places     the AI reads the keywords and suggests up to 8 real places
  2. places.*               each place must exist on Wikipedia or OpenStreetMap (else dropped)
  3. plan_trip()            nearest Metro-North / LIRR station, trains there and back on that
                            date, and the latest time to leave; no way home = dropped
  4. photos + website       Wikimedia Commons photos, an official website that really loads
  4b. overnight             for a 1-night trip the train home is checked on day 2's timetable, and the
                            AI's suggested place to stay is checked like any place
  5. fallback               a day trip that is too short becomes overnight (if the user did not
                            ask for a day trip); if nothing passes, ask the AI once more for different places,
                            telling it what failed and why; if that fails too, say so honestly

Rules decide every time; the AI only picks places and suggests activities.
"""

import math
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import alerts
import hours as oh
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
EARLIEST_POSSIBLE = "05:00"  # used when the user's latest departure is before the default
MAX_OSM_LOOKUPS = 4      # Nominatim allows 1 request/second
MAX_HOURS_LOOKUPS = 5    # opening-hours lookups per search (also Nominatim, so about 1 second each)
DAY1_END = 18 * 60       # overnight: day 1 sightseeing until about 6pm, then check in
DAY2_START = 9 * 60 + 30 # overnight: back at the place at 9:30 on day 2
LATEST_ARRIVAL = 21 * 60 # overnight: arriving later than 9pm is not a plan
STAY_MAX_KM = 20         # a suggested place to stay must be this close to the place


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


# ---- Cost estimate (not official). The GTFS feeds have no fares, so the off-peak one-way train fare is
# fitted to straight-line distance on MTA's Jan 4, 2026 Metro-North fares from Grand Central:
# White Plains $10.25, Cold Spring $16.00, Poughkeepsie $21.00 (all within $1). LIRR uses the same curve,
# not yet checked against LIRR's own zone fares (shown as a rougher estimate).
FARE_BASE, FARE_PER_KM, FARE_MAX = 5.36, 0.144, 26.0
TAXI_START, TAXI_PER_KM, TAXI_MIN = 4.0, 2.0, 10.0   # rough suburban taxi per ride, before tip
FARES_URL = "https://www.mta.info/fares-tolls/lirr-metro-north"  # official fares for both railroads


def train_fare(km_between_stations):
    """Estimated adult off-peak one-way fare in dollars, rounded to $0.25."""
    return round(min(FARE_MAX, FARE_BASE + FARE_PER_KM * km_between_stations) * 4) / 4


def taxi_fare(road_km):
    return round(max(TAXI_MIN, TAXI_START + TAXI_PER_KM * road_km))


def cost(plan):
    """Round-trip estimate for one adult: off-peak train both ways, plus a taxi each way if needed."""
    st, start = plan["station"], plan["start"]
    one_way = train_fare(tr.km(st["lat"], st["lon"], start["lat"], start["lon"]))
    taxi = taxi_fare(plan["access"]["km"]) * 2 if plan["access"]["mode"] == "taxi" else 0
    return {"train_one_way": one_way, "train_round_trip": one_way * 2, "taxi_round_trip": taxi,
            "total": round(one_way * 2 + taxi), "estimate": True, "fares_url": FARES_URL,
            "calibrated": st["agency"] == "MNR"}


def _journey(j):
    return {
        "dep": tr.to_hhmm(j["dep"]), "arr": tr.to_hhmm(j["arr"]), "dep_min": j["dep"], "arr_min": j["arr"],
        "legs": [{"train": l["train"], "line": l["line"], "headsign": l["headsign"], "from": l["from"],
                  "route_id": l.get("route_id"), "trip_id": l.get("trip_id"),
                  "to": l["to"], "dep": tr.to_hhmm(l["dep"]), "arr": tr.to_hhmm(l["arr"])} for l in j["legs"]],
    }


def rank(plan):
    """Lower is better: enough time for the visit first, then the shortest trip there."""
    if plan["enough_time"]:
        return (0, plan["travel_minutes"])
    return (1, -plan["on_site_minutes"])


def plan_trip(transit, day, origin_id, place, visit_minutes, earliest, nights=0, day2_minutes=120, latest=None):
    """Best plan to one place, or {"ok": False, "reason": ..., "short": bool}.

    nights=0: there and back on `day`. nights=1: there on `day`, home on the next day's timetable.
    latest: "HH:MM" the user must leave by; a place whose first train after `earliest` leaves later is rejected.
    "short" means the only problem was too little time on site (so an overnight trip may work).
    """
    stations = transit.nearest(place["lat"], place["lon"], limit=3, max_km=TAXI_MAX_KM)
    if not stations:
        return {"ok": False, "short": False,
                "reason": f"Too far from the trains: more than a {TAXI_MAX_RIDE_MIN}-minute taxi ride "
                          "from any Metro-North or LIRR station."}
    home_day = day + timedelta(days=nights)
    best, short, too_late = None, False, None
    reason = "No train runs there and back that day." if not nights else \
        f"No train there on {day.strftime('%a %b %-d')} and back on {home_day.strftime('%a %b %-d')}."
    for st in stations:
        start, note = transit.start_for(origin_id, st["agency"])
        if start is None or start["id"] == st["id"]:
            continue
        acc = access(st["km"])
        after = [j for j in transit.journeys(day, start, st) if j["dep"] >= tr.to_min(earliest)]
        out = [j for j in after if latest is None or j["dep"] <= tr.to_min(latest)]
        if after and not out:
            if too_late is None or after[0]["dep"] < too_late:  # report the closest miss
                too_late = after[0]["dep"]
                reason = (f"The first train from {start['name']} to {st['name']} leaves at {tr.to_hhmm(too_late)}, "
                          f"after your latest departure ({latest}).")
            continue
        back = transit.journeys(home_day, st, start)
        if not out or not back:
            continue
        go = out[0]
        at_place = go["arr"] + acc["minutes"]
        target = back[-2] if len(back) >= 2 else back[-1]  # aim for the second-to-last train; the last is the backup
        latest_leave = target["dep"] - acc["minutes"] - BUFFER_MIN
        if nights:
            if at_place > LATEST_ARRIVAL:
                reason = f"The first train gets you there at {tr.to_hhmm(at_place)}, too late to start a trip."
                continue
            day2_start = DAY2_START
            on_site = max(0, DAY1_END - at_place) + max(0, latest_leave - day2_start)
            wanted = day2_start + day2_minutes + acc["minutes"]
        else:
            on_site = latest_leave - at_place
            wanted = at_place + visit_minutes + acc["minutes"]
        if on_site < MIN_ON_SITE:
            short = True
            reason = (f"Last trains home from {st['name']} leave at "
                      f"{', '.join(tr.to_hhmm(b['dep']) for b in back[-2:])}: only {max(on_site, 0)} min there.")
            continue
        rec = next((b for b in back if b["dep"] >= wanted and b["dep"] <= target["dep"]), target)
        cand = {
            "ok": True, "nights": nights, "station": st, "start": start, "start_note": note, "access": acc,
            "outbound": _journey(go), "at_place": tr.to_hhmm(at_place), "at_place_min": at_place,
            "latest_leave": tr.to_hhmm(latest_leave), "on_site_minutes": on_site,
            "recommended_return": _journey(rec),
            "last_two": [_journey(b) for b in back[-2:]],
            "travel_minutes": go["arr"] - go["dep"] + acc["minutes"],
            "date": day.isoformat(), "return_date": home_day.isoformat(), "return_label": home_day.strftime("%a %b %-d"),
            # minute values the page needs to re-time the day when the user reorders or resizes activities
            "latest_leave_min": latest_leave, "buffer_min": BUFFER_MIN,
            "day2_start_min": DAY2_START if nights else None, "day1_end_min": DAY1_END if nights else None,
        }
        cand["enough_time"] = nights > 0 or on_site >= visit_minutes
        cand["cost"] = cost(cand)
        if best is None or rank(cand) < rank(best):
            best = cand
    if best:
        return best
    return {"ok": False, "reason": reason, "short": short}


def _train_steps(journey, source, day):
    return [{"kind": "train", "day": day, "time": leg["dep"], "end": leg["arr"],
             "title": f"Train {leg['train']} · {leg['from']} → {leg['to']}",
             "detail": f"{leg['line']} line toward {leg['headsign']}", "source": source} for leg in journey["legs"]]


def _activity_steps(acts, t, day):
    steps = []
    for a in acts:
        steps.append({"kind": "activity", "day": day, "time": tr.to_hhmm(t), "end": tr.to_hhmm(t + a["minutes"]),
                      "minutes": a["minutes"], "title": a["title"], "detail": "",
                      "source": "AI suggestion, check the official website"})
        t += a["minutes"]
    return steps, t


def timeline(plan, cand, source):
    """The trip as an ordered list of steps (each has "day": 1 or 2). Trains are timetable facts;
    activities and the place to stay are AI suggestions."""
    acc, last_day = plan["access"], 1 + plan.get("nights", 0)
    steps = _train_steps(plan["outbound"], source, 1)
    steps.append({"kind": acc["mode"], "day": 1, "time": plan["outbound"]["arr"], "end": plan["at_place"],
                  "title": f"{'Walk' if acc['mode'] == 'walk' else 'Taxi'} {acc['km']} km to {cand['name']}",
                  "detail": f"About {acc['minutes']} min", "source": "Estimate from map distance"})
    explore = {"title": f"Explore {cand['name']}", "minutes": cand["visit_minutes"]}
    if last_day == 1:
        acts, _ = _activity_steps(cand["activities"] or [explore], plan["at_place_min"], 1)
        steps += acts
    else:
        day1 = [a for a in cand["activities"] if a.get("day", 1) == 1] or [explore]
        day2 = [a for a in cand["activities"] if a.get("day") == 2] or \
            [{"title": f"More time at {cand['name']}", "minutes": 120}]
        acts, t = _activity_steps(day1, plan["at_place_min"], 1)
        steps += acts
        stay = cand.get("stay_checked") or {}
        steps.append({"kind": "stay", "day": 1, "time": tr.to_hhmm(max(t, plan["at_place_min"])), "end": "",
                      "title": f"Check in: {stay['name']}" if stay.get("name") else "Check in near " + cand["name"],
                      "detail": "Book ahead; check availability and price.",
                      "source": stay.get("source") or "Find a place to stay: see the link below"})
        acts, _ = _activity_steps(day2, DAY2_START, 2)
        steps += acts
    rec = plan["recommended_return"]
    steps.append({"kind": acc["mode"], "day": last_day, "time": tr.to_hhmm(rec["dep_min"] - acc["minutes"] - BUFFER_MIN),
                  "end": tr.to_hhmm(rec["dep_min"] - BUFFER_MIN),
                  "title": f"Head back to {plan['station']['name']} station",
                  "detail": f"{BUFFER_MIN} min spare at the station", "source": "Estimate from map distance"})
    steps += _train_steps(rec, source, last_day)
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
                "wiki_url": w["wiki_url"], "lead_file": w["lead_file"], "found_on": "Wikipedia", "wikidata": w["wikidata"],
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
                "opening_hours": o.get("opening_hours"),
                "website": o["website"], "website_source": "OpenStreetMap" if o["website"] else None,
            }))
    return found, missing, skipped


def enrich(c):
    p = c["place"]
    try:
        p["photos"] = places.commons_photos(p["lat"], p["lon"], p["lead_file"])
    except Exception:
        p["photos"] = []
    plan = c.get("plan")
    if plan:  # weather for each day of the trip; [] when the date is beyond the forecast
        try:
            days = places.weather(p["lat"], p["lon"], date.fromisoformat(plan["date"]),
                                  date.fromisoformat(plan["return_date"]))
        except Exception:
            days = []
        plan["weather"] = {"days": days, "source": places.WEATHER_SOURCE}
        try:  # MTA service alerts (planned work, delays) on this plan's lines, stations and days
            plan["alerts"] = alerts.for_plan(plan, date.fromisoformat(plan["date"]), date.fromisoformat(plan["return_date"]))
        except Exception:
            plan["alerts"] = []
        plan["alerts_url"] = alerts.ALERTS_URL
    if not p["website"] and c["website"] and places.website_loads(c["website"]):
        p["website"], p["website_source"] = c["website"], "AI suggestion, checked that it loads"
    return c


def find_stay(c):
    """Check the AI's suggested place to stay, the same way as places. An unverified suggestion is
    never shown by name; the user gets a map search for places to stay near the town instead."""
    place, st = c["place"], c.get("stay")
    near = c["town"] or c["name"]
    out = {"name": None, "verified": False, "url": None, "website": None, "found_on": None,
           "search_url": "https://www.openstreetmap.org/search?query=" + urllib.parse.quote(f"hotel near {near}"),
           "source": None}
    if not st:
        return out

    def close(lat, lon):
        return tr.km(place["lat"], place["lon"], lat, lon) <= STAY_MAX_KM

    try:
        w = places.wikipedia([st["wikipedia_title"]]).get(st["wikipedia_title"]) if st["wikipedia_title"] else None
        if w and close(w["lat"], w["lon"]):
            site = places.wikidata_websites([w["wikidata"]]).get(w["wikidata"]) or w["infobox_website"]
            out.update(name=w["title"], verified=True, url=w["wiki_url"], website=site, found_on="Wikipedia")
        else:
            o = places.nominatim(st["name"], st["town"])
            if o and close(o["lat"], o["lon"]):
                out.update(name=o["title"], verified=True, url=o["osm_url"], website=o["website"], found_on="OpenStreetMap")
        if out["verified"] and not out["website"] and st["website"] and places.website_loads(st["website"]):
            out["website"] = st["website"]
    except Exception:  # network trouble: fall back to the map search
        out.update(name=None, verified=False)
    if out["verified"]:
        out["source"] = f"AI suggestion, found on {out['found_on']}; check availability"
    return out


NOT_FOUND = "Not found near New York City on Wikipedia or OpenStreetMap, so not recommended."
NOT_CHECKED = "Not checked: no Wikipedia article, and the OpenStreetMap lookup limit for one search was reached."


def open_check(osm, plan, day):
    """(hours info for the page, reason to reject or None). Rejects a place that OpenStreetMap says is closed
    that day (on both days for one night), or that closes before the user gets there."""
    if not osm:
        return {"status": "unknown", "source": None}, None
    days = [day] + ([day + timedelta(days=1)] if plan["nights"] else [])
    checks = [oh.on(osm["opening_hours"], d) for d in days]
    info = {"status": checks[0]["status"], "text": checks[0]["text"], "raw": osm["opening_hours"],
            "source": "OpenStreetMap", "osm_url": osm["osm_url"],
            "days": [{"date": d.isoformat(), "status": c["status"], "text": c["text"]} for d, c in zip(days, checks)]}
    if any(c["status"] == "unknown" for c in checks):
        return info, None
    label = day.strftime("%A %b %-d")
    if all(c["status"] == "closed" for c in checks):
        both = " and the next day" if plan["nights"] else ""
        return info, f"Closed on {label}{both} (OpenStreetMap hours: \"{osm['opening_hours']}\")."
    first = checks[0]
    if not plan["nights"] and first["status"] == "open" and max(b for _, b in first["spans"]) <= plan["at_place_min"]:
        closes = tr.to_hhmm(max(b for _, b in first["spans"]))
        return info, f"Closes at {closes} on {label}, before you can get there ({plan['at_place']})."
    return info, None


def day2_minutes(c):
    return sum(a["minutes"] for a in c["activities"] if a.get("day") == 2) or 120


def check(cands, transit, day, origin_id, earliest, source, room, nights=0, auto_overnight=False, latest=None,
          say=None, on_result=None):
    """Verify candidates and plan each one. Returns (results, rejected); at most `room` results.

    auto_overnight: a day trip that only fails for lack of time is tried again with one night.
    say(text): progress for the page. on_result(result): called as soon as a place is accepted.
    """
    say = say or (lambda text: None)
    results, rejected = [], []
    say(f"Checking {len(cands)} places on Wikipedia and OpenStreetMap…")
    found, missing, skipped = resolve(cands)
    if found:
        say(f"Checking trains there and back for {len(found)} real places…")
    lookups = MAX_HOURS_LOOKUPS
    for c in found:
        if len(results) >= room:
            break
        plan = plan_trip(transit, day, origin_id, c["place"], c["visit_minutes"], earliest, nights, day2_minutes(c), latest)
        if not plan["ok"] and plan.get("short") and auto_overnight and not nights:
            longer = plan_trip(transit, day, origin_id, c["place"], c["visit_minutes"], earliest, 1, day2_minutes(c), latest)
            if longer["ok"]:
                plan = dict(longer, auto_overnight=True)
        if not plan["ok"]:
            rejected.append({"name": c["name"], "reason": plan["reason"]})
            continue
        osm = None
        if c["place"].get("opening_hours"):  # found on OpenStreetMap already
            osm = {"name": c["place"]["title"], "opening_hours": c["place"]["opening_hours"], "osm_url": c["place"]["osm_url"]}
        elif lookups > 0:  # only for places that passed the train check
            lookups -= 1
            try:
                osm = places.hours_lookup(c["name"], c["town"], c["place"]["lat"], c["place"]["lon"])
            except Exception:
                osm = None
        plan["hours"], closed = open_check(osm, plan, day)
        if closed:
            rejected.append({"name": c["name"], "reason": closed})
            continue
        if plan["nights"]:
            c = dict(c, stay_checked=find_stay(c))
        plan["timeline"] = timeline(plan, c, source)
        feed = transit.feeds[plan["station"]["agency"]]
        plan["schedule_url"], plan["railroad"] = feed.schedule_url, feed.name
        results.append(dict(c, plan=plan))
        if on_result:
            on_result(results[-1])
    rejected += [{"name": n, "reason": NOT_FOUND} for n in missing]
    rejected += [{"name": n, "reason": NOT_CHECKED} for n in skipped]
    return results, rejected


LENGTHS = ("any", "day", "overnight")


SHOWN = "Already shown; the user asked for different places."


def search(text, origin_id, transit, now=None, day=None, suggest=None, may_retry=lambda: True, length="any",
           exclude=(), latest=None, on_event=None):
    """Run the whole agent. Returns {"results": [...], "rejected": [...], ...}.

    length: "day" or "overnight" forces the trip length; "any" follows the words (AI "nights") and lets a
    day trip that is too short become overnight. may_retry() is asked before the second AI call.
    exclude: place names already shown ("Show different places"); the AI is asked for others.
    latest: "HH:MM" the user must leave by (only trains leaving by then count).
    on_event(kind, data): for streaming to the page: ("status", text), ("meta", the search so far),
    ("result", {"rank", "result"}) as soon as each plan is complete. The return value is the full answer.
    """
    emit = on_event or (lambda kind, data: None)
    emit("status", "Reading what you want…")
    now = now or now_ny()
    today = now.date()
    suggest = suggest or llm.suggest_places
    shown = [{"name": n, "reason": SHOWN} for n in exclude]
    s = suggest(text, today, avoid=shown) if shown else suggest(text, today)
    excluded = {n.lower() for n in exclude}
    s["candidates"] = [c for c in s["candidates"] if c["name"].lower() not in excluded]
    notes = list(s["notes"])
    if day is None:
        if s["date"]:
            day = date.fromisoformat(s["date"])
        else:
            day = today + timedelta(days=1)
            notes.append(f"No date given, so this plans for tomorrow, {day.strftime('%A %b %-d')}.")
    earliest = s["earliest_departure"] or DEFAULT_DEPARTURE
    if latest and not s["earliest_departure"] and latest < earliest:  # "leave by 7:00" means an early start
        earliest = EARLIEST_POSSIBLE
    if day == today:  # can't catch a train that already left
        soon = now.hour * 60 + now.minute + 15
        earliest = max(earliest, tr.to_hhmm(min(soon, 23 * 60 + 59)))
    origin = transit.stop(origin_id)
    base = {"date": day.isoformat(), "date_label": day.strftime("%A, %b %-d"), "theme": s["theme"],
            "earliest_departure": earliest, "latest_departure": latest, "origin": origin["name"] if origin else None,
            "follow_up": s["follow_up"], "notes": notes, "results": [], "rejected": [], "retried": False,
            "more": bool(exclude)}
    nights = {"day": 0, "overnight": 1}.get(length, s.get("nights", 0))
    auto = length == "any" and nights == 0
    base["nights"], base["length"] = nights, length if length in LENGTHS else "any"
    base["source"] = f"MTA GTFS timetable, downloaded {transit.loaded_on} (scheduled times, not live)"
    emit("meta", {k: v for k, v in base.items() if k not in ("results", "rejected")})
    if not s["candidates"]:
        if exclude:
            notes.append("The AI has no new ideas for these words. Try different words.")
        return base
    if not any(f.covers(day) for f in transit.feeds.values()):
        base["notes"].append("The MTA timetable does not cover that date yet.")
        return base

    source = base["source"]
    say = lambda text: emit("status", text)  # noqa: E731
    ex = ThreadPoolExecutor(max_workers=3)
    futures = []

    def start(result):  # photos, website, weather and alerts in the background; stream it when done
        rank = len(futures)

        def work():
            r = enrich(result)
            emit("result", {"rank": rank, "result": r})
            return r
        futures.append(ex.submit(work))

    try:
        results, rejected = check(s["candidates"], transit, day, origin_id, earliest, source, MAX_RESULTS, nights, auto,
                                  latest, say, start)

        if not results and rejected and may_retry():
            # Fallback: one more AI call that knows what failed, so it can pick reachable places instead.
            base["retried"] = True
            say("None of those worked, so I'm asking the AI for different places…")
            try:
                s2 = suggest(text, today, avoid=shown + rejected)
            except llm.LLMError:
                s2 = {"candidates": []}
            seen = {c["name"].lower() for c in s["candidates"]} | excluded
            fresh = [c for c in s2["candidates"] if c["name"].lower() not in seen]
            more, rejected2 = check(fresh, transit, day, origin_id, earliest, source, MAX_RESULTS, nights, auto, latest,
                                    say, start)
            results, rejected = more, rejected + rejected2
            if results:
                notes.append("The first ideas could not be reached by train that day, so I asked the AI for different places.")

        if any(r["plan"].get("auto_overnight") for r in results):
            notes.append("Some places are too far to see in one day, so they are planned with one night there.")
        base["rejected"] = rejected
        base["results"] = [f.result() for f in futures]
    finally:
        ex.shutdown(wait=False)
    return base
