// Checks the offline pack in app/static/index.html: the .ics calendar file (events, alarms, New York
// time, overnight dates, RFC 5545 escaping and line folding) and the offline HTML copy (content, escaping).
// Run by tests/test_timeline.py; needs Node.js.
const fs = require("fs");
const path = require("path");
const assert = require("assert");
const html = fs.readFileSync(path.join(__dirname, "..", "app", "static", "index.html"), "utf8");
const js = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].pop()[1];
const grab = (re) => { const m = js.match(re); if (!m) throw new Error("not found: " + re); return m[0]; };
const fn = (name) => grab(new RegExp("\\nfunction " + name + "\\([\\s\\S]*?\\n}\\n"));
eval(grab(/const esc = .*;\n/) + grab(/const safeHref = .*;\n/) + grab(/const hhmm = .*;\n/) + grab(/const NY_TZ = [\s\S]*?\];\n/)
  + fn("retime") + fn("icsText") + fn("icsFold") + fn("icsTime") + fn("buildIcs") + fn("buildOfflineHtml")
  + "Object.assign(globalThis, { retime, buildIcs, buildOfflineHtml, icsTime, icsFold, hhmm });");

const P = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const now = new Date("2026-12-06T15:00:00Z");
const A = (id, minutes, day = 1) => ({ id, title: "x" + id, minutes, day });
const events = (ics) => ics.split("BEGIN:VEVENT").slice(1).map((e) => e.split("END:VEVENT")[0]);
const field = (ev, name) => (ev.replace(/\r\n /g, "").match(new RegExp("^" + name + "[;:]([^\\r]*)", "m")) || [])[1];

// Day trip, as suggested: train out 08:00, home 16:00, backup last train 20:00
const d = P.day, x = { name: "Breakneck, Ridge; trail", town: "Cold Spring, NY", place: { website: "https://parks.ny.gov/" } };
let ics = buildIcs(x, d, retime(d, [A(0, 120), A(1, 60)]), now);
assert.ok(ics.startsWith("BEGIN:VCALENDAR\r\n") && ics.endsWith("END:VCALENDAR\r\n"));
assert.ok(ics.includes("TZID:America/New_York"));
assert.ok(!/[^\r]\n/.test(ics), "every line ends with CRLF");
for (const line of ics.split("\r\n")) assert.ok(new TextEncoder().encode(line).length <= 75, "line too long: " + line);
let ev = events(ics);
assert.equal(ev.length, 4);  // out, leave, home, backup
assert.equal(field(ev[0], "DTSTART"), "TZID=America/New_York:20261209T080000");
assert.ok(field(ev[0], "TRIGGER") === "-PT30M");
assert.ok(field(ev[0], "SUMMARY").includes("Breakneck\\, Ridge\\; trail"));  // escaped
assert.equal(field(ev[2], "DTSTART"), "TZID=America/New_York:20261209T160000");
assert.ok(field(ev[3], "SUMMARY").includes("last train home 20:00"));
assert.ok(!ev[3].includes("VALARM"));  // backup has no alarm
const leave = 16 * 60 - d.access.minutes - d.buffer_min;
assert.equal(field(ev[1], "DTSTART"), "TZID=America/New_York:20261209T" + hhmm(leave).replace(":", "") + "00");

// Edited so long that only the last train works: no separate backup event, alarms follow the edit
ics = buildIcs(x, d, retime(d, [A(0, 300), A(1, 300)]), now);
ev = events(ics);
assert.equal(ev.length, 3);
assert.equal(field(ev[2], "DTSTART"), "TZID=America/New_York:20261209T200000");

// One night: train out on day 1, leaving and the train home on day 2
const n = P.night;
ev = events(buildIcs(x, n, retime(n, [A(0, 120), A(1, 60, 2)]), now));
assert.ok(field(ev[0], "DTSTART").includes(":20261209T"));
assert.ok(field(ev[1], "DTSTART").includes(":20261210T"));
assert.ok(field(ev[2], "DTSTART").includes(":20261210T1500"));

// Times past midnight roll over to the next day
assert.equal(icsTime("2026-12-09", 24 * 60 + 30), "20261210T003000");
// Folding never splits a multi-byte character
assert.ok(icsFold("SUMMARY:" + "🚆".repeat(40)).split("\r\n").every((l) => new TextEncoder().encode(l).length <= 75));

// Offline copy: the plan, escaped
const page = buildOfflineHtml({ ...x, name: "<img src=x onerror=alert(1)>" }, d, retime(d, [A(0, 120), A(1, 60)]), now);
assert.ok(page.startsWith("<!doctype html>"));
assert.ok(!page.includes("<img src=x"));
assert.ok(page.includes("&lt;img src=x onerror=alert(1)&gt;"));
assert.ok(page.includes("16:00") && page.includes("20:00"));
assert.ok(!buildIcs(x, d, retime(d, [A(0, 60)]), now).includes("undefined"));
console.log("offline pack: all checks pass");
