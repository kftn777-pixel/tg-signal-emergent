import { tr } from "@/lib/i18n";
import { FlaskConical, RotateCcw, ShieldAlert } from "lucide-react";
import { LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid, ReferenceLine } from "recharts";
import { Button } from "@/components/ui/button";
import { api, call, fmt, STRATEGY_LABELS, STRATEGY_COLORS } from "@/lib/api";
import { toast } from "sonner";
import { Panel, btnGhost, AiHint } from "@/components/kit";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import VolBars from "@/components/VolBars";
import ChannelCharts from "@/components/chart/ChannelCharts";
import ChartTradeButton from "@/components/ChartTradeButton";
import { useEffect, useMemo, useState } from "react";
import { CH_COLORS, endLabel, shadeAreas, sessionAreas, SessionLegend, stopAreas, terminalTick, TimeStrip, yDomain } from "@/components/chart/TimeShade";

import { volatilityChartRows, volatilityPath, withWeightedOtc } from "@/components/chart/volatilityTrace.mjs";
import { downsampleRows, visibleInterval } from "@/lib/perf.mjs";

const VOL_TRACES = [
  { key: "vol_trade_market", label: "Не-OTC · по сделкам", color: "#A1A1AA", source: "trade", maxGap: Infinity },
  { key: "vol_background_market", label: "Не-OTC · фоновая", color: "#E4E4E7", source: "background", maxGap: 3 },
];
// Thousands of trades fit in ~1300 px: draw at most this many rows (extremes, line breaks, candle-check marks and volatility kept).
const MAX_CHART_ROWS = 2000;
const keepRow = (row) => !!row.chk || Object.keys(row).some((key) => key.startsWith("vol_") && key !== "vol_source" && key !== "vol_stride" && row[key] != null);
const VOL_LABELS = Object.fromEntries(VOL_TRACES.map(({ key, label }) => [key, label]));
// The trace and its dots in one shape: a dot callback would mount a component for every chart row.
const volShape = (source, maxGapMs, color, dash) => function VolTrace({ points }) {
  return (
    <g>
      <path d={volatilityPath(points, source, maxGapMs)} fill="none" stroke={color} strokeWidth={1.2} strokeDasharray={dash} />
      {(points || []).map(({ x, y }, i) => (Number.isFinite(x) && Number.isFinite(y) ? <circle key={i} cx={x} cy={y} r={1.4} fill={color} /> : null))}
    </g>
  );
};

const chkDot = ({ cx, cy, payload, index }) => (payload.chk
  ? <circle key={index} cx={cx} cy={cy} r={2.6} fill={payload.chk === "ok" ? "#00E676" : "#FF3B30"} stroke="#09090b" strokeWidth={0.6} />
  : null);

function StratCard({ k, d, start }) {
  const pnl = (d?.balance ?? start) - start;
  const pos = pnl >= 0;
  return (
    <div data-testid={`virtual-card-${k}`} className="border border-zinc-800 p-3 flex flex-col gap-2 relative">
      <span className="absolute left-0 top-0 h-full w-0.5" style={{ background: STRATEGY_COLORS[k] }} />
      <div className="flex items-center justify-between">
        <span className="text-sm font-semibold">{STRATEGY_LABELS[k]}</span>
        {(k === "martingale" || k.endsWith("_martingale")) && <span className="text-[10px] font-mono text-zinc-400">шаг {d?.mg_step ?? 0}</span>}
      </div>
      <div className="font-mono tabular-nums text-2xl tracking-tight" data-testid={`virtual-balance-${k}`}>${fmt(d?.balance)}</div>
      <div className={`font-mono tabular-nums text-xs ${pos ? "text-[#00E676]" : "text-[#FF3B30]"}`} data-testid={`virtual-pnl-${k}`}>
        {pos ? "+" : ""}{fmt(pnl)} ({fmt((pnl / start) * 100, 1)}%)
      </div>
      <div className="grid grid-cols-4 gap-1 text-[10px] font-mono text-zinc-400 border-t border-zinc-800 pt-2">
        <span>СД <b className="text-zinc-100">{d?.trades ?? 0}</b></span>
        <span>W <b className="text-[#00E676]">{d?.wins ?? 0}</b></span>
        <span>L <b className="text-[#FF3B30]">{d?.losses ?? 0}</b></span>
        <span>WR <b className="text-zinc-100" data-testid={`virtual-winrate-${k}`}>{fmt(d?.winrate, 1)}%</b></span>
      </div>
    </div>
  );
}

