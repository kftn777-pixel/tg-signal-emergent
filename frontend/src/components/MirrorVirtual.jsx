import { useCallback, useEffect, useState } from "react";
import { Copy } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { api, call } from "@/lib/api";

// «Зеркало виртуального счёта»: every signal the virtual account takes is also placed on the switched-on Pocket Option account.
export default function MirrorVirtual({ status }) {
  const [m, setM] = useState(null);
  const [ask, setAsk] = useState(false);
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    try { setM((await api.get("/bot/mirror-virtual")).data); } catch (e) { /* keep last state */ }
  }, []);
  const p = status?.pocket;
  useEffect(() => { load(); const t = setInterval(load, 5000); return () => clearInterval(t); }, [load]);
  useEffect(() => { load(); }, [load, p?.connected, p?.account, p?.is_demo]);

  const account = m?.account || (p?.account === "real" ? "REAL" : p?.account ? "DEMO" : null);
  const real = account === "REAL";
  const on = !!m?.enabled;
  const send = async (enabled, confirm) => {
    setBusy(true);
    const r = await call(() => api.put("/bot/mirror-virtual", { enabled, confirm_real: !!confirm, account: confirm ? account : undefined }),
      enabled ? `Все сигналы идут на счёт ${account || "Pocket Option"}` : "Зеркало виртуального счёта выключено");
    if (r) setM(r); else load();
    setBusy(false);
  };
  const toggle = (v) => (v && real ? setAsk(true) : send(v, false));

  return (
    <div data-testid="mirror-virtual" className={`flex flex-col gap-1.5 border p-2 ${on ? (real ? "border-[#FF3B30]/60 bg-[#FF3B30]/5" : "border-sky-500/50 bg-sky-500/5") : "border-zinc-800"}`}>
      <div className="flex items-center justify-between gap-2">
        <div className="min-w-0">
          <div className="text-sm font-semibold flex items-center gap-1.5"><Copy size={13} /> Все сигналы → торговля, как виртуальный счёт</div>
          <div className="text-[11px] text-zinc-400">Каждый сигнал, который берёт виртуальный счёт, ставится на включённый счёт Pocket Option: та же пара, направление, экспирация, перекрытия; сумма — по стратегии бота</div>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          <span data-testid="mirror-virtual-account" title="Счёт Pocket Option, на который идут сделки"
            className={`px-1.5 py-0.5 text-[10px] font-bold rounded-sm border ${real ? "border-[#FF3B30] text-[#FF3B30]" : account ? "border-zinc-500 text-zinc-200" : "border-zinc-800 text-zinc-500"}`}>
            {account || "—"}{m && !m.connected ? " · не подключён" : ""}
          </span>
          <Switch data-testid="mirror-virtual-switch" checked={on} disabled={busy || !m} onCheckedChange={toggle}
            className={real ? "data-[state=checked]:bg-[#FF3B30]" : "data-[state=checked]:bg-sky-500"} />
        </div>
      </div>
      {on && m?.switch && (
        <p data-testid="mirror-virtual-switch-notice" className="text-[11px] text-amber-400">
          Счёт Pocket Option переключился: {m.switch.from} → {m.switch.to}. {m.needs_confirm ? "" : `Сделки теперь идут на ${m.switch.to}.`}
        </p>
      )}
      {on && m?.needs_confirm && (
        <div className="flex items-center justify-between gap-2">
          <p data-testid="mirror-virtual-needs-confirm" className="text-[11px] text-[#FF3B30]">Включён REAL — зеркало приостановлено до подтверждения (бот работает по обычным правилам).</p>
          <Button data-testid="mirror-virtual-confirm-btn" disabled={busy} onClick={() => setAsk(true)} className="h-7 shrink-0 rounded-sm border border-[#FF3B30] bg-transparent px-2 text-[11px] text-[#FF3B30] hover:bg-red-500/10">Подтвердить REAL</Button>
        </div>
      )}
      {on && m && !m.auto_trade && <p data-testid="mirror-virtual-auto-off" className="text-[11px] text-amber-400">Автоторговля выключена — ставки не отправляются, пока её не включить.</p>}
      {on && <p className="text-[10px] text-zinc-500">Действуют только стратегия бота, «Лимит убытка/день $» и блок после N проигрышей подряд (плюс задержка входа). Фильтры каналов, ИИ, расписания и лимит сделок в день не применяются. Тестовые сессии остаются виртуальными.</p>}
      <AlertDialog open={ask} onOpenChange={setAsk}>
        <AlertDialogContent className="rounded-sm bg-zinc-950 border-zinc-800">
          <AlertDialogHeader>
            <AlertDialogTitle>Торговать на REAL по всем сигналам?</AlertDialogTitle>
            <AlertDialogDescription data-testid="mirror-virtual-real-text">
              Включён счёт Pocket Option: <b className="text-[#FF3B30]">REAL</b>. Каждый входящий сигнал из всех каналов, который берёт виртуальный счёт,
              будет поставлен реальными деньгами по стратегии бота — даже по каналам с выключенными ставками, вне расписаний, ИИ-фильтров и без лимита сделок в день.
              Остановят ставки только «Лимит убытка/день $» и блок после серии проигрышей. Бинарные опционы — высокорисковый инструмент.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel data-testid="mirror-virtual-real-cancel" className="rounded-sm">Отмена</AlertDialogCancel>
            <AlertDialogAction data-testid="mirror-virtual-real-confirm" onClick={() => send(true, true)} className="rounded-sm bg-[#FF3B30] text-black hover:bg-red-400">
              Да, реальные деньги
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
