import { Link, useLocation } from "react-router-dom";
import { SystemTester } from "@/components/SystemTester";
import { Activity, AlertTriangle, LogOut, CreditCard, Shield, LayoutDashboard, Trophy, MessageCircle, BarChart3, Mic, Rocket, ScrollText, HelpCircle, Crosshair, ClipboardCheck, Gauge, History, Brain } from "lucide-react";
import { useAuth } from "@/context/AuthContext";
import { fmtDate } from "@/lib/api";
import LangSwitch from "@/components/LangSwitch";
import MarketVol from "@/components/MarketVol";
import { FocusBanner } from "@/components/FocusButton";

function AccessBadge({ u }) {
  if (!u) return null;
  if (u.is_admin) return <span data-testid="access-badge" className="text-[11px] font-mono px-2 py-1 border border-zinc-700 text-zinc-200">АДМИН</span>;
  const cls = u.full_access ? "text-[#00E676] border-green-500/40" : "text-[#F5A623] border-amber-500/40";
  const text = u.active_sub ? `ПОДПИСКА ДО ${fmtDate(u.sub_until)}` : u.active_trial ? `ПРОБНЫЙ ДО ${fmtDate(u.trial_until)}` : "ТОЛЬКО ДЕМО";
  return <span data-testid="access-badge" className={`text-[11px] font-mono px-2 py-1 border ${cls}`}>{text}</span>;
}

function NavLink({ to, icon: Icon, label, testId }) {
  const active = useLocation().pathname === to;
  return (
    <Link to={to} data-testid={testId}
      className={`flex items-center gap-1 text-[11px] px-2 py-1 border transition-colors ${active ? "bg-white text-black border-white" : "border-zinc-800 text-zinc-300 hover:bg-zinc-800"}`}>
      <Icon size={12} /> {label}
    </Link>
  );
}

export default function TopBar({ status }) {
  const { user, logout } = useAuth();
  const real = status?.pocket?.connected && status?.pocket?.account === "real";
  return (
    <header className="flex flex-wrap gap-3 items-center justify-between border-b border-zinc-800 pb-3 mb-4">
      <div className="basis-full min-w-0 max-w-full border-b border-zinc-900 pb-2"><MarketVol /></div>
      <div className="flex min-w-0 max-w-full items-center gap-3">
        <div className="w-7 h-7 bg-white text-black grid place-items-center"><Activity size={16} strokeWidth={2} /></div>
        <div className="min-w-0">
          <h1 className="text-xl font-bold tracking-tighter leading-none">SIGNAL//TRADER</h1>
          <p className="text-[11px] text-zinc-400 break-all">{user?.email}</p>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {real && (
          <span data-testid="real-mode-banner" className="flex items-center gap-1 text-[11px] font-semibold text-[#FF3B30] border border-red-500/40 px-2 py-1">
            <AlertTriangle size={12} /> РЕАЛЬНЫЙ СЧЁТ
          </span>
        )}
        {status && (
          <span data-testid="auto-trade-indicator" className={`text-[11px] font-mono px-2 py-1 border ${status.auto_trade ? "text-[#00E676] border-green-500/40" : "text-zinc-400 border-zinc-800"}`}>
            AUTO {status.auto_trade ? "ON" : "OFF"}
          </span>
        )}
        <SystemTester />
        <LangSwitch />
        <AccessBadge u={user} />
        <NavLink to="/" icon={LayoutDashboard} label="Терминал" testId="nav-dashboard" />
        <NavLink to="/stats" icon={BarChart3} label="Статистика" testId="nav-stats" />
        <NavLink to="/recon" icon={ClipboardCheck} label="Сверка" testId="nav-recon" />
        <NavLink to="/ai-analytics" icon={Brain} label="ИИ аналитика" testId="nav-ai-analytics" />
        <NavLink to="/listen" icon={Mic} label="Слушать эфир" testId="nav-listen" />
        <NavLink to="/special" icon={Rocket} label="Спецпроекты" testId="nav-special" />
        <NavLink to="/own" icon={Crosshair} label="Свои сигналы" testId="nav-own" />
        <NavLink to="/history" icon={History} label="История сигналов" testId="nav-history" />
        <NavLink to="/ratings" icon={Trophy} label="Рейтинг" testId="nav-ratings" />
        <NavLink to="/billing" icon={CreditCard} label="Подписка" testId="nav-billing" />
        <NavLink to="/support" icon={MessageCircle} label="Поддержка" testId="nav-support" />
        <NavLink to="/help" icon={HelpCircle} label="Справка" testId="nav-help" />
        {user?.is_admin && <NavLink to="/admin" icon={Shield} label="Админ" testId="nav-admin" />}
        {user?.is_admin && <NavLink to="/logs" icon={ScrollText} label="Журнал" testId="nav-logs" />}
        {user?.is_admin && <NavLink to="/resources" icon={Gauge} label="Ресурсы" testId="nav-resources" />}
        <button data-testid="logout-btn" onClick={logout} className="flex items-center gap-1 text-[11px] px-2 py-1 border border-zinc-800 text-zinc-300 hover:bg-zinc-800">
          <LogOut size={12} /> Выйти
        </button>
      </div>
      <div className="basis-full"><FocusBanner /></div>
    </header>
  );
}