const BRANCHES = [["goodtrade", "GOODTRADE"], ["twin", "Двойник"], ["sim", "Симуляция"]];

// Separate virtual accounts per branch: GOODTRADE (default, from /stats), the ALEXGOODTRADE twin and the test-channel simulation.
function BranchCards({ stats, start }) {
  const [branch, setBranch] = useState("goodtrade");
  const [data, setData] = useState(null);
  const own = branch === "goodtrade";
  useEffect(() => {
    if (own) return undefined;
    let active = true;
    api.get(`/account-branches?branch=${branch}`).then((r) => { if (active) setData(r.data); }).catch(() => {});
    return () => { active = false; };
  }, [branch, own, stats]);
  const rows = own ? stats?.strategies : data?.id === branch ? data.strategies : null;
  const base = own ? start : data?.start_balance ?? start;
  return (
    <>
      <div className="flex flex-wrap items-center gap-1 mb-2" data-testid="account-branch-switch">
        <span className="text-[10px] font-mono text-zinc-500 mr-1">Счета ветки:</span>
        {BRANCHES.map(([id, label]) => (
          <button key={id} type="button" data-testid={`account-branch-${id}`} onClick={() => setBranch(id)}
            className={`h-6 px-2 text-[10px] font-mono border ${branch === id ? "border-[#00E676] text-[#00E676]" : "border-zinc-800 text-zinc-400 hover:text-zinc-100"}`}>{label}</button>
        ))}
        {!own && <span className="text-[10px] text-zinc-500 ml-1" data-testid="account-branch-note">отдельный виртуальный счёт ветки · график ниже — GOODTRADE</span>}
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 mb-3">
        {Object.keys(STRATEGY_LABELS).map((k) => <StratCard key={k} k={k} d={rows?.[k]} start={base} />)}
      </div>
    </>
  );
}

function RealShadowCard({ data }) {
  const profit = data?.profit ?? 0;
  const positive = profit >= 0;
  return (
    <div data-testid="real-shadow-card" className="border border-amber-500/30 bg-amber-500/5 p-3 flex flex-col gap-2 relative">
      <span className="absolute left-0 top-0 h-full w-0.5 bg-[#F5A623]" />
      <div className="flex items-center justify-between gap-2">
        <span className="text-sm font-semibold">REAL · виртуальная сверка</span>
        <span className={`text-[10px] font-mono ${data?.connected ? "text-[#00E676]" : "text-zinc-500"}`}>{data?.connected ? (data?.dual ? "DEMO + REAL" : "REAL подключён") : "ожидает REAL"}</span>
      </div>
      <div className={`font-mono tabular-nums text-lg ${positive ? "text-[#00E676]" : "text-[#FF3B30]"}`} data-testid="real-shadow-profit">{positive ? "+" : ""}{fmt(profit)}</div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-[10px] font-mono text-zinc-400 border-t border-amber-500/20 pt-2">
        <span>СД <b className="text-zinc-100">{data?.trades ?? 0}</b></span>
        <span>W <b className="text-[#00E676]">{data?.wins ?? 0}</b></span>
        <span>L <b className="text-[#FF3B30]">{data?.losses ?? 0}</b></span>
        <span>WR <b className="text-zinc-100">{fmt(data?.winrate, 1)}%</b></span>
        <span>Задержка DEMO <b className="text-zinc-100">{data?.delay_s ? `${fmt(data.delay_s, 1)} с` : "—"}</b></span>
      </div>
      {!data?.connected && <div className="text-[10px] text-zinc-500">Подключите REAL-счёт, чтобы получать виртуальный результат без размещения ставки.</div>}
    </div>
  );
}

