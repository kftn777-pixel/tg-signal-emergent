import { useState } from "react";
import { TrendingUp } from "lucide-react";
import { Switch } from "@/components/ui/switch";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";

const num = (v, lo, hi, d) => {
  const n = Number(v);
  return Number.isFinite(n) ? Math.min(hi, Math.max(lo, n)) : d;
};
const inp = "w-full h-8 bg-zinc-950 border border-zinc-800 px-2 font-mono text-xs text-zinc-100 focus:outline-none focus:border-[#00B8D4]";

export function ChannelMartingale({ c, onSave }) {
  const [open, setOpen] = useState(false);
  const [f, setF] = useState({});
  const on = !!c.mg_own;
  const show = () => { setF({ on, pct: c.mg_pct ?? 1, mult: c.mg_mult ?? 2.2, steps: c.mg_steps ?? 3 }); setOpen(true); };
  const set = (k) => (e) => setF((x) => ({ ...x, [k]: e.target.value }));
  const pct = num(f.pct, 0.1, 100, 1), mult = num(f.mult, 1, 10, 2.2), steps = Math.round(num(f.steps, 0, 15, 3));
  const ladder = Array.from({ length: steps + 1 }, (_, i) => +(pct * mult ** i).toFixed(2));
  const apply = () => {
    onSave({ mg_own: !!f.on, mg_pct: pct, mg_mult: mult, mg_steps: steps },
      f.on ? `Мартингейл канала: ${pct}% ×${mult}, ступеней ${steps}` : "Мартингейл канала выключен — общие настройки бота");
    setOpen(false);
  };
  return (
    <>
      <button type="button" data-testid={`ch-mg-btn-${c.id}`} onClick={show}
        title={on ? `Своя ставка канала: ${c.mg_pct}% баланса + мартингейл ×${c.mg_mult}, ступеней ${c.mg_steps}` : "Своя ставка канала (% + мартингейл) — сейчас общие настройки бота"}
        className={`flex items-center gap-0.5 text-[10px] transition-colors ${on ? "text-[#00E676]" : "text-zinc-500 hover:text-zinc-200"}`}>
        <TrendingUp size={12} />{on && <span className="font-mono">{c.mg_pct}%×{c.mg_mult}/{c.mg_steps}</span>}
      </button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="bg-zinc-900 border-zinc-800 text-zinc-100 max-w-sm">
          <DialogHeader><DialogTitle className="text-sm">Ставка канала: % + мартингейл</DialogTitle></DialogHeader>
          <div className="text-[11px] text-zinc-400 truncate">{c.title}</div>
          <label className="flex items-center justify-between text-xs">Своя ставка для этого канала
            <Switch data-testid={`ch-mg-on-${c.id}`} checked={!!f.on} onCheckedChange={(v) => setF((x) => ({ ...x, on: v }))} className="data-[state=checked]:bg-[#00E676]" />
          </label>
          <div className={`grid grid-cols-3 gap-2 ${f.on ? "" : "opacity-50 pointer-events-none"}`}>
            <label className="text-[10px] text-zinc-400 space-y-1"><span>% от баланса</span>
              <input data-testid={`ch-mg-pct-${c.id}`} type="number" step="0.1" min={0.1} max={100} value={f.pct ?? ""} onChange={set("pct")} className={inp} /></label>
            <label className="text-[10px] text-zinc-400 space-y-1"><span>Множитель</span>
              <input data-testid={`ch-mg-mult-${c.id}`} type="number" step="0.1" min={1} max={10} value={f.mult ?? ""} onChange={set("mult")} className={inp} /></label>
            <label className="text-[10px] text-zinc-400 space-y-1"><span>Ступеней</span>
              <input data-testid={`ch-mg-steps-${c.id}`} type="number" step="1" min={0} max={15} value={f.steps ?? ""} onChange={set("steps")} className={inp} /></label>
          </div>
          {f.on && (
            <div className="text-[11px] text-zinc-400 leading-relaxed">
              Ставки по ступеням (% баланса): <span className="font-mono text-zinc-200">{ladder.join(" → ")}</span>
              <div className="mt-1">После выигрыша — снова первая ступень. После проигрыша на последней ступени — сброс к первой. Множитель канала и перекрытия трейдера применяются как раньше.</div>
            </div>
          )}
          <div className="flex justify-end gap-2 pt-1">
            <button type="button" onClick={() => setOpen(false)} className="h-8 px-3 text-xs text-zinc-400 hover:text-zinc-100">Отмена</button>
            <button type="button" data-testid={`ch-mg-save-${c.id}`} onClick={apply} className="h-8 px-3 text-xs bg-[#00B8D4] text-black font-semibold hover:bg-[#33C9E0]">Сохранить</button>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
