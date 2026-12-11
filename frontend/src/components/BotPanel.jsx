import { useEffect, useRef, useState } from "react";
import { Bot, Save, Zap } from "lucide-react";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { api, call, STRATEGY_LABELS } from "@/lib/api";
import { Panel, Field, inputCls, btnPrimary } from "@/components/kit";
import { LossBlockButton, LossBlockInfo } from "@/components/LossBlock";
import { DailyReset } from "@/components/DailyReset";
import AutoDisable from "@/components/AutoDisable";
import { RecoveryButton } from "@/components/RecoveryButton";

const NUM_FIELDS = ["fixed_amount", "percent", "mg_base", "mg_multiplier", "mg_max_steps", "max_trades_per_day", "max_daily_loss", "default_expiry", "virtual_payout", "max_overlaps", "auto_disable_wr", "auto_disable_min", "report_hour", "manual_stop_losses", "max_loss_streak", "loss_block_hours", "advice_hour", "charts_every_h"];

function Num({ k, label, f, set }) {
  return (
    <Field label={label}>
      <Input data-testid={`setting-${k}`} type="number" step="any" className={inputCls} value={f[k] ?? ""} onChange={(e) => set(k, e.target.value)} />
    </Field>
  );
}

function PriorityBox({ f, set }) {
  const man = f.priority === "manual";
  return (
    <div data-testid="priority-box" className={`flex flex-col gap-2 border p-2 ${man ? "border-sky-500/40 bg-sky-500/5" : "border-zinc-800"}`}>
      <div className="flex items-center justify-between gap-2">
        <div>
          <div className="text-sm font-semibold">{man ? "Приоритет: ручные настройки" : "Приоритет: условия из сигнала"}</div>
          <div className="text-[11px] text-zinc-400">{man
            ? "Из сигнала берутся только пара и направление. Экспирация, вход сразу, сумма перекрытия (×мартин) и стоп после проигрышей — ваши."
            : "Экспирация, время входа и множитель перекрытия берутся из сигнала; если их нет — из настроек."}</div>
        </div>
        <Switch data-testid="priority-switch" checked={man} onCheckedChange={(v) => set("priority", v ? "manual" : "signal")} className="data-[state=checked]:bg-sky-500" />
      </div>
      {man && <Num k="manual_stop_losses" label="Стоп канала после N проигрышей подряд (0 — нет)" f={f} set={set} />}
      <p className="text-[10px] text-zinc-500">Свой приоритет можно задать каналу в его строке (Telegram и YouTube). Не забудьте «Сохранить».</p>
    </div>
  );
}

function ForceStart({ refresh }) {
  const [busy, setBusy] = useState(false);
  const [removed, setRemoved] = useState(null);
  const go = async () => {
    if (!window.confirm("Снять ВСЕ блокировки входящих сделок на 100% и включить торговлю по всем каналам?\n\nСнимается всё: блокировка серии проигрышей, дневные лимиты, паузы каналов, фокус, фильтр волатильности, пропуск красной зоны, снимок графика, расписание каналов.\n\nБез сверки с брокером — если есть зависшие сделки, используйте «Восстановить торговлю».")) return;
    setBusy(true);
    const r = await call(() => api.post("/bot/force-start"), "Все блокировки сняты, торговля запущена");
    if (r) { setRemoved(r.removed || []); refresh(); }
    setBusy(false);
  };
  return (
    <div className="space-y-1">
      <Button data-testid="force-start-btn" disabled={busy} onClick={go}
      className="w-full h-10 rounded-sm bg-[#00E676] text-black font-semibold text-sm hover:bg-[#00C853] disabled:opacity-50">
      <Zap size={16} className="mr-2" />
      {busy ? "Запускаю…" : "Снять ВСЕ блокировки · Запустить торговлю"}
    </Button>
    {removed?.length > 0 && <p data-testid="force-start-removed" className="text-[11px] text-[#00E676]">Снято: {removed.join(", ")}</p>}
    </div>
  );
}

