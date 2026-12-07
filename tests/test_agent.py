"""Agent tests: return verification, the day timeline, and the whole search with
the AI and every web lookup stubbed (no network, no cost).

Run from the repo root:  python3 -m unittest discover tests
"""

import json
import unittest
from datetime import datetime

from gtfs_fixture import DAY, TODAY, make_transit

import agent
import llm

COLD_SPRING_TRAIL = {"lat": 41.4180, "lon": -73.9530}   # ~0.5 km from the station: walk
BEACON_PLACE = {"lat": 41.5600, "lon": -73.9700}        # ~6 km from Beacon (taxi), >15 km from Cold Spring
MONTAUK_POINT = {"lat": 41.0710, "lon": -71.8570}       # ~8.5 km from Montauk: taxi


class PlanTripTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = make_transit()

    def test_latest_leave_works_back_from_second_to_last_train(self):
        p = agent.plan_trip(self.t, DAY, "MNR:1", COLD_SPRING_TRAIL, 180, "07:30")
        self.assertTrue(p["ok"])
        self.assertEqual(p["outbound"]["dep"], "08:00")
        self.assertEqual([j["dep"] for j in p["last_two"]], ["18:00", "20:00"])
        walk = p["access"]["minutes"]
        self.assertEqual(p["access"]["mode"], "walk")
        self.assertEqual(agent.tr.to_min(p["latest_leave"]), 18 * 60 - walk - agent.BUFFER_MIN)

    def test_recommended_return_fits_the_visit(self):
        p = agent.plan_trip(self.t, DAY, "MNR:1", COLD_SPRING_TRAIL, 180, "07:30")
        self.assertEqual(p["recommended_return"]["dep"], "16:00")  # arrive ~09:30, 3h visit, first train after

    def test_place_with_too_little_time_is_rejected(self):
        p = agent.plan_trip(self.t, DAY, "MNR:1", BEACON_PLACE, 180, "07:30")
        self.assertFalse(p["ok"])  # arrive 10:40 + taxi, the only train back leaves 12:00
        self.assertIn("12:00", p["reason"])

    def test_no_train_after_earliest_departure_is_rejected(self):
        p = agent.plan_trip(self.t, DAY, "MNR:1", COLD_SPRING_TRAIL, 180, "08:30")
        self.assertFalse(p["ok"])

    def test_other_railroad_and_taxi(self):
        p = agent.plan_trip(self.t, DAY, "MNR:1", MONTAUK_POINT, 120, "06:30")
        self.assertTrue(p["ok"])
        self.assertEqual(p["start"]["name"], "Penn Station")
        self.assertIn("subway", p["start_note"])
        self.assertEqual(p["access"]["mode"], "taxi")

    def test_timeline_labels_sources(self):
        cand = {"name": "Breakneck", "visit_minutes": 180, "activities": [{"title": "Climb", "minutes": 120}]}
        p = agent.plan_trip(self.t, DAY, "MNR:1", COLD_SPRING_TRAIL, 180, "07:30")
        steps = agent.timeline(p, cand, "MTA GTFS")
        kinds = [s["kind"] for s in steps]
        self.assertEqual(kinds, ["train", "walk", "activity", "walk", "train"])
        self.assertEqual(steps[0]["source"], "MTA GTFS")
        self.assertIn("AI suggestion", steps[2]["source"])


AI_REPLY = json.dumps({
    "off_topic": False, "date": "2026-12-09", "earliest_departure": "7:30am", "theme": "Hike and views",
    "follow_up": [], "candidates": [
        {"name": "Washburn Trail", "wikipedia_title": "Washburn Trail", "town": "Cold Spring, NY",
         "website": None, "why": "Steep views.", "visit_minutes": 180,
         "activities": [{"title": "Hike up", "minutes": 120}]},
        {"name": "Made Up Goat Farm", "wikipedia_title": None, "town": "Nowhere, NY", "website": None,
         "why": "x", "visit_minutes": 120, "activities": []},
        {"name": "Beacon Riverfront", "wikipedia_title": "Beacon Riverfront", "town": "Beacon, NY",
         "website": "https://example.org", "why": "River.", "visit_minutes": 180, "activities": []},
    ],
})


