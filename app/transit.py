"""MTA Metro-North + LIRR timetables from the official GTFS static feeds.

Standard library only. The server downloads both zips at startup and once a
day (MTA republishes them daily), keeps only trips running in the next
DAYS_AHEAD days, and answers "which trains go from A to B on this date".
Times are minutes after midnight; GTFS allows values past 24:00.

This is the scheduled timetable, not live delays: the UI says so.
"""

import csv
import io
import math
import urllib.request
import zipfile
from datetime import date, timedelta

FEEDS = {
    "MNR": ("Metro-North", "https://rrgtfsfeeds.s3.amazonaws.com/gtfsmnr.zip",
            "https://new.mta.info/agency/metro-north-railroad/schedules"),
    "LIRR": ("LIRR", "https://rrgtfsfeeds.s3.amazonaws.com/gtfslirr.zip",
             "https://new.mta.info/agency/long-island-rail-road/schedules"),
}
DAYS_AHEAD = 30
# Where people change trains when there is no direct one.
TRANSFER_HUBS = {
    "MNR": ["Croton-Harmon", "Southeast", "Stamford", "South Norwalk", "Bridgeport", "Poughkeepsie"],
    "LIRR": ["Jamaica", "Hicksville", "Ronkonkoma", "Babylon", "Huntington"],
}
# If the user's station is on the other railroad, start from this terminal instead.
TERMINAL = {"MNR": "Grand Central", "LIRR": "Penn Station"}
MIN_TRANSFER = 5
NYC_BOX = (40.49, 40.915, -74.27, -73.70)  # lat min/max, lon min/max: rough NYC city limits
NOT_PASSENGER = ("Yard", "Facility")


def to_min(hhmm):
    h, m = hhmm.split(":")[:2]
    return int(h) * 60 + int(m)


def to_hhmm(minutes):
    return f"{(minutes // 60) % 24:02d}:{minutes % 60:02d}"


def km(lat1, lon1, lat2, lon2):
    """Great-circle distance in km."""
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))


def _rows(z, name):
    if name not in z.namelist():
        return []
    return csv.DictReader(io.TextIOWrapper(z.open(name), encoding="utf-8-sig"))


