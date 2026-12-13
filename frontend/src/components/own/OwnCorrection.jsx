import { useCallback, useEffect, useState } from "react";
import { Search, Undo2, Square } from "lucide-react";
import { LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer } from "recharts";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { Input } from "@/components/ui/input";
import { api, call } from "@/lib/api";
import { btnGhost, inputCls } from "@/components/kit";

const num = (v) => Number(v || 0).toLocaleString("ru-RU");
const dur = (s) => (s >= 86400 ? `${Math.round(s / 3600)} ч` : s >= 3600 ? `${(s / 3600).toFixed(1)} ч` : s >= 60 ? `${Math.round(s / 60)} мин` : `${s} сек`);
const PRESETS = [100, 1000, 10000, 100000, 1000000, 10000000];
const STOP_RU = { plateau: "остановлено автоматически: прибыль перестала расти (достигнут максимум)", user: "остановлено вручную", limit: "выполнены все итерации" };

function CorrConfig({ c, sid, onSaved }) {
  const [iters, setIters] = useState(String(c.iters || 100));
  const [auto, setAuto] = useState(!!c.auto_iters);
  const [step, setStep] = useState(String(c.step_pct || 0));
  useEffect(() => { setIters(String(c.iters || 100)); setAuto(!!c.auto_iters); setStep(String(c.step_pct || 0)); }, [c.iters, c.auto_iters, c.step_pct]);
  const save = async (patch) => {
    const body = { iters: Math.min(c.max_iters || 10000000, Math.max(1, parseInt(iters, 10) || 100)), auto_iters: auto, step_pct: Math.min(50, Math.max(0, parseFloat(step) || 0)), ...patch };
    if (await call(() => api.put(`/own/signals/${sid}/correction/config`, body), "Настройки коррекции сохранены")) onSaved();
  };
  const bump = (mult, add = 0) => {
    const cur = Math.max(1, parseInt(iters, 10) || 100);
    const v = Math.min(c.max_iters || 10000000, Math.max(1, mult ? Math.round(cur * mult) : cur + add));
    setIters(String(v));
    save({ iters: v });
  };
  const autoStep = !parseFloat(step);
  const dis = !!c.running;
  return (
    <div data-testid="own-corr-config" className="grid sm:grid-cols-2 gap-2 border border-zinc-800 p-2 text-xs">
      <div className="flex flex-col gap-1">
        <label className="flex items-center justify-between gap-2">
          <span>До максимума прибыли (авто)</span>
          <Switch data-testid="own-corr-auto-iters" disabled={dis} checked={auto} onCheckedChange={(v) => { setAuto(v); save({ auto_iters: v }); }} />
        </label>
        <span className="text-[10px] text-zinc-500">{auto ? "Поиск идёт, пока прибыль растёт, и сам останавливается, когда улучшений нет долго (не больше 10 000 000 итераций)." : "Ровно столько итераций, сколько указано."}</span>
        {!auto && (
          <>
            <div className="flex items-center gap-1.5">
              <span className="text-zinc-400 whitespace-nowrap">Итераций</span>
              <button data-testid="own-corr-iters-down" disabled={dis || Number(iters) <= 1} onClick={() => bump(0.1)} title="Уменьшить в 10 раз"
                className="h-7 px-2 border border-zinc-800 text-zinc-300 hover:text-white hover:border-zinc-600 transition-colors disabled:opacity-40">÷10</button>
              <Input data-testid="own-corr-iters" disabled={dis} type="number" min={1} max={10000000} value={iters} onChange={(e) => setIters(e.target.value)} onBlur={() => save()} className={`${inputCls} h-7 text-[11px]`} />
              <button data-testid="own-corr-iters-up" disabled={dis || Number(iters) >= (c.max_iters || 10000000)} onClick={() => bump(10)} title="Увеличить в 10 раз"
                className="h-7 px-2 border border-[#00E676]/40 text-[#00E676] hover:bg-[#00E676]/10 transition-colors disabled:opacity-40">×10</button>
              <button data-testid="own-corr-iters-plus" disabled={dis || Number(iters) >= (c.max_iters || 10000000)} onClick={() => bump(0, 1000)} title="Добавить 1000"
                className="h-7 px-2 whitespace-nowrap border border-zinc-800 text-zinc-300 hover:text-white hover:border-zinc-600 transition-colors disabled:opacity-40">+1000</button>
            </div>
            <div className="flex flex-wrap gap-1">{PRESETS.map((p) => (
              <button key={p} data-testid={`own-corr-preset-${p}`} disabled={dis} onClick={() => { setIters(String(p)); save({ iters: p }); }}
                className={`px-1.5 py-0.5 text-[10px] border transition-colors ${Number(iters) === p ? "border-[#00E676] text-[#00E676]" : "border-zinc-800 text-zinc-400 hover:text-white"}`}>{num(p)}</button>))}
            </div>
          </>)}
      </div>
      <div className="flex flex-col gap-1">
        <label className="flex items-center justify-between gap-2">
          <span>Автоматический шаг</span>
          <Switch data-testid="own-corr-auto-step" disabled={dis} checked={autoStep} onCheckedChange={(v) => { const s = v ? "0" : "10"; setStep(s); save({ step_pct: Number(s) }); }} />
        </label>
        <span className="text-[10px] text-zinc-500">{autoStep ? "Шаг сам расширяется после удачных попыток и сужается для тонкой настройки, когда улучшений нет." : "На сколько менять параметр за одну попытку — в % от его допустимого диапазона."}</span>
        {!autoStep && (
          <div className="flex items-center gap-1.5">
            <span className="text-zinc-400 whitespace-nowrap">Шаг, %</span>
            <Input data-testid="own-corr-step" disabled={dis} type="number" min={1} max={50} step={0.5} value={step} onChange={(e) => setStep(e.target.value)} onBlur={() => save()} className={`${inputCls} h-7 text-[11px]`} />
          </div>)}
        {c.step_now != null && <span className="text-[10px] text-zinc-400">Текущий шаг: {c.step_now}%</span>}
      </div>
      <details data-testid="own-corr-space" className="sm:col-span-2 text-[10px] text-zinc-500">
        <summary className="cursor-pointer text-zinc-400 hover:text-white transition-colors">Что перебирается — все параметры</summary>
        <div className="mt-1 leading-relaxed">
          Каждое условие: периоды индикаторов (Стохастик период/сглаживание/%D, RSI, Vortex быстрый/медленный, EMA, Боллинджер), уровни и зоны,
          глубина провала, окно «в последних N свечах», допуски, сторона (верх/низ, поддержка/сопротивление), знак сравнения (&lt; / &gt;), линия %K/%D,
          номер свечи и последовательность цветов свечей. Также: включение/выключение условий, добавление новых фильтров (тело и тень свечи, RSI, тренд,
          Боллинджер, EMA, Vortex, Стохастик, пробой, уровень, цвет свечи), режим экспирации, число свечей экспирации, множитель и стохастик полуволны,
          часы без торговли. Направление сделки (вверх/вниз) не меняется.
        </div>
      </details>
    </div>
  );
}

