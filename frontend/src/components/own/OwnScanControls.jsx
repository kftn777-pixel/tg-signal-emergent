import { useEffect, useState } from "react";
import { Clock3, Filter, RefreshCw, Radio, Save } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { api, call, fmtTime } from "@/lib/api";
import { btnGhost, inputCls } from "@/components/kit";

const STATES = { checking: "Проверяем сетапы…", waiting_connection: "⚠ Pocket Option не подключён", waiting_history: "⏳ Ожидание проверки на истории", waiting_candles: "Ожидание свечей", sent: "✓ Сигналы отправлены", filtered: "Отсеяно по WR", no_match: "Новых сетапов нет", error: "⚠ Ошибка проверки" };

export const OwnScanControls = ({ d, reload }) => {
  const [section, setSection] = useState("");
  const [interval, setIntervalValue] = useState(d.check_interval_sec ?? 60);
  const [wr, setWr] = useState(d.min_wr ?? 55);
  const [refresh, setRefresh] = useState(d.hist_refresh_sec ?? 3600);
  const [busy, setBusy] = useState(false);
  const refreshRecommendation = d.refresh_recommendation || { seconds: 3600, label: "1 час", reason: "Недостаточно истории — пока безопаснее проверять каждый час" };
  const refreshEnabled = d.hist_refresh_enabled !== false && Number(d.hist_refresh_sec ?? 3600) > 0;
  useEffect(() => { setIntervalValue(d.check_interval_sec ?? 60); setWr(d.min_wr ?? 55); setRefresh(d.hist_refresh_sec ?? refreshRecommendation.seconds); }, [d.check_interval_sec, d.min_wr, d.hist_refresh_sec, refreshRecommendation.seconds]);
  const put = async (patch) => {
    setBusy(true);
    try { if (await call(() => api.put(`/own/signals/${d.id}`, patch), "Настройки сохранены")) await reload(); }
    finally { setBusy(false); }
  };
  return <div className="border-y border-zinc-800 py-3 space-y-2" data-testid="own-scan-controls">
    <Button data-testid="own-active" aria-pressed={!!d.active} disabled={!d.rules || busy} onClick={() => put({ active: !d.active })}
      className={`${btnGhost} w-full h-auto min-h-9 whitespace-normal text-left justify-start ${d.active ? "text-[#00E676] border-green-500/40" : ""}`}>
      <Radio size={14} className="mr-2 shrink-0" />{d.active ? "Отправлять сигналы 24/7 · ВКЛ" : "Отправлять сигналы 24/7"}
    </Button>
    <Button data-testid="own-interval-button" aria-expanded={section === "interval"} onClick={() => setSection(section === "interval" ? "" : "interval")} className={`${btnGhost} w-full justify-start h-auto min-h-9 whitespace-normal`}>
      <Clock3 size={14} className="mr-2 shrink-0" />Интервал проверки сетапов · {d.check_interval_sec === 0 ? "постоянно" : `${d.check_interval_sec ?? 60} сек`}
    </Button>
    {section === "interval" && <div className="flex items-end gap-2" data-testid="own-interval-settings">
      <label className="text-xs min-w-0 flex-1">Секунды (0–3600; 0 — постоянно)<Input data-testid="own-interval-input" type="number" min="0" max="3600" step="1" value={interval} onChange={e => setIntervalValue(e.target.value)} className={inputCls} /></label>
      <Button data-testid="own-interval-save" title="Сохранить интервал" disabled={busy || interval === "" || !Number.isInteger(Number(interval)) || Number(interval) < 0 || Number(interval) > 3600} onClick={() => put({ check_interval_sec: Number(interval) })} className={btnGhost}><Save size={14} /></Button>
    </div>}
    {section === "interval" && <p data-testid="own-interval-note" className="text-[11px] text-amber-300/90 -mt-1 pl-1">Совет истории: держите проверку частой (30–60 сек) — так 24/7-скан не пропускает входы; интервал обновления лучших пар уже подобран ИИ ниже.</p>}
    <Button data-testid="own-wr-button" aria-expanded={section === "wr"} onClick={() => setSection(section === "wr" ? "" : "wr")} className={`${btnGhost} w-full justify-start h-auto min-h-9 whitespace-normal`}>
      <Filter size={14} className="mr-2 shrink-0" />WR по истории {d.wr_filter !== false ? `> ${d.min_wr ?? 55}%` : "· фильтр выключен"}
    </Button>
    {section === "wr" && <div data-testid="own-wr-settings" className="space-y-2">
      <label className="flex items-center justify-between text-xs gap-2">Только выше порога<Switch data-testid="own-wr-filter" checked={d.wr_filter !== false} disabled={busy} onCheckedChange={v => put({ wr_filter: v })} /></label>
      <div className="flex items-end gap-2">
        <label className="text-xs min-w-0 flex-1">Порог WR, %<Input data-testid="own-wr-input" type="number" min="0" max="100" step="0.1" value={wr} onChange={e => setWr(e.target.value)} className={inputCls} /></label>
        <Button data-testid="own-wr-save" title="Сохранить порог WR" disabled={busy || wr === "" || !Number.isFinite(Number(wr)) || Number(wr) < 0 || Number(wr) > 100} onClick={() => put({ min_wr: Number(wr) })} className={btnGhost}><Save size={14} /></Button>
      </div>
      <label className="flex items-center justify-between text-xs gap-2" data-testid="own-refresh-toggle-label">Автоматически обновлять список лучших пар<Switch data-testid="own-refresh-toggle" checked={refreshEnabled} disabled={busy} onCheckedChange={(value) => put({ hist_refresh_enabled: value, ...(value && !Number(d.hist_refresh_sec) ? { hist_refresh_sec: refreshRecommendation.seconds } : {}) })} /></label>
      <div className="flex items-end gap-2">
        <label className="text-xs min-w-0 flex-1">Интервал обновления, сек (0 — выключено)<Input data-testid="own-refresh-input" type="number" min="0" max="86400" step="1" value={refresh} onChange={e => setRefresh(e.target.value)} className={inputCls} /></label>
        <Button data-testid="own-refresh-save" title="Сохранить период обновления" disabled={busy || refresh === "" || !Number.isInteger(Number(refresh)) || Number(refresh) < 0 || Number(refresh) > 86400} onClick={() => put({ hist_refresh_sec: Number(refresh), hist_refresh_enabled: Number(refresh) > 0 })} className={btnGhost}><Save size={14} /></Button>
      </div>
      <div data-testid="own-refresh-recommendation" className="border border-amber-500/30 bg-amber-500/5 p-2 text-[11px] text-amber-200">
        <div className="flex items-start gap-1"><RefreshCw size={11} className="mt-0.5 shrink-0" />ИИ рекомендует обновлять каждые {refreshRecommendation.label} для максимальной прибыли по истории.</div>
        <div className="text-zinc-400 mt-1">{refreshRecommendation.reason}</div>
        {Number(refresh) !== Number(refreshRecommendation.seconds) && <Button data-testid="own-refresh-apply-recommendation" onClick={() => { setRefresh(refreshRecommendation.seconds); put({ hist_refresh_sec: refreshRecommendation.seconds, hist_refresh_enabled: true }); }} disabled={busy} className={`${btnGhost} h-7 mt-2`}>Применить рекомендацию ИИ</Button>}
      </div>
      <p data-testid="own-refresh-note" className="text-[11px] text-zinc-400 flex items-start gap-1">Список лучших пар обновляется автоматически {refreshEnabled ? `каждые ${d.hist_refresh_sec || refreshRecommendation.seconds} сек` : "— выключено"}. Пока идёт обновление, сигналы продолжают отправляться по прежнему списку.</p>
      <p data-testid="own-wr-sample-note" className="text-[11px] text-zinc-400">Минимум 5 исторических входов на пару и таймфрейм. WR — результат прошлого, не гарантия прибыли.</p>
    </div>}
    <div data-testid="own-scan-status" className="text-[11px] font-mono text-zinc-400 break-words" aria-live="polite">
      {!d.active ? "Мониторинг выключен" : STATES[d.scan?.state] || "Ожидание проверки"}
      {d.active && d.last_checked_at && <div data-testid="own-last-check">Последняя проверка: {fmtTime(d.last_checked_at)}</div>}
      {d.active && d.check_interval_sec === 0 ? <div data-testid="own-next-check">Проверка сетапа: постоянно</div> : d.active && d.next_check_at && <div data-testid="own-next-check">Следующая: {fmtTime(d.next_check_at)}</div>}
      {d.active && d.scan?.note && <p data-testid="own-scan-note">{d.scan.note}</p>}
      {d.scan?.checked !== undefined && <p data-testid="own-scan-counts">Проверено: {d.scan.checked} · совпало: {d.scan.matches} · отправлено: {d.scan.sent}</p>}
    </div>
  </div>;
};