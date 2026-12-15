import { useEffect, useState } from "react";
import { Brain, Sparkles, RefreshCw } from "lucide-react";
import { api, call, fmtDate } from "@/lib/api";
import TopBar from "@/components/TopBar";
import { Panel, btnGhost, btnPrimary } from "@/components/kit";
import { Switch } from "@/components/ui/switch";
import { Divergence, Stable, ActionRow, SettingsHistory } from "@/components/aianalytics/AiAnalyticsParts";

const PERIODS = [7, 14, 30, 60, 90];

export default function AiAnalyticsPage() {
  const [d, setD] = useState(null);
  const [err, setErr] = useState(null);
  const [days, setDays] = useState(30);
  const [running, setRunning] = useState(false);
  const [busy, setBusy] = useState(null);
  const [hist, setHist] = useState([]);

  useEffect(() => {
    api.get("/ai-analytics/settings-history?days=60").then((r) => setHist(r.data.events || [])).catch(() => {});
  }, []);

  useEffect(() => {
    api.get("/ai-analytics").then((r) => { setD(r.data); if (r.data.report?.days) setDays(r.data.report.days); })
      .catch(() => setErr("Не удалось загрузить анализ — обновите страницу"));
  }, []);

  const run = async () => {
    setRunning(true);
    const r = await call(() => api.post(`/ai-analytics/run?days=${days}`, null, { timeout: 180000 }), "Анализ ИИ обновлён");
    if (r) setD(r);
    setRunning(false);
  };
  const toggle = async (a, on) => {
    setBusy(a.id);
    const r = await call(() => api.post(`/ai-analytics/actions/${a.id}`, { on }), on ? "Улучшение включено" : "Улучшение выключено, прежнее значение возвращено");
    if (r) setD((x) => ({ ...x, actions: x.actions.map((y) => (y.id === r.id ? r : y)) }));
    setBusy(null);
  };
  const toggleAll = async (on) => {
    setBusy("all");
    const r = await call(() => api.post("/ai-analytics/actions-all", { on }), on ? "Все улучшения включены" : "Все улучшения выключены");
    if (r) setD((x) => ({ ...x, actions: r.actions }));
    setBusy(null);
  };
  const setAuto = async (on) => {
    const r = await call(() => api.put("/ai-analytics/auto", { on }));
    if (r) setD((x) => ({ ...x, auto_apply: r.auto_apply }));
  };

  const r = d?.report;
  const acts = d?.actions || [];
  const onCount = acts.filter((a) => a.on).length;
  return (
    <div className="w-full min-h-screen bg-zinc-950 p-4 lg:p-6 text-zinc-100">
      <TopBar />
      <main data-testid="ai-analytics-page" className="flex flex-col gap-4">
        <Panel testId="ai-controls" title="ИИ аналитика" icon={Brain}
          right={r && <span className="text-[11px] font-mono text-zinc-500">анализ от {fmtDate(r.at)} · {r.days} дн.</span>}>
          <div className="flex flex-wrap items-center gap-2">
            <span className="label-x">Период</span>
            {PERIODS.map((p) => (
              <button key={p} data-testid={`ai-period-${p}`} onClick={() => setDays(p)}
                className={`h-7 px-2 border text-[11px] font-mono transition-colors ${days === p ? "bg-white text-black border-white" : "border-zinc-800 text-zinc-300 hover:bg-zinc-800"}`}>{p} дн.</button>
            ))}
            <button data-testid="ai-run" onClick={run} disabled={running} className={`${btnPrimary} px-3 flex items-center gap-1 disabled:opacity-60`}>
              <RefreshCw size={12} className={running ? "animate-spin" : ""} /> {running ? "ИИ анализирует…" : "Обновить анализ ИИ"}
            </button>
          </div>
          <p className="text-[11px] text-zinc-500 mt-2">ИИ сравнивает сделки на DEMO и REAL с виртуальными по тем же сигналам, ищет причины расхождений и самые устойчивые каналы и пары.</p>
          {err && <p className="text-[11px] text-[#FF3B30] mt-2">{err}</p>}
        </Panel>

        {!r && d && <div className="panel p-6 text-center text-xs font-mono text-zinc-500">[ АНАЛИЗА ЕЩЁ НЕТ — НАЖМИТЕ «ОБНОВИТЬ АНАЛИЗ ИИ» ]</div>}
        {r && (
          <div className="grid gap-4 xl:grid-cols-2">
            <Divergence r={r} />
            <Stable r={r} />
          </div>
        )}

        {(r || acts.length > 0) && (
          <Panel testId="ai-actions" title={`Улучшения для роста прибыли · включено ${onCount} из ${acts.length}`} icon={Sparkles}
            right={acts.length > 0 && (
              <div className="flex gap-2">
                <button data-testid="ai-all-on" disabled={!!busy} onClick={() => toggleAll(true)} className={`${btnGhost} px-2 h-7`}>Включить все</button>
                <button data-testid="ai-all-off" disabled={!!busy} onClick={() => toggleAll(false)} className={`${btnGhost} px-2 h-7`}>Выключить все</button>
              </div>
            )}>
            <label className="flex items-center gap-2 text-[11px] text-zinc-300 mb-3">
              <Switch data-testid="ai-auto-apply" checked={!!d?.auto_apply} onCheckedChange={setAuto} className="data-[state=checked]:bg-sky-500" />
              Включать новые улучшения сразу после каждого анализа
            </label>
            <p className="text-[11px] text-zinc-500 mb-2">Тумблер применяет изменение сразу. Выключение возвращает прежнее значение настройки.</p>
            <div className="flex flex-col gap-2">
              {acts.length === 0 && <div className="text-xs font-mono text-zinc-500">[ ИИ НЕ НАШЁЛ, ЧТО УЛУЧШИТЬ ]</div>}
              {acts.map((a) => <ActionRow key={a.id} a={a} busy={busy === a.id || busy === "all"} onToggle={toggle} />)}
            </div>
          </Panel>
        )}
        <SettingsHistory marks={hist} />
      </main>
    </div>
  );
}
