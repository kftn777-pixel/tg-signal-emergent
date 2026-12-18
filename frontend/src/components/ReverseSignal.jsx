import { Switch } from "@/components/ui/switch";

export function ReverseSignal({ c, onSave }) {
  const on = c.reverse_signal === true;
  return (
    <label className={`inline-flex items-center gap-2 text-xs ${on ? "text-amber-400" : "text-zinc-300"}`}
      title="Вверх → вниз, вниз → вверх. Для виртуальных сделок и разрешённых ордеров Pocket Option. Повторного разворота по волатильности нет.">
      <Switch data-testid={`reverse-signal-${c.id}`} checked={on}
        onCheckedChange={(v) => onSave({ reverse_signal: v }, v ? "Включена торговля против сигнала" : "Разворот канала выключен")} />
      Торговать против сигнала
    </label>
  );
}
