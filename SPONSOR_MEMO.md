# TrailTrain: Sponsor Memo

Emily Chen · NYU Stern, Building with AI · December 14, 2026 · [Live app](https://lc5909-starter.onrender.com)

## Recommendation: maintain for 30 days, then invest or sunset

TrailTrain turns a few words ("a farm where I can feed animals") into 2–3 car-free day trips from NYC, each checked against the MTA timetable so you can get home. The core promise works: every trip shown in the 10-case eval had a verified way home (10/10), and running it costs almost nothing. What's missing is evidence of demand: one outside tester and 0 of 5 planned interviews. Investing would pay to grow something no one has asked for. Sunsetting would discard a working, nearly free product before real users have tried it. So I'll keep it running at no extra cost and spend 30 days testing whether people come back.

## Usage (PostHog, Dec 8–15)

- **Visitors:** 5 (12 in launch week, down 58%), 6 sessions, about 9 minutes per session, 17% bounce rate, 1 of 6 sessions on mobile.
- **Workflow:** 5 started (`searched_trip`), 2 completed (`opened_plan`): **40% completion**. No trips saved or reviewed.
- **Replays:** a visitor opened the plan's folded sections and dragged steps to reorder the day, so the editable timeline is what people play with. The outside tester went from search to plan unaided. Weak spot: 3 of 5 searches never reached a plan.

## Costs

| Item | Amount |
|---|---|
| Build tokens | $40 (Claude Pro, $20/mo × 2) |
| Runtime API (OpenRouter, incl. evals) | $0.32 total |
| Cost per completed task | ≈ $0.002 in production (≈ $0.0008 per search; repeated words are cached); $0.16 if eval spend is included |
| Monthly hosting | $0 (Render, Supabase, PostHog free tiers); worst case ≈ $0.16/day under the 200-call daily cap |
| My hours | 26 (4 per build for Builds 1–4, 10 for Build 5) |
| **Total** | **$40.32 + 26 hours** |

## Failures and recoveries

1. **Half the AI replies broke.** The eval found 6 of 10 replies cut off mid-JSON because hidden "thinking" tokens used up the budget. *Recovered:* I turned off thinking, raised the budget and narrowed the prompt, and the score rose from 16/40 to 39/40.
2. **The AI invents places.** In 5 of 10 cases, at least a quarter of the suggestions failed the Wikipedia/OSM check. *Recovered by design:* unverified places are dropped with the reason shown. Two stricter prompts both scored worse, so I kept the baseline.
3. **Tests spent real money.** The first rate-limit test called OpenRouter. *Diagnosed:* a 0.5 s test took 7.8 s. *Recovered:* the AI is stubbed in tests, and that's now a rule in AGENTS.md.
4. **Ops.** The server only listened on localhost, so it failed on Render until it read HOST/PORT. A rollback drill restored the previous version in **15.8 s**.

## Risks and 30-day plan

- **Operational:** the free tier takes about 50 s to wake up. Train times are scheduled, not live. If the MTA download fails, search is down until the 5-minute retry. There is one maintainer.
- **Security:** the per-IP limit trusts a fakeable `X-Forwarded-For` header. There's no Content-Security-Policy and no moderation of public reviews.
- **Cost:** bounded by the 200-call daily cap and the $5 key limit. The real cost is my time.

**Weeks 1–2:** run the 5 interviews and share the link in 2 hiking/ski group chats. Find out why 3 of 5 searches don't reach a plan. Add an "open to visitors" check and close the header gap. **Week 3:** track return visits and saved trips, and ask whether people would pay. **Week 4:** **invest** ($7/mo Render Starter, live MTA delays) if at least 10 people complete a plan and 3 return or review a trip. Otherwise **sunset** and keep the repo as a portfolio piece.
