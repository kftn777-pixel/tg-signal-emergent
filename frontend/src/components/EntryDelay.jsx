import { useEffect, useState } from "react";
import { Hourglass } from "lucide-react";
import { Switch } from "@/components/ui/switch";

const PRESETS = [5, 10, 15, 30, 60, 90, 120];
const fmt = (s) => `${s}с`;

export function EntryDelay({ c, onSave, testIdPrefix = "tg-channel" }) {
  const [v, setV] = useState(c.entry_delay_s || 15);
  useEffect(() => { setV(c.entry_delay_s || 15); }, [c.entry_delay_s]);
  const on = !!c.entry_delay;
  const auto = !!c.entry_delay_auto;
  const commit = (sec) => {
    const n = Math.max(1, Math.min(600, Math.round(Number(sec) || 0)));
    setV(n);
    if (n !== c.entry_delay_s) onSave({ entry_delay_s: n, entry_delay: on || undefined }, `Задержка входа: ${fmt(n)}`);
  };
  return (
    <span title="Задержка открытия сделки на Pocket Option от момента получения сигнала в Telegram. Некоторые каналы специально заранее учитывают задержку выставления сигналов — эта настройка её нивелирует. «Авто» — бот сам считает среднюю задержку по последним 3 сделкам канала (разница времени виртуального открытия и открытия на DEMO/REAL)."
      className={`flex items-center gap-1 text-[10px] ${on ? "text-[#F5A623]" : "text-zinc-400"}`}>
      <Hourglass size={11} />
      <Switch data-testid={`${testIdPrefix}-delay-on-${c.id}`} checked={on} className="scale-75 data-[state=checked]:bg-[#F5A623]"
        onCheckedChange={(x) => onSave({ entry_delay: x, entry_delay_s: Number(v) || 15 }, x ? `Задержка входа ${fmt(Number(v) || 15)} включена` : "Задержка входа выключена")} />
      <input data-testid={`${testIdPrefix}-delay-sec-${c.id}`} type="number" min={1} max={600} value={v} list="delay-presets"
        onChange={(e) => setV(e.target.value)} onBlur={(e) => commit(e.target.value)} onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
        className="w-10 h-5 bg-transparent border border-zinc-800 px-1 font-mono [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none text-[10px] text-zinc-200 focus:outline-none focus:border-zinc-500" />
      <span>с</span>
      <label title="Считать автоматически: средняя задержка по последним 3 сделкам канала (виртуальное открытие → открытие на DEMO/REAL)"
        className={`flex items-center gap-0.5 ${on ? "" : "opacity-50"}`}>
        <Switch data-testid={`${testIdPrefix}-delay-auto-${c.id}`} checked={auto} disabled={!on} className="scale-[0.6] data-[state=checked]:bg-[#00B8D4]"
          onCheckedChange={(x) => onSave({ entry_delay_auto: x }, x ? "Авто-расчёт задержки включён" : "Авто-расчёт задержки выключен")} />
        <span>авто</span>
      </label>
      <datalist id="delay-presets">{PRESETS.map((p) => <option key={p} value={p}>{fmt(p)}</option>)}</datalist>
    </span>
  );
}