class StubbedWeb(unittest.TestCase):
    """Fake timetable, and every web lookup stubbed (no network, no cost)."""

    def setUp(self):
        self.t = make_transit()
        self._saved = {k: getattr(agent.places, k) for k in
                       ("wikipedia", "wikidata_websites", "nominatim", "commons_photos", "website_loads", "weather",
                        "hours_lookup")}
        agent.places.wikipedia = lambda titles: {
            "Washburn Trail": dict(COLD_SPRING_TRAIL, title="Washburn Trail", summary="A trail.", wiki_url="https://en.wikipedia.org/wiki/x",
                                   wikidata="Q1", lead_file=None, infobox_website=None),
            "Beacon Riverfront": dict(BEACON_PLACE, title="Beacon Riverfront", summary="", wiki_url="https://en.wikipedia.org/wiki/y",
                                      wikidata=None, lead_file=None, infobox_website=None),
        }
        agent.places.wikidata_websites = lambda qids: {"Q1": "https://parks.ny.gov/"}
        agent.places.nominatim = lambda name, town: None  # the made-up farm is not on the map
        agent.places.commons_photos = lambda lat, lon, lead=None: [{"url": "https://upload.wikimedia.org/a.jpg"}]
        agent.places.website_loads = lambda url: True
        self._saved_alerts = agent.alerts.fetch
        agent.alerts.fetch = lambda agency: []  # no network
        agent.places.hours_lookup = lambda name, town, lat, lon: None  # no network
        agent.places.weather = lambda lat, lon, first, last: [
            dict(agent.places.describe_weather(71, -2, -8, 80), date=first.isoformat(), code=71, tmax_c=-2, tmin_c=-8,
                 rain_pct=80, sunrise="07:10", sunset="16:30")]

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(agent.places, k, v)
        agent.alerts.fetch = self._saved_alerts

    def run_search(self, length="day"):
        suggest = lambda text, today, avoid=None: llm.normalize_search(AI_REPLY, today)
        return agent.search("hike with views", "MNR:1", self.t, now=datetime(2026, 12, 6, 10, 0), suggest=suggest,
                            length=length)


class SearchTest(StubbedWeb):
    def test_only_verified_places_are_recommended(self):
        r = self.run_search()
        self.assertEqual([x["name"] for x in r["results"]], ["Washburn Trail"])
        reasons = {x["name"]: x["reason"] for x in r["rejected"]}
        self.assertIn("Not found near New York City", reasons["Made Up Goat Farm"])
        self.assertIn("12:00", reasons["Beacon Riverfront"])  # not enough time before the only train home

    def test_result_has_sourced_website_photos_and_date(self):
        x = self.run_search()["results"][0]
        self.assertEqual(x["place"]["website"], "https://parks.ny.gov/")
        self.assertEqual(x["place"]["website_source"], "Wikidata")
        self.assertEqual(len(x["place"]["photos"]), 1)
        self.assertEqual(x["plan"]["outbound"]["dep"], "08:00")

    def test_same_day_search_skips_trains_that_already_left(self):
        suggest = lambda text, today, avoid=None: llm.normalize_search(AI_REPLY.replace("2026-12-09", "2026-12-06"), today)
        t = make_transit()
        r = agent.search("x", "MNR:1", t, now=datetime(2026, 12, 9, 8, 30), day=DAY, suggest=suggest, length="day")
        self.assertEqual(r["results"], [])  # 08:00 train is gone

    def test_no_date_plans_for_tomorrow_with_note(self):
        suggest = lambda text, today, avoid=None: llm.normalize_search(AI_REPLY.replace('"2026-12-09"', "null"), today)
        r = agent.search("x", "MNR:1", self.t, now=datetime(2026, 12, 8, 9, 0), suggest=suggest, length="day")
        self.assertEqual(r["date"], "2026-12-09")
        self.assertTrue(any("tomorrow" in n for n in r["notes"]))


