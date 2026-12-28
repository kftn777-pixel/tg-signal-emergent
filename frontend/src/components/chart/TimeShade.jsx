import { ReferenceDot, usePlotArea, useXAxisDomain, useYAxisDomain } from "recharts";

export const CH_COLORS = ["#22D3EE", "#F472B6", "#FACC15", "#4ADE80", "#FB923C", "#C084FC", "#94A3B8"];

export const MARKET_SESSIONS = [
  { id: "sydney", name: "Сидней", open: 22, close: 7, color: "#38BDF8" },
  { id: "tokyo", name: "Токио", open: 0, close: 9, color: "#4ADE80" },
  { id: "london", name: "Лондон", open: 8, close: 17, color: "#FACC15" },
  { id: "new-york", name: "Нью-Йорк", open: 13, close: 22, color: "#FB923C" },
];

const score = (c, overall) => (c && c.n >= 8 && overall != null ? Math.max(-1, Math.min(1, (c.wr - overall) / 20)) : null);
const color = (sc) => (sc == null ? "transparent" : sc > 0 ? "#00E676" : "#FF3B30");
const alpha = (sc) => (sc == null ? 0 : 0.04 + 0.26 * Math.abs(sc));

export function yDomain(eq, keys) {
  let lo = Infinity, hi = -Infinity;
  eq.forEach((p) => keys.forEach((k) => { const v = p[k]; if (typeof v === "number") { lo = Math.min(lo, v); hi = Math.max(hi, v); } }));
  if (!isFinite(lo)) return [0, 1];
  const pad = (hi - lo) * 0.05 || 1;
  return [Math.floor(lo - pad), Math.ceil(hi + pad)];
}

// Background bands drawn as plain rects in one layer. Hundreds of ReferenceAreas each registered in the
// chart store and recomputed every axis on every update, which froze the terminal.
function BandLayer({ bands, yAxisId = 0 }) {
  const plot = usePlotArea();
  const xd = useXAxisDomain();
  const yd = useYAxisDomain(yAxisId);
  if (!plot || !xd || !yd || !bands.length) return null;
  const [x0, x1] = [Number(xd[0]), Number(xd[xd.length - 1])];
  const [y0, y1] = [Number(yd[0]), Number(yd[yd.length - 1])];
  if (![x0, x1, y0, y1].every(Number.isFinite)) return null;
  const sx = (v) => plot.x + (x1 === x0 ? 0 : ((v - x0) / (x1 - x0)) * plot.width);
  const sy = (v) => plot.y + plot.height - (y1 === y0 ? 0 : ((v - y0) / (y1 - y0)) * plot.height);
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  const xv = (v, end) => (v === "dataMin" ? x0 : v === "dataMax" ? x1 : v == null ? (end ? x1 : x0) : Number(v));
  const yv = (v, end) => (v === "dataMin" ? y0 : v === "dataMax" ? y1 : v == null ? (end ? y1 : y0) : Number(v));
  return (
    <g className="recharts-layer band-layer">
      {bands.map((b) => {
        const xa = clamp(sx(xv(b.x1, false)), plot.x, plot.x + plot.width);
        const xb = clamp(sx(xv(b.x2, true)), plot.x, plot.x + plot.width);
        const ya = clamp(sy(yv(b.y1, false)), plot.y, plot.y + plot.height);
        const yb = clamp(sy(yv(b.y2, true)), plot.y, plot.y + plot.height);
        const w = Math.abs(xb - xa), h = Math.abs(yb - ya);
        if (!(w > 0 && h > 0)) return null;
        return <rect key={b.key} x={Math.min(xa, xb)} y={Math.min(ya, yb)} width={w} height={h} fill={b.fill} fillOpacity={b.fillOpacity} stroke="none" />;
      })}
    </g>
  );
}

const bandLayer = (key, bands, yAxisId) => (bands.length ? <BandLayer key={key} bands={bands} yAxisId={yAxisId} /> : []);

