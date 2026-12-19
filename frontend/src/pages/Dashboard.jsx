import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import TopBar from "@/components/TopBar";
import TelegramPanel from "@/components/TelegramPanel";
import PoAccounts from "@/components/PoAccounts";
import PocketPanel from "@/components/PocketPanel";
import BotPanel from "@/components/BotPanel";
import VirtualDemo from "@/components/VirtualDemo";
import SignalFeed from "@/components/SignalFeed";
import TradesTable from "@/components/TradesTable";
import ChannelStats from "@/components/ChannelStats";
import YouTubePanel from "@/components/YouTubePanel";
import OptimizerPanel from "@/components/OptimizerPanel";
import SessionJournal from "@/components/SessionJournal";
import TraderCompare from "@/components/TraderCompare";
import VolatilityPanel from "@/components/VolatilityPanel";
import { playSignalAlert, requestSignalAlerts, showSignalNotification } from "@/lib/signalAlerts";

import LiveAdvisor from "@/components/LiveAdvisor";

function useDashboard() {
  const [data, setData] = useState({ status: null, settings: null, signals: null, trades: [], stats: null, channels: [] });
  const refresh = useCallback(async () => {
    try {
      const keys = ["status", "settings", "signals", "trades", "stats", "channels"];
      const res = await Promise.allSettled(["/status", "/settings", "/signals", "/trades", "/stats", "/stats/channels"].map((u) => api.get(u)));
      setData((prev) => ({updated: [0,3,4].every(i => res[i].status === "fulfilled") ? Date.now() : 0, ...Object.fromEntries(keys.map((k, i) => [k, res[i].status === "fulfilled" ? res[i].value.data : prev?.[k]]))}));
    } catch (e) {
      console.error(e);
    }
  }, []);
  useEffect(() => {
    refresh();
    const t = setInterval(refresh, 3000);
    return () => clearInterval(t);
  }, [refresh]);
  return { ...data, refresh };
}

function initialNotificationPermission() {
  if (typeof window === "undefined" || !("Notification" in window)) return "unsupported";
  return window.Notification.permission;
}

function useSignalAlerts(signals) {
  const initialized = useRef(false);
  const notified = useRef(new Set());
  const [permission, setPermission] = useState(initialNotificationPermission);

  const enable = useCallback(async () => {
    try {
      const next = await requestSignalAlerts();
      setPermission(next);
    } catch {
      setPermission(initialNotificationPermission());
    }
  }, []);

  useEffect(() => {
    if (signals === null) return;
    if (!initialized.current) {
      signals.forEach((signal) => {
        if (signal.parsed?.is_signal) notified.current.add(signal.id);
      });
      initialized.current = true;
      return;
    }
    signals.forEach((signal) => {
      if (!signal.parsed?.is_signal || notified.current.has(signal.id)) return;
      notified.current.add(signal.id);
      playSignalAlert();
      showSignalNotification(signal);
    });
  }, [signals]);

  return { permission, enable };
}

export default function Dashboard() {
  const { status, settings, signals, trades, stats, channels, updated, refresh } = useDashboard();
  const signalAlerts = useSignalAlerts(signals);
  const visibleSignals = signals || [];
  return (
    <div className="w-full min-h-screen bg-zinc-950 p-4 lg:p-6 text-zinc-100">
      <TopBar status={status} />
      <div className="grid grid-cols-1 md:grid-cols-12 gap-4">
        <aside className="md:col-span-4 lg:col-span-3 flex flex-col gap-4">
          <TelegramPanel status={status} settings={settings} refresh={refresh} />
          <YouTubePanel tgChannels={status?.telegram?.channels || []} settings={settings} refresh={refresh} />
          <PocketPanel status={status} settings={settings} refresh={refresh} />
          <PoAccounts status={status} settings={settings} />
          <BotPanel status={status} settings={settings} refresh={refresh} />
        </aside>
        <main className="md:col-span-8 lg:col-span-9 flex flex-col gap-4">
          <VirtualDemo stats={stats} settings={settings} refresh={refresh} />
          <ChannelStats rows={channels} />
          <SessionJournal />
          <TraderCompare />
          <VolatilityPanel settings={settings} refresh={refresh} />
          <OptimizerPanel />
          <SignalFeed signals={visibleSignals} refresh={refresh} signalAlerts={signalAlerts} />
        </main>
        <div className="col-span-full">
          <TradesTable trades={trades} stats={stats} />
        </div>
      </div>
      <LiveAdvisor {...{status, stats, trades, updated}} />
      <p className="text-[10px] text-zinc-500 mt-4">Pocket Option подключается через неофициальный протокол. Торговля бинарными опционами связана с высоким риском потери средств.</p>
    </div>
  );
}