FAILING_REPLY = json.dumps({"date": "2026-12-09", "earliest_departure": "7:30am", "theme": "Hike", "candidates": [
    {"name": "Made Up Goat Farm", "town": "Nowhere, NY"},
    {"name": "Beacon Riverfront", "wikipedia_title": "Beacon Riverfront", "town": "Beacon, NY"},
]})


class FallbackTest(StubbedWeb):
    """When nothing passes, the agent asks the AI once more, telling it what failed."""

    def search_with(self, replies, may_retry=lambda: True, length="day"):
        calls = []

        def suggest(text, today, avoid=None):
            calls.append(avoid)
            return llm.normalize_search(replies[len(calls) - 1], today)
        r = agent.search("hike", "MNR:1", self.t, now=datetime(2026, 12, 6, 10, 0), suggest=suggest,
                         may_retry=may_retry, length=length)
        return r, calls

    def test_retry_finds_a_reachable_place(self):
        r, calls = self.search_with([FAILING_REPLY, AI_REPLY])
        self.assertEqual(len(calls), 2)
        self.assertIsNone(calls[0])
        self.assertEqual({a["name"] for a in calls[1]}, {"Made Up Goat Farm", "Beacon Riverfront"})  # AI is told what failed
        self.assertTrue(r["retried"])
        self.assertEqual([x["name"] for x in r["results"]], ["Washburn Trail"])
        self.assertEqual(sorted(x["name"] for x in r["rejected"]), ["Beacon Riverfront", "Made Up Goat Farm"])  # no repeats
        self.assertTrue(any("different places" in n for n in r["notes"]))

    def test_only_one_retry_then_an_honest_empty_answer(self):
        r, calls = self.search_with([FAILING_REPLY, FAILING_REPLY])
        self.assertEqual(len(calls), 2)
        self.assertEqual(r["results"], [])
        self.assertTrue(r["retried"])
        self.assertEqual(len(r["rejected"]), 2)  # the repeated places are not checked twice

    def test_no_retry_when_the_daily_ai_budget_is_used_up(self):
        r, calls = self.search_with([FAILING_REPLY], may_retry=lambda: False)
        self.assertEqual(len(calls), 1)
        self.assertFalse(r["retried"])

    def test_no_retry_when_the_first_try_works(self):
        r, calls = self.search_with([AI_REPLY])
        self.assertEqual(len(calls), 1)

    def test_retry_ai_error_keeps_the_first_reasons(self):
        def suggest(text, today, avoid=None):
            if avoid:
                raise llm.LLMError("down")
            return llm.normalize_search(FAILING_REPLY, today)
        r = agent.search("hike", "MNR:1", self.t, now=datetime(2026, 12, 6, 10, 0), suggest=suggest, length="day")
        self.assertEqual((r["results"], len(r["rejected"])), ([], 2))


