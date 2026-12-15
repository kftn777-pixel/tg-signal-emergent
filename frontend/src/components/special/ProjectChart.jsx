import { useEffect, useState } from "react";
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api } from "@/lib/api";
import VolBars from "@/components/VolBars";
import PayoutBars from "@/components/special/PayoutBars";
import { SessionLegend, sessionAreas, shadeAreas, terminalTick, TimeStrip, yDomain } from "@/components/chart/TimeShade";

const BASE = { copy: ["Копия", "#00E676"], reverse: ["Разворот (вирт.)", "#38BDF8"], auto: ["Авто по задержке", "#FACC15"], ai: ["ИИ-торговля", "#C084FC"], trader: ["Трейдер (цены PO)", "#F472B6"], v2: ["Виртуал 2 (только зелёное)", "#A3E635"] };
const BAL = { bal_demo: ["Баланс PO DEMO (изм.)", "#FFFFFF"], bal_real: ["Баланс PO REAL (изм.)", "#FB923C"] };
const DASH = { ai: "4 2", auto: "5 3", trader: "2 2", v2: "6 2 1 2" };
const sgn = (v) => (v == null ? "—" : `${v >= 0 ? "+" : ""}${v}`);

function AccTabs({ acc, setAcc }) {
  return (
    <div className="flex gap-1 mb-1" data-testid="special-chart-account">
      {[["", "Все"], ["demo", "DEMO"], ["real", "REAL"]].map(([k, l]) => (
        <button key={k || "all"} data-testid={`special-chart-acc-${k || "all"}`} onClick={() => setAcc(k)}
          className={`px-2 py-0.5 text-[10px] font-mono border ${acc === k ? "border-zinc-200 text-zinc-100 bg-zinc-800" : "border-zinc-800 text-zinc-500 hover:text-zinc-200"}`}>{l}</button>
      ))}
    </div>
  );
}

function ZoneNow({ z }) {
  if (!z) return null;
  const c = z.color === "red" ? "text-[#FF3B30] border-[#FF3B30]/50" : z.color === "green" ? "text-[#00E676] border-[#00E676]/50" : "text-zinc-400 border-zinc-800";
  return (
    <div data-testid="special-zone-now" className={`text-[11px] font-mono border px-2 py-0.5 mb-1 ${c}`}>
      Сейчас: {z.color === "red" ? "красная зона" : z.color === "green" ? "зелёная зона" : "нейтрально (мало данных)"} · час {z.hour}: {z.hour_wr ? `WR ${z.hour_wr.wr}% (${z.hour_wr.n})` : "—"} · день: {z.day_wr ? `WR ${z.day_wr.wr}% (${z.day_wr.n})` : "—"} · среднее {z.overall ?? "—"}% → {z.trading ? "торговля разрешена" : "стоп до зелёной"}
    </div>
  );
}

function Note({ d }) {
  const b = d?.balances || {};
  const bal = Object.entries(b).map(([a, v]) => `${a.toUpperCase()} $${v.start} → $${v.now}`).join(", ");
  return (
    <div data-testid="special-chart-note" className="text-[10px] text-zinc-500 mb-1">
      «Авто по задержке» — как сыграл бы режим «авто»: разворот при задержке {d?.auto_threshold_ms != null ? `от ${(d.auto_threshold_ms / 1000).toFixed(0)} с` : "— порог ещё не найден (нужно больше сделок), линия = копия"}.
      {" "}«Баланс PO» — изменение реального баланса счёта (вкл. сделки вне проекта){bal ? `: ${bal}` : " — появится по новым сделкам"}.
      {" "}«Виртуал 2» — сделки только в зелёное время фона (красное — стоп, нейтральное — как было){d?.v2_n ? `, ${d.v2_n} сд.` : ""}.
      {" "}«ИИ-торговля» — как сыграл бы ИИ: каждая сделка решена моделью, обученной только на предыдущих (вход / разворот / пауза).
      {" "}«Трейдер (цены PO)» — та же ставка, но вход в момент трейдера по ценам Pocket Option{d?.trader_n ? ` (${d.trader_n} сд. с данными)` : " — появится по новым сделкам"}.
    </div>
  );
}

export default function ProjectChart({ pid, tick }) {
  const [d, setD] = useState(null);
  const [acc, setAcc] = useState("");
  const [slot, setSlot] = useState(15);
  useEffect(() => { api.get(`/special/projects/${pid}/chart`, { params: { slot, ...(acc ? { account: acc } : {}) } }).then((r) => setD(r.data)).catch(() => {}); }, [pid, tick, acc, slot]);
  const eq = d?.equity || [];
  const lines = { ...BASE, ...Object.fromEntries(Object.entries(BAL).filter(([k]) => eq.some((p) => p[k] != null))) };
  const dom = yDomain(eq, Object.keys(lines));
  const last = (k) => { for (let i = eq.length - 1; i >= 0; i -= 1) if (eq[i][k] != null) return eq[i][k]; return null; };
  return (
    <div data-testid="special-chart">
      <AccTabs acc={acc} setAcc={setAcc} />
      <div className="flex flex-wrap gap-x-4 text-[11px] font-mono mb-1">
        {Object.entries(lines).map(([k, [l, c]]) => <span key={k} style={{ color: c }}>— {l}: {sgn(last(k))}</span>)}
      </div>
      <ZoneNow z={d?.zone_now} />
      <Note d={d} />
      <div className="h-56 border border-zinc-800 p-2" data-testid="special-equity-chart">
        {eq.length <= 1 ? <div className="h-full grid place-items-center text-xs text-zinc-500">[ СДЕЛОК ПОКА НЕТ ]</div> : (
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={eq} syncId="special">
              <CartesianGrid stroke="#27272a" strokeDasharray="2 4" />
              <XAxis dataKey="n" type="number" domain={["dataMin", "dataMax"]} stroke="#71717a" fontSize={10} tickLine={false} tickFormatter={(n) => terminalTick(eq, d?.time_stats?.tz, n)} />
              <YAxis stroke="#71717a" fontSize={10} tickLine={false} domain={dom} width={50} allowDataOverflow />
              {sessionAreas(eq, d?.time_stats?.tz, dom)}
              {shadeAreas(eq, d?.time_stats, dom)}
              <ReferenceLine y={0} stroke="#52525b" />
              <Tooltip contentStyle={{ background: "#18181b", border: "1px solid #27272a", borderRadius: 2, fontSize: 11, fontFamily: "JetBrains Mono" }}
                formatter={(v, name) => [`$${v}`, lines[name]?.[0] || name]} labelFormatter={(l) => `Сделка #${l}`} />
              {Object.entries(lines).map(([k, [, c]]) => (
                <Line key={k} type="stepAfter" dataKey={k} stroke={c} dot={false} strokeWidth={DASH[k] ? 1.2 : 1.5} strokeDasharray={DASH[k]} connectNulls={k.startsWith("bal_")} isAnimationActive={false} />
              ))}
            </LineChart>
          </ResponsiveContainer>
        )}
      </div>
      {eq.length > 1 && <TimeStrip ts={d?.time_stats} />}
      {eq.length > 1 && <SessionLegend tz={d?.time_stats?.tz} />}
      {eq.length > 1 && <VolBars data={eq} summary={d?.vol_link} />}
      <PayoutBars p={d?.payout} slot={slot} setSlot={setSlot} />
    </div>
  );
}
