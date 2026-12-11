import { useEffect, useState } from "react";
import { Brain, History as HistoryIcon, RefreshCw, Save, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { Input } from "@/components/ui/input";
import { Checkbox } from "@/components/ui/checkbox";
import { api, call } from "@/lib/api";
import { tr } from "@/lib/i18n";
import { btnGhost, btnPrimary, btnDanger, inputCls } from "@/components/kit";
import { OwnScanControls } from "./OwnScanControls";

const TFS = [5, 10, 15, 30, 60, 300, 900];
const DEFAULT_REFRESH_SECONDS = 30000;
const tfLabel = (t) => t < 60 ? `S${t}` : `M${t / 60}`;

function Rules({ r }) {
  if (!r) return <div data-testid="own-rules-empty" className="text-xs text-zinc-500">Правила ещё не составлены.</div>;
  return (
    <div data-testid="own-rules" className="border border-zinc-800 p-2 flex flex-col gap-1 text-[11px]">
      <div className="flex flex-wrap gap-x-3 font-mono">
        <span className={r.direction === "call" ? "text-[#00E676]" : "text-[#FF3B30]"}>{r.direction === "call" ? "▲ ВВЕРХ" : "▼ ВНИЗ"}</span>
        <span className="text-zinc-300" data-testid="own-rules-expiry">экспирация: {r.expiry_mode === "stoch_halfwave" ? `по полуволне Stochastic ${(r.stoch || [14, 3, 3]).join(" ")} (считается на паре)` : `${r.expiry_candles} св.`}</span>
        <span data-testid="own-rules-timeframe" className="text-zinc-300">ТФ стратегии: {r.timeframe ? tfLabel(r.timeframe) : "M1"}</span>
        {r.indicators?.length > 0 && <span className="text-sky-400">индикаторы: {r.indicators.join(", ")}</span>}
      </div>
      <div className="text-zinc-300">{r.summary}</div>
      {r.warnings?.length > 0 && <div data-testid="own-rules-warnings" className="border border-amber-500/30 bg-amber-500/5 p-2 text-amber-200">Часть ТЗ не проверяется по свечам и не блокирует обучение: {r.warnings.join("; ")}</div>}
      <ul className="list-disc pl-4 text-zinc-400">{(r.rules_text || []).map((t) => <li key={t}>{t}</li>)}</ul>
    </div>
  );
}

function History({ d, reload }) {
  const h = d.history;
  const [refresh, setRefresh] = useState(d.hist_refresh_sec ?? DEFAULT_REFRESH_SECONDS);
  const [busy, setBusy] = useState(false);
  const recommendation = d.refresh_recommendation || { seconds: DEFAULT_REFRESH_SECONDS, label: "30000 секунд", reason: "Недостаточно истории — используется безопасный интервал по умолчанию" };
  const refreshEnabled = d.hist_refresh_enabled !== false && Number(d.hist_refresh_sec ?? DEFAULT_REFRESH_SECONDS) > 0;
  useEffect(() => setRefresh(d.hist_refresh_sec ?? DEFAULT_REFRESH_SECONDS), [d.hist_refresh_sec]);
  const putRefresh = async (patch) => {
    setBusy(true);
    try { if (await call(() => api.put(`/own/signals/${d.id}`, patch), "Настройки сохранены")) await reload(); }
    finally { setBusy(false); }
  };
  const run = async () => { if (await call(() => api.post(`/own/signals/${d.id}/history`), "Проверка на истории запущена — займёт 5–15 минут")) setTimeout(reload, 1500); };
  return (
    <div data-testid="own-history" className="border border-zinc-800 p-2 flex flex-col gap-1 text-[11px]">
      <div className="flex items-center gap-2">
        <span className="flex-1 text-zinc-300">Проверка на истории (до 900 прошлых свечей, каждую ночь в 03:00 и после обучения)</span>
        <Button data-testid="own-history-btn" disabled={!d.rules || h?.running} onClick={run} className={`${btnGhost} h-7`}><HistoryIcon size={12} className="mr-1" />{h?.running ? "Идёт..." : "Проверить сейчас"}</Button>
      </div>
      <div data-testid="own-history-status" className="font-mono text-zinc-400">
        {h?.running ? `идёт с ${(h.started || "").slice(11, 16)} UTC — свечи Pocket Option грузятся по одной паре`
          : h?.at ? (h.error ? `ошибка: ${h.error}` : `${h.at.slice(5, 16).replace("T", " ")} UTC · ${h.pairs} пар·ТФ · ${h.n} входов · WR ${h.wr ?? "—"}% · ${Math.round((h.secs || 0) / 60)} мин`)
            : "ещё не проводилась"}
      </div>
      <div data-testid="own-refresh-settings" className="border-t border-zinc-800 pt-2 mt-1 space-y-2">
        <label className="flex items-center justify-between gap-2 text-xs">
          <span>Автоматически обновлять список лучших пар</span>
          <Switch data-testid="own-refresh-toggle" checked={refreshEnabled} disabled={busy} onCheckedChange={(value) => putRefresh({ hist_refresh_enabled: value, ...(value && !Number(d.hist_refresh_sec) ? { hist_refresh_sec: recommendation.seconds } : {}) })} className="data-[state=checked]:bg-amber-500" />
        </label>
        <div className="flex items-end gap-2">
          <label className={`text-xs min-w-0 flex-1 ${Number(refresh) === Number(recommendation.seconds) ? "text-amber-300" : "text-zinc-300"}`}>Интервал обновления, сек (0 — выключено)
            <Input data-testid="own-refresh-input" type="number" min="0" max="86400" step="1" value={refresh} onChange={(e) => setRefresh(e.target.value)} className={`${inputCls} ${Number(refresh) === Number(recommendation.seconds) ? "border-amber-400/70 bg-amber-400/10 text-amber-200" : ""}`} />
          </label>
          <Button data-testid="own-refresh-save" title="Сохранить интервал обновления" disabled={busy || refresh === "" || !Number.isInteger(Number(refresh)) || Number(refresh) < 0 || Number(refresh) > 86400} onClick={() => putRefresh({ hist_refresh_sec: Number(refresh), hist_refresh_enabled: Number(refresh) > 0 })} className={btnGhost}><Save size={14} /></Button>
        </div>
        <div data-testid="own-refresh-recommendation" className="border border-amber-500/30 bg-amber-500/5 p-2 text-[11px] text-amber-200">
          <div className="flex items-start gap-1"><RefreshCw size={11} className="mt-0.5 shrink-0" />ИИ рекомендует обновлять каждые {recommendation.label} для максимальной прибыли по истории.</div>
          <div className="text-zinc-400 mt-1">{recommendation.reason}</div>
          {Number(refresh) !== Number(recommendation.seconds) && <Button data-testid="own-refresh-apply-recommendation" onClick={() => { setRefresh(recommendation.seconds); putRefresh({ hist_refresh_sec: recommendation.seconds, hist_refresh_enabled: true }); }} disabled={busy} className={`${btnGhost} h-7 mt-2`}>Применить рекомендацию ИИ</Button>}
        </div>
        <p data-testid="own-refresh-note" className="text-[11px] text-zinc-400">{refreshEnabled ? `Автообновление включено: каждые ${d.hist_refresh_sec || recommendation.seconds} сек.` : "Автообновление выключено."} Сигналы продолжают отправляться по прежнему списку во время обновления.</p>
      </div>
    </div>
  );
}

export default function OwnSettings({ d, reload, onDeleted }) {
  const [desc, setDesc] = useState(d.description || "");
  const [busy, setBusy] = useState(false);
  const put = async (patch, ok) => { if (await call(() => api.put(`/own/signals/${d.id}`, patch), ok)) reload(); };
  const train = async () => {
    setBusy(true);
    try {
      if (desc !== d.description && !await call(() => api.put(`/own/signals/${d.id}`, { description: desc }))) return;
      await call(() => api.post(`/own/signals/${d.id}/train`), "Правила составлены; мониторинг выключен до вашего включения");
      await reload();
    } finally { setBusy(false); }
  };
  const del = async () => { if (window.confirm(tr("Удалить свой сигнал? История сделок останется в статистике.")) && await call(() => api.delete(`/own/signals/${d.id}`), "Сигнал удалён")) onDeleted(); };
  const tfs = d.timeframes || TFS;
  const toggleTf = (t) => put({ timeframes: tfs.includes(t) ? tfs.filter((x) => x !== t) : [...tfs, t].sort((a, b) => a - b) });
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-col gap-1">
        <label htmlFor="own-strategy-description" className="label-x">Техническое задание стратегии</label>
        <Textarea id="own-strategy-description" data-testid="own-desc" maxLength={20000} value={desc} onChange={(e) => setDesc(e.target.value)} onBlur={() => desc !== d.description && put({ description: desc }, "Текст стратегии сохранён")} rows={8}
          className="rounded-sm bg-zinc-950 border-zinc-800 text-xs" placeholder="Таймфрейм, индикаторы и их параметры, точные условия входа, направление, экспирация и исключения. Например: M5 или S30, RSI(14) < 30, нижняя тень последней закрытой свечи > 50% размаха. Вверх на 1 свечу. Картинки необязательны." />
        <span data-testid="own-description-length" className="text-[10px] text-zinc-500">{desc.length} / 20 000</span>
      </div>
      <Button data-testid="own-train-btn" disabled={busy || (!d.images.length && desc.trim().length < 20)} onClick={train} className={`${btnPrimary} h-auto min-h-9 whitespace-normal`}><Brain size={12} className="mr-1 shrink-0" />{busy ? "ИИ составляет правила…" : d.rules ? "Пересоставить правила" : "Составить правила стратегии"}</Button>
      <Rules r={d.rules && { ...d.rules, rules_text: d.rules_text }} />
      <History d={d} reload={reload} />
      <OwnScanControls d={d} reload={reload} />
      <label className="flex items-center gap-2 text-xs"><Switch data-testid="own-real" checked={!!d.real} onCheckedChange={(v) => put({ real: v }, v ? "Лучшие пары будут торговать в Pocket Option" : "Только виртуально")} className="scale-75 data-[state=checked]:bg-[#00E676] data-[state=unchecked]:bg-zinc-700" />Ставить в Pocket Option по «лучшим» парам (новые и средние — только внутренний демо-счёт)</label>
      <div className="flex items-center gap-3 text-xs">
        <span className="text-zinc-400">Таймфреймы:</span>
        {TFS.map((t) => <label key={t} className="flex items-center gap-1"><Checkbox data-testid={`own-tf-${t}`} checked={tfs.includes(t)} onCheckedChange={() => toggleTf(t)} className="rounded-none h-3.5 w-3.5" />{tfLabel(t)}</label>)}
      </div>
      <Button data-testid="own-delete" onClick={del} className={btnDanger}><Trash2 size={12} className="mr-1" />Удалить сигнал</Button>
      <p className="text-[10px] text-zinc-500">Каждое срабатывание приходит в Telegram («Избранное») с картинкой свечей, играет на внутреннем демо-счёте и попадает в статистику и графики терминала как отдельный канал «Свой: {d.name}».</p>
    </div>
  );
}
