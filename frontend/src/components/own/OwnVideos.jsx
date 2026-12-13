import { useState, useEffect } from "react";
import { GraduationCap, Trash2, RotateCw, ChevronDown } from "lucide-react";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { api, call } from "@/lib/api";
import { inputCls, btnGhost } from "@/components/kit";

const STALE_MS = 15 * 60 * 1000;
const fresh = (v) => v.state === "running" && Date.now() - new Date(v.started).getTime() < STALE_MS;

function Video({ d, v, reload }) {
  const [open, setOpen] = useState(false);
  const del = async () => { await call(() => api.delete(`/own/signals/${d.id}/videos/${v.id}`), "Видео убрано из обучения"); reload(); };
  const retry = async () => { await call(() => api.post(`/own/signals/${d.id}/videos/${v.id}/retry`), "ИИ заново смотрит видео…"); reload(); };
  const running = fresh(v);
  const stuck = v.state === "running" && !running;
  return (
    <div data-testid={`own-video-${v.id}`} className="border border-zinc-800 p-2 flex flex-col gap-1">
      <div className="flex items-center gap-2">
        <a href={v.link} target="_blank" rel="noopener noreferrer" className="text-xs text-zinc-200 hover:text-white truncate flex-1">{v.title || v.link}</a>
        {running && <span className="text-[10px] text-[#FACC15] animate-pulse whitespace-nowrap">ИИ смотрит видео…</span>}
        {v.state === "done" && <span className="text-[10px] text-[#00E676] whitespace-nowrap">учтено</span>}
        {(v.state === "error" || stuck) && (
          <button data-testid={`own-video-retry-${v.id}`} onClick={retry} title="Повторить" className="text-zinc-400 hover:text-white transition-colors"><RotateCw size={12} /></button>
        )}
        <button data-testid={`own-video-del-${v.id}`} onClick={del} title="Удалить видео" className="text-zinc-400 hover:text-[#FF3B30] transition-colors"><Trash2 size={12} /></button>
      </div>
      {v.state === "error" && <div className="text-[10px] text-[#FF3B30]">{v.error}</div>}
      {stuck && <div className="text-[10px] text-zinc-400">Обработка прервалась — нажмите «Повторить».</div>}
      {v.state === "done" && v.summary && (
        <>
          <button data-testid={`own-video-toggle-${v.id}`} onClick={() => setOpen(!open)} className="flex items-center gap-1 text-[10px] text-zinc-400 hover:text-zinc-200 self-start transition-colors">
            <ChevronDown size={11} className={`transition-transform ${open ? "rotate-180" : ""}`} />{open ? "Скрыть конспект" : "Что ИИ взял из видео"}
          </button>
          {open && <div data-testid={`own-video-summary-${v.id}`} className="text-[11px] leading-relaxed text-zinc-300 whitespace-pre-wrap bg-zinc-900/60 p-2">{v.summary}</div>}
        </>
      )}
    </div>
  );
}

export default function OwnVideos({ d, reload }) {
  const [link, setLink] = useState("");
  const [busy, setBusy] = useState(false);
  const videos = d.videos || [];
  const poll = videos.some(fresh);
  useEffect(() => {
    if (!poll) return;
    const t = setInterval(reload, 5000);
    return () => clearInterval(t);
  }, [poll, reload]);
  const add = async () => {
    if (!link.trim()) return;
    setBusy(true);
    const r = await call(() => api.post(`/own/signals/${d.id}/videos`, { link: link.trim() }), "Видео добавлено — ИИ его изучает");
    setBusy(false);
    if (r) { setLink(""); reload(); }
  };
  return (
    <div data-testid="own-videos" className="flex flex-col gap-1.5 border-t border-zinc-800 pt-2">
      <span className="label-x">Обучающие видео ({videos.length}/5)</span>
      {videos.map((v) => <Video key={v.id} d={d} v={v} reload={reload} />)}
      {videos.length < 5 && (
        <div className="flex items-center gap-1.5">
          <Input data-testid="own-video-link" value={link} onChange={(e) => setLink(e.target.value)} placeholder="Ссылка на обучающее YouTube-видео"
            className={`${inputCls} h-7 text-[10px] flex-1`} onKeyDown={(e) => e.key === "Enter" && add()} />
          <Button data-testid="own-video-add" disabled={busy || !link.trim()} onClick={add} className={`${btnGhost} h-7 whitespace-nowrap`}>
            <GraduationCap size={12} className="mr-1" />{busy ? "Добавляю…" : "Добавить видео"}
          </Button>
        </div>
      )}
      <span className="text-[10px] text-zinc-500">ИИ прослушает видео (речь и субтитры) и учтёт его вместе с текстом стратегии и скриншотами при «Составить правила». Видео до 10 минут. После добавления нажмите «Пересоставить правила».</span>
    </div>
  );
}