export default function VirtualDemo({ stats, settings, refresh }) {
  const start = stats?.start_balance ?? 50000;
  const [byCh, setByCh] = useState(true);
  const [shade, setShade] = useState(true);
  const [stopOn, setStopOn] = useState(false);
  const [stopLvl, setStopLvl] = useState("");
  const [showTradeVol, setShowTradeVol] = useState(true);
  const [showBackgroundVol, setShowBackgroundVol] = useState(true);
  const [rec, setRec] = useState(null);
  const [weighted, setWeighted] = useState({ series: [], weights: [] });
  useEffect(() => {
    let active = true;
    let last = "";
    const load = () => api.get("/volatility/otc-weighted", { transformResponse: (r) => r })
      .then(({ data }) => {
        if (!active || data === last) return;
        last = data;
        setWeighted(JSON.parse(data));
      }).catch(() => {});
    load();
    const stop = visibleInterval(load, 15000);
    return () => { active = false; stop(); };
  }, []);
  const set = settings || stats?.settings;
  useEffect(() => {
    setStopOn(!!set?.vol_stop_otc);
    setStopLvl(set?.vol_stop_otc_level != null ? String(set.vol_stop_otc_level) : "");
  }, [set?.vol_stop_otc, set?.vol_stop_otc_level]);
  const saveStop = async (on, lvl) => {
    const v = parseFloat(lvl);
    const body = { vol_stop_otc: on, ...(on && lvl !== "" && !Number.isNaN(v) ? { vol_stop_otc_level: v } : on ? {} : {}) };
    if (on && (lvl === "" || Number.isNaN(v) || v <= 0)) { toast.error("Укажите порог волатильности (число)"); return false; }
    const result = await call(() => api.put("/settings", body), on ? `Стоп по OTC включён${lvl !== "" && !Number.isNaN(v) ? ` — порог ${v}` : ""}` : "Стоп по OTC выключен");
    if (result) refresh();
    return !!result;
  };
  const loadRec = async () => {
    const r = await call(() => api.get("/volatility/otc-level"));
    if (!r) return;
    if (r.level == null) { setRec({ label: r.reason }); return; }
    setRec({
      label: `Рекомендуемый порог ${r.level} — это уровень «штиль/шторм» по вашей истории OTC за 30 дней (90-й перцентиль из ${r.n} сделок)`,
      reason: `Выше порога (${r.share_above}% времени) винрейт ${r.wr_above ?? "—"}%, ниже — ${r.wr_below ?? "—"}%. Медиана σ: ${r.median}.`,
      apply: r.level,
    });
  };
  const eq = useMemo(() => withWeightedOtc(volatilityChartRows(stats?.equity || []), weighted.series), [stats?.equity, weighted.series]);
  const eqView = useMemo(() => downsampleRows(eq, MAX_CHART_ROWS, [...Object.keys(STRATEGY_LABELS), ...Object.keys(stats?.channels || {})], keepRow), [eq, stats?.channels]);
  const otcNow = stats?.otc_volatility;
  const activeLevel = stopLvl !== "" && !Number.isNaN(parseFloat(stopLvl)) ? parseFloat(stopLvl) : null;
  const chs = byCh ? Object.entries(stats?.channels || {}) : [];
  const dom = yDomain(eq, [...Object.keys(STRATEGY_LABELS), ...chs.map(([k]) => k)]);
  const names = { ...STRATEGY_LABELS, ...Object.fromEntries(chs.map(([k, n]) => [k, `Фикс. · ${n}`])) };
  const reset = async () => {
    if (!window.confirm(tr("Сбросить только балансы демо-счетов? История сделок останется для аналитики."))) return;
    await call(() => api.post("/virtual/reset"), "Балансы сброшены — история сохранена");
    refresh();
  };
  return (
    <Panel
      testId="virtual-demo"
      title="Внутренний демо-счёт · сравнение стратегий"
      icon={FlaskConical}
      right={<Button data-testid="virtual-reset-btn" onClick={reset} className={`${btnGhost} h-7`}><RotateCcw size={12} className="mr-1" /> Сброс</Button>}
    >
      <p className="text-[11px] text-zinc-400 mb-3">Каждый сигнал проигрывается сразу по всем пяти стратегиям на виртуальных счетах (без реальных денег). Точные котировки (включая OTC) берутся из Pocket Option после подключения; без него — приблизительные рыночные цены.</p>
      <BranchCards stats={stats} start={start} />
      <div className="mb-3"><RealShadowCard data={stats?.real_shadow} /></div>
      <div data-testid="otc-stop" className={`border p-2 mb-3 ${stopOn ? "border-red-500/40 bg-red-500/5" : "border-zinc-800"}`}>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <ShieldAlert size={14} className={stopOn ? "text-[#FF3B30]" : "text-zinc-500"} />
          <Switch data-testid="otc-stop-switch" checked={stopOn} onCheckedChange={async (v) => { if (await saveStop(v, stopLvl)) setStopOn(v); }} className="data-[state=checked]:bg-[#FF3B30]" />
          <span className="flex-1 min-w-[220px]">Стоп всей торговли по волатильности OTC — при превышении порога не открывается ни демо, ни реальная сделка</span>
          <Input data-testid="otc-stop-level" type="number" step="0.001" min="0" placeholder="порог σ"
            value={stopLvl} onChange={(e) => setStopLvl(e.target.value)} onBlur={() => stopOn && saveStop(true, stopLvl)}
            className="w-24 h-7 text-xs font-mono" />
          <Button data-testid="otc-stop-ai" onClick={loadRec} className={`${btnGhost} h-7 text-[11px]`}>Рассчитать по истории</Button>
          {stopOn && <Button onClick={() => saveStop(false, stopLvl)} className={`${btnGhost} h-7 text-[11px]`}>Выключить</Button>}
        </div>
        {rec && <div className="mt-2"><AiHint testId="otc-stop-hint" rec={rec} onApply={(v) => { setStopLvl(String(v)); saveStop(true, String(v)); }} applyLabel="Применить порог" /></div>}
        <div className="mt-1 flex flex-wrap gap-x-3 text-[10px] font-mono text-zinc-500">
          <span>Текущая OTC: <b className="text-cyan-300">σ {otcNow?.bbw != null ? fmt(otcNow.bbw, 3) : "нет данных"}</b>{otcNow?.asset ? ` · ${otcNow.asset}` : ""}</span>
          {activeLevel != null && <span>Порог остановки: <b className={stopOn ? "text-[#FF3B30]" : "text-zinc-300"}>σ {fmt(activeLevel, 3)}</b></span>}
          {stopOn && otcNow?.bbw != null && activeLevel != null && <span className={otcNow.bbw >= activeLevel ? "text-[#FF3B30]" : "text-[#00E676]"}>{otcNow.bbw >= activeLevel ? "ТОРГОВЛЯ ОСТАНОВЛЕНА" : "торговля разрешена"}</span>}
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-4 text-[11px] text-zinc-400 mb-1">
        <label className="flex items-center gap-1.5">Линии по каналам <Switch data-testid="equity-by-channel" checked={byCh} onCheckedChange={setByCh} className="scale-75 data-[state=checked]:bg-[#00E676]" /></label>
        <label className="flex items-center gap-1.5">Фон: удачные часы и дни <Switch data-testid="equity-shade" checked={shade} onCheckedChange={setShade} className="scale-75 data-[state=checked]:bg-[#00E676]" /></label>
        {byCh && chs.length > 0 && <span className="text-[10px] text-zinc-500">Когда сигналы идут сразу от нескольких каналов, линия «Фикс.» делится: каждая ветка — баланс + результат своего канала; сходятся, когда остаётся один канал.</span>}
      </div>
      <div className="flex flex-wrap gap-4 text-[11px] text-zinc-400 mb-1">
        <label className="flex items-center gap-1.5">По сделкам <Switch data-testid="vol-trade-switch" checked={showTradeVol} onCheckedChange={setShowTradeVol} /></label>
        <label className="flex items-center gap-1.5">Фоновая (≈1 мин) <Switch data-testid="vol-background-switch" checked={showBackgroundVol} onCheckedChange={setShowBackgroundVol} /></label>
        <span className="text-[#FF3B30]" title={(weighted.weights || []).map((w) => `${w.asset} · ${w.expiry_seconds}с: ${(w.weight * 100).toFixed(1)}% (${w.count})`).join("; ") || "Нет текущих данных OTC"}>Волатильность OTC (взвеш.)</span>
        {VOL_TRACES.filter(({ source }) => source === "trade" ? showTradeVol : showBackgroundVol).map(({ key, label, color }) => (
          <span key={key} style={{ color }}>{label}</span>
        ))}
      </div>
      <ChartTradeButton refresh={refresh} />
      <div className="h-64 border border-zinc-800 p-2" data-testid="equity-chart">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={eqView} syncId="equity" syncMethod="value">
            <CartesianGrid stroke="#27272a" strokeDasharray="2 4" />
            <XAxis dataKey="n" type="number" domain={["dataMin", "dataMax"]} stroke="#71717a" fontSize={10} tickLine={false} tickFormatter={(n) => terminalTick(eq, stats?.time_stats?.tz, n)} />
            <YAxis yAxisId="balance" stroke="#71717a" fontSize={10} tickLine={false} domain={dom} width={50} allowDataOverflow />
            <YAxis yAxisId="vol" orientation="right" stroke="#52525b" fontSize={9} tickLine={false} width={34} tickFormatter={(v) => `${Number(v).toFixed(1)}`} />
            {sessionAreas(eq, stats?.time_stats?.tz, dom, "balance")}
            {shade && shadeAreas(eq, stats?.time_stats, dom, "balance")}
            {stopAreas(eq, stats?.otc_stop_intervals, dom, "balance")}
            <Tooltip
              contentStyle={{ background: "#18181b", border: "1px solid #27272a", borderRadius: 2, fontSize: 11, fontFamily: "JetBrains Mono" }}
              formatter={(v, name) => [name === "vol_weighted_otc" ? `${fmt(v, 3)}%` : VOL_LABELS[name] ? `${fmt(v, 3)}%` : `${fmt(v)}`, name === "vol_weighted_otc" ? "Волатильность OTC (взвеш.)" : VOL_LABELS[name] || names[name] || name]}
              labelFormatter={(l) => `Терминал: ${terminalTick(eq, stats?.time_stats?.tz, l)}${eq[l]?.vol_source === "background" ? " · фоновый замер" : ""}`}
            />
            {Object.keys(STRATEGY_LABELS).map((k) => (
              <Line key={k} yAxisId="balance" type="stepAfter" dataKey={k} stroke={STRATEGY_COLORS[k]} dot={k === "fixed" ? chkDot : false} strokeWidth={1.5} isAnimationActive={false} />
            ))}
            {chs.map(([k, n], i) => (
              <Line key={k} yAxisId="balance" type="stepAfter" dataKey={k} stroke={CH_COLORS[i % CH_COLORS.length]} dot={false} strokeWidth={1.2} strokeDasharray="4 2" isAnimationActive={false} />
            ))}
            {chs.map(([k, n], i) => endLabel(eq, k, n, CH_COLORS[i % CH_COLORS.length], "balance"))}
            <Line yAxisId="vol" dataKey="vol_weighted_otc" stroke="#FF3B30" strokeWidth={2} dot={false} connectNulls isAnimationActive={false} />
            {VOL_TRACES.filter(({ source }) => source === "trade" ? showTradeVol : showBackgroundVol).map(({ key, color, source, maxGap, dash }) => (
              <Line key={key} yAxisId="vol" dataKey={key} stroke={color} strokeWidth={1.2} dot={false} isAnimationActive={false}
                shape={volShape(source, maxGap * 60_000, color, dash)} />
            ))}
            {stopOn && stopLvl && !Number.isNaN(parseFloat(stopLvl)) && (
              <ReferenceLine yAxisId="vol" data-testid="otc-stop-line" y={parseFloat(stopLvl)} stroke="#FF3B30" strokeDasharray="5 3" strokeWidth={1}
                label={{ value: "стоп OTC", fill: "#FF3B30", fontSize: 9, position: "insideTopRight" }} />
            )}
          </LineChart>
        </ResponsiveContainer>
      </div>
      {chs.length > 0 && (
        <div data-testid="equity-channel-legend" className="flex flex-wrap gap-x-3 gap-y-0.5 text-[10px] font-mono mt-1">
          {chs.map(([k, n], i) => <span key={k} style={{ color: CH_COLORS[i % CH_COLORS.length] }}>- - {n}</span>)}
        </div>
      )}
      {shade && <TimeStrip ts={stats?.time_stats} />}
      <SessionLegend tz={stats?.time_stats?.tz} />
      <div className="flex flex-wrap gap-x-3 text-[10px] font-mono text-zinc-500 mt-1" data-testid="equity-volatility-legend"><span className="text-[#FF3B30]" title={(weighted.weights || []).map((w) => `${w.asset} · ${w.expiry_seconds}с: ${(w.weight * 100).toFixed(1)}% (${w.count})`).join("; ")}>— Волатильность OTC (взвеш.)</span><span className="text-zinc-400">- - волатильность не-OTC</span>{(stats?.otc_stop_intervals || []).length > 0 && <span className="text-[#FF3B30]">▮ стоп OTC — торговля отключена</span>}</div>
      <VolBars data={eq} summary={stats?.vol_link} otcStop={{ enabled: stopOn, level: activeLevel, current: otcNow?.bbw }} stopIvs={stats?.otc_stop_intervals || []} />
      <ChannelCharts list={stats?.per_channel} start={start} shade={shade} />
    </Panel>
  );
}
