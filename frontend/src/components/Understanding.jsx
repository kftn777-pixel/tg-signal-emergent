import { useCallback, useEffect, useState } from "react";
import { Brain, Trash2, RotateCcw } from "lucide-react";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Checkbox } from "@/components/ui/checkbox";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import { api, call } from "@/lib/api";
import { btnGhost, btnDanger } from "@/components/kit";

const MARK_RU = { ok: "✅ отмечено: верно", wrong: "❌ отмечено: неверно" };

function FieldRow({ f, pick, setPick, sid }) {
  const ok = pick === undefined || pick === f.value;
  return (
    <div data-testid={`uf-field-${sid}-${f.field}`} className={`flex flex-col gap-1 px-2 py-1 ${f.uncertain ? "bg-amber-500/5 border-l-2 border-amber-500/60" : ""}`}>
      <div className="flex items-center gap-2 text-[11px]">
        <label className="flex items-center gap-1 min-w-[150px]">
          <Checkbox data-testid={`uf-ok-${sid}-${f.field}`} checked={ok} onCheckedChange={(v) => setPick(v ? f.value : (f.options[0]?.value ?? null))}
            className="rounded-none h-3.5 w-3.5" />
          <span className="text-zinc-400">{f.label}{f.uncertain ? " ?" : ""}</span>
        </label>
        <span className={`font-mono ${ok ? "text-zinc-100" : "text-zinc-500 line-through"}`}>{f.value_label}</span>
        {f.fired && <span className="text-[10px] font-mono text-violet-400" title="применено правило обучения">★ {f.fired.id}</span>}
      </div>
      {!ok && (
        <div className="flex flex-wrap gap-1 pl-5">
          {f.options.map((o) => (
            <button key={o.value} type="button" data-testid={`uf-opt-${sid}-${f.field}-${o.value}`} onClick={() => setPick(o.value)} title={o.note || ""}
              className={`text-[10px] font-mono px-1.5 h-6 border ${pick === o.value ? "border-white text-white bg-zinc-800" : "border-zinc-700 text-zinc-300 hover:border-zinc-500"}`}>
              {o.source === "learned" ? "★ " : ""}{o.label}{o.note ? ` · ${o.note}` : ""}
            </button>
          ))}
          {f.options.length === 0 && <span className="text-[10px] text-zinc-500">вариантов нет — опишите своими словами ниже</span>}
        </div>
      )}
    </div>
  );
}

