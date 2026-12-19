import asyncio
import logging
import time
from datetime import timedelta
from statistics import mean, pstdev
from fastapi import APIRouter, Depends, Query
import httpx
from datetime import datetime
from db import db, now, iso
from auth import get_current_user
import prices

log = logging.getLogger("volatility")
router = APIRouter(prefix="/api")
MIN_TRADES = 50
_ind_cache: dict = {}
_thr_cache: dict = {}
_otc_cache: dict = {}
OTC_REFERENCE_ASSETS = (("EURUSD_otc", "EURUSD"), ("GBPUSD_otc", "GBPUSD"), ("USDJPY_otc", "USDJPY"))


def compute(closes: list, highs: list, lows: list) -> dict:
    c = closes[-20:]
    sma = mean(c)
    bbw = 4 * pstdev(c) / sma * 100 if sma else 0
    trs = [max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])) for i in range(len(closes) - 14, len(closes))]
    hist = [4 * pstdev(closes[i - 20:i]) / mean(closes[i - 20:i]) * 100 for i in range(20, len(closes) + 1, 5) if mean(closes[i - 20:i])]
    pctl = round(sum(h < bbw for h in hist) / len(hist) * 100) if len(hist) >= 20 else None
    return {"bbw": round(bbw, 5), "atr": round(mean(trs) / closes[-1] * 100, 5), "pctl": pctl}


async def _po_candles(po, asset: str):
    rows = await asyncio.wait_for(po.client.get_candles(asset, 60, 3600), 10)
    rows = [r for r in rows if r.get("close") is not None]
    return [float(r["close"]) for r in rows], [float(r.get("high", r["close"])) for r in rows], [float(r.get("low", r["close"])) for r in rows]


async def _yahoo_candles(asset: str):
    async with httpx.AsyncClient(timeout=10, headers={"User-Agent": "Mozilla/5.0"}) as c:
        r = await c.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{prices.yahoo_symbol(asset)}?interval=1m&range=1d")
    q = r.json()["chart"]["result"][0]["indicators"]["quote"][0]
    rows = [(cl, h, lo) for cl, h, lo in zip(q["close"], q["high"], q["low"]) if None not in (cl, h, lo)]
    return [x[0] for x in rows], [x[1] for x in rows], [x[2] for x in rows]


async def indicators(po, po_asset: str, asset: str):
    """Bollinger width (20,2) and ATR(14) in % of price on 1-minute candles."""
    cache_key = (id(po.client) if po.connected else "offline", po_asset)
    hit = _ind_cache.get(cache_key)
    if hit and time.time() - hit[0] < 30:
        return hit[1]
    res = None
    srcs = ([("pocket", lambda: _po_candles(po, po_asset))] if po.connected else []) + \
           ([("yahoo", lambda: _yahoo_candles(asset))] if not po_asset.endswith("_otc") else [])
    for src, fn in srcs:
        try:
            cl, h, lo = await fn()
            if len(cl) >= 21:
                res = {**compute(cl, h, lo), "src": src, "at": iso()}
                break
        except Exception as e:
            log.warning("candles %s %s: %s", src, po_asset, e)
    _ind_cache[cache_key] = (time.time(), res)
    return res


def _po_sources(uid: str) -> list:
    from hub import po_for
    sources = [po_for(uid)]
    try:
        from poaccounts import connected_managers
        sources.extend(connected_managers(uid))
    except ImportError:
        pass
    return list(dict.fromkeys(sources))


async def current_otc(uid: str):
    """Current OTC volatility used by the global stop and the dashboard indicators."""
    hit = _otc_cache.get(uid)
    if hit and time.time() - hit[0] < 30:
        return hit[1]
    result = None
    for po in _po_sources(uid):
        for po_asset, asset in OTC_REFERENCE_ASSETS:
            result = await indicators(po, po_asset, asset)
            if result:
                result = {**result, "asset": po_asset, "account": po.account, "is_demo": po.is_demo}
                break
        if result:
            break
    _otc_cache[uid] = (time.time(), result)
    return result


