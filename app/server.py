"""TrailTrain local prototype server (Python standard library only).

Run:  python3 app/server.py   then open http://localhost:8000
Stateless: each plan is computed on request and nothing is stored.
"""

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from collections import deque
from pathlib import Path
from urllib.parse import urlparse

import llm
import planner

HERE = Path(__file__).parent
ROUTE = json.loads((HERE / "data" / "route.json").read_text())
INDEX = (HERE / "static" / "index.html").read_bytes()
PORT = int(os.environ.get("PORT", "8000"))  # hosts like Render set PORT
HOST = os.environ.get("HOST", "127.0.0.1")  # set HOST=0.0.0.0 when deployed

# Abuse limits (see SECURITY.md). No database, so these are per server process.
MAX_BODY_BYTES = 10_000
RATE_LIMITS = {"plan": (10, 60), "parse": (5, 60)}  # bucket: (requests, per seconds) per client IP
PARSE_DAILY_CAP = int(os.environ.get("PARSE_DAILY_CAP", "200"))  # all users; caps OpenRouter spend
llm.load_env()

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
        self.end_headers()
        self.wfile.write(data)

    def _client_ip(self):
        # Behind Render's proxy the real client is the first X-Forwarded-For entry.
        # A client can fake this header; PARSE_DAILY_CAP still bounds spend (SECURITY.md).
        fwd = self.headers.get("X-Forwarded-For", "")
        return fwd.split(",")[0].strip() or self.client_address[0]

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
        if parts == ["api", "route"]:
            return self._send(200, {
                "name": ROUTE["name"], "stations": ROUTE["stations"],
                "fitness": list(ROUTE["hike_minutes"]), "data_status": ROUTE["data_status"],
            })
        self._send(404, {"error": "Not found"})

    def do_POST(self):
        parts = urlparse(self.path).path.strip("/").split("/")
        ip = self._client_ip()
        bucket = "parse" if parts == ["api", "parse"] else "plan"
        if rate_limited(bucket, ip):
            return self._send(429, {"error": "Too many requests. Wait a minute and try again."})
        try:
            body = self._body()
        except ValueError:  # includes JSONDecodeError and a bad Content-Length
            self.close_connection = True
            return self._send(400, {"error": "Invalid request body"})

        if parts == ["api", "parse"]:
            text = str(body.get("text") or "").strip()[:500]
            if not text:
                return self._send(400, {"error": "Describe your trip first."})
            if not parse_budget_left():
                return self._send(429, {"error": "Daily AI limit reached. Fill in the form by hand."})
            try:
                return self._send(200, llm.parse_trip_request(text, ROUTE))
            except llm.LLMError as e:
                status = 503 if "OPENROUTER_API_KEY" in str(e) else 502
                return self._send(status, {"error": str(e)})

        if parts == ["api", "plan"]:
            station, fitness = str(body.get("station")), str(body.get("fitness"))
            try:
                budget = float(body.get("budget"))
            except (TypeError, ValueError):
                budget = -1
            if station not in ROUTE["stations"] or fitness not in ROUTE["hike_minutes"] or budget < 0:
                return self._send(400, {"error": "Please fill in station, fitness, and budget."})
            dep = str(body.get("earliest_departure") or "")
            hb = str(body.get("home_by") or "")
            plan = planner.make_plan(
                ROUTE, {"station": station, "fitness": fitness, "budget": budget},
                dep if llm.TIME_RE.match(dep) else "08:30",
                hb if llm.TIME_RE.match(hb) else None,
            )
            return self._send(200, plan)

        self._send(404, {"error": "Not found"})

    def log_message(self, fmt, *args):
        pass  # keep the terminal quiet


if __name__ == "__main__":
    print(f"TrailTrain running at http://localhost:{PORT}")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
