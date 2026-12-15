import { useCallback, useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { Send, ThumbsDown, ThumbsUp, RotateCcw, Bot } from "lucide-react";
import { api } from "@/lib/api";
import { Md } from "@/components/help/Md";

const newSid = () => `s-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`;

function useSession() {
  const [sid, setSid] = useState(() => localStorage.getItem("help_sid") || newSid());
  useEffect(() => localStorage.setItem("help_sid", sid), [sid]);
  return [sid, () => setSid(newSid())];
}

function Msg({ m, onRate }) {
  return (
    <div data-testid={`help-msg-${m.id}`} className="flex flex-col gap-1">
      <div className="self-end max-w-[85%] bg-zinc-800 px-2 py-1 text-zinc-100">{m.q}</div>
      {m.a ? (
        <div className="max-w-[95%] border border-zinc-800 px-2 py-1.5 text-zinc-300">
          {m.offline && (
            <div data-testid="help-offline-badge" className="mb-1 flex items-center gap-1 text-[10px] text-[#F5A623]">
              <Bot size={10} /> Ответ без модели ИИ (локальная диагностика){m.err ? `: ${m.err}` : ""}
            </div>
          )}
          <Md text={m.a} />
          {m.id && !m.pending && (
            <div className="flex gap-2 mt-1 text-zinc-500">
              <button data-testid={`help-good-${m.id}`} onClick={() => onRate(m, true)} className={m.good === true ? "text-[#00E676]" : "hover:text-zinc-200"}><ThumbsUp size={12} /></button>
              <button data-testid={`help-bad-${m.id}`} onClick={() => onRate(m, false)} className={m.good === false ? "text-[#FF3B30]" : "hover:text-zinc-200"}><ThumbsDown size={12} /></button>
            </div>
          )}
        </div>
      ) : <div className="text-zinc-500 font-mono animate-pulse">думаю…</div>}
    </div>
  );
}

export default function AssistantChat({ seed, onSeedUsed, listen = false, className = "" }) {
  const [sid, reset] = useSession();
  const [msgs, setMsgs] = useState([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const box = useRef(null);
  const busyRef = useRef(false);
  const lastSeed = useRef(null);
  const loc = useLocation();
  useEffect(() => {
    api.get("/assistant/history", { params: { session_id: sid } })
      .then((r) => setMsgs((cur) => [...r.data, ...cur.filter((m) => m.tmp && !r.data.some((h) => h.id === m.id))]))
      .catch(() => {});
  }, [sid]);
  useEffect(() => { box.current?.scrollTo(0, box.current.scrollHeight); }, [msgs]);
  const send = useCallback(async (q) => {
    if (!q.trim() || busyRef.current) return;
    busyRef.current = true; setBusy(true); setText("");
    const tmp = `tmp-${Date.now()}`;
    setMsgs((l) => [...l, { tmp, q, pending: true }]);
    try {
      const r = (await api.post("/assistant/chat", { session_id: sid, message: q, page: loc.pathname })).data;
      setMsgs((l) => l.map((m) => (m.tmp === tmp ? { ...r, tmp } : m)));
    } catch (e) {
      setMsgs((l) => l.map((m) => (m.tmp === tmp ? { tmp, q, a: `Ошибка: ${e?.response?.data?.detail || "ИИ недоступен"}` } : m)));
    }
    busyRef.current = false; setBusy(false);
  }, [sid, loc.pathname]);
  useEffect(() => {
    if (seed && lastSeed.current !== seed.n) { lastSeed.current = seed.n; send(seed.q); onSeedUsed?.(); }
  }, [seed]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!listen) return undefined;
    const f = (e) => send(e.detail);
    window.addEventListener("ask-ai", f);
    return () => window.removeEventListener("ask-ai", f);
  }, [listen, send]);
  const rate = async (m, good) => { await api.post("/assistant/feedback", { id: m.id, good }); setMsgs((l) => l.map((x) => (x.id === m.id ? { ...x, good } : x))); };
  const [healthSeen, setHealthSeen] = useState(false);
  return (
    <div data-testid="help-chat" className={`flex flex-col gap-2 text-xs ${className}`}>
      {!healthSeen && msgs.length === 0 && (
        <button data-testid="help-diagnosis-cta" onClick={() => { setHealthSeen(true); send("Почему не идут сделки? Проверь систему и историю."); }}
          className="border border-amber-500/40 bg-amber-500/10 text-[#F5A623] px-2 py-1.5 text-left hover:bg-amber-500/20 transition-colors">
          Сделки не идут? Нажмите — проверю систему и покажу причину
        </button>
      )}
      <div ref={box} className="flex-1 overflow-y-auto scroll-thin flex flex-col gap-3 pr-1">
        {msgs.length === 0 && <div className="text-zinc-500">Спросите, как работает любая функция, или что улучшить по вашей истории: «какая стратегия лучше?», «почему заблокировалась торговля?», «как влияет перекрытие?»</div>}
        {msgs.map((m, i) => <Msg key={m.tmp || m.id || i} m={m} onRate={rate} />)}
      </div>
      <form onSubmit={(e) => { e.preventDefault(); send(text); }} className="flex gap-1">
        <button type="button" data-testid="help-new-chat" title="Новый диалог" onClick={() => { reset(); setMsgs([]); }} className="border border-zinc-800 px-2 hover:bg-zinc-800"><RotateCcw size={12} /></button>
        <input data-testid="help-input" value={text} onChange={(e) => setText(e.target.value)} placeholder="Ваш вопрос…" className="flex-1 h-8 bg-zinc-950 border border-zinc-800 px-2 text-zinc-100 outline-none focus:border-zinc-500" />
        <button data-testid="help-send" disabled={busy} className="bg-white text-black px-3 disabled:opacity-50"><Send size={12} /></button>
      </form>
    </div>
  );
}
