"""places.weather(): parses the Open-Meteo reply; no network (get_json is stubbed).

Run from the repo root:  python3 -m unittest discover tests
"""

import sys
import unittest
import urllib.error
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import places  # noqa: E402

REPLY = {"daily": {"time": ["2026-12-12", "2026-12-13"], "weather_code": [2, None], "temperature_2m_max": [7.5, 13.4],
                   "temperature_2m_min": [1.5, 2.1], "precipitation_probability_max": [2, 13],
                   "sunrise": ["2026-12-12T07:12", "2026-12-13T07:13"], "sunset": ["2026-12-12T16:26", "2026-12-13T16:26"]}}


class WeatherTest(unittest.TestCase):
    def setUp(self):
        self._saved = places.get_json

    def tearDown(self):
        places.get_json = self._saved

    def test_parses_days_and_skips_missing_ones(self):
        seen = {}

        def fake(url, params):
            seen.update(params)
            return REPLY
        places.get_json = fake
        days = places.weather(41.4, -73.95, date(2026, 12, 12), date(2026, 12, 13))
        self.assertEqual(seen["timezone"], "America/New_York")
        self.assertEqual(len(days), 1)  # day 2 has no weather code yet
        d = days[0]
        self.assertEqual((d["date"], d["tmax_c"], d["tmin_c"], d["rain_pct"]), ("2026-12-12", 8, 2, 2))
        self.assertEqual((d["sunrise"], d["sunset"], d["mood"], d["emoji"]), ("07:12", "16:26", "sunny", "🌤️"))

    def test_beyond_the_forecast_is_empty(self):
        def fake(url, params):
            raise urllib.error.HTTPError(url, 400, "out of range", {}, None)
        places.get_json = fake
        self.assertEqual(places.weather(41.4, -73.95, date(2027, 1, 30), date(2027, 1, 30)), [])


if __name__ == "__main__":
    unittest.main()
