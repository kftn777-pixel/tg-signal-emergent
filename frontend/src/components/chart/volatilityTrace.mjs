// The source tags are explicit; the closing time does not identify a sample's source.
// Background readings arrive about once a minute; over many days that is tens of thousands of SVG points
// redrawn on every dashboard refresh, which can freeze the tab. Keep at most MAX_BACKGROUND_POINTS of them
// (always the newest) and renumber `n`; `vol_stride` lets volatilityPath widen its gap tolerance to match.
export const MAX_BACKGROUND_POINTS = 1200;

export function thinBackgroundRows(rows, max = MAX_BACKGROUND_POINTS) {
  let total = 0;
  let lastBg = -1;
  rows.forEach((row, i) => { if (row.vol_source === "background") { total += 1; lastBg = i; } });
  if (total <= max) return rows;
  const stride = Math.ceil(total / max);
  let seen = 0;
  return rows
    .filter((row, i) => {
      if (row.vol_source !== "background") return true;
      const keep = seen % stride === 0 || i === lastBg;
      seen += 1;
      return keep;
    })
    .map((row, i) => ({ ...row, n: i, vol_stride: stride }));
}

export function volatilityChartRows(input) {
  const rows = thinBackgroundRows(input);
  return rows.map((row) => {
    const source = row.vol_source;
    if (source !== "trade" && source !== "background") return row;
    return {
      ...row,
      [`vol_${source}_otc`]: row.vol_otc ?? null,
      [`vol_${source}_market`]: row.vol_market ?? null,
    };
  });
}

// Skip unrelated equity/strategy points. Missing measurements and long elapsed
// gaps break the corresponding trace, rather than producing a false trend.
export function volatilityPath(points, source, maxGapMs) {
  const commands = [];
  let previous = null;
  for (const { x, y, payload } of points ?? []) {
    if (payload?.vol_source !== source) continue;
    const at = Date.parse(payload.time);
    if (!Number.isFinite(y)) {
      if (source === "background") previous = null;
      continue;
    }
    const join = previous !== null && Number.isFinite(at) && at >= previous && at - previous <= maxGapMs * (source === "background" ? payload.vol_stride || 1 : 1);
    commands.push(`${join ? "L" : "M"}${x},${y}`);
    previous = Number.isFinite(at) ? at : null;
  }
  return commands.join(" ");
}

// Mix independently sampled volatility into the chart without waiting for another trade.
export function withWeightedOtc(rows, series) {
  const samples = (series || []).filter((s) => s.value != null && Number.isFinite(Date.parse(s.time)));
  if (!samples.length) return rows;
  const merged = [...rows, ...samples.map(({ time, value }) => ({ time, vol_weighted_otc: value, vol_source: "weighted" }))]
    .sort((a, b) => (Date.parse(a.time) || 0) - (Date.parse(b.time) || 0));
  let balances = {};
  return merged.map((row, n) => {
    if (row.vol_source !== "weighted") {
      balances = { ...balances, ...Object.fromEntries(Object.entries(row).filter(([key]) => key !== "n" && key !== "time" && !key.startsWith("vol_") && key !== "chk")) };
    }
    return { ...(row.vol_source === "weighted" ? balances : {}), ...row, n };
  });
}
