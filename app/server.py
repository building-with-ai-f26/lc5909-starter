"""TrailTrain local prototype server (Python standard library only).

Run:  python3 app/server.py   then open http://localhost:8000
No database: each search is computed on request. Only an in-memory cache of AI replies (llm.py) is kept.
At startup (and once a day) it downloads the MTA timetables; until that
finishes, /api/search answers 503 "loading".
"""

import json
import os
import re
import uuid
from http.cookies import SimpleCookie
import socket
import threading
import time
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from collections import deque
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import agent
import llm
import memory
import places as places_mod
import transit

HERE = Path(__file__).parent
INDEX = (HERE / "static" / "index.html").read_bytes()
PORT = int(os.environ.get("PORT", "8000"))  # hosts like Render set PORT
HOST = os.environ.get("HOST", "127.0.0.1")  # set HOST=0.0.0.0 when deployed

# Abuse limits (see SECURITY.md). No database, so these are per server process.
MAX_BODY_BYTES = 10_000
RATE_LIMITS = {"search": (5, 60),   # bucket: (requests, per seconds) per client IP; each search = 1 AI call
               "memory": (30, 60)}  # saving preferences / forgetting: Supabase writes, no AI
COOKIE = "tt_uid"                     # anonymous user ID (random UUID), HttpOnly: page scripts can't read it
COOKIE_AGE = 365 * 24 * 3600
PARSE_DAILY_CAP = int(os.environ.get("PARSE_DAILY_CAP", "200"))  # AI calls per day, all users; caps OpenRouter spend
REFRESH_SEC = 24 * 3600
llm.load_env()

TRANSIT = {"data": None, "error": None}  # filled by load_loop()


def load_loop():
    """Download both MTA timetables now, then refresh once a day."""
    while True:
        try:
            TRANSIT["data"] = transit.Transit.download()
            TRANSIT["error"] = None
            print("MTA timetables loaded")
        except Exception as e:  # keep serving the last good copy
            TRANSIT["error"] = str(e)
            print("MTA timetable download failed:", e)
            time.sleep(300)
            continue
        time.sleep(REFRESH_SEC)

HITS = {}  # (bucket, ip) -> deque of request times
PARSE_DAY = {"day": None, "count": 0}
RATE_LOCK = threading.Lock()


def rate_limited(bucket, ip, now=None):
    """True if this IP used up its requests for this bucket in the time window."""
    now = time.time() if now is None else now
    limit, window = RATE_LIMITS[bucket]
    with RATE_LOCK:
        q = HITS.setdefault((bucket, ip), deque())
        while q and q[0] <= now - window:
            q.popleft()
        if len(q) >= limit:
            return True
        q.append(now)
        if len(HITS) > 10_000:  # forget idle IPs so the table cannot grow forever
            for k in [k for k, v in HITS.items() if not v or v[-1] <= now - 3600]:
                del HITS[k]
        return False


def parse_budget_left():
    """Global daily cap on LLM calls, whatever IP they come from."""
    today = time.strftime("%Y-%m-%d")
    with RATE_LOCK:
        if PARSE_DAY["day"] != today:
            PARSE_DAY.update(day=today, count=0)
        if PARSE_DAY["count"] >= PARSE_DAILY_CAP:
            return False
        PARSE_DAY["count"] += 1
        return True


def client_gone(sock):
    """True if the browser has closed the connection (e.g. the user pressed Stop).
    Peeks without blocking: a closed socket reads b"", an open idle one has nothing to read."""
    try:
        sock.setblocking(False)
        return sock.recv(1, socket.MSG_PEEK) == b""
    except (BlockingIOError, InterruptedError):
        return False
    except OSError:
        return True
    finally:
        try:
            sock.setblocking(True)
        except OSError:
            pass


