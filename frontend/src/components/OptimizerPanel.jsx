import { useCallback, useEffect, useState } from "react";
import { Wand2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { api, call, fmt } from "@/lib/api";
import { Panel, btnGhost } from "@/components/kit";

const STRAT = { percent: "% депозита", martingale: "Мартингейл", fixed: "Фикс.", fixed_martingale: "Фикс. + Мартингейл", percent_martingale: "% депозита + Мартингейл" };

function Rec({ r }) {
  const applied = r.preset_enabled && r.preset;
  const p = applied ? r.preset : r.recommendation.preset;
  const res = r.recommendation.result;
  const pos = res.profit >= 0;
  const changed = applied && JSON.stringify(r.preset) !== JSON.stringify(r.recommendation.preset);
  return (
    <div className="grid grid-cols-2 sm:grid-cols-4 gap-x-3 gap-y-1 text-[11px] font-mono">
      <span>Стратегия: <b className="text-zinc-100">{STRAT[p.strategy]}</b></span>
      <span>Ставка: <b className="text-zinc-100">{p.percent}%</b> депо</span>
      <span>Множитель: <b className="text-zinc-100">×{p.strategy.endsWith("_martingale") || p.strategy === "martingale" || p.max_overlaps > 0 ? p.mg_multiplier : 1}</b></span>
      <span>{p.strategy.endsWith("_martingale") || p.strategy === "martingale" ? "Шагов" : "Перекрытий"}: <b className="text-zinc-100">{p.strategy.endsWith("_martingale") || p.strategy === "martingale" ? p.mg_max_steps : p.max_overlaps}</b></span>
      <span>Стоп-день: <b className="text-zinc-100">−{p.daily_stop_pct}%</b></span>
      <span>Пауза после: <b className="text-zinc-100">{p.max_loss_streak}</b> LOSS подряд</span>
      <span>Блок всех каналов: <b className="text-zinc-100">{p.loss_block_hours ?? 24} ч</b></span>
      <span>Прогноз: <b className={pos ? "text-[#00E676]" : "text-[#FF3B30]"}>{pos ? "+" : ""}{fmt(res.roi)}%</b></span>
      <span>Просадка: <b className="text-zinc-100">{fmt(res.max_dd)}%</b></span>
      {applied && <span className="col-span-full text-[10px] text-[#00E676]">Показаны включённые настройки канала{changed ? " · по новой истории есть другой вариант — нажмите «Обновить»" : ""}</span>}
      {r.short_history && <span className="col-span-full text-[10px] text-zinc-500">История меньше 30 сигналов — рискованные варианты (ставка &gt;2%, множитель &gt;2) не предлагаются.</span>}
    </div>
  );
}

function Row({ r, reload }) {
  const apply = async (enabled) => {
    const body = { channel_id: String(r.channel_id), enabled, preset: enabled && r.recommendation ? r.recommendation.preset : null };
    await call(() => api.post("/optimizer/apply", body), enabled ? "Настройки канала включены" : "Используются общие настройки");
    reload();
  };
  const losing = r.recommendation && r.recommendation.result.profit < 0;
  return (
    <div data-testid={`optimizer-row-${r.channel_id}`} className="px-3 py-2 flex flex-col gap-1.5">
      <div className="flex items-center gap-2 text-xs">
        <span className="text-[10px] text-zinc-500">{r.kind === "youtube" ? "YT" : "TG"}</span>
        <span className="font-semibold truncate flex-1">{r.title}</span>
        <span className="font-mono text-[11px] text-zinc-400">ист. {r.history} · WR {fmt(r.winrate, 1)}% · макс. серия LOSS {r.max_loss_streak}</span>
        {r.recommendation && (
          <label className="flex items-center gap-1 text-[11px]">
            {r.preset_enabled ? "вкл" : "выкл"}
            <Switch data-testid={`optimizer-toggle-${r.channel_id}`} checked={r.preset_enabled} onCheckedChange={apply} className="scale-75 data-[state=checked]:bg-[#00E676]" />
          </label>
        )}
      </div>
      {r.recommendation ? <Rec r={r} /> : <div className="text-[11px] text-zinc-500">Мало истории — нужно минимум 5 закрытых сигналов.</div>}
      {losing && <div className="text-[11px] text-[#FF9500]">На истории канал убыточен при любых настройках — лучше выключить для него ставки Pocket Option.</div>}
      {r.preset_enabled && r.recommendation && (
        <Button data-testid={`optimizer-refresh-${r.channel_id}`} onClick={() => apply(true)} className={`${btnGhost} h-6 px-2 self-start text-[11px]`}>Обновить по новой истории</Button>
      )}
    </div>
  );
}

export default function OptimizerPanel() {
  const [rows, setRows] = useState([]);
  const load = useCallback(async () => {
    try { setRows((await api.get("/optimizer")).data); } catch { /* ignore */ }
  }, []);
  useEffect(() => { load(); const t = setInterval(load, 60000); return () => clearInterval(t); }, [load]);
  return (
    <Panel testId="optimizer-panel" title="Подбор настроек по истории" icon={Wand2}
      right={<Button data-testid="optimizer-recalc" onClick={load} className={`${btnGhost} h-7`}>Пересчитать</Button>}>
      <p className="text-[11px] text-zinc-400 mb-2">
        Бот перебирает ставку от депозита, множитель и число шагов мартингейла/перекрытий, дневной стоп и паузу после серии проигрышей на истории каждого канала и выбирает лучший вариант с просадкой не больше 35%. Включённые настройки канала заменяют общие. История ≠ гарантия.
      </p>
      <div className="-mx-3 -mb-3 divide-y divide-zinc-800">
        {rows.length === 0 && <div className="p-4 text-xs text-zinc-500 font-mono">[ ДОБАВЬТЕ КАНАЛЫ ]</div>}
        {rows.map((r) => <Row key={String(r.channel_id)} r={r} reload={load} />)}
      </div>
    </Panel>
  );
}
