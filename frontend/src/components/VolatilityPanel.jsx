import { useCallback, useEffect, useState } from "react";
import { Activity } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { api, call, fmt } from "@/lib/api";
import { Panel, btnGhost } from "@/components/kit";
import { VolNum } from "@/components/MarketVol";

const STRAT = { fixed: "Фикс.", percent: "% бал.", martingale: "Мартингейл", fixed_martingale: "Фикс. + Мартингейл", percent_martingale: "% бал. + Мартингейл" };
const IND = { bbw: "ширина Боллинджера", atr: "ATR" };
const pnl = (v) => (v > 0 ? "text-[#00E676]" : v < 0 ? "text-[#FF3B30]" : "text-zinc-400");

function Totals({ d }) {
  const box = (label, t, testId) => (
    <div data-testid={testId} className="border border-zinc-800 p-2 text-[11px]">
      <div className="label-x">{label}</div>
      <div className="font-mono">без фильтра <b className={pnl(t.without)}>{fmt(t.without)}</b></div>
      <div className="font-mono">с фильтром <b className={pnl(t.with)}>{fmt(t.with)}</b></div>
      <div className={`font-mono ${pnl(t.with - t.without)}`}>выгода {t.with - t.without >= 0 ? "+" : ""}{fmt(t.with - t.without)}</div>
    </div>
  );
  return (
    <div className="grid grid-cols-2 gap-2">
      {box("Виртуальные сделки", d.totals.virtual, "vol-total-virtual")}
      {box("Реальные (Pocket Option)", d.totals.pocket, "vol-total-pocket")}
    </div>
  );
}

function Row({ k, i, min }) {
  const th = k.learn?.threshold;
  return (
    <tr data-testid={`vol-row-${i}`} className="border-b border-zinc-800 text-[11px]">
      <td className="px-2 py-1.5 font-mono">{k.asset.replace("_otc", " OTC")}</td>
      <td className="px-2 py-1.5 max-w-[130px] truncate text-zinc-300">{k.channel}</td>
      <td className="px-2 py-1.5">{STRAT[k.strategy] || k.strategy}{k.kind === "pocket" && <span className="ml-1 text-[9px] text-[#00E676]">PO</span>}</td>
      <td className="px-2 py-1.5 font-mono">
        <div className="w-16 h-1.5 bg-zinc-900"><div className="h-full bg-sky-500" style={{ width: `${Math.min(100, (k.learn.n / min) * 100)}%` }} /></div>
        {k.learn.n}/{min}
      </td>
      <td className="px-2 py-1.5">{th && !k.learn.ready && <span className="text-[9px] border border-sky-500/40 text-sky-400 px-1 mr-1">обучение</span>}{th ? <span title={`WR выше порога ${th.wr_above}% / ниже ${th.wr_below}%`}>{IND[th.indicator]} ≥ {th.value.toFixed(4)}% <span className="text-zinc-500">({fmt(th.wr_above, 0)}% vs {fmt(th.wr_below, 0)}%)</span></span> : <span className="text-zinc-500">{k.learn.n < 20 ? "мало данных" : "опасной зоны нет"}</span>}</td>
      <td className="px-2 py-1.5"><VolNum z={k.now} testId={`vol-now-${i}`} /></td>
      <td className="px-2 py-1.5">{k.blocked_now ? <span className="text-[#FF9500]">пауза</span> : <span className="text-zinc-500">норма</span>}</td>
      <td className={`px-2 py-1.5 font-mono text-right ${pnl(k.eval.gain)}`}>{k.eval.gain >= 0 ? "+" : ""}{fmt(k.eval.gain)}</td>
    </tr>
  );
}

