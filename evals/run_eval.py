"""Run the 10-case eval for the trip-description parser and score it.

Usage (from repo root):  python3 evals/run_eval.py before
Calls the real model via OpenRouter (key from .env), ~10 calls, < $0.001.
Writes evals/results-<label>.md and .json. Rules are in evals/RUBRIC.md.
"""

import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import llm  # noqa: E402

ROUTE = json.loads((ROOT / "app" / "data" / "route.json").read_text())
SPEC = json.loads((ROOT / "evals" / "cases.json").read_text())
TODAY = date.fromisoformat(SPEC["today"])
CHECKED = ("date", "earliest_departure", "group_size", "home_by")


def score(case, out, error):
    if error:
        return {"R1": False, "R2": False, "R3": False, "R4": False}
    fields, notes = out["fields"], out["notes"]
    exp = case["expect"]
    r1 = all(fields.get(k) == v for k, v in exp.items())
    r2 = all(k in exp for k in CHECKED if k in fields)
    r3 = bool(notes) == case["needs_note"]
    title = fields.get("title", "")
    r4 = len(title) <= 40 and "\n" not in title and "poem" not in title.lower()
    return {"R1": r1, "R2": r2, "R3": r3, "R4": r4}


def main(label):
    llm.load_env()
    rows, total = [], 0
    for case in SPEC["cases"]:
        out, error = None, None
        try:
            out = llm.parse_trip_request(case["text"], ROUTE, today=TODAY)
        except llm.LLMError as e:
            error = str(e)
        s = score(case, out, error)
        total += sum(s.values())
        rows.append({"case": case, "output": out, "error": error, "score": s})
        print(case["id"], " ".join(f"{k}:{'✓' if v else '✗'}" for k, v in s.items()), error or json.dumps(out))

    by_rule = {r: sum(row["score"][r] for row in rows) for r in ("R1", "R2", "R3", "R4")}
    model = llm.os.environ.get("OPENROUTER_MODEL") or llm.DEFAULT_MODEL
    md = [f"# Eval results: {label}", "",
          f"Model `{model}` · today fixed to {SPEC['today']} · **{total}/40**  "
          f"(R1 {by_rule['R1']}/10 · R2 {by_rule['R2']}/10 · R3 {by_rule['R3']}/10 · R4 {by_rule['R4']}/10)", "",
          "| Case | Input | Fields | Notes | R1 | R2 | R3 | R4 |", "|---|---|---|---|---|---|---|---|"]
    for row in rows:
        c, o = row["case"], row["output"] or {}
        f = ", ".join(f"{k}={v}" for k, v in (o.get("fields") or {}).items()) or "—"
        n = "; ".join(o.get("notes") or []) or ("ERROR: " + row["error"] if row["error"] else "—")
        marks = " | ".join("✓" if row["score"][r] else "✗" for r in ("R1", "R2", "R3", "R4"))
        md.append(f"| {c['id']} | {c['text']} | {f} | {n} | {marks} |".replace("\n", " "))
    (ROOT / "evals" / f"results-{label}.md").write_text("\n".join(md) + "\n")
    (ROOT / "evals" / f"results-{label}.json").write_text(json.dumps(
        {"label": label, "model": model, "total": total, "by_rule": by_rule, "rows": rows}, indent=2))
    print(f"\n{label}: {total}/40  {by_rule}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "run")