export function UnderstandCard({ s, preCard, focused, onMarked, children }) {
  const [card, setCard] = useState(preCard || null);
  const [mark, setMark] = useState(s.understanding_mark || null);
  const [open, setOpen] = useState(false);
  const [picks, setPicks] = useState({});
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (preCard) setCard(preCard); }, [preCard]);
  useEffect(() => { setMark(s.understanding_mark || null); }, [s.understanding_mark]);
  const load = useCallback(async () => {
    if (card) return card;
    const r = await call(() => api.get(`/understanding/card/${s.id}`));
    if (r) { setCard(r.card); setMark(r.mark || mark); return r.card; }
    return null;
  }, [card, s.id, mark]);
  const save = useCallback(async (body) => {
    setBusy(true);
    const r = await call(() => api.post("/understanding/mark", { signal_id: s.id, ...body }), body.verdict === "ok" ? "Отмечено: верно" : "Исправление записано — бот учится");
    setBusy(false);
    if (r) { setMark(r.mark); setCard(r.card); setOpen(false); setPicks({}); onMarked?.(r.mark, mark); }
  }, [s.id, onMarked, mark]);
  const ok = () => save({ verdict: "ok" });
  const wrong = async () => { await load(); setOpen(true); };
  const submit = () => {
    const fields = {};
    (card?.fields || []).forEach((f) => { const v = picks[f.field]; fields[f.field] = v === undefined ? f.value : v; });
    const differs = (card?.fields || []).some((f) => fields[f.field] !== f.value);
    save({ fields, verdict: differs ? "wrong" : "ok" });
  };
  useEffect(() => {
    if (!focused) return undefined;
    const h = (e) => {
      if (e.target.closest?.("input, textarea, select")) return;
      if (e.key === "y" || e.key === "1") { e.preventDefault(); ok(); }
      if (e.key === "n" || e.key === "2") { e.preventDefault(); wrong(); }
      if (e.key === "Enter" && open) { e.preventDefault(); submit(); }
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  });
  if (!s.channel_id || (s.text || "").startsWith("[план")) return children || null;
  const lines = card?.lines || s.understanding?.lines || null;
  const kindLabel = card?.kind_label;
  return (
    <div data-testid={`uf-card-${s.id}`} className={`mt-1 border ${focused ? "border-sky-500/70" : "border-zinc-800"} bg-zinc-950/60`}>
      <div className="flex flex-wrap items-center gap-2 px-2 py-1 text-[10px] font-mono">
        <button type="button" data-testid={`uf-toggle-${s.id}`} onClick={async () => { if (!card) await load(); else setOpen((o) => !o); }}
          className="flex items-center gap-1 text-sky-300 hover:text-white">
          <Brain size={11} /> Что я понял{kindLabel ? `: ${kindLabel}` : lines ? "" : " (показать)"}
        </button>
        {card?.retro && <span className="text-zinc-600" title="карточка построена по сохранённым полям сигнала">ретро</span>}
        {(card?.fired || []).map((f) => <span key={f.id + f.field} className="text-violet-400">★ {f.id}</span>)}
        <span className="ml-auto flex items-center gap-1">
          {mark && <span data-testid={`uf-mark-${s.id}`} className={mark.verdict === "ok" ? "text-[#00E676]" : "text-[#FF3B30]"}>{MARK_RU[mark.verdict]}</span>}
          <button type="button" data-testid={`uf-yes-${s.id}`} disabled={busy} onClick={ok} title="верно (клавиша y)"
            className="px-1.5 h-5 border border-zinc-700 hover:border-[#00E676] text-[#00E676]">✅ верно</button>
          <button type="button" data-testid={`uf-no-${s.id}`} disabled={busy} onClick={wrong} title="неверно — выбрать поля (клавиша n)"
            className="px-1.5 h-5 border border-zinc-700 hover:border-[#FF3B30] text-[#FF3B30]">❌ неверно</button>
        </span>
      </div>
      {lines && (
        <div data-no-i18n className="px-2 pb-1 text-[11px] text-zinc-300 font-mono leading-snug">
          {lines.filter((l) => !l.startsWith("Бот:")).map((l, i) => <div key={i}>{l}</div>)}
        </div>
      )}
      {open && card && (
        <div data-testid={`uf-edit-${s.id}`} className="border-t border-zinc-800 py-1 flex flex-col gap-0.5">
          <div className="px-2 text-[10px] text-zinc-500">Снимите галочку там, где бот понял неверно, и выберите правильный вариант. Бот уже действует по своему пониманию — пометка учит его на будущее.</div>
          {card.fields.map((f) => <FieldRow key={f.field} f={f} sid={s.id} pick={picks[f.field]} setPick={(v) => setPicks((p) => ({ ...p, [f.field]: v }))} />)}
          <div className="flex items-center gap-1 px-2 pt-1">
            <Button data-testid={`uf-save-${s.id}`} disabled={busy} onClick={submit} className={`${btnGhost} h-7`}>{busy ? "..." : "Сохранить пометку"}</Button>
            <Button variant="ghost" onClick={() => setOpen(false)} className="h-7 px-2 text-[11px] text-zinc-500">Отмена</Button>
          </div>
          {children && <div className="px-2">{children}</div>}
        </div>
      )}
      {!open && children && <div className="px-2 pb-1">{children}</div>}
    </div>
  );
}

function RuleRow({ r, reload }) {
  const toggle = async (v) => { if (await call(() => api.put(`/understanding/rules/${r.id}`, { enabled: v }), v ? "Правило включено" : "Правило отключено")) reload(); };
  const del = async () => { if (window.confirm(`Удалить правило ${r.id}? Пометки останутся в истории, но перестанут голосовать за него.`) && await call(() => api.delete(`/understanding/rules/${r.id}`), "Правило удалено")) reload(); };
  return (
    <div data-testid={`uf-rule-${r.id}`} className="px-2 py-1.5 flex flex-col gap-0.5 text-[11px]">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-violet-300">{r.id}</span>
        <span className="text-zinc-400">{r.field_label}</span>
        <b className="text-zinc-100">→ {r.value_label}</b>
        {r.disputed && <span data-testid={`uf-rule-disputed-${r.id}`} className="text-[10px] px-1 border border-amber-500/50 text-amber-400">спорное</span>}
        {!r.applies && <span className="text-[10px] text-zinc-500">только учёт (не применяется к входам)</span>}
        <span className="ml-auto flex items-center gap-2">
          <Switch data-testid={`uf-rule-on-${r.id}`} checked={r.enabled !== false} onCheckedChange={toggle} />
          <button data-testid={`uf-rule-del-${r.id}`} onClick={del} className="text-zinc-500 hover:text-[#FF3B30]"><Trash2 size={12} /></button>
        </span>
      </div>
      <div data-no-i18n className="text-zinc-400">образец: «{r.sample}»</div>
      <div className="font-mono text-[10px] text-zinc-500">
        голоса: {r.votes_for} за / {r.votes_against} против · {Object.entries(r.votes_labels || {}).map(([k, n]) => `${k}: ${n}`).join(" · ")}
        {r.changes ? ` · парсер читал: ${r.base_label || "—"}` : " · подтверждает чтение парсера"} · сработало {r.fired_count || 0} раз
      </div>
    </div>
  );
}

