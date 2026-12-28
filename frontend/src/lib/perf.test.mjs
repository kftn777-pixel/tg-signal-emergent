import { strict as assert } from "node:assert";
import { mock, test } from "node:test";
import { downsampleRows, reuseIfSame, visibleInterval } from "./perf.mjs";

const KEYS = ["fixed", "martingale"];
const series = (len) => Array.from({ length: len }, (_, n) => ({
  n,
  fixed: 1000 + Math.round(Math.sin(n / 7) * 50 + (n % 13)),
  martingale: 1000 + (n % 97 === 0 ? -400 : Math.round(Math.cos(n / 5) * 80)),
}));

test("rows under the cap are returned unchanged", () => {
  const rows = series(50);
  assert.equal(downsampleRows(rows, 100, KEYS), rows);
  assert.equal(downsampleRows(null, 100, KEYS), null);
});

test("long series are capped, ordered, and keep original n", () => {
  const rows = series(5500);
  const out = downsampleRows(rows, 2000, KEYS);
  assert.ok(out.length <= 2000 && out.length > 200, `kept ${out.length}`);
  assert.equal(out[0], rows[0]);
  assert.equal(out[out.length - 1], rows[rows.length - 1]);
  for (let i = 1; i < out.length; i += 1) assert.ok(out[i].n > out[i - 1].n);
  out.forEach((row) => assert.equal(rows[row.n], row));
});

test("global extremes of every key survive (martingale dips are not smoothed away)", () => {
  const rows = series(5500);
  const out = downsampleRows(rows, 600, KEYS);
  for (const k of KEYS) {
    const vals = rows.map((r) => r[k]);
    const kept = out.map((r) => r[k]);
    assert.equal(Math.min(...kept), Math.min(...vals));
    assert.equal(Math.max(...kept), Math.max(...vals));
  }
  const dips = rows.filter((r) => r.martingale === 600).map((r) => r.n);
  assert.deepEqual(out.filter((r) => r.martingale === 600).map((r) => r.n), dips);
});

test("first and last row of each run of a split line are kept, and keep() rows are never dropped", () => {
  const rows = series(3000).map((r) => ({ ...r, c0: r.n >= 1000 && r.n < 1004 ? 5 : r.n >= 2000 && r.n < 2500 ? r.n : undefined, vol: r.n % 400 === 3 ? 0.2 : undefined }));
  const out = downsampleRows(rows, 300, [...KEYS, "c0"], (r) => r.vol != null);
  const ns = new Set(out.map((r) => r.n));
  [1000, 1003, 2000, 2499].forEach((n) => assert.ok(ns.has(n), `run edge ${n}`));
  rows.filter((r) => r.vol != null).forEach((r) => assert.ok(ns.has(r.n), `vol row ${r.n}`));
});

test("reuseIfSame hands back the same object for an unchanged response", () => {
  const cache = new Map();
  const a = reuseIfSame(cache, "stats", '{"x":[1,2]}');
  const b = reuseIfSame(cache, "stats", '{"x":[1,2]}');
  const c = reuseIfSame(cache, "stats", '{"x":[1,3]}');
  assert.equal(a, b);
  assert.notEqual(b, c);
  assert.deepEqual(c, { x: [1, 3] });
  assert.equal(reuseIfSame(cache, "empty", ""), "");
});

test("visibleInterval skips ticks while hidden and catches up once on return", () => {
  mock.timers.enable({ apis: ["setInterval"] });
  try {
    const listeners = new Set();
    const doc = { hidden: false, addEventListener: (_, f) => listeners.add(f), removeEventListener: (_, f) => listeners.delete(f) };
    let calls = 0;
    const stop = visibleInterval(() => { calls += 1; }, 3000, doc);
    mock.timers.tick(9000);
    assert.equal(calls, 3);
    doc.hidden = true;
    mock.timers.tick(30000);
    assert.equal(calls, 3);
    doc.hidden = false;
    listeners.forEach((f) => f());
    assert.equal(calls, 4);
    listeners.forEach((f) => f());
    assert.equal(calls, 4);
    stop();
    assert.equal(listeners.size, 0);
    mock.timers.tick(9000);
    assert.equal(calls, 4);
  } finally {
    mock.timers.reset();
  }
});
