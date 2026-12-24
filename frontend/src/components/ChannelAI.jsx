import { useState } from "react";
import { Brain, Trash2 } from "lucide-react";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Button } from "@/components/ui/button";
import { api, call } from "@/lib/api";
import { inputCls, btnGhost, btnPrimary } from "@/components/kit";
import { UnderstandCard } from "@/components/Understanding";

export const fmtParsed = (p) => {
  if (!p) return "—";
  if (p.error) return `ошибка: ${p.error}`;
  if (p.is_overlap) return `перекрытие${p.multiplier ? ` x${p.multiplier}` : ""}${p.expiry_seconds ? ` · ${p.expiry_seconds}с` : ""}`;
  if (p.report) return `отчёт: ${p.report.result}`;
  if (p.session) return `сессия: ${p.session.type}`;
  if (!p.is_signal) return "не сигнал";
  return `${p.asset}${p.otc ? " OTC" : ""} ${p.direction === "call" ? "▲ вверх" : "▼ вниз"}${p.expiry_seconds ? ` · ${p.expiry_seconds}с` : ""}${p.entry_time ? ` · вход ${p.entry_time}` : ""}`;
};

function Msg({ m, cid, reload }) {
  const [wrong, setWrong] = useState(!!m.fix);
  const [txt, setTxt] = useState(m.fix || "");
  const save = async () => { if (await call(() => api.post(`/chmodel/${cid}/fix`, { signal_id: m.id, comment: txt }), "Исправление запомнено")) reload(); };
  return (
    <div data-testid={`chm-msg-${m.id}`} className="px-2 py-1.5 flex flex-col gap-1">
      <div className="text-[11px] text-zinc-300 whitespace-pre-wrap [overflow-wrap:anywhere] line-clamp-4">{m.text}</div>
      <div className="flex flex-wrap items-center gap-x-3 text-[10px] font-mono">
        <span className="text-zinc-500">{(m.received_at || "").slice(5, 16).replace("T", " ")}</span>
        <span className="text-zinc-400">было: {fmtParsed(m.parsed)}</span>
        {m.ai_check && <span className="text-sky-400" data-testid={`chm-ai-${m.id}`}>ИИ сейчас: {fmtParsed(m.ai_check)}</span>}
        <label className="flex items-center gap-1 text-[#FF3B30] ml-auto">
          <Checkbox data-testid={`chm-wrong-${m.id}`} checked={wrong} onCheckedChange={(v) => setWrong(!!v)} className="rounded-none h-3.5 w-3.5" /> ✗ неверно
        </label>
      </div>
      {wrong && (
        <div className="flex gap-1">
          <Input data-testid={`chm-comment-${m.id}`} className={`${inputCls} h-7 text-[11px]`} value={txt} onChange={(e) => setTxt(e.target.value)} placeholder="как правильно: «EURUSD OTC вниз 1 мин» или «это отчёт, не сигнал»" />
          <Button data-testid={`chm-save-${m.id}`} disabled={txt.trim().length < 2} onClick={save} className={`${btnGhost} h-7`}>Запомнить</Button>
        </div>
      )}
    </div>
  );
}

function Rules({ cid, d, reload }) {
  const [v, setV] = useState(d.rules || "");
  const save = async () => { if (await call(() => api.put(`/chmodel/${cid}/rules`, { rules: v }), "Правила канала сохранены — бот слушается их")) reload(); };
  return (
    <div className="flex flex-col gap-1">
      <div className="label-x">Правила канала (главное — бот слушается их в первую очередь)</div>
      <Textarea data-testid="chm-rules" value={v} onChange={(e) => setV(e.target.value)} rows={5} className="rounded-sm bg-zinc-900 border-zinc-800 text-[11px] w-full break-words" placeholder="Простыми словами, например:&#10;— сигнал — это только карточка с парой и временем, остальное игнорируй&#10;— «зайдёт/не зайдёт» — вход на следующей свече в указанных направлениях&#10;— слово «перекрытие» здесь означает повтор ставки x2" />
      <Button data-testid="chm-rules-save" disabled={v === (d.rules || "")} onClick={save} className={`${btnGhost} h-7 self-end`}>Сохранить правила</Button>
    </div>
  );
}

function Style({ cid, d, reload }) {
  const [v, setV] = useState(d.style || "");
  const save = async () => { if (await call(() => api.put(`/chmodel/${cid}/style`, { style: v }), "Памятка сохранена")) reload(); };
  return (
    <div className="flex flex-col gap-1">
      <div className="label-x">Памятка канала (что ИИ выучил — можно поправить)</div>
      <Textarea data-testid="chm-style" value={v} onChange={(e) => setV(e.target.value)} rows={5} className="rounded-sm bg-zinc-900 border-zinc-800 text-[11px] font-mono w-full break-words" placeholder="Пока пусто — нажмите «Распознать и запомнить»" />
      <Button data-testid="chm-style-save" onClick={save} className={`${btnGhost} h-7 self-end`}>Сохранить памятку</Button>
    </div>
  );
}

function Fixes({ cid, d, reload }) {
  const del = async (id) => { await call(() => api.delete(`/chmodel/${cid}/fix/${id}`)); reload(); };
  if (!d.examples.length) return null;
  return (
    <div className="flex flex-col gap-1">
      <div className="label-x">Ваши исправления ({d.examples.length})</div>
      <div data-testid="chm-fixes" className="max-h-32 overflow-y-auto scroll-thin border border-zinc-800 divide-y divide-zinc-800">
        {d.examples.map((e) => (
          <div key={e.id} data-testid={`chm-fix-${e.id}`} className="flex items-center gap-2 px-2 py-1 text-[11px]">
            <span className="flex-1 truncate text-zinc-400">«{e.text.slice(0, 60)}» → <b className="text-zinc-100">{e.comment}</b></span>
            <button data-testid={`chm-fix-del-${e.id}`} onClick={() => del(e.id)} className="text-zinc-500 hover:text-[#FF3B30]"><Trash2 size={12} /></button>
          </div>
        ))}
      </div>
    </div>
  );
}

