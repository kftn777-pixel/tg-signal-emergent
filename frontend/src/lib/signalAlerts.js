function notificationPermission() {
  if (typeof window === "undefined" || !("Notification" in window)) return "unsupported";
  return window.Notification.permission;
}

export async function requestSignalAlerts() {
  if (notificationPermission() !== "default") return notificationPermission();
  return window.Notification.requestPermission();
}

export function playSignalAlert() {
  if (typeof window === "undefined") return;
  const AudioContextClass = window.AudioContext || window.webkitAudioContext;
  if (!AudioContextClass) return;

  let context;
  try {
    context = new AudioContextClass();
  } catch {
    return;
  }
  const start = () => {
    const now = context.currentTime;
    const oscillator = context.createOscillator();
    const gain = context.createGain();
    oscillator.type = "sine";
    oscillator.frequency.setValueAtTime(880, now);
    oscillator.frequency.exponentialRampToValueAtTime(660, now + 0.28);
    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.exponentialRampToValueAtTime(0.18, now + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.32);
    oscillator.connect(gain);
    gain.connect(context.destination);
    oscillator.onended = () => context.close();
    oscillator.start(now);
    oscillator.stop(now + 0.34);
  };

  if (context.state === "suspended") {
    context.resume().then(start).catch(() => context.close());
  } else {
    start();
  }
}

export function showSignalNotification(signal) {
  if (notificationPermission() !== "granted") return false;
  const parsed = signal.parsed || {};
  const direction = parsed.direction === "call" ? "покупка" : "продажа";
  const asset = parsed.po_asset || parsed.asset || "сигнал";
  const expiry = parsed.expiry_seconds ? ` · ${parsed.expiry_seconds}с` : "";
  const entry = parsed.entry_time ? ` · вход ${parsed.entry_time}` : "";
  try {
    const notification = new window.Notification("Новый торговый сигнал", {
      body: `${asset} · ${direction}${expiry}${entry}`,
      tag: `signal-${signal.id}`,
    });
    notification.onclick = () => {
      window.focus();
      notification.close();
    };
    return true;
  } catch {
    return false;
  }
}