function TestTrade({ status }) {
  const [busy, setBusy] = useState(false);
  const real = status?.pocket?.account === "real";
  const go = async () => {
    if (real && !window.confirm("Подключён РЕАЛЬНЫЙ счёт. Поставить 100 реальными деньгами (EURUSD OTC ▲ 1 мин)?")) return;
    setBusy(true);
    await call(() => api.post("/pocket/test-trade"), "Тестовая ставка 100 размещена: EURUSD OTC ▲ 1 мин");
    setBusy(false);
  };
  return (
    <Button data-testid="test-trade-btn" disabled={busy} onClick={go} className={`h-8 rounded-sm border bg-transparent text-xs hover:bg-zinc-800 ${real ? "border-[#FF3B30] text-[#FF3B30]" : "border-zinc-800 text-zinc-200"}`}>
      {busy ? "размещаю…" : `Тестовая ставка 100 · EURUSD OTC ▲ 1 мин${real ? " (REAL)" : ""}`}
    </Button>
  );
}

export default function BotPanel({ status, settings, refresh }) {
  const [f, setF] = useState({});
  const loaded = useRef(false);
  useEffect(() => {
    if (settings && !loaded.current) { loaded.current = true; setF(settings); }
  }, [settings]);
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));
  const auto = !!status?.auto_trade;

  const toggle = async (v) => {
    await call(() => api.post("/bot/auto-trade", { enabled: v }), v ? "Автоторговля включена" : "Автоторговля выключена");
    refresh();
  };
  const save = async () => {
    const body = { strategy: f.strategy, priority: f.priority || "signal", signal_tz: f.signal_tz, auto_disable_manual: !!f.auto_disable_manual, morning_advice: f.morning_advice ?? true, notify_pocket: !!f.notify_pocket, notify_virtual: !!f.notify_virtual, daily_report: !!f.daily_report };
    NUM_FIELDS.forEach((k) => { if (f[k] !== "" && f[k] !== undefined) body[k] = Number(f[k]); });
    if (!f.auto_disable_manual) { delete body.auto_disable_wr; delete body.auto_disable_min; }
    const r = await call(() => api.put("/settings", body), "Настройки сохранены");
    if (r) setF(r);
    refresh();
  };

  return (
    <Panel testId="bot-panel" title="Управление ботом" icon={Bot}>
      <div className="flex flex-col gap-3">
        <div className={`flex items-center justify-between border p-2 ${auto ? "border-green-500/40 bg-green-500/5" : "border-zinc-800"}`}>
          <div>
            <div className="text-sm font-semibold">Автоторговля</div>
            <div className="text-[11px] text-zinc-400">Ставки в Pocket Option по сигналам</div>
          </div>
          <div className="flex items-center gap-3">
            <LossBlockButton block={status?.loss_block} refresh={refresh} />
            <Switch data-testid="auto-trade-switch" checked={auto} onCheckedChange={toggle} className="data-[state=checked]:bg-[#00E676]" />
          </div>
        </div>
        <LossBlockInfo block={status?.loss_block} channels={status?.trade_channels} refresh={refresh} />
        <ForceStart refresh={refresh} />
        <DailyReset status={status} refresh={refresh} />
        <RecoveryButton refresh={refresh} />
        <TestTrade status={status} />
        <PriorityBox f={f} set={set} />
        <Field label="Стратегия для Pocket Option">
          <Select value={f.strategy} onValueChange={(v) => set("strategy", v)}>
            <SelectTrigger data-testid="strategy-select" className="h-8 rounded-sm bg-zinc-950 border-zinc-800 text-sm"><SelectValue /></SelectTrigger>
            <SelectContent className="rounded-sm bg-zinc-950 border-zinc-800">
              {Object.entries(STRATEGY_LABELS).map(([k, v]) => (
                <SelectItem key={k} value={k} data-testid={`strategy-option-${k}`}>{v}</SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
        <div className="grid grid-cols-2 gap-2">
          <Num k="fixed_amount" label="Фикс. сумма $" f={f} set={set} />
          <Num k="percent" label="% от баланса" f={f} set={set} />
          <Num k="mg_base" label="Мартин: база $" f={f} set={set} />
          <Num k="mg_multiplier" label="Мартин: множ." f={f} set={set} />
          <Num k="mg_max_steps" label="Мартин: шагов" f={f} set={set} />
          <Num k="default_expiry" label="Экспирация по умолч., сек" f={f} set={set} />
          <Num k="max_trades_per_day" label="Лимит сделок/день" f={f} set={set} />
          <Num k="max_daily_loss" label="Лимит убытка/день $" f={f} set={set} />
          <Num k="virtual_payout" label="Выплата демо %" f={f} set={set} />
          <Num k="max_overlaps" label="Перекрытий подряд" f={f} set={set} />
          <Num k="max_loss_streak" label="Блок после N LOSS (0 — нет)" f={f} set={set} />
          <Num k="loss_block_hours" label="Время блокировки, ч" f={f} set={set} />
          <AutoDisable f={f} set={set} setF={setF} />
          <Field label="Часовой пояс сигналов">
            <Input data-testid="setting-signal_tz" className={inputCls} value={f.signal_tz || ""} onChange={(e) => set("signal_tz", e.target.value)} />
          </Field>
        </div>
        <div className="flex flex-col gap-1.5 border border-zinc-800 p-2">
          <div className="label-x">Уведомления в «Избранное» Telegram</div>
          {[["notify_pocket", "Итог каждой сделки Pocket Option"], ["notify_virtual", "Итог виртуальных сделок"], ["daily_report", "Ежедневный отчёт по каналам"]].map(([k, l]) => (
            <label key={k} className="flex items-center justify-between text-xs">
              <span>{l}</span>
              <Switch data-testid={`setting-${k}`} checked={!!f[k]} onCheckedChange={(v) => set(k, v)} className="scale-75 data-[state=checked]:bg-[#00E676]" />
            </label>
          ))}
        </div>
        <div className="grid grid-cols-2 gap-2 items-end">
          <label className="col-span-2 flex items-center justify-between text-xs"><span>Утренний совет ИИ (что вчера сработало и что поменять)</span>
            <Switch data-testid="setting-morning_advice" checked={f.morning_advice ?? true} onCheckedChange={(v) => set("morning_advice", v)} className="scale-75 data-[state=checked]:bg-[#00E676]" /></label>
          <Num k="advice_hour" label="Час совета ИИ (0–23)" f={f} set={set} />
          <Num k="charts_every_h" label="Графики в Telegram каждые N ч (0 — нет)" f={f} set={set} />
          <Button data-testid="charts-now-btn" onClick={() => call(() => api.post("/reports/charts-now"), "Графики отправлены в «Избранное»")} className="col-span-2 h-8 rounded-sm border border-zinc-800 bg-transparent text-zinc-200 hover:bg-zinc-800 text-xs">Графики в Telegram сейчас (панель + спецпроекты)</Button>
          <Num k="report_hour" label="Час отчёта (0–23)" f={f} set={set} />
          <Button data-testid="report-now-btn" onClick={() => call(() => api.post("/reports/send-now"), "Отчёт отправлен в «Избранное»")} className="h-8 rounded-sm border border-zinc-800 bg-transparent text-zinc-200 hover:bg-zinc-800 text-xs">Отчёт сейчас</Button>
        </div>
        <p className="text-[10px] text-zinc-500 -mt-1">Автовыключение: 0 — выключено. Канал перестаёт делать реальные ставки, вы получите уведомление.</p>
        <Button data-testid="save-settings-btn" onClick={save} className={btnPrimary}><Save size={13} className="mr-1" /> Сохранить</Button>
      </div>
    </Panel>
  );
}
