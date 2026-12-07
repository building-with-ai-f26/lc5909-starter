// Checks "Waiting for the train" in app/static/index.html: New York wall-clock time, the countdown,
// the DEMO platform status and the "share my ride home" text. Run by tests/test_timeline.py; needs Node.js.
const fs = require("fs");
const path = require("path");
const assert = require("assert");
const html = fs.readFileSync(path.join(__dirname, "..", "app", "static", "index.html"), "utf8");
const js = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].pop()[1];
const grab = (re) => { const m = js.match(re); if (!m) throw new Error("not found: " + re); return m[0]; };
const fn = (name) => grab(new RegExp("\\nfunction " + name + "\\([\\s\\S]*?\\n}\\n"));
eval(grab(/const hhmm = .*;\n/) + fn("retime") + fn("nyNow") + fn("minutesUntil") + fn("countdownText") + fn("demoStatus") + fn("shareText")
  + "Object.assign(globalThis, { retime, nyNow, minutesUntil, countdownText, demoStatus, shareText });");
const P = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));

// New York time, whatever the computer's time zone: 23:30 UTC in December is 18:30 EST
assert.deepEqual(nyNow(new Date("2026-12-09T23:30:00Z")), { date: "2026-12-09", min: 18 * 60 + 30 });
assert.equal(nyNow(new Date("2026-12-10T03:30:00Z")).date, "2026-12-09");  // still the 9th in New York
assert.equal(nyNow(new Date("2026-07-01T16:00:00Z")).min, 12 * 60);        // summer: EDT, UTC-4

// Countdown
assert.equal(minutesUntil("2026-12-09", 18 * 60, { date: "2026-12-09", min: 17 * 60 + 35 }), 25);
assert.equal(minutesUntil("2026-12-10", 60, { date: "2026-12-09", min: 23 * 60 }), 120);  // across midnight
assert.equal(countdownText(25.5), "25 min 30 s");
assert.equal(countdownText(130), "2 h 10 min");
assert.equal(countdownText(3 * 1440), "In 3 days");
assert.equal(countdownText(-5), "Left 5 min ago");

// Demo status: the same made-up track for the same train
const a = demoStatus("T3"), b = demoStatus("T3");
assert.deepEqual(a, b);
assert.ok(a.track >= 1 && a.track <= 6);

// Share text: the train the (edited) plan uses, the backup, and an honest "not live"
const d = P.day, r = retime(d, [{ id: 0, title: "x", minutes: 120, day: 1 }]);
const text = shareText({ name: "Washburn Trail" }, d, r.train, d.last_two[d.last_two.length - 1]);
assert.ok(!text.includes("undefined"), text);
assert.ok(text.includes("16:00 from Cold Spring") && text.includes("Grand Central at 17:20"), text);
assert.ok(text.includes("Backup: the last train at 20:00"));
assert.ok(text.includes("not live"));
console.log("waiting for the train: all checks pass");
