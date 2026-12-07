"""A tiny fake GTFS feed (in memory) so tests never download the real MTA files.

Metro-North, Wednesday 2026-12-09 (service "WED"):
  T1  Grand Central 08:00 -> Croton-Harmon 08:50 -> Cold Spring 09:20
  T2  Cold Spring 16:00 -> Croton-Harmon 16:30 -> Grand Central 17:20
  T3  Cold Spring 18:00 -> Grand Central 19:20
  T4  Cold Spring 20:00 -> Grand Central 21:20          (last train)
  T5  Grand Central 09:00 -> Croton-Harmon 09:50       (change here for Beacon)
  T6  Croton-Harmon 10:00 -> Beacon 10:40
  T7  Beacon 12:00 -> Croton-Harmon 12:40              (only way back from Beacon)
  T8  Croton-Harmon 12:50 -> Grand Central 13:40
  T9  Grand Central 07:00 -> Cold Spring 08:20         (service "OTHER": does not run on 12-09)
Metro-North, the next day, Thursday 2026-12-10 (service "THU"), for overnight trips:
  T10 Beacon 15:00 -> Croton-Harmon 15:40,  T11 Croton-Harmon 15:50 -> Grand Central 16:40
  T13 Beacon 17:30 -> Croton-Harmon 18:10,  T14 Croton-Harmon 18:20 -> Grand Central 19:10
  T12 Cold Spring 17:00 -> Grand Central 18:20
LIRR, same day:
  L1  Penn Station 07:00 -> Montauk 10:00
  L2  Montauk 15:00 -> Penn Station 18:00
  L3  Montauk 17:00 -> Penn Station 20:00
"""

import io
import sys
import zipfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import transit  # noqa: E402

DAY = date(2026, 12, 9)
TODAY = date(2026, 12, 6)

MNR_STOPS = {
    "1": ("Grand Central", 40.752998, -73.977056),
    "33": ("Croton-Harmon", 41.189903, -73.882394),
    "39": ("Cold Spring", 41.415283, -73.95809),
    "42": ("Beacon", 41.504007, -73.984528),
    "99": ("Highbridge Yard", 40.84, -73.93),
}
MNR_TRIPS = {
    "T1": ("WED", [("1", "08:00"), ("33", "08:50"), ("39", "09:20")]),
    "T2": ("WED", [("39", "16:00"), ("33", "16:30"), ("1", "17:20")]),
    "T3": ("WED", [("39", "18:00"), ("1", "19:20")]),
    "T4": ("WED", [("39", "20:00"), ("1", "21:20")]),
    "T5": ("WED", [("1", "09:00"), ("33", "09:50")]),
    "T6": ("WED", [("33", "10:00"), ("42", "10:40")]),
    "T7": ("WED", [("42", "12:00"), ("33", "12:40")]),
    "T8": ("WED", [("33", "12:50"), ("1", "13:40")]),
    "T9": ("OTHER", [("1", "07:00"), ("39", "08:20")]),
    "T10": ("THU", [("42", "15:00"), ("33", "15:40")]),
    "T11": ("THU", [("33", "15:50"), ("1", "16:40")]),
    "T12": ("THU", [("39", "17:00"), ("1", "18:20")]),
    "T13": ("THU", [("42", "17:30"), ("33", "18:10")]),
    "T14": ("THU", [("33", "18:20"), ("1", "19:10")]),
}
LIRR_STOPS = {
    "237": ("Penn Station", 40.750588, -73.993584),
    "141": ("Montauk", 41.047225, -71.953972),
}
LIRR_TRIPS = {
    "L1": ("WED", [("237", "07:00"), ("141", "10:00")]),
    "L2": ("WED", [("141", "15:00"), ("237", "18:00")]),
    "L3": ("WED", [("141", "17:00"), ("237", "20:00")]),
}


def make_zip(stops, trips):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("stops.txt", "stop_id,stop_name,stop_lat,stop_lon,stop_url\n" + "".join(
            f"{sid},{n},{lat},{lon},https://new.mta.info/stations/{sid}\n" for sid, (n, lat, lon) in stops.items()))
        z.writestr("routes.txt", "route_id,route_long_name\nR,Hudson\n")
        z.writestr("calendar_dates.txt", "service_id,date,exception_type\nWED,20261209,1\nOTHER,20261210,1\nTHU,20261210,1\n")
        z.writestr("trips.txt", "route_id,service_id,trip_id,trip_headsign,trip_short_name\n" + "".join(
            f"R,{svc},{tid},End,{tid}\n" for tid, (svc, _) in trips.items()))
        rows = []
        for tid, (_, st) in trips.items():
            for i, (sid, t) in enumerate(st, 1):
                rows.append(f"{tid},{t}:00,{t}:00,{sid},{i},0,0\n")
        z.writestr("stop_times.txt", "trip_id,arrival_time,departure_time,stop_id,stop_sequence,pickup_type,drop_off_type\n" + "".join(rows))
    return buf.getvalue()


def make_transit():
    t = transit.Transit([
        transit.Feed("MNR", make_zip(MNR_STOPS, MNR_TRIPS), today=TODAY),
        transit.Feed("LIRR", make_zip(LIRR_STOPS, LIRR_TRIPS), today=TODAY),
    ])
    t.loaded_on = TODAY.isoformat()
    return t