const wrCls = (v) => (v == null ? "text-zinc-500" : v >= 55 ? "text-[#00E676]" : v >= 48 ? "text-[#F5A623]" : "text-[#FF3B30]");
const pl = (v) => <span className={v >= 0 ? "text-[#00E676]" : "text-[#FF3B30]"}>{v >= 0 ? "+" : ""}{v}</span>;

function Score({ s, label, testId }) {
  if (!s) return null;
  return (
    <div data-testid={testId} className="border border-zinc-800 p-2 font-mono text-[11px]">
      <div className="label-x">{label}</div>
      <div>сделок {s.n} · WR <span className={wrCls(s.wr)}>{s.wr ?? "—"}%</span> · прибыль {pl(s.profit)} ставок</div>
      <div className="text-zinc-500">обучение {s.train.n} сд. {pl(s.train.profit)} · проверка {s.test.n} сд. {pl(s.test.profit)}</div>
    </div>
  );
}

function Losses({ a }) {
  return (
    <div data-testid="own-losses" className="flex flex-col gap-2">
      <Score s={a.score} label={`Правила на истории (${a.series} пар×ТФ)`} testId="own-losses-score" />
      <div className="label-x">Что чаще всего ведёт к проигрышу</div>
      {a.bad.length === 0 ? <div className="text-[11px] text-zinc-500">Явных причин нет — проигрыши распределены равномерно (или мало сделок).</div> : (
        <table className="w-full text-[11px] font-mono">
          <tbody>{a.bad.map((r) => (
            <tr key={r.f + r.v} data-testid={`own-loss-factor-${r.f}-${r.v}`} className="border-t border-zinc-900">
              <td className="px-1 py-0.5 text-zinc-400">{r.f}</td><td className="px-1">{r.v}</td><td className="px-1">{r.n} сд., минусов {r.losses}</td><td className={`px-1 ${wrCls(r.wr)}`}>WR {r.wr}%</td>
            </tr>))}
          </tbody>
        </table>)}
      {a.good.length > 0 && <div className="text-[11px] text-zinc-400">Лучше всего: {a.good.map((r) => `${r.f} ${r.v} (WR ${r.wr}%, ${r.n})`).join(" · ")}</div>}
      {a.losers.length > 0 && (
        <details className="text-[11px]"><summary className="cursor-pointer text-zinc-400">Последние проигрыши ({a.losers.length})</summary>
          <div className="font-mono text-[10px] text-zinc-500 max-h-40 overflow-y-auto scroll-thin">
            {a.losers.map((l, i) => <div key={i}>{l.time ? new Date(l.time * 1000).toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "—"} {l.asset.replace("_otc", " OTC")} M{l.tf / 60} · эксп {l.exp} св. · %K {l.k} · провал {l.dip ?? "—"} · тело {l.body} · тренд {l.trend}%</div>)}
          </div>
        </details>)}
    </div>
  );
}

