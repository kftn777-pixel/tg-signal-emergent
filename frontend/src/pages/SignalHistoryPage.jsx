import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { History, RefreshCw, ChevronLeft, ChevronRight, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import TopBar from "@/components/TopBar";
import { Panel, btnGhost, inputCls } from "@/components/kit";
import { api, errMsg, fmtDate } from "@/lib/api";
import { SignalFix } from "@/components/ChannelAI";
import { toast } from "sonner";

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

function HistoryRow({ s }) {
  const [label, cls] = STATUS[s.status] || [s.status, "text-zinc-400"];
  const p = s.parsed || {};
  return (
    <div data-testid={`history-row-${s.id}`} className="px-3 py-2 border-b border-zinc-800 hover:bg-zinc-900">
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
      <SignalFix s={s} />
    </div>
  );
}

export default function SignalHistoryPage() {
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
        right={<Button data-testid="history-refresh" onClick={load} className={`${btnGhost} h-7 px-2`}><RefreshCw size={12} className="mr-1" />Обновить</Button>}>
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
      </Panel>
    </div>
  );
}

