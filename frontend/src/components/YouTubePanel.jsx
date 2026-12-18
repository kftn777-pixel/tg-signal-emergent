import { ReverseSignal } from "@/components/ReverseSignal";
import { CookieExtension } from "@/components/CookieExtension";
import { useCallback, useEffect, useRef, useState } from "react";
import { Youtube, Plus, Trash2, Mic, Upload, Eye } from "lucide-react";
import { Link } from "react-router-dom";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { api, call } from "@/lib/api";
import { Panel, StatusDot, inputCls, btnGhost } from "@/components/kit";
import PrioritySelect from "@/components/PrioritySelect";
import { ScheduleButton } from "@/components/ScheduleButton";
import { DialectDialog } from "@/components/DialectDialog";
import { PhrasesDialog } from "@/components/YtPhrases";
import { FocusButton } from "@/components/FocusButton";
import { ChannelMartingale } from "@/components/ChannelMartingale";

export const LANGS = [["auto", "язык: авто"], ["ru-RU", "Русский"], ["en-US", "English"], ["uk-UA", "Українська"], ["es-ES", "Español"], ["pt-BR", "Português"], ["hi-IN", "हिन्दी"]];
export const autoLang = (c) => (c?.lang && c.lang !== "auto" ? c.lang : c?.lang_auto || "ru-RU");

function VoiceLine({ c }) {
  const v = c.voice_state || {};
  const on = (v.status || "").startsWith("слушаю");
  return (
    <div data-testid={`yt-voice-state-${c.id}`} className="pl-3.5 text-[10px] flex flex-col gap-0.5">
      <div className="flex items-center gap-2 text-zinc-400">
        <Mic size={10} className={on ? "text-[#00E676]" : ""} />
        <span>{c.live ? v.status : "ждёт эфира"} · команд: {v.detections || 0} · выучено: {v.learned || 0}</span>
        <Link to="/listen" data-testid={`yt-listen-link-${c.id}`} className="ml-auto border border-zinc-800 px-1 hover:text-white">слушать эфир</Link>
      </div>
      {v.last_text && <div className="text-zinc-500 italic line-clamp-2">«{v.last_text}»</div>}
    </div>
  );
}

const listening = (c) => (c.voice_state?.status || "").startsWith("слушаю");

function whyNot(c, settings) {
  if (!c.live) return "нет эфира";
  if (!c.video) return "«видео» выключено — по YouTube бот входит только когда видит сделку трейдера на экране; голос и чат лишь готовят вход";
  if (!c.voice && !c.chat_all) return "голос выключен — бот читает только сообщения владельца и модераторов";
  if (c.voice && !listening(c)) return "эфир идёт, но вкладка «Слушать эфир» не открыта";
  if (c.real === false) return "ставки Pocket Option для канала выключены (только виртуально)";
  if (settings && !settings.auto_trade) return "автоторговля выключена (только виртуально)";
  return null;
}

function LiveAlert({ list }) {
  const miss = list.filter((c) => c.live && c.voice && !listening(c));
  if (!miss.length) return null;
  return (
    <Link to="/listen" data-testid="yt-live-alert" className="flex items-center gap-2 border border-[#FF9500]/60 bg-[#FF9500]/10 text-[#FF9500] px-2 py-1.5 text-xs hover:bg-[#FF9500]/20">
      <Mic size={13} /> <span className="flex-1">В эфире: {miss.map((c) => c.title).join(", ")} — откройте «Слушать эфир», иначе бот не слышит трейдера</span>
    </Link>
  );
}