class OvernightTest(StubbedWeb):
    def test_one_night_checks_the_train_home_on_day_two(self):
        p = agent.plan_trip(self.t, DAY, "MNR:1", BEACON_PLACE, 180, "07:30", nights=1)
        self.assertTrue(p["ok"])  # a day trip fails (only train back 12:00); overnight works
        self.assertEqual(p["return_date"], "2026-12-10")
        self.assertEqual([j["dep"] for j in p["last_two"]], ["15:00", "17:30"])
        self.assertEqual(agent.tr.to_min(p["latest_leave"]), 15 * 60 - p["access"]["minutes"] - agent.BUFFER_MIN)
        self.assertEqual((p["day2_start_min"], p["latest_leave_min"]), (agent.DAY2_START, agent.tr.to_min(p["latest_leave"])))

    def test_no_train_home_on_day_two_is_rejected(self):
        p = agent.plan_trip(self.t, DAY, "MNR:1", MONTAUK_POINT, 120, "06:30", nights=1)
        self.assertFalse(p["ok"])  # the fixture has no LIRR trains on 12-10
        self.assertIn("Thu Dec 10", p["reason"])

    def test_too_short_day_trip_becomes_overnight_when_length_is_any(self):
        r = self.run_search(length="any")
        names = {x["name"]: x["plan"] for x in r["results"]}
        self.assertEqual(names["Washburn Trail"]["nights"], 0)
        self.assertEqual(names["Beacon Riverfront"]["nights"], 1)
        self.assertTrue(names["Beacon Riverfront"]["auto_overnight"])
        self.assertTrue(any("one night" in n for n in r["notes"]))

    def test_day_length_never_adds_a_night(self):
        r = self.run_search(length="day")
        self.assertEqual([x["name"] for x in r["results"]], ["Washburn Trail"])

    def test_overnight_timeline_has_a_stay_and_day_two(self):
        r = self.run_search(length="overnight")
        x = next(x for x in r["results"] if x["name"] == "Beacon Riverfront")
        steps = x["plan"]["timeline"]
        self.assertIn("stay", [s["kind"] for s in steps])
        self.assertEqual(steps[0]["day"], 1)
        self.assertEqual(steps[-1]["day"], 2)
        self.assertEqual(r["nights"], 1)


class StayTest(StubbedWeb):
    def cand(self, stay):
        return {"name": "Beacon Riverfront", "town": "Beacon, NY", "place": dict(BEACON_PLACE), "stay": stay}

    def test_stay_found_near_the_place_is_verified(self):
        agent.places.wikipedia = lambda titles: {"Inn": dict(lat=41.55, lon=-73.97, title="The Inn", wiki_url="https://w/x",
                                                            wikidata="Q9", infobox_website=None)}
        agent.places.wikidata_websites = lambda qids: {"Q9": "https://inn.example/"}
        out = agent.find_stay(self.cand({"name": "The Inn", "wikipedia_title": "Inn", "town": "Beacon, NY", "website": None}))
        self.assertTrue(out["verified"])
        self.assertEqual((out["name"], out["website"], out["found_on"]), ("The Inn", "https://inn.example/", "Wikipedia"))

    def test_far_or_unknown_stay_is_not_named(self):
        agent.places.wikipedia = lambda titles: {"Inn": dict(lat=44.0, lon=-74.0, title="Far Inn", wiki_url="https://w/x",
                                                            wikidata=None, infobox_website=None)}
        out = agent.find_stay(self.cand({"name": "Far Inn", "wikipedia_title": "Inn", "town": "X", "website": None}))
        self.assertFalse(out["verified"])
        self.assertIsNone(out["name"])  # an unchecked AI suggestion is never shown by name
        self.assertIn("openstreetmap.org/search", out["search_url"])
        self.assertIn("Beacon", out["search_url"])

    def test_no_stay_suggestion_still_gives_a_map_search(self):
        out = agent.find_stay(self.cand(None))
        self.assertFalse(out["verified"])
        self.assertTrue(out["search_url"])


