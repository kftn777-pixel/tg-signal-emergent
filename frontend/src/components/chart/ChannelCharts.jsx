import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { fmt, STRATEGY_COLORS, STRATEGY_LABELS } from "@/lib/api";
import { SessionLegend, sessionAreas, shadeAreas, terminalTick, TimeStrip, yDomain } from "@/components/chart/TimeShade";

const KEYS = Object.keys(STRATEGY_LABELS);

function ChannelChart({ c, idx, start, shade }) {
  const eq = c.equity || [];
  const dom = yDomain(eq, KEYS);
  const last = eq[eq.length - 1] || {};
  return (
    <div data-testid={`channel-chart-${idx}`} className="border border-zinc-800 p-2">
      <div className="flex flex-wrap items-baseline gap-x-4 text-[11px] font-mono mb-1">
        <span className="text-zinc-100 font-semibold" data-testid={`channel-chart-name-${idx}`}>{c.name}</span>
        <span className="text-zinc-500">{c.trades} сд.</span>
        {KEYS.map((k) => {
          const p = (last[k] ?? start) - start;
          return <span key={k} style={{ color: STRATEGY_COLORS[k] }} data-testid={`channel-chart-${idx}-${k}`}>— {STRATEGY_LABELS[k]}: {p >= 0 ? "+" : ""}{fmt(p)}</span>;
        })}
      </div>
      <div className="h-48">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={eq}>
            <CartesianGrid stroke="#27272a" strokeDasharray="2 4" />
            <XAxis dataKey="n" type="number" domain={["dataMin", "dataMax"]} stroke="#71717a" fontSize={10} tickLine={false} tickFormatter={(n) => terminalTick(eq, c.time_stats?.tz, n)} />
            <YAxis stroke="#71717a" fontSize={10} tickLine={false} domain={dom} width={50} allowDataOverflow />
            {sessionAreas(eq, c.time_stats?.tz, dom)}
            {shade && shadeAreas(eq, c.time_stats, dom)}
            <ReferenceLine y={start} stroke="#52525b" />
            <Tooltip contentStyle={{ background: "#18181b", border: "1px solid #27272a", borderRadius: 2, fontSize: 11, fontFamily: "JetBrains Mono" }}
              formatter={(v, name) => [`$${fmt(v)}`, STRATEGY_LABELS[name] || name]} labelFormatter={(l) => `Сделка #${l}`} />
            {KEYS.map((k) => <Line key={k} type="stepAfter" dataKey={k} stroke={STRATEGY_COLORS[k]} dot={false} strokeWidth={1.5} isAnimationActive={false} />)}
          </LineChart>
        </ResponsiveContainer>
      </div>
      {shade && <TimeStrip ts={c.time_stats} prefix={`channel-${idx}-time`} />}
      <SessionLegend tz={c.time_stats?.tz} />
    </div>
  );
}

export default function ChannelCharts({ list, start, shade }) {
  if (!list?.length) return null;
  return (
    <div data-testid="channel-charts" className="flex flex-col gap-3 mt-4">
      <div className="text-[11px] text-zinc-400">По каналам: стартовый баланс + результат сделок только этого канала по каждой стратегии. Фон — удачные часы и дни по истории этого канала.</div>
      {list.map((c, i) => <ChannelChart key={c.id} c={c} idx={i} start={start} shade={shade} />)}
    </div>
  );
}
