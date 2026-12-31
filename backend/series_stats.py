"""Overlap series statistics from the actual trades (series_id/series_leg; older rows: chained by the overlap flag).

A series = the first entry + overlaps after losses. Won «на входе / на 1-м / 2-м / 3-м перекрытии», fully lost (every allowed overlap
lost → the next trade went at the base stake), lost early (the series ended before its last overlap) or still open. Counted separately
for virtual accounts, REAL-сверка, PO DEMO / PO REAL and the ALEXGOODTRADE twin. Pure functions + GET /api/series-stats.
"""
from datetime import timedelta

from fastapi import APIRouter, Depends, Query

from auth import get_current_user

router = APIRouter(prefix="/api/series-stats")
TWIN_ID = "twin_alex"
LEG_RU = ["на входе", "на 1-м", "на 2-м", "на 3-м", "на 4-м", "на 5-м"]


def bucket(t: dict) -> str | None:
    if t.get("kind") == "pocket":
        if t.get("status") in ("error", "skipped") or not t.get("po_trade_id"):
            return None
        name = "PO REAL" if t.get("account") == "real" else "PO DEMO"
    elif t.get("strategy") == "real_shadow":
        name = "REAL·сверка"
    elif t.get("kind") == "virtual":
        name = "Виртуально"
    else:
        return None
    return ("Двойник · " if str(t.get("channel_id")) == TWIN_ID else "") + name


def _one_virtual_per_signal(trades: list) -> list:
    """The 5 virtual strategies trade the same legs: keep one row per signal (the «fixed» one when present)."""
    best = {}
    out = []
    for t in trades:
        if t.get("kind") == "virtual" and t.get("strategy") != "real_shadow":
            k = t.get("signal_id")
            cur = best.get(k)
            if cur is None or (t.get("strategy") == "fixed" and cur.get("strategy") != "fixed"):
                best[k] = t
        else:
            out.append(t)
    return out + list(best.values())


def build(trades: list) -> dict:
    """{bucket: [series, ...]}; a series = its legs in time order."""
    groups: dict = {}
    for t in sorted(_one_virtual_per_signal(trades), key=lambda x: x.get("opened_at") or ""):
        b = bucket(t)
        if not b:
            continue
        g = groups.setdefault((b, str(t.get("channel_id"))), {"by_id": {}, "order": [], "cur": None})
        sid = t.get("series_id")
        if sid:
            if sid not in g["by_id"]:
                g["by_id"][sid] = []
                g["order"].append(g["by_id"][sid])
            g["by_id"][sid].append(t)
            g["cur"] = g["by_id"][sid]
        elif t.get("overlap") and g["cur"] is not None:
            g["cur"].append(t)
        else:
            g["cur"] = [t]
            g["order"].append(g["cur"])
    out: dict = {}
    for (b, _), g in groups.items():
        out.setdefault(b, []).extend(g["order"])
    for b in out:
        out[b].sort(key=lambda legs: legs[0].get("opened_at") or "")
    return out


def outcome(legs: list, cap: int) -> tuple:
    """('won', leg) | ('lost_full', None) | ('lost_early', None) | ('open', None)."""
    for i, t in enumerate(legs):
        if t.get("result") == "win":
            return "won", i
    if any(t.get("status") == "open" for t in legs):
        return "open", None
    return ("lost_full", None) if len(legs) - 1 >= cap else ("lost_early", None)


def summarize(trades: list, cap: int = 3) -> dict:
    res = {}
    for b, series in build(trades).items():
        won_at = [0] * (cap + 1)
        d = {"series": len(series), "won_at": won_at, "lost_full": 0, "lost_early": 0, "open": 0, "streak": 0, "max_streak": 0,
             "lost_cost": 0.0, "lost_units": 0.0}
        for legs in series:
            kind, leg = outcome(legs, cap)
            if kind == "won":
                won_at[min(leg, cap)] += 1
                d["streak"] = 0
            elif kind == "lost_full":
                d["lost_full"] += 1
                d["streak"] += 1
                d["max_streak"] = max(d["max_streak"], d["streak"])
                base = float(legs[0].get("amount") or 0) or 1.0
                d["lost_cost"] += -sum(float(t.get("profit") or 0) for t in legs)
                d["lost_units"] += sum(float(t.get("amount") or 0) for t in legs) / base
            else:
                d[kind] += 1
        d["lost_cost"], d["lost_units"] = round(d["lost_cost"], 2), round(d["lost_units"], 2)
        res[b] = d
    return res


def line(name: str, d: dict, limit: int, cap: int = 3) -> str:
    won = " / ".join(f"{LEG_RU[i] if i < len(LEG_RU) else f'на {i}-м'} {n}" for i, n in enumerate(d["won_at"]))
    txt = (f"{name}: серий {d['series']}; проиграно полностью подряд {d['streak']} (лимит «Макс. N серий подряд» {limit or 'нет'}); "
           f"выиграно {won}")
    if d["lost_full"]:
        txt += (f"; полностью проиграно {d['lost_full']} ({d['lost_full']} × {cap} перекрытия не зашли, ставка вернулась к базе после каждой; "
                f"стоимость −{d['lost_units']:g} ставок, −{d['lost_cost']:.2f})")
    if d["lost_early"]:
        txt += f"; оборвались до {cap}-го перекрытия {d['lost_early']}"
    if d["open"]:
        txt += f"; в работе {d['open']}"
    return txt


def lines(trades: list, limit: int, cap: int = 3) -> list:
    summ = summarize(trades, cap)
    if not summ:
        return []
    order = ["PO DEMO", "PO REAL", "Виртуально", "REAL·сверка"]
    keys = sorted(summ, key=lambda k: (k.startswith("Двойник"), order.index(k.split(" · ")[-1]) if k.split(" · ")[-1] in order else 9))
    return ["Серии перекрытий:"] + [f"– {line(k, summ[k], limit, cap)}" for k in keys]


@router.get("")
async def get_stats(hours: int = Query(24, ge=1, le=24 * 14), channel_id: str | None = None, u: dict = Depends(get_current_user)):
    import engine
    import series_streak
    from db import db, get_settings, now, iso
    uid = u["user_id"]
    s = await get_settings(uid)
    q = {"user_id": uid, "series_leg": {"$exists": True}, "opened_at": {"$gte": iso(now() - timedelta(hours=hours))}}
    if channel_id:
        q["channel_id"] = TWIN_ID if channel_id == TWIN_ID else int(channel_id) if channel_id.lstrip("-").isdigit() else channel_id
    rows = await db.trades.find(q, {"_id": 0, "id": 1, "kind": 1, "strategy": 1, "account": 1, "status": 1, "result": 1, "profit": 1, "amount": 1,
                                    "opened_at": 1, "overlap": 1, "series_id": 1, "series_leg": 1, "channel_id": 1, "signal_id": 1,
                                    "po_trade_id": 1}).to_list(20000)
    cap, limit = engine.series_cap(s), series_streak.limit(s)
    stops = await db.series_streaks.find({"user_id": uid}, {"_id": 0}).to_list(50)
    return {"cap": cap, "limit": limit, "buckets": summarize(rows, cap), "lines": lines(rows, limit, cap), "streaks": stops}


@router.post("/reset-stop")
async def reset_stop(u: dict = Depends(get_current_user)):
    import series_streak
    return {"ok": True, "reset": await series_streak.reset(u["user_id"])}