class MorePlacesTest(StubbedWeb):
    """'Show different places': names already shown go to the AI as places to avoid, and never come back."""

    def test_shown_places_are_avoided_and_filtered(self):
        asked = []

        def suggest(text, today, avoid=None):
            asked.append(avoid)
            return llm.normalize_search(AI_REPLY, today)  # a stubborn AI that repeats itself
        r = agent.search("hike", "MNR:1", self.t, now=datetime(2026, 12, 6, 10, 0), suggest=suggest, length="day",
                         exclude=["Washburn Trail"], may_retry=lambda: False)
        self.assertEqual([a["name"] for a in asked[0]], ["Washburn Trail"])
        self.assertIn("different places", asked[0][0]["reason"])
        self.assertNotIn("Washburn Trail", [x["name"] for x in r["results"] + r["rejected"]])
        self.assertTrue(r["more"])

    def test_no_new_ideas_says_so(self):
        suggest = lambda text, today, avoid=None: llm.normalize_search(AI_REPLY, today)
        r = agent.search("hike", "MNR:1", self.t, now=datetime(2026, 12, 6, 10, 0), suggest=suggest, length="day",
                         exclude=["Washburn Trail", "Made Up Goat Farm", "Beacon Riverfront"])
        self.assertEqual(r["results"], [])
        self.assertTrue(any("no new ideas" in n for n in r["notes"]))

    def test_fallback_also_avoids_shown_places(self):
        asked = []
        replies = [FAILING_REPLY, AI_REPLY]

        def suggest(text, today, avoid=None):
            asked.append([a["name"] for a in avoid or []])
            return llm.normalize_search(replies[len(asked) - 1], today)
        agent.search("hike", "MNR:1", self.t, now=datetime(2026, 12, 6, 10, 0), suggest=suggest, length="day",
                     exclude=["Old Favorite"])
        self.assertIn("Old Favorite", asked[1])
        self.assertIn("Beacon Riverfront", asked[1])


class WeatherTest(StubbedWeb):
    def test_each_result_gets_the_forecast_with_its_source(self):
        x = self.run_search()["results"][0]
        w = x["plan"]["weather"]
        self.assertEqual(w["days"][0]["date"], "2026-12-09")
        self.assertEqual((w["days"][0]["mood"], w["days"][0]["sunset"]), ("snow", "16:30"))
        self.assertIn("Open-Meteo", w["source"])

    def test_weather_failure_never_breaks_a_search(self):
        def boom(*a):
            raise OSError("down")
        agent.places.weather = boom
        x = self.run_search()["results"][0]
        self.assertEqual(x["plan"]["weather"]["days"], [])

    def test_describe_weather_rules(self):
        d = agent.places.describe_weather
        self.assertEqual(d(0, 20, 10, 0)["mood"], "sunny")
        self.assertIn("Good weather", d(0, 20, 10, 0)["tips"][0])
        snow = d(73, -1, -6, 60)["tips"]
        self.assertTrue(any("Snow" in t for t in snow) and any("rain jacket" in t for t in snow) and any("Freezing" in t for t in snow))
        self.assertIn("Hot", d(1, 31, 22, 0)["tips"][0])
        self.assertIn("Chilly", d(1, 7, 1, 2)["tips"][0])  # a December day near the city
        self.assertEqual(d(999, 10, 5, 0)["label"], "Unknown")


class PlanAlertsTest(StubbedWeb):
    def test_results_carry_matching_alerts(self):
        agent.alerts.fetch = lambda agency: [{"id": "w", "type": "Planned work", "header": "Buses replace trains",
                                              "detail": "", "severity": "warn", "routes": {"R"}, "trips": set(),
                                              "stops": set(), "periods": [(0, 2 ** 40)]}]
        x = self.run_search()["results"][0]
        self.assertEqual([a["header"] for a in x["plan"]["alerts"]], ["Buses replace trains"])
        self.assertIn("mta.info", x["plan"]["alerts_url"])


