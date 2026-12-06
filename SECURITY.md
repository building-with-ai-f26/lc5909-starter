# SECURITY.md: TrailTrain security audit

**Audit date:** Nov 23, 2026 (updated Dec 6, 2026: group trips removed) · **Lane:** Beginner (one live Render web service) · **Auditor:** Emily Chen with Claude Code

## What the app holds
- **No database, no sign-in, nothing stored.** Since Dec 6 the app plans for one person: `/api/plan` takes a starting station, a fitness level, a budget number, and two times, returns a plan, and keeps nothing. **No names, emails, phone numbers, passwords, or payment data.**
- **Access model:** there are no trips or links any more. The group trip endpoints (`/api/trips`, `/join`, `/delay`) and the simulated delay feed were removed.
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

## What I found and fixed
| Finding | Severity | Fix |
|---|---|---|
| `/api/parse` could be looped to burn LLM credit | High | Per-IP limit: **5 calls/min**. Also a **global cap of 200 AI calls/day** (`PARSE_DAILY_CAP`), which holds even if someone fakes their IP. |
| Unlimited trip creation, joins, and delays (memory DoS) | Medium | Per-IP limit: **10 write calls/min** returns `429`. Caps: 500 trips per server, 30 people per trip, 100 notifications per trip, delay of 1–240 min. *(Dec 6: those endpoints are gone; the same 10/min limit now covers `/api/plan`.)* |
| Huge or malformed bodies could raise errors or use memory | Medium | Bodies over 10 KB, invalid JSON, and non-object JSON all return `400`. Fields are cast to strings and times are checked with the HH:MM regex. |
| Trip ID was only 40 bits | Low | Raised to 96 bits. |
| No security headers | Low | Added `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Referrer-Policy: no-referrer`. |
| Server only listened on `127.0.0.1:8000` | (deploy blocker) | Reads `HOST` and `PORT` from the environment; Render sets them. |
| XSS | None found | All dynamic HTML already went through `esc()`. |

## How it is proven
- `tests/test_security.py`, run with `python3 -m unittest discover tests`:
  - 30 plan calls give **10 × 200, then 20 × 429**.
  - 30 AI-parse calls give **25 × 429**. In this test the LLM is replaced with a stub, so it makes no network calls and costs nothing.
  - Oversized and non-object bodies are refused with **400**.
  - A plan with an unknown station or a negative budget returns **400**.
  - The removed group endpoints (`/api/trips`, `/join`) return **404**.
- On the live site, `python3 tests/live_rate_limit_check.py https://lc5909-starter.onrender.com` prints every status and a summary line. The screenshot of the refusal is in the build submission.

## What is left (known risks)
- **Fakeable IP:** the per-IP limit trusts the first `X-Forwarded-For` value, which a client can fake to dodge it. The global daily AI cap still bounds spend. Next step: check how Render builds this header and use the entry its proxy adds.
- **Per-process limits:** rate-limit counters live in memory and reset on restart. This is acceptable for a class demo.
- **No Content-Security-Policy yet:** the PostHog snippet is inline and loads from posthog.com, so a CSP needs testing so that session replay keeps working.
- **Sample timetable:** the timetable is not verified against MTA. This is a safety risk for real trips (missing the last train), and the UI labels it on every plan.
- **HTTPS** is handled by Render, not by the app.
