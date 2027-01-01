import { DelaySummary } from "@/components/DelayInfo";
import { useMemo, useState } from "react";
import { ListOrdered } from "lucide-react";
import { fmt, fmtTime, STRATEGY_LABELS } from "@/lib/api";
import { Panel, DirBadge, ResultBadge, CandleMark } from "@/components/kit";
import { seriesLine } from "@/lib/seriesStats.mjs";
import { resultNote } from "@/lib/resultNote.mjs";

const TABS = [["", "Все"], ["pocket", "Pocket Option"], ["virtual", "Виртуальные"]];

function channelName(trade) {
  return trade.channel || (trade.channel_id == null ? "Ручной тест" : String(trade.channel_id));
}

function strategyName(strategy) {
  if (strategy === "real_shadow") return "REAL · виртуальная сверка";
  return STRATEGY_LABELS[strategy] || strategy || "Без стратегии";
}

function decisionNote(t) {
  if (!t.decision_source) return "";
  return `решение: ${t.decision_result === "win" ? "зайдёт" : "не зайдёт"} по ${t.decision_source} ${t.decision_price}`;
}

function Row({ t }) {
  const pos = (t.profit || 0) >= 0;
  const dn = [resultNote(t), decisionNote(t)].filter(Boolean).join(" · ");
  const leg = t.series_leg != null ? (t.series_leg ? `серия: перекрытие ${t.series_leg}` : "серия: вход") : "";
  return (
    <tr data-testid={`trade-row-${t.id}`} className="border-b border-zinc-800 hover:bg-zinc-900 font-mono tabular-nums text-xs">
      <td className="px-3 py-2 text-zinc-400">{fmtTime(t.opened_at)}</td>
      <td className="px-3 py-2">
        {t.kind === "pocket" ? (
          <span className={t.account === "real" ? "text-[#FF3B30]" : "text-zinc-200"}>PO·{t.account === "real" ? "РЕАЛ" : "ДЕМО"}</span>
        ) : <span className="text-zinc-400">Вирт.</span>}
      </td>
      <td className="px-3 py-2 font-sans text-zinc-300">{strategyName(t.strategy)}{t.mg_step ? ` ·${t.mg_step}` : ""}</td>
      <td className="px-3 py-2 font-sans text-zinc-300 max-w-[220px] truncate" title={channelName(t)}>{channelName(t)}</td>
      <td className="px-3 py-2 font-semibold">{t.asset}</td>
      <td className="px-3 py-2"><DirBadge dir={t.direction} /></td>
      <td className="px-3 py-2 text-right">${fmt(t.amount)}</td>
      <td className="px-3 py-2 text-right text-zinc-400">{t.open_price ?? "—"}{t.close_price ? ` → ${t.close_price}` : ""}</td>
      <td className="px-3 py-2"><span className="inline-flex items-center gap-1"><ResultBadge result={t.result} status={t.status} /><CandleMark c={t.candle_check} testId={`trade-candle-${t.id}`} /></span></td>
      <td className={`px-3 py-2 text-right ${t.profit == null ? "text-zinc-500" : pos ? "text-[#00E676]" : "text-[#FF3B30]"}`}>
        {t.profit == null ? "—" : `${pos ? "+" : ""}${fmt(t.profit)}`}
      </td>
      <td className="px-3 py-2 text-[10px] text-zinc-500 max-w-[220px] truncate" title={t.error || [dn, leg, t.price_source && `цена: ${t.price_source}`, t.entry_correction_applied != null && `коррекция виртуального входа ${t.entry_correction_applied}с (${t.open_price_source || "источник не указан"})`, t.entry_delay_applied != null && `задержка PO ${t.entry_delay_applied}с`, t.payout_source && `выплата ${t.payout}%: ${t.payout_source}`].filter(Boolean).join(" · ")}>{t.error || [dn, t.price_source && `цена: ${t.price_source}`, t.entry_correction_applied != null && `корр. ${t.entry_correction_applied}с`, t.entry_delay_applied != null && `PO +${t.entry_delay_applied}с`, t.payout_source && `выплата ${t.payout}%`].filter(Boolean).join(" · ")}</td>
    </tr>
  );
}