export function LearnedPanel({ channelId = "", testId = "uf-learned-btn" }) {
  const [d, setD] = useState(null);
  const [onlyChanges, setOnlyChanges] = useState(true);
  const load = async () => { const r = await call(() => api.get(`/understanding/rules${channelId ? `?channel_id=${encodeURIComponent(channelId)}` : ""}`)); if (r) setD(r); };
  const setSt = async (k, v) => { const r = await call(() => api.put("/understanding/settings", { [k]: v }), "Сохранено"); if (r) setD((x) => ({ ...x, settings: r })); };
  const reset = async () => {
    if (!window.confirm(channelId ? "Сбросить всё, чему бот научился по этому каналу?" : "Сбросить всё обучение по всем каналам?")) return;
    if (await call(() => api.post("/understanding/reset", { channel_id: channelId }), "Обучение сброшено")) load();
  };
  const rules = (d?.rules || []).filter((r) => !onlyChanges || r.changes || r.disputed);
  return (
    <>
      <button type="button" data-testid={testId} onClick={load} className="inline-flex items-center gap-1 text-[10px] font-mono text-violet-400 hover:text-violet-300">
        <Brain size={12} /> ЧЕМУ НАУЧИЛСЯ
      </button>
      <Dialog open={!!d} onOpenChange={(o) => !o && setD(null)}>
        <DialogContent data-testid="uf-learned-dialog" className="rounded-sm bg-zinc-950 border-zinc-800 max-w-2xl w-[95vw] max-h-[90vh] overflow-y-auto grid-cols-1 [&>*]:min-w-0">
          <DialogHeader><DialogTitle>Чему научился бот по вашим пометкам</DialogTitle></DialogHeader>
          {d && (
            <div className="flex flex-col gap-3 text-xs">
              <p className="text-[11px] text-zinc-400">Каждая пометка ✅/❌ — голос за то, как понимать формулировку трейдера. Похожие по смыслу формулировки (другое время, «заходит/зайдёт», «купим/будем покупать») — одна группа; побеждает версия большинства, при равенстве — ваша последняя пометка (правило «спорное»). Правила меняют только понимание текста — ставки, счета, лимиты и включение торговли не трогают; каждое срабатывание записано в примечании сигнала.</p>
              <div className="flex flex-wrap gap-4 text-[11px]">
                <label className="flex items-center gap-2"><Switch data-testid="uf-kill-switch" checked={d.settings.learned_rules_on} onCheckedChange={(v) => setSt("learned_rules_on", v)} /> Применять выученные правила</label>
                <label className="flex items-center gap-2"><Switch data-testid="uf-tg-switch" checked={d.settings.understanding_tg_on} onCheckedChange={(v) => setSt("understanding_tg_on", v)} /> Карточки «Что я понял» в Telegram</label>
                <label className="flex items-center gap-2"><Checkbox checked={onlyChanges} onCheckedChange={(v) => setOnlyChanges(!!v)} className="rounded-none h-3.5 w-3.5" /> только меняющие понимание</label>
              </div>
              <div data-testid="uf-rules" className="border border-zinc-800 divide-y divide-zinc-800 max-h-[55vh] overflow-y-auto">
                {rules.length === 0 && <div className="p-2 text-zinc-500 font-mono">[ ПРАВИЛ ПОКА НЕТ — отметьте ✅/❌ карточки в ленте или истории сигналов ]</div>}
                {rules.map((r) => <RuleRow key={r.id} r={r} reload={load} />)}
              </div>
              <Button data-testid="uf-reset" onClick={reset} className={`${btnDanger} self-start`}><RotateCcw size={12} className="mr-1" />Сбросить обучение{channelId ? " канала" : ""}</Button>
            </div>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}
