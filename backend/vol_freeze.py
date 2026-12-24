"""«Заморозка по волатильности»: the existing red-zone switch (setting `red_skip`) reworked in place.

Metric = the dashboard ratio «волатильность пары в момент входа / порог проигрышей инструмента» (1.0 = threshold learned
from the bot's own closed fixed virtual trades), with OTC and non-OTC thresholds kept apart.
Freeze: a new signal with ratio ≥ level (1.0) is skipped and the segment (OTC / non-OTC) freezes; open trades are never touched.
Resume: while frozen, RESUME_N (2) signals in a row with ratio ≤ resume level (0.8) lift the freeze (the second one trades).
Goodtrade session / plan / first-entry / overlap (series in progress) entries are never frozen unless the user turned it on
for that channel. Every skipped signal is journaled «Пропущено по волатильности» with a hypothetical result."""
import asyncio
import logging
import math
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

import prices
import volatility
from auth import get_current_user
from db import db, get_settings, iso, update_settings

log = logging.getLogger("vol_freeze")
router = APIRouter(prefix="/api/vol-freeze")

SEGMENTS = ("otc", "market")
SEG_RU = {"otc": "OTC", "market": "не OTC"}
DEFAULT_ON = 1.0
DEFAULT_OFF = 0.8
RESUME_N = 2
AUTO_MIN_TRADES = 200
MIN_CELL = 8
VOL_WAIT_S = 4
LIMITS_TTL = 600
REPORT_TTL = 120
RELEARN_EVERY = 25
WALK_MAX = 2000
NOTE = "Пропущено по волатильности"
SOURCE = "vol_freeze"
_limits_cache: dict = {}
_report_cache: dict = {}


def seg_of(asset) -> str:
    return "otc" if str(asset or "").lower().endswith("_otc") else "market"


def group_of(asset: str) -> str:
    return f"{prices.category(asset)}:{seg_of(asset)}"


def _usable(r: dict) -> bool:
    v = r.get("vol") or {}
    return (r.get("result") in ("win", "loss", "draw") and isinstance(v.get("bbw"), (int, float))
            and isinstance(v.get("atr"), (int, float)))


def learn_limits(rows: list) -> dict:
    """Per-instrument loss threshold (OTC and non-OTC apart); an instrument without its own falls back to its market group."""
    rows = [r for r in rows if _usable(r)]
    by_asset: dict = {}
    by_group: dict = {}
    for r in rows:
        by_asset.setdefault(r["asset"], []).append(r)
        by_group.setdefault(group_of(r["asset"]), []).append(r)
    groups = {g: volatility.learn(rs) for g, rs in by_group.items()}
    assets = {}
    for a, rs in by_asset.items():
        th = volatility.learn(rs)
        assets[a] = (th, "asset") if (th.get("threshold") or th.get("loss_series_bbw")) else (groups[group_of(a)], "market")
    return {"asset": assets, "group": groups}


def limit_for(lim: dict, asset: str) -> tuple:
    hit = lim["asset"].get(asset)
    if hit:
        return hit
    return lim["group"].get(group_of(asset)) or {}, "market"


def measure(lim: dict, asset: str, vol) -> Optional[dict]:
    """Ratio of the pair's volatility at entry to its loss threshold; None when there is no reading or no threshold yet."""
    if not vol or not isinstance(vol.get("bbw"), (int, float)):
        return None
    th, src = limit_for(lim, asset)
    z = volatility.zone(th, {**vol, "atr": vol.get("atr")})
    if not z or z["basis"] not in ("threshold", "loss_series") or not z["limit"]:
        return None
    value = vol.get(z["ind"])
    if not isinstance(value, (int, float)):
        return None
    return {"ratio": round(value / z["limit"], 3), "ind": z["ind"], "value": value, "limit": z["limit"], "src": src}


def step(state: dict, ratio, on: float, off: float, n: int = RESUME_N) -> tuple:
    """Hysteresis. Returns (new_state, 'trade'|'skip', why)."""
    st = {"frozen": bool((state or {}).get("frozen")), "low": int((state or {}).get("low") or 0)}
    if ratio is None:
        return st, ("skip" if st["frozen"] else "trade"), "no_data"
    if not st["frozen"]:
        if ratio >= on:
            st.update(frozen=True, low=0)
            return st, "skip", "freeze"
        return st, "trade", "ok"
    if ratio <= off:
        st["low"] += 1
        if st["low"] >= n:
            st.update(frozen=False, low=0)
            return st, "trade", "resume"
        return st, "skip", "low"
    st["low"] = 0
    return st, "skip", "frozen"


