# TrailTrain: Sponsor Memo

Emily Chen · NYU Stern, Building with AI · December 14, 2026
Live app: https://lc5909-starter.onrender.com · Product Page: `docs/index.html`

## Recommendation: maintain for 30 days, then decide whether to invest

TrailTrain turns a few words ("this Wednesday, a farm where I can feed animals") into 2–3 car-free day trips from NYC. Each trip is checked against the official MTA timetable so you know you can get home. The core promise works: in the 10-case eval, every trip shown had a verified way home (10/10). Running it costs almost nothing ($0 a month for hosting, under $0.001 per search). What I don't have yet is evidence of demand. One outside tester finished the workflow without help, but I have done 0 of the 5 planned user interviews. Investing now would mean paying to grow something no one has asked for. Shutting it down would throw away a working, nearly free product before it has been tested with real users. So I recommend keeping it running at its current cost and spending the next 30 days finding out whether car-free New Yorkers come back to it.

## Usage

- **PostHog visitors (Dec 8–15):** 5 unique visitors, 6 sessions, 10 pageviews, average session 8m 56s, bounce rate 17%. The week before (launch week, Dec 1–7) had 12 visitors and 45 pageviews, so traffic fell 58% once class testing ended. All visitors were in the US; 5 of 6 sessions were on desktop, 1 on mobile.
- **Workflow starts (`searched_trip`):** 5. **Completions (`opened_plan`, i.e. a verified plan opened):** 2, a **40% completion rate**. One visitor used "Near me" (`used_location`). Nobody saved a trip or left a review this week (`saved_trip`, `sent_review`: 0).
- **What the replays showed:** a visitor on the plan page opened its folded sections (trains home, hours and cost, reviews, offline pack) and dragged steps to reorder the day. That suggests the timeline is the feature people play with. The outside tester got from search to plan page unaided. The weak spot is the funnel: 3 of 5 searches never led to an opened plan, and visitors stay long (about 9 minutes) but don't come back. The numbers are too small to prove demand either way.

## Costs

| Item | Amount |
|---|---|
| Build tokens (Claude Code / agent subscription) | $40 (Claude Pro, $20/mo × 2 months, Nov–Dec) |
| Runtime API (OpenRouter, Builds 1–5, incl. evals and testing) | $0.32 total ($0 + $0 + $0.01 + $0.31) |
| Cost per completed task | ≈ $0.0008 per search (900 in + 1,500 out tokens on Claude Haiku 5.5). Repeated words are cached for the day, so they cost $0. This week in production: 5 searches ≈ $0.004 ÷ 2 completed plans ≈ **$0.002 per completed task**. With all build-time eval and testing spend included: $0.32 ÷ 2 = $0.16 |
| Monthly hosting | $0 (Render, Supabase and PostHog free tiers). Worst case is capped at 200 AI calls a day ≈ $0.16/day, with a $5 credit limit on the key |
| My hours | 4 each for Builds 1–4 + 10 for Build 5 = **26 hours** |
| **Total sprint cost** | **$40.32 + 26 hours** |

## Failures and recoveries

1. **Half the AI replies were broken (Build 4).** The eval showed 6 of 10 replies cut off mid-JSON: hidden "thinking" tokens used up the reply budget, so users would have seen "not valid JSON" about half the time. *Diagnosed* with the 10-case eval rather than from guesses (I had expected wrong dates). *Recovered* by turning thinking off and raising the budget, then narrowing an over-correcting prompt. Score went from 16/40 to 39/40.
2. **The AI names places that don't exist.** In 5 of 10 cases at least a quarter of the suggested places failed the Wikipedia/OpenStreetMap check. *Recovered* by design: unverified places are dropped with the reason shown, and one retry asks for different places. I tried two stricter prompts. Both scored worse (39 and 44 vs 45/50), so I kept the baseline. An offshore lighthouse still slips through.
3. **Tests quietly spent real money.** The first rate-limit test sent 5 calls to OpenRouter. *Diagnosed* because a 0.5 s test took 7.8 s. *Recovered* by stubbing the AI in tests and adding it as a rule in AGENTS.md.
4. **Ops slips.** The server only listened on localhost, so it couldn't run on Render until it read HOST/PORT. The agent also left a local server running on port 8000 (now a cleanup rule). A rollback drill on Render restored the previous version in **15.8 s**.

## Risks and next steps

- **Operational:** the free tier sleeps, so the first load takes about 50 s. Times come from the published timetable, not live data. A failed MTA download makes search return 503 until the 5-minute retry. Slow Wikipedia/OSM responses make a search take 10–20 s. There is one maintainer.
- **Security:** the per-IP limit trusts a fakeable `X-Forwarded-For` (the daily cap still bounds spend). There is no Content-Security-Policy yet. Public reviews have no moderation. Rate-limit counters reset when the server restarts.
- **Cost:** spend is bounded by the 200-call daily cap and the $5 key limit. The real cost risk is my time, not money.

**30-day plan (maintain):**
- **Week 1:** run the 5 user interviews and send the live link to 2 hiking/ski group chats.
- **Week 2:** fix the top replay friction point. Add an "open to visitors" check (to drop places like offshore lighthouses). Close the `X-Forwarded-For` and redirect gaps.
- **Week 3:** watch week-2 return visits and `saved_trip` → `sent_review` in PostHog. Ask reviewers whether they would pay, and how much.
- **Week 4, decision:** **invest** (about $7/mo Render Starter to remove cold starts, add live MTA delays) if at least 10 people complete a plan and 3 come back or review a real trip. Otherwise **sunset**: keep the repo and Product Page as a portfolio piece and turn off the paid key.
