import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api, call } from "@/lib/api";

// Session chart (PO M1 candles with our and the trader's entries/exits) and the entry comparison table, stored in the journal.
// Images load only when a tab is opened (blob through the authenticated API), nothing is fetched for closed rows.

function BlobImage({ path, testId }) {
  const [src, setSrc] = useState(null);
  const [err, setErr] = useState(false);
  useEffect(() => {
    let url;
    setErr(false);
    api.get(path, { responseType: "blob" }).then((r) => { url = URL.createObjectURL(r.data); setSrc(url); }).catch(() => setErr(true));
    return () => url && URL.revokeObjectURL(url);
  }, [path]);
  if (err) return <div className="text-[10px] text-zinc-500">картинка недоступна</div>;
  if (!src) return <div className="text-[10px] text-zinc-500">загрузка…</div>;
  return (
    <a href={src} target="_blank" rel="noreferrer">
      <img data-testid={testId} src={src} alt="" loading="lazy" className="mt-1 w-full max-w-[1200px] rounded-sm border border-zinc-800" />
    </a>
  );
}

const TAB = "text-[10px] border px-1.5 py-0.5 uppercase tracking-wider";

export function SessionReport({ id }) {
  const [tab, setTab] = useState(null);
  const [meta, setMeta] = useState(undefined);
  const [ver, setVer] = useState(0);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => api.get(`/sessions/${id}/table.json`).then((r) => setMeta(r.data.meta)).catch(() => setMeta(null)), [id]);
  const open = (t) => {
    const next = tab === t ? null : t;
    setTab(next);
    if (next && meta === undefined) load();
  };
  const rebuild = async () => {
    setBusy(true);
    const r = await call(() => api.post(`/sessions/${id}/chart`, { send: false }), "График и таблица построены заново");
    if (r) { setMeta(r); setVer((v) => v + 1); }
    setBusy(false);
  };
  const on = (t) => (tab === t ? "border-sky-500/60 text-sky-300" : "border-zinc-700 text-zinc-400 hover:text-zinc-200");
  return (
    <div data-testid={`session-report-${id}`} className="pt-1.5">
      <div className="flex items-center gap-2 flex-wrap">
        <button data-testid={`session-chart-tab-${id}`} onClick={() => open("chart")} className={`${TAB} ${on("chart")}`}>График</button>
        <button data-testid={`session-table-tab-${id}`} onClick={() => open("table")} className={`${TAB} ${on("table")}`}>Таблица сравнения</button>
        {tab && (
          <button data-testid={`session-chart-rebuild-${id}`} onClick={rebuild} disabled={busy} className={`${TAB} border-amber-500/40 text-[#F5A623] disabled:opacity-50`}>
            {busy ? "строю…" : "Построить график заново"}
          </button>
        )}
        {tab && meta?.created_at && <span className="text-[10px] text-zinc-500">построен {new Date(meta.created_at).toLocaleString()}</span>}
      </div>
      {tab && meta === undefined && <div className="text-[10px] text-zinc-500 pt-1">загрузка…</div>}
      {tab && meta === null && <div className="text-[10px] text-zinc-500 pt-1">График этой сессии ещё не построен — нажмите «Построить график заново».</div>}
      {tab && meta?.kpi && <div className="text-[10px] text-zinc-400 pt-1">{meta.kpi}</div>}
      {tab === "chart" && meta && (meta.charts || []).map((c) => (
        <BlobImage key={`${c.n}-${ver}`} testId={`session-chart-img-${id}-${c.n}`} path={`/sessions/${id}/chart.png?n=${c.n}&v=${ver}`} />
      ))}
      {tab === "table" && meta && <BlobImage key={ver} testId={`session-table-img-${id}`} path={`/sessions/${id}/table.png?v=${ver}`} />}
    </div>
  );
}

export function SessionChartSettings() {
  const [cfg, setCfg] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { api.get("/session-chart/settings").then((r) => setCfg(r.data)).catch(() => {}); }, []);
  const put = async (patch) => {
    const r = await call(() => api.put("/session-chart/settings", patch));
    if (r) setCfg(r);
  };
  const backfill = async () => {
    setBusy(true);
    const r = await call(() => api.post("/session-chart/backfill", { n: 5 }));
    if (r) {
      const built = (r.sessions || []).filter((x) => x.status === "построен").length;
      toast.success(`Готово: построено ${built}, уже было ${(r.sessions || []).filter((x) => x.status === "уже есть").length}`);
    }
    setBusy(false);
  };
  if (!cfg) return null;
  return (
    <div data-testid="session-chart-settings" className="flex items-center gap-3 flex-wrap text-[10px] text-zinc-400 mb-2">
      <label className="flex items-center gap-1">
        <input data-testid="session-chart-on" type="checkbox" checked={cfg.session_chart_on} onChange={(e) => put({ session_chart_on: e.target.checked })} />
        график и таблица после сессии
      </label>
      <label className="flex items-center gap-1">
        <input data-testid="session-chart-tg" type="checkbox" checked={cfg.session_chart_tg} disabled={!cfg.session_chart_on} onChange={(e) => put({ session_chart_tg: e.target.checked })} />
        отправлять в Telegram
      </label>
      <button data-testid="session-chart-backfill" onClick={backfill} disabled={busy} className={`${TAB} border-zinc-700 hover:text-zinc-200 disabled:opacity-50`}>
        {busy ? "строю…" : "Построить для последних 5 сессий"}
      </button>
    </div>
  );
}

export function TwinReports() {
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState(null);
  useEffect(() => {
    if (open && rows === null) api.get("/session-chart/reports", { params: { kind: "twin", limit: 10 } }).then((r) => setRows(r.data.reports)).catch(() => setRows([]));
  }, [open, rows]);
  return (
    <div className="border-t border-zinc-800 px-3 py-2">
      <button data-testid="twin-reports-toggle" onClick={() => setOpen(!open)} className="text-[10px] uppercase tracking-wider text-zinc-400 hover:text-zinc-200">
        {open ? "▾" : "▸"} Графики сессий двойника ALEXGOODTRADE
      </button>
      {open && rows?.length === 0 && <div className="text-[10px] text-zinc-500 pt-1">Отчётов двойника пока нет</div>}
      {open && (rows || []).map((r) => (
        <div key={r.id} className="pt-1.5">
          <div className="text-[11px] text-zinc-300">{r.title}</div>
          <SessionReport id={r.id.replace(/^twin:/, "")} />
        </div>
      ))}
    </div>
  );
}
