import { useEffect, useState } from "react";
import { AlertTriangle, Clock, KeyRound, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api, call } from "@/lib/api";
import { btnGhost } from "@/components/kit";

const fmtH = (h) => (h == null ? "—" : h >= 48 ? `${(h / 24).toFixed(1)} дн` : h >= 1 ? `${Math.round(h)} ч` : `${Math.max(1, Math.round(h * 60))} мин`);
const t = (iso) => (iso ? new Date(iso).toLocaleString().slice(0, 17) : "—");
const NAME = { demo: "DEMO", real: "REAL" };
const PUSH = { validating: "проверяется", applied: "принят и сохранён", rejected: "не прошёл проверку — оставлен прежний", same: "тот же, что сохранён" };
const apiBase = () => (process.env.REACT_APP_BACKEND_URL || window.location.origin).replace(/\/$/, "");

export function ssidLine(acc, v) {
  const state = v.state === "stale" || v.level === "bad" ? "устарел" : v.state === "alive" ? "жив" : "не используется сейчас";
  const parts = [`SSID ${NAME[acc]}: ${state}`];
  if (state === "устарел" && (v.reason || v.error)) parts.push(v.reason || v.error);
  parts.push(`обновлён ${v.updated_h != null ? fmtH(v.updated_h) : fmtH(v.age_h)} назад`);
  if (v.ok_ago_h != null) parts.push(`брокер отвечал ${fmtH(v.ok_ago_h)} назад`);
  return parts.join(" · ");
}

function download(name, blob) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = name; a.click();
  URL.revokeObjectURL(url);
}

function RefreshHelp() {
  const [st, setSt] = useState(null);
  const [script, setScript] = useState("");
  const load = () => api.get("/po/ssid/status").then((r) => setSt(r.data)).catch(() => {});
  useEffect(() => { load(); const i = setInterval(load, 15000); return () => clearInterval(i); }, []);
  const getExtension = async () => {
    const r = await call(() => api.get("/youtube/ext/extension.zip", { params: { app: window.location.origin, api: apiBase() }, responseType: "blob" }), "Помощник скачан — установите его по шагам ниже");
    if (r) { download("signal-hub-yt.zip", r); load(); }
  };
  const makeScript = async () => {
    const r = await call(() => api.post("/po/ssid/helper", { api: apiBase() }), "Скрипт создан — старый ключ больше не работает");
    if (r) { setScript(r.userscript); load(); }
  };
  const revoke = async () => { if (await call(() => api.delete("/po/ssid/helper"), "Ключ скрипта отключён")) { setScript(""); load(); } };
  const check = async () => { const r = await call(() => api.post("/po/ssid/check"), "Проверено"); if (r) setSt(r); };
  const h = st?.helpers || {};
  return (
    <div data-testid="ssid-refresh-help" className="border border-zinc-800 p-2 text-[11px] text-zinc-400 flex flex-col gap-2 leading-snug">
      <p>SSID — это ключ вашей сессии Pocket Option. У Pocket Option нет способа продлить его с сервера, а вход по паролю закрыт капчей,
        поэтому свежий SSID берётся из <b className="text-zinc-200">вашего собственного браузера</b>, где вы вошли в Pocket Option. Бот сначала проверяет
        новый SSID отдельным подключением и только потом заменяет старый (при ошибке старый остаётся). Счёт DEMO/REAL не переключается, сделки не ставятся.</p>
      {st?.auto_login && !st.auto_login.available && <p data-testid="ssid-auto-login" className="text-zinc-500">Автовход по e-mail и паролю: недоступен. {st.auto_login.why}</p>}
      <div>
        <div className="text-zinc-200 font-semibold">Способ 1 · Помощник Chrome — полностью автоматически</div>
        <div data-testid="ssid-ext-status">Статус: {h.extension_po_at ? <b className="text-[#00E676]">SSID приходил {t(h.extension_po_at)} · {h.extension_po_info}</b> : h.extension_linked ? "скачан, но ещё ни разу не присылал SSID (скачайте заново — старая версия слала данные не на тот адрес)" : "не установлен"}</div>
        <ol className="list-decimal pl-4">
          <li><Button data-testid="ssid-ext-download" onClick={getExtension} className={`${btnGhost} h-6 px-2`}>Скачать помощник</Button> и распакуйте архив (папка «signal-hub-yt»).</li>
          <li>Chrome → <b>chrome://extensions</b> → «Режим разработчика» → «Загрузить распакованное расширение» → папка «signal-hub-yt». Старую версию удалите.</li>
          <li>В этом же Chrome войдите в Pocket Option (DEMO и/или REAL). Значок «PO» — SSID получен. Дальше, когда SSID устареет или соединение зависнет, помощник сам откроет Pocket Option в фоновой вкладке на несколько секунд (не чаще раза в 50 мин), пока Chrome запущен.</li>
        </ol>
      </div>
      <div>
        <div className="text-zinc-200 font-semibold">Способ 2 · Скрипт Tampermonkey / Violentmonkey (Chrome, Firefox, Edge, Safari)</div>
        <div data-testid="ssid-script-status">Ключ скрипта: {h.userscript_issued ? `создан ${t(h.userscript_issued)}` : "не создан"}</div>
        <ol className="list-decimal pl-4">
          <li>Установите расширение Tampermonkey или Violentmonkey.</li>
          <li><Button data-testid="ssid-script-create" onClick={makeScript} className={`${btnGhost} h-6 px-2`}>{h.userscript_issued ? "Создать скрипт заново" : "Создать скрипт"}</Button> → «Создать новый скрипт» в Tampermonkey → вставьте текст → сохраните.</li>
          <li>Скрипт срабатывает, когда вы открываете Pocket Option: присылает свежий SSID только на адрес этого бота по HTTPS. Сам вкладки не открывает — откройте Pocket Option, когда пришло уведомление «SSID устарел».</li>
        </ol>
        {script && (
          <div className="flex flex-col gap-1 mt-1">
            <textarea data-testid="ssid-script-text" readOnly value={script} className="bg-zinc-950 border border-zinc-800 font-mono text-[10px] h-28 p-1" />
            <div className="flex gap-1">
              <Button data-testid="ssid-script-copy" onClick={() => navigator.clipboard?.writeText(script)} className={`${btnGhost} h-6 px-2`}>Скопировать</Button>
              <Button data-testid="ssid-script-download" onClick={() => download("signal-hub-po-ssid.user.js", new Blob([script], { type: "text/javascript" }))} className={`${btnGhost} h-6 px-2`}>Скачать .user.js</Button>
            </div>
            <p className="text-[#F5A623]">В скрипте личный ключ: он позволяет только присылать SSID вашему боту. Никому его не показывайте; если он попал не туда — создайте скрипт заново.</p>
          </div>
        )}
        {h.userscript_issued && <button data-testid="ssid-script-revoke" onClick={revoke} className="text-zinc-500 hover:text-zinc-200 underline">отключить ключ скрипта</button>}
      </div>
      <div><span className="text-zinc-200 font-semibold">Способ 3 · Вручную</span> — вставьте SSID в поле ниже («Как получить SSID?»).</div>
      {Object.entries(st?.push || {}).map(([acc, p]) => (
        <div key={acc} data-testid={`ssid-push-${acc}`}>Последний присланный SSID {NAME[acc]}: {PUSH[p.state] || p.state} · {t(p.at)}{p.reason ? ` · ${p.reason}` : ""}</div>
      ))}
      <Button data-testid="ssid-check-now" onClick={check} className={`${btnGhost} h-6 px-2 self-start`}><RefreshCw size={11} className="mr-1" />Проверить сейчас</Button>
    </div>
  );
}

