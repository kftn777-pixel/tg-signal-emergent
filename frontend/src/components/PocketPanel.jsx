import SsidHealth from "@/components/SsidHealth";
import { OpenWalletButton } from "@/components/OpenWalletButton";
import { useEffect, useRef, useState } from "react";
import { Wallet, Plug, Unplug } from "lucide-react";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { toast } from "sonner";
import { api, call, fmt } from "@/lib/api";
import { Panel, Field, StatusDot, inputCls, btnPrimary, btnGhost, btnDanger } from "@/components/kit";

function AccountSwitch({ account, onPick }) {
  return (
    <div className="grid grid-cols-2 border border-zinc-800" data-testid="po-account-switch">
      {["demo", "real"].map((a) => (
        <button
          key={a}
          data-testid={`po-account-${a}`}
          onClick={() => onPick(a)}
          className={`h-8 text-xs font-semibold uppercase tracking-wider transition-colors ${
            account === a ? (a === "real" ? "bg-[#FF3B30] text-black" : "bg-white text-black") : "text-zinc-400 hover:bg-zinc-800"
          }`}
        >
          {a === "demo" ? "Демо" : "Реальный"}
        </button>
      ))}
    </div>
  );
}

export default function PocketPanel({ status, settings, refresh }) {
  const p = status?.pocket || {};
  const [account, setAccount] = useState("demo");
  const synced = useRef(false);
  useEffect(() => {
    if (status && !synced.current) { synced.current = true; setAccount(status.pocket.account || "demo"); }
  }, [status]);
  const [ssid, setSsid] = useState({ demo: "", real: "" });
  const [busy, setBusy] = useState(false);
  const [confirmReal, setConfirmReal] = useState(false);
  const hasSsid = account === "demo" ? settings?.has_po_ssid_demo : settings?.has_po_ssid_real;

  const pick = (a) => (a === "real" && account !== "real" ? setConfirmReal(true) : setAccount(a));

  const saveSsid = async () => {
    const key = account === "demo" ? "po_ssid_demo" : "po_ssid_real";
    await call(() => api.put("/settings", { [key]: ssid[account].trim() }), "SSID сохранён");
    setSsid({ ...ssid, [account]: "" });
    refresh();
  };
  const connect = async () => {
    setBusy(true);
    await call(() => api.post("/pocket/connect", { account }), "Pocket Option подключен");
    setBusy(false);
    refresh();
  };
  const disconnect = async () => {
    await call(() => api.post("/pocket/disconnect"), "Отключено");
    refresh();
  };

  const setDual = async (on) => {
    if (on && !settings?.has_po_ssid_real) return toast.error("Сначала сохраните SSID реального счёта");
    setBusy(true);
    await call(() => api.put("/settings", { po_dual: on }), on ? "DEMO + REAL: ставки на DEMO, REAL ведётся виртуально" : "Режим DEMO + REAL выключен");
    setBusy(false);
    refresh();
  };

  const state = p.connected ? "on" : busy || p.connecting ? "wait" : "off";
  const feed = p.real_feed || {};
  const dualReal = p.connected && p.account === "real";
  return (
    <Panel
      testId="pocket-panel"
      title="Pocket Option"
      icon={Wallet}
      right={
        <div className="flex items-center gap-1.5 text-[11px] text-zinc-300">
          <StatusDot state={state} testId="po-status-dot" />
          <span data-testid="po-status-text">{p.connected ? `Подключено · ${p.account === "real" ? "РЕАЛ" : "ДЕМО"}` : state === "wait" ? "Подключение..." : "Отключено"}</span>
        </div>
      }
    >
      <div className="flex flex-col gap-2">
        <SsidHealth health={status?.ssid_health} />
        <OpenWalletButton onConnected={setAccount} refresh={refresh} />
        {status?.user && !status.user.full_access && (
          <p data-testid="po-no-access" className="text-[11px] text-[#F5A623] border border-amber-500/40 p-2">
            Реальные ставки по сигналам доступны по подписке. Виртуальный демо-счёт работает всегда.
          </p>
        )}
        {p.connected && (
          <div className="border border-zinc-800 p-2 flex items-baseline justify-between">
            <span className="label-x">Баланс</span>
            <span data-testid="po-balance" className="font-mono tabular-nums text-lg">${fmt(p.balance)}</span>
          </div>
        )}
        <AccountSwitch account={account} onPick={pick} />
        <div data-testid="po-dual" className={`border p-2 transition-colors ${p.dual ? "border-amber-500/40 bg-amber-500/5" : "border-zinc-800"}`}>
          <label className="flex items-start gap-2 cursor-pointer">
            <Checkbox data-testid="po-dual-checkbox" checked={!!p.dual} disabled={busy} onCheckedChange={(v) => setDual(!!v)} className="mt-0.5 rounded-sm border-zinc-600 data-[state=checked]:bg-[#F5A623] data-[state=checked]:border-[#F5A623] data-[state=checked]:text-black" />
            <span className="text-[11px] leading-relaxed">
              <span className="font-semibold text-zinc-100">DEMO + REAL одновременно</span>
              <span className="block text-zinc-400">Ставки идут на DEMO, а REAL-счёт ведётся виртуально по его живым котировкам — без реальных денег. Результат — в карточке «REAL · виртуальная сверка».</span>
            </span>
          </label>
          {p.dual && (
            <div data-testid="po-dual-status" className="mt-1.5 pl-6 text-[11px] font-mono">
              {dualReal ? <span className="text-[#FF3B30]">Бот сейчас подключён к REAL — ставки идут реальными деньгами. Для этого режима подключите DEMO.</span>
                : feed.connected ? <span className="text-[#00E676]">REAL подключён для котировок · ставок на REAL нет</span>
                : feed.connecting ? <span className="text-[#F5A623]">Подключаю REAL для котировок…</span>
                : <span className="text-[#FF9500]">REAL не подключён{feed.error ? ` — ${feed.error}` : ""}. Обновите SSID реального счёта.</span>}
            </div>
          )}
        </div>
        <Field label={`SSID ${account === "demo" ? "демо" : "реального"} счёта ${hasSsid ? "· сохранён" : ""}`}>
          <div className="flex gap-1">
            <Input
              data-testid="po-ssid-input"
              className={inputCls}
              value={ssid[account]}
              onChange={(e) => setSsid({ ...ssid, [account]: e.target.value })}
              placeholder='42["auth",{"session":"...","isDemo":1,...}]'
            />
            <Button data-testid="po-save-ssid-btn" disabled={!ssid[account]} onClick={saveSsid} className={btnGhost}>OK</Button>
          </div>
        </Field>
        {p.connected ? (
          <Button data-testid="po-disconnect-btn" onClick={disconnect} className={btnDanger}><Unplug size={13} className="mr-1" /> Отключить</Button>
        ) : (
          <Button data-testid="po-connect-btn" disabled={busy || !hasSsid} onClick={connect} className={btnPrimary}>
            <Plug size={13} className="mr-1" /> {busy ? "Подключение..." : "Подключить"}
          </Button>
        )}
        {p.error && !p.connected && <p data-testid="po-error" className="text-[11px] text-[#FF9500] break-words">{p.error}</p>}
        <details className="text-[11px] text-zinc-400">
          <summary className="cursor-pointer hover:text-zinc-200">Как получить SSID?</summary>
          <ol className="list-decimal pl-4 mt-1 space-y-0.5">
            <li>Откройте pocketoption.com и войдите (нужный счёт: демо или реальный).</li>
            <li>F12 → Network → фильтр WS → выберите соединение <code>api-…po.market</code> (для демо — <code>demo-api-eu.po.market</code>).</li>
            <li>Во вкладке Messages найдите строку <code>{'42["auth",{"session":…,"isDemo":…,"uid":…,"platform":2}]'}</code>.</li>
            <li data-testid="po-ssid-warning">Строка с <code>{'"sessionToken"'}</code> и <code>{'"currentUrl"'}</code> — это сокет графика, она не подходит.</li>
            <li>Нажмите правой кнопкой → Copy message и вставьте сюда (лишние кавычки и двойные скобки бот уберёт сам).</li>
          </ol>
        </details>
      </div>
      <AlertDialog open={confirmReal} onOpenChange={setConfirmReal}>
        <AlertDialogContent className="rounded-sm bg-zinc-950 border-zinc-800">
          <AlertDialogHeader>
            <AlertDialogTitle>Переключиться на реальный счёт?</AlertDialogTitle>
            <AlertDialogDescription>
              Ставки будут совершаться реальными деньгами автоматически по каждому сигналу. Бинарные опционы — высокорисковый инструмент.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel data-testid="po-real-cancel" className="rounded-sm">Отмена</AlertDialogCancel>
            <AlertDialogAction data-testid="po-real-confirm" onClick={() => setAccount("real")} className="rounded-sm bg-[#FF3B30] text-black hover:bg-red-400">
              Да, реальный счёт
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </Panel>
  );
}
