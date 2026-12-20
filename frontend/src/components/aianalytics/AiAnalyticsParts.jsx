import { GitCompare, TrendingUp, Lightbulb, History } from "lucide-react";
import { Panel } from "@/components/kit";
import { fmtDate } from "@/lib/api";
import { Switch } from "@/components/ui/switch";

const RES = { win: "плюс", loss: "минус", draw: "ничья" };
const money = (v) => (v == null ? "—" : `${v > 0 ? "+" : ""}${Number(v).toFixed(2)}$`);
const pc = (v) => (v == null ? "—" : `${v}%`);
const tone = (v) => (v > 0 ? "text-[#00E676]" : v < 0 ? "text-[#FF3B30]" : "text-zinc-400");

function divLabel(k) {
  if (k === "same") return "итог совпал";
  if (k === "not_opened") return "сделка не открыта у брокера";
  if (k === "no_virtual") return "нет виртуальной пары";
  const m = k.match(/^virt_(\w+)_real_(\w+)$/);
  return m ? `виртуально ${RES[m[1]] || m[1]}, у брокера ${RES[m[2]] || m[2]}` : k;
}

function AccountBlock({ name, d }) {
  const total = Object.values(d || {}).reduce((a, b) => a + b, 0);
  const diff = total - (d?.same || 0) - (d?.no_virtual || 0);
  return (
    <div data-testid={`ai-acc-${name}`} className="border border-zinc-800 p-2">
      <div className="flex justify-between text-[11px] mb-1">
        <span className="font-semibold text-zinc-200">{name.toUpperCase()} против виртуальных</span>
        <span className={`font-mono ${diff ? "text-[#F5A623]" : "text-zinc-500"}`}>{total ? `расхождений ${diff} из ${total}` : "нет сделок"}</span>
      </div>
      {Object.entries(d || {}).sort((a, b) => b[1] - a[1]).map(([k, n]) => (
        <div key={k} className="flex justify-between text-[11px] font-mono text-zinc-400">
          <span className={k === "same" ? "text-zinc-300" : "text-amber-200"}>{divLabel(k)}</span><span className="tabular-nums">{n}</span>
        </div>
      ))}
    </div>
  );
}

export function Divergence({ r }) {
  const st = r.stats;
  return (
    <Panel testId="ai-divergence" title="DEMO / REAL против виртуальных" icon={GitCompare}>
      {r.summary && <p className="text-xs text-zinc-200 mb-3 leading-relaxed">{r.summary}</p>}
      <div className="grid gap-2 md:grid-cols-2 mb-3">
        <AccountBlock name="demo" d={st.accounts?.demo} />
        <AccountBlock name="real" d={st.accounts?.real} />
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] font-mono text-zinc-400 mb-3">
        <span>задержка входа при совпадении: {st.lag_median?.same_result ?? "—"} с</span>
        <span>при расхождении: {st.lag_median?.different_result ?? "—"} с</span>
        <span>разница выплаты: {st.payout_gap_median ?? "—"} п.п.</span>
      </div>
      {r.divergence_reasons?.length > 0 && (
        <div className="space-y-1.5 mb-3">
          <div className="label-x">Причины расхождения</div>
          {r.divergence_reasons.map((x, i) => (
            <div key={i} className="border-l-2 border-amber-500/60 pl-2 text-[11px]">
              <div className="text-zinc-200">{x.title}{x.share != null && <span className="text-amber-300 font-mono"> · {x.share}%</span>}</div>
              <div className="text-zinc-400">{x.detail}</div>
            </div>
          ))}
        </div>
      )}
      {r.hints?.length > 0 && (
        <div className="border border-amber-500/30 bg-amber-500/5 p-2">
          <div className="flex items-center gap-1 text-[11px] text-amber-200 mb-1"><Lightbulb size={11} /> Подсказки ИИ</div>
          <ul className="list-disc pl-4 space-y-0.5 text-[11px] text-zinc-300">{r.hints.map((h, i) => <li key={i}>{h}</li>)}</ul>
        </div>
      )}
      {st.not_opened?.length > 0 && (
        <div className="mt-3">
          <div className="label-x mb-1">Почему сделки не открылись у брокера</div>
          {st.not_opened.map((x) => (
            <div key={x.reason} className="flex justify-between gap-2 text-[11px] font-mono text-zinc-400"><span className="truncate">{x.reason}</span>{x.n}</div>
          ))}
        </div>
      )}
    </Panel>
  );
}

