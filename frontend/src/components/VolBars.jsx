import { Bar, BarChart, Cell, ReferenceArea, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { useMemo } from "react";
import { stopAreas } from "@/components/chart/TimeShade";

const fill = (z) => (z === true ? "#FF3B30" : z === false ? "#00E676" : "#52525b");

function Tip({ active, payload }) {
  const p = payload?.[0]?.payload;
  if (!active || !p || p.vr == null) return null;
  const known = p.vz !== null && p.vz !== undefined;
  const pattern = known && p.vz === (p.vres === "loss");
  return (
    <div className="bg-zinc-900 border border-zinc-800 p-2 text-[11px] font-mono">
      <div>Сделка #{p.n} · {p.vasset} · {p.vres === "win" ? "выигрыш" : p.vres === "loss" ? "проигрыш" : p.vres}</div>
      <div>{p.vind === "atr" ? "ATR" : "BBW"} {p.vval?.toFixed(4)}%{known ? ` · порог ${p.vlimit?.toFixed(4)}% · ×${p.vr}` : ` · ×${p.vr} от медианы`}</div>
      <div className={known ? (p.vz ? "text-[#FF3B30]" : "text-[#00E676]") : "text-zinc-400"}>
        {known ? `${p.vz ? "опасная зона" : "норма"} · ${pattern ? "закономерность" : "исключение"}${p.vsrc === "market" ? " · порог по рынку (у пары своего порога пока нет)" : ""}` : "мало истории и по паре, и по рынку"}
      </div>
    </div>
  );
}

function Summary({ s }) {
  if (!s) return null;
  return (
    <div data-testid="vol-link-summary" className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] font-mono text-zinc-400 mt-1">
      <span className="text-[#FF3B30]">красная зона: {s.red} сд · проигрышей {s.red_loss_rate ?? "—"}%</span>
      <span className="text-[#00E676]">зелёная: {s.green} сд · проигрышей {s.green_loss_rate ?? "—"}%</span>
      <span>закономерностей {s.pattern} · исключений {s.exception}</span>
      <span>серые (мало истории): {s.unknown}</span>
    </div>
  );
}

export default function VolBars({ data, summary, otcStop, stopIvs }) {
  // Only signals with a reading get a bar; the number axis keeps each bar under its point of the chart above.
  const bars = useMemo(() => data.filter((d) => d.vr != null), [data]);
  const domain = data.length ? [data[0].n, data[data.length - 1].n] : [0, 1];
  return (
    <div data-testid="vol-bars" className="border border-t-0 border-zinc-800 p-2">
      <div className="flex justify-between text-[10px] text-zinc-500 mb-1">
        <span>Волатильность пары в момент входа (1 столбик = 1 сигнал, 1.0 = порог проигрышей по истории инструмента (если по паре мало сделок — по его рынку), выше 3 обрезано)</span>
        <span>яркий — проигрыш · бледный — выигрыш</span>
      </div>
      <div className="h-24">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={bars} syncId="equity" syncMethod="value" barCategoryGap={0}>
            <XAxis dataKey="n" type="number" domain={domain} allowDataOverflow hide />
            <YAxis stroke="#71717a" fontSize={10} tickLine={false} width={50} domain={[0, 3]} allowDataOverflow ticks={[0, 1, 2, 3]} />
            <ReferenceLine y={1} stroke="#FF3B30" strokeDasharray="3 3" />
            {stopAreas(data, stopIvs, [0, 3])}
            <Tooltip content={<Tip />} cursor={{ fill: "#27272a55" }} />
            <Bar dataKey="vr" isAnimationActive={false} minPointSize={1} barSize={3}>
              {bars.map((d) => <Cell key={d.n} fill={fill(d.vz)} fillOpacity={d.vres === "loss" ? 1 : 0.35} />)}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>
      <Summary s={summary} />
      {otcStop?.enabled && (
        <div data-testid="otc-stop-bars-status" className={`mt-1 text-[10px] font-mono ${otcStop.current != null && otcStop.level != null && otcStop.current >= otcStop.level ? "text-[#FF3B30]" : "text-zinc-400"}`}>
          Глобальный стоп OTC: сейчас σ {otcStop.current != null ? otcStop.current.toFixed(3) : "—"} · порог σ {otcStop.level != null ? otcStop.level.toFixed(3) : "—"} · {otcStop.current != null && otcStop.level != null && otcStop.current >= otcStop.level ? "все сделки остановлены" : "торговля разрешена"}
        </div>
      )}
    </div>
  );
}
