import { useState } from "react";
import { Zap, Ban, Play } from "lucide-react";
import { api, call } from "@/lib/api";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { btnPrimary, btnGhost } from "@/components/kit";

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
  const [busy, setBusy] = useState(false);
  const [pick, setPick] = useState(false);
  const run = async (direction) => {
    setPick(false);
    setBusy(true);
    const r = await call(() => api.post("/bot/session-start", { chat_id: String(c.id), direction }), "Первая сделка сессии запущена");
    setBusy(false);
    if (!r) return;
  };
  return (
    <>
      <button data-testid={`tg-channel-session-start-${c.id}`} onClick={() => setPick(true)} disabled={busy} title="Вручную запустить первую сделку сессии по этому каналу"
        className={`${btn} text-[#00E676] hover:text-emerald-300 disabled:text-zinc-600`}>
        {busy ? "..." : <><Play size={11} /> 1-я сделка</>}
      </button>
      {pick && <DirChoice title={`1-я сделка сессии · ${c.title}`} testPrefix="session-start" onPick={run} onClose={() => setPick(false)} />}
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
