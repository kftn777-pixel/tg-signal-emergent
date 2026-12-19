import { useEffect, useState } from "react";
import { Hourglass } from "lucide-react";
import { Switch } from "@/components/ui/switch";

const PRESETS = [-120, -60, -30, -15, -5, 0, 5, 10, 15, 30, 60, 120];
const fmt = (s) => `${s}с`;

export function EntryDelay({ c, onSave, testIdPrefix = "tg-channel" }) {
  const [v, setV] = useState(c.entry_delay_s ?? 0);
  useEffect(() => { setV(c.entry_delay_s ?? 0); }, [c.entry_delay_s]);
  const on = !!c.entry_delay;
  const auto = !!c.entry_delay_auto;
  const commit = (sec) => {
    const n = Math.max(-300, Math.min(300, Math.round(Number(sec) || 0)));
    setV(n);
    if (n !== c.entry_delay_s) onSave({ entry_delay_s: n }, `Коррекция точки виртуального входа: ${fmt(n)}`);
  };
  return (
    <span title="Коррекция точки виртуального входа: минус — раньше по исторической цене Pocket Option REAL, плюс — позже. На реальные ставки PO минус не влияет (раньше сигнала не ставим), плюс задерживает. Авто подбирает коррекцию по последним сделкам DEMO канала; без данных используется число в поле."
      aria-label="Коррекция точки виртуального входа" className={`flex items-center gap-1 text-[10px] ${on ? "text-[#F5A623]" : "text-zinc-400"}`}>
      <Hourglass size={11} />
      <span>Коррекция точки виртуального входа</span>
      <Switch data-testid={`${testIdPrefix}-delay-on-${c.id}`} checked={on} className="scale-75 data-[state=checked]:bg-[#F5A623]"
        onCheckedChange={(x) => onSave({ entry_delay: x, entry_delay_s: Number(v) || 0 }, x ? `Коррекция точки виртуального входа включена` : "Коррекция точки виртуального входа выключена")} />
      <input data-testid={`${testIdPrefix}-delay-sec-${c.id}`} type="number" min={-300} max={300} value={v} list="delay-presets" disabled={auto} placeholder={auto ? "авто" : ""}
        onChange={(e) => setV(e.target.value)} onBlur={(e) => commit(e.target.value)} onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
        className="w-10 h-5 bg-transparent border border-zinc-800 px-1 font-mono [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none text-[10px] text-zinc-200 focus:outline-none focus:border-zinc-500" />
      <span>с</span>
      <label title="Считать автоматически: разница времени начала виртуальной сделки и входа на DEMO по последним 3 сделкам канала; без данных остаётся заданное число"
        className={`flex items-center gap-0.5 ${on ? "" : "opacity-50"}`}>
        <Switch data-testid={`${testIdPrefix}-delay-auto-${c.id}`} checked={auto} disabled={!on} className="scale-[0.6] data-[state=checked]:bg-[#00B8D4]"
          onCheckedChange={(x) => onSave({ entry_delay_auto: x }, x ? "Авто-коррекция включена" : "Авто-коррекция выключена")} />
        <span>авто</span>
      </label>
      <datalist id="delay-presets">{PRESETS.map((p) => <option key={p} value={p}>{fmt(p)}</option>)}</datalist>
    </span>
  );
}
