import { useEffect, useState } from "react";
import { BarChart3 } from "lucide-react";
import { ResponsiveContainer, AreaChart, Area, BarChart, Bar, XAxis, YAxis, Tooltip, CartesianGrid, Cell, ReferenceLine, LineChart, Line } from "recharts";
import { api, call, fmt, fmtTime } from "@/lib/api";
import { CandleMark } from "@/components/kit";
import TopBar from "@/components/TopBar";
import { Panel } from "@/components/kit";

const G = "#00E676", R = "#FF3B30", A = "#F5A623";
const tip = { contentStyle: { background: "#09090b", border: "1px solid #27272a", fontSize: 11 }, labelStyle: { color: "#a1a1aa" } };
const wrColor = (w) => (w == null ? "#3f3f46" : w >= 60 ? G : w >= 50 ? A : R);

function Explain({ children }) { return <p className="text-[11px] text-zinc-400 leading-snug mb-2">{children}</p>; }

function Kpi({ label, value, cls = "", testId }) {
  return (
    <div className="border border-zinc-800 p-2"><div className="label-x">{label}</div>
      <div data-testid={testId} className={`text-lg font-mono tabular-nums ${cls}`}>{value}</div></div>
  );
}

const KIND = {
  youtube: ["YT", "border-red-500/40 text-red-400"],
  own: ["СВОИ", "border-emerald-500/40 text-emerald-400"],
  special: ["СП", "border-amber-500/40 text-amber-400"],
  telegram: ["TG", "border-sky-500/40 text-sky-400"],
};

function ChannelList({ rows, sel, setSel }) {
  return (
    <Panel testId="stats-channels" title="Трейдеры и каналы" icon={BarChart3}>
      <div className="-mx-3 -mb-3 divide-y divide-zinc-800 max-h-[70vh] overflow-y-auto scroll-thin">
        {rows.length === 0 && <div className="p-4 text-xs text-zinc-500 font-mono">[ НЕТ КАНАЛОВ ]</div>}
        {rows.map((c) => {
          const [tag, cls] = KIND[c.kind] || KIND.telegram;
          return (
          <button key={String(c.id)} data-testid={`stats-ch-${c.id}`} onClick={() => setSel(c.id)}
            className={`w-full text-left px-3 py-2 text-xs flex items-center gap-2 transition-colors ${sel === c.id ? "bg-zinc-800" : "hover:bg-zinc-900"}`}>
            <span className={`text-[9px] font-mono px-1 border ${cls}`}>{tag}</span>
            <span className="flex-1 truncate">{c.title}{rows.filter((x) => x.title === c.title).length > 1 && <span className="text-zinc-500"> · {String(c.id).slice(-5)}</span>}</span>
            <span className="font-mono text-zinc-400">{c.trades}</span>
            <span className="font-mono w-12 text-right" style={{ color: wrColor(c.wr) }}>{c.wr == null ? "—" : `${fmt(c.wr, 0)}%`}</span>
          </button>
          );
        })}
      </div>
    </Panel>
  );
}

function Daily({ d, marks }) {
  const fmtMark = (m) => `${m.scope === "channel" ? `канал ${m.channel}` : "система"}: ${m.key} ${m.old}→${m.new}`;
  return (
    <Panel testId="stats-daily" title="Кривая прибыли и винрейт по дням">
      <Explain>Линия — накопленный результат виртуальной фиксированной ставки (включая перекрытия). Столбики — винрейт за день: зелёный ≥ 60%, жёлтый 50–60%, красный ниже 50%. Вертикальные линии — включения/выключения настроек: наведите, чтобы увидеть какую.</Explain>
      <div className="h-48"><ResponsiveContainer><AreaChart data={[{ date: "старт", cum: 0 }, ...d.daily]}>
        <CartesianGrid stroke="#18181b" /><XAxis dataKey="date" tick={{ fontSize: 10, fill: "#71717a" }} /><YAxis tick={{ fontSize: 10, fill: "#71717a" }} />
        <Tooltip {...tip} /><ReferenceLine y={0} stroke="#3f3f46" />
        {(marks || []).map((m, i) => <ReferenceLine key={i} x={m.date} stroke="#F5A623" strokeDasharray="4 3" label={{ value: "⚙", fill: "#F5A623", fontSize: 11, position: "top" }} />)}
        <Area type="monotone" dataKey="cum" name="Итого" stroke={(d.daily.at(-1)?.cum ?? 0) >= 0 ? G : R} fill={(d.daily.at(-1)?.cum ?? 0) >= 0 ? G : R} fillOpacity={0.12} />
      </AreaChart></ResponsiveContainer></div>
      {(marks || []).length > 0 && (
        <div className="text-[10px] text-zinc-500 mt-1" data-testid="stats-marks-legend">
          ⚙ изменения настроек за период: {marks.slice(-6).map((m, i) => <span key={i} className="mr-2" title={fmtMark(m)}>{fmtMark(m)}</span>)}
        </div>
      )}
      <div className="h-28"><ResponsiveContainer><BarChart data={d.daily}>
        <XAxis dataKey="date" hide /><YAxis domain={[0, 100]} tick={{ fontSize: 10, fill: "#71717a" }} /><Tooltip {...tip} /><ReferenceLine y={50} stroke="#3f3f46" strokeDasharray="3 3" />
        <Bar dataKey="wr" name="WR %" minPointSize={3}>{d.daily.map((x, i) => <Cell key={i} fill={wrColor(x.wr)} />)}</Bar>
      </BarChart></ResponsiveContainer></div>
    </Panel>
  );
}

