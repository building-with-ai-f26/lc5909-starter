# SECURITY.md: TrailTrain security audit

**Audit date:** Nov 23, 2026 (updated Dec 6, 2026: group trips removed; keyword search added) · **Lane:** Beginner (one live Render web service) · **Auditor:** Emily Chen with Claude Code

## What the app holds
- **Dec 6: preference memory in Supabase.** Each browser gets a random UUID in an `HttpOnly; SameSite=Lax` cookie (`Secure` behind HTTPS); page scripts can't read it, and the server never accepts an ID from the request body, only a well-formed UUID from the cookie. Stored per ID: preferences (station, trip length, °F/°C, validated against a whitelist) and the last 10 searches (text, station, length, date). No name, email, IP or location. Only the server talks to Supabase, with `SUPABASE_SECRET_KEY` (in `.env` / Render only); Row Level Security is on with no policies, so the public API key can't read the tables. **Forget me** deletes the user's rows (cascade) and the cookie. `/api/prefs` and `/api/forget` have their own limit (30/min per IP). If Supabase is down or not configured, memory turns off and search still works.
- **Dec 7: trips and reviews (prototype).** `/api/my-trips` saves a plan summary (whitelisted keys, short strings); `/api/reviews` (POST) saves a review only for a trip owned by the cookie's ID, with every answer checked against a fixed list, stars 1-5, text at most 1000 characters. Reviews are private unless the reviewer ticks "share publicly". `GET /api/reviews?place=` returns public reviews with no IDs (only the trip month); `GET /api/stats` returns aggregate percentages only, never text. `GET /api/popular` returns places from all saved trips with anonymous counts and average stay only (no IDs, no dates, no text); saved trips accept only Wikimedia photo URLs and coordinates around New York. All are rate limited (30/min per IP) and escaped on the page. **Known gaps:** no moderation or abuse reporting yet, and one person can post many reviews by clearing cookies. **Forget me** deletes trips and reviews too (cascade).
- **No sign-in; nothing else stored on disk.** (Dec 6: the server keeps up to 200 AI replies in memory for the day, keyed by a SHA-256 hash of the words, so the same search gives the same places. The typed text is not kept, and a restart wipes the cache.) Since Dec 6 the app plans for one person: `/api/plan` takes a starting station, a fitness level, a budget number, and two times, returns a plan, and keeps nothing. **No names, emails, phone numbers, passwords, or payment data.**
- **Access model:** there are no trips or links any more. The group trip endpoints (`/api/trips`, `/join`, `/delay`) and the simulated delay feed were removed.
- **Dec 6 search flow:** `/api/search` takes up to 500 characters of text, a station ID, an optional date, and a trip length (`any`, `day` or `overnight`; anything else is refused with 400), an optional `latest` departure (HH:MM, else 400), an optional `stream: true` (the same answer as NDJSON lines, ending in `done` or `error`), and an optional `exclude` list of place names already shown (at most 50 strings of 1-100 characters, else 400). It makes one AI call (two if nothing passes the checks: the fallback retry also counts against the 200/day cap, and is skipped once the cap is reached, or when the user has stopped the search and closed the connection) and then calls public, keyless APIs (MTA GTFS, Wikipedia, Wikidata, OpenStreetMap Nominatim, Wikimedia Commons, Open-Meteo weather, MTA GTFS-realtime service alerts; only the place's coordinates and dates are sent) with a generic User-Agent that names no person. The browser's location (the **Near me** button) is used only in the browser to pick the nearest station and is never sent to the server.
- **Only secret:** `OPENROUTER_API_KEY`. It lives in `.env` locally and in Render's environment settings in production.

Because there is no database, the proof test is **"the rate limit stops 30 calls"**.

## What I checked
| # | Area | How I checked it |
|---|---|---|
| 1 | Secrets in git | Searched the full git history for `sk-or-` / key values: only the `.env.example` placeholder. Confirmed `.env` is git-ignored. |
| 2 | LLM cost abuse | Looked at `/api/parse`: anyone could call it in a loop and spend my OpenRouter credit. |
| 3 | Write-endpoint abuse | `/api/trips`, `/join`, `/delay` had no limit. A script could create unlimited trips and fill memory. |
| 4 | Request bodies | Tried huge bodies, non-JSON, a JSON array instead of an object, and wrong types (lists, objects) in fields. |
| 5 | XSS | Every place the page writes user or model text uses `innerHTML`. Checked that each one goes through `esc()`. |
| 6 | Trip ID guessing | The ID was `token_urlsafe(5)` (40 bits). |
| 7 | Prompt injection | The model only fills form fields. `llm.normalize()` validates every value (date, HH:MM, group size 1–30, supported route), and the organizer confirms before anything is saved. Train times never come from the model. |
| 8 | Response headers | Checked for clickjacking, MIME sniffing, and the trip link leaking via `Referer`. |
| 9 | Analytics privacy | PostHog events record which fields were parsed, never the typed description. |
| 10 | Server-side requests (Dec 6) | The AI can suggest a website URL, and the server opens it to check that it loads. A prompt injection could point that at an internal address. |
| 11 | Third-party content (Dec 6) | Wikipedia text, photo captions, and AI text are shown on the page. |

## What I found and fixed
| Finding | Severity | Fix |
|---|---|---|
| `/api/parse` could be looped to burn LLM credit | High | Per-IP limit: **5 calls/min**. Also a **global cap of 200 AI calls/day** (`PARSE_DAILY_CAP`), which holds even if someone fakes their IP. |
| Unlimited trip creation, joins, and delays (memory DoS) | Medium | Per-IP limit: **10 write calls/min** returns `429`. Caps: 500 trips per server, 30 people per trip, 100 notifications per trip, delay of 1–240 min. *(Dec 6: those endpoints are gone. The only POST is `/api/search`, which makes an AI call, so it keeps the stricter 5/min AI limit and the 200/day global cap.)* |
| Huge or malformed bodies could raise errors or use memory | Medium | Bodies over 10 KB, invalid JSON, and non-object JSON all return `400`. Fields are cast to strings and times are checked with the HH:MM regex. |
| Trip ID was only 40 bits | Low | Raised to 96 bits. |
| No security headers | Low | Added `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Referrer-Policy: no-referrer`. |
| Server only listened on `127.0.0.1:8000` | (deploy blocker) | Reads `HOST` and `PORT` from the environment; Render sets them. |
| XSS | None found | All dynamic HTML already went through `esc()`. |
| AI-suggested URL could probe internal hosts (SSRF) | Medium | `places.website_loads()` only fetches http(s) URLs whose host is a name (not an IP) that resolves to public addresses; 6s timeout. Websites from Wikidata / Wikipedia / OSM are preferred and not fetched. |
| Unsafe links or images from third parties | Low | Links render only if they start with http(s); photo URLs must be on `*.wikimedia.org`; all text is escaped. Leaflet is loaded with Subresource Integrity hashes. |

## How it is proven
- `tests/test_security.py`, run with `python3 -m unittest discover tests`:
  - 30 search calls give **5 × 200, then 25 × 429** (each search is one AI call, so it uses the old 5/min AI limit; the agent is stubbed, so no network and no cost).
  - 30 AI-parse calls give **25 × 429**. In this test the LLM is replaced with a stub, so it makes no network calls and costs nothing.
  - Oversized and non-object bodies are refused with **400**.
  - A search with empty text, an unknown station, or a date outside the next 30 days returns **400**.
  - The removed endpoints (`/api/trips`, `/api/plan`, `/api/parse`) return **404**.
- On the live site, `python3 tests/live_rate_limit_check.py https://lc5909-starter.onrender.com` prints every status and a summary line. The screenshot of the refusal is in the build submission.

## What is left (known risks)
- **Fakeable IP:** the per-IP limit trusts the first `X-Forwarded-For` value, which a client can fake to dodge it. The global daily AI cap still bounds spend. Next step: check how Render builds this header and use the entry its proxy adds.
- **Per-process limits:** rate-limit counters live in memory and reset on restart. This is acceptable for a class demo.
- **No Content-Security-Policy yet:** the PostHog snippet is inline and loads from posthog.com, so a CSP needs testing so that session replay keeps working.
- **Scheduled, not live:** train times come from the official MTA GTFS timetable, but there is no live delay data yet. The UI says "scheduled times, not live" and plans for the second-to-last train, keeping the last one as a backup.
- **Redirects:** `website_loads()` checks the first host only; a public site that redirects to an internal address is not re-checked. Low risk (only the status code is read) but worth closing.
- **Third-party uptime:** if Wikipedia, OpenStreetMap or Commons is slow, a search can take 10-20 seconds; if the MTA download fails at startup, search returns 503 until the next retry (every 5 minutes).
- **HTTPS** is handled by Render, not by the app.
