import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { History, RefreshCw, ChevronLeft, ChevronRight, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Checkbox } from "@/components/ui/checkbox";
import TopBar from "@/components/TopBar";
import { Panel, btnGhost, inputCls } from "@/components/kit";
import { api, call, errMsg, fmtDate } from "@/lib/api";
import { toast } from "sonner";
import { SignalFix } from "@/components/ChannelAI";
import { LearnedPanel } from "@/components/Understanding";

const PAGE = 50;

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

const STATUS_OPTS = [["", "все статусы"], ...Object.entries(STATUS).map(([v, [l]]) => [v, l])];

function HistoryRow({ s, card, focused, onMarked, onFocus }) {
  const [label, cls] = STATUS[s.status] || [s.status, "text-zinc-400"];
  const p = s.parsed || {};
  return (
    <div data-testid={`history-row-${s.id}`} onClick={onFocus} className={`px-3 py-2 border-b border-zinc-800 hover:bg-zinc-900 ${focused ? "bg-zinc-900" : ""}`}>
      <div className="flex items-center gap-2 flex-wrap text-[11px]">
        <span className="font-mono text-zinc-500 tabular-nums">{fmtDate(s.received_at)}</span>
        <span className="text-zinc-400 truncate max-w-[200px]">{s.channel}</span>
        {p.is_signal && (
          <>
            <span className="font-mono font-semibold">{p.po_asset || p.asset}</span>
            {p.direction === "call" && <span className="text-[10px] font-mono font-semibold text-[#00E676]">▲ ПОКУПКА</span>}
            {p.direction === "put" && <span className="text-[10px] font-mono font-semibold text-[#FF3B30]">▼ ПРОДАЖА</span>}
            {p.expiry_seconds != null && <span className="font-mono text-zinc-400">{p.expiry_seconds}с</span>}
            {p.entry_time && <span className="font-mono text-zinc-400">вход {p.entry_time}</span>}
          </>
        )}
        <span data-testid={`history-status-${s.id}`} className={`ml-auto text-[10px] uppercase tracking-wider font-semibold ${cls}`}>{label}</span>
      </div>
      <p data-no-i18n className="text-[11px] text-zinc-400 mt-1 whitespace-pre-line">{s.text}</p>
      {s.note && <p className="text-[11px] text-zinc-500 mt-0.5 font-mono">{s.note}</p>}
      <SignalFix s={s} card={card} focused={focused} onMarked={onMarked} />
    </div>
  );
}

const fmtSess = (x) => `${fmtDate(x.start)} – ${(x.end || "").slice(11, 16)} UTC · ${x.marked}/${x.count}`;

