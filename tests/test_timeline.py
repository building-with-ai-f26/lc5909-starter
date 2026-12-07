"""The plan page lets people reorder and resize activities (drag, or the up/down and -/+ buttons).
This runs tests/timeline_check.js with Node.js against plans built from the fake timetable, so the
re-timing and the choice of train home are checked without a browser. Skipped if Node.js is missing.

Run from the repo root:  python3 -m unittest discover tests
"""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from gtfs_fixture import DAY, make_transit

import agent

HERE = Path(__file__).resolve().parent


@unittest.skipUnless(shutil.which("node"), "Node.js not installed")
class EditableTimelineTest(unittest.TestCase):
    def run_node(self, script):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(make_plans(), f)
        res = subprocess.run(["node", str(HERE / script), f.name], capture_output=True, text=True, timeout=30)
        Path(f.name).unlink()
        self.assertEqual(res.returncode, 0, res.stderr[-1500:])
        return res.stdout

    def test_reorder_and_resize_retime_the_trip(self):
        self.assertIn("all checks pass", self.run_node("timeline_check.js"))

    def test_offline_pack_calendar_and_copy(self):
        self.assertIn("all checks pass", self.run_node("offline_check.js"))

    def test_waiting_for_the_train(self):
        self.assertIn("all checks pass", self.run_node("wait_check.js"))

    def test_streamed_search_reader(self):
        self.assertIn("all checks pass", self.run_node("stream_check.js"))


def make_plans():
    """Plans built from the fake timetable: a day trip to Cold Spring and one night near Beacon."""
    t = make_transit()
    day = agent.plan_trip(t, DAY, "MNR:1", {"lat": 41.4180, "lon": -73.9530}, 180, "07:30")
    c = {"name": "Trail", "visit_minutes": 180,
         "activities": [{"title": "A", "minutes": 120, "day": 1}, {"title": "B", "minutes": 60, "day": 1}]}
    day["timeline"] = agent.timeline(day, c, "GTFS")
    day["weather"] = {"days": [{"date": day["date"], "sunset": "16:30"}], "source": "test"}
    night = agent.plan_trip(t, DAY, "MNR:1", {"lat": 41.56, "lon": -73.97}, 180, "07:30", nights=1)
    c2 = dict(c, activities=[{"title": "A", "minutes": 120, "day": 1}, {"title": "B", "minutes": 60, "day": 2}],
              stay_checked={"name": "Inn", "source": "x"})
    night["timeline"] = agent.timeline(night, c2, "GTFS")
    return {"day": day, "night": night}


if __name__ == "__main__":
    unittest.main()