function TradeSummary({ rows }) {
  const closed = rows.filter((t) => t.status === "closed");
  const wins = closed.filter((t) => t.result === "win").length;
  const losses = closed.filter((t) => t.result === "loss").length;
  const decided = wins + losses;
  const profit = closed.reduce((sum, t) => sum + (Number(t.profit) || 0), 0);
  const positive = profit >= 0;
  return (
    <span data-testid="trades-summary" className="font-mono text-[11px] text-zinc-400 tabular-nums whitespace-nowrap">
      ИТОГ: {closed.length} сд · WR {fmt(decided ? wins / decided * 100 : 0, 1)}% · <span className={positive ? "text-[#00E676]" : "text-[#FF3B30]"}>{positive ? "+" : ""}{fmt(profit)}</span>
      {rows.some((t) => t.status === "open") && <span className="text-zinc-500"> · открытых {rows.filter((t) => t.status === "open").length}</span>}
    </span>
  );
}

export default function TradesTable({ trades, stats, lostLimit, seriesCap }) {
  const [tab, setTab] = useState("");
  const [strategy, setStrategy] = useState("");
  const strategies = useMemo(() => [...new Set(trades.map((t) => t.strategy).filter(Boolean))].sort((a, b) => strategyName(a).localeCompare(strategyName(b), "ru")), [trades]);
  const rows = trades.filter((t) => (!tab || t.kind === tab) && (!strategy || t.strategy === strategy));
  const sLine = useMemo(() => seriesLine(rows, Number(lostLimit) || 0, Number(seriesCap) || 3), [rows, lostLimit, seriesCap]);
  return (
    <Panel
      testId="trades-table"
      title="Сделки"
      icon={ListOrdered}
      right={
        <div className="flex flex-wrap items-center justify-end gap-2">
          <TradeSummary rows={rows} />
          <select data-testid="trades-strategy-filter" value={strategy} onChange={(e) => setStrategy(e.target.value)} aria-label="Фильтр по стратегии"
            className="h-6 border border-zinc-800 bg-zinc-950 px-1.5 text-[11px] text-zinc-300 outline-none hover:border-zinc-700 focus:border-zinc-500">
            <option value="">Все стратегии</option>
            {strategies.map((value) => <option key={value} value={value}>{strategyName(value)}</option>)}
          </select>
          <div className="flex border border-zinc-800">
            {TABS.map(([k, l]) => (
              <button key={k || "all"} data-testid={`trades-tab-${k || "all"}`} onClick={() => setTab(k)}
                className={`px-2 h-6 text-[11px] ${tab === k ? "bg-white text-black" : "text-zinc-400 hover:bg-zinc-800"}`}>{l}</button>
            ))}
          </div>
        </div>
      }
    >
      {stats?.delay?.n > 0 && <div className="mb-2"><DelaySummary d={stats.delay} testId="pocket-delay-summary" /></div>}
      {sLine && <div data-testid="trades-series-line" className="mb-2 font-mono text-[10px] text-zinc-400 truncate" title={sLine}>{sLine}</div>}
      <div className="-m-3 overflow-x-auto scroll-thin">
        <table className="w-full text-left">
          <thead>
            <tr className="border-b border-zinc-800">
              {["Время", "Счёт", "Стратегия", "Канал", "Актив", "Напр.", "Сумма", "Цена", "Итог", "Прибыль", ""].map((h, i) => (
                <th key={i} className={`label-x px-3 py-2 ${["Сумма", "Цена", "Прибыль"].includes(h) ? "text-right" : ""}`}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 && (
              <tr><td colSpan={11} className="p-6 text-center text-xs font-mono text-zinc-500">[ НЕТ ДАННЫХ ]</td></tr>
            )}
            {rows.map((t) => <Row key={t.id} t={t} />)}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}