// Background: upper half = hour of day, lower half = weekday; green favourable, red unfavourable; stronger = more so.
export function shadeAreas(eq, ts, [y0, y1], yAxisId) {
  if (ts?.overall == null || eq.length < 2) return [];
  const mid = (y0 + y1) / 2, out = [];
  [["h", ts.hours, mid, y1], ["wd", ts.days, y0, mid]].forEach(([key, src, a, b]) => {
    for (let i = 0; i < eq.length;) {
      const v = eq[i][key];
      let j = i;
      while (j + 1 < eq.length && eq[j + 1][key] === v) j += 1;
      const sc = v == null ? null : score(src?.[String(v)], ts.overall);
      if (sc != null) out.push({ key: `${key}${i}`, x1: eq[i].n, x2: eq[j].n === eq[i].n ? eq[j].n + 0.9 : eq[j].n, y1: a, y2: b, fill: color(sc), fillOpacity: alpha(sc) });
      i = j + 1;
    }
  });
  return bandLayer("shade", out, yAxisId);
}

function Cell({ label, c, overall, testId }) {
  const sc = score(c, overall);
  return (
    <div data-testid={testId} title={c ? `${label}: ${c.n} сд · WR ${c.wr}%` : `${label}: нет данных`}
      className="flex-1 min-w-0 text-center text-[9px] font-mono py-0.5 border border-zinc-900 text-zinc-200"
      style={{ background: sc == null ? "transparent" : `${color(sc)}${Math.round(alpha(sc) * 2.4 * 255).toString(16).padStart(2, "0")}` }}>
      {label}
    </div>
  );
}

const hourAt = (iso) => new Date(iso).getUTCHours();

const isInSession = (hour, session) => session.open < session.close
  ? hour >= session.open && hour < session.close
  : hour >= session.open || hour < session.close;

export function sessionAreas(eq, tz, [y0, y1] = ["dataMin", "dataMax"], yAxisId) {
  if (!eq?.length) return [];
  const out = [];
  MARKET_SESSIONS.forEach((session) => {
    for (let i = 0; i < eq.length; i += 1) {
      if (!eq[i]?.time || !isInSession(hourAt(eq[i].time), session)) continue;
      let j = i;
      while (j + 1 < eq.length && eq[j + 1]?.time && isInSession(hourAt(eq[j + 1].time), session)) j += 1;
      out.push({ key: `${session.id}-${i}`, x1: eq[i].n, x2: eq[j].n === eq[i].n ? eq[j].n + 0.9 : eq[j].n, y1: y0, y2: y1, fill: session.color, fillOpacity: 0.045 });
      i = j;
    }
  });
  return bandLayer("sessions", out, yAxisId);
}

// Red bands where all trading was paused by the global OTC stop (intervals: {from, to|null}, to=null = still stopped).
export function stopAreas(eq, intervals, [y0, y1], yAxisId) {
  if (!eq?.length || !intervals?.length) return [];
  const nAt = (iso, last) => {
    let found = null;
    for (const p of eq) {
      if (!p.time) continue;
      if (!last && p.time >= iso) return p.n;
      if (last && p.time <= iso) found = p.n;
    }
    return found;
  };
  return bandLayer("otc-stop", intervals.map((iv, i) => {
    let x1 = iv.from ? nAt(iv.from, false) : null;
    let x2 = iv.to ? nAt(iv.to, true) : null;
    if (iv.from && x1 == null) x1 = eq[0].n;
    if (iv.to && x2 == null) x2 = eq[eq.length - 1].n;
    if (typeof x1 === "number" && typeof x2 === "number" && x2 <= x1) x2 = x1 + 0.9;
    return { key: `otc-stop-${i}`, x1: x1 ?? "dataMin", x2: x2 ?? "dataMax", y1: y0, y2: y1, fill: "#FF3B30", fillOpacity: 0.1 };
  }), yAxisId);
}

