"""Check that a place the AI suggested is real, and gather sourced facts about it.

Free, keyless public APIs (each response is labeled with its source):
  Wikipedia   coordinates, a 2-3 sentence summary, the lead photo, infobox website
  Wikidata    official website (P856)
  OpenStreetMap / Nominatim   coordinates + website tag when there is no Wikipedia page
  Wikimedia Commons   up to 4 dated, licensed photos taken near the place

A place with no coordinates from Wikipedia or OpenStreetMap is dropped: that is
how made-up places are filtered out.
"""

import html
import ipaddress
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

UA = "TrailTrain/0.2 (class project; https://github.com/building-with-ai-f26/lc5909-starter)"
WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKIDATA_API = "https://www.wikidata.org/w/api.php"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
TIMEOUT = 8
_nominatim_lock = threading.Lock()
_nominatim_last = [0.0]


def get_json(url, params):
    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read())


def wikipedia(titles):
    """{requested title: facts} for the titles that exist and have coordinates."""
    if not titles:
        return {}
    data = get_json(WIKI_API, {
        "action": "query", "format": "json", "redirects": 1, "titles": "|".join(titles[:20]),
        "prop": "coordinates|pageimages|extracts|pageprops|info|revisions", "inprop": "url",
        "exintro": 1, "explaintext": 1, "exsentences": 3, "piprop": "thumbnail|name", "pithumbsize": 800,
        "rvprop": "content", "rvslots": "main", "rvsection": 0,
    })
    q = data.get("query", {})
    alias = {}
    for step in q.get("normalized", []) + q.get("redirects", []):
        alias[step["from"]] = step["to"]

    def final(t):
        seen = set()
        while t in alias and t not in seen:
            seen.add(t)
            t = alias[t]
        return t

    pages = {p.get("title"): p for p in q.get("pages", {}).values() if "missing" not in p}
    out = {}
    for t in titles:
        p = pages.get(final(t))
        if not p or not p.get("coordinates"):
            continue
        c = p["coordinates"][0]
        wikitext = ""
        try:
            wikitext = p["revisions"][0]["slots"]["main"]["*"]
        except (KeyError, IndexError):
            pass
        out[t] = {
            "title": p["title"], "lat": c["lat"], "lon": c["lon"],
            "summary": (p.get("extract") or "").strip(),
            "wiki_url": p.get("fullurl"), "wikidata": p.get("pageprops", {}).get("wikibase_item"),
            "lead_file": p.get("pageimage"),
            "infobox_website": infobox_website(wikitext),
        }
    return out


def infobox_website(wikitext):
    m = re.search(r"\|\s*website\s*=\s*(?:\{\{\s*(?:URL|url|official URL)\s*\|\s*)?([^\s|}<]+)", wikitext or "")
    if not m:
        return None
    url = m.group(1).strip()
    if not url.startswith("http"):
        url = "https://" + url
    return url if safe_url(url) else None


def wikidata_websites(qids):
    qids = [q for q in qids if q]
    if not qids:
        return {}
    data = get_json(WIKIDATA_API, {"action": "wbgetentities", "format": "json", "props": "claims", "ids": "|".join(qids[:50])})
    out = {}
    for qid, ent in data.get("entities", {}).items():
        for claim in ent.get("claims", {}).get("P856", []):
            url = claim.get("mainsnak", {}).get("datavalue", {}).get("value")
            if isinstance(url, str) and safe_url(url):
                out[qid] = url
                break
    return out


def nominatim(name, town):
    """OpenStreetMap lookup; at most one request per second (their usage policy)."""
    with _nominatim_lock:
        wait = 1.05 - (time.time() - _nominatim_last[0])
        if wait > 0:
            time.sleep(wait)
        _nominatim_last[0] = time.time()
        rows = get_json(NOMINATIM, {
            "format": "jsonv2", "limit": 1, "extratags": 1, "countrycodes": "us",
            "viewbox": "-75.5,42.2,-71.8,40.4", "bounded": 1,  # NY / NJ / CT around the city
            "q": f"{name}, {town}" if town else name,
        })
    if not rows:
        return None
    r = rows[0]
    tags = r.get("extratags") or {}
    site = tags.get("website") or tags.get("contact:website")
    return {
        "title": r.get("name") or name, "lat": float(r["lat"]), "lon": float(r["lon"]),
        "osm_url": f"https://www.openstreetmap.org/{r['osm_type']}/{r['osm_id']}",
        "website": site if site and safe_url(site) else None,
        "opening_hours": (tags.get("opening_hours") or "")[:255] or None,
    }


