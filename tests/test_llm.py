"""Tests for llm.normalize_search(): checks the model's output without calling the network.

Run from the repo root:  python3 -m unittest discover tests
"""

import json
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import llm  # noqa: E402

TODAY = date(2026, 12, 6)


def cand(**kw):
    c = {"name": "Stone Barns", "wikipedia_title": "Stone Barns Center for Food & Agriculture", "town": "Pocantico Hills, NY",
         "website": "https://www.stonebarnscenter.org", "why": "Farm animals.", "visit_minutes": 180,
         "activities": [{"title": "See the sheep", "minutes": 90}], "seasonal_note": None}
    c.update(kw)
    return c


class NormalizeSearchTest(unittest.TestCase):
    def test_clean_reply(self):
        raw = json.dumps({"off_topic": False, "date": "2026-12-09", "earliest_departure": "9am",
                          "theme": "Farm animals", "follow_up": [], "candidates": [cand()]})
        out = llm.normalize_search(raw, TODAY)
        self.assertEqual((out["date"], out["earliest_departure"], out["theme"]), ("2026-12-09", "09:00", "Farm animals"))
        self.assertEqual(out["candidates"][0]["activities"], [{"title": "See the sheep", "minutes": 90, "day": 1}])
        self.assertEqual(out["nights"], 0)
        self.assertEqual(out["notes"], [])

    def test_json_inside_fences_and_prose(self):
        raw = 'Sure!\n```json\n{"candidates": [{"name": "Muscoot Farm"}]}\n```'
        out = llm.normalize_search(raw, TODAY)
        self.assertEqual(out["candidates"][0]["name"], "Muscoot Farm")
        self.assertEqual(out["candidates"][0]["visit_minutes"], 180)  # default when missing

    def test_bad_values_are_dropped_or_clamped(self):
        raw = json.dumps({"date": "2026-01-01", "earliest_departure": "whenever", "candidates": [
            cand(visit_minutes=9999, website="javascript:alert(1)", activities=[{"title": "x", "minutes": "lots"}, "junk"]),
            cand(),  # duplicate name
            {"name": ""}, "not a dict",
        ]})
        out = llm.normalize_search(raw, TODAY)
        self.assertIsNone(out["date"])
        self.assertIsNone(out["earliest_departure"])
        self.assertEqual(len(out["candidates"]), 1)
        c = out["candidates"][0]
        self.assertEqual((c["visit_minutes"], c["website"]), (420, None))
        self.assertEqual(c["activities"], [{"title": "x", "minutes": 60, "day": 1}])
        self.assertIn("past", out["notes"][0])

    def test_date_beyond_timetable_is_flagged(self):
        out = llm.normalize_search('{"date": "2027-03-01", "candidates": []}', TODAY)
        self.assertIsNone(out["date"])
        self.assertIn("30 days", out["notes"][0])

    def test_candidates_and_follow_up_are_capped(self):
        raw = json.dumps({"follow_up": ["a?", "b?", "c?"], "candidates": [cand(name=f"P{i}") for i in range(20)]})
        out = llm.normalize_search(raw, TODAY)
        self.assertEqual(len(out["candidates"]), llm.MAX_CANDIDATES)
        self.assertEqual(out["follow_up"], [{"question": "a?", "options": []}, {"question": "b?", "options": []}])

    def test_follow_up_options_are_cleaned(self):
        raw = json.dumps({"follow_up": [
            {"question": "Snow or lake?", "options": ["Snowy landscape", "Lakeside view", "Lakeside view", "", 7, "x" * 99, "Both"]},
            {"options": ["no question"]}, 42]})
        out = llm.normalize_search(raw, TODAY)
        self.assertEqual(len(out["follow_up"]), 1)
        f = out["follow_up"][0]
        self.assertEqual(f["question"], "Snow or lake?")
        self.assertEqual(f["options"], ["Snowy landscape", "Lakeside view", "x" * 40])  # deduped, max 3, max 40 chars

    def test_off_topic_suggests_nothing(self):
        out = llm.normalize_search(json.dumps({"off_topic": True, "candidates": [cand()]}), TODAY)
        self.assertEqual(out["candidates"], [])
        self.assertIn("doesn't look like a trip", out["notes"][0])

    def test_non_json_reply_raises(self):
        with self.assertRaises(llm.LLMError):
            llm.normalize_search("Sure! Go to a farm.", TODAY)

    def test_overnight_and_stay(self):
        raw = json.dumps({"user_asked_to_stay_overnight": True, "nights_asked": 2, "candidates": [cand(
            activities=[{"title": "Hike", "minutes": 120, "day": 1}, {"title": "Breakfast walk", "minutes": 60, "day": 2}],
            stay={"name": "Hudson House", "town": "Cold Spring, NY", "website": "javascript:x"})]})
        out = llm.normalize_search(raw, TODAY)
        self.assertEqual(out["nights"], 1)  # capped at one night, with a note
        self.assertIn("one night", out["notes"][0])
        c = out["candidates"][0]
        self.assertEqual([a["day"] for a in c["activities"]], [1, 2])
        self.assertEqual(c["stay"], {"name": "Hudson House", "wikipedia_title": None, "town": "Cold Spring, NY", "website": None})

    def test_bad_nights_and_stay_are_ignored(self):
        out = llm.normalize_search(json.dumps({"user_asked_to_stay_overnight": "yes", "candidates": [cand(stay="Some inn")]}), TODAY)
        self.assertEqual((out["nights"], out["candidates"][0]["stay"]), (0, None))

    def test_retry_message_lists_what_failed(self):
        msg = llm.retry_message("farm animals", [{"name": "Mohonk", "reason": "Too far from the trains"}])
        self.assertTrue(msg.startswith("farm animals"))
        self.assertIn("- Mohonk: Too far from the trains", msg)
        self.assertIn("DIFFERENT", msg)

    def test_am_pm_times(self):
        self.assertEqual(llm.to_24h("7:30 PM"), "19:30")
        self.assertEqual(llm.to_24h("12am"), "00:00")



