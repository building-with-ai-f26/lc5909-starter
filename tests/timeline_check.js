// Checks the page's editable timeline (retime + fitMessage in app/static/index.html) on plans made
// from the fake timetable. Run by tests/test_timeline.py; needs Node.js.
const fs = require("fs");
const path = require("path");
const html = fs.readFileSync(path.join(__dirname, "..", "app", "static", "index.html"), "utf8");
const js = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].pop()[1];
const grab = (re) => { const m = js.match(re); if (!m) throw new Error("not found: " + re); return m[0]; };
const fn = (name) => grab(new RegExp("\\nfunction " + name + "\\([\\s\\S]*?\\n}\\n"));
eval(grab(/const esc = .*;\n/) + grab(/const hhmm = .*;\n/) + fn("retime") + fn("fitMessage") + fn("sunsetOn")
  + "globalThis.retime = retime; globalThis.fitMessage = fitMessage; globalThis.hhmm = hhmm;");
const assert = require("assert");
const P = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const d = P.day, n = P.night;
const A = (id, minutes, day = 1) => ({ id, title: "x" + id, minutes, day });
// Day trip: arrive 09:30ish, 2 activities 3h total, suggested 16:00 train
let r = retime(d, [A(0, 120), A(1, 60)]);
assert.equal(r.fit, "ok"); assert.equal(r.train.dep, "16:00");
const acts = r.steps.filter((s) => s.kind === "activity");
assert.equal(acts[0].time, hhmm(d.at_place_min)); assert.equal(acts[1].time, hhmm(d.at_place_min + 120));
// Reordered: same total, second activity now first
r = retime(d, [A(1, 60), A(0, 120)]);
assert.equal(r.steps.filter((s) => s.kind === "activity")[0].title, "x1"); assert.equal(r.fit, "ok");
// Longer: past the 16:00 train -> 18:00 (second-to-last) still works
r = retime(d, [A(0, 300), A(1, 120)]);
assert.equal(r.fit, "later"); assert.equal(r.train.dep, "18:00");
assert.ok(r.steps[r.steps.length - 1].title.startsWith("Train T3")); assert.ok(r.steps[r.steps.length - 2].title.startsWith("Head back"));
// Even longer -> only the last train (20:00)
r = retime(d, [A(0, 300), A(1, 300)]);
assert.equal(r.fit, "last"); assert.equal(r.train.dep, "20:00");
r = retime(d, [A(0, 300), A(1, 300), A(2, 300)]);
assert.equal(r.fit, "miss");
assert.ok(fitMessage(d, r).includes("Too long"));
// Overnight: moving B to day 1 leaves day 2 empty and keeps the stay in between
r = retime(n, [A(0, 120), A(1, 60)]);
const kinds = r.steps.map((s) => s.kind + s.day);
assert.ok(kinds.indexOf("stay1") > kinds.lastIndexOf("activity1"));
assert.equal(r.steps.filter((s) => s.day === 2 && s.kind === "activity").length, 0);
assert.equal(r.fit, "ok");
// Overnight day 2 too long -> later train on day 2 (15:00 suggested, 17:30 last)
r = retime(n, [A(0, 60), A(1, 400, 2)]);
assert.equal(r.train.dep, "17:30"); assert.ok(["last", "later"].includes(r.fit));
// Day 1 running late gives a check-in warning
r = retime(n, [A(0, 500), A(1, 60, 2)]);
assert.ok(fitMessage(n, r).includes("late check-in"));
// Sunset: the day trip's forecast says dark at 16:30
r = retime(d, [A(0, 120), A(1, 60)]);
assert.ok(!fitMessage(d, r).includes("Sunset"));            // ends before dark
r = retime(d, [A(0, 300), A(1, 180)]);
assert.ok(fitMessage(d, r).includes("Sunset is at 16:30"));  // ends after dark (~17:30)
console.log("retime: all checks pass");
