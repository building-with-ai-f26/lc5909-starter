# AGENTS.md — Coding Agent Operating Manual

> Give this file to your coding agent and check that it is using these instructions. Keep the stack, commands, and ground rules current.

## 1. Project Overview
- **What this repo builds:** TrailTrain, an agent that turns a few keywords ("this Wednesday, a farm where I can feed animals") into 2-3 illustrated day-trip or one-night plans from NYC, each verified to get you home on Metro-North or LIRR. Single-user for now; group features are out of scope until phase 2.
- **Primary user & core workflow:** [See the living PRD in `docs/index.html`]
- **Tech stack:** Python 3 standard library only (`http.server`), one vanilla HTML/JS page (Leaflet map from unpkg with SRI), preference memory in Supabase via its REST API (`app/memory.py`, `supabase/schema.sql`; anonymous ID in an HttpOnly cookie; off when the Supabase variables are empty). AI replies are cached in memory for the day, keyed by a hash of the words. One LLM call (OpenRouter, `app/llm.py`) suggests places (one more only if none pass the checks); `app/places.py` checks each one on Wikipedia / OpenStreetMap and fetches Wikimedia Commons photos, the official website and the Open-Meteo weather forecast; `app/transit.py` reads the official MTA GTFS timetables (downloaded at startup and daily) and `app/agent.py` verifies the trip home. Every train time comes from the timetable, never from the AI.

## 2. Commands
- **Install dependencies:** none (needs Python 3.9+)
- **Set up secrets:** `cp .env.example .env`, then put your OpenRouter key in `.env` (never commit it). Optional: `SUPABASE_URL` and `SUPABASE_SECRET_KEY` for preference memory (create the tables with `supabase/schema.sql`). Without a key (or without OpenRouter credit) the page loads but every search shows an error.
- **Run locally:** `python3 app/server.py`, then open http://localhost:8000 (needs internet: it downloads the MTA timetables at startup, about 5 MB, a few seconds). Use `PORT=8765 python3 app/server.py` if 8000 is taken.
- **Run deterministic tests:** `python3 -m unittest discover tests`
- **Run the live rate-limit check:** `python3 tests/live_rate_limit_check.py https://lc5909-starter.onrender.com` (expects 5 × 400, then 25 × 429; the calls are empty on purpose so none reaches the AI)
- **Run model evals:** `python3 evals/run_eval.py <label>` runs the 10-case keyword-search eval end to end (real model, Wikipedia/OSM, MTA timetables; about 10-20 OpenRouter calls, < $0.05, a few minutes) and writes `evals/results-<label>.md`/`.json`. Rubric: `evals/RUBRIC.md`. Run it after any change to the prompt, model or agent rules, and compare with `results-keyword-v1` (45/50).

## Project Structure
```
app/
  server.py            HTTP server + JSON API (/api/stations, /api/search, /api/me, /api/prefs, /api/forget, /api/my-trips, /api/reviews, /api/stats, /api/popular); loads MTA timetables in the background
  agent.py             The agent: AI ideas -> verified places -> trains there and back -> latest time to leave -> day timeline
  hours.py             Reads OpenStreetMap opening_hours: open or closed on a date (unknown formats are never guessed)
  alerts.py            MTA service alerts (GTFS-realtime JSON, no key): matched to a plan's trains, lines, stations and day
  memory.py            Supabase REST client: anonymous user prefs, last 10 searches, trips and reviews (prototype), accuracy stats; forget
  llm.py               One OpenRouter call: keywords -> up to 8 candidate places; validates the model's JSON
  places.py            Wikipedia / Wikidata / OpenStreetMap / Wikimedia Commons lookups; official-website check
  transit.py           MTA Metro-North + LIRR GTFS static timetables: direct and one-change journeys
  static/index.html    The whole UI (vanilla HTML/JS): search box, result cards, plan page with map + PostHog events
docs/
  index.html           Product Page on GitHub Pages: pitch, living PRD, build log, PostHog snippet
  assets/              Screenshots used on the Product Page
evals/                 10-case output-quality eval: RUBRIC.md, cases.json, run_eval.py, results-*.md
tests/                 unittest suites for transit, agent, llm, security, the editable timeline and offline pack, waiting panel and streamed search (timeline_check.js, offline_check.js, wait_check.js, stream_check.js; needs Node.js; skipped without it). Fake GTFS in gtfs_fixture.py; no network
render.yaml            Render deploy config (free web service, no database)
SECURITY.md            Security audit: checked, found, fixed, left
journal/               Build journals (one file per build)
.env.example           Variables to copy into a local, git-ignored .env
```
- **Analytics:** PostHog web snippet in both `app/static/index.html` and `docs/index.html`. The `phc_` project key is public by design; never commit a personal API key.

## 3. Non-Negotiable Engineering Rules
1. **Plan before coding:** Before touching multiple files, propose a brief plan and wait for approval.
2. **Small batches:** Make small, focused changes that can be reviewed and explained by a human in a single Pull Request.
3. **Explainability:** Avoid unnecessary abstractions or dependencies. Help the human builder understand the main components, what changed, why it matters, what could break, and how it was checked.
4. **Verify changes:** Run relevant checks. For a reproducible logic bug, use a failing test to demonstrate the fix when practical. Record manual checks and known limitations; follow the selected Build 4 evaluation track.
5. **Zero secrets in code:** Never hardcode API keys, tokens, or credentials. Always read from environment variables (`.env`) and update `.env.example` when new variables are needed.
6. **Stop when looping:** If a fix fails twice in a row, stop, summarize what failed, and ask the human before trying a third approach.
7. **Clean up what you start (from a real mistake):** When you start a local server for a manual check, keep its PID in a shell variable (`python3 app/server.py & SP=$!`) and `kill $SP` in the same command. Afterwards, run `pgrep -fl app/server.py` to confirm nothing is left running. *Why:* on Nov 22 the agent wrote the PID to a scratch folder that did not exist, so the chained commands stopped early and the server kept running in the background on port 8000.
8. **Never call paid APIs in tests:** Stub `agent.search` (or `llm.suggest_places`) in any test that goes through `/api/search`, and stub `agent.places.*` so tests never reach the web. *Why:* the first version of the rate-limit test let 5 calls reach OpenRouter whenever `.env` had a key. The giveaway was that a run that should take 0.5s took 7.8s.

## 4. Shipping
- **Host:** Render free web service, built from `render.yaml`. Start command: `python3 app/server.py` with `HOST=0.0.0.0`; Render sets `PORT`.
- **Secrets:** `OPENROUTER_API_KEY` is set only in the Render dashboard (Environment). Never in git, never in `render.yaml`.
- **Flow:** branch → PR → `python3 -m unittest discover tests` passes → the human merges to `main` → the human clicks **Manual Deploy** on Render.
- **After every deploy:** open the live URL on a phone and run one search. Run `tests/live_rate_limit_check.py <live-url>` and check that a PostHog session replay appears.
- **Known limits:** the free tier sleeps when idle (the first load takes about 50s), and a restart wipes the rate-limit counters.

## 5. Ask me first
Stop and ask the human before you:
- Merge to `main`, deploy, or change anything in the Render or PostHog dashboards.
- Add, rotate, or ask for any secret or API key, or change `.env` or the Render environment variables.
- Add a dependency, a database, sign-in, or a new paid API call.
- Loosen a security limit (rate limits, body size, caps) or delete a test.
- Delete files, rewrite git history, or force-push.
- Change what PostHog records about users.