async def latest_otc_volatility(uid: str):
    """Last saved OTC value for keeping the chart visible without a live broker feed."""
    rows = await db.trades.find(
        {"user_id": uid, "status": "closed", "vol": {"$ne": None}, "asset": {"$regex": "_otc$"}},
        {"_id": 0, "asset": 1, "vol": 1, "closed_at": 1},
    ).sort("closed_at", -1).limit(1).to_list(1)
    if not rows or not rows[0].get("vol"):
        return None
    return {**rows[0]["vol"], "asset": rows[0].get("asset"), "at": rows[0].get("closed_at"), "stale": True}


async def current_market(uid: str):
    """Current non-OTC volatility used to keep the dashboard line live during trade pauses."""
    sources = _po_sources(uid)
    po = next((m for m in sources if m.connected), sources[0])
    values = await asyncio.gather(*(indicators(po, asset, asset) for _, asset in OTC_REFERENCE_ASSETS))
    values = [v for v in values if v]
    if not values:
        return None
    return {
        "bbw": round(mean(v["bbw"] for v in values), 5),
        "atr": round(mean(v["atr"] for v in values), 5),
        "pctl": round(mean(v["pctl"] for v in values if v.get("pctl") is not None)) if any(v.get("pctl") is not None for v in values) else None,
        "asset": "market",
        "at": iso(),
    }


async def otc_over_level(uid: str, settings: dict):
    """Current OTC market volatility at/above the manually set level (regardless of the stop toggle)."""
    if not settings.get("vol_stop_otc_level"):
        return None
    vol = await current_otc(uid)
    value = (vol or {}).get("bbw")
    if value is None or value < float(settings["vol_stop_otc_level"]):
        return None
    return {"vol": vol, "value": value, "level": float(settings["vol_stop_otc_level"])}


async def otc_stop_reason(uid: str, settings: dict):
    if not settings.get("vol_stop_otc"):
        return None
    return await otc_over_level(uid, settings)


def _wr(rows):
    w = sum(r["result"] == "win" for r in rows)
    return round(w / len(rows) * 100, 1) if rows else None


def learn(rows: list) -> dict:
    rows = [r for r in rows if r.get("vol") and r.get("result") in ("win", "loss")]
    n = len(rows)
    out = {"n": n, "ready": n >= MIN_TRADES, "threshold": None}
    if n < 20:
        return out
    best = None
    for ind in ("bbw", "atr"):
        vals = sorted(r["vol"][ind] for r in rows)
        for q in (0.5, 0.6, 0.7, 0.75, 0.8, 0.85, 0.9):
            t = vals[int(q * (n - 1))]
            above = [r for r in rows if r["vol"][ind] >= t]
            below = [r for r in rows if r["vol"][ind] < t]
            if len(above) < max(5, n * 0.08) or not below:
                continue
            pa = sum(r.get("profit") or 0 for r in above)
            wa, wb = _wr(above), _wr(below)
            if pa < 0 and wa < wb - 5 and (best is None or -pa > best["saved"]):
                best = {"indicator": ind, "value": t, "n_above": len(above), "wr_above": wa, "wr_below": wb, "saved": round(-pa, 2)}
    starts = [rows[i]["vol"]["bbw"] for i in range(1, n - 1) if rows[i]["result"] == "loss" and rows[i + 1]["result"] == "loss" and rows[i - 1]["result"] != "loss"]
    out.update(threshold=best, avg_bbw=round(mean(r["vol"]["bbw"] for r in rows), 5),
               loss_series_bbw=round(mean(starts), 5) if starts else None, loss_series=len(starts))
    return out


