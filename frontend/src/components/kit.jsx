import { RefreshCw } from "lucide-react";

export function StatusDot({ state, testId }) {
  const color = state === "on" ? "bg-[#00E676]" : state === "wait" ? "bg-[#F5A623]" : "bg-[#FF3B30]";
  return <span data-testid={testId} className={`inline-block w-1.5 h-1.5 rounded-full ${color} dot-pulse`} />;
}

export function Panel({ title, icon: Icon, right, children, testId, className = "" }) {
  return (
    <section data-testid={testId} className={`panel fade-in ${className}`}>
      <header className="flex items-center justify-between px-3 py-2 border-b border-zinc-800">
        <div className="flex items-center gap-2">
          {Icon && <Icon size={14} strokeWidth={1.5} className="text-zinc-400" />}
          <h2 className="label-x !text-zinc-200">{title}</h2>
        </div>
        {right}
      </header>
      <div className="p-3">{children}</div>
    </section>
  );
}

export function Field({ label, children }) {
  return (
    <label className="flex flex-col gap-1">
      <span className="label-x">{label}</span>
      {children}
    </label>
  );
}

export function DirBadge({ dir, testId }) {
  if (!dir) return null;
  const call = dir === "call";
  return (
    <span
      data-testid={testId}
      className={`text-[10px] uppercase px-1.5 py-0.5 border font-mono font-semibold ${
        call ? "bg-green-500/10 text-[#00E676] border-green-500/20" : "bg-red-500/10 text-[#FF3B30] border-red-500/20"
      }`}
    >
      {call ? "▲ CALL" : "▼ PUT"}
    </span>
  );
}

export function ResultBadge({ result, status }) {
  if (status === "reconciling") return <span className="text-[10px] font-mono text-amber-300 border border-amber-500/30 px-1.5 py-0.5">СВЕРКА</span>;
  const map = {
    win: ["WIN", "text-[#00E676] border-green-500/30"],
    loss: ["LOSS", "text-[#FF3B30] border-red-500/30"],
    draw: ["DRAW", "text-[#F5A623] border-amber-500/30"],
  };
  if (status === "open") return <span className="text-[10px] font-mono text-zinc-300 border border-zinc-700 px-1.5 py-0.5 dot-pulse">OPEN</span>;
  if (status === "error") return <span className="text-[10px] font-mono text-[#FF9500] border border-orange-500/30 px-1.5 py-0.5">ERR</span>;
  const [t, c] = map[result] || ["—", "text-zinc-500 border-zinc-800"];
  return <span className={`text-[10px] font-mono border px-1.5 py-0.5 ${c}`}>{t}</span>;
}

export const inputCls = "bg-zinc-950 border-zinc-800 rounded-sm h-8 text-sm font-mono focus-visible:ring-1 focus-visible:ring-zinc-500";
export const btnPrimary = "h-8 rounded-sm bg-white text-black hover:bg-zinc-200 text-xs font-semibold";
export const btnGhost = "h-8 rounded-sm border border-zinc-800 bg-transparent text-zinc-200 hover:bg-zinc-800 text-xs";
export const btnDanger = "h-8 rounded-sm border border-red-500/50 bg-transparent text-[#FF3B30] hover:bg-red-500/10 text-xs";

const CANDLE_RU = { win: "плюс", loss: "минус", draw: "ничья" };

// Единая ИИ-подсказка по временным настройкам: rec — объект {label, reason, seconds, hours, apply}
export function AiHint({ rec, onApply, applyLabel = "Применить рекомендацию ИИ", testId = "ai-hint", chips }) {
  if (!rec) return null;
  return (
    <div data-testid={testId} className="border border-amber-500/30 bg-amber-500/5 p-2 text-[11px] text-amber-200 col-span-2">
      <div className="flex items-start gap-1">
        <RefreshCw size={11} className="mt-0.5 shrink-0" />
        <span>{rec.label}</span>
      </div>
      {rec.reason && <div className="text-zinc-400 mt-1">{rec.reason}</div>}
      {chips?.length > 0 && (
        <div className="flex flex-wrap gap-1 mt-1.5">
          {chips.map((chip) => (
            <button key={chip.label} type="button" onClick={chip.onClick} title="Подставить в поле выше"
              className={`border px-1.5 h-5 text-[11px] font-mono transition-colors ${chip.active ? "border-amber-300 bg-amber-400/25 text-white" : "border-amber-400/50 bg-amber-400/10 text-amber-200 hover:bg-amber-400/20"}`}>{chip.label}</button>
          ))}
        </div>
      )}
      {onApply && rec.apply !== undefined && (
        <button type="button" data-testid={`${testId}-apply`} onClick={() => onApply(rec.apply)} className="mt-2 border border-amber-400/60 bg-amber-400/10 px-2 h-6 text-[11px] text-amber-300 hover:bg-amber-400/20">{applyLabel}</button>
      )}
    </div>
  );
}

export function CandleMark({ c, testId }) {
  if (!c) return null;
  if (!c.res) return <span data-testid={testId} title={c.why || "свечи нет"} className="text-[10px] font-mono text-zinc-600">·?</span>;
  const ok = c.agree;
  const t = `Свеча Pocket Option: ${CANDLE_RU[c.res]}${c.open != null ? ` (${c.open} → ${c.close})` : ""} — ${ok ? "подтверждает итог" : "расходится с итогом"}${c.exact === false ? "; вход внутри минуты — сверка приблизительная" : ""}`;
  return <span data-testid={testId} title={t} className={`text-[11px] font-mono font-bold ${ok ? "text-[#00E676]" : "text-[#FF3B30]"}`}>{c.exact === false ? "≈" : ""}{ok ? "✓" : "✗"}</span>;
}
