import { useCallback, useEffect, useState } from "react";
import { Snowflake } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { api, call, fmt, fmtTime } from "@/lib/api";
import { btnGhost } from "@/components/kit";

const pnl = (v) => (v > 0 ? "text-[#00E676]" : v < 0 ? "text-[#FF3B30]" : "text-zinc-400");
const wr = (x) => (x?.winrate == null ? "—" : `${fmt(x.winrate, 1)}%`);
const pair = (a) => (a ? a.replace("_otc", " OTC") : "");

function Levels({ seg, s, onSave, busy }) {
  const [on, setOn] = useState(String(s.levels.on));
  const [off, setOff] = useState(String(s.levels.off));
  useEffect(() => { setOn(String(s.levels.on)); setOff(String(s.levels.off)); }, [s.levels.on, s.levels.off]);
  const dirty = Number(on) !== s.levels.on || Number(off) !== s.levels.off;
  const box = "h-6 w-14 rounded-sm border border-zinc-800 bg-transparent px-1 text-[11px] font-mono";
  return (
    <span className="inline-flex items-center gap-1">
      порог <input data-testid={`vol-freeze-on-${seg}`} className={box} value={on} inputMode="decimal" disabled={s.levels.source === "auto"} onChange={(e) => setOn(e.target.value)} />
      возобновление <input data-testid={`vol-freeze-off-${seg}`} className={box} value={off} inputMode="decimal" disabled={s.levels.source === "auto"} onChange={(e) => setOff(e.target.value)} />
      {dirty && <Button data-testid={`vol-freeze-save-${seg}`} disabled={busy} onClick={() => onSave(seg, Number(on), Number(off))} className={`${btnGhost} h-6 text-[10px] px-2`}>Сохранить</Button>}
    </span>
  );
}

function Segment({ seg, s, onSave, busy, minAuto }) {
  const frozen = s.state === "frozen";
  const bt = s.backtest;
  return (
    <div data-testid={`vol-freeze-seg-${seg}`} className={`border p-2 text-[11px] font-mono flex flex-col gap-1 ${frozen ? "border-sky-500/60 bg-sky-500/5" : "border-zinc-800"}`}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <b>{s.title}</b>
        <span data-testid={`vol-freeze-state-${seg}`} className={frozen ? "text-sky-400" : "text-[#00E676]"}>
          {frozen ? `❄ заморожено${s.frozen_at ? ` с ${fmtTime(s.frozen_at)}` : ""}${s.low ? ` · ${s.low} из 2 сигналов ≤ ${fmt(s.levels.off)}` : ""}` : "● торгуем"}
        </span>
        <span data-testid={`vol-freeze-value-${seg}`}>
          сейчас {s.last?.ratio != null ? <b className={s.last.ratio >= s.levels.on ? "text-[#FF3B30]" : "text-zinc-100"}>×{fmt(s.last.ratio)}</b> : "—"}
          {s.last?.asset ? <span className="text-zinc-500"> ({pair(s.last.asset)}, {fmtTime(s.last.at)})</span> : null}
        </span>
        <Levels seg={seg} s={s} onSave={onSave} busy={busy} />
        <span className="text-zinc-500">{s.levels.source === "auto" ? "авто" : "вручную"}</span>
      </div>
      <div className="text-zinc-400">
        сделок с замером: {s.trades}{!s.auto_ready ? ` (авто-порог с ${minAuto})` : s.suggestion?.found ? ` · предложение по истории: ${fmt(s.suggestion.on)} / ${fmt(s.suggestion.off)}` : " · по истории порог не улучшает результат"}
      </div>
      {bt && bt.without.trades > 0 && (
        <div data-testid={`vol-freeze-backtest-${seg}`} className="text-zinc-400">
          по истории (порог только по прошлым сделкам): без заморозки {bt.without.trades} сд · WR {wr(bt.without)} · <span className={pnl(bt.without.profit)}>{fmt(bt.without.profit)}</span>
          {" · "}с заморозкой {bt.with.trades} сд · WR {wr(bt.with)} · <span className={pnl(bt.with.profit)}>{fmt(bt.with.profit)}</span> · пропущено {bt.skipped.trades}
        </div>
      )}
    </div>
  );
}