def zone(th: dict, vol) -> dict | None:
    """Current level vs the bot's own win/loss history: danger True (red) / False (green) / None (no history)."""
    if not vol:
        return None
    out = {"bbw": vol["bbw"], "atr": vol["atr"], "danger": None, "basis": None, "limit": None, "ind": "bbw"}
    t = (th or {}).get("threshold")
    if t:
        out.update(danger=vol[t["indicator"]] >= t["value"], basis="threshold", limit=t["value"], ind=t["indicator"])
    elif (th or {}).get("loss_series_bbw"):
        out.update(danger=vol["bbw"] >= th["loss_series_bbw"], basis="loss_series", limit=th["loss_series_bbw"])
    elif vol.get("day_limit") is not None:
        out.update(danger=vol["bbw"] >= vol["day_limit"], basis="day", limit=vol["day_limit"], pctl=vol.get("pctl"))
    elif vol.get("pctl") is not None:
        out.update(danger=vol["pctl"] >= 80, basis="day_pct", limit=80, pctl=vol["pctl"])
    return out


def blocked_by(th: dict, vol) -> bool:
    return bool(th and th.get("ready") and th.get("threshold") and vol and vol.get(th["threshold"]["indicator"], 0) >= th["threshold"]["value"])


def walk_forward(rows: list) -> dict:
    rows = [r for r in rows if r.get("vol") and r.get("result") in ("win", "loss", "draw")][-2000:]
    total = round(sum(r.get("profit") or 0 for r in rows), 2)
    blocked, th = [], None
    for i in range(MIN_TRADES, len(rows)):
        if th is None or (i - MIN_TRADES) % 25 == 0:
            th = learn(rows[:i])
        if blocked_by(th, rows[i]["vol"]):
            blocked.append(rows[i])
    bp = round(sum(r.get("profit") or 0 for r in blocked), 2)
    return {"trades": len(rows), "profit_without": total, "profit_with": round(total - bp, 2), "blocked": len(blocked),
            "blocked_wr": _wr([r for r in blocked if r["result"] != "draw"]), "gain": round(-bp, 2)}


async def _rows(uid: str, q: dict, since=None) -> list:
    q = {"user_id": uid, "status": "closed", **q}
    if since:
        q["opened_at"] = {"$gte": since}
    return await db.trades.find(q, {"_id": 0, "vol": 1, "result": 1, "profit": 1, "opened_at": 1, "vol_blocked": 1}).sort("opened_at", 1).to_list(20000)


async def threshold(uid: str, asset: str, channel_id, strategy: str) -> dict:
    k = (uid, asset, channel_id, strategy)
    hit = _thr_cache.get(k)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    th = learn(await _rows(uid, {"kind": "virtual", "asset": asset, "channel_id": channel_id, "strategy": strategy, "vol": {"$ne": None}}))
    _thr_cache[k] = (time.time(), th)
    return th


@router.post("/volatility/backfill")
async def backfill(u: dict = Depends(get_current_user)):
    """Fill indicators for last 7 days of non-OTC trades from Yahoo 1m candles."""
    uid = u["user_id"]
    rows = await db.trades.find({"user_id": uid, "vol": None, "opened_at": {"$gte": iso(now() - timedelta(days=7))}, "asset": {"$not": {"$regex": "_otc$"}}},
                                {"_id": 0, "id": 1, "asset": 1, "opened_at": 1}).to_list(50000)
    series, done = {}, 0
    async with httpx.AsyncClient(timeout=20, headers={"User-Agent": "Mozilla/5.0"}) as c:
        for a in {r["asset"] for r in rows}:
            try:
                r = await c.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{prices.yahoo_symbol(a)}?interval=1m&range=7d")
                d = r.json()["chart"]["result"][0]
                q = d["indicators"]["quote"][0]
                series[a] = [(t, cl, h, lo) for t, cl, h, lo in zip(d["timestamp"], q["close"], q["high"], q["low"]) if None not in (cl, h, lo)]
            except Exception as e:
                log.warning("backfill %s: %s", a, e)
    import bisect
    from datetime import datetime
    stamps = {a: [x[0] for x in sr] for a, sr in series.items()}
    for r in rows:
        sr = series.get(r["asset"])
        if not sr:
            continue
        ts = datetime.fromisoformat(r["opened_at"]).timestamp()
        i = bisect.bisect_right(stamps[r["asset"]], ts)
        win = sr[max(0, i - 40):i]
        if len(win) < 21 or ts - win[-1][0] > 180:
            continue
        v = {**compute([x[1] for x in win], [x[2] for x in win], [x[3] for x in win]), "src": "yahoo-history", "at": r["opened_at"]}
        await db.trades.update_one({"id": r["id"]}, {"$set": {"vol": v}})
        done += 1
    _thr_cache.clear()
    _ov_cache.pop(uid, None)
    return {"checked": len(rows), "filled": done}


