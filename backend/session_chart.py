"""После сессии: минутный график Pocket Option с нашими входами/выходами и входами/выходами трейдера + таблица сравнения.

Отчёт только читает историю (сигналы, сделки, свечи) — ставок не открывает. Свечи берутся ТОЛЬКО у Pocket Option:
поток REAL, затем DEMO, затем сохранённые свечи PO (db.twin_candles / db.po_candles); Yahoo и другие источники не используются.
Каждая цена несёт источник: «по скрину» (цена напечатана на скрине трейдера), «по истории PO REAL/DEMO» (свеча PO в момент входа/
выхода), «нет данных» — цена не выдумывается. Время на картинках — МСК (часы трейдера).

Отчёт строится после закрытия сессии (sessrep.plan_report_later, twin_alex.report_later — после их задержки), в фоне с таймаутом;
картинки рисуются в отдельном потоке. Хранится в db.session_charts (PNG/JPEG + JSON) и отдаётся журналу сессий:
GET /api/sessions/{id}/chart.png | table.png | table.json, POST /api/sessions/{id}/chart (построить заново), POST /api/session-chart/backfill.
"""
import asyncio
import io
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from auth import get_current_user

log = logging.getLogger("session_chart")
router = APIRouter(prefix="/api")
MSK = ZoneInfo("Europe/Moscow")
PRE_S, POST_S = 180, 120                 # chart window: 3 min before the first entry, 2 min after the last exit
MAX_WINDOW_S = 6 * 3600
BUILD_TIMEOUT_S = 240
SEND_TIMEOUT_S = 60
MAX_PX = 1600
MAX_BYTES = 1_500_000                    # PNG above this is stored/sent as JPEG q80 (Telegram photo limit is 10 MB)
BACKFILL_MAX = 5
ACCOUNTS = ("virtual", "real_virtual", "demo", "real")
ACC_RU = {"virtual": "Виртуально", "real_virtual": "REAL-сверка", "demo": "PO DEMO", "real": "PO REAL", "trader": "Трейдер"}
ACC_SHORT = {"virtual": "ВИРТ", "real_virtual": "R-СВ", "demo": "DEMO", "real": "REAL", "trader": "ТРЕЙД"}
PRIMARY = ("real", "demo", "real_virtual", "virtual")
COLORS = {"virtual": "#38BDF8", "real_virtual": "#A78BFA", "demo": "#F59E0B", "real": "#F43F5E", "trader": "#FACC15"}
X_OFF = {"virtual": -0.18, "real_virtual": -0.06, "demo": 0.06, "real": 0.18, "trader": 0.0}
RES_SHORT = {"win": "W", "loss": "L", "draw": "=", None: "—"}
NO_DATA = "нет данных"
STORED = "PO (сохранённые свечи)"
SHOT = "по скрину"
_tasks: set = set()

OPEN_T_RX = re.compile(r"(?:время\s+открытия|открыт\w*\s+в|open(?:ed)?\s*(?:time|at))\s*[:\-]?\s*(\d{1,2}):(\d{2}):(\d{2})(?:[.,](\d{1,3}))?", re.I)
OPEN_P_RX = re.compile(r"(?:(?:цена|курс)\s+(?:открытия|входа)|open(?:ing)?\s+price|entry\s+price)\s*[:\-]?\s*(\d{1,6}[.,]\d{2,6})", re.I)
CLOSE_P_RX = re.compile(r"(?:(?:цена|курс)\s+(?:закрытия|выхода)|clos(?:e|ing)\s+price|exit\s+price)\s*[:\-]?\s*(\d{1,6}[.,]\d{2,6})", re.I)


def _db():
    import db as dbmod
    return dbmod.db


async def _settings(uid: str) -> dict:
    import db as dbmod
    return await dbmod.get_settings(uid)


def cfg(s: dict) -> dict:
    """Missing key = ON; an explicit False is kept (round-trips through the API)."""
    return {"session_chart_on": s.get("session_chart_on") is not False, "session_chart_tg": s.get("session_chart_tg") is not False}


# ── pure helpers ─────────────────────────────────────────────────────────────────────────────────────────────

def pair_key(a) -> str:
    return re.sub(r"[^A-Z]", "", str(a or "").upper().replace("_OTC", "").replace(" OTC", ""))


def pair_label(po_asset: str) -> str:
    a = str(po_asset or "")
    base = pair_key(a)
    return f"{base[:3]}/{base[3:]}" + (" OTC" if a.lower().endswith("_otc") else "")


def _ts(iso_ts) -> float | None:
    try:
        return datetime.fromisoformat(str(iso_ts)).timestamp()
    except (TypeError, ValueError):
        return None


def _hms(ts, ms: bool = False) -> str:
    if ts is None:
        return "—"
    d = datetime.fromtimestamp(ts, MSK)
    return d.strftime("%H:%M:%S") + (f".{int(d.microsecond / 1000):03d}" if ms and d.microsecond else "")


def _pf(v) -> str:
    return "—" if v is None else f"{v:.6f}".rstrip("0").rstrip(".")


def decimals(*vals) -> int:
    out = 0
    for v in vals:
        if v is None:
            continue
        s = f"{float(v):.6f}".rstrip("0")
        out = max(out, len(s.split(".")[1]) if "." in s else 0)
    return min(max(out, 1), 6)


def points(a, b) -> int | None:
    """Price difference a − b in points of the pair's quote precision."""
    if a is None or b is None:
        return None
    return int(round((float(a) - float(b)) * 10 ** decimals(a, b)))


def outcome(direction, op, cp):
    if direction not in ("call", "put") or op is None or cp is None:
        return None
    import result_guard
    return result_guard.outcome(direction, op, cp)


def parse_shot(text: str) -> dict:
    """What a trader screenshot states itself: «Время открытия 15:02:59.934», «Цена открытия 1.23456», «Цена закрытия …»."""
    t = " ".join(str(text or "").split())
    out = {}
    m = OPEN_T_RX.search(t)
    if m:
        h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if h < 24 and mi < 60 and s < 60:
            out["open_hms"] = (h, mi, s, int((m.group(4) or "0").ljust(3, "0")))
    for key, rx in (("open_price", OPEN_P_RX), ("close_price", CLOSE_P_RX)):
        m = rx.search(t)
        if m:
            out[key] = float(m.group(1).replace(",", "."))
    return out


def candle_map(candles: list) -> dict:
    return {int(c["t"]): c for c in candles or []}


