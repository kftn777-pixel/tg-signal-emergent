import { useCallback, useEffect, useRef, useState } from "react";
import { Eye, Plus, Rocket, Settings2, BarChart3, Trash2 } from "lucide-react";
import { tr } from "@/lib/i18n";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import TopBar from "@/components/TopBar";
import VideoWatch from "@/components/VideoWatch";
import ProjectSettings from "@/components/special/ProjectSettings";
import ProjectStats from "@/components/special/ProjectStats";
import ProjectChart from "@/components/special/ProjectChart";
import { DelaySummary, SpeedTips } from "@/components/DelayInfo";
import { Zap } from "lucide-react";
import { LineChart as LineChartIcon } from "lucide-react";
import ReverseAnalysis from "@/components/special/ReverseAnalysis";
import { Shuffle } from "lucide-react";
import { Panel, btnGhost, btnPrimary, inputCls } from "@/components/kit";
import { api, call } from "@/lib/api";
import { playSignalAlert } from "@/lib/signalAlerts";
import { FocusButton } from "@/components/FocusButton";

const ytId = (url) => (url || "").match(/(?:v=|youtu\.be\/|\/live\/|embed\/)([\w-]{11})/)?.[1];

async function cropToElement(track, el) {
  if (!el || !track.cropTo || !window.CropTarget) return false;
  try { await track.cropTo(await window.CropTarget.fromElement(el)); return true; } catch { return false; }
}

function useAudioChunks(onChunk) {
  const live = useRef(false);
  const run = (stream) => {
    const tracks = stream.getAudioTracks();
    if (!tracks.length || typeof MediaRecorder === "undefined") return false;
    live.current = true;
    const audio = new MediaStream(tracks);
    const loop = () => {
      if (!live.current) return;
      const rec = new MediaRecorder(audio, { mimeType: "audio/webm;codecs=opus" });
      const parts = [];
      rec.ondataavailable = (e) => e.data.size && parts.push(e.data);
      rec.onstop = () => { if (parts.length) onChunk.current(new Blob(parts, { type: "audio/webm" })); loop(); };
      rec.start();
      setTimeout(() => rec.state === "recording" && rec.stop(), 6000);
    };
    loop();
    return true;
  };
  return { run, stop: () => { live.current = false; } };
}

function useCapture(target, withAudio, onChunk) {
  const aud = useAudioChunks(onChunk);
  const [hasAudio, setHasAudio] = useState(false);
  const [stream, setStream] = useState(null);
  const [cropped, setCropped] = useState(false);
  const [err, setErr] = useState(null);
  const start = async () => {
    try {
      const st = await navigator.mediaDevices.getDisplayMedia({ video: { frameRate: 10 }, audio: withAudio, preferCurrentTab: true, ...(withAudio ? { systemAudio: "include" } : {}) });
      const track = st.getVideoTracks()[0];
      setHasAudio(withAudio ? aud.run(st) : false);
      track.onended = () => setStream(null);
      setCropped(await cropToElement(track, target.current));
      setErr(null); setStream(st);
    } catch (e) { setErr(e.name === "NotAllowedError" ? "Доступ к экрану не дан" : `Захват экрана: ${e.message}`); }
  };
  const stop = () => { aud.stop(); stream?.getTracks().forEach((t) => t.stop()); setStream(null); };
  return { stream, cropped, err, start, stop, hasAudio };
}

function NewProject({ onDone }) {
  const [name, setName] = useState("Rolan Best Strategy");
  const [url, setUrl] = useState("");
  const add = async () => { const r = await call(() => api.post("/special/projects", { name, url }), "Проект создан"); if (r) { setName(""); setUrl(""); onDone(r.id); } };
  return (
    <div data-testid="special-new" className="flex flex-col gap-2">
      <Input data-testid="special-new-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="Название" className={inputCls} />
      <Input data-testid="special-new-url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="Ссылка на эфир YouTube" className={inputCls} />
      <Button data-testid="special-new-btn" onClick={add} className={btnPrimary}><Plus size={12} className="mr-1" />Создать проект</Button>
    </div>
  );
}

