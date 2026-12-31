import { memo, useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/lib/api";
import { reuseIfSame, visibleInterval } from "@/lib/perf.mjs";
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

// The terminal re-renders thousands of chart points; only hand React new objects when a response changed.
const VirtualDemoView = memo(VirtualDemo);
const ChannelStatsView = memo(ChannelStats);
const VolatilityPanelView = memo(VolatilityPanel);
const SignalFeedView = memo(SignalFeed);
const TradesTableView = memo(TradesTable);
const SessionJournalView = memo(SessionJournal);
const TraderCompareView = memo(TraderCompare);
const OptimizerPanelView = memo(OptimizerPanel);

const LIGHT_EVERY_MS = 3000;
// /stats carries the whole equity history (MBs, tens of seconds on the server): every 10th tick, never two at once.
const HEAVY_EVERY_TICKS = 10;

function useDashboard() {
  const [data, setData] = useState({ status: null, settings: null, signals: null, trades: [], stats: null, channels: [] });
  const ticks = useRef(0);
  const cache = useRef(new Map());
  const busy = useRef({ light: 0, heavy: 0 });
  const load = useCallback(async (heavy, fromTimer) => {
    const kind = heavy ? "heavy" : "light";
    if (fromTimer && busy.current[kind] > 0) return;
    busy.current[kind] += 1;
    try {
      const all = [["status", "/status"], ["settings", "/settings"], ["signals", "/signals"], ["trades", "/trades"], ["stats", "/stats"], ["channels", "/stats/channels"]];
      const list = heavy ? all : all.filter(([k]) => k !== "stats" && k !== "channels");
      const res = await Promise.allSettled(list.map(([, u]) => api.get(u, { transformResponse: (r) => r })));
      const got = [];
      list.forEach(([k], i) => {
        if (res[i].status !== "fulfilled") return;
        try { got.push([k, reuseIfSame(cache.current, k, res[i].value.data)]); } catch (e) { console.error(e); }
      });
      setData((prev) => {
        const changed = got.filter(([k, v]) => prev[k] !== v);
        if (!changed.length) return prev;
        const next = { ...prev };
        changed.forEach(([k, v]) => { next[k] = v; });
        return next;
      });
    } catch (e) {
      console.error(e);
    } finally {
      busy.current[kind] -= 1;
    }
  }, []);
  const refresh = useCallback(() => load(true), [load]);
  useEffect(() => {
    load(true);
    return visibleInterval(() => {
      ticks.current += 1;
      load(ticks.current % HEAVY_EVERY_TICKS === 0 && busy.current.heavy === 0, true);
    }, LIGHT_EVERY_MS);
  }, [load]);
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

  return useMemo(() => ({ permission, enable }), [permission, enable]);
}

export default function Dashboard() {
  const { status, settings, signals, trades, stats, channels, refresh } = useDashboard();
  const signalAlerts = useSignalAlerts(signals);
  const visibleSignals = useMemo(() => signals || [], [signals]);
  // Charts render in an interruptible background pass, so clicks and typing are not blocked by a stats update.
  const chartStats = useDeferredValue(stats);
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
          <VirtualDemoView stats={chartStats} settings={settings} refresh={refresh} />
          <ChannelStatsView rows={channels} />
          <SessionJournalView />
          <TraderCompareView />
          <VolatilityPanelView settings={settings} refresh={refresh} />
          <OptimizerPanelView />
          <SignalFeedView signals={visibleSignals} refresh={refresh} signalAlerts={signalAlerts} />
        </main>
        <div className="col-span-full">
          <TradesTableView trades={trades} stats={chartStats} lostLimit={settings?.max_overlaps} seriesCap={settings?.plan_series_max_overlaps} />
        </div>
      </div>
      <p className="text-[10px] text-zinc-500 mt-4">Pocket Option подключается через неофициальный протокол. Торговля бинарными опционами связана с высоким риском потери средств.</p>
    </div>
  );
}