export function Stable({ r }) {
  const rows = r.stats.channels || [];
  const why = Object.fromEntries((r.stable || []).filter((x) => !x.asset).map((x) => [String(x.channel_id), x.why]));
  return (
    <Panel testId="ai-stable" title="Устойчивость каналов (DEMO + REAL)" icon={TrendingUp}>
      <div className="-mx-3 -mb-3 overflow-x-auto">
        <table className="w-full text-[11px] font-mono">
          <thead className="text-zinc-500 text-left">
            <tr className="border-b border-zinc-800">
              <th className="px-3 py-1.5 font-normal">Канал</th><th className="px-2 font-normal">Сделок</th><th className="px-2 font-normal">WR</th>
              <th className="px-2 font-normal">Прибыль</th><th className="px-2 font-normal">Дней в плюсе</th><th className="px-2 font-normal">Просадка</th><th className="px-2 font-normal">Реал</th>
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {rows.length === 0 && <tr><td colSpan={7} className="px-3 py-3 text-zinc-500">[ НЕТ ЗАКРЫТЫХ СДЕЛОК ]</td></tr>}
            {rows.map((c) => (
              <tr key={c.channel_id} data-testid={`ai-stable-${c.channel_id}`} className="border-b border-zinc-900 hover:bg-zinc-900/60 transition-colors">
                <td className="px-3 py-1.5 max-w-[240px]">
                  <div className="truncate text-zinc-200 font-sans">{c.channel || c.channel_id}</div>
                  {why[c.channel_id] && <div className="text-amber-200/80 font-sans whitespace-normal">{why[c.channel_id]}</div>}
                </td>
                <td className="px-2">{c.n}</td><td className="px-2">{pc(c.wr)}</td>
                <td className={`px-2 ${tone(c.profit)}`}>{money(c.profit)}</td><td className="px-2">{pc(c.pos_days_pct)}</td>
                <td className="px-2 text-zinc-400">{c.max_dd}$</td><td className="px-2">{c.real_on === false ? <span className="text-zinc-500">выкл</span> : <span className="text-[#00E676]">вкл</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}

const KEY_RU = { real: "реальные ставки", mult: "множитель ставки", sequential: "последовательный приём", exp_override: "своя экспирация", exp_override_s: "экспирация (сек)", entry_delay: "коррекция точки виртуального входа", entry_delay_s: "коррекция точки виртуального входа (сек)", entry_delay_auto: "авто-коррекция точки входа", blocked_assets: "блокировка пары", parse_mode: "режим распознавания", priority: "приоритет входа", preset_enabled: "профиль настроек", mg_own: "свой мартингейл", mg_pct: "мартингейл %", mg_mult: "множитель мартингейла", snap_guard: "снимок графика", candle_sync: "сверка свечей", ocr_reconcile: "сверка с OCR", bot_listen: "дубль ботом", auto_trade: "автоторговля", vol_filter: "фильтр волатильности", red_skip: "пропуск красной зоны", po_dual: "DEMO+REAL одновременно", strategy: "стратегия", mg_multiplier: "множитель мартингейла", mg_max_steps: "шагов мартингейла", fixed_amount: "фикс. ставка", percent: "% от баланса", mg_base: "база мартингейла", default_expiry: "экспирация по умолчанию", auto_disable_wr: "авто-отключение WR", auto_disable_min: "авто-отключение (сделок)", max_trades_per_day: "лимит сделок в день", max_daily_loss: "лимит убытка в день", virtual_payout: "выплата (виртуал)", signal_tz: "часовой пояс" };
const VERDICT = { up: ["▲", "text-[#00E676]"], down: ["▼", "text-[#FF3B30]"], flat: ["→", "text-zinc-400"] };
const val = (v) => (v === true ? "вкл" : v === false ? "выкл" : v == null ? "—" : String(v));

export function SettingsHistory({ marks }) {
  return (
    <Panel testId="ai-settings-history" title="История включений и выключений настроек" icon={History}>
      <p className="text-[11px] text-zinc-400 leading-snug mb-2">Каждое изменение настроек системы и каналов сравнивается с результатом сделок за 3 дня до и 3 дня после изменения: стрелка — объективная оценка влияния (винрейт и прибыль).</p>
      <div className="-mx-3 -mb-3 overflow-x-auto">
        <table className="w-full text-[11px] font-mono">
          <thead className="text-zinc-500 text-left">
            <tr className="border-b border-zinc-800">
              <th className="px-3 py-1.5 font-normal">Когда</th><th className="px-2 font-normal">Настройка</th><th className="px-2 font-normal">Где</th>
              <th className="px-2 font-normal">Было</th><th className="px-2 font-normal">Стало</th>
              <th className="px-2 font-normal">WR до → после</th><th className="px-2 font-normal">Прибыль до → после</th><th className="px-2 font-normal">Влияние</th>
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {(marks || []).length === 0 && <tr><td colSpan={8} className="px-3 py-3 text-zinc-500">[ ИЗМЕНЕНИЙ НАСТРОЕК ПОКА НЕ БЫЛО — ИЗМЕНЕНИЯ ФИКСИРУЮТСЯ С ЭТОЙ ВЕРСИИ ]</td></tr>}
            {(marks || []).map((e, i) => {
              const [ar, cls] = VERDICT[e.verdict] || ["?", "text-zinc-600"];
              return (
                <tr key={i} data-testid={`ai-sethist-${i}`} className="border-b border-zinc-900 hover:bg-zinc-900/60 transition-colors">
                  <td className="px-3 py-1.5 whitespace-nowrap text-zinc-400">{fmtDate(e.at)}</td>
                  <td className="px-2 text-zinc-200 whitespace-nowrap">{KEY_RU[e.key] || e.key}</td>
                  <td className="px-2 max-w-[160px] truncate text-zinc-400">{e.scope === "channel" ? (e.channel || "канал") : "система"}</td>
                  <td className="px-2 text-zinc-500">{val(e.old)}</td>
                  <td className="px-2 text-zinc-100">{val(e.new)}</td>
                  <td className="px-2">{e.wr_delta == null ? <span className="text-zinc-600">мало сделок</span> : <>{pc(e.before?.wr)} → <span className={tone(e.wr_delta)}>{pc(e.after?.wr)}</span></>}</td>
                  <td className="px-2">{e.profit_delta == null ? <span className="text-zinc-600">—</span> : <>{money(e.before?.profit)} → <span className={tone(e.profit_delta)}>{money(e.after?.profit)}</span></>}</td>
                  <td className={`px-2 font-bold ${cls}`}>{ar}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}

const TYPE = { channel_real: "Канал", pair_block: "Пара", channel_setting: "Настройка" };

export function ActionRow({ a, busy, onToggle }) {
  return (
    <div data-testid={`ai-action-${a.id}`} className={`flex items-start gap-3 border p-2 transition-colors ${a.on ? "border-green-500/40 bg-green-500/5" : "border-zinc-800"}`}>
      <Switch data-testid={`ai-action-switch-${a.id}`} checked={!!a.on} disabled={busy} onCheckedChange={(v) => onToggle(a, v)} className="mt-0.5 data-[state=checked]:bg-sky-500" />
      <div className="min-w-0 flex-1 text-[11px]">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="border border-zinc-700 px-1 text-[10px] text-zinc-400">{TYPE[a.type]}</span>
          <span className="text-zinc-100 font-semibold">{a.title}</span>
          {a.gain != null && <span className="font-mono text-[#00E676]">{money(a.gain)}</span>}
        </div>
        <div className="text-zinc-500 font-mono">{a.channel || a.channel_id}{a.asset ? ` · ${a.asset}` : ""}</div>
        {a.reason && <div className="text-zinc-400 mt-0.5">{a.reason}</div>}
      </div>
    </div>
  );
}