function Hours({ d }) {
  const best = [...d.hours].filter((h) => h.trades >= 3).sort((a, b) => b.wr - a.wr).slice(0, 3);
  return (
    <Panel testId="stats-hours" title={`Лучшие часы (${d.tz})`}>
      <Explain>Винрейт исходных сигналов по часам суток. Высота — винрейт, подпись — число сделок. {best.length ? `Лучшие часы: ${best.map((h) => `${h.hour}:00 (${fmt(h.wr, 0)}%)`).join(", ")}.` : "Нужно больше сделок (от 3 в час)."}</Explain>
      <div className="h-40"><ResponsiveContainer><BarChart data={d.hours}>
        <XAxis dataKey="hour" tick={{ fontSize: 10, fill: "#71717a" }} /><YAxis domain={[0, 100]} tick={{ fontSize: 10, fill: "#71717a" }} />
        <Tooltip {...tip} formatter={(v, n, p) => [`${v ?? "—"}% (${p.payload.trades} сд.)`, "WR"]} />
        <Bar dataKey="wr">{d.hours.map((x, i) => <Cell key={i} fill={wrColor(x.trades ? x.wr : null)} />)}</Bar>
      </BarChart></ResponsiveContainer></div>
    </Panel>
  );
}

function Pairs({ d }) {
  return (
    <Panel testId="stats-pairs" title="Пары">
      <Explain>Самые частые активы канала. Торгуйте те пары, где винрейт стабильно выше 55%, остальные можно исключить.</Explain>
      <div className="flex flex-col gap-1">
        {d.pairs.length === 0 && <span className="text-xs text-zinc-500 font-mono">[ НЕТ ДАННЫХ ]</span>}
        {d.pairs.map((p) => (
          <div key={p.asset} data-testid={`stats-pair-${p.asset}`} className="flex items-center gap-2 text-xs font-mono">
            <span className="w-24 truncate">{p.asset}</span>
            <div className="flex-1 h-3 bg-zinc-900 relative"><div className="absolute inset-y-0 left-0" style={{ width: `${p.wr || 0}%`, background: wrColor(p.wr) }} /></div>
            <span className="w-12 text-right">{p.wr == null ? "—" : `${fmt(p.wr, 0)}%`}</span>
            <span className="w-10 text-right text-zinc-500">{p.trades}</span>
            <span className={`w-16 text-right ${p.profit >= 0 ? "text-[#00E676]" : "text-[#FF3B30]"}`}>{fmt(p.profit)}</span>
          </div>
        ))}
      </div>
    </Panel>
  );
}

function Series({ d }) {
  const s = d.series;
  const stages = [{ name: "С 1-го раза", v: s.won_first, c: G }, ...Object.entries(s.won_overlap).map(([k, v]) => ({ name: `С ${k}-го перекр.`, v, c: A })), { name: "Проиграна", v: s.lost, c: R }];
  return (
    <Panel testId="stats-series" title="Перекрытия и серии">
      <Explain>Серия — сигнал и его перекрытия. Видно, как часто сигнал заходит сразу, как часто спасает перекрытие и какие бывают серии проигрышей подряд. Длинные серии — повод ограничить мартингейл.</Explain>
      <div className="grid grid-cols-2 gap-3">
        <div className="h-36"><ResponsiveContainer><BarChart data={stages} layout="vertical">
          <XAxis type="number" hide /><YAxis type="category" dataKey="name" width={95} tick={{ fontSize: 10, fill: "#a1a1aa" }} /><Tooltip {...tip} />
          <Bar dataKey="v" name="Серий">{stages.map((x, i) => <Cell key={i} fill={x.c} />)}</Bar>
        </BarChart></ResponsiveContainer></div>
        <div className="h-36"><ResponsiveContainer><BarChart data={s.loss_streaks}>
          <XAxis dataKey="len" tick={{ fontSize: 10, fill: "#71717a" }} /><YAxis allowDecimals={false} tick={{ fontSize: 10, fill: "#71717a" }} />
          <Tooltip {...tip} labelFormatter={(l) => `${l} LOSS подряд`} /><Bar dataKey="count" name="Раз" fill={R} />
        </BarChart></ResponsiveContainer></div>
      </div>
      <div data-testid="stats-max-streak" className="text-[11px] text-zinc-400 mt-1">Всего серий: {s.total} · макс. проигрышей подряд: <b className="text-[#FF3B30]">{s.max_loss_streak}</b></div>
    </Panel>
  );
}

