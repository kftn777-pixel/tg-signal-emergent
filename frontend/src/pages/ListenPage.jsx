import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Eye, Mic, MicOff, Radio } from "lucide-react";
import VideoWatch from "@/components/VideoWatch";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import TopBar from "@/components/TopBar";
import { Panel, StatusDot, btnPrimary, btnGhost } from "@/components/kit";
import { LANGS, autoLang } from "@/components/YouTubePanel";

const SR = typeof window !== "undefined" ? window.SpeechRecognition || window.webkitSpeechRecognition : null;

function useRecognizer(onFinal, lang, onInterim) {
  const [on, setOn] = useState(false);
  const [interim, setInterim] = useState("");
  const [err, setErr] = useState(null);
  const rec = useRef(null);
  const want = useRef(false);
  const lastInterim = useRef({ t: 0, text: "" });
  const start = () => {
    if (!SR) return setErr("Браузер не поддерживает распознавание речи — откройте страницу в Google Chrome");
    const r = new SR();
    r.lang = lang; r.continuous = true; r.interimResults = true;
    r.onresult = (e) => {
      let tmp = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const t = e.results[i][0].transcript.trim();
        if (e.results[i].isFinal) { if (t) onFinal.current(t); } else tmp += ` ${t}`;
      }
      setInterim(tmp.trim());
      const li = lastInterim.current, now = Date.now();
      if (tmp.trim() && tmp.trim() !== li.text && now - li.t > 300) { lastInterim.current = { t: now, text: tmp.trim() }; onInterim.current(tmp.trim()); }
    };
    r.onerror = (e) => {
      if (e.error === "no-speech" || e.error === "aborted") return;
      const fatal = ["not-allowed", "service-not-allowed", "audio-capture"].includes(e.error);
      if (fatal) { want.current = false; setOn(false); }
      setErr(fatal ? "Нет доступа к микрофону — разрешите микрофон для этого сайта в настройках Chrome (значок замка слева от адреса)"
        : e.error === "network" ? "Chrome не достучался до своего сервиса распознавания речи — проверьте интернет/VPN или используйте «Звук вкладки (ИИ)»"
          : `Микрофон: ${e.error}`);
    };
    r.onend = () => { if (want.current) { try { r.start(); } catch { /* restarting */ } } else setOn(false); };
    rec.current = r; want.current = true; setErr(null);
    try { r.start(); setOn(true); } catch (e) { want.current = false; setErr(`Не удалось включить распознавание: ${e.message}`); }
  };
  const stop = () => { want.current = false; rec.current?.stop(); setOn(false); };
  useEffect(() => () => { want.current = false; rec.current?.stop(); }, []);
  useEffect(() => {
    if (!want.current || !rec.current || rec.current.lang === lang) return;
    want.current = false; rec.current.onend = null; rec.current.stop(); start();
  }, [lang]); // eslint-disable-line react-hooks/exhaustive-deps
  return { on, interim, err, start, stop };
}

const CHUNK_MS = 3000;

function useTabAudio(onChunk) {
  const [on, setOn] = useState(false);
  const [err, setErr] = useState(null);
  const [secs, setSecs] = useState(0);
  const [media, setMedia] = useState(null);
  const stream = useRef(null);
  const live = useRef(false);
  const stop = () => {
    live.current = false;
    stream.current?.getTracks().forEach((t) => t.stop());
    stream.current = null;
    setMedia(null);
    setOn(false);
  };
  const loop = (audio) => {
    if (!live.current) return;
    const rec = new MediaRecorder(audio, { mimeType: "audio/webm;codecs=opus" });
    const parts = [];
    rec.ondataavailable = (e) => e.data.size && parts.push(e.data);
    rec.onstop = () => {
      if (parts.length) { onChunk.current(new Blob(parts, { type: "audio/webm" })); setSecs((x) => x + CHUNK_MS / 1000); }
      loop(audio);
    };
    rec.start();
    setTimeout(() => rec.state === "recording" && rec.stop(), CHUNK_MS);
  };
  const start = async () => {
    setErr(null);
    if (!navigator.mediaDevices?.getDisplayMedia || typeof MediaRecorder === "undefined") return setErr("Браузер не умеет захватывать звук вкладки — используйте Google Chrome на компьютере");
    try {
      const st = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: true, preferCurrentTab: true, selfBrowserSurface: "include", systemAudio: "include" });
      const tracks = st.getAudioTracks();
      if (!tracks.length) { st.getTracks().forEach((t) => t.stop()); return setErr("Звук не передан: выберите вкладку с эфиром и включите «Поделиться звуком вкладки»"); }
      stream.current = st;
      setMedia(st.getVideoTracks().length ? new MediaStream(st.getVideoTracks()) : null);
      tracks[0].onended = stop;
      live.current = true;
      setOn(true);
      loop(new MediaStream(tracks));
    } catch (e) {
      setErr(e?.name === "NotAllowedError" ? "Доступ к вкладке не разрешён" : `Захват звука: ${e?.message || e}`);
    }
  };
  useEffect(() => () => stop(), []); // eslint-disable-line react-hooks/exhaustive-deps
  return { on, err, start, stop, secs, media, interim: "" };
}

