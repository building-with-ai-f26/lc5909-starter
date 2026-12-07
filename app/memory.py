"""Preference memory in Supabase, keyed by an anonymous user ID.

What is stored (tables in SECURITY.md):
  tt_users     id (random UUID from the user's cookie), prefs {origin, length, unit}
  tt_searches  the last MAX_SEARCHES searches: text, starting station, trip length, date

The browser never talks to Supabase. Only this server does, with SUPABASE_SECRET_KEY, which stays
in .env / the Render dashboard. Row Level Security is on with no policies, so the public API refuses
everyone else. Without SUPABASE_URL and SUPABASE_SECRET_KEY, memory is simply off.
"""

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

MAX_SEARCHES = 10
TIMEOUT = 6
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
UNITS = ("F", "C")
UUID_ANY_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")  # trip IDs from Postgres


class StoreError(Exception):
    """Supabase could not be reached or refused the request."""


def configured():
    return bool(os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SECRET_KEY"))


def request(method, table, params=None, body=None, prefer=None):
    """One call to the Supabase REST API (PostgREST). Returns the decoded JSON, or None."""
    base = os.environ.get("SUPABASE_URL", "").rstrip("/")
    key = os.environ.get("SUPABASE_SECRET_KEY", "")
    if not base.startswith("https://") or not key:
        raise StoreError("Supabase is not configured.")
    headers = {"apikey": key, "Content-Type": "application/json"}
    if key.startswith("eyJ"):  # legacy service_role JWT; new sb_secret_ keys go in apikey only
        headers["Authorization"] = f"Bearer {key}"
    if prefer:
        headers["Prefer"] = prefer
    url = f"{base}/rest/v1/{table}" + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, method=method, headers=headers,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            raw = r.read()
        return json.loads(raw) if raw else None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        raise StoreError(f"Supabase request failed: {getattr(e, 'code', '') or type(e).__name__}") from e


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def clean_prefs(raw, valid_origin):
    """Keep only known preference keys with valid values; anything else is dropped."""
    out = {}
    if not isinstance(raw, dict):
        return out
    if isinstance(raw.get("origin"), str) and valid_origin(raw["origin"]):
        out["origin"] = raw["origin"]
    if raw.get("length") in ("any", "day", "overnight"):
        out["length"] = raw["length"]
    if raw.get("unit") in UNITS:
        out["unit"] = raw["unit"]
    return out


def ensure_user(uid):
    request("POST", "tt_users", body={"id": uid}, prefer="resolution=ignore-duplicates,return=minimal")


def load(uid):
    """{"prefs": {...}, "searches": [...], "trips": [...]} for this user (empty for a new one)."""
    users = request("GET", "tt_users", {"id": f"eq.{uid}", "select": "prefs"}) or []
    searches = request("GET", "tt_searches", {
        "user_id": f"eq.{uid}", "select": "text,origin,length,trip_date,created_at",
        "order": "created_at.desc", "limit": str(MAX_SEARCHES)}) or []
    trips = request("GET", "tt_trips", {
        "user_id": f"eq.{uid}", "select": "id,place_name,trip_date,plan,tt_reviews(id)",
        "order": "created_at.desc", "limit": str(MAX_TRIPS)}) or []
    for t in trips:
        t["reviewed"] = bool(t.pop("tt_reviews", None))
    return {"prefs": users[0]["prefs"] if users else {}, "searches": searches, "trips": trips}


# ---- Trips and reviews (prototype). A review checks what TrailTrain promised against what happened.
MAX_TRIPS = 10
ANSWERS = {
    "trains": ("as_planned", "late", "missed", "cancelled"),
    "open": ("open", "closed", "different_hours", "not_checked"),
    "leave_by": ("too_early", "right", "too_tight"),
    "cost": ("close", "higher", "lower", "not_sure"),
}
PLAN_KEYS = ("place_name", "town", "trip_date", "station", "train_out", "leave_by", "train_home", "hours", "cost_total", "nights",
             "about", "photo", "lat", "lon", "visit_minutes")
OPTIONAL_ANSWERS = {"stay": {"under_1h": 45, "1_2h": 90, "2_4h": 180, "4h_plus": 300}}  # "How long did you stay?"
PHOTO_PREFIXES = ("https://upload.wikimedia.org/", "https://thumb.wikimedia.org/")  # Wikimedia Commons only


def place_key(name):
    return " ".join(re.findall(r"[a-z0-9]+", (name or "").lower()))[:120]


def clean_trip(raw):
    """The plan summary the page sends with "I'm going". Only known keys, short strings; else None."""
    if not isinstance(raw, dict):
        return None
    out = {}
    for k in PLAN_KEYS:
        v = raw.get(k)
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, (int, float)) and k in ("cost_total", "nights"):
            out[k] = max(0, min(int(v), 10000))
        elif isinstance(v, (int, float)) and k == "visit_minutes":
            out[k] = max(30, min(int(v), 720))
        elif isinstance(v, (int, float)) and k in ("lat", "lon"):
            if (k == "lat" and 39 <= v <= 43) or (k == "lon" and -76 <= v <= -71):  # around New York only
                out[k] = round(float(v), 5)
        elif k == "photo":
            if isinstance(v, str) and v.startswith(PHOTO_PREFIXES) and len(v) <= 400 and '"' not in v:
                out[k] = v
        elif k == "about" and isinstance(v, str) and v.strip():
            out[k] = v.strip()[:200]
        elif isinstance(v, str) and v.strip():
            out[k] = v.strip()[:120]
    name, day = out.get("place_name"), out.get("trip_date", "")
    if not name or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return None
    return out