class OpeningHoursTest(StubbedWeb):
    """AI_REPLY's first two real places: Washburn Trail (key 0) and Beacon Riverfront (key 1); the trip is Wed Dec 9."""

    def hours(self, text, length="day"):
        agent.places.hours_lookup = lambda name, town, lat, lon: (
            {"name": name, "opening_hours": text, "osm_url": "https://osm/x"} if name == "Washburn Trail" else None)
        return self.run_search(length=length)

    def test_closed_that_day_is_rejected(self):
        r = self.hours("Sa,Su 09:00-17:00")
        self.assertNotIn("Washburn Trail", [x["name"] for x in r["results"]])
        reason = {x["name"]: x["reason"] for x in r["rejected"]}["Washburn Trail"]
        self.assertIn("Closed on Wednesday Dec 9", reason)
        self.assertIn("Sa,Su 09:00-17:00", reason)

    def test_closing_before_arrival_is_rejected(self):
        r = self.hours("Mo-Su 06:00-09:00")  # arrive ~09:30
        self.assertIn("before you can get there", {x["name"]: x["reason"] for x in r["rejected"]}["Washburn Trail"])

    def test_open_hours_are_shown(self):
        x = self.hours("Mo-Su 09:00-17:00")["results"][0]
        h = x["plan"]["hours"]
        self.assertEqual((h["status"], h["text"], h["source"]), ("open", "09:00–17:00", "OpenStreetMap"))

    def test_unknown_or_unreadable_hours_never_reject(self):
        self.assertEqual(self.hours("by appointment")["results"][0]["plan"]["hours"]["status"], "unknown")
        self.assertEqual(self.run_search()["results"][0]["plan"]["hours"]["status"], "unknown")

    def test_overnight_needs_both_days_closed(self):
        agent.places.hours_lookup = lambda name, town, lat, lon: (
            {"name": name, "opening_hours": "Th 10:00-16:00", "osm_url": "u"} if name == "Beacon Riverfront" else None)
        r = self.run_search(length="overnight")
        beacon = next(x for x in r["results"] if x["name"] == "Beacon Riverfront")
        self.assertEqual([d["status"] for d in beacon["plan"]["hours"]["days"]], ["closed", "open"])


class HoursLookupTest(unittest.TestCase):
    def setUp(self):
        self._nom = agent.places.nominatim

    def tearDown(self):
        agent.places.nominatim = self._nom

    def test_same_name_nearby_only(self):
        hit = {"title": "Katonah Museum of Art", "lat": 41.2589, "lon": -73.6852, "osm_url": "https://osm/n/1",
               "website": None, "opening_hours": "Tu-Sa 10:00-17:00"}
        agent.places.nominatim = lambda name, town: hit
        got = agent.places.hours_lookup("Katonah Museum of Art", "Katonah, NY", 41.2590, -73.6850)
        self.assertEqual(got["opening_hours"], "Tu-Sa 10:00-17:00")
        self.assertIsNone(agent.places.hours_lookup("Katonah Museum of Art", "X", 41.5, -73.9))   # too far
        self.assertIsNone(agent.places.hours_lookup("Hudson River Museum", "Yonkers", 41.2589, -73.6852))  # other place
        agent.places.nominatim = lambda name, town: dict(hit, opening_hours=None)
        self.assertIsNone(agent.places.hours_lookup("Katonah Museum of Art", "Katonah, NY", 41.2590, -73.6850))

    def test_names_match_loosely(self):
        same = agent.places.same_place
        self.assertTrue(same("Stone Barns", "Stone Barns Center for Food and Agriculture"))
        self.assertTrue(same("Dia Beacon", "Dia:Beacon"))
        self.assertFalse(same("Stone Barns", "McDonald's"))


class ResolveTest(StubbedWeb):
    def test_places_past_the_lookup_limit_are_reported_not_dropped(self):
        cands = [{"name": f"Farm {i}", "wikipedia_title": None, "town": "X"} for i in range(agent.MAX_OSM_LOOKUPS + 2)]
        found, missing, skipped = agent.resolve(cands)
        self.assertEqual((len(found), len(missing), len(skipped)), (0, agent.MAX_OSM_LOOKUPS, 2))


