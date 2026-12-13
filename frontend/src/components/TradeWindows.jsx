import { Switch } from "@/components/ui/switch";
import { Input } from "@/components/ui/input";
import { AiHint, inputCls } from "@/components/kit";

const SLOTS = 5;
const TIME_RE = /^([01]\d|2[0-3]):[0-5]\d$/;

export const cleanWindows = (list) => (list || []).filter((w) => TIME_RE.test(w?.start || "") && TIME_RE.test(w?.end || "")).slice(0, SLOTS);

const sign = (v) => `${v > 0 ? "+" : ""}${v}$`;

export default function TradeWindows({ f, set, rec }) {
  const list = Array.from({ length: SLOTS }, (_, i) => f.trade_windows?.[i] || { start: "", end: "" });
  const best = rec?.best_windows || [];
  const edit = (i, k, v) => set("trade_windows", list.map((w, j) => (j === i ? { ...w, [k]: v } : w)));
  const clear = (i) => set("trade_windows", list.map((w, j) => (j === i ? { start: "", end: "" } : w)));
  const same = best.length > 0 && JSON.stringify(cleanWindows(f.trade_windows).map((w) => [w.start, w.end])) === JSON.stringify(best.map((w) => [w.start, w.end]));
  const src = rec?.windows_source === "real" ? "реальной торговли" : "DEMO-торговли";
  const hint = best.length ? {
    label: `ИИ советует торговать в интервалы: ${best.map((w) => `${w.start}–${w.end}`).join(", ")} — максимальная прибыль по истории ${src} за 30 дней`,
    reason: best.map((w) => `${w.start}–${w.end}: ${sign(w.profit)}, WR ${w.wr}% (${w.trades} сд.)`).join(" · "),
    apply: same ? undefined : best.map(({ start, end }) => ({ start, end })),
  } : null;

  return (
    <div data-testid="trade-windows" className="flex flex-col gap-2 border border-zinc-800 p-2">
      <div className="flex items-center justify-between">
        <div>
          <div className="text-sm font-semibold">Интервалы торговли</div>
          <div className="text-[11px] text-zinc-400">До 5 интервалов (часовой пояс сигналов). Вне них реальные ставки не делаются</div>
        </div>
        <Switch data-testid="trade-windows-switch" checked={!!f.trade_windows_on} onCheckedChange={(v) => set("trade_windows_on", v)} className="scale-75 data-[state=checked]:bg-[#00E676]" />
      </div>
      <div className={`flex flex-col gap-1.5 transition-opacity ${f.trade_windows_on ? "" : "opacity-50"}`}>
        {list.map((w, i) => (
          <div key={i} className="flex items-center gap-1.5 text-xs">
            <span className="w-4 text-zinc-500">{i + 1}</span>
            <Input type="time" data-testid={`trade-window-${i}-start`} className={inputCls} value={w.start} onChange={(e) => edit(i, "start", e.target.value)} />
            <span className="text-zinc-500">–</span>
            <Input type="time" data-testid={`trade-window-${i}-end`} className={inputCls} value={w.end} onChange={(e) => edit(i, "end", e.target.value)} />
            <button type="button" onClick={() => clear(i)} disabled={!w.start && !w.end} className="h-8 px-2 text-zinc-500 hover:text-zinc-200 disabled:opacity-30">×</button>
          </div>
        ))}
      </div>
      {hint
        ? <AiHint testId="ai-windows-hint" rec={hint} applyLabel="Заполнить рекомендациями ИИ" onApply={(v) => { set("trade_windows", v); set("trade_windows_on", true); }} />
        : <p className="text-[10px] text-zinc-500">Рекомендация ИИ появится, когда в истории наберётся достаточно прибыльных сделок.</p>}
    </div>
  );
}
