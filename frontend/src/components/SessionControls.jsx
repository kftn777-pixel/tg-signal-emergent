import { useState } from "react";
import { Zap, Ban, Play } from "lucide-react";
import { api, call } from "@/lib/api";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { btnPrimary, btnGhost, inputCls } from "@/components/kit";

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

export function SessionStartButton({ c }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [asset, setAsset] = useState("");
  const [t, setT] = useState("");
  const [dir, setDir] = useState(null);
  const reset = () => { setOpen(false); setAsset(""); setT(""); setDir(null); };
  const run = async () => {
    setBusy(true);
    const r = await call(() => api.post("/bot/session-start", {
      chat_id: String(c.id), direction: dir,
      asset: asset.trim() || undefined,
      entry_time: /^\d{1,2}[:.]\d{2}$/.test(t.trim()) ? t.trim().replace(".", ":") : undefined,
    }), "Первая сделка сессии запущена");
    setBusy(false);
    if (r) reset();
  };
  const canRun = !!dir;
  return (
    <>
      <button data-testid={`tg-channel-session-start-${c.id}`} onClick={() => setOpen(true)} disabled={busy} title="Вручную запустить первую сделку сессии по этому каналу"
        className={`${btn} text-[#00E676] hover:text-emerald-300 disabled:text-zinc-600`}>
        {busy ? "..." : <><Play size={11} /> 1-я сделка</>}
      </button>
      {open && (
        <Dialog open onOpenChange={(o) => !o && reset()}>
          <DialogContent className="rounded-sm bg-zinc-950 border-zinc-800 max-w-sm" data-testid="session-start-dialog">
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
                <Input data-testid="session-start-time" className={`${inputCls} h-8 text-xs`} value={t} onChange={(e) => setT(e.target.value)} placeholder="14:05" inputMode="numeric" />
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-zinc-400 text-[11px]">Пара (пусто — как объявлено в сессии)</span>
                <Input data-testid="session-start-asset" className={`${inputCls} h-8 text-xs`} value={asset} onChange={(e) => setAsset(e.target.value)} placeholder="EURUSD или EUR/USD OTC" />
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