const fmtCache = new Map();
const fmtFor = (tz) => {
  if (!fmtCache.has(tz)) fmtCache.set(tz, new Intl.DateTimeFormat("ru-RU", { timeZone: tz || "UTC", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }));
  return fmtCache.get(tz);
};
const idxCache = new WeakMap();
const idxFor = (eq) => {
  if (!idxCache.has(eq)) idxCache.set(eq, new Map(eq.filter((x) => typeof x?.n === "number").map((x) => [x.n, x])));
  return idxCache.get(eq);
};

export function terminalTick(eq, tz, n) {
  const point = eq ? idxFor(eq).get(Number(n)) : null;
  if (!point?.time) return n;
  return fmtFor(tz).format(new Date(point.time));
}

const hourFmtCache = new Map();
const hourFmtFor = (tz) => {
  if (!hourFmtCache.has(tz)) hourFmtCache.set(tz, new Intl.DateTimeFormat("ru-RU", { timeZone: tz || "UTC", hour: "2-digit", minute: "2-digit", hour12: false }));
  return hourFmtCache.get(tz);
};
const sessionHoursCache = new Map();
function terminalSessionHours(session, tz) {
  const key = `${session.id}:${tz || "UTC"}`;
  if (sessionHoursCache.has(key)) return sessionHoursCache.get(key);
  const base = new Date("2026-01-05T00:00:00Z");
  const at = (hour) => hourFmtFor(tz).format(new Date(base.getTime() + hour * 3600000));
  const utc = `${String(session.open).padStart(2, "0")}:00–${String(session.close).padStart(2, "0")}:00 UTC`;
  const out = `${utc} · ${at(session.open)}–${at(session.close)} терминал`;
  sessionHoursCache.set(key, out);
  return out;
}

export function SessionLegend({ tz }) {
  return (
    <div data-testid="market-sessions" className="flex flex-wrap gap-x-3 gap-y-1 mt-1 text-[10px] font-mono text-zinc-500">
      {MARKET_SESSIONS.map((session) => <span key={session.id} style={{ color: session.color }}>■ {session.name}: {terminalSessionHours(session, tz)}</span>)}
      <span className="text-zinc-600">Время открытия/закрытия рассчитано в часовом поясе терминала</span>
    </div>
  );
}

export function TimeStrip({ ts, prefix = "time" }) {
  if (ts?.overall == null) return null;
  return (
    <div data-testid={`${prefix}-strip`} className="flex flex-col gap-1 mt-1 text-[10px] text-zinc-500">
      <div>Фон графика: верх — время суток, низ — день недели ({ts.tz}). Зелёный — по истории WR выше среднего ({ts.overall}%), красный — ниже; чем ярче, тем сильнее. Нужно ≥8 сделок на ячейку.</div>
      <div className="flex">{Array.from({ length: 24 }, (_, h) => <Cell key={h} label={h} c={ts.hours[String(h)]} overall={ts.overall} testId={`${prefix}-hour-${h}`} />)}</div>
      <div className="flex">{ts.day_names.map((d, i) => <Cell key={d} label={d} c={ts.days[String(i)]} overall={ts.overall} testId={`${prefix}-day-${i}`} />)}</div>
    </div>
  );
}

// Label at the end of each split segment of a channel line: one reference point, not a label per data point.
export const endLabel = (eq, key, name, fill, yAxisId) => {
  let last = -1;
  eq.forEach((p, i) => { if (p[key] != null) last = i; });
  if (last < 0) return null;
  const at = eq[last];
  return <ReferenceDot key={`end-${key}`} yAxisId={yAxisId} x={at.n} y={at[key]} r={0} ifOverflow="visible"
    label={{ content: ({ viewBox }) => <text x={viewBox.x - 4} y={viewBox.y - 4} textAnchor="end" fill={fill} fontSize={9} fontFamily="JetBrains Mono">{name.slice(0, 18)}</text> }} />;
};
