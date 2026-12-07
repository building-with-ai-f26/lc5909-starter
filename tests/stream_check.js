// Checks streamSearch() in app/static/index.html with a fake fetch: JSON lines split across network chunks,
// the "done" answer, an "error" line, a refused request, and a stream that stops early. Needs Node.js 18+.
const fs = require("fs");
const path = require("path");
const assert = require("assert");
const html = fs.readFileSync(path.join(__dirname, "..", "app", "static", "index.html"), "utf8");
const js = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].pop()[1];
const m = js.match(/\nasync function streamSearch\([\s\S]*?\n}\n/);
if (!m) throw new Error("streamSearch not found");
eval(m[0] + "globalThis.streamSearch = streamSearch;");

function fakeFetch(chunks, status = 200, json = null) {
  return async (url, opts) => {
    globalThis.lastBody = JSON.parse(opts.body);
    if (status !== 200) return { ok: false, status, json: async () => json };
    const enc = new TextEncoder();
    return { ok: true, status, body: new ReadableStream({ start(c) { for (const x of chunks) c.enqueue(enc.encode(x)); c.close(); } }) };
  };
}

(async () => {
  const lines = ['{"type":"status","data":"Reading"}', '{"type":"meta","data":{"date":"2026-12-12"}}',
    '{"type":"result","data":{"rank":0,"result":{"name":"Stone Barns"}}}', '{"type":"done","data":{"results":[{"name":"Stone Barns"}]}}'];
  const all = lines.join("\n") + "\n";
  // split into awkward chunks, including in the middle of a line and of a multi-byte character
  globalThis.fetch = fakeFetch([all.slice(0, 7), all.slice(7, 60), all.slice(60, 61), all.slice(61)]);
  const seen = [];
  const r = await streamSearch({ text: "farm" }, null, (k, d) => seen.push(k));
  assert.deepEqual(seen, ["status", "meta", "result"]);
  assert.equal(r.results[0].name, "Stone Barns");
  assert.equal(lastBody.stream, true);

  // the last line without a trailing newline still counts
  globalThis.fetch = fakeFetch([lines[0] + "\n" + lines[3]]);
  assert.equal((await streamSearch({}, null, () => {})).results.length, 1);

  // an error line becomes an exception with its status
  globalThis.fetch = fakeFetch([lines[0] + '\n{"type":"error","status":502,"error":"AI is out of credit"}\n']);
  await assert.rejects(streamSearch({}, null, () => {}), (e) => e.status === 502 && /credit/.test(e.message));

  // refused before planning (429): the JSON error message
  globalThis.fetch = fakeFetch([], 429, { error: "Too many requests." });
  await assert.rejects(streamSearch({}, null, () => {}), (e) => e.status === 429 && /Too many/.test(e.message));

  // the stream stops before "done"
  globalThis.fetch = fakeFetch([lines[0] + "\n" + lines[1] + "\n"]);
  await assert.rejects(streamSearch({}, null, () => {}), /connection was lost/);

  // non-ASCII text split in the middle of a character survives
  const emoji = '{"type":"status","data":"Checking 🚆 trains"}\n' + lines[3] + "\n";
  const bytes = new TextEncoder().encode(emoji);
  globalThis.fetch = async () => ({ ok: true, body: new ReadableStream({ start(c) { c.enqueue(bytes.slice(0, 36)); c.enqueue(bytes.slice(36)); c.close(); } }) });
  const st = [];
  await streamSearch({}, null, (k, d) => st.push(d));
  assert.equal(st[0], "Checking 🚆 trains");
  console.log("stream: all checks pass");
})().catch((e) => { console.error(e); process.exit(1); });