def exempt(p: dict, ch, s: dict) -> Optional[str]:
    """Entries the freeze never blocks: a Goodtrade session/plan/first entry or an overlap of a series already under way."""
    if ch and str(ch.get("id")) in {str(x) for x in (s.get("vol_freeze_series_channels") or [])}:
        return None
    if p.get("session"):
        return "session"
    if p.get("gate_id") or p.get("fire_at") or p.get("candle_entry"):
        return "plan"
    if p.get("first_entry") or p.get("first_entry_late") or p.get("po_only"):
        return "first_entry"
    if p.get("overlap"):
        return "series"
    return None


def stats(rows: list) -> dict:
    w = sum(r.get("result") == "win" for r in rows)
    lo = sum(r.get("result") == "loss" for r in rows)
    run = peak = dd = 0.0
    for r in rows:
        run += r.get("profit") or 0
        peak = max(peak, run)
        dd = max(dd, peak - run)
    lo_ci, hi_ci = wilson(w, w + lo)
    return {"trades": len(rows), "wins": w, "losses": lo, "draws": len(rows) - w - lo,
            "winrate": round(w / (w + lo) * 100, 1) if w + lo else None, "wr_ci95": [lo_ci, hi_ci],
            "profit": round(run, 2), "max_drawdown": round(dd, 2)}


def wilson(w: int, n: int, z: float = 1.96) -> tuple:
    if not n:
        return None, None
    p = w / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(max(0.0, c - h) * 100, 1), round(min(1.0, c + h) * 100, 1)


