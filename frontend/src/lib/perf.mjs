// Helpers that keep the terminal page responsive: thin chart series, skip unchanged poll results,
// and stop polling while the tab is hidden.

// Min/max-per-bucket thinning for step charts. Rows keep their original `n`, so the x-axis and the
// shape stay true: every bucket keeps its first and last row and the rows holding the lowest and
// highest value of each key; the first and last row of every unbroken run of a key (split channel
// lines) and rows for which keep(row) is true are never dropped.
export function downsampleRows(rows, max, keys, keep = () => false) {
  if (!Array.isArray(rows) || rows.length <= max || max < 2) return rows;
  const fixed = [0, rows.length - 1];
  const has = (i, k) => i >= 0 && i < rows.length && rows[i][k] != null;
  rows.forEach((row, i) => {
    if (keep(row) || keys.some((k) => has(i, k) && (!has(i - 1, k) || !has(i + 1, k)))) fixed.push(i);
  });
  const pick = (buckets) => {
    const size = Math.ceil(rows.length / buckets);
    const out = new Set(fixed);
    for (let s = 0; s < rows.length; s += size) {
      const e = Math.min(rows.length, s + size) - 1;
      out.add(s); out.add(e);
      for (const k of keys) {
        let lo = -1, hi = -1;
        for (let i = s; i <= e; i += 1) {
          const v = rows[i][k];
          if (typeof v !== "number") continue;
          if (lo < 0 || v < rows[lo][k]) lo = i;
          if (hi < 0 || v > rows[hi][k]) hi = i;
        }
        if (lo >= 0) { out.add(lo); out.add(hi); }
      }
    }
    return out;
  };
  let buckets = Math.max(1, Math.floor(max / 2));
  let idx = pick(buckets);
  while (idx.size > max && buckets > 1) {
    buckets = Math.max(1, Math.floor(buckets / 2));
    idx = pick(buckets);
  }
  return [...idx].sort((a, b) => a - b).map((i) => rows[i]);
}

// Parse a poll response only when its text changed; otherwise hand back the previous object so
// React (and memoised panels) see the same reference and skip re-rendering.
export function reuseIfSame(cache, key, text) {
  const prev = cache.get(key);
  if (prev && prev.text === text) return prev.data;
  const data = typeof text === "string" && text !== "" ? JSON.parse(text) : text;
  cache.set(key, { text, data });
  return data;
}

// setInterval that does not fire while the page is hidden and catches up once when it becomes
// visible again (if at least one tick was missed). Returns a cleanup function.
export function visibleInterval(fn, ms, doc = typeof document !== "undefined" ? document : null) {
  let missed = false;
  const tick = () => {
    if (doc?.hidden) { missed = true; return; }
    fn();
  };
  const timer = setInterval(tick, ms);
  const onVis = () => {
    if (!doc.hidden && missed) { missed = false; fn(); }
  };
  doc?.addEventListener?.("visibilitychange", onVis);
  return () => { clearInterval(timer); doc?.removeEventListener?.("visibilitychange", onVis); };
}