def price_at(cmap: dict, ts: float, side: str):
    """PO candle price at moment ts: entry — open of its candle (late in the minute = that candle's close, the next open);
    exit — close of the candle that ends at/after ts. Precision: one minute (PO history has 1-minute candles)."""
    if ts is None or not cmap:
        return None
    m = int(ts // 60 * 60)
    off = ts - m
    c, prev = cmap.get(m), cmap.get(m - 60)
    if side == "entry":
        if off <= 30:
            return c["o"] if c else (prev["c"] if prev else None)
        return c["c"] if c else None
    if off < 30:
        return prev["c"] if prev else (c["o"] if c else None)
    return c["c"] if c else None


def minute_ts_of_trade(t: dict) -> int:
    """Candle a trade of ours belongs to (a boundary entry sent just before the close belongs to the next candle)."""
    if t.get("s_before_close") is not None and t.get("sent_at"):
        ts = _ts(t["sent_at"]) + float(t["s_before_close"]) + 0.5
    else:
        ts = (_ts(t.get("opened_at")) or 0) + 1.5
    return int(ts // 60 * 60)


def account_of(t: dict, strategy: str) -> str | None:
    if t.get("kind") == "pocket" and t.get("po_trade_id"):
        return "real" if t.get("account") == "real" else "demo"
    if t.get("kind") == "virtual" and t.get("shadow") and t.get("strategy") == "real_shadow":
        return "real_virtual"
    if t.get("kind") == "virtual" and not t.get("shadow") and t.get("strategy") == strategy:
        return "virtual"
    return None


def _src_short(src) -> str:
    s = str(src or "").lower()
    if not s:
        return NO_DATA
    if "скрин" in s:
        return "скрин"
    if "real" in s or "реал" in s:
        return "PO REAL"
    if "demo" in s or "демо" in s:
        return "PO DEMO"
    if "сохран" in s:
        return "сохр. PO"
    if "свеч" in s or "истори" in s:
        return "история PO"
    return s[:14]


def our_leg(t: dict, acc: str, sig: dict | None) -> dict:
    """One trade of ours as the report shows it: result of a virtual row from its own prices (PR #43), the PO deal's result
    separately (broker_result)."""
    op, cp = t.get("open_price"), t.get("close_price")
    ts = _ts(t.get("opened_at"))
    expiry = int(t.get("expiry") or 60)
    stored = t.get("result")
    res = stored
    recomputed = False
    if t.get("kind") == "virtual" and t.get("result_source") != "broker":
        by_price = outcome(t.get("direction"), op, cp)
        if by_price and stored in ("win", "loss", "draw") and by_price != stored:
            recomputed = True
        res = by_price or stored
    profit = t.get("profit")
    if recomputed:
        import result_guard
        profit = result_guard.profit_for(t.get("amount") or 0, t.get("payout"), res)
    ov = ((sig or {}).get("parsed") or {}).get("overlap") or {}
    depth = t.get("series_leg")
    if depth is None:
        depth = ov.get("depth") or (1 if t.get("overlap") else 0)
    return {"account": acc, "id": t.get("id"), "ts": ts, "exit_ts": (ts + expiry) if ts is not None else None, "expiry": expiry,
            "minute": minute_ts_of_trade(t) if ts is not None else None, "pair": pair_key(t.get("asset")), "po_asset": t.get("asset"),
            "direction": t.get("direction"), "signal_direction": t.get("signal_direction"),
            "open": op, "open_src": t.get("open_price_source") or t.get("price_source") or (NO_DATA if op is None else "сделка"),
            "close": cp, "close_src": t.get("close_price_source") or t.get("price_source") or (NO_DATA if cp is None else "сделка"),
            "result": res if res in ("win", "loss", "draw") else None, "status": t.get("status"), "recomputed": recomputed,
            "broker_result": t.get("broker_result"), "profit": profit, "amount": t.get("amount"), "payout": t.get("payout"),
            "mg_step": t.get("mg_step"), "stake_step": t.get("stake_step"), "depth": int(depth or 0)}


def trader_price(leg: dict, cmap: dict, csrc: str | None) -> dict:
    """Entry/exit price of the trader's leg: printed on his screenshot, else the PO candle at his entry/exit moment."""
    out = {}
    for side, key, ts in (("entry", "open", leg["ts"]), ("exit", "close", leg["exit_ts"])):
        shot = leg.get("shot_" + key)
        if shot is not None:
            out[key], out[key + "_src"] = shot, SHOT
            continue
        p = price_at(cmap, ts, side) if csrc else None
        if p is not None:
            out[key], out[key + "_src"] = p, f"по истории {csrc}"
        else:
            out[key], out[key + "_src"] = None, NO_DATA
    return out


def build_rows(trader: list, ours: list, notes: dict | None = None) -> list:
    """One row per (pair, minute): the trader's entry and ours side by side, extra/missed entries flagged."""
    notes = notes or {}
    keys = {}
    for lg in trader:
        keys.setdefault((lg["pair"], lg["minute"]), {"trader": None, "ours": {}})
        if keys[(lg["pair"], lg["minute"])]["trader"] is None:
            keys[(lg["pair"], lg["minute"])]["trader"] = lg
    for o in ours:
        if o["minute"] is None:
            continue
        keys.setdefault((o["pair"], o["minute"]), {"trader": None, "ours": {}})["ours"].setdefault(o["account"], []).append(o)
    rows = []
    for n, ((pair, minute), v) in enumerate(sorted(keys.items(), key=lambda kv: (kv[0][1], kv[0][0])), 1):
        tr, mine = v["trader"], v["ours"]
        prim_acc = next((a for a in PRIMARY if mine.get(a) and mine[a][0]["open"] is not None), None) or next((a for a in PRIMARY if mine.get(a)), None)
        prim = mine[prim_acc][0] if prim_acc else None
        row = {"n": n, "minute": minute, "pair": pair, "po_asset": (prim or tr or {}).get("po_asset"),
               "our_account": prim_acc, "our_time": prim["ts"] if prim else None, "trader_time": tr["ts"] if tr else None,
               "trader_time_src": tr.get("time_src") if tr else None,
               "our_direction": prim["direction"] if prim else None, "trader_direction": tr["direction"] if tr else None,
               "our_open": prim["open"] if prim else None, "our_open_src": prim["open_src"] if prim else None,
               "our_close": prim["close"] if prim else None, "our_close_src": prim["close_src"] if prim else None,
               "trader_open": tr.get("open") if tr else None, "trader_open_src": tr.get("open_src") if tr else None,
               "trader_close": tr.get("close") if tr else None, "trader_close_src": tr.get("close_src") if tr else None,
               "results": {a: {"result": mine[a][0]["result"], "profit": mine[a][0]["profit"], "broker_result": mine[a][0]["broker_result"],
                               "recomputed": mine[a][0]["recomputed"], "amount": mine[a][0]["amount"], "count": len(mine[a])}
                           for a in ACCOUNTS if mine.get(a)},
               "trader_result": tr.get("reported") if tr else None, "trader_result_how": tr.get("how") if tr else None,
               "trader_result_price": outcome(tr["direction"], tr.get("open"), tr.get("close")) if tr else None,
               "trader_depth": tr.get("depth") if tr else None,
               "our_depth": prim["depth"] if prim else None, "our_step": prim["mg_step"] if prim else None,
               "offset_s": round(prim["ts"] - tr["ts"], 2) if prim and tr and prim["ts"] is not None and tr["ts"] is not None else None,
               "diff_points": points(prim["open"], tr.get("open")) if prim and tr else None}
        if tr and prim:
            d_ours = prim.get("signal_direction") or prim["direction"]
            row["match"] = {"pair": True, "minute": True, "direction": d_ours == tr["direction"] if tr["direction"] else None}
            row["status"] = "совпал" if row["match"]["direction"] else ("направление трейдера неизвестно" if tr["direction"] is None else "против трейдера")
            row["note"] = ""
        elif tr:
            row["match"] = {"pair": False, "minute": False, "direction": False}
            row["status"] = "пропуск"
            row["note"] = (notes.get((pair, minute)) or "причина не записана")[:200]
        else:
            row["match"] = {"pair": False, "minute": False, "direction": False}
            row["status"] = "лишний вход"
            row["note"] = "у трейдера нет входа на эту свечу в этой паре"
        rows.append(row)
    for r in rows:
        other = next((x for x in rows if x["minute"] == r["minute"] and x is not r and x["status"] in ("пропуск", "лишний вход")), None)
        if other and r["status"] == "пропуск" and other["status"] == "лишний вход":
            r["note"] = f"вошли в другой паре ({pair_label(other['po_asset'] or other['pair'])} {DIR_S.get(other['our_direction'], '—')}) — " + r["note"]
        elif other and r["status"] == "лишний вход" and other["status"] == "пропуск":
            r["note"] = f"у трейдера на этой свече другая пара ({pair_label(other['po_asset'] or other['pair'])})"
    return rows


def _acc_stats(ours: list) -> dict:
    out = {}
    for a in ACCOUNTS:
        xs = [o for o in ours if o["account"] == a]
        if not xs:
            continue
        w = sum(o["result"] == "win" for o in xs)
        lo = sum(o["result"] == "loss" for o in xs)
        pays = [float(o["payout"]) for o in xs if o.get("payout") is not None]
        out[a] = {"trades": len(xs), "wins": w, "losses": lo, "draws": sum(o["result"] == "draw" for o in xs),
                  "stake": round(sum(float(o["amount"] or 0) for o in xs), 2), "pl": round(sum(float(o["profit"] or 0) for o in xs), 2),
                  "payout_avg": round(sum(pays) / len(pays), 1) if pays else None,
                  "broker_differs": sum(1 for o in xs if o.get("broker_result") and o["result"] and o["broker_result"] != o["result"])}
    return out


def summarize(rows: list, trader: list, ours: list, match: dict | None = None, claim: dict | None = None) -> dict:
    tr_rows = [r for r in rows if r["trader_direction"] is not None or r["trader_time"] is not None]
    matched = [r for r in rows if r.get("status") == "совпал"]
    offs = [r["offset_s"] for r in matched if r["offset_s"] is not None]
    diffs = [abs(r["diff_points"]) for r in matched if r["diff_points"] is not None]
    series = {}
    for lg in trader:
        series.setdefault(lg.get("series"), lg)
    t_price = [r["trader_result_price"] for r in tr_rows]
    return {"trader_legs": len(trader), "matched": len(matched), "matched_pct": round(len(matched) / len(trader) * 100, 1) if trader else None,
            "missed": sum(r["status"] == "пропуск" for r in rows), "extra": sum(r["status"] == "лишний вход" for r in rows),
            "against": sum(r["status"] == "против трейдера" for r in rows),
            "offset_avg_s": round(sum(offs) / len(offs), 2) if offs else None,
            "diff_points_avg": round(sum(diffs) / len(diffs), 1) if diffs else None,
            "trader_price_wins": sum(x == "win" for x in t_price), "trader_price_losses": sum(x == "loss" for x in t_price),
            "trader_series": len(series), "trader_series_won": sum(1 for s in series.values() if s.get("series_outcome") == "win"),
            "trader_series_lost": sum(1 for s in series.values() if s.get("series_outcome") == "loss"),
            "trader_prices": {"по скрину": sum(1 for lg in trader if lg.get("open_src") == SHOT),
                              "по истории PO": sum(1 for lg in trader if str(lg.get("open_src") or "").startswith("по истории")),
                              NO_DATA: sum(1 for lg in trader if lg.get("open_src") in (None, NO_DATA))},
            "accounts": _acc_stats(ours), "won_series_match": (match or {}).get("accounts") or {}, "trader_claim": claim}


def chart_model(pair: str, po_asset: str, trader: list, ours: list, candles: list, csrc: str | None, title: str, kpi: str) -> dict:
    """Everything the chart draws, in chart coordinates: x = minutes since the window start (candle i spans [i, i+1))."""
    times = [x for lg in trader for x in (lg["ts"], lg["exit_ts"]) if x is not None] + \
            [x for o in ours for x in (o["ts"], o["exit_ts"]) if x is not None]
    if not times:
        return {}
    t0 = int((min(times) - PRE_S) // 60 * 60)
    t1 = int(-(-(max(times) + POST_S) // 60) * 60)
    t0 = max(t0, t1 - MAX_WINDOW_S)
    cs = [c for c in candles or [] if t0 <= c["t"] < t1]
    xs = lambda ts: round((ts - t0) / 60, 4)  # noqa: E731
    markers, lines = [], []
    for o in ours:
        if o["ts"] is None:
            continue
        acc = o["account"]
        step = f"ш{o['mg_step']}" if o.get("mg_step") is not None else ""
        ov = f"п{o['depth']}" if o.get("depth") else ""
        if o["open"] is not None:
            markers.append({"who": "our", "account": acc, "kind": "entry", "ts": o["ts"], "x": round(xs(o["ts"]) + X_OFF[acc], 4), "y": o["open"],
                            "direction": o["direction"], "label": f"{ACC_SHORT[acc]} {_pf(o['open'])}", "src": _src_short(o["open_src"]),
                            "step": " ".join(x for x in (step, ov) if x)})
        else:
            markers.append({"who": "our", "account": acc, "kind": "entry_time", "ts": o["ts"], "x": round(xs(o["ts"]) + X_OFF[acc], 4), "y": None,
                            "direction": o["direction"], "result": o["result"], "label": f"{ACC_SHORT[acc]} цена: {NO_DATA}", "src": NO_DATA})
        if o["close"] is not None and o["exit_ts"] is not None:
            markers.append({"who": "our", "account": acc, "kind": "exit", "ts": o["exit_ts"], "x": round(xs(o["exit_ts"]) + X_OFF[acc], 4),
                            "y": o["close"], "result": o["result"], "label": f"{RES_SHORT.get(o['result'], '—')} {_pf(o['close'])}",
                            "src": _src_short(o["close_src"])})
        if o["open"] is not None and o["close"] is not None and o["exit_ts"] is not None:
            lines.append({"account": acc, "x0": round(xs(o["ts"]) + X_OFF[acc], 4), "y0": o["open"],
                          "x1": round(xs(o["exit_ts"]) + X_OFF[acc], 4), "y1": o["close"], "result": o["result"]})
    for lg in trader:
        if lg["open"] is not None:
            markers.append({"who": "trader", "account": "trader", "kind": "entry", "ts": lg["ts"], "x": xs(lg["ts"]), "y": lg["open"],
                            "direction": lg["direction"], "label": f"Т {_pf(lg['open'])} [{_src_short(lg['open_src'])}]", "src": lg["open_src"],
                            "step": f"п{lg['depth']}" if lg.get("depth") else ""})
        if lg["close"] is not None:
            markers.append({"who": "trader", "account": "trader", "kind": "exit", "ts": lg["exit_ts"], "x": xs(lg["exit_ts"]), "y": lg["close"],
                            "result": lg.get("reported") or lg.get("price_result"),
                            "label": f"Т {RES_SHORT.get(lg.get('reported') or lg.get('price_result'), '—')} {_pf(lg['close'])} [{_src_short(lg['close_src'])}]",
                            "src": lg["close_src"]})
        if lg["open"] is not None and lg["close"] is not None:
            lines.append({"account": "trader", "x0": xs(lg["ts"]), "y0": lg["open"], "x1": xs(lg["exit_ts"]), "y1": lg["close"],
                          "result": lg.get("reported") or lg.get("price_result")})
        elif lg["ts"] is not None:
            markers.append({"who": "trader", "account": "trader", "kind": "entry_time", "ts": lg["ts"], "x": xs(lg["ts"]), "y": None,
                            "direction": lg["direction"], "label": f"Т {_hms(lg['ts'])} цена: {NO_DATA}", "src": NO_DATA})
    return {"pair": pair, "po_asset": po_asset, "t0": t0, "t1": t1, "n": (t1 - t0) // 60, "title": title, "kpi": kpi,
            "candle_source": csrc if cs else None, "candles": [{"x": xs(c["t"]), **{k: c[k] for k in ("t", "o", "h", "l", "c")}} for c in cs],
            "markers": markers, "lines": lines, "no_candles": not cs}


# ── rendering (runs in a worker thread) ──────────────────────────────────────────────────────────────────────

def _font_path(bold: bool = False) -> str | None:
    import os
    import matplotlib
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    for p in (os.path.join(matplotlib.get_data_path(), "fonts", "ttf", name), f"/usr/share/fonts/truetype/dejavu/{name}"):
        if os.path.exists(p):
            return p
    return None


def _compress(png: bytes) -> tuple:
    """(bytes, mime): PNG as is when small, else JPEG quality 80, longest side ≤ MAX_PX."""
    from PIL import Image
    im = Image.open(io.BytesIO(png))
    if max(im.size) > MAX_PX:
        im.thumbnail((MAX_PX, MAX_PX))
        buf = io.BytesIO()
        im.save(buf, format="PNG", optimize=True)
        png = buf.getvalue()
    if len(png) <= MAX_BYTES:
        return png, "image/png"
    buf = io.BytesIO()
    im.convert("RGB").save(buf, format="JPEG", quality=80, optimize=True)
    return buf.getvalue(), "image/jpeg"


def render_chart(m: dict) -> bytes:
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.lines import Line2D
    fig = Figure(figsize=(16, 9), dpi=100, facecolor="#0b0d10")
    FigureCanvasAgg(fig)
    ax = fig.add_axes([0.06, 0.1, 0.78, 0.76])
    ax.set_facecolor("#0b0d10")
    ax.tick_params(colors="#a1a1aa", labelsize=9)
    for sp in ax.spines.values():
        sp.set_color("#27272a")
    ax.grid(True, color="#1f2329", linewidth=0.6)
    for c in m["candles"]:
        col = "#16a34a" if c["c"] >= c["o"] else "#dc2626"
        x = c["x"] + 0.5
        ax.vlines(x, c["l"], c["h"], color=col, linewidth=1.0, zorder=2)
        lo, hi = min(c["o"], c["c"]), max(c["o"], c["c"])
        ax.add_patch(__import__("matplotlib.patches", fromlist=["Rectangle"]).Rectangle(
            (c["x"] + 0.15, lo), 0.7, max(hi - lo, (c["h"] - c["l"]) * 0.01 or 1e-9), color=col, alpha=0.85, zorder=3))
    for ln in m["lines"]:
        col = COLORS[ln["account"]]
        ax.plot([ln["x0"], ln["x1"]], [ln["y0"], ln["y1"]], color=col, linewidth=2.2 if ln["account"] == "trader" else 1.4,
                linestyle="-" if ln["account"] == "trader" else "--", alpha=0.9, zorder=4)
    ys = [c["l"] for c in m["candles"]] + [c["h"] for c in m["candles"]] + [mk["y"] for mk in m["markers"] if mk["y"] is not None]
    lo_y, hi_y = (min(ys), max(ys)) if ys else (0, 1)
    pad = (hi_y - lo_y) * 0.12 or abs(hi_y) * 0.0005 or 1
    for mk in m["markers"]:
        col = COLORS[mk["account"]]
        trader = mk["who"] == "trader"
        if mk["kind"] == "entry":
            shape = "^" if mk.get("direction") == "call" else "v" if mk.get("direction") == "put" else "D"
            ax.scatter([mk["x"]], [mk["y"]], marker=shape, s=260 if trader else 110, color=col, edgecolors="#000000" if trader else col,
                       linewidths=1.6 if trader else 0.5, zorder=6 if trader else 5)
            if trader or mk["account"] in ("demo", "real"):
                ax.annotate(mk["label"] + (f" {mk['step']}" if mk.get("step") else ""), (mk["x"], mk["y"]),
                            xytext=(6, 14 if mk.get("direction") != "put" else -20), textcoords="offset points", color=col,
                            fontsize=8 if not trader else 9, zorder=7)
        elif mk["kind"] == "exit":
            res = mk.get("result")
            edge = "#22c55e" if res == "win" else "#ef4444" if res == "loss" else "#a1a1aa"
            ax.scatter([mk["x"]], [mk["y"]], marker="X" if trader else "o", s=200 if trader else 70, color=col, edgecolors=edge,
                       linewidths=2.0, zorder=6 if trader else 5)
            if trader:
                ax.annotate(mk["label"], (mk["x"], mk["y"]), xytext=(6, -16), textcoords="offset points", color=col, fontsize=9, zorder=7)
        elif mk["kind"] == "entry_time" and not trader:
            res = mk.get("result")
            ax.scatter([mk["x"]], [lo_y - pad * 0.55], marker="^" if mk.get("direction") == "call" else "v", s=90, color=col, zorder=5,
                       edgecolors="#22c55e" if res == "win" else "#ef4444" if res == "loss" else col, linewidths=1.5)
        elif mk["kind"] == "entry_time":
            ax.axvline(mk["x"], color=col, linewidth=1.2, linestyle=":", zorder=4)
            ax.annotate(mk["label"], (mk["x"], hi_y + pad * 0.6), color=col, fontsize=9, rotation=90, va="top", zorder=7)
    if m["no_candles"]:
        ax.text(0.5, 0.5, "нет свечей PO за период", transform=ax.transAxes, ha="center", va="center", fontsize=28, color="#71717a", zorder=1)
    ax.set_xlim(0, max(1, m["n"]))
    ax.set_ylim(lo_y - pad, hi_y + pad)
    step = max(1, int(m["n"] // 14) or 1)
    ticks = list(range(0, int(m["n"]) + 1, step))
    ax.set_xticks(ticks)
    ax.set_xticklabels([datetime.fromtimestamp(m["t0"] + 60 * i, MSK).strftime("%H:%M") for i in ticks])
    ax.ticklabel_format(axis="y", useOffset=False, style="plain")
    fig.text(0.06, 0.95, m["title"], color="#fafafa", fontsize=15, weight="bold")
    fig.text(0.06, 0.915, m["kpi"], color="#d4d4d8", fontsize=10.5)
    fig.text(0.06, 0.03, "Время МСК. Свечи: " + (m["candle_source"] or "нет свечей Pocket Option за период") +
             ". Цены трейдера: «по скрину» — напечатаны на его скрине; «по истории PO …» — свеча PO в момент его входа/выхода (точность до минуты)."
             + (" ▲▼ у нижнего края — наш вход, цена которого не записана." if any(mk["kind"] == "entry_time" and mk["who"] == "our" for mk in m["markers"]) else ""),
             color="#a1a1aa", fontsize=8.5)
    handles = [Line2D([], [], marker="*", linestyle="-", color=COLORS["trader"], markersize=13, markeredgecolor="#000", label="Трейдер: вход ▲▼ / выход ✕")]
    for a in ACCOUNTS:
        if any(mk["account"] == a for mk in m["markers"]):
            handles.append(Line2D([], [], marker="^", linestyle="--", color=COLORS[a], markersize=8, label=f"{ACC_RU[a]}: вход / выход ●"))
    handles += [Line2D([], [], marker="o", linestyle="", color="#0b0d10", markeredgecolor="#22c55e", markeredgewidth=2, label="выход WIN"),
                Line2D([], [], marker="o", linestyle="", color="#0b0d10", markeredgecolor="#ef4444", markeredgewidth=2, label="выход LOSS")]
    fig.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.845, 0.86), fontsize=9, facecolor="#111317", edgecolor="#27272a",
               labelcolor="#e4e4e7", framealpha=1)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
    return buf.getvalue()


TABLE_COLS = (("№", 34), ("Время МСК\nнаш / трейдер", 118), ("Пара", 96), ("Напр.\nнаш/трейд.", 90), ("Вход\nнаш / трейдер", 170),
              ("Выход\nнаш / трейдер", 170), ("Вирт.", 64), ("R-свер.", 64), ("DEMO", 64), ("REAL", 64), ("Трейдер\nотчёт/цены", 96),
              ("Шаг/перекр.\nнаш/трейд.", 106), ("Δ вход\nс / пункты", 86), ("Совпало", 104), ("Примечание", 246))
DIR_S = {"call": "▲ вверх", "put": "▼ вниз", None: "—"}


def _res_cell(r: dict | None) -> str:
    if not r:
        return "—"
    s = RES_SHORT.get(r.get("result"), "—")
    if r.get("profit") is not None:
        s += f" {float(r['profit']):+.2f}"
    if r.get("broker_result") and r.get("broker_result") != r.get("result"):
        s += f"\nброкер {RES_SHORT.get(r['broker_result'], r['broker_result'])}"
    return s


def table_cells(r: dict) -> list:
    res = r["results"]
    prim = r["our_account"]
    our_time = _hms(r["our_time"], ms=True) if r["our_time"] is not None else "—"
    return [str(r["n"]),
            f"{our_time}\n{_hms(r['trader_time'], ms=True) if r['trader_time'] is not None else '—'}",
            pair_label(r["po_asset"] or r["pair"]),
            f"{DIR_S.get(r['our_direction'], '—')}\n{DIR_S.get(r['trader_direction'], '—')}",
            f"{(_pf(r['our_open']) + ' ' + ACC_SHORT.get(prim, '')) if prim else '—'}\n{_pf(r['trader_open'])} · {_src_short(r['trader_open_src']) if r['trader_open_src'] else '—'}",
            f"{(_pf(r['our_close']) + ' · ' + _src_short(r['our_close_src'])) if r['our_close'] is not None else '—'}\n{_pf(r['trader_close'])} · "
            f"{_src_short(r['trader_close_src']) if r['trader_close_src'] else '—'}",
            _res_cell(res.get("virtual")), _res_cell(res.get("real_virtual")), _res_cell(res.get("demo")), _res_cell(res.get("real")),
            f"{RES_SHORT.get(r['trader_result'], '—')} / {RES_SHORT.get(r['trader_result_price'], '—')}" if r["trader_time"] is not None else "—",
            f"{'ш' + str(r['our_step']) if r['our_step'] is not None else '—'} п{r['our_depth'] or 0}\nп{r['trader_depth'] or 0}"
            if r["our_account"] or r["trader_time"] is not None else "—",
            f"{r['offset_s']:+.1f} с\n{r['diff_points']:+d} п." if r["offset_s"] is not None and r["diff_points"] is not None else
            (f"{r['offset_s']:+.1f} с" if r["offset_s"] is not None else "—"),
            r["status"], r.get("note") or ""]


def summary_lines(sm: dict) -> list:
    out = [f"Совпало входов (пара + минута + направление): {sm['matched']} из {sm['trader_legs']}"
           + (f" ({sm['matched_pct']:g}%)" if sm["matched_pct"] is not None else "")
           + f"; пропущено {sm['missed']}, против {sm['against']}, лишних {sm['extra']}"]
    if sm.get("offset_avg_s") is not None:
        out.append(f"Средний сдвиг нашего входа от трейдера: {sm['offset_avg_s']:+.2f} с; средняя разница цены входа: "
                   + (f"{sm['diff_points_avg']:g} п." if sm.get("diff_points_avg") is not None else NO_DATA))
    out.append(f"Трейдер: по ценам PO {sm['trader_price_wins']} W / {sm['trader_price_losses']} L; серий {sm['trader_series']}, по его отчётам выиграно "
               f"{sm['trader_series_won']}, проиграно {sm['trader_series_lost']}"
               + (f"; сам пишет «{sm['trader_claim']['won']} из {sm['trader_claim']['total']}»" if sm.get("trader_claim") else ""))
    tp = sm["trader_prices"]
    out.append(f"Цены трейдера: по скрину {tp['по скрину']}, по истории PO {tp['по истории PO']}, нет данных {tp[NO_DATA]}")
    names = {"real_virtual": "REAL-сверка", "demo": "PO DEMO", "virtual": "виртуально"}
    ws = [f"{names[a]} {v['won_series_matched']} из {v['won_series']}" for a, v in (sm.get("won_series_match") or {}).items()
          if a in names and v.get("trades")]
    if ws:
        out.append("Выигранные серии трейдера, которые выиграли и мы: " + ", ".join(ws))
    for a, v in sm["accounts"].items():
        out.append(f"{ACC_RU[a]}: {v['trades']} сделок, {v['wins']} W / {v['losses']} L" + (f" / {v['draws']} =" if v["draws"] else "")
                   + f", ставки {v['stake']:.2f}, P/L {v['pl']:+.2f}" + (f", выплата {v['payout_avg']:g}%" if v["payout_avg"] is not None else "")
                   + (f"; у брокера другой итог: {v['broker_differs']}" if v["broker_differs"] else ""))
    return out


def render_table(title: str, rows: list, sm: dict) -> bytes:
    from PIL import Image, ImageDraw, ImageFont
    fp, fb = _font_path(), _font_path(True)
    font = ImageFont.truetype(fp, 13) if fp else ImageFont.load_default()
    bold = ImageFont.truetype(fb, 13) if fb else font
    big = ImageFont.truetype(fb, 18) if fb else font
    width = sum(w for _, w in TABLE_COLS) + 24
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))

    def wrap(text: str, w: int) -> list:
        out = []
        for para in str(text).split("\n"):
            line = ""
            for word in para.split(" "):
                cand = f"{line} {word}".strip()
                if line and probe.textlength(cand, font=font) > w - 8:
                    out.append(line)
                    line = word
                else:
                    line = cand
            out.append(line)
        return out[:4]
    body = [[wrap(c, w) for c, (_, w) in zip(table_cells(r), TABLE_COLS)] for r in rows]
    heights = [max(len(c) for c in cells) * 17 + 8 for cells in body]
    summ = summary_lines(sm)
    legend = ("Источник цены: скрин — напечатана на скрине трейдера; PO REAL / PO DEMO / сохр. PO — свеча Pocket Option в момент входа/выхода "
              "(до минуты); нет данных — цена не найдена. Итог виртуальных строк — по их ценам; «брокер» — итог сделки PO, если другой. "
              "Трейдер: отчёт (его сообщения «С первого раза», «Перекрытие N», «Минус») / по ценам PO.")
    leg_lines = wrap(legend, width - 30) + [""]
    head_h = 44
    height = 60 + head_h + sum(heights) + 24 + 20 * (len(summ) + len(leg_lines)) + 20
    im = Image.new("RGB", (width, height), (11, 13, 16))
    d = ImageDraw.Draw(im)
    d.text((12, 14), title, font=big, fill=(250, 250, 250))
    y = 50
    x = 12
    d.rectangle((12, y, width - 12, y + head_h), fill=(24, 27, 33))
    for name, w in TABLE_COLS:
        for i, ln in enumerate(name.split("\n")):
            d.text((x + 4, y + 5 + 17 * i), ln, font=bold, fill=(212, 212, 216))
        x += w
    y += head_h
    colors = {"совпал": (34, 197, 94), "пропуск": (245, 158, 11), "лишний вход": (96, 165, 250), "против трейдера": (239, 68, 68)}
    for r, cells, h in zip(rows, body, heights):
        if r["n"] % 2 == 0:
            d.rectangle((12, y, width - 12, y + h), fill=(17, 19, 24))
        x = 12
        for j, ((_, w), lines) in enumerate(zip(TABLE_COLS, cells)):
            fill = colors.get(r["status"], (228, 228, 231)) if j == 13 else (228, 228, 231)
            for i, ln in enumerate(lines):
                if j in (6, 7, 8, 9) and ln[:1] in ("W", "L"):
                    fill = (34, 197, 94) if ln[:1] == "W" else (239, 68, 68)
                d.text((x + 4, y + 4 + 17 * i), ln, font=font, fill=fill)
            x += w
        y += h
        d.line((12, y, width - 12, y), fill=(39, 39, 42))
    if not rows:
        d.text((24, y + 6), "Входов в этой сессии нет", font=font, fill=(161, 161, 170))
        y += 24
    y += 14
    for ln in summ:
        d.text((16, y), ln, font=font, fill=(244, 244, 245))
        y += 20
    for ln in leg_lines:
        d.text((16, y), ln, font=font, fill=(161, 161, 170))
        y += 20
    im = im.crop((0, 0, width, min(height, y + 10)))
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def text_table(title: str, rows: list, sm: dict, limit: int = 3800) -> str:
    """Compact text version (fallback when an image cannot be sent)."""
    out = [title]
    for r in rows:
        res = " ".join(f"{ACC_SHORT[a]} {RES_SHORT.get(v['result'], '—')}" for a, v in r["results"].items())
        out.append(f"#{r['n']} {datetime.fromtimestamp(r['minute'], MSK):%H:%M} {pair_label(r['po_asset'] or r['pair'])} "
                   f"мы {DIR_S.get(r['our_direction'], '—')} {_pf(r['our_open'])}→{_pf(r['our_close'])} {res or ''} | "
                   f"трейдер {DIR_S.get(r['trader_direction'], '—')} {_pf(r['trader_open'])}→{_pf(r['trader_close'])} "
                   f"({_src_short(r['trader_open_src']) if r['trader_open_src'] else '—'}) отчёт {RES_SHORT.get(r['trader_result'], '—')}, "
                   f"по ценам {RES_SHORT.get(r['trader_result_price'], '—')} · {r['status']}")
    out += summary_lines(sm)
    txt = "\n".join(out)
    return txt if len(txt) <= limit else txt[:limit - 1] + "…"


def render_all(report: dict) -> dict:
    charts = []
    for m in report["models"]:
        data, mime = _compress(render_chart(m))
        charts.append({"pair": m["pair"], "data": data, "mime": mime})
    tdata, tmime = _compress(render_table(report["title"], report["rows"], report["summary"]))
    return {"charts": charts, "table": {"data": tdata, "mime": tmime}}


# ── data: trader legs, our trades, PO candles ────────────────────────────────────────────────────────────────

def _minute_ts(base: datetime, hhmm: str) -> float:
    h, m = (int(x) for x in hhmm.split(":"))
    d = base.replace(hour=h, minute=m, second=0, microsecond=0)
    if (d - base).total_seconds() < -12 * 3600:
        d += timedelta(days=1)
    elif (d - base).total_seconds() > 12 * 3600:
        d -= timedelta(days=1)
    return d.timestamp()


def trader_legs_of_log(lg: dict, sigs: list, tz) -> list:
    """The trader's entries of one journal entry (one pair): minute/direction/overlap from the card, texts and screenshots
    (trader_match.legs_of), his result from his own reports (trader_match.series_of), the screenshot's own time/prices."""
    import trader_match
    legs = trader_match.legs_of(sigs, tz)
    series = trader_match.series_of(legs, trader_match.markers_of(sigs, tz))
    base = datetime.fromisoformat(lg["started_at"]).astimezone(tz)
    po_asset = f"{lg['asset']}_otc" if lg.get("otc") else lg["asset"]
    expiry = next((int((x.get("start_card") or {}).get("expiry") or 0) for x in sigs if (x.get("start_card") or {}).get("expiry")), 0) or 60
    out = []
    for si, sr in enumerate(series):
        for j, leg in enumerate(sr["legs"]):
            last = j == len(sr["legs"]) - 1
            minute = int(_minute_ts(base, leg["minute"]))
            shot = {}
            for x in sigs:
                if (x.get("trader_entry") or {}).get("minute") == leg["minute"] and (x.get("image_excerpt") or x.get("image_caption")):
                    shot = {**parse_shot(f"{x.get('image_excerpt') or ''} {x.get('text') or ''}"), **shot}
            ts, time_src = float(minute), "минута входа"
            if shot.get("open_hms"):
                h, mi, s, ms = shot["open_hms"]
                cand = datetime.fromtimestamp(minute, tz).replace(hour=h, minute=mi, second=s, microsecond=ms * 1000).timestamp()
                if -5 <= cand - minute < 60:
                    ts, time_src = cand, SHOT
            out.append({"pair": pair_key(lg["asset"]), "po_asset": po_asset, "minute": minute, "ts": ts, "exit_ts": ts + expiry,
                        "time_src": time_src, "direction": leg["direction"], "depth": int(leg.get("depth") or 0), "source": leg.get("source"),
                        "series": f"{lg['id']}:{si}", "series_outcome": sr["outcome"],
                        "reported": sr["outcome"] if last else "loss",
                        "how": sr["how"] if last else "следом перекрытие", "shot_open": shot.get("open_price"), "shot_close": shot.get("close_price")})
    return out


def miss_notes(sigs: list, tz, po_asset_by_log: dict) -> dict:
    """Why we did not enter a trader's minute: the note of our «[план HH:MM …]» row or of his message."""
    out = {}
    for x in sigs:
        pair = pair_key(po_asset_by_log.get(x.get("session_id")) or "")
        base = datetime.fromisoformat(x["received_at"]).astimezone(tz)
        t = str(x.get("text") or "")
        if t.startswith("[план") and re.match(r"\[план \d{2}:\d{2}", t) and x.get("note") and x.get("status") in ("skipped", "ignored", "error"):
            out[(pair, int(_minute_ts(base, t[6:11])))] = x["note"]
    for x in sigs:
        te = x.get("trader_entry") or {}
        if te.get("minute") and x.get("note"):
            base = datetime.fromisoformat(x["received_at"]).astimezone(tz)
            out.setdefault((pair_key(te.get("asset")), int(_minute_ts(base, te["minute"]))), x["note"])
    return out


def _norm_rows(raw) -> list:
    out = []
    for r in raw or []:
        t = r.get("timestamp") or r.get("time") or r.get("t")
        if t is None or r.get("open") is None:
            continue
        t = float(t)
        t = t / 1000 if t > 1e11 else t
        o, c = float(r["open"]), float(r["close"])
        out.append({"t": int(t), "o": o, "c": c, "h": float(r.get("high") if r.get("high") is not None else max(o, c)),
                    "l": float(r.get("low") if r.get("low") is not None else min(o, c))})
    return sorted({x["t"]: x for x in out}.values(), key=lambda x: x["t"])


async def _po_rows(m, po_asset: str, t0: int, t1: int) -> list:
    syms = (po_asset,) + ((po_asset + "_otc",) if not po_asset.endswith("_otc") else ())
    end = min(t1 + 60, int(time.time()) - 60)
    for sym in syms:
        rows = []
        for h_end in range(end, t0 - 1, -3600):
            try:
                raw = await asyncio.wait_for(m.client.get_candles_advanced(sym, 60, min(3660, h_end - t0 + 120), h_end), 25)
            except Exception as e:  # noqa: BLE001 — a dead socket just moves on to the next source
                log.info("session chart candles %s: %s", sym, type(e).__name__)
                raw = []
            rows += _norm_rows(raw)
            if not raw:
                break
        rows = [x for x in {r["t"]: r for r in rows}.values() if t0 <= x["t"] <= t1 and x["t"] < time.time() - 60]
        if rows:
            return sorted(rows, key=lambda x: x["t"])
    return []


async def stored_candles(po_asset: str, t0: int, t1: int) -> list:
    d = _db()
    names = list({po_asset, po_asset.replace("_otc", ""), pair_key(po_asset) + "_otc" if po_asset.endswith("_otc") else po_asset})
    q = {"asset": {"$in": names}, "ts": {"$gte": t0, "$lte": t1}}
    rows = {}
    async for c in d.po_candles.find(q, {"_id": 0}):
        rows[int(c["ts"])] = {"t": int(c["ts"]), "o": c["o"], "c": c["c"], "h": max(c["o"], c["c"]), "l": min(c["o"], c["c"])}
    async for c in d.twin_candles.find(q, {"_id": 0}):
        if c.get("o") is not None and c.get("c") is not None:
            rows[int(c["ts"])] = {"t": int(c["ts"]), "o": c["o"], "c": c["c"], "h": c.get("h") if c.get("h") is not None else max(c["o"], c["c"]),
                                  "l": c.get("l") if c.get("l") is not None else min(c["o"], c["c"])}
    return [rows[k] for k in sorted(rows)]


async def fetch_candles(uid: str, po_asset: str, t0: int, t1: int) -> tuple:
    """(candles, source): Pocket Option REAL feed, then DEMO, then stored PO candles. Never Yahoo or any other market feed."""
    import prices
    need = max(1, (t1 - t0) // 60)
    conns = prices.po_all(uid)
    real = [m for m in conns if getattr(m, "account", None) == "real"]
    if not real:
        try:
            import recon
            pm = await asyncio.wait_for(recon.real_feed(uid), 20)
            real = [pm] if pm else []
        except Exception as e:  # noqa: BLE001
            log.info("session chart real feed: %s", type(e).__name__)
    best = ([], None)
    groups = (("PO REAL", real), ("PO DEMO", [m for m in conns if getattr(m, "account", None) != "real"]))
    for label, group in groups:
        for m in group:
            rows = await _po_rows(m, po_asset, t0, t1)
            if len(rows) >= 0.6 * need:
                return rows, label
            if len(rows) > len(best[0]):
                best = (rows, label)
    rows = await stored_candles(po_asset, t0, t1)
    if len(rows) >= 0.6 * need or len(rows) > len(best[0]):
        return rows, STORED if rows else None
    return best


async def history_fallback(uid: str, leg: dict) -> None:
    """A trader price the candle set lacks: real_shadow.history_entry (REAL ticks/candles, then stored PO candles). Only with a live REAL
    connection — without one the stored PO candles were already read by fetch_candles."""
    import prices
    import real_shadow
    if not any(getattr(m, "account", None) == "real" for m in prices.po_all(uid)):
        return
    for key, ts in (("open", leg["ts"]), ("close", leg["exit_ts"])):
        if leg.get(key) is not None:
            continue
        try:
            p, src = await asyncio.wait_for(real_shadow.history_entry(uid, leg["po_asset"], ts), 20)
        except Exception as e:  # noqa: BLE001
            log.info("session chart history %s: %s", leg["po_asset"], type(e).__name__)
            p, src = None, None
        if p is not None:
            leg[key], leg[key + "_src"] = p, "по истории " + ("PO REAL" if "real" in str(src) else "сохр. свечей PO")


# ── report ───────────────────────────────────────────────────────────────────────────────────────────────────

async def chain_of(uid: str, sid: str) -> list:
    """Journal entries of one trading session: pairs switched inside it («новая пара»), newest last."""
    d = _db()
    logs, cur = [], await d.session_log.find_one({"id": sid, "user_id": uid}, {"_id": 0})
    while cur and len(logs) < 6:
        logs.insert(0, cur)
        prev = cur.get("prev_log_id")
        cur = await d.session_log.find_one({"id": prev, "user_id": uid}, {"_id": 0}) if prev else None
        if cur and cur.get("end_reason") != "новая пара":
            break
    cur = logs[-1] if logs else None
    while cur and cur.get("end_reason") == "новая пара" and len(logs) < 12:
        nxt = await d.session_log.find_one({"user_id": uid, "prev_log_id": cur["id"]}, {"_id": 0})
        if not nxt:
            break
        logs.append(nxt)
        cur = nxt
    if len(logs) > 1:
        a, b = _ts(logs[0]["started_at"]), _ts(logs[-1].get("ended_at") or logs[-1]["started_at"])
        if a and b and b - a > 3 * 3600:
            logs = [lg for lg in logs if lg["id"] == sid]  # a channel that never ends its session: this pair only
    return logs


async def _build(uid: str, key: str, kind: str, title: str, logs: list, trader: list, ours: list, sigs: list, trades: list, tz, s: dict,
                 extra_note: str = "") -> dict:
    import trader_match
    pairs = {}
    for x in trader + ours:
        pairs.setdefault(x["pair"], x["po_asset"])
    models = []
    for pair, po_asset in pairs.items():
        tl = [lg for lg in trader if lg["pair"] == pair]
        ol = [o for o in ours if o["pair"] == pair]
        times = [x for lg in tl for x in (lg["ts"], lg["exit_ts"])] + [x for o in ol for x in (o["ts"], o["exit_ts"]) if x is not None]
        t0, t1 = int((min(times) - PRE_S) // 60 * 60), int(-(-(max(times) + POST_S) // 60) * 60)
        candles, csrc = await fetch_candles(uid, po_asset, max(t0, t1 - MAX_WINDOW_S), t1)
        cmap = candle_map(candles)
        for lg in tl:
            lg.update(trader_price(lg, cmap, csrc))
            if lg["open"] is None or lg["close"] is None:
                await history_fallback(uid, lg)
            lg["price_result"] = outcome(lg["direction"], lg["open"], lg["close"])
        models.append((pair, po_asset, tl, ol, candles, csrc))
    rows = build_rows(trader, ours, miss_notes(sigs, tz, {lg["id"]: (f"{lg['asset']}_otc" if lg.get("otc") else lg["asset"]) for lg in logs}))
    match = None
    if sigs and kind != "twin":
        try:
            match = trader_match.compute(sigs, trades, tz, s.get("strategy") or "fixed")
        except Exception as e:  # noqa: BLE001
            log.warning("session chart match: %s", type(e).__name__)
    claim = next((lg.get("trader_claim") for lg in reversed(logs) if lg.get("trader_claim")), None)
    sm = summarize(rows, trader, ours, match, claim)
    times = [x["ts"] for x in trader + ours if x["ts"] is not None]
    a = datetime.fromtimestamp(min(times), MSK) if times else None
    b = datetime.fromtimestamp(max(x["exit_ts"] for x in trader + ours if x["exit_ts"] is not None), MSK) if times else None
    when = f"{a:%d.%m %H:%M}–{b:%H:%M} МСК" if a else ""
    accs = sm["accounts"]
    prim = next((x for x in PRIMARY if x in accs), None)
    kpi = ((f"Мы ({ACC_RU[prim]}): {accs[prim]['wins']} W / {accs[prim]['losses']} L, P/L {accs[prim]['pl']:+.2f}" if prim else "Мы: сделок нет")
           + f" · Трейдер: по ценам {sm['trader_price_wins']} W / {sm['trader_price_losses']} L, серий выиграно {sm['trader_series_won']} из {sm['trader_series']}"
           + (f" · совпало входов {sm['matched']}/{sm['trader_legs']}" if sm["trader_legs"] else "") + extra_note)
    chart_models = [chart_model(pair, po_asset, tl, ol, candles, csrc, f"{title} · {pair_label(po_asset)} · {when}", kpi)
                    for pair, po_asset, tl, ol, candles, csrc in models]
    report = {"key": key, "kind": kind, "title": f"{title} · {when}", "when": when, "log_ids": [lg["id"] for lg in logs],
              "models": [m for m in chart_models if m], "rows": rows, "summary": sm, "kpi": kpi,
              "trader": [{k: v for k, v in lg.items() if k not in ("shot_open", "shot_close")} for lg in trader], "ours": ours}
    report["text"] = text_table(f"📈 {report['title']}", rows, sm)
    return report


async def goodtrade_report(uid: str, sid: str) -> dict | None:
    d = _db()
    s = await _settings(uid)
    tz = ZoneInfo(s.get("signal_tz") or "Europe/Moscow")
    logs = await chain_of(uid, sid)
    if not logs:
        return None
    ids = [lg["id"] for lg in logs]
    sigs = await d.signals.find({"user_id": uid, "session_id": {"$in": ids}}, {"_id": 0}).sort("received_at", 1).to_list(3000)
    trades = await d.trades.find({"user_id": uid, "signal_id": {"$in": [x["id"] for x in sigs]}}, {"_id": 0}).to_list(5000)
    by_sig = {x["id"]: x for x in sigs}
    strategy = s.get("strategy") or "fixed"
    trader = [lg2 for lg in logs for lg2 in trader_legs_of_log(lg, [x for x in sigs if x.get("session_id") == lg["id"]], tz)]
    ours = []
    for t in trades:
        acc = account_of(t, strategy)
        if acc and t.get("status") not in ("error", "skipped") and t.get("opened_at"):
            ours.append(our_leg(t, acc, by_sig.get(t["signal_id"])))
    if not trader and not ours:
        return None
    title = logs[-1].get("title") or "Сессия"
    return await _build(uid, logs[-1]["id"], "session", title, logs, trader, ours, sigs, trades, tz, s)


async def twin_report(uid: str, twin_sid: str) -> dict | None:
    """ALEXGOODTRADE twin session: the twin's own entries vs the real trader's entries of the same pair in the same window."""
    import twin_alex
    d = _db()
    s = await _settings(uid)
    tz = ZoneInfo(s.get("signal_tz") or "Europe/Moscow")
    legs = await twin_alex.twin_legs(uid, {"twin.session_id": twin_sid})
    if not legs:
        return None
    strategy = s.get("strategy") or "fixed"
    ours = []
    for x in legs:
        for t in x["trades"]:
            acc = account_of(t, strategy)
            if acc and t.get("status") not in ("error", "skipped") and t.get("opened_at"):
                ours.append(our_leg(t, acc, None))
    t0, t1 = legs[0]["ts"] - 600, legs[-1]["ts"] + 600
    gt_logs = await d.session_log.find({"user_id": uid, "channel_id": {"$ne": twin_alex.TWIN_ID},
                                        "started_at": {"$lte": datetime.fromtimestamp(t1, timezone.utc).isoformat()}},
                                       {"_id": 0}).sort("started_at", -1).to_list(20)
    gt_logs = [lg for lg in gt_logs if (_ts(lg.get("ended_at")) or time.time()) >= t0]
    pairs = {o["pair"] for o in ours} | {pair_key(x["pair"]) for x in legs}
    trader, other = [], 0
    if gt_logs:
        sigs = await d.signals.find({"user_id": uid, "session_id": {"$in": [lg["id"] for lg in gt_logs]}}, {"_id": 0}).sort("received_at", 1).to_list(3000)
        for lg in gt_logs:
            for leg in trader_legs_of_log(lg, [x for x in sigs if x.get("session_id") == lg["id"]], tz):
                if t0 <= leg["ts"] <= t1:
                    if leg["pair"] in pairs:
                        trader.append(leg)
                    else:
                        other += 1
    if not ours and not trader:
        return None
    note = f" · у трейдера в это время {other} входов в других парах" if other else ("" if trader else " · трейдер в это время в этой паре не торговал")
    return await _build(uid, f"twin:{twin_sid}", "twin", "Двойник ALEXGOODTRADE", [], trader, ours, [], [], tz, s, note)


async def store(uid: str, report: dict, images: dict, auto: bool) -> dict:
    from bson import Binary
    d = _db()
    doc = {"_id": f"{uid}:{report['key']}", "user_id": uid, "key": report["key"], "kind": report["kind"], "log_ids": report["log_ids"] or [report["key"]],
           "title": report["title"], "auto": auto, "created_at": datetime.now(timezone.utc).isoformat(),
           "charts": [{"pair": c["pair"], "mime": c["mime"], "data": Binary(c["data"]), "size": len(c["data"])} for c in images["charts"]],
           "table_png": Binary(images["table"]["data"]), "table_mime": images["table"]["mime"],
           "table_json": {k: report[k] for k in ("key", "kind", "title", "when", "log_ids", "rows", "summary", "kpi", "trader", "ours")}
           | {"charts": [{"n": i, "pair": m["pair"], "candle_source": m["candle_source"], "no_candles": m["no_candles"],
                          "markers": len(m["markers"])} for i, m in enumerate(report["models"])]},
           "text": report["text"]}
    await d.session_charts.replace_one({"_id": doc["_id"]}, doc, upsert=True)
    return doc


# ── Telegram ─────────────────────────────────────────────────────────────────────────────────────────────────

async def _tg_photo(uid: str, data: bytes, mime: str, caption: str, s: dict) -> str:
    """'me' via the user's Telegram account («Избранное»), else the user's backup bot; returns the channel used."""
    import hub
    name = "chart.jpg" if mime == "image/jpeg" else "chart.png"
    tg = hub.tg_for(uid)
    if tg is not None and getattr(tg, "authorized", False):
        f = io.BytesIO(data)
        f.name = name
        await asyncio.wait_for(tg.client.send_file("me", f, caption=caption[:1000], force_document=False), SEND_TIMEOUT_S)
        return "telegram"
    token, oid = s.get("tg_bot_token"), s.get("tg_owner_id")
    if token and oid:
        import httpx
        async with httpx.AsyncClient(timeout=SEND_TIMEOUT_S) as c:
            r = await c.post(f"https://api.telegram.org/bot{token}/sendPhoto", data={"chat_id": str(oid), "caption": caption[:1000]},
                             files={"photo": (name, data, mime)})
        if not r.json().get("ok"):
            raise RuntimeError("bot sendPhoto refused")
        return "bot"
    raise RuntimeError("Telegram не подключён")


async def _tg_text(uid: str, text: str) -> None:
    import engine
    await engine.send_tg(uid, text, translate=False)


async def deliver(uid: str, doc: dict, s: dict) -> dict:
    """Charts (one per pair), the table image, a KPI text. Each photo is retried once; on failure the compact text table goes out."""
    sm = doc["table_json"]["summary"]
    import hub
    tg = hub.tg_for(uid)
    if not (tg is not None and getattr(tg, "authorized", False)) and not (s.get("tg_bot_token") and s.get("tg_owner_id")):
        res = {"at": datetime.now(timezone.utc).isoformat(), "photos": 0, "skipped": "Telegram не подключён"}
        await _db().session_charts.update_one({"_id": doc["_id"]}, {"$set": {"sent": res}})
        return res
    items = [(c["data"], c["mime"], f"📈 {doc['title']} · {pair_label(c['pair'])}") for c in doc["charts"]]
    items.append((doc["table_png"], doc["table_mime"], f"🧾 Таблица сравнения входов · {doc['title']}"))
    sent, errors = 0, []
    for data, mime, cap in items:
        for attempt in (1, 2):
            try:
                await _tg_photo(uid, bytes(data), mime, cap, s)
                sent += 1
                break
            except Exception as e:  # noqa: BLE001
                if attempt == 2:
                    errors.append(f"{type(e).__name__}: {str(e)[:80]}")
                else:
                    await asyncio.sleep(3)
    try:
        text = f"🧾 {doc['title']}\n" + "\n".join(summary_lines(sm))
        if errors:
            text = doc.get("text") or text
        await _tg_text(uid, text[:3900])
    except Exception as e:  # noqa: BLE001
        errors.append(f"text {type(e).__name__}")
    res = {"at": datetime.now(timezone.utc).isoformat(), "photos": sent, "of": len(items), "errors": errors}
    await _db().session_charts.update_one({"_id": doc["_id"]}, {"$set": {"sent": res}})
    if errors:
        try:
            from elog import event
            await event(uid, "telegram", "warn", "График/таблица сессии не отправлены в Telegram полностью", "; ".join(errors)[:300])
        except Exception:  # noqa: BLE001
            pass
    return res


# ── pipeline ─────────────────────────────────────────────────────────────────────────────────────────────────

async def generate(uid: str, sid: str, kind: str = "session", send: bool = False, auto: bool = False) -> dict | None:
    report = await (twin_report(uid, sid) if kind == "twin" else goodtrade_report(uid, sid))
    if not report:
        return None
    images = await asyncio.to_thread(render_all, report)
    doc = await store(uid, report, images, auto)
    if send:
        doc["sent"] = await deliver(uid, doc, await _settings(uid))
    return doc


async def after_session(uid: str, sid: str, kind: str = "session") -> None:
    """Session closed (the text report is already out): build once, store in the journal, send to Telegram if enabled."""
    try:
        c = cfg(await _settings(uid))
        if not c["session_chart_on"]:
            return
        key = f"twin:{sid}" if kind == "twin" else sid
        if await _db().session_charts.find_one({"_id": f"{uid}:{key}", "auto": True}, {"_id": 1}):
            return
        await asyncio.wait_for(generate(uid, sid, kind, send=c["session_chart_tg"], auto=True), BUILD_TIMEOUT_S)
    except Exception as e:  # noqa: BLE001 — never touches the session close or trading
        log.warning("session chart %s %s: %s", kind, sid[:8], type(e).__name__)
        try:
            from elog import event
            await event(uid, "telegram", "warn", "График сессии не построен", f"{type(e).__name__}: {str(e)[:200]}")
        except Exception:  # noqa: BLE001
            pass


def spawn_after(uid: str, sid: str, kind: str = "session") -> None:
    task = asyncio.get_running_loop().create_task(after_session(uid, sid, kind))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


# ── API ──────────────────────────────────────────────────────────────────────────────────────────────────────

class ChartSettingsIn(BaseModel):
    session_chart_on: bool | None = None
    session_chart_tg: bool | None = None


class RebuildIn(BaseModel):
    send: bool = False


class BackfillIn(BaseModel):
    n: int = Field(BACKFILL_MAX, ge=1, le=BACKFILL_MAX)
    send: bool = False
    force: bool = False


async def _doc(uid: str, sid: str, proj: dict | None = None) -> dict:
    d = _db()
    doc = await d.session_charts.find_one({"user_id": uid, "$or": [{"key": sid}, {"key": f"twin:{sid}"}, {"log_ids": sid}]}, proj,
                                          sort=[("created_at", -1)])
    if not doc:
        raise HTTPException(404, "График этой сессии ещё не построен")
    return doc


def _meta(doc: dict) -> dict:
    tj = doc.get("table_json") or {}
    return {"id": doc["key"], "kind": doc.get("kind"), "title": doc.get("title"), "created_at": doc.get("created_at"), "auto": doc.get("auto"),
            "log_ids": doc.get("log_ids"), "charts": tj.get("charts") or [], "kpi": tj.get("kpi"), "sent": doc.get("sent"),
            "rows": len(tj.get("rows") or [])}


@router.get("/session-chart/settings")
async def get_cfg(u: dict = Depends(get_current_user)):
    return cfg(await _settings(u["user_id"]))


@router.put("/session-chart/settings")
async def put_cfg(body: ChartSettingsIn, u: dict = Depends(get_current_user)):
    import db as dbmod
    fields = body.model_dump(exclude_none=True)
    if fields:
        await dbmod.update_settings(u["user_id"], fields)
    return cfg(await _settings(u["user_id"]))


@router.get("/session-chart/reports")
async def reports(kind: str | None = None, limit: int = Query(10, ge=1, le=30), u: dict = Depends(get_current_user)):
    q = {"user_id": u["user_id"], **({"kind": kind} if kind else {})}
    docs = await _db().session_charts.find(q, {"_id": 0, "charts.data": 0, "table_png": 0, "text": 0}).sort("created_at", -1).limit(limit).to_list(limit)
    return {"reports": [_meta(x) for x in docs]}


@router.get("/sessions/{sid}/chart.png")
async def chart_png(sid: str, n: int = Query(0, ge=0, le=20), u: dict = Depends(get_current_user)):
    doc = await _doc(u["user_id"], sid, {"charts": 1})
    charts = doc.get("charts") or []
    if n >= len(charts):
        raise HTTPException(404, "Нет такого графика")
    return Response(bytes(charts[n]["data"]), media_type=charts[n]["mime"], headers={"Cache-Control": "private, max-age=60"})


@router.get("/sessions/{sid}/table.png")
async def table_png(sid: str, u: dict = Depends(get_current_user)):
    doc = await _doc(u["user_id"], sid, {"table_png": 1, "table_mime": 1})
    return Response(bytes(doc["table_png"]), media_type=doc.get("table_mime") or "image/png", headers={"Cache-Control": "private, max-age=60"})


@router.get("/sessions/{sid}/table.json")
async def table_json(sid: str, u: dict = Depends(get_current_user)):
    doc = await _doc(u["user_id"], sid, {"table_json": 1, "key": 1, "kind": 1, "title": 1, "created_at": 1, "auto": 1, "log_ids": 1, "sent": 1})
    return {**doc["table_json"], "meta": _meta(doc)}


@router.post("/sessions/{sid}/chart")
async def rebuild(sid: str, body: RebuildIn | None = None, u: dict = Depends(get_current_user)):
    """«Построить график заново»: rebuilds from the stored history and replaces the stored report (idempotent)."""
    uid = u["user_id"]
    kind = "session" if await _db().session_log.find_one({"id": sid, "user_id": uid}, {"_id": 1}) else None
    if kind is None:
        st = await _db().twin_series.find_one({"user_id": uid, "session_id": sid}, {"_id": 1}) or \
            await _db().signals.find_one({"user_id": uid, "twin.session_id": sid}, {"_id": 1})
        if not st:
            raise HTTPException(404, "Сессия не найдена")
        kind = "twin"
    try:
        doc = await asyncio.wait_for(generate(uid, sid, kind, send=bool(body and body.send)), BUILD_TIMEOUT_S)
    except asyncio.TimeoutError:
        raise HTTPException(504, "Построение заняло слишком долго — попробуйте ещё раз")
    if not doc:
        raise HTTPException(400, "В этой сессии нет входов — строить нечего")
    return _meta(doc)


@router.post("/session-chart/backfill")
async def backfill(body: BackfillIn | None = None, u: dict = Depends(get_current_user)):
    """Reports for the last N (≤5) finished sessions on demand; history beyond that is never generated automatically."""
    body = body or BackfillIn()
    uid = u["user_id"]
    d = _db()
    logs = await d.session_log.find({"user_id": uid, "end_reason": "трейдер завершил сессию"}, {"_id": 0, "id": 1}).sort("started_at", -1).limit(body.n).to_list(body.n)
    out = []
    for lg in logs:
        if not body.force and await d.session_charts.find_one({"user_id": uid, "key": lg["id"]}, {"_id": 1}):
            out.append({"id": lg["id"], "status": "уже есть"})
            continue
        try:
            doc = await asyncio.wait_for(generate(uid, lg["id"], "session", send=body.send), BUILD_TIMEOUT_S)
            out.append({"id": lg["id"], "status": "построен" if doc else "нет входов", **({"meta": _meta(doc)} if doc else {})})
        except Exception as e:  # noqa: BLE001
            out.append({"id": lg["id"], "status": f"ошибка: {type(e).__name__}"})
    return {"sessions": out}