function Row({ c, save, list, tgChannels, settings }) {
  const why = whyNot(c, settings);
  const upd = (patch) => save(list.map((x) => (x.id === c.id ? { ...x, ...patch } : x)));
  return (
    <div data-testid={`yt-channel-${c.id}`} className="px-2 py-1.5 text-xs flex flex-col gap-1">
      <div className="flex items-center gap-2">
        <StatusDot state={c.live ? "on" : c.error ? "wait" : "off"} />
        <a href={c.url} target="_blank" rel="noreferrer" className="truncate flex-1 hover:underline">{c.title}</a>
        <span className="text-[10px] font-mono text-zinc-400">{c.live ? "В ЭФИРЕ" : "нет эфира"}</span>
        <button data-testid={`yt-remove-${c.id}`} onClick={() => save(list.filter((x) => x.id !== c.id))} className="text-zinc-500 hover:text-[#FF3B30]"><Trash2 size={13} /></button>
      </div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-zinc-400 pl-3.5">
        <label className="flex items-center gap-1">PO <Switch data-testid={`yt-real-${c.id}`} checked={c.real !== false} onCheckedChange={(v) => upd({ real: v })} className="scale-75 data-[state=checked]:bg-[#00E676]" /></label>
        <label className="flex items-center gap-1">весь чат <Switch data-testid={`yt-chatall-${c.id}`} checked={!!c.chat_all} onCheckedChange={(v) => upd({ chat_all: v })} className="scale-75" /></label>
        <label className="flex items-center gap-1">голос <Switch data-testid={`yt-voice-${c.id}`} checked={!!c.voice} onCheckedChange={(v) => upd({ voice: v })} className="scale-75 data-[state=checked]:bg-sky-500" /></label>
        <label className="flex items-center gap-1" title="Последовательный приём: сигнал не отправляется в терминал и на график, пока не завершится предыдущая экспирация по этому каналу">по очереди <Switch data-testid={`yt-seq-${c.id}`} checked={!!c.sequential} onCheckedChange={(v) => upd({ sequential: v })} className="scale-75 data-[state=checked]:bg-[#00B8D4]" /></label>
        <label className="flex items-center gap-1" title="Бот смотрит на экран трейдера через вкладку «Слушать эфир» и открывает сделку только когда трейдер её открыл. Голос/чат при этом заранее готовят пару">видео <Switch data-testid={`yt-video-${c.id}`} checked={!!c.video} onCheckedChange={(v) => upd({ video: v })} className="scale-75 data-[state=checked]:bg-sky-500" /></label>
        <label className="flex items-center gap-1" title="Трейдер заранее называет время, направление и экспирацию (голосом, в чате или на экране) — бот готовит пару ровно к этой минуте; сделка всё равно открывается только когда трейдер открыл её на экране">заранее <Switch data-testid={`yt-ahead-${c.id}`} checked={!!c.candle_sync} onCheckedChange={(v) => upd({ candle_sync: v })} className="scale-75 data-[state=checked]:bg-violet-500" /></label>
        <FocusButton id={c.id} title={c.title || c.id} />
        <PrioritySelect testId={`yt-priority-${c.id}`} value={c.priority} onChange={(v) => upd({ priority: v })} />
        <label className="flex items-center gap-0.5">×<input data-testid={`yt-mult-${c.id}`} defaultValue={c.mult ?? 1}
          onBlur={(e) => { const n = Number(e.target.value.replace(",", ".")); if (n > 0 && n <= 20 && n !== c.mult) upd({ mult: n }); }}
          className="w-9 h-5 bg-zinc-950 border border-zinc-800 text-center font-mono text-zinc-100" /></label>
        <select data-testid={`yt-merge-${c.id}`} value={c.merge_with ?? ""} title="Объединить сессию с Telegram-каналом"
          onChange={(e) => upd({ merge_with: e.target.value ? Number(e.target.value) : null })}
          className="h-5 bg-zinc-950 border border-zinc-800 text-[10px] text-zinc-200 max-w-[110px]">
          <option value="">без связи с TG</option>
          {tgChannels.map((t) => <option key={t.id} value={t.id}>= {t.title}</option>)}
        </select>
        {c.voice && (
          <select data-testid={`yt-lang-${c.id}`} value={c.lang || "auto"} title="Язык трейдера для прослушивания" onChange={(e) => upd({ lang: e.target.value })}
            className="h-5 bg-zinc-950 border border-zinc-800 text-[10px] text-zinc-200">
            {LANGS.map(([k, l]) => <option key={k} value={k}>{k === "auto" ? `авто: ${LANGS.find((x) => x[0] === c.lang_auto)?.[1] || "—"}` : l}</option>)}
          </select>
        )}
        <ScheduleButton c={c} onSave={upd} />
        <ChannelMartingale c={c} onSave={(p) => upd(p)} />
        <ReverseSignal c={c} onSave={(p) => upd(p)} />
        <DialectDialog c={c} onToggleLearn={(v) => upd({ learn: v })} />
        {c.video && <PhrasesDialog c={c} />}
        <span className="ml-auto">сообщ.: {c.messages || 0}</span>
      </div>
      {c.error && <div className="text-[10px] text-[#FF9500] pl-3.5">{c.error}</div>}
      {why && <div data-testid={`yt-why-${c.id}`} className="text-[10px] text-[#F5A623]/90 pl-3.5">Почему нет сделок: {why}</div>}
      {c.voice && <VoiceLine c={c} />}
      {<Link to={`/listen?ch=${encodeURIComponent(c.id)}`} data-testid={`yt-watch-link-${c.id}`} onClick={() => { if (!c.video) upd({ video: true }); }}
        title={c.video ? "" : "Включит «видео» у канала"}
        className="ml-3.5 self-start flex items-center gap-1 border border-sky-700 text-sky-400 px-1.5 py-0.5 text-[10px] hover:bg-sky-500 hover:text-black">
        <Eye size={10} /> следи за видео из области экрана</Link>}
    </div>
  );
}