function Correction({ c, sid, onToggle, onRollback, onStop, onSaved }) {
  const pct = c.total ? Math.min(100, (c.iter / c.total) * 100) : 0;
  return (
    <div data-testid="own-corr" className="flex flex-col gap-2 border-t border-zinc-800 pt-2">
      <label className="flex items-center justify-between gap-3 text-xs">
        <span>Коррекция правил
          <span className="block text-[10px] text-zinc-500">{c.auto_iters ? "До максимума прибыли" : `${num(c.iters || 100)} итераций`}: ИИ меняет пороги, экспирацию и часы торговли и ищет максимум прибыли на первых 70% истории. Новые правила применяются, только если они лучше и на последних 30% свечей, которых он не видел. После ночной проверки на истории коррекция повторяется сама.</span>
        </span>
        <Switch data-testid="own-corr-switch" checked={!!c.on} onCheckedChange={onToggle} />
      </label>
      <CorrConfig c={c} sid={sid} onSaved={onSaved} />
      {c.running && (
        <div data-testid="own-corr-progress" className="text-[11px] font-mono flex flex-col gap-1">
          <div className="flex items-center justify-between gap-2">
            <span>Итерация {num(c.iter)}{c.auto_iters ? " · до максимума" : `/${num(c.total)}`}
              {c.ms_per_iter ? ` · ${c.ms_per_iter} мс/итер.` : ""}{!c.auto_iters && c.eta_sec ? ` · осталось ~${dur(c.eta_sec)}` : ""}
              {c.auto_iters && c.last_gain != null ? ` · последнее улучшение на ${num(c.last_gain)}` : ""}</span>
            <Button data-testid="own-corr-stop" onClick={onStop} className={`${btnGhost} h-6 text-[10px]`}><Square className="w-3 h-3 mr-1" />Остановить и взять лучшее</Button>
          </div>
          {!c.auto_iters && <div className="h-1.5 bg-zinc-800"><div className="h-full bg-[#00E676] transition-[width]" style={{ width: `${pct}%` }} /></div>}
          {c.auto_iters && <div className="h-1.5 bg-zinc-800 overflow-hidden"><div className="h-full w-1/3 bg-[#00E676] animate-pulse" /></div>}
        </div>)}
      {!c.running && c.stopped_by && <div data-testid="own-corr-stopped" className="text-[11px] text-zinc-400">{STOP_RU[c.stopped_by]} · выполнено {num(c.done_iters)} итераций</div>}
      {c.error && <div data-testid="own-corr-error" className="text-[11px] text-[#FF3B30]">{c.error}</div>}
      {c.log?.length > 0 && (
        <div className="h-28" data-testid="own-corr-chart">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={c.log}>
              <XAxis dataKey="i" tick={{ fontSize: 9, fill: "#71717a" }} />
              <YAxis tick={{ fontSize: 9, fill: "#71717a" }} width={30} />
              <Tooltip contentStyle={{ background: "#09090b", border: "1px solid #27272a", fontSize: 10 }} formatter={(v, n) => [v, n === "best" ? "лучшая оценка" : "попытка"]} labelFormatter={(i) => `итерация ${i}`} />
              <Line dataKey="fit" stroke="#52525b" dot={false} strokeWidth={1} isAnimationActive={false} />
              <Line dataKey="best" stroke="#00E676" dot={false} strokeWidth={2} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
        </div>)}
      <div className="grid sm:grid-cols-2 gap-2">
        <Score s={c.before} label="До коррекции" testId="own-corr-before" />
        <Score s={c.after || c.best} label={c.running ? "Лучшее сейчас" : "После коррекции"} testId="own-corr-after" />
      </div>
      {c.reason && <div data-testid="own-corr-reason" className={`text-[11px] ${c.applied ? "text-[#00E676]" : "text-[#F5A623]"}`}>{c.reason}</div>}
      {c.changes?.length > 0 && <ul data-testid="own-corr-changes" className="text-[11px] list-disc pl-4 text-zinc-300">{c.changes.map((x) => <li key={x}>{x}</li>)}</ul>}
      {c.rules_text?.length > 0 && <div className="text-[10px] text-zinc-500">Сейчас в работе: {c.rules_text.join(" · ")}</div>}
      {c.can_rollback && <Button data-testid="own-corr-rollback" onClick={onRollback} className={btnGhost}><Undo2 className="w-3.5 h-3.5 mr-1" />Вернуть правила до коррекции</Button>}
    </div>
  );
}

