import { useCallback, useEffect, useState } from "react";
import { Bot } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { toast } from "sonner";
import { api, call } from "@/lib/api";
import { TwinSession } from "@/components/TwinSession";

const DIR = { call: "⬆ покупка", put: "⬇ продажа" };
const RES = { win: "✅", loss: "❌", draw: "➖" };
const pct = (v) => (v == null ? "—" : `${v}%`);
const ci = (c) => (c && c[0] != null ? ` (${c[0]}–${c[1]}%)` : "");
const hm = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

function BacktestTable({ bt }) {
  if (bt.running) return <p className="text-[11px] text-zinc-400">Загружаю историю свечей Pocket Option… нажмите ещё раз через минуту.</p>;
  if (bt.error) return <p className="text-[11px] text-[#FF3B30]">{bt.error} · фильтр ≥{bt.min_payout}% · {(bt.pairs || []).map((p) => `${p.pair}: ${p.error}`).join("; ")}</p>;
  const rows = [["Все данные", bt.all], ["1-я половина", bt.first_half], ["2-я половина (вне выборки)", bt.second_half]].filter((r) => r[1]);
  const be = bt.all?.break_even || {};
  return (
    <div data-testid="twin-alex-backtest" className="flex flex-col gap-1 text-[10px] text-zinc-300">
      <div className="text-zinc-400">Фильтр ≥{bt.min_payout}%: {(bt.pairs || []).map((p) => `${p.pair}: ${p.payout == null ? "выплата неизвестна" : `${p.payout}% (${p.payout_source})`}${p.error ? ` — ${p.error}` : ` · ${p.candles || 0} свечей`}`).join(" · ")}</div>
      <table className="w-full font-mono">
        <thead><tr className="text-zinc-500"><th className="text-left">период</th><th>серий</th><th>1-й вход WR</th><th>серии WR</th><th>все 4 минус</th><th>EV/серия</th><th>просадка</th></tr></thead>
        <tbody>
          {rows.map(([name, s]) => (
            <tr key={name}><td>{name}</td><td className="text-center">{s.series}</td><td className="text-center">{pct(s.first_leg_wr)}{ci(s.first_leg_ci)}</td>
              <td className="text-center">{pct(s.series_wr)}</td><td className="text-center">{s.ruin_series} ({pct(s.ruin_rate)})</td>
              <td className="text-center">{s.ev_per_series ?? "—"}</td><td className="text-center">{s.max_drawdown_units}</td></tr>
          ))}
        </tbody>
      </table>
      <p className="text-zinc-500">В ставках первого входа; выплата {Math.round((bt.payout || 0) * 100)}%, ×{bt.multiplier}, до {bt.max_overlaps} перекрытий. Безубыточность: WR одного входа ≥ {be.leg_wr}% (= серии ≥ {be.series_wr}%). Мартингейл не меняет знак ожидания — только риск.</p>
      {bt.note && <p className="text-amber-400">{bt.note}</p>}
    </div>
  );
}

