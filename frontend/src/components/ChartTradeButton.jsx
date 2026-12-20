import { useCallback, useEffect, useRef, useState } from "react";
import { CandlestickChart } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { api, call, fmtTime, STRATEGY_LABELS } from "@/lib/api";
import { DirBadge } from "@/components/kit";

const ACC = { demo: "DEMO", real: "REAL" };
const expLabel = (s) => (s == null ? "—" : Number(s) >= 60 ? `${Number(s) / 60} мин` : `${s} сек`);

export function stakeText(strategy, k = {}) {
  const mg = `×${k.mg_multiplier ?? "—"}, до ${k.mg_max_steps ?? "—"} шагов`;
  if (strategy === "fixed") return `${k.fixed_amount ?? "—"} $`;
  if (strategy === "percent") return `${k.percent ?? "—"}% баланса`;
  if (strategy === "fixed_martingale") return `${k.fixed_amount ?? "—"} $ ${mg}`;
  if (strategy === "percent_martingale") return `${k.percent ?? "—"}% баланса ${mg}`;
  if (strategy === "martingale") return `${k.mg_base_pct ? `${k.mg_base_pct}% баланса` : `${k.mg_base ?? "—"} $`} ${mg}`;
  return "—";
}

function Outcome({ r }) {
  const cls = r.outcome === "sent" ? "text-[#00E676]" : r.outcome === "pending" ? "text-zinc-300" : "text-amber-400";
  const label = r.outcome === "sent" ? `отправлена · ${ACC[r.account] || r.account} · ${r.amount ?? "—"} $` : r.outcome === "pending" ? "в работе" : "пропущена";
  return (
    <div data-testid="chart-trade-result" className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] font-mono border-t border-zinc-800 py-1">
      <span className="text-zinc-500">{fmtTime(r.opened_at)}</span>
      <span className="text-zinc-100">{r.asset}</span>
      <DirBadge dir={r.direction} />
      <span className="text-zinc-400">{expLabel(r.expiry)}</span>
      <span className={cls}>{label}</span>
      {r.reason && <span className="text-zinc-500 basis-full">{r.reason}</span>}
      {r.bypassed?.length > 0 && <span className="text-zinc-500 basis-full">обойдено: {r.bypassed.join(", ")}</span>}
    </div>
  );
}