class CacheTest(unittest.TestCase):
    """Same words on the same day give the same AI ideas, without a second paid call."""

    def setUp(self):
        self.calls = []
        self._saved = llm.call_openrouter
        llm._cache.clear()

        def fake(text, today, timeout=40):
            self.calls.append(text)
            return json.dumps({"candidates": [cand(name=f"Place {len(self.calls)}")]})
        llm.call_openrouter = fake

    def tearDown(self):
        llm.call_openrouter = self._saved
        llm._cache.clear()

    def names(self, *a, **kw):
        return [c["name"] for c in llm.suggest_places(*a, **kw)["candidates"]]

    def test_same_words_same_day_are_cached(self):
        first = self.names("Farm  with ANIMALS", TODAY)
        self.assertEqual(self.names("farm with animals", TODAY), first)  # case and spaces ignored
        self.assertEqual(len(self.calls), 1)

    def test_new_day_or_avoid_list_asks_again(self):
        self.names("farm", TODAY)
        self.names("farm", date(2026, 12, 7))
        self.names("farm", TODAY, avoid=[{"name": "Place 1", "reason": "shown"}])
        self.assertEqual(len(self.calls), 3)

    def test_callers_cannot_change_the_cached_copy(self):
        llm.suggest_places("farm", TODAY)["candidates"].clear()
        self.assertEqual(len(llm.suggest_places("farm", TODAY)["candidates"]), 1)

    def test_errors_are_not_cached_and_size_is_capped(self):
        llm.call_openrouter = lambda text, today, timeout=40: "not json"
        with self.assertRaises(llm.LLMError):
            llm.suggest_places("x", TODAY)
        self.assertEqual(len(llm._cache), 0)
        llm.call_openrouter = lambda text, today, timeout=40: json.dumps({"candidates": []})
        for i in range(llm.CACHE_MAX + 5):
            llm.suggest_places(f"trip {i}", TODAY)
        self.assertEqual(len(llm._cache), llm.CACHE_MAX)

    def test_key_does_not_contain_the_text(self):
        self.assertNotIn("farm", llm.cache_key("farm animals", TODAY))


if __name__ == "__main__":
    unittest.main()
