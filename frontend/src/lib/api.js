import axios from "axios";
import { toast } from "sonner";

export const api = axios.create({ baseURL: `${process.env.REACT_APP_BACKEND_URL}/api`, withCredentials: true });

let refreshing = null;
const pause = (ms) => new Promise((r) => setTimeout(r, ms));

// Refresh the session; transient failures (network, 5xx, server switching) are retried and never log the user out.
export async function refreshSession() {
  for (let i = 0; ; i++) {
    try {
      return await api.post("/auth/refresh", null, { _noAuthRetry: true });
    } catch (e) {
      if (e.response?.status === 401 || i >= 4) throw e;
      await pause(1000 * (i + 1));
    }
  }
}
api.interceptors.response.use(
  (r) => r,
  async (err) => {
    const cfg = err.config;
    if (err.response?.status === 503 && err.response.headers?.["x-cluster-retry"] === "1" && (cfg._cr || 0) < 4) {
      cfg._cr = (cfg._cr || 0) + 1;
      await new Promise((r) => setTimeout(r, 700 * cfg._cr));
      return api(cfg);
    }
    if (err.response?.status === 401 && !cfg._retry && !cfg.url.startsWith("/auth/")) {
      cfg._retry = true;
      try {
        refreshing = refreshing || refreshSession().finally(() => (refreshing = null));
        await refreshing;
        return api(cfg);
      } catch (e) {
        if (e.response?.status === 401) window.dispatchEvent(new Event("auth:expired"));
      }
    }
    return Promise.reject(err);
  }
);

const FIELD_RU = { min_stake: "Мин. ставка", max_stake: "Макс. ставка", daily_stop: "Стоп/день", name: "Название" };

function ruMsg(e) {
  const f = FIELD_RU[e.loc?.[e.loc.length - 1]] || "";
  const m = e.msg.replace(/^Value error, /, "")
    .replace(/Input should be greater than or equal to (\S+)/, "должно быть не меньше $1")
    .replace(/Input should be less than or equal to (\S+)/, "должно быть не больше $1")
    .replace(/Input should be a valid number.*/, "должно быть числом")
    .replace(/String should have at least (\d+) characters?/, "слишком короткое значение")
    .replace(/Field required/, "обязательное поле");
  return f ? `${f}: ${m}` : m;
}

export function formatDetail(detail) {
  if (detail == null) return "Что-то пошло не так";
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((e) => (e && typeof e.msg === "string" ? ruMsg(e) : JSON.stringify(e))).join(" ");
  if (typeof detail.msg === "string") return detail.msg;
  return String(detail);
}

export const errMsg = (e) => formatDetail(e?.response?.data?.detail ?? e?.message);

export async function call(fn, okText) {
  try {
    const r = await fn();
    if (okText) toast.success(okText);
    return r?.data ?? true;
  } catch (e) {
    toast.error(errMsg(e));
    return null;
  }
}

export const STRATEGY_LABELS = {
  fixed: "Фиксированная",
  percent: "% от баланса",
  martingale: "Мартингейл",
  fixed_martingale: "Фикс. + Мартингейл",
  percent_martingale: "% от баланса + Мартингейл",
};

export const STRATEGY_COLORS = {
  fixed: "#3B82F6",
  percent: "#A855F7",
  martingale: "#F59E0B",
  fixed_martingale: "#14B8A6",
  percent_martingale: "#F97316",
};

import { locale } from "@/lib/i18n";

export const fmt = (n, d = 2) =>
  n === null || n === undefined ? "—" : Number(n).toLocaleString(locale(), { minimumFractionDigits: d, maximumFractionDigits: d });

export const fmtTime = (iso) =>
  iso ? new Date(iso).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "—";

export const fmtDate = (iso) =>
  iso ? new Date(iso).toLocaleString(locale(), { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" }) : "—";
