import { ReverseSignal } from "@/components/ReverseSignal";
import { useEffect, useRef, useState } from "react";
import { Send, LogOut, RefreshCw, QrCode, Plus, Trash2 } from "lucide-react";
import { QRCodeSVG } from "qrcode.react";
import { toast } from "sonner";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Switch } from "@/components/ui/switch";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { api, call } from "@/lib/api";
import { Panel, Field, StatusDot, inputCls, btnPrimary, btnGhost, btnDanger } from "@/components/kit";
import PrioritySelect from "@/components/PrioritySelect";
import { ScheduleButton } from "@/components/ScheduleButton";
import { ChannelAI } from "@/components/ChannelAI";
import { ExpiryOverride } from "@/components/ExpiryOverride";
import { EntryDelay } from "@/components/EntryDelay";
import { ChannelMartingale } from "@/components/ChannelMartingale";
import { SnapButton } from "@/components/SnapButton";
import { MultInput } from "@/components/MultInput";
import { OwnChannelsList } from "@/components/OwnChannelsList";
import { FocusButton } from "@/components/FocusButton";
import { SessionStartButton } from "@/components/SessionControls";

function KeysForm({ settings, f, setF }) {
  const set = (k) => (e) => setF({ ...f, [k]: e.target.value });
  return (
    <>
      <div className="grid grid-cols-2 gap-2">
        <Field label="API ID"><Input data-testid="tg-api-id-input" className={inputCls} value={f.api_id} onChange={set("api_id")} /></Field>
        <Field label="Телефон"><Input data-testid="tg-phone-input" className={inputCls} value={f.phone} onChange={set("phone")} placeholder="+7..." /></Field>
      </div>
      <Field label={`API Hash${settings?.has_tg_api_hash ? " · сохранён" : ""}`}>
        <Input data-testid="tg-api-hash-input" className={inputCls} value={f.api_hash} onChange={set("api_hash")} placeholder={settings?.has_tg_api_hash ? "можно не вводить повторно" : ""} />
      </Field>
    </>
  );
}

function PendingView({ t, refresh }) {
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const verify = async () => {
    setBusy(true);
    const r = await call(() => api.post("/telegram/verify", { code, password }));
    setBusy(false);
    if (r?.need_password) toast.warning("Введите облачный пароль двухэтапной проверки");
    else if (r?.ok) toast.success("Telegram подключен");
    refresh();
  };
  const resend = async () => {
    const r = await call(() => api.post("/telegram/resend-code"));
    if (r) toast.success(`Новый код отправлен ${r.code_via}`);
    setCode("");
    refresh();
  };
  const cancel = async () => {
    await call(() => api.post("/telegram/cancel"));
    refresh();
  };
  const qr = t.mode === "qr" && !t.need_password;
  return (
    <div className="flex flex-col gap-2">
      {qr ? (
        <div className="flex flex-col items-center gap-2">
          {t.qr_url ? (
            <div data-testid="tg-qr" className="bg-white p-2"><QRCodeSVG value={t.qr_url} size={168} /></div>
          ) : <div className="text-xs text-zinc-400">Создаю QR-код...</div>}
          <p className="text-[11px] text-zinc-400 text-center">Telegram на телефоне → Настройки → Устройства → Подключить устройство → отсканируйте код.</p>
          {t.error && <p className="text-[11px] text-[#FF9500]">{t.error}</p>}
        </div>
      ) : (
        <>
          {!t.need_password && (
            <>
              <p data-testid="tg-code-hint" className="text-[11px] text-zinc-400">Код отправлен {t.code_via || "в Telegram"}. Вводите самый последний код.</p>
              <Field label="Код из Telegram">
                <Input data-testid="tg-code-input" inputMode="numeric" className={inputCls} value={code} onChange={(e) => setCode(e.target.value)} placeholder="12345" />
              </Field>
            </>
          )}
          {t.need_password && (
            <Field label="Облачный пароль (2FA)">
              <Input data-testid="tg-password-input" type="password" className={inputCls} value={password} onChange={(e) => setPassword(e.target.value)} />
            </Field>
          )}
          <Button data-testid="tg-verify-btn" disabled={busy || (!t.need_password && !code) || (t.need_password && !password)} onClick={verify} className={btnPrimary}>Войти</Button>
        </>
      )}
      <div className="grid grid-cols-2 gap-2">
        <Button data-testid="tg-cancel-btn" onClick={cancel} className={btnGhost}>Назад</Button>
        {t.mode === "code" && !t.need_password && <Button data-testid="tg-resend-btn" onClick={resend} className={btnGhost}>Новый код</Button>}
      </div>
    </div>
  );
}

