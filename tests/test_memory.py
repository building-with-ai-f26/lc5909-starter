"""Preference memory: the Supabase client (memory.py) and the server endpoints that use it.
No network: urlopen and the memory functions are stubbed, and agent.search is stubbed (no AI calls).

Run from the repo root:  python3 -m unittest discover tests
"""

import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from gtfs_fixture import make_transit

import memory
import server

ENV = {"SUPABASE_URL": "https://example.supabase.co", "SUPABASE_SECRET_KEY": "sb_secret_test"}


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class ClientTest(unittest.TestCase):
    def setUp(self):
        self._env = {k: os.environ.get(k) for k in ENV}
        os.environ.update(ENV)
        self._urlopen = urllib.request.urlopen
        self.sent = []

        def fake(req, timeout=None):
            self.sent.append(req)
            return FakeResponse(b'[{"id": 42}]' if req.get_method() == "GET" else b"")
        urllib.request.urlopen = fake

    def tearDown(self):
        urllib.request.urlopen = self._urlopen
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_secret_key_goes_in_apikey_only_for_new_keys(self):
        memory.request("GET", "tt_users", {"id": "eq.x"})
        h = {k.lower(): v for k, v in self.sent[0].header_items()}
        self.assertEqual(h["apikey"], "sb_secret_test")
        self.assertNotIn("authorization", h)
        os.environ["SUPABASE_SECRET_KEY"] = "eyJlegacy"
        memory.request("GET", "tt_users")
        h = {k.lower(): v for k, v in self.sent[1].header_items()}
        self.assertEqual(h["authorization"], "Bearer eyJlegacy")

    def test_add_search_trims_to_the_newest(self):
        memory.add_search("u", "x" * 900, "MNR:1", "day", "2026-12-09")
        methods = [(r.get_method(), r.full_url.split("/rest/v1/")[1].split("?")[0]) for r in self.sent]
        self.assertEqual(methods, [("POST", "tt_users"), ("POST", "tt_searches"), ("GET", "tt_searches"),
                                   ("DELETE", "tt_searches")])
        self.assertEqual(len(json.loads(self.sent[1].data)["text"]), 500)
        self.assertIn("offset=10", self.sent[2].full_url)
        self.assertIn("id=lte.42", self.sent[3].full_url)

    def test_errors_become_store_errors(self):
        def boom(req, timeout=None):
            raise urllib.error.URLError("down")
        urllib.request.urlopen = boom
        with self.assertRaises(memory.StoreError):
            memory.load("u")

    def test_not_configured(self):
        os.environ.pop("SUPABASE_URL")
        self.assertFalse(memory.configured())
        with self.assertRaises(memory.StoreError):
            memory.request("GET", "tt_users")

    def test_clean_prefs_keeps_only_known_valid_values(self):
        ok = lambda o: o == "MNR:1"
        self.assertEqual(memory.clean_prefs({"origin": "MNR:1", "length": "overnight", "unit": "C", "admin": True}, ok),
                         {"origin": "MNR:1", "length": "overnight", "unit": "C"})
        self.assertEqual(memory.clean_prefs({"origin": "MNR:999", "length": "week", "unit": "K"}, ok), {})
        self.assertEqual(memory.clean_prefs("junk", ok), {})


def call(base, path, body=None, cookie=None):
    headers = {"Content-Type": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read()), r.headers.get("Set-Cookie")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}"), e.headers.get("Set-Cookie")


class EndpointTest(unittest.TestCase):
    """The server with a fake store in place of Supabase."""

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
        self._env = {k: os.environ.get(k) for k in ENV}
        os.environ.update(ENV)
        self.db = {"prefs": {}, "searches": [], "forgotten": []}
        self._saved = {k: getattr(memory, k) for k in ("load", "save_prefs", "add_search", "forget")}
        memory.load = lambda uid: {"prefs": self.db["prefs"].get(uid, {}),
                                   "searches": [s for s in self.db["searches"] if s[0] == uid]}
        memory.save_prefs = lambda uid, prefs: self.db["prefs"].__setitem__(uid, prefs)
        memory.add_search = lambda uid, text, origin, length, day: self.db["searches"].append((uid, text, origin, length, day))
        memory.forget = lambda uid: self.db["forgotten"].append(uid)
        self._search = server.agent.search
        server.agent.search = lambda text, origin, t, **kw: {"results": [], "rejected": [], "date": "2026-12-09"}
        server.TRANSIT["data"] = make_transit()

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(memory, k, v)
        server.agent.search = self._search
        server.TRANSIT["data"] = None
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def new_user(self):
        status, body, cookie = call(self.base, "/api/me")
        self.assertEqual(status, 200)
        return cookie.split(";")[0], body

    def test_first_visit_gets_an_anonymous_httponly_cookie(self):
        cookie, body = self.new_user()
        name, uid = cookie.split("=")
        self.assertEqual(name, "tt_uid")
        self.assertRegex(uid, memory.UUID_RE)
        self.assertEqual(body, {"memory": True, "prefs": {}, "searches": []})
        _, _, raw = call(self.base, "/api/me")
        self.assertIn("HttpOnly", raw)
        self.assertIn("SameSite=Lax", raw)

    def test_returning_visit_keeps_the_id_and_gets_prefs_back(self):
        cookie, _ = self.new_user()
        status, body, _ = call(self.base, "/api/prefs", {"prefs": {"origin": "MNR:1", "unit": "C", "evil": 1}}, cookie)
        self.assertEqual((status, body["prefs"]), (200, {"origin": "MNR:1", "unit": "C"}))
        status, body, again = call(self.base, "/api/me", cookie=cookie)
        self.assertIsNone(again)  # no new ID
        self.assertEqual(body["prefs"], {"origin": "MNR:1", "unit": "C"})

    def test_a_bad_cookie_is_replaced_not_trusted(self):
        status, body, cookie = call(self.base, "/api/me", cookie="tt_uid=../../etc")
        self.assertRegex(cookie.split(";")[0].split("=")[1], memory.UUID_RE)

    def test_prefs_need_a_cookie(self):
        status, _, _ = call(self.base, "/api/prefs", {"prefs": {"unit": "C"}})
        self.assertEqual(status, 409)

    def test_new_searches_are_remembered_but_not_more_batches(self):
        cookie, _ = self.new_user()
        uid = cookie.split("=")[1]
        call(self.base, "/api/search", {"text": "farm", "origin": "MNR:1", "length": "day"}, cookie)
        call(self.base, "/api/search", {"text": "farm", "origin": "MNR:1", "exclude": ["Stone Barns"]}, cookie)
        for _ in range(50):
            if self.db["searches"]:
                break
            time.sleep(0.02)
        time.sleep(0.1)
        self.assertEqual(self.db["searches"], [(uid, "farm", "MNR:1", "day", "2026-12-09")])

    def test_forget_deletes_and_drops_the_cookie(self):
        cookie, _ = self.new_user()
        status, body, raw = call(self.base, "/api/forget", {}, cookie)
        self.assertEqual((status, body), (200, {"forgotten": True}))
        self.assertEqual(self.db["forgotten"], [cookie.split("=")[1]])
        self.assertIn("Max-Age=0", raw)

    def test_memory_off_without_supabase_settings(self):
        os.environ.pop("SUPABASE_URL")
        _, body, _ = call(self.base, "/api/me")
        self.assertEqual(body["memory"], False)
        status, _, _ = call(self.base, "/api/forget", {})
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