def flag_eval(rows: list) -> dict:
    rows = [r for r in rows if r.get("result") in ("win", "loss", "draw")]
    total = round(sum(r.get("profit") or 0 for r in rows), 2)
    fl = [r for r in rows if r.get("vol_blocked")]
    bp = round(sum(r.get("profit") or 0 for r in fl), 2)
    return {"trades": len(rows), "profit_without": total, "profit_with": round(total - bp, 2), "blocked": len(fl),
            "blocked_wr": _wr([r for r in fl if r["result"] != "draw"]), "gain": round(-bp, 2)}


_ov_cache: dict = {}


@router.get("/volatility")
async def overview(days: int = Query(90, ge=7, le=365), u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    hit = _ov_cache.get(uid)
    if hit and hit[1] == days and time.time() - hit[0] < 120:
        return hit[2]
    since = iso(now() - timedelta(days=days))
    keys = await db.trades.aggregate([
        {"$match": {"user_id": uid, "status": "closed", "vol": {"$ne": None}, "opened_at": {"$gte": since}}},
        {"$group": {"_id": {"asset": "$asset", "channel_id": "$channel_id", "strategy": "$strategy", "kind": "$kind"},
                    "channel": {"$last": "$channel"}, "n": {"$sum": 1}, "last_vol": {"$last": "$vol"}}},
        {"$sort": {"n": -1, "_id.asset": 1, "_id.strategy": 1, "_id.kind": 1}}, {"$limit": 60}]).to_list(60)
    from hub import po_for
    assets = list({k["_id"]["asset"] for k in keys})
    cur = dict(zip(assets, await asyncio.gather(*(indicators(po_for(uid), a, a.replace("_otc", "")) for a in assets))))
    out = []
    for k in keys:
        i = k["_id"]
        # $group drops keys whose field is missing on the trades
        i = {"asset": None, "channel_id": None, "strategy": None, "kind": None, **i}
        rows = await _rows(uid, {"kind": i["kind"], "asset": i["asset"], "channel_id": i["channel_id"], "strategy": i["strategy"], "vol": {"$ne": None}}, since)
        th = await threshold(uid, i["asset"], i["channel_id"], i["strategy"])
        real_flag = [r for r in rows if r.get("vol_blocked")]
        out.append({"asset": i["asset"], "channel_id": i["channel_id"], "channel": k["channel"], "strategy": i["strategy"], "kind": i["kind"],
                    "learn": th, "eval": flag_eval(rows) if i["kind"] == "pocket" else walk_forward(rows), "last_vol": k["last_vol"], "blocked_now": blocked_by(th, k["last_vol"]),
                    "flagged": len(real_flag), "flagged_profit": round(sum(r.get("profit") or 0 for r in real_flag), 2),
                    "now": zone(th, cur.get(i["asset"]))})
    skipped = await db.signals.count_documents({"user_id": uid, "vol_skip": True, "received_at": {"$gte": since}})
    tot = {kind: {"without": round(sum(x["eval"]["profit_without"] for x in out if x["kind"] == kind), 2),
                  "with": round(sum(x["eval"]["profit_with"] for x in out if x["kind"] == kind), 2)} for kind in ("virtual", "pocket")}
    res = {"keys": out, "min_trades": MIN_TRADES, "real_skipped": skipped, "totals": tot}
    _ov_cache[uid] = (time.time(), days, res)
    return res


MARKETS = [("forex", "Forex", ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD"]), ("stocks", "Акции", ["#AAPL", "#MSFT", "#TSLA", "#AMZN"]),
           ("crypto", "Крипта", ["BTCUSD", "ETHUSD"]), ("commodities", "Сырьё", ["XAUUSD", "USCRUDE"]),
           ("indices", "Индексы", ["SP500", "NASUSD", "DJI30"])]
_mk_cache: dict = {}
_NO_PO = type("NoPO", (), {"connected": False})()


@router.get("/volatility/markets")
async def markets(u: dict = Depends(get_current_user)):
    return await market_levels(u["user_id"])


async def market_levels(uid: str) -> dict:
    hit = _mk_cache.get(uid)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    rows = await db.trades.find({"user_id": uid, "status": "closed", "kind": "virtual", "vol": {"$ne": None},
                                 "opened_at": {"$gte": iso(now() - timedelta(days=90))}},
                                {"_id": 0, "asset": 1, "vol": 1, "result": 1, "profit": 1}).sort("opened_at", 1).to_list(20000)
    by_cat: dict = {}
    for r in rows:
        by_cat.setdefault(prices.category(r["asset"]), []).append(r)
    out = []
    for key, title, members in MARKETS:
        vals = [v for v in await asyncio.gather(*(indicators(_NO_PO, a, a) for a in members)) if v]
        th = learn(by_cat.get(key, []))
        pc = [v["pctl"] for v in vals if v.get("pctl") is not None]
        vol = {"bbw": round(mean(v["bbw"] for v in vals), 5), "atr": round(mean(v["atr"] for v in vals), 5),
               "pctl": round(mean(pc)) if pc else None} if vals else None
        if vol:
            day = await _avg_series(members, "bbw")
            if len(day) >= 10:
                vs = sorted(x["v"] for x in day)
                vol["day_limit"] = vs[int(0.8 * (len(vs) - 1))]
        out.append({"key": key, "title": title, "members": members, "trades": th["n"], "learn": th, **(zone(th, vol) or {"bbw": None, "danger": None})})
    res = {"markets": out, "at": iso()}
    _mk_cache[uid] = (time.time(), res)
    return res


_hist_cache: dict = {}


async def _day_series(asset: str) -> list:
    hit = _hist_cache.get(asset)
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    try:
        async with httpx.AsyncClient(timeout=10, headers={"User-Agent": "Mozilla/5.0"}) as c:
            r = await c.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{prices.yahoo_symbol(asset)}?interval=1m&range=1d")
        d = r.json()["chart"]["result"][0]
        q = d["indicators"]["quote"][0]
        rows = [(t, cl, h, lo) for t, cl, h, lo in zip(d["timestamp"], q["close"], q["high"], q["low"]) if None not in (cl, h, lo)]
    except Exception as e:
        log.warning("day series %s: %s", asset, e)
        rows = []
    out = []
    for i in range(34, len(rows) + 1, 5):
        w = rows[max(0, i - 40):i]
        v = compute([x[1] for x in w], [x[2] for x in w], [x[3] for x in w])
        out.append((w[-1][0] // 300 * 300, v["bbw"], v["atr"]))
    _hist_cache[asset] = (time.time(), out)
    return out


async def _avg_series(members: list, ind: str) -> list:
    pts: dict = {}
    for ser in await asyncio.gather(*(_day_series(a) for a in members)):
        for t, b, a in ser:
            pts.setdefault(t, []).append(a if ind == "atr" else b)
    return [{"t": t, "v": round(mean(v), 5)} for t, v in sorted(pts.items())]


@router.get("/volatility/markets/history")
async def markets_history(u: dict = Depends(get_current_user)):
    lv = {m["key"]: m for m in (await market_levels(u["user_id"]))["markets"]}
    res = []
    for key, title, members in MARKETS:
        m = lv[key]
        ind = m.get("ind") or "bbw"
        series = await _avg_series(members, ind)
        limit = m.get("limit") if m.get("basis") in ("threshold", "loss_series", "day") else None
        res.append({"key": key, "title": title, "ind": ind, "limit": limit, "basis": m.get("basis"), "series": series})
    return {"markets": res}


STRAT_RU = {"fixed": "Фикс.", "percent": "% баланса", "martingale": "Мартингейл"}
IND_RU = {"bbw": "ширина Боллинджера", "atr": "ATR"}


def _name(asset: str) -> str:
    base = asset.replace("_otc", "")
    return (f"{base[:3]}/{base[3:]}" if len(base) == 6 else base) + (" OTC" if asset.endswith("_otc") else "")


async def check_zones(uid: str) -> int:
    """Notify on entering/leaving the danger volatility zone for trained keys. Returns number of messages."""
    from engine import send_tg
    from hub import po_for
    from db import get_settings
    keys = await db.trades.aggregate([
        {"$match": {"user_id": uid, "kind": "virtual", "vol": {"$ne": None}, "opened_at": {"$gte": iso(now() - timedelta(days=30))}}},
        {"$group": {"_id": {"asset": "$asset", "channel_id": "$channel_id", "strategy": "$strategy"}, "channel": {"$last": "$channel"}}}]).to_list(500)
    s = await get_settings(uid)
    events: dict = {}
    for k in keys:
        i = k["_id"]
        th = await threshold(uid, i["asset"], i["channel_id"], i["strategy"])
        if not (th.get("ready") and th.get("threshold")):
            continue
        t = th["threshold"]
        cur = await indicators(po_for(uid), i["asset"], i["asset"].replace("_otc", ""))
        if not cur:
            continue
        val = cur[t["indicator"]]
        zid = f"{i['asset']}|{i['channel_id']}|{i['strategy']}"
        st = await db.vol_zones.find_one({"user_id": uid, "key": zid}, {"_id": 0}) or {"in_zone": False, "changed_at": None}
        inside = val >= t["value"] if not st["in_zone"] else val >= t["value"] * 0.9
        if inside == st["in_zone"] or (st["changed_at"] and now().timestamp() - st["changed_at"] < 300):
            continue
        await db.vol_zones.update_one({"user_id": uid, "key": zid}, {"$set": {"in_zone": inside, "changed_at": now().timestamp(), "value": val}}, upsert=True)
        line = (f"• {k['channel'] or '—'} · {STRAT_RU.get(i['strategy'], i['strategy'])}: {IND_RU[t['indicator']]} {val:.4f}% "
                f"{'≥' if inside else '<'} порога {t['value']:.4f}% (WR выше порога {t['wr_above']:.0f}% против {t['wr_below']:.0f}%)")
        events.setdefault((i["asset"], inside), []).append(line)
    for (asset, inside), lines in events.items():
        if inside:
            tail = "Реальные ставки по этим связкам на паузе." if s.get("vol_filter") else "Фильтр выключен — ставки не блокируются."
            msg = f"⚠️ Опасная волатильность: {_name(asset)}\n" + "\n".join(lines) + f"\n{tail}"
        else:
            msg = f"✅ Волатильность в норме: {_name(asset)}\n" + "\n".join(lines) + ("\nРеальные ставки снова разрешены." if s.get("vol_filter") else "")
        await send_tg(uid, msg)
    return len(events)


async def zone_loop() -> None:
    while True:
        try:
            for uid in await db.trades.distinct("user_id", {"kind": "virtual", "vol": {"$ne": None}, "opened_at": {"$gte": iso(now() - timedelta(days=30))}}):
                await check_zones(uid)
        except Exception as e:
            log.warning("zone loop: %s", e)
        await asyncio.sleep(60)


_sample_status = {}
_SAMPLE_USERS = {"$or": [
    *[{key + ".0": {"$exists": True}} for key in ("tg_channels", "yt_channels", "own_channels", "po_accounts")],
    *[{key: {"$exists": True, "$nin": ["", None]}} for key in ("po_ssid_demo", "po_ssid_real")],
]}


async def _sample_user(uid):
    import math
    async def read(fetch):
        try:
            row = await asyncio.wait_for(fetch(uid), timeout=42)
            if row and row.get("bbw") is not None and math.isfinite(float(row["bbw"])):
                return round(float(row["bbw"]), 5), "ok"
            return None, "no_quotes"
        except asyncio.TimeoutError:
            return None, "timeout"
        except Exception as exc:
            log.warning("BBW %s failed: %s", fetch.__name__, type(exc).__name__)
            return None, "error"

    otc, market = await asyncio.gather(read(current_otc), read(current_market))
    at = now()
    state = {"checked": iso(at), "otc": otc[1], "market": market[1]}
    fields = {k: v[0] for k, v in (("otc", otc), ("market", market)) if v[0] is not None}
    if fields:
        bucket = int(at.timestamp() // 60)
        try:
            await db.vol_samples.update_one(
                {"_id": f"{uid}:{bucket}"},
                {"$set": {"user_id": uid, "at": iso(at), "at_ts": at.timestamp(), **fields}},
                upsert=True)
        except Exception as exc:
            log.warning("BBW write failed: %s", type(exc).__name__)
            state["write_error"] = True
    _sample_status[uid] = state
    return (int(otc[0] is not None), int(market[0] is not None)) if not state.get("write_error") else (0, 0)


def sample_status(uid, samples):
    state = dict(_sample_status.get(uid, {}))
    checked = state.get("checked")
    state["stale"] = bool(checked and (now() - datetime.fromisoformat(checked)).total_seconds() > 180)
    for k in ("otc", "market"):
        state[k + "_count"] = sum(row.get(k) is not None for row in samples)
        state[k + "_last"] = next((row["at"] for row in reversed(samples) if row.get(k) is not None), None)
    return state


async def sample_loop() -> None:
    try:
        await db.vol_samples.create_index([("user_id", 1), ("at", 1)])
    except Exception as exc:
        log.warning("BBW index: %s", type(exc).__name__)
    cleanup_at = 0
    while True:
        started = time.monotonic()
        try:
            uids = await db.settings.distinct("_id", _SAMPLE_USERS)
            limit = asyncio.Semaphore(6)
            async def collect(uid):
                async with limit:
                    return await _sample_user(uid)
            results = await asyncio.gather(*(collect(uid) for uid in uids), return_exceptions=True)
            saved = [r for r in results if isinstance(r, tuple)]
            log.info("BBW minute users=%d otc=%d market=%d failed=%d", len(uids),
                     sum(r[0] for r in saved), sum(r[1] for r in saved), len(uids)-len(saved))
            if started >= cleanup_at:
                await db.vol_samples.delete_many({"at_ts": {"$lt": now().timestamp() - 86400 * 31}})
                cleanup_at = started + 3600
        except Exception as exc:
            log.warning("vol sample loop: %s", type(exc).__name__)
        await asyncio.sleep(max(1, 60 - (time.monotonic() - started)))


def merge_stop_intervals(events: list, still_active: bool) -> list:
    """Timestamps when a signal was skipped by the OTC stop → [{from, to}] chart bands.
    Consecutive skips merge into one interval; `to=None` means the stop is still on."""
    def t(v):
        return datetime.fromisoformat(v).timestamp()

    ivs: list = []
    for x in sorted(e for e in events if e):
        if ivs and ivs[-1]["to"] is None:
            continue
        last = ivs[-1] if ivs else None
        if last and x > last["to"] and (t(x) - t(last["to"])) <= 600:
            last["to"] = x
        elif last and x > last["from"] and x < last["to"]:
            continue
        else:
            ivs.append({"from": x, "to": x})
    if still_active and ivs:
        ivs[-1]["to"] = None
    return ivs
