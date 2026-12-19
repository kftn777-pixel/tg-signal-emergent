import { strict as assert } from "node:assert";
import { test } from "node:test";
import { volatilityChartRows, volatilityPath } from "./volatilityTrace.mjs";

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

test("optional trade bridge never creates a background point", () => {
  const pts = [quote(0, 1, "trade"), quote(10, 4), quote(80, 2, "trade"), quote(90, 5)];
  assert.equal(volatilityPath(pts, "trade", Infinity), "M0,1 L80,2");
  assert.equal(volatilityPath(pts, "background", 180000), "M10,4 M90,5");
});
