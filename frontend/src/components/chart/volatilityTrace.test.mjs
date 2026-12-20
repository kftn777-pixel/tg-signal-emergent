import { strict as assert } from "node:assert";
import { test } from "node:test";
import { MAX_BACKGROUND_POINTS, thinBackgroundRows, volatilityChartRows, volatilityPath, withWeightedOtc } from "./volatilityTrace.mjs";

const quote = (minute, y, source = "background") => ({
  x: minute, y, payload: { time: new Date(minute * 60000).toISOString(), vol_source: source },
});

test("series distinguish trade, background, zero, and stale live fallback", () => {
  const out = volatilityChartRows([
    { vol_source: "trade", vol_otc: 0 },
    { vol_source: "background", vol_market: 0.21, fixed: 100 },
    { vol_source: "live", vol_otc: 0.5 },
  ]);
  assert.equal(out[0].vol_trade_otc, 0);
  assert.equal(out[1].vol_background_otc, null);
  assert.equal(out[1].vol_background_market, 0.21);
  assert.equal(out[1].fixed, 100);
  assert.equal(out[2].vol_background_otc, undefined);
});

test("background does not join through missing values or long time gaps", () => {
  assert.equal(volatilityPath([
    quote(0, 4), quote(1, null, "trade"), quote(2, 6), quote(3, null),
    quote(4, 6), quote(9, 3), quote(10, 0),
  ], "background", 180000), "M0,4 L2,6 M4,6 M9,3 L10,0");
});

test("trade line ignores unrelated background rows and breaks long idle periods", () => {
  assert.equal(volatilityPath([
    quote(1, 4, "trade"), quote(2, 6), quote(3, 5, "trade"), quote(40, 4, "trade"),
  ], "trade", 1800000), "M1,4 L3,5 M40,4");
});

test("many background readings are thinned, trades and the newest reading are kept", () => {
  const rows = [];
  for (let i = 0; i < 50000; i += 1) {
    rows.push(i % 5000 === 0
      ? { n: rows.length, vol_source: "trade", vol_otc: 1, id: i }
      : { n: rows.length, vol_source: "background", vol_market: 0.2, id: i });
  }
  const out = thinBackgroundRows(rows);
  assert.ok(out.length <= MAX_BACKGROUND_POINTS + 20, `got ${out.length}`);
  assert.equal(out.filter((r) => r.vol_source === "trade").length, 10);
  assert.equal(out[out.length - 1].id, 49999);
  out.forEach((r, i) => assert.equal(r.n, i));
  assert.ok(out.every((r) => r.vol_stride > 1));
});

test("small histories are returned untouched", () => {
  const rows = [{ n: 0, vol_source: "background", vol_market: 1 }];
  assert.equal(thinBackgroundRows(rows), rows);
});

test("thinned background line stays connected across the wider stride", () => {
  const q = (min, y) => ({ x: min, y, payload: { time: new Date(min * 60000).toISOString(), vol_source: "background", vol_stride: 42 } });
  assert.equal(volatilityPath([q(0, 4), q(42, 5), q(84, 6)], "background", 180000), "M0,4 L42,5 L84,6");
});

// The weighted trace is not tagged as a trade or a background reading.
test("weighted OTC samples appear between trades and survive both visibility toggles", () => {
  const rows = withWeightedOtc([{ time: "2026-01-01T00:00:00Z", fixed: 100 }], [
    { time: "2026-01-01T00:01:00Z", value: 2 },
    { time: "2026-01-01T00:02:00Z", value: 3 },
  ]);
  assert.deepEqual(rows.map((r) => r.vol_weighted_otc), [undefined, 2, 3]);
  assert.deepEqual(rows.map((r) => r.n), [0, 1, 2]);
  assert.deepEqual(rows.map((r) => r.fixed), [100, 100, 100]);
  assert.ok(rows.slice(1).every((r) => r.vol_source === "weighted"));
});