function Copier({ p }) {
  const frameEl = useRef(null);
  const [log, setLog] = useState([]);
  const [auto, setAuto] = useState(() => localStorage.getItem(`special_auto_${p.id}`) === "1");
  const [live, setLive] = useState(null);
  const capRef = useRef(null);
  const onChunk = useRef(() => {});
  onChunk.current = async (blob) => {
    const fd = new FormData(); fd.append("file", blob, "chunk.webm");
    try {
      const { data } = await api.post(`/special/projects/${p.id}/audio`, fd);
      if (data.plan) setLog((l) => [`${new Date().toLocaleTimeString()} ЗАРАНЕЕ: ${data.plan.asset} ${data.plan.direction === "call" ? "▲" : "▼"} в ${data.plan.time} на ${data.plan.expiry} с → вход по плану`, ...l].slice(0, 30));
      else if (data.text) setLog((l) => [`${new Date().toLocaleTimeString()} голос: ${data.text}`, ...l].slice(0, 30));
    } catch { /* ignore */ }
  };
  const cap = useCapture(frameEl, !!p.ahead, onChunk);
  capRef.current = cap;
  const vid = ytId(p.url);
  const post = useCallback((image, at) => api.post(`/special/projects/${p.id}/frame`, { image, captured_at: at }), [p.id]);
  const saveRect = useCallback(async (rect) => {
    try {
      if (rect) await api.put(`/special/projects/${p.id}/video-rect`, rect);
      else await api.delete(`/special/projects/${p.id}/video-rect`);
    } catch { /* ignore */ }
  }, [p.id]);
  const onTrade = (t) => setLog((l) => [`${new Date().toLocaleTimeString()} ${t.asset}${t.otc ? " OTC" : ""} ${t.direction === "call" ? "▲" : "▼"} ${t.amount ? `${t.amount}` : ""} → копирую`, ...l].slice(0, 30));
  // Auto-start: poll live status, start capture when the broadcast begins, stop when it ends.
  useEffect(() => {
    if (!auto) return undefined;
    let stop = false;
    const tick = async () => {
      try {
        const { data } = await api.get(`/special/projects/${p.id}/live`);
        if (stop) return;
        setLive(data);
        const cap = capRef.current;
        if (data.live && !cap.stream) {
          if (!p.enabled) { setLog((l) => [`${new Date().toLocaleTimeString()} автостарт: эфир начался, но копирование проекта выключено в настройках`, ...l].slice(0, 30)); return; }
          playSignalAlert();
          try {
            if (window.Notification?.permission === "granted") new window.Notification("Спецпроект: эфир начался", { body: `${p.name} — включаю копирование` });
          } catch { /* ignore */ }
          setLog((l) => [`${new Date().toLocaleTimeString()} эфир начался — включаю копирование`, ...l].slice(0, 30));
          await cap.start();
          if (!capRef.current.stream) {
            setLog((l) => [`${new Date().toLocaleTimeString()} автостарт: браузер требует подтвердить захват — нажмите «Начать копирование»`, ...l].slice(0, 30));
          }
        } else if (!data.live && cap.stream) {
          setLog((l) => [`${new Date().toLocaleTimeString()} эфир закончился — останавливаю копирование`, ...l].slice(0, 30));
          cap.stop();
        }
      } catch { /* ignore */ }
    };
    tick();
    const t = setInterval(tick, 30000);
    return () => { stop = true; clearInterval(t); };
  }, [auto, p.id, p.enabled, p.name]);
  const toggleAuto = () => {
    const v = !auto;
    setAuto(v);
    localStorage.setItem(`special_auto_${p.id}`, v ? "1" : "0");
  };
  return (
    <div className="flex flex-col gap-2">
      {vid && <iframe ref={frameEl} data-testid="special-iframe" title="live" className="w-full aspect-video border border-zinc-800" allow="autoplay; encrypted-media" src={`https://www.youtube.com/embed/${vid}?autoplay=1&mute=1`} />}
      {vid && <div className="text-[11px] text-zinc-400">Если видео не играет («Видео недоступно» — эфир закончился или встраивание запрещено), <a data-testid="special-open-youtube" href={`https://www.youtube.com/watch?v=${vid}`} target="_blank" rel="noreferrer" className="underline">откройте эфир на YouTube</a> в соседней вкладке и выберите её при «Начать копирование».</div>}
      <div className="flex items-center gap-2 text-[11px]">
        {cap.stream
          ? <Button data-testid="special-capture-stop" onClick={cap.stop} className={btnGhost}>Остановить копирование</Button>
          : <Button data-testid="special-capture-start" onClick={cap.start} className={btnPrimary} disabled={!p.enabled}>Начать копирование</Button>}
        <Button type="button" data-testid="special-autostart" onClick={toggleAuto} title="Сам включит копирование, когда у трейдера начнётся эфир, и выключит, когда закончится"
          className={`h-8 rounded-sm border text-xs ${auto ? "bg-white text-black border-white font-semibold" : "border-zinc-800 bg-transparent text-zinc-200 hover:bg-zinc-800"}`}>
          {auto ? "АВТОСТАРТ ВКЛ" : "АВТОСТАРТ"}
        </Button>
        <span className="text-zinc-400 flex-1">Выберите эту вкладку (или вкладку с эфиром) — бот смотрит на экран несколько раз в секунду и шлёт кадр ИИ, как только в рамке что-то изменилось.</span>
      </div>
      {auto && !live && <div data-testid="special-autostart-waiting" className="text-[11px] text-zinc-500">Автостарт: проверяю эфир…</div>}
      {auto && live && !live.live && <div data-testid="special-autostart-waiting" className="text-[11px] text-zinc-500">Автостарт: жду эфир — включу копирование автоматически.</div>}
      {auto && live?.live && <div data-testid="special-autostart-live" className="text-[11px] text-[#00E676]">Автостарт: эфир идёт — копирование {cap.stream ? "работает" : "запускается…"}.</div>}
      {cap.stream && p.ahead && <div data-testid="special-ahead-audio" className={`text-[11px] ${cap.hasAudio ? "text-violet-300" : "text-[#FF9500]"}`}>{cap.hasAudio
        ? "Сигнал заранее: слушаю голос трейдера и читаю экран — вход ровно в объявленную минуту."
        : "Сигнал заранее: звук не передан — читаю только экран. Чтобы слушать голос, перезапустите копирование и включите «Поделиться звуком вкладки»."}</div>}
      {cap.err && <div data-testid="special-capture-error" className="text-[#FF9500] text-xs">{cap.err}</div>}
      {cap.stream && <div data-testid="special-capture-mode" className="text-[11px] text-zinc-400">{cap.cropped
        ? "Захват привязан к окну эфира — рамка двигается вместе с ним при прокрутке страницы."
        : "Захват всей вкладки: если это вкладка с сайтом, не прокручивайте страницу (или выберите отдельную вкладку с эфиром / используйте Chrome — там захват привязывается к окну эфира)."}</div>}
      {cap.stream && <VideoWatch stream={cap.stream} post={post} minGap={600} initialRect={p.video_rect} onRectChange={saveRect} rectKey={`special_rect_${p.id}${cap.cropped ? "_crop" : ""}`} onTrade={onTrade} />}
      {log.length > 0 && <div data-testid="special-log" className="text-[11px] font-mono text-zinc-400 max-h-28 overflow-y-auto">{log.map((x, i) => <div key={i}>{x}</div>)}</div>}
    </div>
  );
}