class CostTest(unittest.TestCase):
    def test_train_fare_matches_mta_2026_off_peak_fares(self):
        gct = (40.752998, -73.977056)
        for (lat, lon), official in [((41.033, -73.775), 10.25), ((41.4153, -73.9581), 16.00), ((41.7066, -73.9380), 21.00)]:
            est = agent.train_fare(agent.tr.km(*gct, lat, lon))
            self.assertLessEqual(abs(est - official), 1.0, (lat, est, official))
        self.assertEqual(agent.train_fare(1000), agent.FARE_MAX)
        self.assertEqual(agent.train_fare(50) * 4 % 1, 0)  # quarters

    def test_plan_cost_adds_taxi_both_ways(self):
        t = make_transit()
        walk = agent.plan_trip(t, DAY, "MNR:1", COLD_SPRING_TRAIL, 180, "07:30")["cost"]
        self.assertEqual(walk["taxi_round_trip"], 0)
        self.assertEqual(walk["total"], round(walk["train_one_way"] * 2))
        taxi = agent.plan_trip(t, DAY, "MNR:1", MONTAUK_POINT, 120, "06:30")["cost"]
        self.assertGreaterEqual(taxi["taxi_round_trip"], 2 * agent.TAXI_MIN)
        self.assertTrue(walk["estimate"] and walk["calibrated"] and not taxi["calibrated"])


class LatestDepartureTest(StubbedWeb):
    def test_first_train_after_the_latest_departure_is_rejected(self):
        p = agent.plan_trip(self.t, DAY, "MNR:1", COLD_SPRING_TRAIL, 180, "07:30", latest="07:45")
        self.assertFalse(p["ok"])  # the first train is 08:00
        self.assertIn("08:00", p["reason"])
        self.assertIn("07:45", p["reason"])
        self.assertTrue(agent.plan_trip(self.t, DAY, "MNR:1", COLD_SPRING_TRAIL, 180, "07:30", latest="08:00")["ok"])

    def test_an_early_latest_departure_starts_the_search_earlier(self):
        reply = AI_REPLY.replace('"7:30am"', "null")
        suggest = lambda text, today, avoid=None: llm.normalize_search(reply, today)
        r = agent.search("x", "MNR:1", self.t, now=datetime(2026, 12, 6, 10, 0), suggest=suggest, length="day",
                         latest="07:15")
        self.assertEqual((r["earliest_departure"], r["latest_departure"]), (agent.EARLIEST_POSSIBLE, "07:15"))
        self.assertEqual(r["results"], [])  # no train leaves by 07:15 in the fixture
        self.assertTrue(any("latest departure" in x["reason"] for x in r["rejected"]))


class StreamEventsTest(StubbedWeb):
    def test_events_come_in_order_and_match_the_answer(self):
        events = []
        suggest = lambda text, today, avoid=None: llm.normalize_search(AI_REPLY, today)
        r = agent.search("hike", "MNR:1", self.t, now=datetime(2026, 12, 6, 10, 0), suggest=suggest, length="day",
                         on_event=lambda kind, data: events.append((kind, data)))
        kinds = [k for k, _ in events]
        self.assertEqual(kinds[0], "status")
        self.assertLess(kinds.index("meta"), kinds.index("result"))
        meta = next(d for k, d in events if k == "meta")
        self.assertEqual((meta["date"], meta["theme"]), ("2026-12-09", "Hike and views"))
        self.assertNotIn("results", meta)
        streamed = [d for k, d in events if k == "result"]
        self.assertEqual([d["result"]["name"] for d in sorted(streamed, key=lambda d: d["rank"])],
                         [x["name"] for x in r["results"]])
        self.assertTrue(any("Checking" in d for k, d in events if k == "status"))


class AccessTest(unittest.TestCase):
    def test_walk_then_taxi(self):
        self.assertEqual(agent.access(1.0)["mode"], "walk")
        self.assertEqual(agent.access(3.0)["mode"], "taxi")

    def test_taxi_limit_is_a_30_minute_ride(self):
        ride = agent.access(agent.TAXI_MAX_KM)["minutes"] - agent.TAXI_WAIT_MIN
        self.assertLessEqual(ride, 30)
        self.assertGreater(ride, 28)

    def test_place_beyond_a_30_minute_taxi_is_too_far(self):
        remote = {"lat": 42.6, "lon": -74.9}         # far from every fixture station
        p = agent.plan_trip(make_transit(), DAY, "MNR:1", remote, 120, "07:00")
        self.assertFalse(p["ok"])
        self.assertIn("30-minute taxi", p["reason"])


if __name__ == "__main__":
    unittest.main()
