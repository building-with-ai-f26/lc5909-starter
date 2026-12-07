"""MTA service alerts (planned work, delays, schedule changes) for Metro-North and LIRR.

Source: the MTA's public GTFS-realtime alert feeds in JSON (no key). They are fetched at most once
every CACHE_SEC per railroad and matched to a plan's trains:
  - an alert about specific trips matches only if one of the plan's trains is among them;
  - an alert about certain stations matches only if the plan boards or leaves a train there;
  - otherwise it matches if it names the plan's line (route),
  - and one of its active periods overlaps the day of that train (New York time).
Alerts only warn; they never remove a trip, because they are often about one train or a few hours.
"""

import json
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone

FEEDS = {
    "MNR": "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/camsys%2Fmnr-alerts.json",
    "LIRR": "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/camsys%2Flirr-alerts.json",
}
ALERTS_URL = "https://new.mta.info/alerts"
CACHE_SEC = 300
TIMEOUT = 8
UA = "TrailTrain/0.2 (class project; https://github.com/building-with-ai-f26/lc5909-starter)"
INFO_ONLY = ("extra service", "station notice", "boarding change")  # good to know, not a problem

_cache = {}  # agency -> (fetched_at, [alert])
_lock = threading.Lock()


def _text(block, plain=True):
    for t in (block or {}).get("translation", []):
        if t.get("language") == ("en" if plain else "en-html"):
            return (t.get("text") or "").strip()
    return ""


def parse(feed, agency):
    """The JSON feed -> [{id, type, header, detail, severity, routes, trips, stops, periods}]."""
    out = []
    for e in feed.get("entity", []):
        a = e.get("alert") or {}
        kind = (a.get("transit_realtime.mercury_alert") or {}).get("alert_type") or "Service alert"
        routes, trips, stops = set(), set(), set()
        # Each feed is for one railroad (its agency_id is "MNR" or "LI"), so entities are not filtered by agency.
        for ie in a.get("informed_entity", []):
            trip = ie.get("trip") or {}
            if trip.get("trip_id"):
                trips.add(trip["trip_id"])
            elif ie.get("stop_id"):  # about certain stations (e.g. "trains skip Hollis"): only those stations
                stops.add(ie["stop_id"])
            elif ie.get("route_id"):
                routes.add(ie["route_id"])
        header = _text(a.get("header_text"))
        if not header:
            continue
        out.append({
            "id": e.get("id"), "type": kind, "header": header[:300], "detail": _text(a.get("description_text"))[:500],
            "severity": "info" if kind.lower().startswith(INFO_ONLY) else "warn",
            "routes": routes, "trips": trips, "stops": stops,
            "periods": [(p.get("start") or 0, p.get("end") or 2 ** 40) for p in a.get("active_period", [])] or [(0, 2 ** 40)],
        })
    return out


def fetch(agency):
    """Current alerts for one railroad, cached for CACHE_SEC. [] if the feed can't be read."""
    with _lock:
        hit = _cache.get(agency)
        if hit and time.time() - hit[0] < CACHE_SEC:
            return hit[1]
    try:
        req = urllib.request.Request(FEEDS[agency], headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            alerts = parse(json.loads(r.read()), agency)
    except Exception:
        alerts = hit[1] if hit else []  # keep the last good copy
    with _lock:
        _cache[agency] = (time.time(), alerts)
    return alerts


def day_window(day):
    """Epoch seconds for midnight to 3am next day in New York (late trains count to their day)."""
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("America/New_York")
    except Exception:
        tz = timezone(timedelta(hours=-5))
    start = datetime(day.year, day.month, day.day, tzinfo=tz)
    return start.timestamp(), (start + timedelta(hours=27)).timestamp()


def matching(alerts, legs, stop_ids, day):
    """Alerts that touch these train legs (on `day`) or these stations."""
    lo, hi = day_window(day)
    routes = {l.get("route_id") for l in legs if l.get("route_id")}
    trips = {l.get("trip_id") for l in legs if l.get("trip_id")}
    found = []
    for a in alerts:
        if not any(s < hi and e > lo for s, e in a["periods"]):
            continue
        hit = bool(a["trips"] & trips) if a["trips"] else bool(a["routes"] & routes or a["stops"] & set(stop_ids))
        if hit:
            found.append(a)
    return found


def for_plan(plan, out_day, back_day):
    """Alerts for a plan's trains there (out_day) and home (back_day), most serious first, as plain dicts."""
    agency = plan["station"]["agency"]
    alerts = fetch(agency)
    stop_ids = [plan["station"]["id"].split(":", 1)[1], plan["start"]["id"].split(":", 1)[1]]
    back_legs = [l for j in [plan["recommended_return"], *plan["last_two"]] for l in j["legs"]]
    seen, out = set(), []
    for a in matching(alerts, plan["outbound"]["legs"], stop_ids, out_day) + matching(alerts, back_legs, stop_ids, back_day):
        if a["id"] in seen:
            continue
        seen.add(a["id"])
        out.append({k: a[k] for k in ("id", "type", "header", "detail", "severity")})
    out.sort(key=lambda a: a["severity"] != "warn")
    return out[:5]