export default function VolatilityPanel({ settings, refresh }) {
  const [d, setD] = useState(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => { try { setD((await api.get("/volatility?days=90")).data); } catch { /* ignore */ } }, []);
  useEffect(() => { load(); const t = setInterval(load, 60000); return () => clearInterval(t); }, [load]);
  const toggle = async (v) => { if (await call(() => api.put("/settings", { vol_filter: v }), v ? "Фильтр волатильности включён" : "Фильтр выключен")) refresh(); };
  const toggleRed = async (v) => { if (await call(() => api.put("/settings", { red_skip: v }), v ? "Пропуск сигналов в красной зоне включён" : "Пропуск в красной зоне выключен")) refresh(); };
  const backfill = async () => { setBusy(true); const r = await call(() => api.post("/volatility/backfill")); setBusy(false); if (r) { load(); } };
  return (
    <Panel testId="volatility-panel" title="Фильтр волатильности" icon={Activity}>
      <div className="flex flex-col gap-2">
        <div className="flex flex-wrap sm:flex-nowrap items-center gap-2 text-xs">
          <Switch data-testid="red-skip-switch" checked={settings?.red_skip !== false} onCheckedChange={toggleRed} className="data-[state=checked]:bg-[#FF3B30]" />
          <span className="flex-1 min-w-[200px]">Пропускать сигнал полностью (и реальную, и виртуальную сделку), если в момент входа цифра пары красная</span>
        </div>
        <div className="flex flex-wrap sm:flex-nowrap items-center gap-2 text-xs">
          <Switch data-testid="vol-filter-switch" checked={!!settings?.vol_filter} onCheckedChange={toggle} className="data-[state=checked]:bg-[#00E676]" />
          <span className="flex-1 min-w-[200px]">Не ставить реально, когда волатильность пары в зоне, где обычно начинаются серии проигрышей</span>
          <Button data-testid="vol-backfill-btn" onClick={backfill} disabled={busy} className={`${btnGhost} h-7 text-[11px]`}>{busy ? "..." : "Заполнить историю 7 дн."}</Button>
        </div>
        <div className="flex flex-wrap sm:flex-nowrap items-center gap-2 text-xs">
          <Switch data-testid="vol-reverse-switch" checked={!!settings?.vol_reverse} onCheckedChange={async (v) => { if (await call(() => api.put("/settings", { vol_reverse: v }), v ? "Разворот при высокой волатильности включён" : "Разворот выключен") ) refresh(); }} className="data-[state=checked]:bg-[#F5A623]" />
          <span className="flex-1 min-w-[200px]">При волатильности OTC выше установленного порога (из блока «Стоп всей торговли» на графике) не пропускать сигнал, а торговать против него</span>
        </div>
        <p className="text-[11px] text-zinc-400 leading-snug">
          На каждой сделке бот записывает ширину канала Боллинджера (20, 2) и ATR (14) на минутных свечах. Для каждой связки «пара + канал + стратегия» он ищет уровень, выше которого винрейт заметно падает и сделки уходят в минус.
          Блокировка начинается после {d?.min_trades || 50} сделок; уровень считается по всей истории связки, а таблица и выгода — за 90 дней. Для реальных сделок выгода считается по тем ставкам, которые фильтр пометил как опасные. Когда обученная связка входит в опасную зону или выходит из неё, бот пишет в ваш Telegram («Избранное») — даже если фильтр выключен. Виртуальные сделки идут всегда, поэтому видно, сколько фильтр сэкономил бы или упустил (оценка без подглядывания в будущее).
        </p>
        {d && <Totals d={d} />}
        {d?.real_skipped > 0 && <div data-testid="vol-real-skipped" className="text-[11px] text-[#FF9500]">Пропущено реальных ставок фильтром: {d.real_skipped}</div>}
        <div className="-mx-3 overflow-x-auto scroll-thin max-h-[360px] overflow-y-auto">
          <table className="w-full text-left">
            <thead><tr className="border-b border-zinc-800">{["Пара", "Канал", "Стратегия", "История", "Опасный уровень", "Сейчас", "Статус", "Выгода"].map((h) => <th key={h} className="label-x px-2 py-1.5">{h}</th>)}</tr></thead>
            <tbody>
              {(!d || d.keys.length === 0) && <tr><td colSpan={8} className="p-4 text-center text-xs text-zinc-500 font-mono">[ ИСТОРИЯ ПОКА ПУСТА ]</td></tr>}
              {d?.keys.map((k, i) => <Row key={`${k.asset}-${k.channel_id}-${k.strategy}-${k.kind}`} k={k} i={i} min={d.min_trades} />)}
            </tbody>
          </table>
        </div>
      </div>
    </Panel>
  );
}
