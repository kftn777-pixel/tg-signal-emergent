import { ReverseSignal } from "@/components/ReverseSignal";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Crosshair } from "lucide-react";
import { Switch } from "@/components/ui/switch";
import { api, call } from "@/lib/api";
import PrioritySelect from "@/components/PrioritySelect";
import { ScheduleButton } from "@/components/ScheduleButton";
import { ExpiryOverride } from "@/components/ExpiryOverride";
import { EntryDelay } from "@/components/EntryDelay";
import { ChannelMartingale } from "@/components/ChannelMartingale";
import { SnapButton } from "@/components/SnapButton";
import { MultInput } from "@/components/MultInput";
import { FocusButton } from "@/components/FocusButton";

function Row({ d, ch, reload }) {
  const c = { ...(ch || {}), id: `own:${d.id}`, title: `Свой: ${d.name}` };
  const patch = async (body, msg) => { if (await call(() => api.put(`/own/channels/${d.id}`, body), msg)) reload(); };
  const setReal = async (v) => {
    if (await call(() => api.put(`/own/signals/${d.id}`, { real: v }), v ? `«${d.name}»: реальные ставки Pocket Option включены` : `«${d.name}»: только внутренний демо-счёт`)) reload();
  };
  return (
    <div data-testid={`own-channel-row-${d.id}`} className="flex flex-wrap items-center gap-x-2 gap-y-1 px-2 py-1.5 text-xs">
      <span className="basis-full flex items-center justify-between">
        <Link to="/own" className="truncate text-zinc-200 hover:text-white">{c.title}</Link>
        <span className="text-[10px]">{d.active ? <span className="text-[#00E676]">мониторинг 24/7</span> : <span className="text-zinc-500">выключен</span>}</span>
      </span>
      <MultInput c={c} onSave={(m) => patch({ mult: m }, "Множитель сохранён")} />
      <PrioritySelect testId={`own-channel-priority-${d.id}`} value={c.priority} onChange={(v) => patch({ priority: v }, "Приоритет сохранён")} />
      <ScheduleButton c={c} onSave={(p) => patch(p, "Расписание сохранено")} />
      <SnapButton c={c} />
      <FocusButton id={c.id} title={c.title} />
      <ExpiryOverride c={c} onSave={(p, msg) => patch(p, msg)} />
      <EntryDelay c={c} testIdPrefix="own-channel" onSave={(p, msg) => patch(p, msg)} />
      <ChannelMartingale c={c} onSave={(p, msg) => patch(p, msg)} />
      <ReverseSignal c={c} onSave={(p, msg) => patch(p, msg)} />
      <label title="Последовательный приём: сигнал не отправляется в терминал и на график, пока не завершится предыдущая экспирация по этому каналу" className="flex items-center gap-1 text-[10px] text-zinc-400">по очереди
        <Switch data-testid={`own-channel-seq-${d.id}`} checked={!!c.sequential} onCheckedChange={(v) => patch({ sequential: v }, v ? "Последовательный приём включён" : "Последовательный приём выключен")} className="scale-75 data-[state=checked]:bg-[#00B8D4]" />
      </label>
      <label className="flex items-center gap-1 text-[10px] text-zinc-400">PO
        <Switch data-testid={`own-channel-real-${d.id}`} checked={!!d.real} onCheckedChange={setReal} className="scale-75 data-[state=checked]:bg-[#00E676]" />
      </label>
    </div>
  );
}

export function OwnChannelsList() {
  const [rows, setRows] = useState(null);
  const [chs, setChs] = useState([]);
  const load = () => {
    api.get("/own/signals").then((r) => setRows(r.data)).catch(() => setRows([]));
    api.get("/own/channels").then((r) => setChs(r.data)).catch(() => {});
  };
  useEffect(() => { load(); }, []);
  if (!rows?.length) return null;
  return (
    <div data-testid="own-channels-list" className="flex flex-col gap-1">
      <div className="label-x flex items-center gap-1"><Crosshair size={11} /> Свои сигналы — торговля вместе с каналами</div>
      <div className="flex flex-col border border-zinc-800 divide-y divide-zinc-800">
        {rows.map((d) => <Row key={d.id} d={d} ch={chs.find((x) => x.id === `own:${d.id}`)} reload={load} />)}
      </div>
      <p className="text-[10px] text-zinc-500">Множитель, приоритет, расписание, своя экспирация и фильтр по снимкам работают как у каналов Telegram. Реальные ставки — только по «лучшим» парам сигнала, на счёт Pocket Option, выбранный для него (или основной).</p>
    </div>
  );
}