class Feed:
    """One railroad's timetable for the next DAYS_AHEAD days."""

    def __init__(self, key, zip_bytes, today=None):
        self.key = key
        self.name, _, self.schedule_url = FEEDS[key]
        today = today or date.today()
        window = {(today + timedelta(d)).strftime("%Y%m%d") for d in range(DAYS_AHEAD)}
        z = zipfile.ZipFile(io.BytesIO(zip_bytes))

        # Which days each service_id runs (calendar.txt + calendar_dates.txt).
        self.service = {}
        for r in _rows(z, "calendar.txt"):
            start, end = r["start_date"], r["end_date"]
            days = [r[d] for d in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")]
            for ymd in window:
                d = date(int(ymd[:4]), int(ymd[4:6]), int(ymd[6:]))
                if start <= ymd <= end and days[d.weekday()] == "1":
                    self.service.setdefault(r["service_id"], set()).add(ymd)
        for r in _rows(z, "calendar_dates.txt"):
            if r["date"] not in window:
                continue
            s = self.service.setdefault(r["service_id"], set())
            (s.add if r["exception_type"] == "1" else s.discard)(r["date"])

        self.routes = {r["route_id"]: r.get("route_long_name") or r.get("route_short_name") or "" for r in _rows(z, "routes.txt")}
        self.stops = {}
        for r in _rows(z, "stops.txt"):
            self.stops[r["stop_id"]] = {
                "id": f"{key}:{r['stop_id']}", "name": r["stop_name"].strip(), "agency": key,
                "lat": float(r["stop_lat"]), "lon": float(r["stop_lon"]),
                "url": r.get("stop_url") or "",
            }

        self.trips = {}
        for r in _rows(z, "trips.txt"):
            if self.service.get(r["service_id"]):
                self.trips[r["trip_id"]] = {
                    "service": r["service_id"], "route": self.routes.get(r["route_id"], ""),
                    "route_id": r["route_id"], "trip_id": r["trip_id"],
                    "headsign": r.get("trip_headsign", ""), "train": r.get("trip_short_name", ""), "stops": [],
                }
        for r in _rows(z, "stop_times.txt"):
            t = self.trips.get(r["trip_id"])
            if t is None:
                continue
            t["stops"].append((int(r["stop_sequence"]), r["stop_id"], to_min(r["arrival_time"]),
                               to_min(r["departure_time"]), r.get("pickup_type") != "1", r.get("drop_off_type") != "1"))
        for t in self.trips.values():
            t["stops"].sort()
        self.by_name = {s["name"]: sid for sid, s in self.stops.items()}
        self._day_cache = {}

    def trips_on(self, day):
        ymd = day.strftime("%Y%m%d")
        if ymd not in self._day_cache:
            self._day_cache[ymd] = [t for t in self.trips.values() if ymd in self.service[t["service"]]]
        return self._day_cache[ymd]

    def covers(self, day):
        return bool(self.trips_on(day))

    def direct(self, day, a, b):
        """Trains from stop a to stop b on day, sorted by departure."""
        out = []
        for t in self.trips_on(day):
            dep = None
            for _, sid, arr_m, dep_m, pick, drop in t["stops"]:
                if sid == a and pick:
                    dep = dep_m
                elif sid == b and dep is not None and drop:
                    out.append({
                        "train": t["train"], "line": t["route"], "headsign": t["headsign"],
                        "route_id": t["route_id"], "trip_id": t["trip_id"],
                        "from": self.stops[a]["name"], "to": self.stops[b]["name"],
                        "dep": dep, "arr": arr_m,
                    })
                    break
        return sorted(out, key=lambda x: x["dep"])

    def journeys(self, day, a, b):
        """Direct trains, plus one-change journeys via TRANSFER_HUBS when useful.

        Each journey: {"dep", "arr", "legs": [train, ...]}. Keeps, for every
        departure time, the earliest arrival.
        """
        found = [{"dep": d["dep"], "arr": d["arr"], "legs": [d]} for d in self.direct(day, a, b)]
        for hub in TRANSFER_HUBS[self.key]:
            h = self.by_name.get(hub)
            if not h or h in (a, b):
                continue
            first, second = self.direct(day, a, h), self.direct(day, h, b)
            for l1 in first:
                l2 = next((x for x in second if x["dep"] >= l1["arr"] + MIN_TRANSFER), None)
                if l2:
                    found.append({"dep": l1["dep"], "arr": l2["arr"], "legs": [l1, l2]})
        best = {}
        for j in found:
            if j["dep"] not in best or j["arr"] < best[j["dep"]]["arr"]:
                best[j["dep"]] = j
        # Drop journeys that a later departure beats (leaves later, arrives no later).
        out, best_arr = [], None
        for j in sorted(best.values(), key=lambda j: -j["dep"]):
            if best_arr is None or j["arr"] < best_arr:
                out.append(j)
                best_arr = j["arr"]
        return sorted(out, key=lambda j: j["dep"])


class Transit:
    """Both railroads together."""

    def __init__(self, feeds):
        self.feeds = {f.key: f for f in feeds}
        self.loaded_on = date.today().isoformat()

    @classmethod
    def download(cls, timeout=60):
        feeds = []
        for key, (_, url, _) in FEEDS.items():
            req = urllib.request.Request(url, headers={"User-Agent": "TrailTrain/0.2 (class project)"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                feeds.append(Feed(key, r.read()))
        return cls(feeds)

    def stop(self, stop_id):
        """A station by its "MNR:1" style id, or None."""
        key, _, sid = str(stop_id).partition(":")
        return self.feeds[key].stops.get(sid) if key in self.feeds else None

    def origins(self):
        """Passenger stations inside NYC, for the 'From' picker."""
        lat0, lat1, lon0, lon1 = NYC_BOX
        out = []
        for f in self.feeds.values():
            served = {s[1] for t in f.trips.values() for s in t["stops"]}
            for sid, s in f.stops.items():
                if (sid in served and lat0 < s["lat"] < lat1 and lon0 < s["lon"] < lon1
                        and not any(w in s["name"] for w in NOT_PASSENGER)):
                    out.append(s)
        return sorted(out, key=lambda s: (s["agency"], s["name"]))

    def nearest(self, lat, lon, limit=3, max_km=25):
        """Closest passenger stations to a point, nearest first, with distance."""
        cands = []
        for f in self.feeds.values():
            for s in f.stops.values():
                if any(w in s["name"] for w in NOT_PASSENGER):
                    continue
                d = km(lat, lon, s["lat"], s["lon"])
                if d <= max_km:
                    cands.append((d, s))
        cands.sort(key=lambda c: c[0])
        return [dict(s, km=round(d, 2)) for d, s in cands[:limit]]

    def start_for(self, origin_id, agency):
        """The station to start from on this railroad, and a note if it changed."""
        o = self.stop(origin_id)
        if o and o["agency"] == agency:
            return o, None
        f = self.feeds[agency]
        hub = f.stops[f.by_name[TERMINAL[agency]]]
        note = f"{f.name} does not stop at {o['name']}: take the subway to {hub['name']} first (not timed here)." if o else None
        return hub, note

    def journeys(self, day, a, b):
        ka, sa = a["id"].split(":", 1)
        kb, sb = b["id"].split(":", 1)
        if ka != kb:
            return []
        return self.feeds[ka].journeys(day, sa, sb)
