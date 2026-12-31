import { strict as assert } from "node:assert";
import { test } from "node:test";
import { seriesLine, seriesSummary } from "./seriesStats.mjs";

const leg = (sid, n, result, amount, extra = {}) => ({ kind: "virtual", strategy: "fixed", channel_id: -1, signal_id: `${sid}-${n}`, series_id: sid,
  series_leg: n, result, status: "closed", amount, opened_at: `2026-12-30T10:${String(10 + n).padStart(2, "0")}:${sid}`, ...extra });

test("win on the 2nd overlap, then two fully lost series", () => {
  const rows = [leg("a", 0, "loss", 1), leg("a", 1, "loss", 2.5), leg("a", 2, "win", 6.25),
    ...[0, 1, 2, 3].map((n) => leg("b", n, "loss", 2.5 ** n)), ...[0, 1, 2, 3].map((n) => leg("c", n, "loss", 2.5 ** n))];
  const s = seriesSummary(rows)["Вирт."];
  assert.deepEqual(s.wonAt, [0, 0, 1, 0]);
  assert.equal(s.lostFull, 2);
  assert.equal(s.streak, 2);
  assert.ok(Math.abs(s.units - 2 * 25.375) < 1e-9);
  assert.match(seriesLine(rows, 2), /проиграно подряд 2 \(лимит 2\)/);
});

test("trades without series fields are ignored", () => {
  assert.equal(seriesLine([{ kind: "virtual", strategy: "fixed", result: "win" }], 1), "");
});