export default function SsidHealth({ health }) {
  const [open, setOpen] = useState(false);
  const rows = Object.entries(health || {});
  if (!rows.length) return null;
  return (
    <div data-testid="ssid-health" className="flex flex-col gap-1">
      {rows.map(([acc, v]) => {
        const bad = v.state === "stale" || v.level === "bad", soon = !bad && v.level === "soon";
        return (
          <div key={acc} data-testid={`ssid-health-${acc}`} className={`flex items-start gap-1.5 text-[11px] px-2 py-1 border ${bad ? "border-[#FF3B30]/60 bg-[#FF3B30]/10 text-[#FF3B30]" : soon ? "border-[#FF9500]/60 bg-[#FF9500]/10 text-[#FF9500]" : "border-zinc-800 text-zinc-400"}`}>
            {bad || soon ? <AlertTriangle size={12} className="mt-0.5 shrink-0" /> : <Clock size={12} className="mt-0.5 shrink-0" />}
            <span>
              <b data-testid={`ssid-line-${acc}`}>{ssidLine(acc, v)}</b>
              {soon && v.left_h != null && ` · по прошлым SSID осталось ~${fmtH(Math.max(v.left_h, 0))}`}
              {v.life_h != null && ` · обычно живёт ${fmtH(v.life_h)}`}
            </span>
          </div>
        );
      })}
      <Button data-testid="ssid-refresh-btn" onClick={() => setOpen(!open)} className={`${btnGhost} h-7 self-start`}><KeyRound size={12} className="mr-1" />Обновить SSID</Button>
      {open && <RefreshHelp />}
    </div>
  );
}
