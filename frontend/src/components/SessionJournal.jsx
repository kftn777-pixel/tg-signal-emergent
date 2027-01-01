import { useCallback, useEffect, useState } from "react";
import { History, ChevronDown, ChevronRight, Mic } from "lucide-react";
import { api, fmt, fmtTime } from "@/lib/api";
import { Panel, DirBadge, ResultBadge } from "@/components/kit";
import { SessionReport, SessionChartSettings, TwinReports } from "@/components/SessionReport";

const KIND_RU = { pair: "пара", trade: "сделка", plan: "план", stop: "стоп", report: "отчёт", other: "—", open: "сделка" };
const pnl = (v) => (v > 0 ? "text-[#00E676]" : v < 0 ? "text-[#FF3B30]" : "text-zinc-400");

function TraderTag({ t }) {
  if (!t) return null;
  const txt = t.result === "win" ? (t.stage === 0 ? "трейдер: с 1-го раза" : t.stage ? `трейдер: с ${t.stage}-го перекрытия` : "трейдер: плюс") : "трейдер: минус";
  return <span className={`text-[9px] border px-1 ${t.result === "win" ? "border-green-500/30 text-[#00E676]" : "border-red-500/30 text-[#FF3B30]"}`}>{txt}</span>;
}

function Event({ e }) {
  const trade = e.kind === "trade";
  return (
    <div data-testid={`session-event-${e.id}`} className={`relative pl-5 py-1 text-[11px] ${trade ? "" : "text-zinc-500"}`}>
      <span className={`absolute left-1 top-2.5 w-2 h-2 rounded-full ${trade ? (e.result === "win" ? "bg-[#00E676]" : e.result === "loss" ? "bg-[#FF3B30]" : "bg-zinc-400") : "bg-zinc-700"}`} />
      <div className="flex items-center gap-2 flex-wrap">
        <span className="font-mono text-zinc-400">{fmtTime(e.time)}</span>
        <span className="uppercase text-[9px] tracking-wider">{KIND_RU[e.kind] || e.kind}</span>
        {e.origin === "voice" && <Mic size={10} className="text-sky-400" />}
        {trade && <DirBadge dir={e.direction} />}
        {trade && e.overlap > 0 && <span className="text-[9px] border border-amber-500/40 text-[#F5A623] px-1">перекрытие ×{e.overlap}</span>}
        {trade && <ResultBadge result={e.result} status={e.trade_status || (e.result ? "closed" : "open")} />}
        {trade && e.profit != null && <span className={`font-mono ${pnl(e.profit)}`}>{e.profit > 0 ? "+" : ""}{fmt(e.profit)}</span>}
        <TraderTag t={e.trader_result} />
      </div>
      <div className="text-zinc-500 truncate"><span data-no-i18n>{e.text}</span>{e.note && !trade ? ` — ${e.note}` : ""}</div>
    </div>
  );
}

function SessionRow({ s }) {
  const [open, setOpen] = useState(s.active);
  const m = s.summary;
  return (
    <div data-testid={`session-${s.id}`} className="border-b border-zinc-800">
      <button data-testid={`session-toggle-${s.id}`} onClick={() => setOpen(!open)} className="w-full flex items-center gap-2 px-3 py-2 text-xs hover:bg-zinc-900 text-left">
        {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
        <span className={`w-1.5 h-1.5 rounded-full ${s.active ? "bg-[#00E676] dot-pulse" : "bg-zinc-600"}`} />
        <span className="font-mono font-semibold">{s.asset}{s.otc ? " OTC" : ""}</span>
        <span className="text-zinc-400 truncate max-w-[160px]">{s.title}</span>
        <span className="text-zinc-500 font-mono">{fmtTime(s.started_at)}{s.ended_at ? `–${fmtTime(s.ended_at)}` : " · идёт"}</span>
        <span className="ml-auto font-mono text-zinc-300">{m.wins}/{m.losses} · серий {m.series} · перекр. {m.overlaps}</span>
        <span data-testid={`session-profit-${s.id}`} className={`font-mono w-20 text-right ${pnl(m.profit)}`}>{m.profit > 0 ? "+" : ""}{fmt(m.profit)}</span>
      </button>
      {open && (
        <div className="px-3 pb-2 ml-3 border-l border-zinc-800">
          {s.events.map((e) => <Event key={e.id} e={e} />)}
          <div className="text-[10px] text-zinc-500 pt-1">
            Итог: {m.result} · виртуально (фикс.) {fmt(m.profit)} · Pocket Option {fmt(m.pocket_profit)}{s.end_reason ? ` · завершена: ${s.end_reason}` : ""}
          </div>
          {!s.active && <SessionReport id={s.id} />}
        </div>
      )}
    </div>
  );
}

export default function SessionJournal() {
  const [rows, setRows] = useState([]);
  const load = useCallback(async () => { try { setRows((await api.get("/sessions?limit=15")).data); } catch { /* ignore */ } }, []);
  useEffect(() => { load(); const t = setInterval(load, 10000); return () => clearInterval(t); }, [load]);
  return (
    <Panel testId="session-journal" title="Журнал сессий" icon={History}>
      <p className="text-[11px] text-zinc-400 mb-2">Каждая сессия канала: пара, сделки, перекрытия и итог. Результаты — по виртуальной фиксированной ставке.</p>
      <SessionChartSettings />
      <div className="-mx-3 -mb-3 max-h-[420px] overflow-y-auto scroll-thin border-t border-zinc-800">
        {rows.length === 0 && <div className="p-6 text-center text-xs text-zinc-500 font-mono">[ СЕССИЙ ПОКА НЕТ ]</div>}
        {rows.map((s) => <SessionRow key={s.id} s={s} />)}
        <TwinReports />
      </div>
    </Panel>
  );
}