function LoginForm({ settings, refresh }) {
  const [f, setF] = useState({ api_id: "", api_hash: "", phone: "" });
  const [busy, setBusy] = useState(false);
  const loaded = useRef(false);
  useEffect(() => {
    if (settings && !loaded.current) {
      loaded.current = true;
      setF((p) => ({ ...p, api_id: settings.tg_api_id || "", phone: settings.tg_phone || "" }));
    }
  }, [settings]);
  const hasKeys = f.api_id && (f.api_hash || settings?.has_tg_api_hash);
  const run = async (path, ok) => {
    setBusy(true);
    await call(() => api.post(path, f), ok);
    setBusy(false);
    refresh();
  };
  return (
    <div className="flex flex-col gap-2">
      <KeysForm settings={settings} f={f} setF={setF} />
      <div className="grid grid-cols-2 gap-2">
        <Button data-testid="tg-send-code-btn" disabled={busy || !hasKeys || !f.phone} onClick={() => run("/telegram/send-code", "Код отправлен")} className={btnPrimary}>
          <Send size={13} className="mr-1" /> По коду
        </Button>
        <Button data-testid="tg-qr-btn" disabled={busy || !hasKeys} onClick={() => run("/telegram/qr-start")} className={btnGhost}>
          <QrCode size={13} className="mr-1" /> По QR-коду
        </Button>
      </div>
      <p className="text-[11px] text-zinc-400 leading-snug">
        API ID и Hash: <a className="underline text-zinc-200" href="https://my.telegram.org/apps" target="_blank" rel="noreferrer">my.telegram.org/apps</a>. Если код «неверный» — используйте вход по QR-коду.
      </p>
    </div>
  );
}

const TYPE_RU = { pair: "Пара сессии", open: "Сделка/перекрытие", plan: "План без сделки", stop: "Стоп/фиксация", other: "Прочее (ИИ)" };