function useScreen() {
  const [media, setMedia] = useState(null);
  const [err, setErr] = useState(null);
  const ref = useRef(null);
  const stop = () => { ref.current?.getTracks().forEach((t) => t.stop()); ref.current = null; setMedia(null); };
  const start = async () => {
    setErr(null);
    if (!navigator.mediaDevices?.getDisplayMedia) return setErr("Браузер не умеет захватывать экран — используйте Google Chrome на компьютере");
    try {
      const st = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false, selfBrowserSurface: "include" });
      ref.current = st;
      st.getVideoTracks()[0].onended = stop;
      setMedia(st);
    } catch (e) { setErr(e?.name === "NotAllowedError" ? "Доступ к экрану не разрешён" : `Захват экрана: ${e?.message || e}`); }
  };
  useEffect(() => () => stop(), []); // eslint-disable-line react-hooks/exhaustive-deps
  return { on: !!media, err, start, stop, media, interim: "" };
}

export default function ListenPage() {
  const [chans, setChans] = useState([]);
  const [pick, setPick] = useState(() => new URLSearchParams(window.location.search).get("ch") || "auto");
  const [langPick, setLangPick] = useState("auto");
  const [log, setLog] = useState([]);
  const [mode, setMode] = useState(() => localStorage.getItem("listen_mode") || "tab");
  const load = useCallback(async () => { try { setChans((await api.get("/youtube/channels")).data.filter((c) => c.voice || c.video)); } catch { /* ignore */ } }, []);
  useEffect(() => { load(); const t = setInterval(load, 15000); return () => clearInterval(t); }, [load]);
  const target = pick === "auto" ? chans.find((c) => c.live && c.video_id) : chans.find((c) => c.id === pick);
  const active = !!target && (target.live || pick !== "auto");
  const saveVideoRect = useCallback(async (rect) => {
    if (!target?.id) return;
    try {
      if (rect) await api.put(`/youtube/channels/${target.id}/video-rect`, rect);
      else await api.delete(`/youtube/channels/${target.id}/video-rect`);
    } catch { /* ignore */ }
  }, [target?.id]);
  const send = useRef(() => {});
  send.current = async (text) => {
    setLog((l) => [{ t: new Date().toLocaleTimeString(), text: active ? text : `${text}  — не отправлено: нет канала в эфире, выберите канал вручную`, ch: target?.title }, ...l].slice(0, 40));
    if (!active) return;
    try { await api.post("/youtube/voice/ingest", { channel_id: target.id, text }); } catch { /* ignore */ }
  };
  const early = useRef(() => {});
  early.current = async (text) => {
    if (!active || !target.voice) return;
    try { await api.post("/youtube/voice/ingest", { channel_id: target.id, text, interim: true }); } catch { /* ignore */ }
  };
  const onTrade = (t) => setLog((l) => [{ t: new Date().toLocaleTimeString(), text: `[видео] ${t.asset}${t.otc ? " OTC" : ""} ${t.direction === "call" ? "▲" : "▼"} ${t.amount ? `$${t.amount}` : ""}`, ch: target?.title }, ...l].slice(0, 40));
  const lang = langPick !== "auto" ? langPick : autoLang(target || chans[0]);
  const chunk = useRef(() => {});
  chunk.current = async (blob) => {
    if (!active || !target.voice) return;
    const fd = new FormData();
    fd.append("channel_id", target.id); fd.append("lang", lang); fd.append("file", blob, "chunk.webm");
    try {
      const { data } = await api.post("/youtube/voice/audio", fd);
      if (data.text) setLog((l) => [{ t: new Date().toLocaleTimeString(), text: data.text, ch: target.title }, ...l].slice(0, 40));
    } catch { /* ignore */ }
  };
  const mic = useRecognizer(send, lang, early);
  const tab = useTabAudio(chunk);
  const cap = useScreen();
  const scr = useScreen();
  const capPost = useMemo(() => (active && target?.voice ? async (image) => {
    const res = await api.post("/youtube/voice/caption", { channel_id: target.id, image });
    if (res.data.text) setLog((l) => [{ t: new Date().toLocaleTimeString(), text: `[субтитры] ${res.data.text}`, ch: target.title }, ...l].slice(0, 40));
    return res;
  } : null), [active, target?.id, target?.voice, target?.title]); // eslint-disable-line react-hooks/exhaustive-deps
  const r = mode === "tab" ? tab : mode === "cap" ? cap : mic;
  const switchMode = (m) => { mic.stop(); tab.stop(); cap.stop(); setMode(m); localStorage.setItem("listen_mode", m); };
  return (
    <div className="w-full min-h-screen bg-zinc-950 p-4 lg:p-6 text-zinc-100">
      <TopBar />
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-8 flex flex-col gap-4">
          <Panel testId="listen-player" title="Эфир" icon={Radio}>
            {target?.live && target.video_id ? (
              <div className="flex flex-col gap-1">
                <iframe data-testid="listen-iframe" title="live" className="w-full aspect-video border border-zinc-800" allow="autoplay; encrypted-media"
                  src={`https://www.youtube.com/embed/${target.video_id}?autoplay=1`} />
                <div className="flex items-center gap-2 text-[11px] text-zinc-400">
                  <span className="flex-1">Если видео не играет (встраивание запрещено или Chrome заблокировал звук) — нажмите ▶ или откройте эфир на YouTube в соседней вкладке{mode === "tab" ? " и выберите её при захвате звука." : ": бот слышит через микрофон / кабель."}</span>
                  <a data-testid="listen-open-youtube" href={`https://www.youtube.com/watch?v=${target.video_id}`} target="_blank" rel="noreferrer" className="border border-zinc-700 px-2 py-1 hover:bg-zinc-800 whitespace-nowrap">Открыть на YouTube</a>
                </div>
              </div>
            ) : (
              <div data-testid="listen-waiting" className="aspect-video grid place-items-center border border-zinc-800 text-xs text-zinc-500 font-mono">
                [ ЖДУ ЭФИР {pick === "auto" ? "ЛЮБОГО КАНАЛА С ГОЛОСОМ" : target?.title} — ОТКРОЮ САМ ]
              </div>
            )}
          </Panel>
          {mode === "tab" && (
            <Panel testId="listen-video" title="Слежение за видео" icon={Eye}>
              {tab.media ? <VideoWatch stream={tab.media} target={target} initialRect={target?.video_rect} onRectChange={saveVideoRect} onTrade={onTrade} />
                : <div className="text-[11px] text-zinc-400">Нажмите «Начать прослушивание» и выберите вкладку с эфиром — здесь появится картинка. Обведите рамкой место, где у трейдера видны открытые сделки: как только там появится новая сделка, бот откроет такую же (≈ 1,5–3 сек).</div>}
            </Panel>
          )}
          {scr.media && (
            <Panel testId="listen-screen-video" title="Слежение за видео · область экрана" icon={Eye}>
              {target?.video ? <VideoWatch stream={scr.media} target={target} initialRect={target.video_rect} onRectChange={saveVideoRect} onTrade={onTrade} rectKey={`screen_rect_${target.id}`} />
                : <div data-testid="listen-screen-novideo" className="text-[11px] text-[#FF9500]">{target ? `У канала «${target.title}» выключено «видео» — включите его на панели YouTube-эфиров.` : "Нет канала в эфире — выберите канал вручную."}</div>}
            </Panel>
          )}
          {mode === "cap" && (
            <Panel testId="listen-captions" title="Чтение субтитров с экрана" icon={Eye}>
              {cap.media && capPost ? <VideoWatch stream={cap.media} target={target} onTrade={() => {}} post={capPost} minGap={1200} rectKey="caption_rect" />
                : cap.media ? null : <div className="text-[11px] text-zinc-400">Включите в Chrome «Живые субтитры» (Настройки → Специальные возможности) или субтитры (CC) в плеере YouTube. Нажмите «Начать прослушивание» и выберите <b>весь экран</b> (окно живых субтитров видно только так) или вкладку YouTube с включёнными CC. Затем обведите рамкой блок субтитров.</div>}
              {cap.media && !capPost && <div data-testid="listen-captions-idle" className="text-[11px] text-[#FF9500] mt-1">Нет канала в эфире с включённым «голосом» — выберите канал вручную.</div>}
            </Panel>
          )}
          <Panel testId="listen-log" title="Что услышал бот" icon={Mic}>
            {r.interim && <div data-testid="listen-interim" className="text-xs text-zinc-400 italic mb-1">… {r.interim}</div>}
            <div className="flex flex-col gap-1 max-h-72 overflow-y-auto scroll-thin text-xs">
              {log.length === 0 && <span className="text-zinc-500 font-mono">[ ПОКА ТИШИНА ]</span>}
              {log.map((x, i) => <div key={i} className="border-b border-zinc-900 pb-1"><span className="font-mono text-zinc-500 mr-2">{x.t}</span><span data-no-i18n>{x.text}</span></div>)}
            </div>
          </Panel>
        </div>
        <div className="lg:col-span-4 flex flex-col gap-4">
          <Panel testId="listen-controls" title="Прослушивание" icon={r.on ? Mic : MicOff}>
            <div className="flex flex-col gap-2 text-xs">
              <label className="label-x">Канал</label>
              <select data-testid="listen-channel-select" value={pick} onChange={(e) => setPick(e.target.value)} className="h-8 bg-zinc-950 border border-zinc-800 px-2">
                <option value="auto">Авто — первый канал в эфире</option>
                {chans.map((c) => <option key={c.id} value={c.id}>{c.title}{c.live ? " · В ЭФИРЕ" : ""}</option>)}
              </select>
              <label className="label-x">Язык трейдера</label>
              <select data-testid="listen-lang-select" value={langPick} onChange={(e) => setLangPick(e.target.value)} className="h-8 bg-zinc-950 border border-zinc-800 px-2">
                {LANGS.map(([k, l]) => <option key={k} value={k}>{k === "auto" ? `Авто — по каналу (${LANGS.find((x) => x[0] === autoLang(target || chans[0]))?.[1]})` : l}</option>)}
              </select>
              <label className="label-x">Источник звука</label>
              <div className="grid grid-cols-3 gap-1">
                {[["tab", "Звук вкладки (ИИ)"], ["mic", "Микрофон / кабель"], ["cap", "Субтитры (ИИ)"]].map(([k, l]) => (
                  <button key={k} data-testid={`listen-mode-${k}`} onClick={() => switchMode(k)}
                    className={`h-8 text-[11px] border ${mode === k ? "bg-white text-black border-white" : "border-zinc-800 text-zinc-300 hover:bg-zinc-800"}`}>{l}</button>
                ))}
              </div>
              <div data-testid="listen-mode-hint" className="text-[11px] text-zinc-400 leading-snug">
                {mode === "cap"
                  ? <>ИИ читает текст субтитров с экрана (живые субтитры Chrome или CC YouTube) и торгует по тем же командам, что и голос. Кадр отправляется только когда текст в рамке изменился (≈ раз в 1–2 с).</>
                  : mode === "tab"
                  ? <>Звук идёт прямо в программу, без микрофона. После «Начать» выберите вкладку с эфиром (можно эту) и включите «Поделиться звуком вкладки». Распознаёт ИИ: ≈ $0.36 за час эфира с баланса ключа. Прослушано: {String(Math.floor(tab.secs / 60)).padStart(2, "0")}:{String(tab.secs % 60).padStart(2, "0")} (≈ ${(tab.secs / 60 * 0.006).toFixed(2)}).</>
                  : <>Самый быстрый: команда срабатывает уже по промежуточному тексту, до конца фразы. Бесплатно, распознаёт Chrome. Чтобы звук шёл не через колонки, установите виртуальный кабель: Windows — VB-CABLE (vb-audio.com/Cable): вывод звука Chrome → «CABLE Input», микрофон сайта → «CABLE Output». Mac — BlackHole (existential.audio/blackhole): Multi-Output = колонки + BlackHole, микрофон → BlackHole.</>}
              </div>
              {r.on && target && !target.voice && <div data-testid="listen-no-voice" className="text-zinc-500">У канала выключен «голос» — работает только видео.</div>}
              {r.on
                ? <Button data-testid="listen-stop-btn" onClick={r.stop} className={btnGhost}>Остановить</Button>
                : <Button data-testid="listen-start-btn" onClick={r.start} className={btnPrimary}>Начать прослушивание</Button>}
              {scr.media
                ? <Button data-testid="listen-screen-stop-btn" onClick={scr.stop} className={btnGhost}><Eye size={14} className="mr-1" />Остановить слежение за видео</Button>
                : <Button data-testid="listen-screen-start-btn" onClick={scr.start} className="h-9 rounded-none bg-sky-500 text-black hover:bg-sky-400 font-medium"><Eye size={14} className="mr-1" />Следи за видео из области экрана</Button>}
              {scr.err && <div data-testid="listen-screen-error" className="text-[#FF9500]">{scr.err}</div>}
              {!scr.media && <div className="text-[11px] text-zinc-500 leading-snug">Выберите экран, окно или вкладку с эфиром, затем обведите рамкой место, где у трейдера видны открытые сделки — бот откроет такие же. Звук не нужен.</div>}
              {r.err && <div data-testid="listen-error" className="text-[#FF9500]">{r.err}</div>}
              <div data-testid="listen-status" className="flex items-center gap-2"><StatusDot state={r.on ? (active ? "on" : "wait") : "off"} />
                {r.on ? (active ? `Слушаю: ${target.title}` : mode === "cap" ? "Экран подключён, жду эфир" : mode === "tab" ? "Звук вкладки подключён, жду эфир" : "Микрофон включён, жду эфир") : "Выключено"}</div>
              <div className="flex flex-col gap-1 border-t border-zinc-800 pt-2">
                {chans.length === 0 && (
                  <div data-testid="listen-no-channels" className="border border-[#FF9500]/50 bg-[#FF9500]/10 p-2 text-[#FF9500]">
                    Нет ни одного YouTube-канала с включённым «голосом» — боту некуда отправлять услышанное. На главной странице в панели «YouTube-эфиры» добавьте канал трейдера (ссылка или @имя) и включите у него «голос».
                    <a href="/" data-testid="listen-go-dashboard" className="block underline mt-1">Перейти к панели</a>
                  </div>
                )}
                {chans.map((c) => (
                  <div key={c.id} data-testid={`listen-ch-${c.id}`} className="flex items-center gap-2">
                    <StatusDot state={c.live ? "on" : "off"} /><span className="flex-1 truncate">{c.title}</span>
                    <span className="font-mono text-zinc-400">команд {c.voice_state?.detections || 0}</span>
                  </div>
                ))}
              </div>
            </div>
          </Panel>
          <Panel testId="listen-help" title="Как это работает">
            <ul className="text-[11px] text-zinc-400 leading-relaxed list-disc pl-4 flex flex-col gap-1">
              <li>YouTube не отдаёт звук нашему серверу, поэтому эфир слушает ваш браузер Chrome: путь «звук → субтитры → сигналы» идёт через эту вкладку.</li>
              <li>Оставьте эту вкладку открытой. Когда у канала начнётся эфир, бот сам откроет его здесь.</li>
              {mode === "tab" ? <li>Режим «Звук вкладки»: микрофон не нужен, звук эфира сразу идёт на ИИ-распознавание (платно, ≈ $0.36/час).</li> : <li>Режим «Микрофон / кабель»: бесплатно, Chrome слышит через микрофон — лучше через виртуальный кабель, чем через колонки.</li>}
                            <li>Бот распознаёт команды трейдера («работаем по евро доллар», «открываю покупку», «перекрываемся») и ставит по сессии канала. Словарь трейдера дополняется сам.</li>
            </ul>
          </Panel>
        </div>
      </div>
    </div>
  );
}
