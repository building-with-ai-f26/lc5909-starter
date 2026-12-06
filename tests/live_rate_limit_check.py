"""Fire 30 search calls at a deployed TrailTrain and print each status.

Usage:  python3 tests/live_rate_limit_check.py https://YOUR-APP.onrender.com
The calls send an empty request on purpose, so none of them reaches the AI
(no cost), but every one still counts against the per-IP limit.
Expected: 5 x 400 (empty request refused), then 25 x 429 (refused by the rate limit).
(Not picked up by unittest discover: the file name does not start with "test".)
"""

import json
import sys
import urllib.error
import urllib.request

base = sys.argv[1].rstrip("/")
counts = {}
for i in range(1, 31):
    req = urllib.request.Request(base + "/api/search", data=json.dumps({"text": "", "origin": ""}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            code, msg = r.status, "ok"
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            msg = json.loads(raw or b"{}").get("error", "")
        except ValueError:  # not our server (wrong URL, or Render's own error page)
            msg = f"non-JSON reply, check the URL: {raw[:80]!r}"
        code = e.code
    counts[code] = counts.get(code, 0) + 1
    print(f"call {i:2d}: {code} {msg}")
print(f"\nSummary: {counts}  ->  {'RATE LIMIT WORKS' if counts.get(429, 0) >= 25 else 'CHECK THIS'}")