# Demo cards for the home page until at least POPULAR_MIN_REAL places have real trips. The names are ours;
# the photo and description are real (Wikipedia / Wikimedia Commons), fetched once a day. "Typical visit" is
# TrailTrain's own planning guess, and the page labels these cards "Demo".
POPULAR_MIN_REAL = 3
DEMO_PLACES = [("Stone Barns Center for Food & Agriculture", "Pocantico Hills, NY", 180),
               ("Storm King Art Center", "New Windsor, NY", 240),
               ("Cold Spring, New York", "Cold Spring, NY", 210),
               ("Dia Beacon", "Beacon, NY", 180),
               ("Wave Hill", "Bronx, NY", 120),
               ("Jones Beach State Park", "Wantagh, NY", 180)]
_demo = {"at": 0, "places": []}
_demo_lock = threading.Lock()


def first_sentence(text):
    """First sentence, not cut at abbreviations like "U.S." or initials."""
    if not text:
        return None
    m = re.search(r"(?<![A-Z])(?<!\b[A-Z][a-z])\.\s", text)
    return text[:m.start() + 1] if m else text


def demo_places():
    with _demo_lock:
        if _demo["places"] and time.time() - _demo["at"] < 24 * 3600:
            return _demo["places"]
    out = []
    try:
        wiki = places_mod.wikipedia([t for t, _, _ in DEMO_PLACES])
    except Exception:
        wiki = {}
    for title, town, minutes in DEMO_PLACES:
        w = wiki.get(title)
        photo = None
        if w:
            try:
                ph = places_mod.commons_photos(w["lat"], w["lon"], w["lead_file"], limit=1)
                photo = ph[0]["url"] if ph else None
            except Exception:
                photo = None
        about = (w or {}).get("summary") or ""
        about = first_sentence(about)
        out.append({"name": (w or {}).get("title") or title, "town": town, "about": about[:200] if about else None,
                    "photo": photo, "travelers": None, "stay_minutes": minutes, "stay_source": "typical", "demo": True})
    with _demo_lock:
        if any(p["photo"] for p in out):  # only cache a good result
            _demo.update(at=time.time(), places=out)
    return out


