"""MTA service alerts: parsing the feed and matching alerts to a plan's trains. No network.

Run from the repo root:  python3 -m unittest discover tests
"""

import json
import sys
import unittest
import urllib.request
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import alerts  # noqa: E402

DAY = date(2026, 12, 12)
lo, hi = alerts.day_window(DAY)


def entity(id_, kind, header, entities, start=lo + 3600, end=lo + 7200):
    return {"id": id_, "alert": {
        "active_period": [{"start": int(start), "end": int(end)}], "informed_entity": entities,
        "header_text": {"translation": [{"text": header, "language": "en"}, {"text": "<p>x</p>", "language": "en-html"}]},
        "transit_realtime.mercury_alert": {"alert_type": kind}}}


FEED = {"entity": [
    entity("work", "Planned - Substitute Buses", "Buses replace trains between Croton-Harmon and Peekskill",
           [{"agency_id": "MNR", "route_id": "1"}]),
    entity("late", "Some Delays", "The 5:39pm train is 15 min late",
           [{"agency_id": "MNR", "route_id": "1"}, {"agency_id": "MNR", "trip": {"trip_id": "OTHER-TRIP", "route_id": "1"}}]),
    entity("mine", "Some Delays", "Your train is 10 min late",
           [{"agency_id": "MNR", "trip": {"trip_id": "T1-ID", "route_id": "1"}}]),
    entity("station", "Station Notice", "Elevator out at Cold Spring", [{"agency_id": "MNR", "stop_id": "39"}]),
    entity("harlem", "Planned - Stops Skipped", "Harlem line work", [{"agency_id": "MNR", "route_id": "2"}]),
    entity("skip", "Planned - Stops Skipped", "Hudson trains skip Marble Hill",
           [{"agency_id": "MNR", "route_id": "1", "stop_id": "10"}]),
    entity("lirr", "Planned - Stops Skipped", "LIRR uses agency LI", [{"agency_id": "LI", "route_id": "1"}]),
    entity("old", "Planned - Substitute Buses", "Last week's work", [{"agency_id": "MNR", "route_id": "1"}],
           start=lo - 8 * 86400, end=lo - 7 * 86400),
    entity("noheader", "Some Delays", "", [{"agency_id": "MNR", "route_id": "1"}]),
]}

LEG = {"route_id": "1", "trip_id": "T1-ID"}
PLAN = {"station": {"agency": "MNR", "id": "MNR:39"}, "start": {"id": "MNR:1"},
        "outbound": {"legs": [LEG]}, "recommended_return": {"legs": [{"route_id": "1", "trip_id": "T2-ID"}]},
        "last_two": [{"legs": [{"route_id": "1", "trip_id": "T3-ID"}]}]}


class AlertsTest(unittest.TestCase):
    def setUp(self):
        self.parsed = alerts.parse(FEED, "MNR")
        self._fetch = alerts.fetch

    def tearDown(self):
        alerts.fetch = self._fetch

    def test_parse(self):
        ids = [a["id"] for a in self.parsed]
        self.assertNotIn("noheader", ids)
        work = next(a for a in self.parsed if a["id"] == "work")
        self.assertEqual((work["severity"], work["routes"], work["trips"]), ("warn", {"1"}, set()))
        self.assertEqual(next(a for a in self.parsed if a["id"] == "station")["severity"], "info")

    def test_matching_rules(self):
        found = {a["id"] for a in alerts.matching(self.parsed, [LEG], ["39", "1"], DAY)}
        # line-wide work and our own train and our station match; another train's delay, another line, and
        # an alert from last week, and skipped stops we don't use, do not ("lirr" is on our route id "1": the
        # agency id in the feed is not used, because each feed is one railroad)
        self.assertEqual(found, {"work", "mine", "station", "lirr"})

    def test_for_plan_puts_warnings_first(self):
        alerts.fetch = lambda agency: self.parsed
        out = alerts.for_plan(PLAN, DAY, DAY)
        self.assertEqual([a["severity"] for a in out], ["warn", "warn", "warn", "info"])
        self.assertEqual(set(out[0]), {"id", "type", "header", "detail", "severity"})

    def test_feed_failure_means_no_alerts(self):
        saved = urllib.request.urlopen
        alerts._cache.clear()

        def boom(*a, **kw):
            raise OSError("down")
        urllib.request.urlopen = boom
        try:
            self.assertEqual(alerts.fetch("LIRR"), [])
        finally:
            urllib.request.urlopen = saved
            alerts._cache.clear()


if __name__ == "__main__":
    unittest.main()