function CookiesBox({ has, refresh }) {
  const ref = useRef(null);
  const upload = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    const cookies = await file.text();
    if (await call(() => api.put("/youtube/cookies", { cookies }), "Cookies YouTube сохранены")) refresh();
  };
  const remove = async () => { await call(() => api.delete("/youtube/cookies"), "Cookies удалены"); refresh(); };
  return (
    <div data-testid="yt-cookies-box" className="border border-zinc-800 p-2 flex flex-col gap-1 text-[11px]">
      <div className="flex items-center gap-2">
        <span className="flex-1 text-zinc-300">Cookies YouTube: <b data-testid="yt-cookies-status" className={has ? "text-[#00E676]" : "text-zinc-500"}>{has ? "загружены" : "нет"}</b></span>
        <input ref={ref} type="file" accept=".txt,text/plain" className="hidden" data-testid="yt-cookies-file" onChange={upload} />
        <Button data-testid="yt-cookies-upload" onClick={() => ref.current?.click()} className={`${btnGhost} h-6 px-2`}><Upload size={11} className="mr-1" />{has ? "обновить" : "загрузить"}</Button>
        {has && <button data-testid="yt-cookies-delete" onClick={remove} className="text-zinc-500 hover:text-[#FF3B30]"><Trash2 size={12} /></button>}
      </div>
      <p className="text-zinc-500 leading-snug">Нужны, чтобы бот читал субтитры (голос) эфира. В браузере войдите в YouTube → расширение «Get cookies.txt LOCALLY» → экспорт для youtube.com → загрузите файл сюда. Лучше использовать отдельный Google-аккаунт.</p>
      <CookieExtension />
    </div>
  );
}

export default function YouTubePanel({ tgChannels = [], settings, refresh }) {
  const [list, setList] = useState([]);
  const [link, setLink] = useState("");
  const load = useCallback(async () => {
    try { setList((await api.get("/youtube/channels")).data); } catch { /* ignore */ }
  }, []);
  useEffect(() => { load(); const t = setInterval(load, 15000); return () => clearInterval(t); }, [load]);
  const strip = (c) => ({ id: c.id, title: c.title, url: c.url, real: c.real !== false, mult: c.mult ?? 1, chat_all: !!c.chat_all, preset: c.preset || null,
    preset_enabled: !!c.preset_enabled, merge_with: c.merge_with ?? null, voice: !!c.voice, video: !!c.video, priority: c.priority || "", sequential: !!c.sequential, learn: c.learn !== false, lang: c.lang || "auto", schedule: c.schedule || "always", hours: c.hours || [], days: c.days || [], time_ranges: c.time_ranges || [], candle_sync: c.candle_sync ?? null,
    reverse_signal: !!c.reverse_signal, mg_own: !!c.mg_own, mg_pct: c.mg_pct ?? null, mg_mult: c.mg_mult ?? null, mg_steps: c.mg_steps ?? null });
  const save = async (next) => { await call(() => api.put("/youtube/channels", { channels: next.map(strip) })); load(); };
  const add = async () => {
    const r = await call(() => api.post("/youtube/channels/add", { link }), "YouTube-канал добавлен");
    if (r) setLink("");
    load();
  };
  return (
    <Panel testId="youtube-panel" title="YouTube-эфиры" icon={Youtube}>
      <div className="flex flex-col gap-2">
        <LiveAlert list={list} />
        <div data-testid="yt-list" className="flex flex-col border border-zinc-800 divide-y divide-zinc-800">
          {list.length === 0 && <span className="text-xs text-zinc-500 font-mono p-2">[ НЕТ КАНАЛОВ ]</span>}
          {list.map((c) => <Row key={c.id} c={c} save={save} list={list} tgChannels={tgChannels} settings={settings} />)}
        </div>
        <div className="flex gap-1">
          <Input data-testid="yt-link-input" className={inputCls} value={link} onChange={(e) => setLink(e.target.value)} placeholder="@канал, ссылка на канал или видео" />
          <Button data-testid="yt-add-btn" disabled={!link.trim()} onClick={add} className={btnGhost}><Plus size={13} /></Button>
        </div>
        {(settings?.has_yt_cookies || list.length > 0) && <CookiesBox has={!!settings?.has_yt_cookies} refresh={refresh} />}
        <p className="text-[11px] text-zinc-400 leading-snug">Бот раз в минуту проверяет эфир и читает чат (владелец и модераторы). «Голос» — бот слушает трейдера через вкладку «Слушать эфир» в Chrome и понимает команды «открываю покупку», «перекрываемся» и т.п. Сигнал из чата старше 20 сек, из голоса — 45 сек пропускается.</p>
      </div>
    </Panel>
  );
}
