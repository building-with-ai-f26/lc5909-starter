"""Timetable tests on a tiny fake GTFS feed (no network).

Run from the repo root:  python3 -m unittest discover tests
"""

import unittest
from datetime import timedelta

from gtfs_fixture import DAY, make_transit

import transit


class TransitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = make_transit()
        cls.mnr = cls.t.feeds["MNR"]

    def test_direct_trains_only_on_days_they_run(self):
        trains = self.mnr.direct(DAY, "1", "39")
        self.assertEqual([x["train"] for x in trains], ["T1"])  # T9 runs on another day
        self.assertEqual(self.mnr.direct(DAY + timedelta(days=1), "1", "39")[0]["train"], "T9")

    def test_one_change_journey_via_hub(self):
        j = self.mnr.journeys(DAY, "1", "42")
        self.assertEqual(len(j), 1)
        self.assertEqual([l["train"] for l in j[0]["legs"]], ["T5", "T6"])
        self.assertEqual((transit.to_hhmm(j[0]["dep"]), transit.to_hhmm(j[0]["arr"])), ("09:00", "10:40"))

    def test_return_trains_sorted_and_complete(self):
        back = self.mnr.journeys(DAY, "39", "1")
        self.assertEqual([transit.to_hhmm(j["dep"]) for j in back], ["16:00", "18:00", "20:00"])

    def test_origins_are_nyc_passenger_stations(self):
        names = {s["name"] for s in self.t.origins()}
        self.assertEqual(names, {"Grand Central", "Penn Station"})  # no yard, nothing upstate

    def test_nearest_station(self):
        st = self.t.nearest(41.42, -73.95, limit=1)[0]
        self.assertEqual(st["name"], "Cold Spring")
        self.assertLess(st["km"], 1)

    def test_other_railroad_starts_from_its_terminal(self):
        start, note = self.t.start_for("MNR:1", "LIRR")
        self.assertEqual(start["name"], "Penn Station")
        self.assertIn("subway", note)
        same, none = self.t.start_for("MNR:1", "MNR")
        self.assertEqual((same["name"], none), ("Grand Central", None))

    def test_unknown_stop_id_is_none(self):
        self.assertIsNone(self.t.stop("nope"))
        self.assertIsNone(self.t.stop("MNR:12345"))


if __name__ == "__main__":
    unittest.main()
