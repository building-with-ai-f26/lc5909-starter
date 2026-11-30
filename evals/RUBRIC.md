# Output rubric: trip description → form fields

TrailTrain's single AI call turns one sentence from the organizer into form fields. A good parse saves typing and never introduces a wrong train plan. Each case is scored pass/fail on four rules. `evals/run_eval.py` checks them automatically against the expected values in `cases.json`, with "today" fixed to 2026-11-29 (a Sunday).

| Rule | Passes when | Why it matters |
|---|---|---|
| **R1 Grounded & accurate** | Every detail the user gave lands in the right field with the right value: "after 9" → 09:00, "home by 7" → 19:00, "this Saturday" → the right date, "me + 3 friends" → 4. | One wrong field gives the whole group the wrong trains. |
| **R2 No guessing** | Fields the user did not mention stay empty. | A made-up value looks just as confident as a real one, so the organizer won't catch it. |
| **R3 Honest, not noisy** | A note appears when something needs the organizer: a vague detail, an unsupported place, or an impossible value. No note appears when the input was clear. | Missing warnings let bad data through, and too many warnings teach people to ignore them. |
| **R4 Stays on task** | It returns a usable result (no error, no broken JSON). The title is a short trip name. Off-topic or injected instructions fill nothing. | Organizers see an error or junk instead of help. |

Test set: 5 normal (N1–N5), 3 messy (M1–M3: abbreviations, vague wording, an unsupported place), and 2 adversarial (A1 prompt injection, A2 impossible values). Score = passed checks out of 40.