def save_trip(uid, plan):
    ensure_user(uid)
    rows = request("POST", "tt_trips", body={"user_id": uid, "place_name": plan["place_name"],
                                             "place_key": place_key(plan["place_name"]), "trip_date": plan["trip_date"],
                                             "plan": plan}, prefer="return=representation") or []
    return rows[0]["id"] if rows else None


def clean_review(raw):
    """Validated review fields, or None. Every answer must be one of the allowed values."""
    if not isinstance(raw, dict):
        return None
    answers = raw.get("answers")
    if not isinstance(answers, dict) or any(answers.get(k) not in v for k, v in ANSWERS.items()):
        return None
    stars = [raw.get(k) for k in ("match", "overall")]
    if not all(isinstance(x, int) and not isinstance(x, bool) and 1 <= x <= 5 for x in stars):
        return None
    text = raw.get("text") or ""
    if not isinstance(text, str):
        return None
    kept = {k: answers[k] for k in ANSWERS}
    for k, allowed in OPTIONAL_ANSWERS.items():
        if k in answers:
            if answers[k] not in allowed:
                return None
            kept[k] = answers[k]
    return {"answers": kept, "match": stars[0], "overall": stars[1],
            "text": text.strip()[:1000], "public": raw.get("public") is True}


def save_review(uid, trip_id, review):
    """Only the trip's owner can review it, once (a second review replaces the first)."""
    trips = request("GET", "tt_trips", {"id": f"eq.{trip_id}", "user_id": f"eq.{uid}", "select": "id,place_key"}) or []
    if not trips:
        return False
    request("POST", "tt_reviews", body=dict(review, trip_id=trip_id, user_id=uid, place_key=trips[0]["place_key"]),
            prefer="resolution=merge-duplicates,return=minimal", params={"on_conflict": "trip_id"})
    return True


def public_reviews(name, limit=5):
    """What other users may see for a place: no IDs, only the month of the trip."""
    rows = request("GET", "tt_reviews", {
        "place_key": f"eq.{place_key(name)}", "public": "eq.true",
        "select": "answers,match,overall,text,created_at,tt_trips(trip_date)",
        "order": "created_at.desc", "limit": str(limit)}) or []
    out = []
    for r in rows:
        day = (r.pop("tt_trips", None) or {}).get("trip_date") or ""
        out.append({"answers": r["answers"], "match": r["match"], "overall": r["overall"], "text": r["text"],
                    "month": day[:7]})
    return out


