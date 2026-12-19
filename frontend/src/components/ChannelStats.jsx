import { useCallback, useEffect, useState } from "react";
import { BarChart3, LoaderCircle, Play } from "lucide-react";
import { api, call, fmt, STRATEGY_LABELS } from "@/lib/api";
import { Panel } from "@/components/kit";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";

const pnlCls = (v) => (v > 0 ? "text-[#00E676]" : v < 0 ? "text-[#FF3B30]" : "text-zinc-400");
const EMPTY = { trades: 0, wins: 0, losses: 0, winrate: 0, profit: 0 };

function Cell({ d, tid }) {
  d = d || EMPTY;
  return (
    <td className="px-3 py-2 text-right" data-testid={tid}>
      <div className={pnlCls(d.profit)}>{d.profit > 0 ? "+" : ""}{fmt(d.profit)}</div>
      <div className="text-[10px] text-zinc-500">{d.wins}/{d.losses} · {fmt(d.winrate, 1)}%</div>
    </td>
  );
}

// Настройки REAL-виртуальной сверки: стратегия («Как DEMO» по умолчанию), баланс счёта и коррекция точки виртуального входа.
function ShadowPicker() {
  const [info, setInfo] = useState(null);
  const [bal, setBal] = useState("");
  const [corr, setCorr] = useState("0");
  const apply = (r) => { setInfo(r.data); setBal(String(r.data.start_balance)); setCorr(String(r.data.corr_s)); };
  const load = useCallback(async () => {
    try { apply(await api.get("/real-shadow")); } catch { setInfo(null); }
  }, []);
  useEffect(() => { load(); }, [load]);
  if (!info) return null;
  const save = async (body, msg) => { const r = await call(() => api.put("/real-shadow", body), msg); if (r) apply(r); };
  const label = (c) => (c === "demo" ? `Как DEMO (${STRATEGY_LABELS[info.demo_strategy] || info.demo_strategy})` : STRATEGY_LABELS[c] || c);
  const lim = info.corr_limit;
  const commitBal = () => { const v = parseFloat(bal); if (!(v >= 1) || v === info.start_balance) { setBal(String(info.start_balance)); return; } save({ balance: v }, `Баланс REAL виртуального: $${fmt(v)}`); };
  const commitCorr = () => { const v = Math.max(-lim, Math.min(lim, parseFloat(corr) || 0)); setCorr(String(v)); if (v !== info.corr_s) save({ corr_s: v }, `Коррекция точки входа: ${v} с`); };
  return (
    <div className="flex flex-col gap-2 text-[11px] text-zinc-400 mb-2" data-testid="real-shadow-picker">
      <div className="flex flex-wrap items-center gap-2">
        <span>Стратегия REAL виртуального:</span>
        <Select value={info.choice} onValueChange={(v) => save({ strategy: v }, "Стратегия REAL-сверки изменена")}>
          <SelectTrigger data-testid="real-shadow-select" className="h-7 w-72 rounded-sm bg-zinc-950 border-zinc-800 text-xs"><SelectValue /></SelectTrigger>
          <SelectContent>{info.choices.map((c) => <SelectItem key={c} value={c}>{label(c)}</SelectItem>)}</SelectContent>
        </Select>
        <span className="text-zinc-500">сейчас: {STRATEGY_LABELS[info.effective] || info.effective} · баланс ${fmt(info.balance)}{info.mg_step ? ` · шаг ${info.mg_step}` : ""}</span>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-1" title="Начальный баланс виртуального REAL-счёта. После изменения счёт начинается с этой суммы.">
          Баланс счёта REAL $
          <input data-testid="real-shadow-balance" type="number" min={1} step="any" value={bal} onChange={(e) => setBal(e.target.value)}
            onBlur={commitBal} onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
            className="w-28 h-7 bg-zinc-950 border border-zinc-800 px-2 font-mono text-xs text-zinc-200 focus:outline-none focus:border-zinc-500" />
        </label>
      </div>
      <div className="flex flex-wrap items-center gap-2" data-testid="real-shadow-correction"
        title="Коррекция точки виртуального входа REAL для более точной статистики по историческим данным. Минус: виртуальная сделка стартует раньше, цена входа берётся из истории Pocket Option REAL-счёта (тики: до секунды для последних ~2 минут, глубже: минутные свечи) и расчёт идёт от этой точки. Плюс: вход позже. Авто: подбирает значение так, чтобы вход был ближе к точке входа DEMO.">
        <Switch data-testid="real-shadow-corr-on" checked={info.corr_on || info.corr_auto} className="scale-75 data-[state=checked]:bg-[#F5A623]"
          onCheckedChange={(x) => save(x ? { corr_on: true } : { corr_on: false, corr_auto: false }, x ? "Коррекция включена" : "Коррекция выключена")} />
        <span className={info.corr_on || info.corr_auto ? "text-[#F5A623]" : ""}>Коррекция точки виртуального входа</span>
        <input data-testid="real-shadow-corr-sec" type="number" min={-lim} max={lim} step="1" value={info.corr_auto ? "" : corr} placeholder={info.corr_auto ? "авто" : ""}
          disabled={info.corr_auto} onChange={(e) => setCorr(e.target.value)} onBlur={commitCorr} onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
          className="w-16 h-7 bg-zinc-950 border border-zinc-800 px-2 font-mono text-xs text-zinc-200 disabled:opacity-50 focus:outline-none focus:border-zinc-500" />
        <span>с</span>
        <label className="flex items-center gap-1" title="Считать автоматически: стремиться к точке входа DEMO и ценам REAL-счёта на момент входа и выхода">
          <Switch data-testid="real-shadow-corr-auto" checked={info.corr_auto} className="scale-[0.6] data-[state=checked]:bg-[#00B8D4]"
            onCheckedChange={(x) => save({ corr_auto: x, ...(x ? {} : {}) }, x ? "Авто-коррекция включена" : "Авто-коррекция выключена")} />
          <span>авто</span>
        </label>
        <span className="text-zinc-500">минус = вход раньше по истории Pocket Option (до секунды в пределах ~2 мин, глубже до минуты)</span>
      </div>
    </div>
  );
}

