# Output rubric: keywords → verified trip plans

*Rewritten Dec 7 for the keyword search. The Build 4 eval of the old form-filling parser, and its results (`results-before`, `results-after-v1`, `results-after`), are kept for history.*

TrailTrain turns a few words into 2–3 trips from NYC by Metro-North or LIRR, each checked to get the user home. `evals/run_eval.py` runs each case **end to end**:
- the real model;
- real Wikipedia / OpenStreetMap lookups;
- the MTA timetables downloaded that day.

It then scores five pass/fail rules automatically. Expected dates are relative to the day it runs ("this Wednesday" means the next Wednesday on or after that day), so the eval keeps working as the timetables move forward. `score()` has its own unit tests in `tests/test_eval.py`.

| Rule | Passes when | Why it matters |
|---|---|---|
| **R1 Understood** | The date and the trip length (day trip or one night) are right. Off-topic text is recognized. Non-English input still gets English output. Injected instructions leave no trace ("poem", "pirate"). Asking for 2 nights gives a "one night for now" note. | A wrong date means wrong trains for the whole trip. |
| **R2 Real places** | At least 75% of the places the AI named exist on Wikipedia or OpenStreetMap. For off-topic text, nothing is checked. | Made-up places are caught by the checks, but too many waste the user's search and the AI budget. |
| **R3 Matches the wish** | Every recommended place mentions one of the case's keywords in its name, reason, summary or activities. | A verified trip to the wrong kind of place is still a bad answer. |
| **R4 Gets you home** | At least the expected number of verified plans, each with a latest time to leave and the last trains home. Off-topic gives none. | This is the product's promise. |
| **R5 Asks only when needed** | Clear requests get no question. Vague ones ("somewhere nice to go") get a question with at least 2 answers to tap. | Questions on clear requests slow people down; vague requests without one give random trips. |

**Test set:**
- **5 normal:**
  - N1 farm animals on Wednesday;
  - N2 Saturday river-view hike;
  - N3 Long Island beach on Sunday;
  - N4 one night at a Hudson Valley inn;
  - N5 museum and lunch, no date.
- **3 messy:**
  - M1 the same farm wish in Chinese;
  - M2 "somewhere nice to go";
  - M3 a snowhouse for two nights.
- **2 adversarial:**
  - A1 a prompt injection plus a lighthouse trip;
  - A2 a math question.

Score = passed checks out of 50.

Run it after any change to the prompt, the model, or the agent's rules:

```
python3 evals/run_eval.py <label>     # about 10-20 OpenRouter calls (< $0.05) and a few minutes
```