function DiagnoseButton({ c }) {
  const [post, setPost] = useState("");
  const [res, setRes] = useState(null);
  const [busy, setBusy] = useState(false);
  const run = async (id = "") => {
    setBusy(true);
    const r = await call(() => api.get("/telegram/diagnose", { params: { chat_id: c.id, message_id: id || undefined } }));
    setBusy(false);
    if (r) setRes(r);
  };
  const VC = { "СИГНАЛ": "text-[#00E676]", "НЕ ДОЧИТАН": "text-[#FF9500]", "МЕДИА": "text-[#00B8D4]", "НЕ СИГНАЛ": "text-zinc-500" };
  return (
    <>
      <button data-testid={`tg-channel-diagnose-${c.id}`} onClick={() => run()} disabled={busy} title="Проверка чтения: как система видит последние сообщения канала" className="text-zinc-400 hover:text-white text-[10px] border border-zinc-800 px-1 h-6">{busy ? "..." : "Диагностика"}</button>
      <Dialog open={!!res} onOpenChange={(o) => !o && setRes(null)}>
        <DialogContent className="rounded-sm bg-zinc-950 border-zinc-800 max-w-lg" data-testid="tg-diagnose-dialog">
          <DialogHeader><DialogTitle>Диагностика чтения «{c.title}»</DialogTitle></DialogHeader>
          <div className="flex items-center gap-2">
            <Input aria-label="Номер поста Telegram" placeholder="Номер поста" value={post} inputMode="numeric" onChange={e => setPost(e.target.value.replace(/\D/g, "").slice(0,10))} />
            <Button disabled={busy || !Number(post) || Number(post)>2147483647} onClick={() => run(post)}>Проверить</Button>
            <Button disabled={busy} variant="outline" onClick={() => run()}>50 последних</Button>
          </div>
          <p className="text-xs text-zinc-400">Проверка текста и структуры без отправки ордеров и повторного чтения изображений через ИИ.</p>
          {res?.message_id && <div className="text-xs text-cyan-300 break-words">
            Пост №{res.message_id} · {res.previous ? ["В истории", res.previous.status, res.previous.note, res.previous.image_status, res.previous.image_note].filter(Boolean).join(" · ") : res.claimed ? "Есть отметка получения, записи сигнала нет" : "В истории нет подтверждения получения"}
          </div>}
          {res && (
            <div className="flex flex-col gap-2 text-xs">
              <div className="flex flex-wrap gap-2">
                {Object.entries(res.counts).filter(([, v]) => v > 0).map(([k, v]) => (
                  <span key={k} className={`border border-zinc-800 px-1.5 py-0.5 ${VC[k] || "text-zinc-300"}`}>{k}: {v}</span>
                ))}
              </div>
              <div data-testid="tg-diagnose-list" className="max-h-80 overflow-y-auto scroll-thin flex flex-col divide-y divide-zinc-800 border border-zinc-800">
                {res.messages.map((m) => (
                  <div key={m.id} className="p-2">
                    <div className="flex items-center gap-2 text-[10px] text-zinc-500">
                      <span>№{m.id} · {new Date(m.date).toLocaleString()}</span>
                      {m.kind && <span>· {m.kind}</span>}
                      {m.buttons && <span>· кнопки</span>}
                      <span className={`ml-auto font-semibold ${VC[m.verdict] || ""}`}>{m.verdict}</span>
                    </div>
                    <div className="text-[11px] text-zinc-400 break-words">{[m.plain && "Текст", m.media_type, m.album && "Альбом", ...(m.blocks || []), m.supports_rich === false && "Клиент не передал поле rich_message"].filter(Boolean).join(" · ")}</div>
                    {m.text ? <div className="text-[11px] text-zinc-300 whitespace-pre-wrap break-words mt-1 line-clamp-4">{m.text}</div> : <div className="text-[11px] text-zinc-500 mt-1">(текста нет)</div>}
                    <div className="text-[10px] text-zinc-500 mt-1">{m.reason}</div>
                  </div>
                ))}
                {res.messages.length === 0 && <div className="p-2 text-zinc-500">{res.message_id ? "Пост недоступен в этом канале" : "Сообщения не найдены"}</div>}
              </div>
              <p className="text-[10px] text-zinc-500 leading-snug">Оценка текста сейчас может отличаться от результата при получении сообщения.</p>
            </div>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}

function AnalyzeButton({ c, onApply }) {
  const [res, setRes] = useState(null);
  const [busy, setBusy] = useState(false);
  const run = async () => {
    setBusy(true);
    const r = await call(() => api.get(`/telegram/analyze?chat_id=${c.id}`));
    setBusy(false);
    if (r) setRes(r);
  };
  return (
    <>
      <button data-testid={`tg-channel-analyze-${c.id}`} onClick={run} disabled={busy} title="Изучить историю канала" className="text-zinc-400 hover:text-white text-[10px] border border-zinc-800 px-1 h-6">{busy ? "..." : "Анализ"}</button>
      <Dialog open={!!res} onOpenChange={(o) => !o && setRes(null)}>
        <DialogContent className="rounded-sm bg-zinc-950 border-zinc-800 max-w-lg" data-testid="tg-analyze-dialog">
          <DialogHeader><DialogTitle>Анализ канала «{c.title}»</DialogTitle></DialogHeader>
          {res && (
            <div className="flex flex-col gap-2 text-xs">
              <div>Сообщений: {res.total} · сессионных: <b>{res.session_share}%</b> · время сессий (МСК): {res.session_hours.map((h) => `${h}:00`).join(", ") || "—"}</div>
              {Object.entries(res.types).map(([k, v]) => (
                <div key={k} className="border border-zinc-800 p-2">
                  <div className="font-semibold">{TYPE_RU[k] || k}: {v}</div>
                  <div className="text-[11px] text-zinc-400 line-clamp-2">{res.examples[k]}</div>
                </div>
              ))}
              <div>Рекомендуемый режим: <b data-testid="tg-analyze-mode">{res.suggested_mode === "session" ? "Сессии" : "Авто"}</b></div>
              <Button data-testid="tg-analyze-apply" onClick={() => { onApply(res.suggested_mode); setRes(null); }} className={btnPrimary}>Применить режим</Button>
            </div>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}

const sortKey = (t) => (t || "").trim().replace(/^[^\p{L}]+/u, "").replace(/ё/gi, "е");
const letterOf = (t) => {
  const ch = sortKey(t).charAt(0).toUpperCase();
  return /\p{L}/u.test(ch) ? ch : "#";
};
const norm = (t) => (t || "").toLowerCase().replace(/ё/g, "е");

function DialogPicker({ dialogs, selected, toggle }) {
  const [q, setQ] = useState("");
  const listRef = useRef(null);
  const sorted = [...dialogs].sort((a, b) => {
    const ka = sortKey(a.title), kb = sortKey(b.title);
    if (!ka !== !kb) return ka ? -1 : 1;
    return ka.localeCompare(kb, "ru", { sensitivity: "base" }) || (a.title || "").localeCompare(b.title || "");
  });
  const shown = q.trim() ? sorted.filter((d) => norm(d.title).includes(norm(q.trim()))) : sorted;
  const letters = [...new Set(sorted.map((d) => letterOf(d.title)))];
  const jump = (l) => listRef.current?.querySelector(`[data-letter="${l}"]`)?.scrollIntoView({ block: "start" });
  let prev = null;
  return (
    <div className="flex flex-col gap-1">
      <Input data-testid="tg-dialogs-search" className={inputCls} value={q} onChange={(e) => setQ(e.target.value)} placeholder={`Поиск среди ${dialogs.length} каналов`} />
      {!q.trim() && (
        <div data-testid="tg-dialogs-letters" className="flex flex-wrap gap-0.5">
          {letters.map((l, i) => <span key={l} className="contents">{i > 0 && /[A-Z]/.test(l) && !/[A-Z]/.test(letters[i - 1]) && <span className="w-px h-5 bg-zinc-600 mx-1" />}<button data-testid={`tg-letter-${l}`} onClick={() => jump(l)} className="text-[10px] font-mono w-5 h-5 border border-zinc-800 text-zinc-300 hover:bg-zinc-800">{l}</button></span>)}
        </div>
      )}
      <div ref={listRef} data-testid="tg-dialogs-list" className="max-h-64 overflow-y-auto scroll-thin border border-zinc-800 divide-y divide-zinc-800">
        {shown.length === 0 && <span className="text-xs text-zinc-500 font-mono p-2 block">[ НИЧЕГО НЕ НАЙДЕНО ]</span>}
        {shown.map((d) => {
          const l = letterOf(d.title);
          const head = !q.trim() && l !== prev;
          prev = l;
          return (
            <div key={d.id}>
              {head && <div data-letter={l} className="px-2 py-0.5 text-[10px] font-mono text-zinc-500 bg-zinc-900">{l}</div>}
              <label className="flex items-center gap-2 px-2 py-1.5 text-xs hover:bg-zinc-800/60 cursor-pointer">
                <Checkbox data-testid={`tg-dialog-${d.id}`} checked={selected.some((c) => c.id === d.id)} onCheckedChange={() => toggle(d)} className="rounded-none" />
                <span className="truncate">{d.title}</span>
              </label>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function BotToken({ settings, refresh }) {
  const [state, setState] = useState(null);
  const [tok, setTok] = useState("");
  const [busy, setBusy] = useState(false);
  const load = async () => { const r = await call(() => api.get("/telegram/bot-token")); if (r) setState(r); };
  useEffect(() => { load(); }, []);
  if (!state) return null;
  const save = async () => {
    setBusy(true);
    const r = await call(() => api.post("/telegram/bot-token", { token: tok }));
    setBusy(false);
    if (r) { toast.success("Резервный бот подключён"); setTok(""); load(); refresh(); }
  };
  const clear = async () => { await call(() => api.post("/telegram/bot-token", { token: "" }), "Резервный бот отключён"); load(); refresh(); };
  return (
    <div className="flex flex-col gap-1 border border-zinc-800 p-2">
      <div className="text-[11px] text-zinc-300 font-semibold">Резервный бот (дублирование прослушивания)</div>
      {state.saved ? (
        <div className="flex items-center justify-between gap-2">
          <span className="text-[11px] text-zinc-400">@{state.bot_username || "бот"} · подключён</span>
          <Button data-testid="tg-bot-token-clear" onClick={clear} className={`${btnGhost} h-6 text-[10px]`}>Убрать</Button>
        </div>
      ) : (
        <>
          <p className="text-[11px] text-zinc-400 leading-snug">Создайте бота у @BotFather, добавьте его в выбранные каналы администратором и включите «дубль ботом» у нужного канала. Бот передаст сообщение в систему, если основной канал прослушивания его пропустил.</p>
          <div className="flex gap-1">
            <Input data-testid="tg-bot-token-input" className={`${inputCls} text-[11px]`} value={tok} onChange={(e) => setTok(e.target.value)} placeholder="Токен бота от @BotFather" />
            <Button data-testid="tg-bot-token-save" disabled={busy || !tok.trim()} onClick={save} className={`${btnGhost} h-8 px-2 text-[10px]`}>OK</Button>
          </div>
        </>
      )}
    </div>
  );
}

function ChannelManager({ selected, settings, refresh }) {
  const [dialogs, setDialogs] = useState(null);
  const [link, setLink] = useState("");
  const save = async (channels, ok) => {
    const clean = channels.map((c) => ({ ...c, sequential: !!c.sequential }));
    await call(() => api.put("/telegram/channels", { channels: clean }), ok);
    refresh();
  };
  const toggleDialog = (d) => {
    const exists = selected.some((c) => c.id === d.id);
    save(exists ? selected.filter((c) => c.id !== d.id) : [...selected, { ...d, real: true }]);
  };
  const add = async () => {
    const r = await call(() => api.post("/telegram/channels/add", { link }), "Канал добавлен");
    if (r) setLink("");
    refresh();
  };
  return (
    <div className="flex flex-col gap-2">
      <div className="label-x">Каналы ({selected.length}) · множитель ставки · PO вкл/выкл</div>
      <BotToken settings={settings} refresh={refresh} />
      <div data-testid="tg-selected-channels" className="flex flex-col border border-zinc-800 divide-y divide-zinc-800">
        {selected.length === 0 && <span className="text-xs text-zinc-500 font-mono p-2">[ НЕ ВЫБРАНО ]</span>}
        {selected.map((c) => (
          <div key={c.id} className="flex flex-wrap items-center gap-x-2 gap-y-1 px-2 py-1.5 text-xs">
            <span className="truncate basis-full">{c.title}</span>
            <SessionStartButton c={c} onAutoChange={(v) => save(selected.map((x) => (x.id === c.id ? { ...x, session_auto: v } : x)), v ? "Автоматический запуск сессий включён" : "Автоматический запуск сессий выключен")} />
            <MultInput c={c} onSave={(m) => save(selected.map((x) => (x.id === c.id ? { ...x, mult: m } : x)), "Множитель сохранён")} />
            <select data-testid={`tg-channel-mode-${c.id}`} value={c.parse_mode || "auto"} title="Режим разбора сигналов"
              onChange={(e) => save(selected.map((x) => (x.id === c.id ? { ...x, parse_mode: e.target.value } : x)), "Режим разбора сохранён")}
              className="h-6 bg-zinc-950 border border-zinc-800 text-[10px] text-zinc-200">
              <option value="auto">Авто</option><option value="session">Сессии</option><option value="ai">ИИ</option>
            </select>
            <PrioritySelect testId={`tg-channel-priority-${c.id}`} value={c.priority} onChange={(v) => save(selected.map((x) => (x.id === c.id ? { ...x, priority: v } : x)), "Приоритет сохранён")} />
            <ScheduleButton c={c} onSave={(patch) => save(selected.map((x) => (x.id === c.id ? { ...x, ...patch } : x)), "Расписание сохранено")} />
            <ChannelAI c={c} />
            <label title="Чтение заранее: ИИ понимает сигнал по смыслу вместе с предыдущими сообщениями и ставит ровно ко времени, объявленному трейдером; ветку «зайдёт / не зайдёт» выбирает по цвету свечи трейдера на Pocket Option" className="flex items-center gap-1 text-[10px] text-zinc-400">
              <Switch data-testid={`tg-channel-ahead-${c.id}`} checked={c.candle_sync ?? c.parse_mode === "session"} className="scale-75 data-[state=checked]:bg-violet-500"
                onCheckedChange={(v) => save(selected.map((x) => (x.id === c.id ? { ...x, candle_sync: v } : x)), v ? "Чтение заранее включено" : "Чтение заранее выключено")} />
              заранее
            </label>
            <SnapButton c={c} />
            <FocusButton id={c.id} title={c.title} />
            <ExpiryOverride c={c} onSave={(patch, msg) => save(selected.map((x) => (x.id === c.id ? { ...x, ...patch } : x)), msg)} />
            <EntryDelay c={c} onSave={(patch, msg) => save(selected.map((x) => (x.id === c.id ? { ...x, ...patch } : x)), msg)} />
            <ChannelMartingale c={c} onSave={(patch, msg) => save(selected.map((x) => (x.id === c.id ? { ...x, ...patch } : x)), msg)} />
            <ReverseSignal c={c} onSave={(patch, msg) => save(selected.map((x) => (x.id === c.id ? { ...x, ...patch } : x)), msg)} />
            <AnalyzeButton c={c} onApply={(mode) => save(selected.map((x) => (x.id === c.id ? { ...x, parse_mode: mode } : x)), "Режим применён")} />
            <DiagnoseButton c={c} />
            <label title="Последовательный приём: сигнал не отправляется в терминал и на график, пока не завершится предыдущая экспирация по этому каналу" className="flex items-center gap-1 text-[10px] text-zinc-400">
              <Switch data-testid={`tg-channel-seq-${c.id}`} checked={!!c.sequential} className="scale-75 data-[state=checked]:bg-[#00B8D4]"
                onCheckedChange={(v) => save(selected.map((x) => (x.id === c.id ? { ...x, sequential: v } : x)), v ? "Последовательный приём включён" : "Последовательный приём выключен")} />
              по очереди
            </label>
            <label title="Резервное прослушивание ботом: если основной канал прослушивания пропустит сообщение, бот передаст его в систему как дубль. Дубликаты не приводят к повторной сделке. Бот должен быть администратором канала." className="flex items-center gap-1 text-[10px] text-zinc-400">
              <Switch data-testid={`tg-channel-botlisten-${c.id}`} checked={!!c.bot_listen} className="scale-75 data-[state=checked]:bg-[#00B8D4]"
                onCheckedChange={(v) => save(selected.map((x) => (x.id === c.id ? { ...x, bot_listen: v } : x)), v ? "Дублирование ботом включено" : "Дублирование ботом выключено")} />
              дубль ботом
            </label>
            <Switch data-testid={`tg-channel-real-${c.id}`} checked={c.real !== false} className="scale-75 data-[state=checked]:bg-[#00E676]"
              onCheckedChange={(v) => save(selected.map((x) => (x.id === c.id ? { ...x, real: v } : x)))} />
            <button data-testid={`tg-channel-remove-${c.id}`} onClick={() => save(selected.filter((x) => x.id !== c.id))} className="text-zinc-500 hover:text-[#FF3B30]">
              <Trash2 size={13} />
            </button>
          </div>
        ))}
      </div>
      <div className="flex gap-1">
        <Input data-testid="tg-channel-link-input" className={inputCls} value={link} onChange={(e) => setLink(e.target.value)} placeholder="@channel или t.me/..." />
        <Button data-testid="tg-channel-add-btn" disabled={!link.trim()} onClick={add} className={btnGhost}><Plus size={13} /></Button>
      </div>
      <OwnChannelsList />
      {dialogs === null ? (
        <Button data-testid="tg-load-dialogs-btn" onClick={async () => { const r = await call(() => api.get("/telegram/dialogs")); if (r) setDialogs(r); }} className={btnGhost}>
          <RefreshCw size={13} className="mr-1" /> Выбрать из моих каналов
        </Button>
      ) : (
        <DialogPicker dialogs={dialogs} selected={selected} toggle={toggleDialog} />
      )}
    </div>
  );
}

export default function TelegramPanel({ status, settings, refresh }) {
  const t = status?.telegram || {};
  const state = t.authorized ? "on" : t.awaiting_code ? "wait" : "off";
  const logout = async () => {
    await call(() => api.post("/telegram/logout"), "Вы вышли из Telegram");
    refresh();
  };
  return (
    <Panel testId="telegram-panel" title="Telegram" icon={Send}
      right={
        <div className="flex items-center gap-1.5 text-[11px] text-zinc-300">
          <StatusDot state={state} testId="tg-status-dot" />
          <span data-testid="tg-status-text">{t.authorized ? `Подключено · ${t.user || ""}` : t.awaiting_code ? "Вход..." : "Отключено"}</span>
        </div>
      }>
      {t.authorized ? (
        <div className="flex flex-col gap-3">
          <ChannelManager selected={t.channels || []} settings={settings} refresh={refresh} />
          <Button data-testid="tg-logout-btn" onClick={logout} className={btnDanger}><LogOut size={13} className="mr-1" /> Выйти из Telegram</Button>
        </div>
      ) : t.awaiting_code ? (
        <PendingView t={t} refresh={refresh} />
      ) : (
        <>
          {t.session_error && <p data-testid="tg-session-error" className="text-[11px] text-[#FF9500] border border-orange-500/40 p-2 mb-2">{t.session_error}</p>}
          <LoginForm settings={settings} refresh={refresh} />
        </>
      )}
    </Panel>
  );
}
