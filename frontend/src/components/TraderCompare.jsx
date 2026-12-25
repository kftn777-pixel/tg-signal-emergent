import { useCallback, useEffect, useState } from "react";
import { Scale } from "lucide-react";
import { api, fmt, fmtTime } from "@/lib/api";
import { Panel, DirBadge } from "@/components/kit";

const RES = { win: "плюс", loss: "минус", draw: "ничья" };
const stageTxt = (r) => (r.trader === "win" ? (r.stage === 0 ? "с 1-го раза" : r.stage ? `с ${r.stage}-го перекр.` : "плюс") : "минус");

const ACC = [["real_virtual", "REAL вирт."], ["demo", "PO DEMO"], ["virtual", "Вирт."]];
const pct = (a) => (a && a.pct != null ? `${fmt(a.pct, 0)}%` : "—");

function SeriesMatch() {
  const [m, setM] = useState(null);
  useEffect(() => { api.get("/trader-match?sessions=10").then((r) => setM(r.data)).catch(() => setM(null)); }, []);
  if (!m || !m.sessions?.length) return null;
  return (
    <div data-testid="trader-series-match" className="mb-3">
      <div className="label-x">Goodtrade: выигранные серии трейдера (вход + перекрытия), которые выиграли и мы · цель {m.target_pct}%</div>
      <div className="flex gap-3 text-xs font-mono my-1">
        {ACC.map(([k, n]) => <span key={k} data-testid={`series-match-${k}`}>{n}: <b>{m.total[k].won_series_matched}/{m.total[k].won_series}</b> ({pct(m.total[k])})</span>)}
      </div>
      <div className="-mx-3 overflow-x-auto scroll-thin">
        <table className="w-full text-left font-mono tabular-nums text-[11px]">
          <tbody>
            {m.sessions.map((x) => (
              <tr key={x.started_at} className="border-b border-zinc-800">
                <td className="px-3 py-1 text-zinc-400">{fmtTime(x.started_at)}</td>
                <td className="px-3 py-1">{x.asset}</td>
                <td className="px-3 py-1 text-right">трейдер {x.trader_won}/{x.series}{x.trader_claim ? ` («${x.trader_claim.won} из ${x.trader_claim.total}»)` : ""}</td>
                {ACC.map(([k]) => <td key={k} className="px-3 py-1 text-right">{x.accounts[k].won_series_matched}/{x.accounts[k].won_series}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default function TraderCompare() {
  const [d, setD] = useState({ channels: [], mismatches: [] });
  const load = useCallback(async () => { try { setD((await api.get("/compare?days=30")).data); } catch { /* ignore */ } }, []);
  useEffect(() => { load(); const t = setInterval(load, 20000); return () => clearInterval(t); }, [load]);
  return (
    <Panel testId="trader-compare" title="Сравнение с трейдером" icon={Scale}>
      <SeriesMatch />
      <p className="text-[11px] text-zinc-400 mb-2">Бот сверяет свои сделки с отчётами трейдера («С первого раза», «С перекрытия», «Минус») за 30 дней. Расхождения — повод проверить задержку или цену входа.</p>
      <div className="-mx-3 overflow-x-auto scroll-thin">
        <table className="w-full text-left font-mono tabular-nums text-xs">
          <thead>
            <tr className="border-b border-zinc-800">
              {["Канал", "Отчётов", "Совпало", "Расхожд.", "Совпадение", "WR трейдера", "WR бота"].map((h, i) => <th key={h} className={`label-x px-3 py-2 ${i ? "text-right" : ""}`}>{h}</th>)}
            </tr>
          </thead>
          <tbody>
            {d.channels.length === 0 && <tr><td colSpan={7} className="p-6 text-center text-zinc-500">[ ОТЧЁТОВ ТРЕЙДЕРОВ ПОКА НЕТ ]</td></tr>}
            {d.channels.map((c) => (
              <tr key={String(c.channel_id)} data-testid={`compare-row-${c.channel_id}`} className="border-b border-zinc-800">
                <td className="px-3 py-2 font-sans text-zinc-200 max-w-[200px] truncate">{c.title}</td>
                <td className="px-3 py-2 text-right">{c.reports}</td>
                <td className="px-3 py-2 text-right text-[#00E676]">{c.matched}</td>
                <td className="px-3 py-2 text-right text-[#FF3B30]">{c.mismatched}</td>
                <td data-testid={`compare-rate-${c.channel_id}`} className="px-3 py-2 text-right">{c.match_rate == null ? "—" : `${fmt(c.match_rate, 1)}%`}</td>
                <td className="px-3 py-2 text-right">{fmt(c.trader_wr, 1)}%</td>
                <td className="px-3 py-2 text-right">{c.bot_wr == null ? "—" : `${fmt(c.bot_wr, 1)}%`}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {d.mismatches.length > 0 && (
        <div data-testid="compare-mismatches" className="mt-3 flex flex-col gap-1">
          <div className="label-x">Последние расхождения</div>
          {d.mismatches.slice(0, 8).map((r, i) => (
            <div key={i} className="flex items-center gap-2 text-[11px] border border-zinc-800 px-2 py-1">
              <span className="font-mono text-zinc-400">{fmtTime(r.time)}</span>
              <span className="font-mono">{r.asset}</span>
              <DirBadge dir={r.direction} />
              <span className="text-zinc-400 truncate flex-1">{r.channel}</span>
              <span>трейдер: <b className={r.trader === "win" ? "text-[#00E676]" : "text-[#FF3B30]"}>{stageTxt(r)}</b></span>
              <span>бот: <b className={r.bot === "win" ? "text-[#00E676]" : "text-[#FF3B30]"}>{RES[r.bot] || "—"}{r.depth ? ` (перекр. ${r.depth})` : ""}</b></span>
            </div>
          ))}
        </div>
      )}
    </Panel>
  );
}
