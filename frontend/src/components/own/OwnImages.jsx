import { useRef, useState, useEffect } from "react";
import { ImagePlus, Trash2, Youtube } from "lucide-react";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { api, call } from "@/lib/api";
import { inputCls, btnGhost } from "@/components/kit";
import OwnVideos from "@/components/own/OwnVideos";

const BASE = `${process.env.REACT_APP_BACKEND_URL}/api`;

function Img({ d, im, reload }) {
  const [note, setNote] = useState(im.note || "");
  const save = () => note !== (im.note || "") && call(() => api.put(`/own/signals/${d.id}/images/${im.id}`, { note }), "Пояснение сохранено");
  const del = async () => { await call(() => api.delete(`/own/signals/${d.id}/images/${im.id}`)); reload(); };
  return (
    <div data-testid={`own-img-${im.id}`} className="border border-zinc-800 flex flex-col">
      <div className="relative group">
        <img data-testid={`own-image-preview-${im.id}`} src={`${BASE}/own/signals/${d.id}/images/${im.id}`} alt={im.name} className="w-full aspect-video object-contain bg-zinc-900" loading="lazy" />
        <button data-testid={`own-img-del-${im.id}`} onClick={del} title="Удалить картинку" className="absolute top-1 right-1 p-1 bg-black/70 text-zinc-300 hover:text-[#FF3B30] md:opacity-0 md:group-hover:opacity-100 transition-opacity"><Trash2 size={12} /></button>
      </div>
      <Input data-testid={`own-img-note-${im.id}`} value={note} onChange={(e) => setNote(e.target.value)} onBlur={save} placeholder="что здесь важно (необязательно)" className={`${inputCls} h-7 text-[10px] border-0 border-t`} />
    </div>
  );
}

export default function OwnImages({ d, reload }) {
  const ref = useRef(null);
  const [busy, setBusy] = useState(false);
  const [link, setLink] = useState("");
  const [ytBusy, setYtBusy] = useState(false);
  const yt = d.yt || {};
  const ytPoll = yt.state === "running";
  useEffect(() => {
    if (!ytPoll) return;
    const t = setInterval(reload, 5000);
    return () => clearInterval(t);
  }, [ytPoll, reload]);
  const upload = async (files) => {
    if (!files?.length) return;
    const fd = new FormData();
    [...files].forEach((f) => fd.append("files", f));
    setBusy(true);
    await call(() => api.post(`/own/signals/${d.id}/images`, fd), `Загружено: ${files.length}`);
    setBusy(false);
    ref.current.value = "";
    reload();
  };
  const fromYt = async () => {
    if (!link.trim()) return;
    setYtBusy(true);
    const r = await call(() => api.post("/own/signals/youtube", { link: link.trim() }), "Создаю сигнал — ИИ смотрит видео…");
    setYtBusy(false);
    if (r) setLink("");
  };
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center gap-2">
        <span className="label-x flex-1">Скриншоты типовой ситуации ({d.images.length}/20)</span>
        <input ref={ref} data-testid="own-upload-input" type="file" accept="image/png,image/jpeg,image/webp" multiple className="hidden" onChange={(e) => upload(e.target.files)} />
        <Button data-testid="own-upload-btn" disabled={busy} onClick={() => ref.current.click()} className={`${btnGhost} h-7`}><ImagePlus size={12} className="mr-1" />{busy ? "Загрузка..." : "Добавить картинки"}</Button>
      </div>
      {d.images.length === 0
        ? <div data-testid="own-images-optional" className="text-xs text-zinc-400 border border-dashed border-zinc-800 p-4">Изображения необязательны. Текст стратегии сохранён отдельно.</div>
        : <div data-testid="own-images" className="grid grid-cols-2 md:grid-cols-4 gap-2">{d.images.map((im) => <Img key={im.id} d={d} im={im} reload={reload} />)}</div>}
      <OwnVideos d={d} reload={reload} />
      <div className="flex flex-col gap-1.5 border-t border-zinc-800 pt-2">
        <span className="label-x">Стратегия из YouTube-видео</span>
        {ytPoll && <div data-testid="own-yt-running" className="text-xs text-[#FACC15] animate-pulse">ИИ смотрит видео и пишет стратегию…</div>}
        {yt.state === "error" && <div data-testid="own-yt-error" className="text-xs text-[#FF3B30]">{yt.error}</div>}
        {yt.state === "done" && <div data-testid="own-yt-done" className="text-xs text-[#00E676]">Стратегия написана по видео{yt.title ? ` «${yt.title}»` : ""} — проверьте ТЗ ниже и нажмите «Составить правила».</div>}
        <div className="flex items-center gap-1.5">
          <Input data-testid="own-yt-link" value={link} onChange={(e) => setLink(e.target.value)} placeholder="Ссылка на YouTube-видео со стратегией"
            className={`${inputCls} h-7 text-[10px] flex-1`} onKeyDown={(e) => e.key === "Enter" && fromYt()} />
          <Button data-testid="own-yt-btn" disabled={ytBusy || ytPoll || !link.trim()} onClick={fromYt} className={`${btnGhost} h-7 whitespace-nowrap`}><Youtube size={12} className="mr-1" />{ytBusy ? "Создаю…" : "Из видео"}</Button>
        </div>
        <span className="text-[10px] text-zinc-500">Создаст новый сигнал: ИИ послушает видео (речь и субтитры) и напишет текст стратегии. Видео до 10 минут.</span>
      </div>
    </div>
  );
}