export default function SpecialPage() {
  const [list, setList] = useState(null);
  const [sel, setSel] = useState(null);
  const [stats, setStats] = useState(null);
  const load = useCallback(async (pick) => {
    const d = (await api.get("/special/projects")).data;
    setList(d);
    setSel((s) => (pick === true ? d[0]?.id : pick || s || d[0]?.id || null));
  }, []);
  useEffect(() => { load(); }, [load]);
  const del = async (x) => {
    if (!window.confirm(`${tr("Удалить проект")} «${x.name}»? ${tr("История его сделок останется в статистике.")}`)) return;
    if (await call(() => api.delete(`/special/projects/${x.id}`), "Проект удалён")) load(x.id === sel ? true : undefined);
  };
  const p = list?.find((x) => x.id === sel);
  useEffect(() => {
    if (!sel) return undefined;
    const f = async () => { try { setStats((await api.get(`/special/projects/${sel}/stats`)).data); } catch { /* ignore */ } };
    f(); const t = setInterval(f, 4000);
    return () => clearInterval(t);
  }, [sel]);
  return (
    <div className="w-full min-h-screen bg-zinc-950 p-4 lg:p-6 text-zinc-100">
      <TopBar />
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-3 flex flex-col gap-4">
          <Panel testId="special-list" title="Спецпроекты" icon={Rocket}>
            <div className="flex flex-col gap-1 mb-3">
              {list?.length === 0 && <span className="text-xs text-zinc-500">Пока нет проектов.</span>}
              {list?.map((x) => (
                <div key={x.id} className={`flex items-stretch border transition-colors ${x.id === sel ? "border-white bg-zinc-900" : "border-zinc-800 hover:bg-zinc-900"}`}>
                  <button data-testid={`special-item-${x.id}`} onClick={() => setSel(x.id)} className="flex-1 min-w-0 text-left px-2 py-1.5 text-xs">
                    <div className="font-semibold truncate">{x.name}</div>
                    <div className="font-mono text-[10px] text-zinc-500">{x.account === "real" ? "REAL" : "DEMO"} · {x.enabled ? "вкл" : "выкл"}</div>
                  </button>
                  <span className="self-center px-1"><FocusButton id={`proj:${x.id}`} title={`Спецпроект: ${x.name}`} /></span>
                  <button data-testid={`special-item-delete-${x.id}`} title="Удалить проект" onClick={() => del(x)}
                    className="px-2 text-zinc-500 hover:text-[#FF3B30] hover:bg-red-500/10 transition-colors"><Trash2 size={13} /></button>
                </div>
              ))}
            </div>
            <NewProject onDone={load} />
          </Panel>
          {p && <Panel testId="special-settings-panel" title="Настройки проекта" icon={Settings2}><ProjectSettings key={p.id + p.account + String(p.po.connected) + p.min_payout + (p.has_ssid_demo ? 1 : 0) + (p.has_ssid_real ? 1 : 0)} p={p} onChange={load} /></Panel>}
        </div>
        <div className="lg:col-span-9 flex flex-col gap-4">
          {p ? (
            <>
              <Panel testId="special-copier" title={`Копирование · ${p.name}`} icon={Eye}><Copier p={p} /></Panel>
              <Panel testId="special-chart-panel" title="График проекта · P/L и волатильность входа" icon={LineChartIcon}><ProjectChart pid={p.id} tick={`${stats?.trades}-${stats?.open}`} /></Panel>
              <Panel testId="special-ledger" title="Учёт проекта" icon={BarChart3}><ProjectStats s={stats} /></Panel>
              <Panel testId="special-speed-panel" title="Задержка и как ускорить копирование" icon={Zap}>
                <div className="flex flex-col gap-3"><DelaySummary d={stats?.delay} testId="special-delay-summary" /><SpeedTips sp={stats?.speed} /></div>
              </Panel>
              <Panel testId="special-reverse-panel" title="Задержка и разворот" icon={Shuffle}><ReverseAnalysis s={stats} p={p} onChange={load} /></Panel>
            </>
          ) : (
            <Panel testId="special-empty" title="Спецпроекты" icon={Rocket}>
              <p className="text-xs text-zinc-400">Спецпроект — отдельный быстрый копировщик для одного трейдера: бот смотрит на экран его эфира и ставит в Pocket Option точно такие же сделки (пара, направление, время, та же доля депозита) со своим счётом и своим учётом. Создайте проект слева.</p>
            </Panel>
          )}
        </div>
      </div>
    </div>
  );
}