def two_prop_p(w1: int, n1: int, w2: int, n2: int):
    """Two-sided p-value of the win-rate difference (normal approximation)."""
    if not n1 or not n2:
        return None
    p = (w1 + w2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    if not se:
        return None
    zv = abs(w1 / n1 - w2 / n2) / se
    return round(math.erfc(zv / math.sqrt(2)), 3)


def walk_ratios(rows: list, every: int = RELEARN_EVERY) -> list:
    """Ratio of each trade against thresholds learned only from the trades before it (no look-ahead)."""
    out, lim = [], None
    for i, r in enumerate(rows):
        if lim is None or i % every == 0:
            lim = learn_limits(rows[:i])
        m = measure(lim, r["asset"], r.get("vol")) if r.get("vol") else None
        out.append({**r, "ratio": m["ratio"] if m else None})
    return out


def simulate(rows: list, lv: dict, n: int = RESUME_N, is_exempt=None) -> dict:
    """rows in time order with 'ratio'; lv = {seg: {on, off}}. Returns kept / skipped rows."""
    states = {seg: {"frozen": False, "low": 0} for seg in SEGMENTS}
    kept, skipped = [], []
    for r in rows:
        if is_exempt and is_exempt(r):
            kept.append(r)
            continue
        seg = seg_of(r["asset"])
        states[seg], act, _ = step(states[seg], r.get("ratio"), lv[seg]["on"], lv[seg]["off"], n)
        (kept if act == "trade" else skipped).append(r)
    return {"kept": kept, "skipped": skipped}


def compare(rows: list, lv: dict, is_exempt=None) -> dict:
    sim = simulate(rows, lv, is_exempt=is_exempt)
    base, kept = stats(rows), stats(sim["kept"])
    return {"without": base, "with": kept, "skipped": stats(sim["skipped"]),
            "p_value": two_prop_p(kept["wins"], kept["wins"] + kept["losses"], base["wins"], base["wins"] + base["losses"])}


def suggest(rows: list, seg: str) -> Optional[dict]:
    """With ≥200 trades in the segment: freeze level on a grid that gives the best walk-forward profit (resume = 0.8 × level)."""
    rows = [r for r in rows if seg_of(r["asset"]) == seg]
    if len(rows) < AUTO_MIN_TRADES:
        return None
    base = stats(rows)
    best = None
    for k in range(8, 31):
        on = round(k / 10, 2)
        lv = {s: {"on": on, "off": round(on * 0.8, 2)} for s in SEGMENTS}
        st = stats(simulate(rows, lv)["kept"])
        if st["trades"] == base["trades"]:
            continue
        if st["profit"] > base["profit"] and (st["winrate"] or 0) > (base["winrate"] or 0) and (best is None or st["profit"] > best["profit"]):
            best = {"on": on, "off": round(on * 0.8, 2), "profit": st["profit"], "winrate": st["winrate"], "kept": st["trades"]}
    return {**(best or {}), "found": bool(best), "trades": len(rows), "profit_without": base["profit"], "winrate_without": base["winrate"]}


def levels(s: dict, seg: str, suggestion: Optional[dict] = None) -> dict:
    on = s.get(f"vol_freeze_on_{seg}") or DEFAULT_ON
    off = s.get(f"vol_freeze_off_{seg}") or DEFAULT_OFF
    if s.get("vol_freeze_auto") and suggestion and suggestion.get("found"):
        return {"on": suggestion["on"], "off": suggestion["off"], "source": "auto"}
    return {"on": float(on), "off": float(off), "source": "manual"}


async def history(uid: str) -> list:
    return await db.trades.find(
        {"user_id": uid, "kind": "virtual", "strategy": "fixed", "status": "closed", "vol": {"$ne": None}},
        {"_id": 0, "id": 1, "asset": 1, "vol": 1, "result": 1, "profit": 1, "opened_at": 1, "channel_id": 1, "channel": 1, "overlap": 1},
    ).sort("opened_at", 1).to_list(20000)


async def limits(uid: str) -> dict:
    hit = _limits_cache.get(uid)
    if hit and time.monotonic() - hit[0] < LIMITS_TTL:
        return hit[1]
    lim = learn_limits(await history(uid))
    _limits_cache[uid] = (time.monotonic(), lim)
    return lim


async def _state(uid: str, seg: str) -> dict:
    return await db.vol_freeze.find_one({"_id": f"{uid}:{seg}"}, {"_id": 0}) or {"frozen": False, "low": 0}


async def _vol(ctx: dict):
    task = ctx.get("vol_task")
    if task is None:
        return ctx.get("vol")
    try:
        return await asyncio.wait_for(asyncio.shield(task), VOL_WAIT_S)
    except Exception:  # noqa: BLE001 - no reading in time counts as "no data"
        return None


async def gate(uid: str, sig_id: str, ctx: dict, p: dict, s: dict, ch) -> bool:
    """True = the signal was skipped by the freeze (nothing opened, virtual or real)."""
    if not s.get("red_skip") or (s.get("trade_bypass") or {}).get("red_zone"):
        return False
    if exempt(p, ch, s):
        return False
    import engine
    seg = seg_of(p["po_asset"])
    m = measure(await limits(uid), p["po_asset"], await _vol(ctx))
    ratio = m["ratio"] if m else None
    sug = (await report(uid, s))["segments"][seg]["suggestion"] if s.get("vol_freeze_auto") else None
    lv = levels(s, seg, sug)
    old = await _state(uid, seg)
    new, act, why = step(old, ratio, lv["on"], lv["off"])
    upd = {**new, "user_id": uid, "seg": seg, "at": iso()}
    if ratio is not None:
        upd["last"] = {"ratio": ratio, "asset": p["po_asset"], "at": iso(), "limit": m["limit"], "ind": m["ind"]}
    if why == "freeze":
        upd["frozen_at"] = iso()
    if why == "resume":
        upd["resumed_at"] = iso()
    await db.vol_freeze.update_one({"_id": f"{uid}:{seg}"}, {"$set": upd}, upsert=True)
    info = {"seg": seg, "ratio": ratio, "on": lv["on"], "off": lv["off"], "action": act, "why": why, "low": new["low"]}
    await db.signals.update_one({"id": sig_id}, {"$set": {"vol_freeze": info}})
    if act == "trade":
        return False
    shown = f"×{ratio:.2f}" if ratio is not None else "нет замера"
    tail = {"freeze": f"≥ {lv['on']:.2f} — заморозка {SEG_RU[seg]}",
            "low": f"≤ {lv['off']:.2f} ({new['low']} из {RESUME_N} для возобновления)",
            "frozen": f"> {lv['off']:.2f} — заморозка {SEG_RU[seg]} продолжается",
            "no_data": f"— заморозка {SEG_RU[seg]} продолжается"}[why]
    note = f"{NOTE} ({shown} {tail}); открытые сделки не трогаем"
    await engine.set_signal(sig_id, status="skipped", vol_skip=True, note=note)
    doc = {"id": sig_id, "user_id": uid, "signal_id": sig_id, "channel_id": ctx.get("channel_id"), "channel": ctx.get("channel"),
           "asset": p["po_asset"], "direction": p["direction"], "expiry": p.get("expiry_seconds"), "seg": seg,
           "ratio": ratio, "on": lv["on"], "off": lv["off"], "why": why, "skipped_at": iso(), "result": None, "status": "pending",
           "source": SOURCE, "note": note}
    await db.vol_freeze_skips.update_one({"id": sig_id}, {"$set": doc}, upsert=True)
    asyncio.create_task(hypothetical(uid, sig_id, p, s, note))
    return True


def outcome(direction: str, open_p, close_p) -> Optional[str]:
    if open_p is None or close_p is None:
        return None
    if close_p == open_p:
        return "draw"
    return "win" if (close_p > open_p) == (direction == "call") else "loss"


async def hypothetical(uid: str, sig_id: str, p: dict, s: dict, note: str) -> None:
    """What the skipped entry would have given on the fixed stake: same prices and payout source as a virtual trade."""
    import engine
    try:
        t_open = time.time()
        open_p, src = await prices.live_price(uid, p["po_asset"])
        if open_p is None:
            try:
                open_p, src = await prices.market_price(p["asset"])
            except Exception:  # noqa: BLE001
                open_p, src = None, "история свечей PO"
        payout, _ = await prices.payout_now(uid, p["po_asset"])
        expiry = int(p.get("expiry_seconds") or 60)
        if src and src.startswith("pocket"):
            await asyncio.sleep(expiry)
        open_p, close_p, src = await engine.virtual_close(uid, {**p, "expiry_seconds": expiry}, t_open, open_p, src)
        res = outcome(p["direction"], open_p, close_p)
        amount = float(s.get("fixed_amount") or 0)
        profit = None if res is None else round(amount * payout / 100, 2) if res == "win" else -amount if res == "loss" else 0.0
        hypo = {"result": res, "profit": profit, "amount": amount, "payout": payout, "open_price": open_p, "close_price": close_p,
                "price_source": src, "closed_at": iso()}
        await db.vol_freeze_skips.update_one({"id": sig_id}, {"$set": {**hypo, "status": "closed" if res else "no_price"}})
        word = {"win": "выигрыш", "loss": "проигрыш", "draw": "ничья", None: "нет цены"}[res]
        money = f" {'+' if (profit or 0) > 0 else ''}{profit:.2f}$" if profit is not None else ""
        await db.signals.update_one({"id": sig_id}, {"$set": {"vol_freeze.hypo": hypo,
                                                               "note": f"{note} · гипотетически: {word}{money}"}})
    except Exception as e:  # noqa: BLE001
        log.warning("hypothetical result %s: %s", sig_id, e)
        await db.vol_freeze_skips.update_one({"id": sig_id}, {"$set": {"status": "error", "error": str(e)[:200]}})


def time_cells(rows: list, tz_name: str) -> dict:
    """Hour × weekday table (signal time zone) for a later hours/days filter; a cell counts only with ≥ MIN_CELL trades."""
    tz = ZoneInfo(tz_name)

    def cell(rs):
        w = sum(r["result"] == "win" for r in rs)
        n = len(rs)
        lo, hi = wilson(w, n)
        return {"n": n, "wins": w, "losses": n - w, "wr": round(w / n * 100, 1) if n else None,
                "wr_ci95": [lo, hi], "enough": n >= MIN_CELL}

    rows = [r for r in rows if r.get("result") in ("win", "loss") and r.get("opened_at")]
    by_h: dict = {}
    by_d: dict = {}
    grid: dict = {}
    for r in rows:
        t = datetime.fromisoformat(r["opened_at"]).astimezone(tz)
        by_h.setdefault(t.hour, []).append(r)
        by_d.setdefault(t.weekday(), []).append(r)
        grid.setdefault(f"{t.weekday()}:{t.hour}", []).append(r)
    return {"tz": tz_name, "min_n": MIN_CELL, "n": len(rows), "overall": cell(rows),
            "hours": {str(h): cell(by_h.get(h, [])) for h in range(24)},
            "days": {str(d): cell(by_d.get(d, [])) for d in range(7)},
            "grid": {k: cell(v) for k, v in sorted(grid.items())},
            "day_names": ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]}


