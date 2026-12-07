"""Security checks: the rate limit stops a burst of 30 calls, bad input is refused.

Starts the real server on a free local port with the fake timetable and a
stubbed agent (no network beyond localhost, no AI cost).
Run from the repo root:  python3 -m unittest discover tests
"""

import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from gtfs_fixture import make_transit

import server

SEARCH = {"text": "farm with animals", "origin": "MNR:1"}


def call(base, path, body=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


class SecurityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        cls._real_search = server.agent.search
        server.agent.search = lambda text, origin, t, **kw: {"results": [], "rejected": []}  # no network, no cost
        server.TRANSIT["data"] = make_transit()
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        server.agent.search = cls._real_search
        server.TRANSIT["data"] = None
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        server.HITS.clear()

    def test_30_search_calls_hit_rate_limit(self):
        codes = [call(self.base, "/api/search", SEARCH) for _ in range(30)]
        self.assertEqual(codes[:5], [200] * 5)  # each search is one AI call
        self.assertEqual(codes[5:], [429] * 25)

    def test_oversized_and_non_object_bodies_refused(self):
        self.assertEqual(call(self.base, "/api/search", raw=b"x" * 20_000), 400)
        self.assertEqual(call(self.base, "/api/search", [1, 2]), 400)

    def test_bad_search_fields_refused(self):
        self.assertEqual(call(self.base, "/api/search", dict(SEARCH, text="  ")), 400)
        self.assertEqual(call(self.base, "/api/search", dict(SEARCH, origin="MNR:999")), 400)
        self.assertEqual(call(self.base, "/api/search", dict(SEARCH, date="2001-01-01")), 400)
        self.assertEqual(call(self.base, "/api/search", dict(SEARCH, length="week")), 400)

    def test_bad_latest_departure_refused(self):
        self.assertEqual(call(self.base, "/api/search", dict(SEARCH, latest="25:00")), 400)
        self.assertEqual(call(self.base, "/api/search", dict(SEARCH, latest="9am")), 400)
        self.assertEqual(call(self.base, "/api/search", dict(SEARCH, latest="09:30")), 200)

    def test_bad_exclude_list_refused(self):
        self.assertEqual(call(self.base, "/api/search", dict(SEARCH, exclude="Stone Barns")), 400)
        self.assertEqual(call(self.base, "/api/search", dict(SEARCH, exclude=["x"] * 51)), 400)
        self.assertEqual(call(self.base, "/api/search", dict(SEARCH, exclude=["x" * 101])), 400)
        self.assertEqual(call(self.base, "/api/search", dict(SEARCH, exclude=[1])), 400)

    def test_stations_list(self):
        self.assertEqual(call(self.base, "/api/stations"), 200)

    def test_removed_endpoints_are_404(self):
        for path in ("/api/plan", "/api/parse", "/api/trips"):
            self.assertEqual(call(self.base, path, {}), 404)


if __name__ == "__main__":
    unittest.main()


class StopTest(unittest.TestCase):
    """The Stop button closes the connection; the server must then skip the paid fallback AI call."""

    def test_client_gone_detects_a_closed_connection(self):
        import socket
        a, b = socket.socketpair()
        self.assertFalse(server.client_gone(a))   # open and idle
        b.sendall(b"x")
        self.assertFalse(server.client_gone(a))   # open with unread data
        a.recv(1)
        b.close()
        self.assertTrue(server.client_gone(a))    # closed by the other side
        a.close()

    def test_stopped_search_skips_the_fallback_ai_call(self):
        import socket
        seen, closed, done = {}, threading.Event(), threading.Event()

        def fake_search(text, origin, t, may_retry=None, **kw):
            closed.wait(5)
            seen["may_retry"] = may_retry()   # what the agent would get before a second AI call
            done.set()
            return {"results": [], "rejected": []}

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        saved = server.agent.search
        server.agent.search, server.TRANSIT["data"] = fake_search, make_transit()
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            body = json.dumps(SEARCH).encode()
            s = socket.create_connection(httpd.server_address)
            s.sendall(b"POST /api/search HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                      + f"Content-Length: {len(body)}\r\nX-Forwarded-For: 10.9.9.9\r\n\r\n".encode() + body)
            s.close()        # the user pressed Stop
            closed.set()
            self.assertTrue(done.wait(5))
            self.assertFalse(seen["may_retry"])
        finally:
            server.agent.search = saved
            server.TRANSIT["data"] = None
            httpd.shutdown()


class StreamTest(unittest.TestCase):
    """POST /api/search with "stream": true answers NDJSON lines; the last one is "done" or "error"."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def setUp(self):
        server.HITS.clear()
        self._search = server.agent.search
        server.TRANSIT["data"] = make_transit()

    def tearDown(self):
        server.agent.search = self._search
        server.TRANSIT["data"] = None

    def lines(self):
        req = urllib.request.Request(self.base + "/api/search", data=json.dumps(dict(SEARCH, stream=True)).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertIn("ndjson", r.headers["Content-Type"])
            return [json.loads(x) for x in r.read().decode().splitlines() if x.strip()]

    def test_events_then_done(self):
        def fake(text, origin, t, on_event=None, **kw):
            on_event("status", "Reading what you want…")
            on_event("meta", {"date": "2026-12-09"})
            on_event("result", {"rank": 0, "result": {"name": "A"}})
            return {"results": [{"name": "A"}], "rejected": [], "date": "2026-12-09"}
        server.agent.search = fake
        got = self.lines()
        self.assertEqual([x["type"] for x in got], ["status", "meta", "result", "done"])
        self.assertEqual(got[-1]["data"]["results"], [{"name": "A"}])

    def test_ai_error_is_the_last_line(self):
        def fake(text, origin, t, on_event=None, **kw):
            on_event("status", "Reading what you want…")
            raise server.llm.LLMError("The AI service is out of credit (OpenRouter HTTP 402).")
        server.agent.search = fake
        got = self.lines()
        self.assertEqual(got[-1]["type"], "error")
        self.assertEqual(got[-1]["status"], 502)
        self.assertIn("402", got[-1]["error"])
