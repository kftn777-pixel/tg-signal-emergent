import { useEffect, useState } from "react";
import { Zap, Ban, Play } from "lucide-react";
import { api, call } from "@/lib/api";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { Input } from "@/components/ui/input";
import { btnPrimary, btnGhost, inputCls } from "@/components/kit";

const EXP_PRESETS = [[5, "5 с"], [15, "15 с"], [30, "30 с"], [60, "1 мин"], [120, "2 мин"], [180, "3 мин"], [300, "5 мин"], [600, "10 мин"], [900, "15 мин"], [1800, "30 мин"], [3600, "1 ч"]];

const btn = "text-[10px] border border-zinc-800 px-1 h-6 inline-flex items-center gap-1";

function DirChoice({ onPick, onClose, title, testPrefix }) {
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="rounded-sm bg-zinc-950 border-zinc-800 max-w-sm" data-testid={`${testPrefix}-dialog`}>
        <DialogHeader><DialogTitle>{title}</DialogTitle></DialogHeader>
        <div className="flex gap-2">
          <Button data-testid={`${testPrefix}-call`} onClick={() => onPick("call")} className={`${btnPrimary} flex-1`}>▲ Покупка</Button>
          <Button data-testid={`${testPrefix}-put`} onClick={() => onPick("put")} className={`${btnPrimary} flex-1`}>▼ Продажа</Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

export function SessionStartButton({ c, onAutoChange }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [asset, setAsset] = useState("");
  const [t, setT] = useState("");
  const [dir, setDir] = useState(null);
  const [expMin, setExpMin] = useState("");
  const [expSec, setExpSec] = useState("");
  const [amount, setAmount] = useState("");
  const [otc, setOtc] = useState("auto");
  const [previewKey, setPreviewKey] = useState("");
  const reset = () => { setOpen(false); setAsset(""); setT(""); setDir(null); setExpMin(""); setExpSec(""); setAmount(""); setOtc("auto"); setPreviewKey(""); };
  const expiry = (parseInt(expMin, 10) || 0) * 60 + (parseInt(expSec, 10) || 0);
  const setExp = (sec) => { setExpMin(sec >= 60 ? String(Math.floor(sec / 60)) : ""); setExpSec(sec % 60 ? String(sec % 60) : ""); };
  const amt = parseFloat(amount.replace(",", "."));
  const timeOk = !t.trim() || /^\d{1,2}[:.]\d{2}$/.test(t.trim());
  const expOk = !expiry || (expiry >= 5 && expiry <= 14400);
  const amtOk = !amount.trim() || (amt >= 1 && amt <= 100000);
  const run = async () => {
    setBusy(true);
    const r = await call(() => api.post("/bot/session-start", {
      chat_id: String(c.id), direction: dir,
      asset: asset.trim() || undefined,
      entry_time: t.trim() ? t.trim().replace(".", ":") : undefined,
      expiry_seconds: expiry || undefined,
      amount: amount.trim() ? amt : undefined,
      otc: otc === "auto" ? undefined : otc === "yes",
    }), "Первая сделка сессии запущена");
    setBusy(false);
    if (r) reset();
  };
  const canRun = !!dir && timeOk && expOk && amtOk;
  useEffect(() => {
    if (!open) return undefined;
    let active = true;
    const load = async () => {
      const r = await api.get(`/bot/session-preview?chat_id=${encodeURIComponent(c.id)}`).catch(() => null);
      if (!active || !r?.data?.session_active) return;
      const p = r.data;
      const key = [p.signal_id || "session", p.asset, p.otc, p.direction, p.entry_time, p.expiry_seconds].join("|");
      if (key === previewKey) return;
      setPreviewKey(key);
      setAsset(p.asset || "");
      setOtc(p.otc == null ? "auto" : p.otc ? "yes" : "no");
      setDir(p.direction || null);
      setT(p.entry_time || "");
      setExp(p.expiry_seconds || 0);
    };
    load();
    const timer = window.setInterval(load, 3000);
    return () => { active = false; window.clearInterval(timer); };
  }, [open, c.id, previewKey]);
  return (
    <>
      <label className="inline-flex items-center gap-1 text-[10px] text-zinc-400" title="Начинать первую сделку автоматически по сигналам канала">
        <Switch data-testid={`tg-channel-session-auto-${c.id}`} checked={!!c.session_auto} onCheckedChange={onAutoChange} className="scale-75 data-[state=checked]:bg-[#00E676]" />
        Автомат
      </label>
      <button data-testid={`tg-channel-session-start-${c.id}`} onClick={() => setOpen(true)} disabled={busy} title="Вручную запустить первую сделку сессии по этому каналу"
        className={`${btn} text-[#00E676] hover:text-emerald-300 disabled:text-zinc-600`}>
        {busy ? "..." : <><Play size={11} /> 1-я сделка</>}
      </button>
      {open && (
        <Dialog open onOpenChange={(o) => !o && reset()}>
          <DialogContent className="rounded-sm bg-zinc-950 border-zinc-800 max-w-sm max-h-[90vh] overflow-y-auto" data-testid="session-start-dialog">
            <DialogHeader><DialogTitle>1-я сделка сессии · {c.title}</DialogTitle></DialogHeader>
            <div className="flex flex-col gap-2 text-xs">
              <div className="flex flex-col gap-1">
                <span className="text-zinc-400 text-[11px]">Направление</span>
                <div className="flex gap-2">
                  <Button data-testid="session-start-call" onClick={() => setDir("call")} className={`flex-1 ${dir === "call" ? btnPrimary : btnGhost}`}>▲ Покупка</Button>
                  <Button data-testid="session-start-put" onClick={() => setDir("put")} className={`flex-1 ${dir === "put" ? btnPrimary : btnGhost}`}>▼ Продажа</Button>
                </div>
              </div>
              <label className="flex flex-col gap-1">
                <span className="text-zinc-400 text-[11px]">Время входа (пусто — сейчас)</span>
                <Input data-testid="session-start-time" className={`${inputCls} h-8 text-xs ${timeOk ? "" : "border-red-500"}`} value={t} onChange={(e) => setT(e.target.value)} placeholder="14:05" inputMode="numeric" />
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-zinc-400 text-[11px]">Пара (пусто — как объявлено в сессии)</span>
                <Input data-testid="session-start-asset" className={`${inputCls} h-8 text-xs`} value={asset} onChange={(e) => setAsset(e.target.value)} placeholder="EURUSD или EUR/USD OTC" />
              </label>
              <div className="flex flex-col gap-1">
                <span className="text-zinc-400 text-[11px]">OTC</span>
                <div className="flex gap-2">
                  {[["auto", "Как в сессии"], ["yes", "OTC"], ["no", "Биржа"]].map(([v, l]) => (
                    <Button key={v} data-testid={`session-start-otc-${v}`} onClick={() => setOtc(v)} className={`flex-1 h-7 text-[11px] ${otc === v ? btnPrimary : btnGhost}`}>{l}</Button>
                  ))}
                </div>
              </div>
              <div className="flex flex-col gap-1">
                <span className="text-zinc-400 text-[11px]">Период экспирации (пусто — из настроек канала)</span>
                <div className="flex flex-wrap gap-1">
                  {EXP_PRESETS.map(([sec, label]) => (
                    <button key={sec} type="button" data-testid={`session-start-exp-${sec}`} onClick={() => setExp(sec)}
                      className={`h-6 px-2 text-[10px] border transition-colors ${expiry === sec ? "border-[#00E676] text-[#00E676]" : "border-zinc-800 text-zinc-400 hover:text-zinc-200"}`}>
                      {label}
                    </button>
                  ))}
                  {expiry > 0 && (
                    <button type="button" data-testid="session-start-exp-clear" onClick={() => setExp(0)} className="h-6 px-2 text-[10px] border border-zinc-800 text-zinc-500 hover:text-zinc-200">сброс</button>
                  )}
                </div>
                <div className="flex gap-2 items-center">
                  <Input data-testid="session-start-exp-min" className={`${inputCls} h-8 text-xs ${expOk ? "" : "border-red-500"}`} value={expMin} onChange={(e) => setExpMin(e.target.value.replace(/\D/g, ""))} placeholder="мин" inputMode="numeric" />
                  <span className="text-zinc-500">:</span>
                  <Input data-testid="session-start-exp-sec" className={`${inputCls} h-8 text-xs ${expOk ? "" : "border-red-500"}`} value={expSec} onChange={(e) => setExpSec(e.target.value.replace(/\D/g, ""))} placeholder="сек" inputMode="numeric" />
                </div>
                {!expOk && <span className="text-red-400 text-[10px]">От 5 секунд до 4 часов</span>}
              </div>
              <label className="flex flex-col gap-1">
                <span className="text-zinc-400 text-[11px]">Сумма ставки, $ (пусто — по стратегии/мартингейлу)</span>
                <Input data-testid="session-start-amount" className={`${inputCls} h-8 text-xs ${amtOk ? "" : "border-red-500"}`} value={amount} onChange={(e) => setAmount(e.target.value)} placeholder="10" inputMode="decimal" />
              </label>
              <Button data-testid="session-start-run" disabled={!canRun || busy} onClick={run} className={`${btnPrimary} h-auto min-h-8 whitespace-normal`}>
                {busy ? "Запускаю..." : "Запустить сделку"}
              </Button>
            </div>
          </DialogContent>
        </Dialog>
      )}
    </>
  );
}

export function PlanOverrideButtons({ s, onDone }) {
  const [busy, setBusy] = useState(false);
  const [pick, setPick] = useState(false);
  const chatId = String(s.channel_id ?? "");
  const p = s.parsed || {};
  const run = async (action, direction) => {
    setPick(false);
    setBusy(true);
    const r = await call(() => api.post("/bot/plan-override", { chat_id: chatId, action, direction }), action === "cancel" ? "Вход отменён" : "Вход направлен вручную");
    setBusy(false);
    onDone?.(r);
  };
  return (
    <span className="inline-flex items-center gap-1 align-middle">
      <button data-testid={`plan-force-${s.id}`} onClick={() => setPick(true)} disabled={busy} title="Задать направление входа вручную, не дожидаясь закрытия свечи"
        className={`${btn} text-[#F5A623] hover:text-amber-300 disabled:text-zinc-600`}>
        <Zap size={11} /> Форс
      </button>
      <button data-testid={`plan-cancel-${s.id}`} onClick={() => run("cancel")} disabled={busy} title="Отменить запланированный вход"
        className={`${btn} text-[#FF3B30] hover:text-red-400 disabled:text-zinc-600`}>
        <Ban size={11} /> Отмена
      </button>
      {pick && <DirChoice title="Направление входа (форс)" testPrefix="plan-force" onPick={(d) => run("force", d)} onClose={() => setPick(false)} />}
    </span>
  );
}
