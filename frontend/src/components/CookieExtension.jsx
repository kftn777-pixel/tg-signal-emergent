import { useEffect, useState } from "react";
import { Chrome } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api, call } from "@/lib/api";
import { btnGhost } from "@/components/kit";

const t = (iso) => (iso ? new Date(iso).toLocaleString().slice(0, 17) : "—");

export function CookieExtension() {
  const [st, setSt] = useState(null);
  const [help, setHelp] = useState(false);
  const load = () => api.get("/youtube/ext/status").then((r) => setSt(r.data)).catch(() => {});
  useEffect(() => { load(); const i = setInterval(load, 30000); return () => clearInterval(i); }, []);
  const download = async () => {
    const r = await call(() => api.get("/youtube/ext/extension.zip", { params: { app: window.location.origin, api: (process.env.REACT_APP_BACKEND_URL || window.location.origin).replace(/\/$/, "") }, responseType: "blob" }), "Расширение скачано — установите его по инструкции");
    if (!r) return;
    const url = URL.createObjectURL(r);
    const a = document.createElement("a");
    a.href = url; a.download = "signal-hub-yt.zip"; a.click();
    URL.revokeObjectURL(url);
    setHelp(true); load();
  };
  return (
    <div data-testid="yt-ext-box" className="border-t border-zinc-800 pt-1 mt-1 flex flex-col gap-1">
      <div className="flex items-center gap-2">
        <span className="flex-1 text-zinc-300">Помощник Chrome (cookies YouTube + SSID Pocket Option): <b data-testid="yt-ext-status" className={st?.src === "extension" ? "text-[#00E676]" : "text-zinc-500"}>
          {st?.src === "extension" ? `работает · последняя ${t(st.at)}` : st?.linked ? "скачано, ждём первую отправку" : "не установлено"}</b></span>
        <Button data-testid="yt-ext-download" onClick={download} className={`${btnGhost} h-6 px-2`}><Chrome size={11} className="mr-1" />{st?.linked ? "скачать заново" : "скачать"}</Button>
        <button data-testid="yt-ext-help-toggle" onClick={() => setHelp(!help)} className="text-zinc-500 hover:text-zinc-200 underline">как установить</button>
      </div>
      <div data-testid="yt-ext-po-status" className="text-zinc-400">SSID Pocket Option: {st?.po_at ? <b className="text-[#00E676]">обновлён {t(st.po_at)} · {st.po_info}</b> : "ещё не присылался (откройте Pocket Option в Chrome с расширением)"}</div>
      {st?.need && <div data-testid="yt-ext-need" className="text-[#F5A623]">Новый канал — расширение отправит свежие cookies в течение 15 минут (или нажмите на его значок).</div>}
      {help && (
        <ol data-testid="yt-ext-help" className="list-decimal pl-4 text-zinc-400 leading-snug">
          <li>Распакуйте скачанный архив — появится папка «signal-hub-yt».</li>
          <li>Откройте в Chrome адрес <b>chrome://extensions</b> и включите «Режим разработчика» (справа вверху).</li>
          <li>Нажмите «Загрузить распакованное расширение» и выберите папку «signal-hub-yt».</li>
          <li>Войдите в YouTube в этом браузере. Расширение само отправит cookies сейчас, при подписке на новый канал и каждые 6 часов, пока Chrome открыт. Значок «ok» — отправлено.</li>
          <li>Войдите в Pocket Option в этом же Chrome (DEMO и/или REAL). Расширение поймает сообщение 42["auth",...] и обновит SSID основного и отдельных счетов (счёт узнаётся по номеру аккаунта PO). Когда SSID скоро истечёт или перестанет работать, расширение само откроет Pocket Option в фоновой вкладке на несколько секунд. Значок «PO» — SSID обновлён.</li>
        </ol>
      )}
      <p className="text-zinc-600">Ссылка в расширении личная: при повторном скачивании старое расширение перестаёт работать.</p>
    </div>
  );
}
