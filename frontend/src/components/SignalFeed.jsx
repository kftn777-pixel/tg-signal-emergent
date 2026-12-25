import { Link } from "react-router-dom";
import { VolNum } from "@/components/MarketVol";
import { useState } from "react";
import { Bell, Radio, Play } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { api, call, fmtTime } from "@/lib/api";
import { Panel, DirBadge, btnPrimary, CandleMark } from "@/components/kit";
import { SignalFix } from "@/components/ChannelAI";
import { PlanOverrideButtons } from "@/components/SessionControls";
import { LearnedPanel } from "@/components/Understanding";

const AUDIT_RU = { asset: "пара", direction: "направление", time: "время", expiry: "экспирация" };

const STATUS = {
  parsing: ["Распознаю", "text-zinc-300"],
  waiting: ["Ждёт вход", "text-[#F5A623]"],
  prepared: ["Подготовка", "text-sky-400"],
  executing: ["В работе", "text-[#F5A623]"],
  done: ["Готово", "text-[#00E676]"],
  ignored: ["Не сигнал", "text-zinc-500"],
  skipped: ["Пропущен", "text-[#FF9500]"],
  error: ["Ошибка", "text-[#FF3B30]"],
};

// Session messages that are not bets themselves but are not «not a signal» either
const ROLE = {
  first_entry: ["Вход трейдера", "text-[#00E676]"],
  first_plan: ["План входа", "text-sky-400"],
  confirm: ["Подтверждение", "text-zinc-300"],
  plan: ["План трейдера", "text-sky-400"],
  session: ["Сессия", "text-sky-300"],
};

function SignalRow({ s }) {
  const [label, cls] = (s.role && s.status !== "error" && ROLE[s.role]) || STATUS[s.status] || [s.status, "text-zinc-400"];
  const p = s.parsed || {};
  return (
    <div data-testid={`signal-row-${s.id}`} className="px-3 py-2 border-b border-zinc-800 fade-in hover:bg-zinc-900">
      <div className="flex items-center gap-2 flex-wrap">
        <span className="font-mono text-[11px] text-zinc-500 tabular-nums">{fmtTime(s.received_at)}</span>
        <span className="text-[11px] text-zinc-400 truncate max-w-[160px]">{s.channel}</span>
        {p.is_signal && (
          <>
            {p.overlap && <span data-testid={`signal-overlap-${s.id}`} className="text-[10px] font-mono font-semibold px-1.5 py-0.5 border border-amber-500/40 text-[#F5A623]">ПЕРЕКРЫТИЕ ×{p.overlap.multiplier}</span>}
            <span className="font-mono text-xs font-semibold">{p.po_asset}</span>
            {s.vol && <VolNum z={s.vol} testId={`signal-vol-${s.id}`} label="σ" />}
            <DirBadge dir={p.direction} />
            <span className="font-mono text-[11px] text-zinc-400">{p.expiry_seconds}с</span>
            {p.entry_time && <span className="font-mono text-[11px] text-zinc-400">вход {p.entry_time}</span>}
          </>
        )}
        {s.candle && <span className="ml-auto flex items-center gap-1 text-[10px] text-zinc-500">свеча <CandleMark c={s.candle} testId={`signal-candle-${s.id}`} /></span>}
        <span data-testid={`signal-status-${s.id}`} className={`${s.candle ? "" : "ml-auto"} text-[10px] uppercase tracking-wider font-semibold ${cls}`}>{label}</span>
      </div>
      <p data-no-i18n className="text-[11px] text-zinc-400 mt-1 whitespace-pre-line line-clamp-2">{s.text}</p>
      {s.channel_reversed && <p className="text-xs text-amber-400">Против сигнала · направление входа {s.entry_direction === "call" ? "↑ Вверх" : "↓ Вниз"}</p>}
      {s.note && <p className="text-[11px] text-zinc-500 mt-0.5 font-mono">{s.note}</p>}
      {s.lag_note && <p data-testid={`signal-lag-${s.id}`} className="text-[10px] text-zinc-600 mt-0.5 font-mono">{s.lag_note}</p>}
      {s.image_status && <details data-testid={`signal-image-${s.id}`} className="text-[11px] mt-1 text-zinc-400">
        <summary data-testid={`signal-image-toggle-${s.id}`} className="cursor-pointer">
          {s.image_status === "read"
            ? `Медиа прочитано (${s.image_kinds || s.image_count})`
            : `► ${s.image_error || "Ошибка чтения медиа"}`}
        </summary>
        <p data-testid={`signal-image-text-${s.id}`} className="whitespace-pre-wrap break-words">{s.image_excerpt || (s.image_status === "read" ? "Команды входа на медиа нет" : "")}</p>
      </details>}
      {s.voice_transcript && <details className="text-[11px] mt-1 text-zinc-400">
        <summary className="cursor-pointer">Голос распознан</summary>
        <p className="whitespace-pre-wrap break-words">{s.voice_transcript}</p>
      </details>}
      {s.audio_status === "error" && <p className="text-[11px] text-amber-500/80 mt-0.5">⚠ {s.audio_error}</p>}
      {s.image_note && <p className="text-[11px] text-amber-500/80 mt-0.5">⚠ {s.image_note}</p>}
      {s.audit && <details data-testid={`signal-audit-${s.id}`} className="text-[11px] mt-1 text-zinc-400">
        <summary className="cursor-pointer">Сверка источников{s.audit.key ? `: ${s.audit.key}` : ""}{s.audit.sources ? ` · ${s.audit.sources.join(", ")}` : ""}</summary>
        {s.audit.fields && <p className="font-mono">{Object.entries(AUDIT_RU).filter(([k]) => s.audit.fields[k]).map(([k, ru]) => `${ru}: ${s.audit.fields[k]}`).join(" · ")}</p>}
        {(s.audit.notes || []).map((n, i) => <p key={i} className="font-mono">• {n}</p>)}
      </details>}
      {s.status === "executing" && p.candle_entry && !p.resolved && <PlanOverrideButtons s={s} />}
      <SignalFix s={s} />
    </div>
  );
}

