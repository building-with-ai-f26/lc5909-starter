"""Trip reviews (prototype): validation, ownership, public view, accuracy stats, endpoints. No network.

Run from the repo root:  python3 -m unittest discover tests
"""

import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from gtfs_fixture import make_transit

import memory
import server

GOOD = {"answers": {"trains": "as_planned", "open": "open", "leave_by": "right", "cost": "close"},
        "match": 4, "overall": 5, "text": "  Lovely farm!  ", "public": True}
PLAN = {"place_name": "Stone Barns", "town": "Pocantico Hills, NY", "trip_date": "2026-12-12", "station": "Hawthorne",
        "train_out": "08:14", "leave_by": "16:30", "cost_total": 47, "nights": 0, "evil": "x"}


class ValidationTest(unittest.TestCase):
    def test_review_must_answer_everything_with_allowed_values(self):
        self.assertEqual(memory.clean_review(GOOD)["text"], "Lovely farm!")
        self.assertTrue(memory.clean_review(GOOD)["public"])
        for bad in (dict(GOOD, answers=dict(GOOD["answers"], trains="teleported")),
                    dict(GOOD, answers={"trains": "as_planned"}), dict(GOOD, overall=6), dict(GOOD, match=True),
                    dict(GOOD, text=5), "junk"):
            self.assertIsNone(memory.clean_review(bad))
        self.assertFalse(memory.clean_review(dict(GOOD, public="yes"))["public"])  # only true means public
        self.assertEqual(len(memory.clean_review(dict(GOOD, text="x" * 5000))["text"]), 1000)

    def test_trip_keeps_only_known_fields(self):
        t = memory.clean_trip(PLAN)
        self.assertNotIn("evil", t)
        self.assertEqual((t["place_name"], t["cost_total"]), ("Stone Barns", 47))
        self.assertIsNone(memory.clean_trip(dict(PLAN, trip_date="next week")))
        self.assertIsNone(memory.clean_trip(dict(PLAN, place_name="")))

    def test_place_key_groups_the_same_place(self):
        self.assertEqual(memory.place_key("Stone Barns Center"), memory.place_key("  stone barns, center "))

    def test_stats(self):
        rows = [{"answers": {"trains": "as_planned", "open": "open", "leave_by": "right", "cost": "close"}, "match": 4, "overall": 5},
                {"answers": {"trains": "late", "open": "not_checked", "leave_by": "too_tight", "cost": "not_sure"}, "match": 2, "overall": 3}]
        s = memory.stats(rows)
        self.assertEqual((s["reviews"], s["trains_as_planned"], s["open_as_shown"], s["cost_close"]), (2, 50, 100, 100))
        self.assertEqual((s["avg_overall"], s["avg_match"]), (4.0, 3.0))
        self.assertEqual(memory.stats([]), {"reviews": 0})


class OwnershipTest(unittest.TestCase):
    def setUp(self):
        self._req = memory.request
        self.calls = []

    def tearDown(self):
        memory.request = self._req

    def test_only_the_owner_can_review(self):
        def fake(method, table, params=None, body=None, prefer=None):
            self.calls.append((method, table, params, body))
            return [] if method == "GET" else None  # the trip is not this user's
        memory.request = fake
        self.assertFalse(memory.save_review("me", "t1", memory.clean_review(GOOD)))
        self.assertEqual([c[0] for c in self.calls], ["GET"])
        self.assertEqual(self.calls[0][2]["user_id"], "eq.me")

    def test_public_view_has_no_ids(self):
        memory.request = lambda *a, **kw: [dict(GOOD, created_at="x", tt_trips={"trip_date": "2026-12-12"})]
        r = memory.public_reviews("Stone Barns")[0]
        self.assertEqual(r["month"], "2026-12")
        self.assertFalse({"user_id", "trip_id", "id", "public"} & set(r))