function Accuracy({ d }) {
  const a = d.accuracy;
  return (
    <Panel testId="stats-accuracy" title="Точность отчётов трейдера">
      <Explain>Сравниваем отчёты трейдера («С первого раза», «С перекрытия», «Минус») с тем, что реально показал рынок по сделке бота.</Explain>
      {!a ? <span className="text-xs text-zinc-500 font-mono">[ ТРЕЙДЕР ПОКА НЕ ПРИСЫЛАЛ ОТЧЁТОВ ]</span> : (
        <div className="grid grid-cols-3 gap-2">
          <Kpi label="Отчётов" value={a.reports} />
          <Kpi label="Совпало" value={a.matched} cls="text-[#00E676]" />
          <Kpi label="Точность" value={a.match_rate == null ? "—" : `${fmt(a.match_rate, 0)}%`} cls={a.match_rate >= 80 ? "text-[#00E676]" : "text-[#F5A623]"} testId="stats-accuracy-rate" />
        </div>
      )}
      {d.mismatches.map((m, i) => <div key={i} className="text-[11px] text-zinc-400 mt-1">✗ {fmtTime(m.time)} {m.asset}: трейдер — {m.trader === "win" ? "плюс" : "минус"}, рынок — {m.bot}</div>)}
    </Panel>
  );
}

const MARK = { ok: G, bad: R, nodata: "#52525b" };
const markDot = ({ cx, cy, payload, index }) => (MARK[payload.mark]
  ? <circle key={index} cx={cx} cy={cy} r={3} fill={MARK[payload.mark]} stroke="#09090b" strokeWidth={0.6} />
  : <circle key={index} cx={cx} cy={cy} r={1.5} fill="#3f3f46" />);

function CandleHistory({ d, onRun }) {
  const c = d.checks;
  const pts = d.history.map((h, i) => ({ ...h, n: i + 1 }));
  const bad = d.history.filter((h) => h.mark === "bad").slice(-8).reverse();
  const run = async () => { if (await call(() => api.post("/candle-check/run"), "Сверка по свечам Pocket Option запущена")) onRun(); };
  return (
    <Panel testId="stats-candle" title="Сверка с историей реальных свечей Pocket Option">
      <Explain>Каждую закрытую сделку бот сверяет со свечой Pocket Option той же минуты: ✓ — свеча подтверждает итог, ✗ — расходится (вход по другой цене/времени), ≈ — вход внутри минуты, сверка приблизительная. На графике каждая сверенная сделка — точка: зелёная ✓, красная ✗, серая — ещё не сверена.</Explain>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-2 mb-2">
        <Kpi label="Сверено" value={`${c.checked}/${c.total}`} testId="stats-candle-checked" />
        <Kpi label="Подтверждено ✓" value={c.agree} cls="text-[#00E676]" testId="stats-candle-agree" />
        <Kpi label="Расхождений ✗" value={c.checked - c.agree} cls={c.checked - c.agree ? "text-[#FF3B30]" : ""} testId="stats-candle-bad" />
        <Kpi label="WR по свечам" value={c.candle_wr == null ? "—" : `${fmt(c.candle_wr, 1)}%`} testId="stats-candle-wr" />
      </div>
      <div className="h-48"><ResponsiveContainer><LineChart data={pts}>
        <CartesianGrid stroke="#18181b" /><XAxis dataKey="n" tick={{ fontSize: 10, fill: "#71717a" }} /><YAxis tick={{ fontSize: 10, fill: "#71717a" }} />
        <Tooltip {...tip} labelFormatter={(l) => `Сделка #${l}`} formatter={(v, n, p) => [`${fmt(v)} · ${p.payload.asset} ${p.payload.dir === "call" ? "▲" : "▼"} ${p.payload.result} · ${p.payload.mark === "ok" ? "✓ свеча подтверждает" : p.payload.mark === "bad" ? `✗ свеча: ${p.payload.candle}` : "не сверена"}`, "Итого"]} />
        <ReferenceLine y={0} stroke="#3f3f46" />
        <Line type="stepAfter" dataKey="cum" stroke="#a1a1aa" strokeWidth={1.2} dot={markDot} isAnimationActive={false} />
      </LineChart></ResponsiveContainer></div>
      <div className="flex items-center gap-2 mt-2">
        <button data-testid="stats-candle-run" onClick={run} className="text-[11px] px-2 py-1 border border-zinc-700 hover:bg-zinc-800 transition-colors">Сверить сейчас</button>
        <span className="text-[10px] text-zinc-500">Автоматически — раз в 1,5 минуты для новых сделок.</span>
      </div>
      {bad.map((h) => <div key={h.t} data-testid={`stats-candle-bad-${h.t}`} className="text-[11px] text-zinc-400 mt-1 flex gap-1 items-center"><CandleMark c={{ res: h.candle, agree: false, exact: h.exact }} /> {fmtTime(h.t)} {h.asset} {h.dir === "call" ? "▲" : "▼"}: бот — {h.result}, свеча — {h.candle}</div>)}
    </Panel>
  );
}