export default function OwnCorrection({ d, reload }) {
  const [a, setA] = useState(null);
  const [c, setC] = useState(null);
  const [busy, setBusy] = useState(false);
  const loadC = useCallback(() => api.get(`/own/signals/${d.id}/correction`).then((r) => setC(r.data)).catch(() => {}), [d.id]);
  useEffect(() => { setA(null); loadC(); }, [loadC]);
  useEffect(() => {
    if (!c?.running) return undefined;
    const t = setInterval(loadC, 2000);
    return () => clearInterval(t);
  }, [c?.running, loadC]);
  useEffect(() => { if (c && !c.running && c.finished) reload?.(); }, [c?.finished]); // eslint-disable-line react-hooks/exhaustive-deps
  const analyze = async () => { setBusy(true); const r = await call(() => api.get(`/own/signals/${d.id}/losses`)); setBusy(false); if (r) setA(r); };
  const toggle = async (on) => { if (await call(() => api.post(`/own/signals/${d.id}/correction`, { on }), on ? "Коррекция запущена" : "Коррекция выключена")) loadC(); };
  const stop = async () => { if (await call(() => api.post(`/own/signals/${d.id}/correction/stop`), "Останавливаю — лучший вариант будет проверен и применён, если он лучше")) loadC(); };
  const rollback = async () => { if (await call(() => api.post(`/own/signals/${d.id}/correction/rollback`), "Правила возвращены")) { loadC(); reload?.(); } };
  return (
    <div className="flex flex-col gap-2">
      <Button data-testid="own-losses-btn" disabled={busy} onClick={analyze} className={btnGhost}><Search className="w-3.5 h-3.5 mr-1" />{busy ? "Разбираю…" : "Разобрать проигрышные сделки"}</Button>
      {a && <Losses a={a} />}
      {c && <Correction c={c} sid={d.id} onToggle={toggle} onRollback={rollback} onStop={stop} onSaved={loadC} />}
    </div>
  );
}
