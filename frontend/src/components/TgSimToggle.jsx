import { useCallback, useEffect, useState } from "react";
import { FlaskConical } from "lucide-react";
import { Switch } from "@/components/ui/switch";
import { api, call } from "@/lib/api";

const hm = (v) => (v ? new Date(typeof v === "number" ? v * 1000 : v).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "");
const RES = { win: "✅", loss: "❌", draw: "➖" };

// «Симуляция торговли» тестового канала (только админ): ВКЛ — в канале идут сессии в стиле Goodtrade одна за другой, бот торгует по ним виртуально.
export function TgSimToggle() {
  const [t, setT] = useState(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    if (document.hidden) return;
    try { setT((await api.get("/tg-sim/toggle")).data); } catch (e) { if ([401, 403, 404].includes(e?.response?.status)) setT(null); }
  }, []);
  useEffect(() => { load(); const i = setInterval(load, 10000); return () => clearInterval(i); }, [load]);
  if (!t || !t.in_settings) return null;
  const flip = async (v) => {
    setBusy(true);
    const r = await call(() => api.post("/tg-sim/toggle", { enabled: v }),
      v ? "Симуляция торговли включена (только виртуально)" : "Симуляция торговли выключена");
    if (r) setT(r);
    setBusy(false);
  };
  const c = t.current;
  const last = t.last_message;
  return (
    <div data-testid="tg-sim-toggle" className={`flex flex-col gap-1 border p-2 text-xs ${t.enabled ? "border-emerald-500/50 bg-emerald-500/5" : "border-zinc-800"}`}>
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-1.5 font-semibold text-zinc-200">
          <FlaskConical size={13} /> Симуляция торговли · <span className="truncate">{t.title}</span>
          <span className={`ml-1 rounded-sm border px-1 text-[9px] ${t.virtual_only ? "border-zinc-600 text-zinc-300" : "border-amber-500 text-amber-400"}`}>
            {t.virtual_only ? "только виртуально" : "нет «только виртуально»"}
          </span>
        </div>
        <label className="flex items-center gap-1 text-[10px] text-zinc-400">
          <span data-testid="tg-sim-toggle-state" className={t.enabled ? "text-emerald-400" : ""}>{t.enabled ? "ВКЛ" : "ВЫКЛ"}</span>
          <Switch data-testid="tg-sim-toggle-switch" checked={!!t.enabled} disabled={busy} className="scale-75 data-[state=checked]:bg-emerald-500"
            onCheckedChange={flip} />
        </label>
      </div>
      <div data-testid="tg-sim-toggle-status" className="text-[10px] text-zinc-400">
        {t.enabled ? (c?.active ? `идёт сессия #${c.n}: ${c.pair}, вход ${c.first_entry} МСК, серий ✅${c.series_won}/${c.series_done} из ${c.series_target}`
          : `пауза, следующая сессия ~${hm(t.next_session_at)}`) : "выключено — в канал ничего не отправляется"}
        {` · сессий ${t.sessions} · сообщений ${t.messages_sent}`}
        {last && ` · последнее ${hm(last.at)}: ${last.label}`}
      </div>
      {t.enabled && t.legs?.length > 0 && c?.active && (
        <div className="text-[10px] text-zinc-500">{t.legs.map((l) => `${l.minute} ${RES[l.result] || ""}`).join(" · ")}</div>
      )}
      {(t.last_error || (!t.enabled && t.stop_reason && t.stop_reason !== "выключено кнопкой")) && (
        <div data-testid="tg-sim-toggle-note" className="text-[10px] text-amber-400">{t.last_error || t.stop_reason}</div>
      )}
      <p className="text-[10px] text-zinc-500">Посты «трейдера» идут только в этот канал от вашего Telegram; бот торгует по ним виртуально, без ставок Pocket Option (DEMO/REAL) и без зеркала.</p>
    </div>
  );
}
