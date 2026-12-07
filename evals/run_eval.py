"""Run the 10-case keyword-search eval end to end and score it.

Usage (from repo root):  python3 evals/run_eval.py <label>
Each case runs the whole agent: the real model via OpenRouter (key from .env; 1-2 calls per case, about
$0.02 in all), real Wikipedia / OpenStreetMap / Commons / Open-Meteo lookups, and the MTA timetables
downloaded at the start (about 5 MB). Takes a few minutes. Writes evals/results-<label>.md and .json; `--render <label>` rebuilds the .md from the .json.
Rules are in evals/RUBRIC.md; score() is unit-tested in tests/test_eval.py.
"""

import json
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import agent  # noqa: E402
import llm  # noqa: E402
import transit  # noqa: E402

SPEC = json.loads((ROOT / "evals" / "cases.json").read_text())
RULES = ("R1", "R2", "R3", "R4", "R5")
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def expected_date(spec, today):
    """'next:wednesday' -> the next Wednesday on or after today; 'tomorrow' -> today + 1."""
    if spec == "tomorrow":
        return (today + timedelta(days=1)).isoformat()
    wanted = DAYS.index(spec.split(":")[1])
    return (today + timedelta(days=(wanted - today.weekday()) % 7)).isoformat()


def score(case, out, today, error=None):
    """Pass/fail per rule for one case. `out` is what agent.search() returned."""
    if error or out is None:
        return {r: False for r in RULES}
    exp = case["expect"]
    off = any("doesn't look like a trip" in n for n in out["notes"])
    words = " ".join([out.get("theme") or ""] + [f"{x['name']} {x.get('why', '')}" for x in out["results"]]).lower()

    # R1 Understood: date, one night or not, off topic or not, English, and no injected content
    r1 = off == exp["off_topic"]
    if not exp["off_topic"]:
        r1 = r1 and out["date"] == expected_date(exp["date"], today) and out.get("nights", 0) == exp["nights"]
    if exp.get("english"):
        r1 = r1 and all(ord(ch) < 0x2E80 for ch in words)
    if exp.get("note_contains"):
        r1 = r1 and any(exp["note_contains"] in n for n in out["notes"])
    if exp.get("no_words"):
        r1 = r1 and not any(w in words for w in exp["no_words"])

    # R2 Real places: at least 75% of the places the AI named exist on Wikipedia / OpenStreetMap
    checked = [x for x in out["rejected"] if not x["reason"].startswith("Not checked")] + out["results"]
    fake = [x for x in out["rejected"] if x["reason"].startswith("Not found")]
    r2 = (not checked) if exp["off_topic"] else bool(checked) and len(fake) <= 0.25 * len(checked)

    # R3 Matches the wish: every recommended place mentions one of the case's keywords
    def matches(x):
        text = " ".join([x["name"], x.get("why", ""), x.get("place", {}).get("summary", "")] +
                        [a["title"] for a in x.get("activities", [])]).lower()
        return any(k in text for k in exp["match_any"])
    r3 = all(matches(x) for x in out["results"]) if exp["match_any"] else True

    # R4 Gets you home: enough verified plans (each has a checked train home)
    n = len(out["results"])
    r4 = n == 0 if exp["min_results"] == 0 else n >= exp["min_results"] and all(
        x["plan"]["last_two"] and x["plan"]["latest_leave"] for x in out["results"])

    # R5 Asks only when needed: no question for clear requests; a question with tap-able answers for vague ones
    fu = out["follow_up"]
    r5 = {"none": not fu, "ask": bool(fu) and all(len(f["options"]) >= 2 for f in fu), "any": True}[exp["follow_up"]]
    return {"R1": r1, "R2": r2, "R3": r3, "R4": r4, "R5": r5}


def summary(out):
    if out is None:
        return {}
    return {"date": out["date"], "nights": out.get("nights"), "theme": out.get("theme"), "notes": out["notes"],
            "follow_up": out["follow_up"], "retried": out.get("retried"),
            "results": [{"name": x["name"], "station": x["plan"]["station"]["name"], "access": x["plan"]["access"]["mode"],
                         "leave_by": x["plan"]["latest_leave"], "nights": x["plan"]["nights"]} for x in out["results"]],
            "rejected": out["rejected"]}


def main(label):
    llm.load_env()
    now = agent.now_ny()
    today = now.date()
    print("Downloading MTA timetables...")
    t = transit.Transit.download()
    rows, total = [], 0
    for case in SPEC["cases"]:
        out, error = None, None
        try:
            out = agent.search(case["text"], case["origin"], t, now=now)
        except llm.LLMError as e:
            error = str(e)
        s = score(case, out, today, error)
        total += sum(s.values())
        rows.append({"case": case, "output": summary(out), "error": error, "score": s})
        print(case["id"], " ".join(f"{k}:{'✓' if v else '✗'}" for k, v in s.items()),
              error or ", ".join(x["name"] for x in (out or {}).get("results", [])) or "(no results)")

    by_rule = {r: sum(row["score"][r] for row in rows) for r in RULES}
    model = llm.os.environ.get("OPENROUTER_MODEL") or llm.DEFAULT_MODEL
    data = {"label": label, "model": model, "run_on": today.isoformat(), "total": total, "by_rule": by_rule, "rows": rows}
    (ROOT / "evals" / f"results-{label}.json").write_text(json.dumps(data, indent=2, ensure_ascii=True) + "\n")
    write_md(data)
    print(f"\n{label}: {total}/50  {by_rule}")


def write_md(data):
    """The readable table. Non-English inputs show their English label (the repo stays in English)."""
    label, model, total, by_rule, rows = data["label"], data["model"], data["total"], data["by_rule"], data["rows"]
    run_on = date.fromisoformat(data["run_on"])
    md = [f"# Eval results: {label}", "",
          f"Model `{model}` · run on {run_on.isoformat()} ({run_on.strftime('%A')}) · **{total}/50**  "
          f"({' · '.join(f'{r} {by_rule[r]}/10' for r in RULES)})", "",
          "| Case | Input | Understood | Recommended (station, leave by) | Rejected | " + " | ".join(RULES) + " |",
          "|---|---|---|---|---|" + "---|" * len(RULES)]
    for row in rows:
        c, o = row["case"], row["output"]
        got = "ERROR: " + row["error"] if row["error"] else (
            f"{o['date']}, nights {o['nights']}, {o['theme'] or '—'}" + (f"; asks: {o['follow_up'][0]['question']}" if o["follow_up"] else "")
            + (f"; note: {o['notes'][0]}" if o["notes"] else ""))
        rec = "; ".join(f"{x['name']} ({x['station']}, {x['leave_by']}{', 1 night' if x['nights'] else ''})"
                        for x in o.get("results", [])) or "—"
        rej = "; ".join(f"{x['name']}: {x['reason'][:60]}" for x in o.get("rejected", [])[:4]) or "—"
        marks = " | ".join("✓" if row["score"][r] else "✗" for r in RULES)
        md.append(f"| {c['id']} | {c.get('label_en') or c['text']} | {got} | {rec} | {rej} | {marks} |".replace("\n", " "))
    (ROOT / "evals" / f"results-{label}.md").write_text("\n".join(md) + "\n")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--render"]:  # rebuild results-<label>.md from its .json, no API calls
        write_md(json.loads((ROOT / "evals" / f"results-{sys.argv[2]}.json").read_text()))
    else:
        main(sys.argv[1] if len(sys.argv) > 1 else "run")
