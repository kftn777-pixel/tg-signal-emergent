const ST = {
  winner: ["лучшая · торгуем", "text-[#00E676] border-[#00E676]/40"],
  loser: ["отсеяна", "text-[#FF3B30] border-[#FF3B30]/40"],
  loser_hist: ["отсеяна по истории", "text-[#FF3B30]/70 border-[#FF3B30]/30"],
  explore: ["проверка (вирт.)", "text-zinc-400 border-zinc-700"],
};
const ORD = { winner: 0, explore: 1, loser_hist: 2, loser: 3 };
const tfL = (s) => Number(s) < 60 ? `S${Number(s)}` : `M${Number(s) / 60}`;

export default function OwnCombos({ d }) {
  const rows = Object.entries(d.combos || {}).map(([k, o]) => ({ k, a: k.split("|")[0], tf: k.split("|")[1], ...o }))
    .sort((x, y) => (ORD[x.status] - ORD[y.status]) || (y.wr ?? -1) - (x.wr ?? -1) || (y.hist?.wr ?? -1) - (x.hist?.wr ?? -1) || y.n - x.n);
  return (
    <div className="flex flex-col gap-2">
      <div data-testid="own-stage" className="text-[11px] text-zinc-400">
        Таймфреймы: {(d.timeframes || [5, 10, 15, 30, 60, 300, 900]).map(tfL).join(", ")} · Проверка: {d.check_interval_sec === 0 ? "постоянно" : `${d.check_interval_sec ?? 60} сек` }.
        {d.wr_filter !== false ? ` Отбор по истории: WR > ${d.min_wr ?? 55}%, от 5 входов на пару и ТФ.` : " Фильтр истории выключен. Допуск к PO — по результатам внутренней торговли."}
      </div>
      <div data-testid="own-combos" className="border border-zinc-800 max-h-72 overflow-y-auto scroll-thin">
        <table className="w-full text-[11px] font-mono">
          <thead className="text-zinc-500 sticky top-0 bg-zinc-950"><tr className="text-left">{["Пара", "ТФ", "История WR (сд.)", "Сигн.", "Сделок", "WR", "P/L", "Статус"].map((h) => <th key={h} className="px-2 py-1 font-normal">{h}</th>)}</tr></thead>
          <tbody>
            {rows.length === 0 && <tr><td colSpan={8} className="px-2 py-3 text-zinc-500">[ СИГНАЛОВ ЕЩЁ НЕ БЫЛО ]</td></tr>}
            {rows.map((r) => (
              <tr key={r.k} data-testid={`own-combo-${r.k}`} className="border-t border-zinc-900">
                <td className="px-2 py-1">{r.a.replace("_otc", " OTC")}</td><td className="px-2">{tfL(r.tf)}</td>
                <td data-testid={`own-combo-history-${r.k}`} className={`px-2 ${r.hist ? (r.history_allowed ? "text-[#00E676]" : "text-[#FF3B30]") : "text-zinc-500"}`}>{r.hist ? `${r.hist.wr}% (${r.hist.n})` : "—"}</td>
                <td className="px-2">{r.fired}</td><td className="px-2">{r.n}</td>
                <td className="px-2">{r.wr != null ? `${r.wr}%` : "—"}</td>
                <td className={`px-2 ${r.profit >= 0 ? "text-[#00E676]" : "text-[#FF3B30]"}`}>{r.profit >= 0 ? "+" : ""}{r.profit}</td>
                <td className="px-2"><span data-testid={`own-combo-status-${r.k}`} className={`text-[10px] ${d.wr_filter !== false ? (r.history_allowed ? "text-green-400" : "text-amber-400") : ST[r.status][1]}`}>{d.wr_filter !== false ? (r.history_allowed ? "допущена по истории" : r.hist?.n >= 5 ? "ниже порога WR" : "мало истории") : ST[r.status][0]}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
