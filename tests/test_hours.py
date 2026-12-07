"""OpenStreetMap opening_hours: open or closed on a date. No network.

Run from the repo root:  python3 -m unittest discover tests
"""

import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import hours  # noqa: E402

SAT, MON, WED = date(2026, 12, 12), date(2026, 12, 14), date(2026, 12, 9)
XMAS = date(2026, 12, 25)          # a Friday
JULY_SAT = date(2027, 7, 10)


def status(text, day):
    r = hours.on(text, day)
    return r["status"], r["text"]


class HoursTest(unittest.TestCase):
    def test_common_forms(self):
        self.assertEqual(status("24/7", MON), ("open", "00:00–24:00"))
        self.assertEqual(status("10:00-17:00", SAT), ("open", "10:00–17:00"))
        self.assertEqual(status("Mo-Fr 09:00-17:00; Sa,Su 10:00-16:00", SAT), ("open", "10:00–16:00"))
        self.assertEqual(status("Mo-Fr 09:00-17:00; Sa,Su 10:00-16:00", WED), ("open", "09:00–17:00"))
        self.assertEqual(status("Tu-Su 10:00-17:00; Mo off", MON), ("closed", "closed"))
        self.assertEqual(status("We-Su 10:00-12:00,13:00-17:00", SAT), ("open", "10:00–12:00, 13:00–17:00"))

    def test_days_no_rule_covers_are_closed(self):
        self.assertEqual(status("Mo-Fr 09:00-17:00", SAT)[0], "closed")
        self.assertEqual(status("Fr-Mo 10:00-16:00", SAT)[0], "open")  # wraps around the week

    def test_seasons_and_dates(self):
        self.assertEqual(status("Apr-Oct Sa,Su 10:00-17:00", SAT)[0], "closed")       # December
        self.assertEqual(status("Apr-Oct: Sa,Su 10:00-17:00", JULY_SAT)[0], "open")
        self.assertEqual(status("Nov-Mar 10:00-16:00; Apr-Oct 09:00-18:00", SAT), ("open", "10:00–16:00"))
        self.assertEqual(status("Mo-Su 10:00-17:00; Dec 25 off", XMAS)[0], "closed")
        self.assertEqual(status("Mo-Su 10:00-17:00; Dec 25 off", SAT)[0], "open")

    def test_holidays_ignored_and_sun_times(self):
        self.assertEqual(status("Sa,Su,PH 10:00-16:00", SAT)[0], "open")
        self.assertEqual(status("Mo-Su 09:00-17:00; PH off", SAT)[0], "open")
        self.assertEqual(status("sunrise-sunset", MON), ("open", "sunrise–sunset"))

    def test_unreadable_is_unknown_not_guessed(self):
        for text in ("by appointment", "Mo-Fr 9am-5pm", "week 1-53 Mo 10:00-12:00", ""):
            r = hours.on(text, SAT)
            self.assertEqual(r["status"], "unknown", text)
            self.assertEqual(r["raw"], text)


if __name__ == "__main__":
    unittest.main()