export default function ChannelStats({ rows }) {
  const [extra, setExtra] = useState({});
  const [testRunning, setTestRunning] = useState(false);
  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const list = (await api.get("/real-shadow/channels")).data;
        if (alive) setExtra(Object.fromEntries(list.map((x) => [String(x.channel_id), x])));
      } catch { /* старый бэкенд без /real-shadow: колонки остаются пустыми */ }
    };
    load();
    const t = setInterval(load, 15000);
    return () => { alive = false; clearInterval(t); };
  }, []);
  return (
    <Panel testId="channel-stats" title="Статистика по каналам" icon={BarChart3}>
      <p className="text-[11px] text-zinc-400 mb-2">Прибыль и процент выигрышей (W/L · WR) по каждому каналу. Отсортировано по прибыли фиксированной стратегии. Три крайних столбца: счёт DEMO, REAL виртуальный (сверка без ставок) и REAL (живые деньги кошелька).</p>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-testid="start-test-session"
          disabled={testRunning}
          onClick={async () => {
            setTestRunning(true);
            const result = await call(() => api.post("/test-session"), "Тестовая сессия запущена. Итоги придут в Telegram.");
            setTestRunning(false);
            return result;
          }}
          className="inline-flex items-center gap-2 border border-[#00B8D4]/50 px-3 py-2 text-xs text-[#67E8F9] transition hover:bg-[#00B8D4]/10 disabled:cursor-wait disabled:opacity-60"
        >
          {testRunning ? <LoaderCircle size={14} className="animate-spin" /> : <Play size={14} />}
          Запустить тестовую сессию
        </button>
        <span className="text-[10px] text-zinc-500">Синтетическая симуляция · без ставок Pocket Option · сводка придёт в Telegram</span>
      </div>
      <ShadowPicker />
      <div className="-mx-3 -mb-3 overflow-x-auto scroll-thin">
        <table className="w-full text-left font-mono tabular-nums text-xs">
          <thead>
            <tr className="border-b border-zinc-800">
              <th className="label-x px-3 py-2">Канал</th>
              <th className="label-x px-3 py-2 text-right">Сигналов</th>
              {Object.values(STRATEGY_LABELS).map((l) => <th key={l} className="label-x px-3 py-2 text-right">Вирт. {l}</th>)}
              <th className="label-x px-3 py-2 text-right">Pocket Option DEMO</th>
              <th className="label-x px-3 py-2 text-right text-amber-300">REAL виртуальный</th>
              <th className="label-x px-3 py-2 text-right text-amber-300">REAL (живые деньги)</th>
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 && <tr><td colSpan={9} className="p-6 text-center text-zinc-500">[ НЕТ ДАННЫХ ]</td></tr>}
            {rows.map((r) => {
              const x = extra[String(r.channel_id)] || {};
              return (
                <tr key={String(r.channel_id)} data-testid={`channel-stat-${r.channel_id ?? "manual"}`} className="border-b border-zinc-800 hover:bg-zinc-900">
                  <td className="px-3 py-2 font-sans text-zinc-200 max-w-[220px] truncate">{r.title}</td>
                  <td className="px-3 py-2 text-right text-zinc-300">{r.signals}</td>
                  {Object.keys(STRATEGY_LABELS).map((k) => <Cell key={k} d={r.virtual[k]} />)}
                  <Cell d={x.demo} tid={`channel-demo-${r.channel_id ?? "manual"}`} />
                  <Cell d={x.shadow} tid={`channel-shadow-${r.channel_id ?? "manual"}`} />
                  <Cell d={x.real} tid={`channel-real-${r.channel_id ?? "manual"}`} />
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}