def remember_search(uid, text, origin, length, trip_date):
    """Add a search to the user's history (runs in the background; a failure only loses that entry)."""
    try:
        memory.add_search(uid, text, origin, length, trip_date)
    except memory.StoreError as e:
        print("Could not save search history:", e)


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if status == 429:
            self.send_header("Retry-After", "60")
        cookie, self._set_cookie = getattr(self, "_set_cookie", None), None
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the browser stopped waiting (Stop button or closed tab); nothing to send to

    def _client_ip(self):
        # Behind Render's proxy the real client is the first X-Forwarded-For entry.
        # A client can fake this header; PARSE_DAILY_CAP still bounds spend (SECURITY.md).
        fwd = self.headers.get("X-Forwarded-For", "")
        return fwd.split(",")[0].strip() or self.client_address[0]

    def _stream_search(self, text, origin, t, kwargs, uid, length):
        """Answer as NDJSON (one JSON object per line) so the page can show progress and the first card early:
        {"type": "status"|"meta"|"result"|"done"|"error", ...}. The last line is "done" (the full answer) or "error"."""
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Accel-Buffering", "no")  # ask proxies not to hold the stream back
        self.end_headers()
        lock = threading.Lock()

        def write(obj):
            with lock:
                try:
                    self.wfile.write((json.dumps(obj) + "\n").encode())
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the user stopped the search

        try:
            result = agent.search(text, origin, t, on_event=lambda kind, data: write({"type": kind, "data": data}), **kwargs)
        except llm.LLMError as e:
            return write({"type": "error", "status": 503 if "OPENROUTER_API_KEY" in str(e) else 502, "error": str(e)})
        except Exception:
            return write({"type": "error", "status": 500, "error": "Something went wrong. Please try again."})
        if uid:
            threading.Thread(target=remember_search, daemon=True,
                             args=(uid, text, origin, length, result.get("date"))).start()
        write({"type": "done", "data": result})
        self.close_connection = True

    def _uid(self, create=False):
        """The anonymous user ID from the cookie. Only a well-formed UUID is accepted; with create=True a
        new one is issued. The ID is never taken from the request body."""
        c = SimpleCookie()
        try:
            c.load(self.headers.get("Cookie", ""))
        except Exception:
            pass
        uid = c[COOKIE].value if COOKIE in c else ""
        if memory.UUID_RE.match(uid):
            return uid
        if not create:
            return None
        uid = str(uuid.uuid4())
        self._set_cookie = self._cookie(uid, COOKIE_AGE)
        return uid

    def _cookie(self, value, age):
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto", "") == "https" else ""
        return f"{COOKIE}={value}; Max-Age={age}; Path=/; HttpOnly; SameSite=Lax{secure}"

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY_BYTES:
            raise ValueError("too large")
        body = json.loads(self.rfile.read(n) or b"{}")
        if not isinstance(body, dict):
            raise ValueError("not an object")
        return body

    def do_GET(self):
        parts = urlparse(self.path).path.strip("/").split("/")
        if parts == [""]:
            return self._send(200, INDEX, "text/html; charset=utf-8")
        if parts == ["api", "stations"]:
            t = TRANSIT["data"]
            if not t:
                return self._send(503, {"error": "Loading the MTA timetable, try again in a few seconds."})
            return self._send(200, {"stations": [
                {k: s[k] for k in ("id", "name", "agency", "lat", "lon")} for s in t.origins()
            ], "loaded_on": t.loaded_on})
        if parts == ["api", "me"]:
            uid = self._uid(create=True)
            if not memory.configured():
                return self._send(200, {"memory": False, "prefs": {}, "searches": []})
            try:
                return self._send(200, dict(memory.load(uid), memory=True))
            except memory.StoreError:
                return self._send(200, {"memory": False, "prefs": {}, "searches": [], "error": "Memory is unavailable."})
        if parts == ["api", "reviews"]:  # public reviews of one place, plus their accuracy numbers
            if rate_limited("memory", self._client_ip()):
                return self._send(429, {"error": "Too many requests. Wait a minute and try again."})
            name = (parse_qs(urlparse(self.path).query).get("place") or [""])[0][:120]
            if not name.strip() or not memory.configured():
                return self._send(200, {"reviews": [], "stats": {"reviews": 0}})
            try:
                rows = memory.public_reviews(name, limit=20)
            except memory.StoreError:
                return self._send(200, {"reviews": [], "stats": {"reviews": 0}})
            return self._send(200, {"reviews": rows[:5], "stats": memory.stats(rows)})
        if parts == ["api", "popular"]:  # "where people went recently" on the home page
            real = []
            if memory.configured():
                try:
                    real = memory.popular()
                except memory.StoreError:
                    real = []
            if len(real) >= POPULAR_MIN_REAL:
                return self._send(200, {"places": real, "demo": False})
            return self._send(200, {"places": demo_places(), "demo": True})
        if parts == ["api", "stats"]:  # accuracy of TrailTrain across all reviews (public or not, no text)
            if not memory.configured():
                return self._send(200, {"reviews": 0})
            try:
                return self._send(200, memory.stats(memory.all_review_answers()))
            except memory.StoreError:
                return self._send(200, {"reviews": 0})
        self._send(404, {"error": "Not found"})

    def do_POST(self):
        parts = urlparse(self.path).path.strip("/").split("/")
        ip = self._client_ip()
        bucket = "search" if parts == ["api", "search"] else "memory"
        if rate_limited(bucket, ip):
            return self._send(429, {"error": "Too many requests. Wait a minute and try again."})
        try:
            body = self._body()
        except ValueError:  # includes JSONDecodeError and a bad Content-Length
            self.close_connection = True
            return self._send(400, {"error": "Invalid request body"})

        if parts == ["api", "search"]:
            text = str(body.get("text") or "").strip()[:500]
            if not text:
                return self._send(400, {"error": "Type what kind of day trip you want first."})
            t = TRANSIT["data"]
            if not t:
                return self._send(503, {"error": "Loading the MTA timetable, try again in a few seconds."})
            origin = str(body.get("origin") or "")
            if not t.stop(origin):
                return self._send(400, {"error": "Pick a starting station."})
            day = None
            if body.get("date"):
                try:
                    day = date.fromisoformat(str(body["date"])[:10])
                except ValueError:
                    return self._send(400, {"error": "Invalid date."})
                today = agent.now_ny().date()
                if not today <= day <= today + timedelta(days=transit.DAYS_AHEAD - 1):
                    return self._send(400, {"error": f"Pick a date in the next {transit.DAYS_AHEAD} days."})
            length = str(body.get("length") or "any")
            if length not in agent.LENGTHS:
                return self._send(400, {"error": "Invalid trip length."})
            latest = body.get("latest") or None
            if latest is not None and not (isinstance(latest, str) and llm.TIME_RE.match(latest)):
                return self._send(400, {"error": "Invalid latest departure time (use HH:MM)."})
            exclude = body.get("exclude") or []
            if (not isinstance(exclude, list) or len(exclude) > llm.MAX_AVOID
                    or not all(isinstance(n, str) and 0 < len(n) <= 100 for n in exclude)):
                return self._send(400, {"error": "Invalid list of places already shown."})
            if not parse_budget_left():
                return self._send(429, {"error": "Daily AI limit reached. Try again tomorrow."})
            kwargs = dict(day=day, length=length, exclude=exclude, latest=latest,
                          # no fallback AI call if the user already pressed Stop: it would cost money for nothing
                          may_retry=lambda: not client_gone(self.connection) and parse_budget_left())
            uid = self._uid()
            remember = uid and memory.configured() and not exclude  # a new search, not "show different places"
            if body.get("stream") is True:
                return self._stream_search(text, origin, t, kwargs, uid if remember else None, length)
            try:
                result = agent.search(text, origin, t, **kwargs)
            except llm.LLMError as e:
                status = 503 if "OPENROUTER_API_KEY" in str(e) else 502
                return self._send(status, {"error": str(e)})
            if remember:
                threading.Thread(target=remember_search, daemon=True,
                                 args=(uid, text, origin, length, result.get("date"))).start()
            return self._send(200, result)

        if parts == ["api", "prefs"]:
            uid = self._uid()
            if not uid or not memory.configured():
                return self._send(409, {"error": "Memory is off."})
            prefs = memory.clean_prefs(body.get("prefs"), lambda o: bool(TRANSIT["data"] and TRANSIT["data"].stop(o)))
            try:
                memory.save_prefs(uid, prefs)
            except memory.StoreError:
                return self._send(502, {"error": "Could not save. Try again later."})
            return self._send(200, {"prefs": prefs})

        if parts in (["api", "my-trips"], ["api", "reviews"]):
            uid = self._uid()
            if not uid or not memory.configured():
                return self._send(409, {"error": "Memory is off, so trips can't be saved."})
            try:
                if parts == ["api", "my-trips"]:
                    plan = memory.clean_trip(body.get("plan"))
                    if not plan:
                        return self._send(400, {"error": "Invalid trip."})
                    return self._send(200, {"id": memory.save_trip(uid, plan)})
                review, trip_id = memory.clean_review(body.get("review")), str(body.get("trip_id") or "")
                if not review or not memory.UUID_ANY_RE.match(trip_id):
                    return self._send(400, {"error": "Please answer every question."})
                if not memory.save_review(uid, trip_id, review):
                    return self._send(404, {"error": "Trip not found."})
                return self._send(200, {"saved": True, "public": review["public"]})
            except memory.StoreError:
                return self._send(502, {"error": "Could not save. Try again later."})

        if parts == ["api", "forget"]:
            uid = self._uid()
            if uid and memory.configured():
                try:
                    memory.forget(uid)
                except memory.StoreError:
                    return self._send(502, {"error": "Could not delete. Try again later."})
            self._set_cookie = self._cookie("", 0)  # drop the ID too; a new one is issued next visit
            return self._send(200, {"forgotten": True})

        self._send(404, {"error": "Not found"})

    def log_message(self, fmt, *args):
        pass  # keep the terminal quiet


if __name__ == "__main__":
    threading.Thread(target=load_loop, daemon=True).start()
    threading.Thread(target=demo_places, daemon=True).start()  # warm the home page's demo cards
    print(f"TrailTrain running at http://localhost:{PORT}")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