// Разметка «Что я понял» по прошлым сигналам: фильтры, счётчик, «всё верно» для сессии, клавиши j/k, y/n
function MarkMode({ initialSignal }) {
  const [channels, setChannels] = useState([]);
  const [channel, setChannel] = useState("");
  const [sessions, setSessions] = useState([]);
  const [sess, setSess] = useState("");
  const [unmarked, setUnmarked] = useState(!initialSignal);
  const [signalId, setSignalId] = useState(initialSignal || "");
  const [page, setPage] = useState(0);
  const [d, setD] = useState(null);
  const [focus, setFocus] = useState(0);
  const [busy, setBusy] = useState(false);
  const MP = 30;

  useEffect(() => {
    (async () => {
      try {
        const r = (await api.get("/understanding/channels")).data.channels;
        setChannels(r);
        const gt = r.find((c) => /goodtrade/i.test(c.title)) || r.find((c) => c.session);
        if (gt && !initialSignal) setChannel(gt.id);
      } catch (e) { toast.error(errMsg(e)); }
    })();
  }, [initialSignal]);
  useEffect(() => {
    setSess("");
    if (!channel) { setSessions([]); return; }
    api.get(`/understanding/sessions?channel_id=${encodeURIComponent(channel)}&days=60`).then((r) => setSessions(r.data.sessions)).catch(() => setSessions([]));
  }, [channel]);
  const load = useCallback(async () => {
    const params = new URLSearchParams({ limit: MP, offset: page * MP });
    if (channel) params.set("channel_id", channel);
    if (unmarked) params.set("unmarked", "true");
    if (signalId) params.set("signal_id", signalId);
    const w = sessions.find((x) => x.start === sess);
    if (w) { params.set("start", w.start); params.set("end", w.end); }
    try { setD((await api.get(`/understanding/history?${params}`)).data); setFocus(0); } catch (e) { toast.error(errMsg(e)); }
  }, [channel, unmarked, signalId, sess, sessions, page]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    const h = (e) => {
      if (e.target.closest?.("input, textarea, select")) return;
      if (e.key === "j" || e.key === "ArrowDown") { e.preventDefault(); setFocus((f) => Math.min((d?.items.length || 1) - 1, f + 1)); }
      if (e.key === "k" || e.key === "ArrowUp") { e.preventDefault(); setFocus((f) => Math.max(0, f - 1)); }
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [d]);
  useEffect(() => { document.querySelector(`[data-focus-row="${focus}"]`)?.scrollIntoView({ block: "nearest" }); }, [focus]);
  const onMarked = (i) => (m, before) => {
    setD((x) => (x ? { ...x, marked: x.marked + (before ? 0 : 1), items: x.items.map((it, j) => (j === i ? { ...it, mark: m, signal: { ...it.signal, understanding_mark: m } } : it)) } : x));
    setFocus((f) => Math.min((d?.items.length || 1) - 1, f + 1));
  };
  const bulk = async () => {
    const w = sessions.find((x) => x.start === sess);
    if (!w || !window.confirm(`Отметить «всё верно» все неразмеченные сигналы этой сессии (${w.count - w.marked})? Неверные потом исправьте точечно.`)) return;
    setBusy(true);
    const r = await call(() => api.post("/understanding/bulk-ok", { channel_id: channel, start: w.start, end: w.end }));
    setBusy(false);
    if (r) { toast.success(`Отмечено верно: ${r.marked}`); setUnmarked(false); load(); }
  };
  return (
    <div data-testid="uf-mark-mode" className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2 text-[11px]">
        <select data-testid="uf-filter-channel" value={channel} onChange={(e) => { setPage(0); setSignalId(""); setChannel(e.target.value); }}
          className="h-8 bg-zinc-950 border border-zinc-800 text-xs px-2 max-w-[220px]">
          <option value="">все каналы</option>
          {channels.map((c) => <option key={c.id} value={c.id}>{c.title}</option>)}
        </select>
        <select data-testid="uf-filter-session" value={sess} onChange={(e) => { setPage(0); setSignalId(""); setSess(e.target.value); }} disabled={!channel}
          className="h-8 bg-zinc-950 border border-zinc-800 text-xs px-2 max-w-[300px] disabled:opacity-40">
          <option value="">все сессии</option>
          {sessions.map((x) => <option key={x.start} value={x.start}>{fmtSess(x)}</option>)}
        </select>
        <label className="flex items-center gap-1"><Checkbox data-testid="uf-filter-unmarked" checked={unmarked} onCheckedChange={(v) => { setPage(0); setUnmarked(!!v); }} className="rounded-none h-3.5 w-3.5" /> только неразмеченные</label>
        <Button data-testid="uf-bulk-ok" disabled={!sess || busy} onClick={bulk} className={`${btnGhost} h-7 px-2`}>✅ Всё верно (сессия)</Button>
        <span data-testid="uf-counter" className="font-mono text-zinc-400">размечено {d?.marked ?? 0} из {d?.total_all ?? 0}</span>
        <span className="ml-auto"><LearnedPanel channelId={channel} testId="uf-history-learned" /></span>
      </div>
      <div className="text-[10px] font-mono text-zinc-500">клавиши: j/k или ↓/↑ — следующий/предыдущий, y — ✅ верно, n — ❌ неверно (выбрать поля), Enter — сохранить. Разметка учит понимание и не меняет совершённые сделки и статистику.</div>
      <div data-testid="uf-list" className="-mx-3 max-h-[65vh] overflow-y-auto scroll-thin border-t border-zinc-800">
        {d === null && <div className="p-6 text-center text-xs font-mono text-zinc-500">[ ЗАГРУЗКА... ]</div>}
        {d && d.items.length === 0 && <div className="p-6 text-center text-xs font-mono text-zinc-500">[ ВСЁ РАЗМЕЧЕНО ИЛИ ЗАПИСЕЙ НЕТ ]</div>}
        {(d?.items || []).map((it, i) => (
          <div key={it.signal.id} data-focus-row={i}>
            <HistoryRow s={it.signal} card={it.card} focused={i === focus} onFocus={() => setFocus(i)} onMarked={onMarked(i)} />
          </div>
        ))}
      </div>
      <div className="flex items-center justify-between text-[11px] font-mono text-zinc-500">
        <span data-testid="uf-page-info">страница {page + 1} · найдено {d?.total ?? 0}</span>
        <div className="flex gap-2">
          <Button data-testid="uf-prev" disabled={page === 0} onClick={() => setPage((p) => Math.max(0, p - 1))} className={`${btnGhost} h-7 px-2 disabled:opacity-40`}><ChevronLeft size={12} /> Назад</Button>
          <Button data-testid="uf-next" disabled={!d || (page + 1) * MP >= d.total} onClick={() => setPage((p) => p + 1)} className={`${btnGhost} h-7 px-2 disabled:opacity-40`}>Ещё <ChevronRight size={12} /></Button>
        </div>
      </div>
    </div>
  );
}

export default function SignalHistoryPage() {
  const [params] = useSearchParams();
  const [markMode, setMarkMode] = useState(!!params.get("mark"));
  const [rows, setRows] = useState(null);
  const [page, setPage] = useState(0);
  const [status, setStatus] = useState("");
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    try {
      const params = new URLSearchParams({ limit: PAGE, offset: page * PAGE });
      if (status) params.set("status", status);
      if (query) params.set("q", query);
      const data = (await api.get(`/signals?${params}`)).data;
      setRows(data);
      setError(null);
    } catch (e) {
      setError(errMsg(e));
      setRows([]);
    }
  }, [page, status, query]);

  useEffect(() => { load(); }, [load]);

  const submit = (e) => { e.preventDefault(); setPage(0); setQuery(q.trim()); };

  return (
    <div className="w-full min-h-screen bg-zinc-950 p-4 lg:p-6 text-zinc-100">
      <TopBar />
      <Panel testId="history-panel" title="История сигналов" icon={History}
        right={<div className="flex items-center gap-2">
          <Button data-testid="history-mark-mode" onClick={() => setMarkMode((m) => !m)} className={`${markMode ? "bg-white text-black hover:bg-zinc-200" : btnGhost} h-7 px-2 rounded-sm text-xs`}>🧠 Разметка «Что я понял»</Button>
          {!markMode && <Button data-testid="history-refresh" onClick={load} className={`${btnGhost} h-7 px-2`}><RefreshCw size={12} className="mr-1" />Обновить</Button>}
        </div>}>
        {markMode ? <MarkMode initialSignal={params.get("mark") || ""} /> : <>
        <div className="flex flex-wrap gap-2 mb-3">
          <select data-testid="history-filter-status" value={status}
            onChange={(e) => { setPage(0); setStatus(e.target.value); }}
            className="h-8 bg-zinc-950 border border-zinc-800 text-xs px-2">
            {STATUS_OPTS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
          <form onSubmit={submit} className="flex gap-2 flex-1 min-w-[220px]">
            <div className="relative flex-1">
              <Search size={12} className="absolute left-2 top-1/2 -translate-y-1/2 text-zinc-500" />
              <Input data-testid="history-search" value={q} onChange={(e) => setQ(e.target.value)}
                placeholder="поиск по тексту или каналу" className={`${inputCls} pl-7`} />
            </div>
            <Button type="submit" data-testid="history-search-btn" className={btnGhost}>Найти</Button>
          </form>
        </div>

        {error && <div data-testid="history-error" className="text-[11px] text-[#FF3B30] border border-red-500/40 bg-red-500/5 p-2 mb-2">{error}</div>}

        <div data-testid="history-list" className="-mx-3 max-h-[65vh] overflow-y-auto scroll-thin border-t border-zinc-800">
          {rows === null && <div className="p-6 text-center text-xs font-mono text-zinc-500">[ ЗАГРУЗКА... ]</div>}
          {rows !== null && rows.length === 0 && !error && <div className="p-6 text-center text-xs font-mono text-zinc-500">[ ЗАПИСЕЙ НЕТ ]</div>}
          {(rows || []).map((s) => <HistoryRow key={s.id} s={s} />)}
        </div>

        <div className="flex items-center justify-between mt-3 text-[11px] font-mono text-zinc-500">
          <span data-testid="history-page-info">страница {page + 1}</span>
          <div className="flex gap-2">
            <Button data-testid="history-prev" disabled={page === 0} onClick={() => setPage((p) => Math.max(0, p - 1))}
              className={`${btnGhost} h-7 px-2 disabled:opacity-40`}>
              <ChevronLeft size={12} /> Назад
            </Button>
            <Button data-testid="history-next" disabled={!rows || rows.length < PAGE}
              onClick={() => setPage((p) => p + 1)}
              className={`${btnGhost} h-7 px-2 disabled:opacity-40`}>
              Ещё <ChevronRight size={12} />
            </Button>
          </div>
        </div>
        </>}
      </Panel>
    </div>
  );
}

