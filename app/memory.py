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
from datetime import datetime, timezone

MAX_SEARCHES = 10
TIMEOUT = 6
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
UNITS = ("F", "C")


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
    """{"prefs": {...}, "searches": [...]} for this user (empty for a new one)."""
    users = request("GET", "tt_users", {"id": f"eq.{uid}", "select": "prefs"}) or []
    searches = request("GET", "tt_searches", {
        "user_id": f"eq.{uid}", "select": "text,origin,length,trip_date,created_at",
        "order": "created_at.desc", "limit": str(MAX_SEARCHES)}) or []
    return {"prefs": users[0]["prefs"] if users else {}, "searches": searches}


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
