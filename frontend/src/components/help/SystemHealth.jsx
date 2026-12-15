import { useCallback, useEffect, useState } from "react";
import { Activity, RefreshCw, Wrench } from "lucide-react";
import { api } from "@/lib/api";

const GREEN = "text-[#00E676] border-green-500/40";
const YELLOW = "text-[#F5A623] border-amber-500/40";
const RED = "text-[#FF3B30] border-red-500/40";

export default function SystemHealth({ onAsk }) {
  const [d, setD] = useState(null);
  const [busy, setBusy] = useState(false);
  const [fixing, setFixing] = useState(false);
  const [fixMsg, setFixMsg] = useState(null);

  const load = useCallback(async () => {
    setBusy(true);
    try {
      setD((await api.get("/assistant/diagnosis")).data);
    } catch {
      setD(null);
    }
    setBusy(false);
  }, []);

  useEffect(() => {
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, [load]);

  const fix = async () => {
    setFixing(true);
    setFixMsg(null);
    try {
      const r = (await api.post("/assistant/fix", { action: "reconnect_pocket" })).data;
      setFixMsg(r.connected ? `Подключено: счёт ${r.account}${r.balance != null ? `, баланс ${r.balance}` : ""}` : "Не подключилось — проверьте SSID на панели Pocket Option.");
    } catch (e) {
      setFixMsg(e?.response?.data?.detail || "Не удалось выполнить");
    }
    setFixing(false);
    load();
  };

  if (!d) {
    return (
      <div data-testid="sys-health" className="border border-zinc-800 px-2 py-1.5 flex items-center justify-between">
        <span className="text-zinc-500">Диагностика системы…</span>
        <button onClick={load} className="text-zinc-400 hover:text-white">{busy ? <RefreshCw size={12} className="animate-spin" /> : <RefreshCw size={12} />}</button>
      </div>
    );
  }

  const ok = d.ok;
  return (
    <div data-testid="sys-health" className={`border px-2 py-1.5 ${ok ? GREEN : YELLOW}`}>
      <div className="flex items-center justify-between gap-2">
        <span data-testid="sys-health-status" className="flex items-center gap-1 font-semibold">
          <Activity size={12} /> {ok ? "Система в порядке" : `Возможных блокировок: ${d.blockers.length}`}
        </span>
        <button onClick={load} title="Обновить" className="text-zinc-400 hover:text-white">{busy ? <RefreshCw size={12} className="animate-spin" /> : <RefreshCw size={12} />}</button>
      </div>
      {!ok && (
        <ul data-testid="sys-health-blockers" className="mt-1 space-y-0.5 text-zinc-300">
          {d.blockers.map((b) => (
            <li key={b.code} className="flex items-start justify-between gap-2">
              <span>• {b.text}</span>
              {b.fix === "reconnect_pocket" && (
                <button data-testid="sys-health-fix" onClick={fix} disabled={fixing}
                  className="shrink-0 flex items-center gap-1 border border-zinc-600 px-1.5 text-[10px] hover:bg-zinc-800 disabled:opacity-50">
                  <Wrench size={10} /> Исправить
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {fixMsg && <div data-testid="sys-health-fixmsg" className="mt-1 text-zinc-200">{fixMsg}</div>}
      {d.signals_24h?.total > 0 && (
        <div className="mt-1 text-[10px] text-zinc-400">
          Сигналы за 24 ч: {d.signals_24h.total}, распознано {d.signals_24h.parsed}
          {d.signals_24h.top_notes?.length ? ` · ${d.signals_24h.top_notes[0].text} (×${d.signals_24h.top_notes[0].n})` : ""}
        </div>
      )}
      <button onClick={() => onAsk?.("Почему не идут сделки? Дай подробный разбор по моей статистике.")} className="mt-1 text-[10px] underline text-zinc-400 hover:text-white">
        Спросить ИИ подробнее
      </button>
    </div>
  );
}