export default function SignalFeed({ signals, refresh, signalAlerts }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const send = async () => {
    setBusy(true);
    const r = await call(() => api.post("/signals/test", { text }));
    setBusy(false);
    if (r) setText("");
    refresh();
  };
  const alertLabel = signalAlerts?.permission === "granted"
    ? "ОПОВЕЩЕНИЯ ВКЛ"
    : signalAlerts?.permission === "denied"
      ? "ОПОВЕЩЕНИЯ ЗАПРЕЩЕНЫ"
      : "ВКЛ. ОПОВЕЩЕНИЯ";

  return (
    <Panel testId="signal-feed" title="Лента сигналов" icon={Radio} className="flex flex-col" right={<div className="flex items-center gap-3">
      <button
        type="button"
        data-testid="signal-alerts-button"
        onClick={signalAlerts?.enable}
        disabled={signalAlerts?.permission === "unsupported"}
        className="inline-flex items-center gap-1 text-[10px] font-mono text-emerald-400 hover:text-emerald-300 disabled:cursor-not-allowed disabled:text-zinc-600"
        title="Разрешить звуковые и desktop-оповещения"
      >
        <Bell size={12} /> {alertLabel}
      </button>
      <LearnedPanel testId="signal-feed-learned" />
      <Link to="/recon" data-testid="signal-feed-recon-link" className="text-[10px] font-mono text-violet-400 hover:text-violet-300">СВЕРКА И СТАТИСТИКА →</Link>
      <Link to="/history" data-testid="signal-feed-history-link" className="text-[10px] font-mono text-sky-400 hover:text-sky-300">ИСТОРИЯ СИГНАЛОВ →</Link>
    </div>}>
      <div className="flex gap-2 mb-3">
        <Textarea
          data-testid="test-signal-input"
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder={"Тестовый сигнал, например:\nEUR/USD OTC ⬆️ ВВЕРХ 1 мин"}
          className="rounded-sm bg-zinc-950 border-zinc-800 text-xs font-mono min-h-[60px]"
        />
        <Button data-testid="test-signal-btn" disabled={busy || !text.trim()} onClick={send} className={`${btnPrimary} h-auto`}>
          <Play size={13} className="mr-1" /> {busy ? "..." : "Тест"}
        </Button>
      </div>
      <div data-testid="signal-list" className="-mx-3 -mb-3 max-h-[420px] overflow-y-auto scroll-thin border-t border-zinc-800">
        {signals.length === 0 && <div className="p-6 text-center text-xs font-mono text-zinc-500">[ СИГНАЛОВ ПОКА НЕТ ]</div>}
        {signals.map((s) => <SignalRow key={s.id} s={s} />)}
      </div>
    </Panel>
  );
}