def call(base, path, body=None, cookie=None):
    headers = {"Content-Type": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


class EndpointTest(unittest.TestCase):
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
        self._env = {k: os.environ.get(k) for k in ("SUPABASE_URL", "SUPABASE_SECRET_KEY")}
        os.environ.update({"SUPABASE_URL": "https://example.supabase.co", "SUPABASE_SECRET_KEY": "sb_secret_test"})
        self.saved = {k: getattr(memory, k) for k in ("save_trip", "save_review", "public_reviews", "all_review_answers")}
        self.db = {"trips": [], "reviews": []}
        memory.save_trip = lambda uid, plan: self.db["trips"].append((uid, plan)) or "11111111-2222-3333-4444-555555555555"
        memory.save_review = lambda uid, tid, r: self.db["reviews"].append((uid, tid, r)) or True
        memory.public_reviews = lambda name, limit=5: [{"answers": GOOD["answers"], "match": 4, "overall": 5,
                                                        "text": "Nice", "month": "2026-12"}]
        memory.all_review_answers = lambda: [{"answers": GOOD["answers"], "match": 4, "overall": 5}]
        server.TRANSIT["data"] = make_transit()
        self.cookie = "tt_uid=0b6f8e2a-1c3d-4e5f-8a9b-0c1d2e3f4a5b"

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(memory, k, v)
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        server.TRANSIT["data"] = None

    def test_save_trip_then_review(self):
        status, body = call(self.base, "/api/my-trips", {"plan": PLAN}, self.cookie)
        self.assertEqual(status, 200)
        tid = body["id"]
        self.assertNotIn("evil", self.db["trips"][0][1])
        status, body = call(self.base, "/api/reviews", {"trip_id": tid, "review": GOOD}, self.cookie)
        self.assertEqual((status, body), (200, {"saved": True, "public": True}))

    def test_bad_input_and_no_cookie(self):
        self.assertEqual(call(self.base, "/api/my-trips", {"plan": PLAN})[0], 409)
        self.assertEqual(call(self.base, "/api/my-trips", {"plan": {"place_name": "x"}}, self.cookie)[0], 400)
        self.assertEqual(call(self.base, "/api/reviews", {"trip_id": "../x", "review": GOOD}, self.cookie)[0], 400)
        self.assertEqual(call(self.base, "/api/reviews", {"trip_id": "11111111-2222-3333-4444-555555555555",
                                                          "review": dict(GOOD, overall=9)}, self.cookie)[0], 400)

    def test_public_reviews_and_stats(self):
        status, body = call(self.base, "/api/reviews?place=Stone%20Barns")
        self.assertEqual((status, body["reviews"][0]["text"], body["stats"]["reviews"]), (200, "Nice", 1))
        status, body = call(self.base, "/api/stats")
        self.assertEqual((body["reviews"], body["trains_as_planned"]), (1, 100))


if __name__ == "__main__":
    unittest.main()


class PopularTest(unittest.TestCase):
    """Home page: 'Where people went recently' and its demo fallback."""

    def setUp(self):
        self._req = memory.request

    def tearDown(self):
        memory.request = self._req

    def test_trip_extras_are_checked(self):
        t = memory.clean_trip(dict(PLAN, photo="https://thumb.wikimedia.org/a.jpg", lat=41.1, lon=-73.8, visit_minutes=5000,
                                   about="A farm."))
        self.assertEqual((t["photo"], t["lat"], t["visit_minutes"], t["about"]), ("https://thumb.wikimedia.org/a.jpg", 41.1, 720, "A farm."))
        bad = memory.clean_trip(dict(PLAN, photo="https://evil.example/x.jpg", lat=10.0, lon=-73.8))
        self.assertNotIn("photo", bad)
        self.assertNotIn("lat", bad)  # not near New York

    def test_stay_answer_is_optional_but_checked(self):
        self.assertEqual(memory.clean_review(dict(GOOD, answers=dict(GOOD["answers"], stay="2_4h")))["answers"]["stay"], "2_4h")
        self.assertIsNone(memory.clean_review(dict(GOOD, answers=dict(GOOD["answers"], stay="forever"))))
        self.assertNotIn("stay", memory.clean_review(GOOD)["answers"])

    def test_popular_groups_by_place_and_prefers_reviewed_stays(self):
        memory.request = lambda *a, **kw: [
            {"place_key": "stone barns", "place_name": "Stone Barns", "created_at": "3", "tt_reviews": [{"answers": {"stay": "2_4h"}}],
             "plan": {"visit_minutes": 120, "photo": "https://upload.wikimedia.org/s.jpg", "about": "A farm.", "town": "X"}},
            {"place_key": "stone barns", "place_name": "Stone Barns", "created_at": "2", "tt_reviews": [{"answers": {"stay": "4h_plus"}}], "plan": {}},
            {"place_key": "dia beacon", "place_name": "Dia Beacon", "created_at": "1", "tt_reviews": [], "plan": {"visit_minutes": 150}},
        ]
        got = memory.popular()
        self.assertEqual([p["name"] for p in got], ["Stone Barns", "Dia Beacon"])  # most travelers first
        self.assertFalse(any("user_id" in p for p in got))
        sb, dia = got
        self.assertEqual((sb["travelers"], sb["stay_minutes"], sb["stay_source"]), (2, 240, "reviews"))
        self.assertEqual((dia["stay_minutes"], dia["stay_source"]), (150, "planned"))
        self.assertEqual(sb["photo"], "https://upload.wikimedia.org/s.jpg")
        self.assertFalse({"user_id", "id"} & set(sb))

    def test_people_in_the_last_7_days(self):
        from datetime import date
        memory.request = lambda *a, **kw: [
            {"user_id": "u1", "place_key": "farm", "place_name": "Farm", "trip_date": "2026-12-06", "created_at": "5", "plan": {}},
            {"user_id": "u1", "place_key": "farm", "place_name": "Farm", "trip_date": "2026-12-03", "created_at": "4", "plan": {}},  # same person
            {"user_id": "u2", "place_key": "farm", "place_name": "Farm", "trip_date": "2026-12-01", "created_at": "3", "plan": {}},  # 7 days ago
            {"user_id": "u3", "place_key": "farm", "place_name": "Farm", "trip_date": "2026-11-30", "created_at": "2", "plan": {}},  # too old
            {"user_id": "u4", "place_key": "farm", "place_name": "Farm", "trip_date": "2026-12-12", "created_at": "1", "plan": {}},  # future
        ]
        farm = memory.popular(today=date(2026, 12, 7))[0]
        self.assertEqual((farm["travelers"], farm["travelers_week"]), (5, 2))

    def test_first_sentence(self):
        self.assertEqual(server.first_sentence("Jones Beach is a park in the U.S. state of New York. More."),
                         "Jones Beach is a park in the U.S. state of New York.")


class PopularEndpointTest(EndpointTest):
    def test_demo_until_enough_real_places(self):
        saved_demo, saved_pop = server.demo_places, memory.popular
        server.demo_places = lambda: [{"name": "Demo farm", "demo": True}]  # no network in tests
        try:
            memory.popular = lambda: [{"name": "A"}, {"name": "B"}]
            self.assertEqual(call(self.base, "/api/popular")[1], {"places": [{"name": "Demo farm", "demo": True}], "demo": True})
            memory.popular = lambda: [{"name": "A"}, {"name": "B"}, {"name": "C"}]
            self.assertEqual(call(self.base, "/api/popular")[1]["demo"], False)
        finally:
            server.demo_places, memory.popular = saved_demo, saved_pop

    test_save_trip_then_review = test_bad_input_and_no_cookie = test_public_reviews_and_stats = None
