import { useEffect, useState } from "react";
import { useLocation } from "react-router-dom";
import { HelpCircle, X } from "lucide-react";
import AssistantChat from "@/components/help/AssistantChat";
import SystemHealth from "@/components/help/SystemHealth";

export const askAI = (q) => window.dispatchEvent(new CustomEvent("ask-ai", { detail: q }));

export default function HelpWidget() {
  const [open, setOpen] = useState(false);
  const [seed, setSeed] = useState(null);
  const loc = useLocation();
  const onHelp = loc.pathname === "/help";
  useEffect(() => {
    if (onHelp) return undefined;
    const f = (e) => { setOpen(true); setSeed({ q: e.detail, n: Date.now() }); };
    window.addEventListener("ask-ai", f);
    return () => window.removeEventListener("ask-ai", f);
  }, [onHelp]);
  if (loc.pathname === "/login" || loc.pathname === "/help") return null;
  return (
    <>
      {open && (
        <div data-testid="help-widget" className="fixed bottom-20 right-5 z-50 w-[380px] max-w-[calc(100vw-2.5rem)] h-[520px] max-h-[70vh] bg-zinc-950 border border-zinc-700 shadow-2xl flex flex-col p-3">
          <div className="flex items-center justify-between mb-2">
            <span className="text-sm font-semibold">ИИ-помощник</span>
            <button data-testid="help-close" onClick={() => setOpen(false)} className="text-zinc-400 hover:text-white"><X size={14} /></button>
          </div>
          <SystemHealth onAsk={(q) => setSeed({ q, n: Date.now() })} />
          <AssistantChat seed={seed} onSeedUsed={() => setSeed(null)} className="flex-1 min-h-0" />
        </div>
      )}
      <button data-testid="help-fab" onClick={() => setOpen((o) => !o)} title="ИИ-справочник: как всё работает"
        className="fixed bottom-5 right-5 z-50 w-12 h-12 rounded-full bg-white text-black flex items-center justify-center shadow-lg hover:scale-105 transition-transform">
        <HelpCircle size={22} />
      </button>
    </>
  );
}
