import { useState } from "react";
import { Clock, Plus, Trash2 } from "lucide-react";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, call } from "@/lib/api";
import { btnPrimary, inputCls } from "@/components/kit";

const MODES = [["always", "Всегда"], ["auto", "Авто: когда в канале идёт торговля"], ["custom", "Только выбранные интервалы"]];
const DAYS = [[0, "Пн"], [1, "Вт"], [2, "Ср"], [3, "Чт"], [4, "Пт"], [5, "Сб"], [6, "Вс"]];

function legacyRanges(hours) {
  return (hours || []).map((hour) => ({ start: `${String(hour).padStart(2, "0")}:00`, end: `${String((hour + 1) % 24).padStart(2, "0")}:00` }));
}

function rangeLabel(range) {
  return range.start && range.end ? `${range.start}–${range.end}` : "Новый интервал";
}

export function ScheduleButton({ c, onSave }) {
  const [act, setAct] = useState(null);
  const [mode, setMode] = useState(c.schedule || "always");
  const [days, setDays] = useState(c.days || []);
  const [ranges, setRanges] = useState(c.time_ranges?.length ? c.time_ranges : legacyRanges(c.hours));
  const [count, setCount] = useState(5);

  const open = async () => {
    const r = await call(() => api.get(`/channels/activity?channel_id=${encodeURIComponent(c.id)}`));
    if (!r) return;
    setAct(r);
    setMode(r.schedule || "always");
    setDays(r.days || []);
    setRanges(r.time_ranges?.length ? r.time_ranges : legacyRanges(r.hours));
    setCount(r.recommended_count || 5);
  };

  const updateRange = (index, key, value) => setRanges((prev) => prev.map((range, i) => i === index ? { ...range, [key]: value } : range));
  const addRange = () => setRanges((prev) => [...prev, { start: "09:00", end: "10:00" }]);
  const removeRange = (index) => setRanges((prev) => prev.filter((_, i) => i !== index));
  const toggleDay = (day) => setDays((prev) => prev.includes(day) ? prev.filter((x) => x !== day) : [...prev, day].sort((a, b) => a - b));
  const recommended = act?.recommended_ranges || [];
  const recommendedDays = act?.recommended_days || [];
  const isRecommended = (range) => recommended.some((item) => item.start === range.start && item.end === range.end);
  const applyRecommended = () => {
    const seen = new Set();
    const next = recommended.filter((item) => {
      const key = `${item.start}-${item.end}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    }).slice(0, Math.max(1, Number(count) || 5)).map(({ start, end }) => ({ start, end }));
    if (next.length) setRanges(next);
    if (recommendedDays.length) setDays(recommendedDays);
  };
  const save = () => {
    const timeRanges = ranges.filter((range) => range.start && range.end);
    const hours = timeRanges.map((range) => Number(range.start.slice(0, 2))).filter((hour, index, list) => list.indexOf(hour) === index);
    onSave({ schedule: mode, hours, days, time_ranges: timeRanges });
    setAct(null);
  };
  const label = { always: "24ч", auto: "авто", custom: "интервалы" }[c.schedule || "always"];

  return (
    <>
      <button data-testid={`schedule-btn-${c.id}`} onClick={open} title="Когда бот делает реальные ставки по каналу"
        className={`text-[10px] border px-1 h-6 flex items-center gap-0.5 ${c.schedule && c.schedule !== "always" ? "border-[#00E676]/50 text-[#00E676]" : "border-zinc-800 text-zinc-400 hover:text-white"}`}>
        <Clock size={10} /> {label}
      </button>
      <Dialog open={!!act} onOpenChange={(openState) => !openState && setAct(null)}>
        <DialogContent className="rounded-sm bg-zinc-950 border-zinc-800 max-w-lg" data-testid="schedule-dialog">
          <DialogHeader><DialogTitle>Расписание · {c.title}</DialogTitle></DialogHeader>
          {act && (
            <div className="flex flex-col gap-3 text-xs">
              <div className="flex flex-col gap-1">
                {MODES.map(([key, title]) => (
                  <label key={key} className="flex items-center gap-2 cursor-pointer">
                    <input type="radio" data-testid={`schedule-mode-${key}`} checked={mode === key} onChange={() => setMode(key)} /> {title}
                  </label>
                ))}
              </div>

              {mode === "custom" && (
                <>
                  <div className="border border-zinc-800 p-2">
                    <div className="flex items-center justify-between gap-2 mb-2">
                      <span className="font-semibold">Дни недели</span>
                      <span className="text-[10px] text-amber-400">Жёлтые — совет истории</span>
                    </div>
                    <div className="grid grid-cols-7 gap-1">
                      {DAYS.map(([day, title]) => {
                        const selected = days.includes(day);
                        const suggested = recommendedDays.includes(day);
                        return <button key={day} type="button" data-testid={`schedule-day-${day}`} onClick={() => toggleDay(day)}
                          title={suggested ? "Рекомендуется по общей истории торговли" : ""}
                          className={`h-8 border text-[11px] transition-colors ${selected ? "border-[#00E676] bg-[#00E676]/20 text-white" : suggested ? "border-amber-400/70 bg-amber-400/10 text-amber-300" : "border-zinc-800 text-zinc-500 hover:border-zinc-500"}`}>{title}</button>;
                      })}
                    </div>
                    <p className="text-[10px] text-zinc-500 mt-2">Если дни не выбраны, торговля разрешена каждый день. Рекомендация построена по общей истории закрытых сделок за 30 дней.</p>
                  </div>

                  <div className="border border-zinc-800 p-2">
                    <div className="flex items-center justify-between gap-2 mb-2">
                      <span className="font-semibold">Интервалы торговли</span>
                      <label className="flex items-center gap-1 text-[10px] text-zinc-400">Количество
                        <Input data-testid="schedule-count" type="number" min="1" max="24" value={count} onChange={(event) => setCount(event.target.value)} className={`${inputCls} w-14 h-7`} />
                      </label>
                    </div>
                    <div className="flex flex-col gap-1.5">
                      {ranges.map((range, index) => (
                        <div key={`${index}-${range.start}-${range.end}`} data-testid={`schedule-range-${index}`} className={`flex items-center gap-1 border p-1 ${isRecommended(range) ? "border-amber-400/70 bg-amber-400/10" : "border-zinc-800"}`}>
                          <Input data-testid={`schedule-range-start-${index}`} type="time" value={range.start} onChange={(event) => updateRange(index, "start", event.target.value)} className={`${inputCls} h-7 flex-1`} />
                          <span className="text-zinc-500">—</span>
                          <Input data-testid={`schedule-range-end-${index}`} type="time" value={range.end} onChange={(event) => updateRange(index, "end", event.target.value)} className={`${inputCls} h-7 flex-1`} />
                          <span className="hidden sm:block text-[10px] text-amber-300 min-w-24">{isRecommended(range) ? "совет истории" : rangeLabel(range)}</span>
                          <button type="button" data-testid={`schedule-range-remove-${index}`} onClick={() => removeRange(index)} className="p-1 text-zinc-500 hover:text-[#FF3B30]"><Trash2 size={13} /></button>
                        </div>
                      ))}
                      {!ranges.length && <p className="text-[11px] text-zinc-500">Интервалы ещё не добавлены.</p>}
                    </div>
                    <div className="flex flex-wrap gap-1.5 mt-2">
                      <Button type="button" data-testid="schedule-add-range" onClick={addRange} className="h-7 rounded-sm border border-zinc-700 bg-transparent text-xs text-zinc-200 hover:bg-zinc-800"><Plus size={13} className="mr-1" /> Добавить интервал</Button>
                      {recommended.length > 0 && <Button type="button" data-testid="schedule-apply-recommended" onClick={applyRecommended} className="h-7 rounded-sm border border-amber-400/60 bg-amber-400/10 text-xs text-amber-300 hover:bg-amber-400/20">Заполнить рекомендациями</Button>}
                    </div>
                    <p className="text-[10px] text-zinc-500 mt-2">Жёлтым подсвечены интервалы с лучшим результатом. По умолчанию предлагается {act.recommended_count || 5} интервалов.</p>
                  </div>
                </>
              )}

              <p className="text-[11px] text-zinc-400 leading-snug">Столбики активности канала за 14 дней: {act.tz}, {act.signals} сигналов за {act.days} дн. Вне расписания сделки считаются только виртуально.</p>
              <div data-testid="schedule-now" className={act.trading_now ? "text-[#00E676]" : "text-[#FF9500]"}>
                Сейчас: {act.trading_now ? "торгует" : `пауза — ${act.reason}`}{act.session_live ? " · идёт сессия" : ""}
              </div>
              <Button data-testid="schedule-save" className={btnPrimary} onClick={save}>Сохранить</Button>
            </div>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}
