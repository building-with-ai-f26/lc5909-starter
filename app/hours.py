"""Read OpenStreetMap opening_hours strings and say whether a place is open on a given date.

Supports the common forms, e.g.
    "24/7"   "10:00-17:00"   "Mo-Fr 09:00-17:00; Sa,Su 10:00-16:00"   "Tu-Su 10:00-17:00; Mo off"
    "Apr-Oct Sa,Su 10:00-17:00"   "Apr-Oct: We-Su 09:00-17:00"   "Dec 25 off"   "sunrise-sunset"
As in OSM, later rules override earlier ones for the days they name, and days no rule covers are closed.
Public/school holiday rules (PH, SH) are ignored. Anything else raises ValueError, and the caller shows
the original text as "not verified" instead of guessing.
"""

import re

DAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_M = "|".join(MONTHS)
_D = "|".join(DAYS + ["PH", "SH"])
MONTHS_RE = re.compile(rf"^((?:{_M})(?:\s*-\s*(?:{_M}))?(?:\s*,\s*(?:{_M})(?:\s*-\s*(?:{_M}))?)*)(?!\s+\d{{1,2}}(?![\d:]))\s*:?\s*")
DATE_RE = re.compile(rf"^({_M})\s+(\d{{1,2}})(?![\d:])\s*:?\s*")  # "Dec 25", not "Dec 10:00"
DAYS_RE = re.compile(rf"^((?:{_D})(?:\s*-\s*(?:{_D}))?(?:\s*,\s*(?:{_D})(?:\s*-\s*(?:{_D}))?)*)\s*")
TIME = r"(?:[01]?\d|2[0-4]):[0-5]\d|sunrise|sunset|dawn|dusk"
SPAN_RE = re.compile(rf"^({TIME})\s*-\s*({TIME})\+?$")


def _expand(text, names):
    out = set()
    for part in re.split(r"\s*,\s*", text):
        if "-" in part:
            a, b = [x.strip() for x in part.split("-")]
            if a not in names or b not in names:
                continue  # e.g. PH ranges
            i, j = names.index(a), names.index(b)
            out |= {names[k % len(names)] for k in range(i, i + (j - i) % len(names) + 1)}
        elif part in names:
            out.add(part)
    return out


def _minutes(t):
    if t in ("sunrise", "dawn"):
        return 0
    if t in ("sunset", "dusk"):
        return 24 * 60
    h, m = t.split(":")
    return int(h) * 60 + int(m)


def parse(text):
    """-> [(months or None, (month, day) or None, days or None, spans or "off")]; ValueError if not understood."""
    s = (text or "").strip()
    if not s:
        raise ValueError("empty")
    if s == "24/7":
        return [(None, None, None, [(0, 24 * 60, "00:00", "24:00")])]
    rules = []
    for raw in [r.strip() for r in s.split(";") if r.strip()]:
        r, months, date, days = raw, None, None, None
        m = DATE_RE.match(r)
        if m:
            date, r = (m.group(1), int(m.group(2))), r[m.end():]
        else:
            m = MONTHS_RE.match(r)
            if m:
                months, r = _expand(m.group(1), MONTHS), r[m.end():]
        m = DAYS_RE.match(r)
        if m:
            tokens = re.split(r"\s*[,-]\s*", m.group(1))
            days = _expand(m.group(1), DAYS)
            r = r[m.end():]
            if not days and any(t in ("PH", "SH") for t in tokens):
                continue  # a holiday-only rule
        r = r.strip()
        if r.lower() in ("off", "closed"):
            rules.append((months, date, days, "off"))
            continue
        if r.lower() in ("", "open") and (days or months or date):
            rules.append((months, date, days, [(0, 24 * 60, "00:00", "24:00")]))
            continue
        spans = []
        for part in re.split(r"\s*,\s*", r):
            m = SPAN_RE.match(part)
            if not m:
                raise ValueError(f"can't read {raw!r}")
            spans.append((_minutes(m.group(1)), _minutes(m.group(2)), m.group(1), m.group(2)))
        rules.append((months, date, days, spans))
    if not rules:
        raise ValueError("no rules")
    return rules


def on(text, day):
    """{"status": "open"|"closed"|"unknown", "spans": [(start_min, end_min)], "text": "10:00–17:00", "raw": text}"""
    try:
        rules = parse(text)
    except ValueError:
        return {"status": "unknown", "spans": [], "text": "", "raw": text}
    wd, mon = DAYS[day.weekday()], MONTHS[day.month - 1]
    result = None
    for months, date, days, spans in rules:
        if date and date != (mon, day.day):
            continue
        if months is not None and mon not in months:
            continue
        if days is not None and wd not in days:
            continue
        result = spans
    if result is None or result == "off":
        return {"status": "closed", "spans": [], "text": "closed", "raw": text}
    return {"status": "open", "spans": [(a, b) for a, b, _, _ in result],
            "text": ", ".join(f"{x}–{y}" for _, _, x, y in result), "raw": text}