export default function ChartTradeButton({ refresh }) {
  const [d, setD] = useState(null);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const load = useCallback(async () => {
    try {
      setD((await api.get("/chart-trade")).data);
    } catch (e) {
      console.error(e);
    }
  }, []);
  useEffect(() => {
    load();
    const t = setInterval(load, 10000);
    return () => clearInterval(t);
  }, [load]);

  const [shown, setShown] = useState([]);
  const on = !!d?.on;
  const live = d?.accounts || [];
  // The dialog keeps the accounts it showed; that exact list is sent, so a switch in between is refused (409).
  const accounts = open ? shown : live;
  const real = accounts.some((a) => a.account === "real");
  const bets = d?.chart_bets || [];
  const send = async (enable) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    const body = enable ? { on: true, accounts: Object.fromEntries(accounts.map((a) => [a.key, a.account])) } : { on: false };
    const r = await call(() => api.post("/chart-trade", body), enable ? "Торговля по графику включена" : "Торговля по графику выключена");
    setOpen(false);
    if (r) { setD(r); refresh?.(); } else { load(); }
    inFlight.current = false;
    setBusy(false);
  };

  return (
    <div data-testid="chart-trade" className="mb-3">
      <Button data-testid="chart-trade-btn" disabled={busy || !d} onClick={() => (on ? send(false) : (setShown(live), setOpen(true)))}
        className={`w-full min-h-14 h-auto py-2 whitespace-normal leading-tight rounded-sm text-white text-lg font-extrabold tracking-wide bg-[#FF3B30] hover:bg-red-600 disabled:opacity-60 ${on ? "ring-2 ring-red-300 dot-pulse" : ""}`}>
        <CandlestickChart size={22} className="mr-2" />
        {busy ? "Отправляю…" : on ? `ТОРГУЮ ПО ГРАФИКУ · ${Object.values(d.armed_accounts || {}).map((v) => ACC[v] || v).join(" + ")} — нажмите, чтобы остановить` : "ТОРГОВАТЬ ПО ГРАФИКУ"}
      </Button>
      {on && d?.account_changed && <p data-testid="chart-trade-account-changed" className="text-[11px] text-[#FF3B30] mt-1">Счёт изменился после подтверждения — ставки не отправляются. Остановите и включите кнопку заново.</p>}
      {on && (
        <div data-testid="chart-trade-results" className="mt-1 border border-red-500/30 bg-red-500/5 px-2 py-1">
          <div className="text-[11px] text-zinc-300">Ставки графика с {fmtTime(d.armed_at)} — каждая уходит в Pocket Option (стратегия «{STRATEGY_LABELS[d.strategy] || d.strategy}», {stakeText(d.strategy, d.stake)})</div>
          {(d.results || []).length === 0 ? <div className="text-[11px] text-zinc-500 py-1">Пока новых ставок графика нет — жду сигнал</div> : d.results.map((r, i) => <Outcome key={`${r.id}-${i}`} r={r} />)}
        </div>
      )}
      <AlertDialog open={open} onOpenChange={(v) => !busy && setOpen(v)}>
        <AlertDialogContent data-testid="chart-trade-dialog" className="rounded-sm bg-zinc-950 border-zinc-800 max-h-[90vh] overflow-y-auto">
          <AlertDialogHeader>
            <AlertDialogTitle>Торговать по графику?</AlertDialogTitle>
            <AlertDialogDescription asChild>
              <div className="flex flex-col gap-2 text-xs text-zinc-300">
                <div data-testid="chart-trade-accounts" className={`border p-2 ${real ? "border-red-500/60 bg-red-500/10" : "border-zinc-800"}`}>
                  <div className="label-x mb-1">Счёт (не переключается)</div>
                  {accounts.map((a) => (
                    <div key={a.key} className="font-mono">{a.name}: <b className={a.account === "real" ? "text-[#FF3B30]" : "text-[#00E676]"}>{ACC[a.account] || a.account}</b>{a.connected === false ? " · не подключён" : ""}</div>
                  ))}
                  {real && <div className="text-[#FF3B30] font-semibold mt-1">РЕАЛЬНЫЕ ДЕНЬГИ: каждая ставка графика будет поставлена на REAL.</div>}
                </div>
                <div data-testid="chart-trade-strategy">Стратегия (из «Управление ботом»): <b>{STRATEGY_LABELS[d?.strategy] || d?.strategy}</b> · {stakeText(d?.strategy, d?.stake)}</div>
                <div>Лимиты остаются: {d?.stake?.max_trades_per_day ?? "—"} сделок/день, убыток/день {d?.stake?.max_daily_loss ?? "—"} $.</div>
                <div data-testid="chart-trade-bets">
                  <div>Последние ставки графика: <b>{bets.length}</b>{d?.open_bets ? ` (открыто сейчас: ${d.open_bets} — они уже идут и в бот не отправляются)` : ""}</div>
                  {bets.map((b, i) => (
                    <div key={`${b.id}-${i}`} className="flex items-center gap-2 font-mono text-[11px]">
                      <span className="text-zinc-500">{fmtTime(b.opened_at)}</span><span>{b.asset}</span><DirBadge dir={b.direction} /><span className="text-zinc-400">{expLabel(b.expiry)}</span>
                    </div>
                  ))}
                </div>
                <div>С момента нажатия каждая новая ставка графика уходит в бота с той же парой, направлением, временем входа и экспирацией.</div>
                <div className="text-zinc-400">Обходятся: {(d?.bypassed || []).join(", ")}.</div>
                <div className="text-zinc-400">Остаются: {(d?.kept || []).join(", ")}.</div>
                {!d?.auto_trade && <div data-testid="chart-trade-auto-off" className="text-amber-400">Автоторговля выключена — включите её в «Управление ботом», кнопка её не включает.</div>}
              </div>
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel data-testid="chart-trade-cancel" disabled={busy} className="rounded-sm">Отмена</AlertDialogCancel>
            <Button data-testid="chart-trade-confirm" disabled={busy || !d?.auto_trade} onClick={() => send(true)} className="rounded-sm bg-[#FF3B30] text-white hover:bg-red-600 font-semibold">
              {busy ? "Отправляю…" : `Да, торговать по графику (${accounts.map((a) => ACC[a.account] || a.account).join(" + ")})`}
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