// The existing «пропуск красной зоны» switch (setting red_skip), reworked in place into the volatility freeze.
export default function VolFreeze({ refresh }) {
  const [d, setD] = useState(null);
  const [busy, setBusy] = useState(false);
  const [showCh, setShowCh] = useState(false);
  const load = useCallback(async () => { try { setD((await api.get("/vol-freeze")).data); } catch { /* keep last state */ } }, []);
  useEffect(() => { load(); const t = setInterval(load, 30000); return () => clearInterval(t); }, [load]);
  const put = async (body, ok) => {
    setBusy(true);
    const r = await call(() => api.put("/vol-freeze", body), ok);
    if (r && r !== true) setD(r); else load();
    setBusy(false);
    if (refresh) refresh();
  };
  const toggle = (v) => put({ enabled: v }, v ? "Заморозка по волатильности включена" : "Заморозка по волатильности выключена");
  const saveLevels = (seg, on, off) => put({ levels: { [seg]: { on, off } } }, "Пороги сохранены");
  const series = new Set(d?.series_channels || []);
  const setSeries = (id, v) => {
    const next = new Set(series);
    if (v) next.add(id); else next.delete(id);
    put({ series_channels: [...next] }, v ? "Заморозка будет действовать и на серии этого канала" : "Серии канала больше не замораживаются");
  };
  const sk = d?.skipped;
  return (
    <div data-testid="vol-freeze" className="flex flex-col gap-1.5">
      <div className="flex flex-wrap sm:flex-nowrap items-center gap-2 text-xs">
        <Switch data-testid="red-skip-switch" checked={!!d?.enabled} disabled={busy || !d} onCheckedChange={toggle} className="data-[state=checked]:bg-sky-500" />
        <span className="flex-1 min-w-[200px]"><Snowflake size={12} className="inline mr-1 text-sky-400" />Заморозка по волатильности: если волатильность пары в момент входа ≥ порога (1.0 на графике «Волатильность пары в момент входа»), новые сигналы пропускаются — и виртуально, и реально; открытые сделки не трогаются</span>
      </div>
      <p className="text-[10px] text-zinc-500 leading-snug">
        Торговля возобновляется после {d?.resume_n || 2} сигналов подряд со значением ≤ уровня возобновления (0.8) — чтобы не дёргалось у порога. OTC и не OTC считаются отдельно.
        Сессии Goodtrade (план, первый вход, перекрытия) и перекрытия начатой серии не замораживаются. Каждый пропуск пишется в журнал «Пропущено по волатильности» с гипотетическим результатом.
      </p>
      {d?.enabled && d?.bypassed && <p data-testid="vol-freeze-bypassed" className="text-[11px] text-amber-400">Включено отключение блокировки «Пропуск красной зоны» — заморозка сейчас не действует.</p>}
      {d && d.trades_with_vol === 0 && <p className="text-[11px] text-amber-400">Нет сделок с замером волатильности — заморозке не с чем сравнивать.</p>}
      {d && ["otc", "market"].map((seg) => <Segment key={seg} seg={seg} s={d.segments[seg]} onSave={saveLevels} busy={busy} minAuto={d.auto_min_trades} />)}
      {d && (
        <div className="flex flex-wrap items-center gap-2 text-[11px]">
          <Switch data-testid="vol-freeze-auto-switch" checked={!!d.auto} disabled={busy} onCheckedChange={(v) => put({ auto: v }, v ? "Порог будет пересчитываться автоматически (с 200 сделок)" : "Порог задаётся вручную")} className="scale-75 data-[state=checked]:bg-sky-500" />
          <span>Пересчитывать порог автоматически, когда наберётся {d.auto_min_trades}+ сделок с замером (до этого — вручную)</span>
        </div>
      )}
      {sk && sk.n > 0 && (
        <div data-testid="vol-freeze-skipped" className="text-[11px] font-mono text-zinc-300">
          Пропущено по волатильности: {sk.n}{sk.pending ? ` (ждут результата: ${sk.pending})` : ""} · гипотетически {sk.wins}/{sk.losses} W/L · <span className={pnl(sk.profit)}>{fmt(sk.profit)}</span>
          <span className="text-zinc-500"> {sk.profit < 0 ? "— заморозка сберегла" : sk.profit > 0 ? "— заморозка упустила" : ""}</span>
        </div>
      )}
      {d && d.channels.length > 0 && (
        <div className="text-[11px]">
          <button type="button" data-testid="vol-freeze-series-toggle" className="text-zinc-400 underline decoration-dotted" onClick={() => setShowCh(!showCh)}>
            Замораживать и серии/сессии в канале{series.size ? ` (включено: ${series.size})` : " (по умолчанию — нигде)"}
          </button>
          {showCh && d.channels.map((c) => (
            <div key={c.id} className="flex items-center gap-2 pl-2">
              <Switch data-testid={`vol-freeze-series-${c.id}`} checked={series.has(c.id)} disabled={busy} onCheckedChange={(v) => setSeries(c.id, v)} className="scale-75 data-[state=checked]:bg-[#FF9500]" />
              <span className="truncate">{c.title || c.id}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
