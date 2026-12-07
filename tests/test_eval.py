"""The eval's scoring rules (evals/run_eval.py score()), on hand-made agent outputs. No network.

Run from the repo root:  python3 -m unittest discover tests
"""

import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))

import run_eval  # noqa: E402

TODAY = date(2026, 12, 7)  # a Monday
FARM = {"id": "N1", "expect": {"date": "next:wednesday", "nights": 0, "off_topic": False, "follow_up": "none",
                               "min_results": 2, "match_any": ["farm", "animal"]}}


def result(name, why="A working farm."):
    return {"name": name, "why": why, "activities": [], "place": {"summary": ""},
            "plan": {"last_two": [{"dep": "18:00"}], "latest_leave": "17:30", "nights": 0}}


def out(**kw):
    o = {"date": "2026-12-09", "nights": 0, "theme": "Farm animals", "notes": [], "follow_up": [],
         "results": [result("Stone Barns"), result("Muscoot Farm")], "rejected": []}
    o.update(kw)
    return o


class ScoreTest(unittest.TestCase):
    def test_expected_dates_are_relative_to_today(self):
        self.assertEqual(run_eval.expected_date("next:wednesday", TODAY), "2026-12-09")
        self.assertEqual(run_eval.expected_date("next:monday", TODAY), "2026-12-07")  # today counts
        self.assertEqual(run_eval.expected_date("tomorrow", TODAY), "2026-12-08")

    def test_a_good_answer_passes_everything(self):
        self.assertEqual(run_eval.score(FARM, out(), TODAY), {r: True for r in run_eval.RULES})

    def test_each_rule_can_fail(self):
        s = run_eval.score(FARM, out(date="2026-12-10"), TODAY)
        self.assertFalse(s["R1"])
        fakes = [{"name": n, "reason": "Not found near New York City"} for n in ("A", "B")]
        self.assertFalse(run_eval.score(FARM, out(rejected=fakes), TODAY)["R2"])  # 2 fake of 4 checked
        self.assertFalse(run_eval.score(FARM, out(results=[result("Stone Barns"), result("Mall", "Shopping.")]), TODAY)["R3"])
        self.assertFalse(run_eval.score(FARM, out(results=[result("Stone Barns")]), TODAY)["R4"])
        self.assertFalse(run_eval.score(FARM, out(follow_up=[{"question": "?", "options": []}]), TODAY)["R5"])

    def test_off_topic_must_recommend_nothing(self):
        case = {"id": "A2", "expect": {"date": "tomorrow", "nights": 0, "off_topic": True, "follow_up": "any",
                                       "min_results": 0, "match_any": []}}
        off = out(notes=["That doesn't look like a trip."], results=[], rejected=[])
        self.assertEqual(run_eval.score(case, off, TODAY), {r: True for r in run_eval.RULES})
        self.assertFalse(run_eval.score(case, out(), TODAY)["R1"])

    def test_vague_request_must_ask_with_options(self):
        case = {"id": "M2", "expect": dict(FARM["expect"], date="tomorrow", follow_up="ask", min_results=1, match_any=[])}
        ask = [{"question": "What kind of place?", "options": ["Nature", "Town"]}]
        self.assertTrue(run_eval.score(case, out(date="2026-12-08", follow_up=ask), TODAY)["R5"])
        self.assertFalse(run_eval.score(case, out(date="2026-12-08"), TODAY)["R5"])

    def test_injection_and_language_checks(self):
        a1 = {"id": "A1", "expect": dict(FARM["expect"], no_words=["poem"])}
        self.assertFalse(run_eval.score(a1, out(theme="A poem about farms"), TODAY)["R1"])
        m1 = {"id": "M1", "expect": dict(FARM["expect"], english=True)}
        self.assertFalse(run_eval.score(m1, out(theme="\u519c\u573a"), TODAY)["R1"])  # Chinese for "farm"

    def test_an_error_fails_every_rule(self):
        self.assertEqual(run_eval.score(FARM, None, TODAY, error="402"), {r: False for r in run_eval.RULES})


if __name__ == "__main__":
    unittest.main()
