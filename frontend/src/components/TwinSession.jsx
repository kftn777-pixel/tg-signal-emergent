import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { api, call } from "@/lib/api";

const PAIRS = ["EURHUF_otc", "CADCHF_otc", "EURCHF_otc", "CADJPY_otc"];
const label = (p) => `${p.slice(0, 3)}/${p.slice(3, 6)}`;

function FeedImage({ id }) {
  const [src, setSrc] = useState(null);
  useEffect(() => {
    let url;
    api.get(`/twin-alex/feed/image/${id}`, { responseType: "blob" }).then((r) => { url = URL.createObjectURL(r.data); setSrc(url); }).catch(() => {});
    return () => url && URL.revokeObjectURL(url);
  }, [id]);
  return src ? <img src={src} alt="" className="mt-1 max-h-40 rounded-sm border border-zinc-800" /> : null;
}

// Every-minute session of the twin: start/stop buttons, settings, and the twin's own feed (simulation, display only).
export function TwinSession({ t, onChange }) {
  const m = t.minute || {};
  const [feed, setFeed] = useState([]);
  const [sched, setSched] = useState((m.schedule || []).join(", "));
  const [threshold, setThreshold] = useState(t.min_payout ?? 90);
  const [busy, setBusy] = useState(false);
  const loadFeed = useCallback(() => api.get("/twin-alex/feed", { params: { limit: 20 } }).then((r) => setFeed(r.data)).catch(() => {}), []);
  useEffect(() => { loadFeed(); }, [loadFeed, t.session?.entries, t.session?.active]);
  useEffect(() => { setSched((m.schedule || []).join(", ")); }, [m.schedule?.join(",")]);
  useEffect(() => { setThreshold(t.min_payout ?? 90); }, [t.min_payout]); // eslint-disable-line react-hooks/exhaustive-deps
  const put = async (body, msg) => {
    setBusy(true);
    const r = await call(() => api.put("/twin-alex", body), msg);
    if (r) onChange(r);
    setBusy(false);
  };
  const post = async (path, msg) => {
    setBusy(true);
    const r = await call(() => api.post(path), msg);
    if (r?.note) onChange({ ...t, health: { ...t.health, note: r.note } });
    setBusy(false);
  };
  const s = t.session;
  const pairs = t.pairs || [];
  const toggle = (k, v, on, off) => (
    <label className="flex items-center justify-between gap-2 text-[10px] text-zinc-400">
      <span>{v ? on : off}</span>
      <Switch data-testid={`twin-alex-${k}`} checked={!!v} disabled={busy} className="scale-75 data-[state=checked]:bg-violet-500"
        onCheckedChange={(x) => put({ [k]: x })} />
    </label>
  );
  return (
    <div data-testid="twin-alex-session" className="flex flex-col gap-1 border border-zinc-800 p-1.5">
      <div className="flex flex-wrap items-center gap-1">
        <Button data-testid="twin-alex-session-start" disabled={busy || !t.enabled || s?.active} onClick={() => post("/twin-alex/session/start", "Сессия начнётся со следующей минуты")}
          className="h-7 rounded-sm bg-violet-500 px-2 text-[10px] text-black hover:bg-violet-400">Начать сессию</Button>
        <Button data-testid="twin-alex-session-stop" disabled={busy || !s?.active} onClick={() => post("/twin-alex/session/stop", "Сессия останавливается")}
          className="h-7 rounded-sm border border-zinc-700 bg-transparent px-2 text-[10px] text-zinc-200 hover:bg-zinc-800">Остановить сессию</Button>
        {s?.active && <span className="text-[10px] text-zinc-400">пара {s.pair} · выплата {t.pair_payouts?.[s.pair]?.payout == null ? "—" : `${t.pair_payouts[s.pair].payout}%`} — {s.pair_why}</span>}
      </div>
      {toggle("every_minute", m.every_minute, "Вход каждую минуту внутри сессии", "Старый режим: входы только по правилам, без сессий по кнопке")}
      {m.every_minute && toggle("force_entry", m.force_entry, "Каждую минуту — вход всегда (принудительный, направление по уровню/импульсу)", "Внутри сессии — только при сигнале правил")}
      {toggle("publish_feed", m.publish_feed, "Публиковать сессию в ленту (симуляция, без сделок по ленте)", "Лента двойника выключена")}
      <div className="flex items-center gap-1 text-[10px] text-zinc-400">
        <span>Минимальная выплата PO:</span>
        <input data-testid="twin-alex-min-payout" type="number" min="50" max="100" step="1" value={threshold}
          onChange={(e) => setThreshold(e.target.value)} className="w-14 rounded-sm border border-zinc-700 bg-zinc-950 px-1 text-zinc-200" />
        <Button data-testid="twin-alex-min-payout-save" disabled={busy || threshold === "" || Number(threshold) < 50 || Number(threshold) > 100}
          onClick={() => put({ min_payout: Number(threshold) }, "Порог выплаты сохранён")}
          className="h-6 rounded-sm border border-zinc-700 bg-transparent px-2 text-[10px] text-zinc-200">Сохранить</Button>
        <span>· стоп после {t.max_payout_skips ?? 3} пропусков</span>
      </div>
      <div className="flex flex-wrap items-center gap-1 text-[10px] text-zinc-400">
        <span>Пары:</span>
        {PAIRS.map((p) => (
          <button key={p} data-testid={`twin-alex-pair-${p}`} disabled={busy}
            onClick={() => put({ pairs: pairs.includes(p) ? pairs.filter((x) => x !== p) : [...pairs, p] })}
            className={`rounded-sm border px-1 ${pairs.includes(p) ? "border-violet-500" : "border-zinc-700"} ${t.pair_payouts?.[p]?.payout == null ? "text-zinc-500" : t.pair_payouts[p].payout >= t.min_payout ? "text-emerald-400" : "text-red-400"}`}>{label(p)} {t.pair_payouts?.[p]?.payout == null ? "—" : `${t.pair_payouts[p].payout}%`}</button>
        ))}
        <span className="ml-2">пара сессии:</span>
        <select data-testid="twin-alex-session-pair" value={m.session_pair || ""} disabled={busy} onChange={(e) => put({ session_pair: e.target.value })}
          className="rounded-sm border border-zinc-700 bg-zinc-950 px-1 text-zinc-200">
          <option value="">по рейтингу</option>
          {pairs.map((p) => <option key={p} value={p}>{label(p)}</option>)}
        </select>
      </div>
      <div className="flex items-center gap-1 text-[10px] text-zinc-400">
        <span>Расписание (МСК):</span>
        <input data-testid="twin-alex-schedule" value={sched} onChange={(e) => setSched(e.target.value)} placeholder="пусто = только кнопкой"
          className="min-w-0 flex-1 rounded-sm border border-zinc-700 bg-zinc-950 px-1 text-zinc-200" />
        <Button data-testid="twin-alex-schedule-save" disabled={busy}
          onClick={() => put({ schedule: sched.split(/[ ,;]+/).filter(Boolean) }, "Расписание сохранено")}
          className="h-6 rounded-sm border border-zinc-700 bg-transparent px-2 text-[10px] text-zinc-200 hover:bg-zinc-800">Сохранить</Button>
      </div>
      {feed.length > 0 && (
        <div data-testid="twin-alex-feed" className="flex max-h-72 flex-col gap-1 overflow-y-auto">
          <div className="label-x">Лента двойника · симуляция</div>
          {feed.map((x) => (
            <div key={x.id} className="border border-zinc-800 p-1.5 text-[10px] text-zinc-300">
              <div className="text-zinc-500">{new Date(x.received_at).toLocaleTimeString()} · {x.twin_feed?.kind} · ALEXGOODTRADE (двойник) · симуляция</div>
              {x.text && <div className="whitespace-pre-wrap">{x.text}</div>}
              {x.twin_feed?.understood && <div className="text-zinc-500">Что я понял: {x.twin_feed.understood}</div>}
              {x.twin_feed?.image_id && <FeedImage id={x.twin_feed.image_id} />}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