def _strip_tags(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def commons_photos(lat, lon, lead_file=None, limit=4):
    """Photos near a point (plus the Wikipedia lead photo), with author, license and date."""
    params = {
        "action": "query", "format": "json", "prop": "imageinfo",
        "iiprop": "url|extmetadata", "iiurlwidth": 800,
        "iiextmetadatafilter": "Artist|LicenseShortName|DateTimeOriginal|ImageDescription",
    }
    pages = []
    if lead_file:
        try:
            pages += get_json(COMMONS_API, dict(params, titles="File:" + lead_file)).get("query", {}).get("pages", {}).values()
        except (urllib.error.URLError, TimeoutError, ValueError):
            pass
    try:
        near = get_json(COMMONS_API, dict(params, generator="geosearch", ggscoord=f"{lat}|{lon}",
                                          ggsradius=1500, ggslimit=15, ggsnamespace=6))
        pages += sorted(near.get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
    except (urllib.error.URLError, TimeoutError, ValueError):
        pass
    out, seen = [], set()
    for p in pages:
        info = (p.get("imageinfo") or [{}])[0]
        thumb, title = info.get("thumburl"), p.get("title", "")
        if not thumb or title in seen or not re.search(r"\.(jpe?g|png|webp)$", title, re.I) or not image_url_ok(thumb):
            continue
        seen.add(title)
        m = info.get("extmetadata", {})
        taken = _strip_tags(m.get("DateTimeOriginal", {}).get("value", ""))[:10]
        out.append({
            "url": thumb, "page": info.get("descriptionurl", ""),
            "caption": _strip_tags(m.get("ImageDescription", {}).get("value", ""))[:140] or title[5:].rsplit(".", 1)[0],
            "author": _strip_tags(m.get("Artist", {}).get("value", ""))[:80] or "Unknown",
            "license": _strip_tags(m.get("LicenseShortName", {}).get("value", "")) or "see file page",
            "date": taken if re.match(r"\d{4}", taken) else "date unknown",
        })
        if len(out) >= limit:
            break
    return out


def image_url_ok(url):
    host = urllib.parse.urlparse(url).hostname or ""
    return url.startswith("https://") and (host == "wikimedia.org" or host.endswith(".wikimedia.org"))


def safe_url(url):
    """An http(s) URL with a public-looking host name (no IPs, no localhost)."""
    try:
        u = urllib.parse.urlparse(url)
    except ValueError:
        return False
    host = u.hostname or ""
    if u.scheme not in ("http", "https") or "." not in host or host.endswith(".local") or host == "localhost":
        return False
    try:
        ipaddress.ip_address(host)
        return False  # bare IPs are never an official site
    except ValueError:
        return True


def website_loads(url):
    """Last resort for an AI-suggested website: does it really load?

    Only public addresses are fetched (guards against the AI being steered
    into probing internal hosts), with a short timeout and no body kept.
    """
    if not safe_url(url):
        return False
    host = urllib.parse.urlparse(url).hostname
    try:
        for info in socket.getaddrinfo(host, None):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 " + UA})
        with urllib.request.urlopen(req, timeout=6) as r:
            return r.status < 400
    except (urllib.error.URLError, socket.gaierror, TimeoutError, ValueError, OSError):
        return False


# ---- Weather: Open-Meteo forecast (free, no key, CC BY 4.0). About 16 days ahead; later dates have no forecast.
OPEN_METEO = "https://api.open-meteo.com/v1/forecast"
WEATHER_SOURCE = "Open-Meteo forecast (CC BY 4.0)"

# WMO weather code -> (label, mood, emoji). The mood picks the page's colors.
WMO = [
    ((0,), "Clear", "sunny", "☀️"), ((1, 2), "Partly cloudy", "sunny", "🌤️"), ((3,), "Overcast", "cloudy", "☁️"),
    ((45, 48), "Fog", "fog", "🌫️"), ((51, 53, 55, 56, 57), "Drizzle", "rain", "🌦️"),
    ((61, 63, 65, 66, 67, 80, 81, 82), "Rain", "rain", "🌧️"), ((71, 73, 75, 77, 85, 86), "Snow", "snow", "🌨️"),
    ((95, 96, 99), "Thunderstorms", "storm", "⛈️"),
]


def describe_weather(code, tmax, tmin, rain):
    """Label, mood, emoji and what to bring. Rules only, so it is easy to test."""
    label, mood, emoji = next(((l, m, e) for codes, l, m, e in WMO if code in codes), ("Unknown", "cloudy", "🌡️"))
    tips = []
    if mood == "snow":
        tips.append("Snow: boots with grip; trails and platforms may be icy.")
    if mood == "storm":
        tips.append("Thunderstorms: stay off exposed ridges and summits.")
    if rain is not None and rain >= 50 or mood == "rain":
        tips.append("Bring a rain jacket and waterproof shoes.")
    if tmax is not None and tmax < 0:
        tips.append("Freezing: warm layers, hat and gloves; watch for ice.")
    elif tmax is not None and tmax < 10:
        tips.append("Chilly: bring a warm jacket and layers.")
    elif tmax is not None and tmax > 28:
        tips.append("Hot: bring water and a sun hat.")
    if not tips:
        tips.append("Good weather for being outside. Dress in layers.")
    return {"label": label, "mood": mood, "emoji": emoji, "tips": tips}


def weather(lat, lon, first, last):
    """Daily forecast for first..last (date objects), or [] if those dates are beyond the forecast."""
    try:
        d = get_json(OPEN_METEO, {
            "latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "timezone": "America/New_York",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset",
            "start_date": first.isoformat(), "end_date": last.isoformat(),
        })["daily"]
    except urllib.error.HTTPError:  # 400 when the dates are past the forecast range
        return []
    days = []
    for i, day in enumerate(d["time"]):
        code, tmax, tmin = d["weather_code"][i], d["temperature_2m_max"][i], d["temperature_2m_min"][i]
        rain = d["precipitation_probability_max"][i]
        if code is None or tmax is None:
            continue
        days.append(dict(describe_weather(code, tmax, tmin, rain), date=day, code=code,
                         tmax_c=round(tmax), tmin_c=round(tmin) if tmin is not None else None,
                         rain_pct=rain, sunrise=(d["sunrise"][i] or "")[11:16], sunset=(d["sunset"][i] or "")[11:16]))
    return days


# ---- Opening hours from OpenStreetMap, through Nominatim's extratags (same 1 request/second limit).
# (The Overpass API was tried first, but its public servers often time out or return 502.)
HOURS_MAX_KM = 1.0
_STOP_WORDS = {"the", "and", "of", "at", "for", "center", "centre", "state", "park", "museum", "farm", "&"}


def _words(name):
    return {w for w in re.findall(r"[a-z0-9]+", (name or "").lower()) if w not in _STOP_WORDS} or \
        set(re.findall(r"[a-z0-9]+", (name or "").lower()))


def same_place(a, b):
    """Loose name match: one name's key words contained in the other's ("Stone Barns" ~ "Stone Barns Center")."""
    wa, wb = _words(a), _words(b)
    return bool(wa and wb) and (wa <= wb or wb <= wa or len(wa & wb) / len(wa | wb) >= 0.6)


def hours_lookup(name, town, lat, lon):
    """{"name", "opening_hours", "osm_url"} if OpenStreetMap has hours for this place (same name, within 1 km)."""
    o = nominatim(name, town)
    if not o or not o.get("opening_hours") or not same_place(name, o["title"]):
        return None
    if _km(lat, lon, o["lat"], o["lon"]) > HOURS_MAX_KM:
        return None
    return {"name": o["title"], "opening_hours": o["opening_hours"], "osm_url": o["osm_url"]}


def _km(lat1, lon1, lat2, lon2):
    import math
    r = math.pi / 180
    a = math.sin((lat2 - lat1) * r / 2) ** 2 + math.cos(lat1 * r) * math.cos(lat2 * r) * math.sin((lon2 - lon1) * r / 2) ** 2
    return 12742 * math.asin(math.sqrt(a))