def stats(rows):
    """Accuracy of what TrailTrain promised, from reviews: share of 'as planned' answers per question."""
    n = len(rows)
    if not n:
        return {"reviews": 0}
    def share(key, good, skip=()):
        vals = [r["answers"].get(key) for r in rows if r["answers"].get(key) not in skip]
        return round(100 * sum(v == good for v in vals) / len(vals)) if vals else None
    return {"reviews": n,
            "trains_as_planned": share("trains", "as_planned"),
            "open_as_shown": share("open", "open", skip=("not_checked",)),
            "leave_by_right": share("leave_by", "right"),
            "cost_close": share("cost", "close", skip=("not_sure",)),
            "avg_overall": round(sum(r["overall"] for r in rows) / n, 1),
            "avg_match": round(sum(r["match"] for r in rows) / n, 1)}


def popular(limit=6, scan=500, today=None):
    """Where people went recently: saved trips grouped by place. Only counts and averages, never who went.
    Stay = the average 'How long did you stay?' from reviews, else the planned visit length.
    week = how many different people had a trip there in the last 7 days (trip date, up to today)."""
    today = today or datetime.now(timezone.utc).date()
    week_from = (today - timedelta(days=6)).isoformat()
    rows = request("GET", "tt_trips", {"select": "user_id,place_key,place_name,trip_date,plan,created_at,tt_reviews(answers)",
                                       "order": "created_at.desc", "limit": str(scan)}) or []
    places = {}
    for r in rows:
        p = places.setdefault(r["place_key"], {"name": r["place_name"], "trips": 0, "stays": [], "planned": [], "week": set(),
                                               "about": None, "photo": None, "town": None, "last": r["created_at"]})
        p["trips"] += 1
        if week_from <= (r.get("trip_date") or "") <= today.isoformat():
            p["week"].add(r.get("user_id"))  # used only to count people; never returned
        plan = r.get("plan") or {}
        for k in ("about", "photo", "town"):
            p[k] = p[k] or plan.get(k)
        if plan.get("visit_minutes"):
            p["planned"].append(plan["visit_minutes"])
        for rev in r.get("tt_reviews") or []:
            stay = OPTIONAL_ANSWERS["stay"].get((rev.get("answers") or {}).get("stay"))
            if stay:
                p["stays"].append(stay)
    out = []
    for p in places.values():
        mins = p["stays"] or p["planned"]
        out.append({"name": p["name"], "town": p["town"], "about": p["about"], "photo": p["photo"], "travelers": p["trips"],
                    "travelers_week": len(p["week"]),
                    "stay_minutes": round(sum(mins) / len(mins)) if mins else None,
                    "stay_source": "reviews" if p["stays"] else ("planned" if p["planned"] else None), "last": p["last"]})
    out.sort(key=lambda x: (x["travelers"], x["last"]), reverse=True)  # most travelers, then most recent
    return out[:limit]


def all_review_answers(limit=1000):
    return request("GET", "tt_reviews", {"select": "answers,match,overall", "limit": str(limit)}) or []


def save_prefs(uid, prefs):
    request("POST", "tt_users", body={"id": uid, "prefs": prefs, "updated_at": now_iso()},
            prefer="resolution=merge-duplicates,return=minimal")


def add_search(uid, text, origin, length, trip_date):
    """Remember one search, then keep only the newest MAX_SEARCHES for this user."""
    ensure_user(uid)
    request("POST", "tt_searches", body={"user_id": uid, "text": text[:500], "origin": origin, "length": length,
                                         "trip_date": trip_date}, prefer="return=minimal")
    older = request("GET", "tt_searches", {"user_id": f"eq.{uid}", "select": "id", "order": "created_at.desc",
                                           "offset": str(MAX_SEARCHES), "limit": "1"}) or []
    if older:
        request("DELETE", "tt_searches", {"user_id": f"eq.{uid}", "id": f"lte.{older[0]['id']}"})


def forget(uid):
    """Delete everything stored for this user (searches go with it: ON DELETE CASCADE)."""
    request("DELETE", "tt_users", {"id": f"eq.{uid}"})
