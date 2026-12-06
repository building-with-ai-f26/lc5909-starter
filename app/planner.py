"""TrailTrain planner: turns a route timetable + one traveler's inputs into a plan.

Rules only, no AI model: every time in the plan comes from route.json,
so each line can be traced to its source.
"""


def to_min(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def to_hhmm(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _source(route, train_id=None):
    src = f"{route['data_source']} · data date {route['data_date']}"
    if train_id:
        src = f"{train_id} · " + src
    return src


def make_plan(route, traveler, earliest_departure="08:30", home_by=None):
    """Build a plan for one traveler.

    traveler: {"station", "fitness", "budget"}
    home_by: optional "HH:MM"; only adds a warning, never changes the trains
    Returns a dict; "ok" is False when no plan fits.
    """
    walk = route["walk_station_to_trailhead_min"]
    buffer = route["safety_buffer_min"]
    sunset = to_min(route["sunset"])
    dest = route["destination"]
    station = traveler["station"]
    hike = route["hike_minutes"][traveler["fitness"]]

    warnings = []
    fare = 2 * route["fares_one_way"][station]
    if traveler["budget"] < fare:
        warnings.append(f"Your budget ${traveler['budget']:.0f} is below the round-trip fare ${fare:.0f}.")

    # 1. Outbound trains that leave after the earliest departure and still
    #    get the traveler off the trail before sunset.
    candidates = []
    for t in route["outbound"]:
        board = to_min(t["stops"][station])
        if board < to_min(earliest_departure):
            continue
        arrive = to_min(t["stops"][dest])
        trail_start = arrive + walk
        trail_end = trail_start + hike
        if trail_end > sunset - buffer:
            continue
        candidates.append((board, t, arrive, trail_start, trail_end))
    candidates.sort(key=lambda c: c[0])

    if not candidates:
        return {
            "ok": False,
            "reason": "No train gets you off the trail before sunset. Try an earlier start or a shorter hike.",
            "warnings": warnings,
        }

    # 2. Work back from the last train home.
    last_return = route["return"][-1]
    latest_by_train = to_min(last_return["stops"][dest]) - walk - buffer
    latest_by_sunset = sunset - buffer
    latest_off_trail = min(latest_by_train, latest_by_sunset)
    binding = "sunset" if latest_by_sunset <= latest_by_train else "last train"

    def build_option(c):
        board, t, arrive, trail_start, trail_end = c
        ready = trail_end + walk
        ret = next((r for r in route["return"] if to_min(r["stops"][dest]) >= ready), None)
        return {
            "train": t["id"],
            "station": station,
            "board": to_hhmm(board),
            "arrive": to_hhmm(arrive),
            "trail_start": to_hhmm(trail_start),
            "trail_end": to_hhmm(trail_end),
            "return_train": ret["id"] if ret else None,
            "return_departs": ret["stops"][dest] if ret else None,
            "home": ret["stops"][station] if ret else None,
            "source": _source(route, t["id"]),
        }

    main = build_option(candidates[0])
    backup = build_option(candidates[1]) if len(candidates) > 1 else None

    if home_by and main["home"] and to_min(main["home"]) > to_min(home_by):
        warnings.append(f"You get back to {station} at {main['home']}, after your home-by time {home_by}.")

    return {
        "ok": True,
        "route": route["name"],
        "hike_minutes": hike,
        "main": main,
        "backup": backup,
        "last_train_home": last_return["stops"][dest],
        "last_train_id": last_return["id"],
        "latest_off_trail": to_hhmm(latest_off_trail),
        "latest_off_trail_reason": binding,
        "sunset": route["sunset"],
        "warnings": warnings,
        "data_status": route["data_status"],
        "source": _source(route),
    }
