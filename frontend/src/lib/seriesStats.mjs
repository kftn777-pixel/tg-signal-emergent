// Overlap series of the visible trades (same rules as backend/series_stats.py): a series = the first entry + overlaps after losses;
// won on the entry / 1st / 2nd / 3rd overlap, fully lost (every allowed overlap lost → back to the base stake), early end, open.
const LEG = ["на входе", "на 1-м", "на 2-м", "на 3-м"];

function bucket(t) {
  let name;
  if (t.kind === "pocket") {
    if (t.status === "error" || t.status === "skipped" || !t.po_trade_id) return null;
    name = t.account === "real" ? "PO REAL" : "PO DEMO";
  } else if (t.strategy === "real_shadow") name = "REAL·сверка";
  else if (t.kind === "virtual") name = "Вирт.";
  else return null;
  return (String(t.channel_id) === "twin_alex" ? "Двойник · " : "") + name;
}

export function seriesSummary(trades, cap = 3) {
  const best = new Map();
  const rows = [];
  for (const t of trades || []) {
    if (t.series_leg == null && !t.series_id) continue; // only Goodtrade/twin series legs carry these fields
    if (t.kind === "virtual" && t.strategy !== "real_shadow") {
      const cur = best.get(t.signal_id);
      if (!cur || (t.strategy === "fixed" && cur.strategy !== "fixed")) best.set(t.signal_id, t);
    } else rows.push(t);
  }
  const all = rows.concat([...best.values()]).sort((a, b) => String(a.opened_at).localeCompare(String(b.opened_at)));
  const groups = new Map();
  for (const t of all) {
    const b = bucket(t);
    if (!b) continue;
    const k = `${b}|${t.channel_id}`;
    if (!groups.has(k)) groups.set(k, { b, byId: new Map(), order: [] });
    const g = groups.get(k);
    const sid = t.series_id || t.signal_id;
    if (!g.byId.has(sid)) { g.byId.set(sid, []); g.order.push(g.byId.get(sid)); }
    g.byId.get(sid).push(t);
  }
  const out = {};
  for (const g of groups.values()) {
    const d = out[g.b] || (out[g.b] = { series: 0, wonAt: Array(cap + 1).fill(0), lostFull: 0, streak: 0, units: 0, open: 0 });
    for (const legs of g.order) {
      d.series += 1;
      const w = legs.findIndex((t) => t.result === "win");
      if (w >= 0) { d.wonAt[Math.min(w, cap)] += 1; d.streak = 0; continue; }
      if (legs.some((t) => t.status === "open")) { d.open += 1; continue; }
      if (legs.length - 1 >= cap) {
        d.lostFull += 1; d.streak += 1;
        const base = Number(legs[0].amount) || 1;
        d.units += legs.reduce((s, t) => s + (Number(t.amount) || 0), 0) / base;
      }
    }
  }
  return out;
}

export function seriesLine(trades, limit, cap = 3) {
  const s = seriesSummary(trades, cap);
  const parts = Object.entries(s).map(([b, d]) => {
    const won = d.wonAt.map((n, i) => `${LEG[i] || `на ${i}-м`} ${n}`).join(" / ");
    const lost = d.lostFull ? ` · проиграно полностью ${d.lostFull} (−${Math.round(d.units * 10) / 10} ставок)` : "";
    return `${b}: проиграно подряд ${d.streak}${limit ? ` (лимит ${limit})` : ""}; выиграно ${won}${lost}`;
  });
  return parts.length ? `Серии перекрытий — ${parts.join(" | ")}` : "";
}