// «ALEXGOODTRADE (двойник)»: virtual signal source trading the trader's video rules; off by default, virtual only.
export function TwinAlex() {
  const [t, setT] = useState(null);
  const [sigs, setSigs] = useState([]);
  const [cmp, setCmp] = useState(null);
  const [open, setOpen] = useState(false);
  const [rules, setRules] = useState("");
  const [bt, setBt] = useState(null);
  const [ask, setAsk] = useState(false);
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    if (document.hidden) return;
    try { setT((await api.get("/twin-alex")).data); } catch (e) { /* keep last state */ }
  }, []);
  useEffect(() => { load(); const i = setInterval(load, 15000); return () => clearInterval(i); }, [load]);
  useEffect(() => {
    if (!open) return;
    api.get("/twin-alex/signals", { params: { limit: 6 } }).then((r) => setSigs(r.data)).catch(() => {});
    api.get("/twin-alex/compare", { params: { hours: 24 } }).then((r) => setCmp(r.data)).catch(() => {});
    api.get("/twin-alex/rules").then((r) => setRules(JSON.stringify(r.data.rules, null, 2))).catch(() => {});
  }, [open, t?.session?.entries]);
  if (!t) return null;
  const put = async (body, msg) => {
    setBusy(true);
    const r = await call(() => api.put("/twin-alex", body), msg);
    if (r) setT(r);
    setBusy(false);
  };
  const real = t.account === "REAL";
  const s = t.session;
  const saveRules = async () => {
    let parsed;
    try { parsed = JSON.parse(rules); } catch (e) { toast.error(`JSON с ошибкой: ${e.message}`); return; }
    const r = await call(() => api.put("/twin-alex/rules", { rules: parsed }), "Правила двойника сохранены");
    if (r) setRules(JSON.stringify(r.rules, null, 2));
  };
  const runBt = async (source) => {
    setBt({ running: true });
    const r = await call(() => api.get("/twin-alex/backtest", { params: { source, pages: 4 } }));
    setBt(r || null);
  };
  return (
    <div data-testid="twin-alex" className={`flex flex-col gap-1 border p-2 text-xs ${t.enabled ? "border-violet-500/50 bg-violet-500/5" : "border-zinc-800"}`}>
      <div className="flex items-center justify-between gap-2">
        <button onClick={() => setOpen(!open)} className="flex min-w-0 items-center gap-1.5 text-left font-semibold text-zinc-200">
          <Bot size={13} /> {t.title}
          <span data-testid="twin-alex-mode" className={`ml-1 rounded-sm border px-1 text-[9px] ${t.virtual_only ? "border-zinc-600 text-zinc-300" : "border-sky-500 text-sky-400"}`}>
            {t.virtual_only ? "только виртуально" : "PO DEMO"}
          </span>
        </button>
        <Switch data-testid="twin-alex-switch" checked={!!t.enabled} disabled={busy} className="scale-75 data-[state=checked]:bg-violet-500"
          onCheckedChange={(v) => put({ enabled: v }, v ? "Двойник ALEXGOODTRADE включён (виртуально)" : "Двойник ALEXGOODTRADE выключен")} />
      </div>
      <div data-testid="twin-alex-health" className={`text-[10px] ${t.health?.ok ? "text-zinc-400" : "text-amber-400"}`}>
        {t.enabled ? (t.health?.note || "ждёт следующей свечи") : "выключен"} · пары: {(t.pairs || []).join(", ")}{t.pairs_auto ? " (авто)" : ""}
        {s && ` · сессия: ${s.active ? "идёт" : "завершена"}, входов ${s.entries}/${t.session_rules?.max_entries}, серий ✅${s.won} ❌${s.lost}${s.end_reason ? ` — ${s.end_reason}` : ""}`}
      </div>
      {open && (
        <div className="flex flex-col gap-2 pt-1">
          <p className="text-[10px] text-zinc-500">
            Торгует сам по правилам из видео трейдера (уровни, тени, коридор, «гора», W) на минутных свечах Pocket Option: вход ровно с новой минуты на 1 мин,
            перекрытия ×{t.series_settings?.multiplier} до {t.series_settings?.max_overlaps} ({t.series_settings?.from}), стратегия и лимиты бота.
            Без живых котировок PO не торгует.
          </p>
          <TwinSession t={t} onChange={setT} />
          <label className="flex items-center justify-between gap-2 text-[10px] text-zinc-400">
            <span>Ставки двойника на PO DEMO {real ? "— запрещено: активен REAL" : t.account ? `(счёт ${t.account})` : "(PO не подключён)"}</span>
            <Switch data-testid="twin-alex-po-demo" checked={!!t.po_demo} disabled={busy || (!t.po_demo && (real || t.account !== "DEMO"))}
              className="scale-75 data-[state=checked]:bg-sky-500" onCheckedChange={(v) => (v ? setAsk(true) : put({ po_demo: false }, "Двойник снова только виртуальный"))} />
          </label>
          {sigs.length > 0 && (
            <div data-testid="twin-alex-cards" className="flex flex-col gap-1">
              <div className="label-x">Что я понял</div>
              {sigs.map((x) => (
                <div key={x.id} className="border border-zinc-800 p-1.5 text-[10px] text-zinc-300">
                  <div>{hm(x.ts)} {x.pair} {DIR[x.direction]}{x.depth ? ` · перекрытие ${x.depth}` : ""} {RES[x.result] || ""}</div>
                  {!x.depth && <div className="text-zinc-400">{x.understood}</div>}
                </div>
              ))}
            </div>
          )}
          {cmp && (
            <div data-testid="twin-alex-compare" className="text-[10px] text-zinc-400">
              Двойник vs трейдер (24 ч): у трейдера {cmp.trader_legs} входов, у двойника {cmp.twin_legs}; та же минута {cmp.same_minute}, та же пара {cmp.same_pair},
              пара+направление {cmp.same_direction}{cmp.agreement_pct != null ? ` (${cmp.agreement_pct}%)` : ""}
            </div>
          )}
          <div className="flex flex-wrap gap-1">
            <Button data-testid="twin-alex-bt-stored" onClick={() => runBt("stored")} className="h-7 rounded-sm border border-zinc-800 bg-transparent px-2 text-[10px] text-zinc-200 hover:bg-zinc-800">Бэктест по сохранённым свечам</Button>
            <Button data-testid="twin-alex-bt-po" onClick={() => runBt("po")} className="h-7 rounded-sm border border-zinc-800 bg-transparent px-2 text-[10px] text-zinc-200 hover:bg-zinc-800">Бэктест по истории PO</Button>
          </div>
          {bt && <BacktestTable bt={bt} />}
          <details>
            <summary className="cursor-pointer text-[10px] text-zinc-400">Правила (JSON) — пороги и новые правила из следующих видео</summary>
            <Textarea data-testid="twin-alex-rules" value={rules} onChange={(e) => setRules(e.target.value)} className="mt-1 min-h-[180px] rounded-sm border-zinc-800 bg-zinc-950 font-mono text-[10px]" />
            <div className="mt-1 flex gap-1">
              <Button data-testid="twin-alex-rules-save" onClick={saveRules} className="h-7 rounded-sm bg-white px-2 text-[10px] text-black hover:bg-zinc-200">Сохранить правила</Button>
              <Button onClick={async () => { const r = await call(() => api.post("/twin-alex/rules/reset"), "Правила по умолчанию"); if (r) setRules(JSON.stringify(r.rules, null, 2)); }}
                className="h-7 rounded-sm border border-zinc-800 bg-transparent px-2 text-[10px] text-zinc-200 hover:bg-zinc-800">По умолчанию</Button>
            </div>
          </details>
        </div>
      )}
      <AlertDialog open={ask} onOpenChange={setAsk}>
        <AlertDialogContent className="rounded-sm bg-zinc-950 border-zinc-800">
          <AlertDialogHeader>
            <AlertDialogTitle>Ставки двойника на PO DEMO?</AlertDialogTitle>
            <AlertDialogDescription data-testid="twin-alex-demo-text">
              Двойник ALEXGOODTRADE будет ставить на текущий счёт Pocket Option <b>DEMO</b> по стратегии и лимитам бота. На REAL двойник не ставит никогда:
              при переключении на REAL или на другой DEMO ставки двойника остановятся до нового подтверждения.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel className="rounded-sm">Отмена</AlertDialogCancel>
            <AlertDialogAction data-testid="twin-alex-demo-confirm" onClick={() => put({ po_demo: true, confirm_demo: true, account: t.account }, "Двойник ставит на PO DEMO")}
              className="rounded-sm bg-sky-500 text-black hover:bg-sky-400">Да, только DEMO</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