// «ИИ понял неверно? Исправить» под каждым сигналом: карточка «Что я понял» с ✅/❌ и выбором вариантов по полям + исправление своими словами
export function SignalFix({ s, onSaved, card, focused, onMarked }) {
  const [open, setOpen] = useState(false);
  const [txt, setTxt] = useState(s.fix || "");
  const [saved, setSaved] = useState(null);
  const [busy, setBusy] = useState(false);
  if (!s.channel_id) return null;
  const save = async () => {
    setBusy(true);
    const r = await call(() => api.post(`/chmodel/${encodeURIComponent(s.channel_id)}/fix`, { signal_id: s.id, comment: txt }), "Исправление запомнено — ИИ будет так понимать этот канал");
    setBusy(false);
    if (r) { setSaved(r.recheck); setOpen(false); onSaved?.(); }
  };
  return (
    <UnderstandCard s={s} preCard={card} focused={focused} onMarked={onMarked}>
    <div data-testid={`signal-fix-${s.id}`} className="mt-1 flex flex-col gap-1">
      {(s.fix || saved) && (
        <p className="text-[10px] font-mono text-sky-400" data-testid={`signal-fix-info-${s.id}`}>
          {s.fix ? `Исправлено: «${s.fix}»` : "ИИ исправлен"}{saved ? ` · теперь понимает: ${fmtParsed(saved)}` : ""}
        </p>
      )}
      {!open && (
        <button type="button" data-testid={`signal-fix-btn-${s.id}`} onClick={() => setOpen(true)}
          className="self-start text-[10px] font-mono text-zinc-500 hover:text-white border border-zinc-800 px-1.5 h-5 flex items-center gap-1">
          ✎ ИИ понял неверно? Исправить своими словами
        </button>
      )}
      {open && (
        <div className="flex gap-1">
          <Input data-testid={`signal-fix-input-${s.id}`} className={`${inputCls} h-7 text-[11px]`} value={txt} onChange={(e) => setTxt(e.target.value)} autoFocus
            placeholder="как правильно: «EURUSD OTC вниз 1 мин» или «это отчёт, не сигнал»" />
          <Button data-testid={`signal-fix-save-${s.id}`} disabled={busy || txt.trim().length < 2} onClick={save} className={`${btnGhost} h-7`}>{busy ? "..." : "Запомнить"}</Button>
          <Button variant="ghost" onClick={() => setOpen(false)} className="h-7 px-2 text-[11px] text-zinc-500">Отмена</Button>
        </div>
      )}
    </div>
    </UnderstandCard>
  );
}

export function ChannelAI({ c }) {
  const [d, setD] = useState(null);
  const [busy, setBusy] = useState(false);
  const cid = encodeURIComponent(c.id);
  const load = async () => { const r = await call(() => api.get(`/chmodel/${cid}`)); if (r) setD(r); };
  const learn = async () => { setBusy(true); const r = await call(() => api.post(`/chmodel/${cid}/learn`), "Канал изучен, сообщения перераспознаны"); setBusy(false); if (r) setD(r); };
  return (
    <>
      <button data-testid={`tg-channel-ai-${c.id}`} onClick={load} title="ИИ-модель канала: обучение и исправления" className="text-zinc-400 hover:text-white text-[10px] border border-zinc-800 px-1 h-6 flex items-center gap-0.5"><Brain size={11} /> ИИ</button>
      <Dialog open={!!d} onOpenChange={(o) => !o && setD(null)}>
        <DialogContent className="rounded-sm bg-zinc-950 border-zinc-800 max-w-2xl w-[95vw] max-h-[90vh] overflow-y-auto overflow-x-hidden grid-cols-1 [&>*]:min-w-0" data-testid="chm-dialog">
          <DialogHeader><DialogTitle>ИИ-модель канала · {c.title}</DialogTitle></DialogHeader>
          {d && (
            <div className="flex flex-col gap-3 text-xs min-w-0">
              <p className="text-[11px] text-zinc-400">У канала своя память ИИ: правила канала + памятка о стиле + ваши исправления. Правила вы пишете сами простыми словами — бот исполняет их буквально. Отметьте ✗ там, где ИИ ошибся, и напишите, как правильно.{d.learned_at ? ` Изучен: ${d.learned_at.slice(0, 16).replace("T", " ")}.` : ""}</p>
              <Button data-testid="chm-learn-btn" disabled={busy} onClick={learn} className={`${btnPrimary} h-auto min-h-8 whitespace-normal`}>{busy ? "ИИ изучает канал..." : "Распознать и запомнить (изучить стиль + перераспознать последние 30)"}</Button>
              <Rules key={`r-${d.rules}`} cid={cid} d={d} reload={load} />
              <Style key={d.style} cid={cid} d={d} reload={load} />
              <Fixes cid={cid} d={d} reload={load} />
              <div className="label-x">Последние сообщения ({d.messages.length})</div>
              <div data-testid="chm-messages" className="border border-zinc-800 divide-y divide-zinc-800">
                {d.messages.length === 0 && <div className="p-2 text-zinc-500 font-mono">[ СООБЩЕНИЙ ПОКА НЕТ ]</div>}
                {d.messages.map((m) => <Msg key={`${m.id}-${m.fix || ""}-${m.ai_check?.at || ""}`} m={m} cid={cid} reload={load} />)}
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}