async def report(uid: str, s: dict) -> dict:
    hit = _report_cache.get(uid)
    if hit and time.monotonic() - hit[0] < REPORT_TTL:
        return hit[1]
    rows = await history(uid)
    usable = [r for r in rows if _usable(r)]
    walked = walk_ratios(usable[-WALK_MAX:])
    out = {"trades_with_vol": len(usable), "segments": {}}
    for seg in SEGMENTS:
        sr = [r for r in walked if seg_of(r["asset"]) == seg]
        sug = suggest(walked, seg)
        lv = levels(s, seg, sug)
        out["segments"][seg] = {"trades": len(sr), "auto_ready": len(sr) >= AUTO_MIN_TRADES, "suggestion": sug,
                                "backtest": compare(sr, {x: {"on": lv["on"], "off": lv["off"]} for x in SEGMENTS},
                                                    is_exempt=lambda r: bool(r.get("overlap")))}
    _report_cache[uid] = (time.monotonic(), out)
    return out


async def overview(uid: str) -> dict:
    s = await get_settings(uid)
    rep = await report(uid, s)
    segs = {}
    for seg in SEGMENTS:
        st = await _state(uid, seg)
        r = rep["segments"][seg]
        lv = levels(s, seg, r["suggestion"])
        segs[seg] = {"title": SEG_RU[seg], "state": "frozen" if st.get("frozen") else "trading", "low": st.get("low", 0),
                     "frozen_at": st.get("frozen_at"), "resumed_at": st.get("resumed_at"), "last": st.get("last"),
                     "levels": lv, "trades": r["trades"], "auto_ready": r["auto_ready"], "suggestion": r["suggestion"],
                     "backtest": r["backtest"]}
    skips = await db.vol_freeze_skips.find({"user_id": uid}, {"_id": 0}).sort("skipped_at", -1).to_list(2000)
    done = [x for x in skips if x.get("result")]
    channels = [{"id": str(c["id"]), "title": c.get("title")} for c in s.get("tg_channels", []) + s.get("yt_channels", []) + s.get("own_channels", [])]
    return {"enabled": bool(s.get("red_skip")), "bypassed": bool((s.get("trade_bypass") or {}).get("red_zone")),
            "auto": bool(s.get("vol_freeze_auto")), "auto_min_trades": AUTO_MIN_TRADES, "resume_n": RESUME_N,
            "trades_with_vol": rep["trades_with_vol"], "segments": segs,
            "skipped": {"n": len(skips), "pending": sum(x.get("status") == "pending" for x in skips), **stats(done),
                        "recent": skips[:20]},
            "series_channels": [str(x) for x in (s.get("vol_freeze_series_channels") or [])], "channels": channels}