export default function StatsPage() {
  const [rows, setRows] = useState([]);
  const [sel, setSel] = useState(null);
  const [days, setDays] = useState(30);
  const [d, setD] = useState(null);
  useEffect(() => { api.get(`/stats/overview?days=${days}`).then((r) => { setRows(r.data); setSel((s) => s ?? r.data[0]?.id ?? null); }).catch(() => {}); }, [days]);
  const [tick, setTick] = useState(0);
  useEffect(() => { if (sel != null) api.get(`/stats/detail?channel_id=${encodeURIComponent(sel)}&days=${days}`).then((r) => setD(r.data)).catch(() => {}); }, [sel, days, tick]);
  const [marks, setMarks] = useState([]);
  useEffect(() => { api.get("/stats").then((r) => setMarks(r.data.settings_marks || [])).catch(() => {}); }, [tick]);
  const m = d?.summary;
  return (
    <div className="w-full min-h-screen bg-zinc-950 p-4 lg:p-6 text-zinc-100">
      <TopBar />
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-3"><ChannelList rows={rows} sel={sel} setSel={setSel} /></div>
        <div className="lg:col-span-9 flex flex-col gap-4">
          <div className="flex flex-wrap items-center gap-2">
            <h2 data-testid="stats-title" className="text-lg font-semibold flex-1">{rows.find((r) => r.id === sel)?.title || "Статистика"}</h2>
            {[7, 30, 90].map((n) => <button key={n} data-testid={`stats-days-${n}`} onClick={() => setDays(n)}
              className={`text-[11px] px-2 py-1 border ${days === n ? "bg-white text-black border-white" : "border-zinc-800 text-zinc-300 hover:bg-zinc-800"}`}>{n} дн.</button>)}
          </div>
          {m && (
            <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
              <Kpi label="Сигналов" value={m.trades} testId="stats-kpi-trades" />
              <Kpi label="Винрейт" value={m.wr == null ? "—" : `${fmt(m.wr, 1)}%`} cls={m.wr >= 55 ? "text-[#00E676]" : "text-[#F5A623]"} testId="stats-kpi-wr" />
              <Kpi label="Без перекрытий" value={fmt(m.profit)} cls={m.profit >= 0 ? "text-[#00E676]" : "text-[#FF3B30]"} />
              <Kpi label="С перекрытиями" value={fmt(d.with_overlaps.profit)} cls={d.with_overlaps.profit >= 0 ? "text-[#00E676]" : "text-[#FF3B30]"} />
            </div>
          )}
          {d && (
            <>
              <Daily d={d} marks={marks.filter((m) => m.scope && d?.daily?.some((x) => x.date && m.at && m.at.slice(0, 10) === x.date))} />
              {d.checks && <CandleHistory d={d} onRun={() => setTimeout(() => setTick((x) => x + 1), 1500)} />}
              <div className="grid grid-cols-1 xl:grid-cols-2 gap-4"><Hours d={d} /><Pairs d={d} /></div>
              <div className="grid grid-cols-1 xl:grid-cols-2 gap-4"><Series d={d} /><Accuracy d={d} /></div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