class LevelIn(BaseModel):
    on: float = Field(..., gt=0, le=10)
    off: float = Field(..., gt=0, le=10)


class FreezeIn(BaseModel):
    enabled: Optional[bool] = None
    auto: Optional[bool] = None
    levels: Optional[Dict[str, LevelIn]] = None
    series_channels: Optional[List[str]] = None


@router.get("")
async def get_freeze(u: dict = Depends(get_current_user)):
    return await overview(u["user_id"])


@router.put("")
async def put_freeze(body: FreezeIn, u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    fields: dict = {}
    if body.enabled is not None:
        fields["red_skip"] = body.enabled
    if body.auto is not None:
        fields["vol_freeze_auto"] = body.auto
    for seg, lv in (body.levels or {}).items():
        if seg not in SEGMENTS:
            raise HTTPException(400, "Неизвестный сегмент: нужен otc или market")
        if lv.off >= lv.on:
            raise HTTPException(400, "Уровень возобновления должен быть ниже уровня заморозки")
        fields[f"vol_freeze_on_{seg}"] = lv.on
        fields[f"vol_freeze_off_{seg}"] = lv.off
    if body.series_channels is not None:
        fields["vol_freeze_series_channels"] = [str(x) for x in body.series_channels]
    if fields:
        await update_settings(uid, fields)
        _report_cache.pop(uid, None)
    if body.enabled is False:
        # Switching off lifts any freeze so turning it back on starts clean
        await db.vol_freeze.update_many({"user_id": uid}, {"$set": {"frozen": False, "low": 0}})
    return await overview(uid)


@router.get("/time-stats")
async def time_stats(days: int = Query(30, ge=1, le=365), u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    s = await get_settings(uid)
    since = iso(datetime.now(timezone.utc) - timedelta(days=days))
    rows = await db.trades.find({"user_id": uid, "kind": "virtual", "strategy": "fixed", "status": "closed", "overlap": {"$ne": True},
                                 "opened_at": {"$gte": since}}, {"_id": 0, "result": 1, "opened_at": 1}).to_list(50000)
    return {**time_cells(rows, s["signal_tz"]), "days_back": days}


def mount() -> None:
    """Serve /api/vol-freeze through the volatility router (included by server.py), exactly once."""
    if not any(getattr(r, "path", "") == "/api/vol-freeze" for r in volatility.router.routes):
        volatility.router.routes.extend(router.routes)


mount()
