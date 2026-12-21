import time
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, Query, HTTPException
from db import db, get_settings, now, iso
from auth import get_current_user

router = APIRouter(prefix="/api")
IDLE_MIN = 90


def _cid(raw: str):
    if str(raw).startswith(("yt:", "own:", "proj:")):
        return raw
    try:
        return int(raw)
    except ValueError:
        raise HTTPException(400, "Неверный идентификатор канала")


async def _trades_by_signal(uid: str, ids: list) -> dict:
    out = {}
    async for t in db.trades.find({"user_id": uid, "signal_id": {"$in": ids}, "$or": [{"kind": "pocket"}, {"strategy": "fixed"}]},
                                  {"_id": 0, "signal_id": 1, "kind": 1, "result": 1, "profit": 1, "status": 1, "amount": 1, "overlap": 1, "shadow": 1}):
        if t.get("shadow"):
            continue
        out.setdefault(t["signal_id"], {})[t["kind"]] = t
    return out


def _kind(sig: dict) -> str:
    p = sig.get("parsed") or {}
    if p.get("report"):
        return "report"
    if p.get("is_signal"):
        return "trade"
    return ((p.get("session") or {}).get("type")) or "other"


@router.get("/sessions")
async def sessions(limit: int = Query(15, ge=1, le=100), channel_id: Optional[str] = None, u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    q = {"user_id": uid, **({"channel_key": channel_id} if channel_id else {})}
    logs = await db.session_log.find(q, {"_id": 0}).sort("started_at", -1).limit(limit).to_list(limit)
    sigs = await db.signals.find({"user_id": uid, "session_id": {"$in": [x["id"] for x in logs]}},
                                 {"_id": 0, "id": 1, "session_id": 1, "received_at": 1, "text": 1, "parsed": 1, "status": 1,
                                  "note": 1, "origin": 1, "trader_result": 1}).sort("received_at", 1).to_list(5000)
    trades = await _trades_by_signal(uid, [x["id"] for x in sigs])
    out = []
    for lg in logs:
        evs = []
        for sg in (x for x in sigs if x["session_id"] == lg["id"]):
            p, tr = sg.get("parsed") or {}, trades.get(sg["id"], {})
            v, po = tr.get("virtual") or {}, tr.get("pocket") or {}
            evs.append({"id": sg["id"], "time": sg["received_at"], "kind": _kind(sg), "text": sg["text"][:140], "status": sg["status"],
                        "note": sg.get("note"), "origin": sg.get("origin") or "text", "direction": p.get("direction"),
                        "overlap": (p.get("overlap") or {}).get("depth", 0), "result": v.get("result"), "profit": v.get("profit"),
                        "trade_status": v.get("status") or ("error" if sg["status"] == "error" else None),
                        "pocket_result": po.get("result"), "pocket_profit": po.get("profit"), "trader_result": sg.get("trader_result"),
                        "has_trade": bool(v or po) and (v or po).get("status") not in ("error", "skipped"),
                        "trade_overlap": bool((po or v).get("overlap")) if (v or po) else False})
        # Counted from the trades actually opened (message rows that only confirm/plan an entry are not trades)
        tds = [e for e in evs if e["has_trade"]]
        last = evs[-1]["time"] if evs else lg["started_at"]
        ended, reason = lg.get("ended_at"), lg.get("end_reason")
        if not ended and datetime.fromisoformat(last) < now() - timedelta(minutes=IDLE_MIN):
            ended, reason = last, "тишина в канале"
        pv = round(sum(e["profit"] or 0 for e in tds), 2)
        out.append({**lg, "ended_at": ended, "end_reason": reason, "active": not ended, "events": evs,
                    "summary": {"trades": len(tds), "wins": sum(e["result"] == "win" for e in tds), "losses": sum(e["result"] == "loss" for e in tds),
                                "overlaps": sum(1 for e in tds if e["overlap"] or e["trade_overlap"]), "series": sum(1 for e in tds if not (e["overlap"] or e["trade_overlap"])),
                                "profit": pv, "pocket_profit": round(sum(e["pocket_profit"] or 0 for e in tds), 2),
                                "result": "плюс" if pv > 0 else "минус" if pv < 0 else "ноль"}})
    return out


@router.get("/compare")
async def compare(days: int = Query(30, ge=1, le=365), u: dict = Depends(get_current_user)):
    return await compare_data(u["user_id"], iso(now() - timedelta(days=days)))


async def compare_data(uid: str, since: str, channel_id=None) -> dict:
    q = {"user_id": uid, "trader_result": {"$exists": True}, "received_at": {"$gte": since}}
    if channel_id is not None:
        q["channel_id"] = channel_id
    sigs = await db.signals.find(q,
                                 {"_id": 0, "id": 1, "channel": 1, "channel_id": 1, "received_at": 1, "parsed": 1, "trader_result": 1}
                                 ).sort("received_at", -1).to_list(3000)
    trades = await _trades_by_signal(uid, [x["id"] for x in sigs])
    by, rows = {}, []
    for sg in sigs:
        tr, p = sg["trader_result"], sg.get("parsed") or {}
        bot = ((trades.get(sg["id"]) or {}).get("virtual") or {}).get("result")
        depth = (p.get("overlap") or {}).get("depth", 0)
        match = None if bot not in ("win", "loss") else bot == tr["result"] and (tr.get("stage") is None or tr["stage"] == depth)
        rows.append({"time": sg["received_at"], "channel": sg["channel"], "channel_id": sg["channel_id"], "asset": p.get("asset"),
                     "direction": p.get("direction"), "depth": depth, "trader": tr["result"], "stage": tr.get("stage"),
                     "trader_text": tr.get("text"), "bot": bot,
                     "pocket": ((trades.get(sg["id"]) or {}).get("pocket") or {}).get("result"), "match": match})
        c = by.setdefault(sg["channel_id"], {"channel_id": sg["channel_id"], "title": sg["channel"], "reports": 0, "matched": 0,
                                             "mismatched": 0, "pending": 0, "trader_wins": 0, "bot_wins": 0})
        c["reports"] += 1
        c["trader_wins"] += tr["result"] == "win"
        c["bot_wins"] += bot == "win"
        c["matched" if match else "pending" if match is None else "mismatched"] += 1
    chans = []
    for c in by.values():
        decided = c["matched"] + c["mismatched"]
        chans.append({**c, "match_rate": round(c["matched"] / decided * 100, 1) if decided else None,
                      "trader_wr": round(c["trader_wins"] / c["reports"] * 100, 1),
                      "bot_wr": round(c["bot_wins"] / decided * 100, 1) if decided else None})
    return {"channels": chans, "mismatches": [r for r in rows if r["match"] is False][:30], "recent": rows[:30]}


_act: dict = {}


async def activity(cid, tz: str) -> dict:
    hit = _act.get((cid, tz))
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    rows = await db.signals.find({"channel_id": cid, "received_at": {"$gte": iso(now() - timedelta(days=14))},
                                  "$or": [{"parsed.is_signal": True}, {"parsed.session.type": "pair"}]},
                                 {"_id": 0, "received_at": 1, "user_id": 1}).to_list(20000)
    z = ZoneInfo(tz)
    hist, hdays, days, seen = [0] * 24, [set() for _ in range(24)], set(), set()
    for r in rows:
        d = datetime.fromisoformat(r["received_at"]).astimezone(z)
        k = d.strftime("%Y%m%d%H%M")
        if k in seen:
            continue
        seen.add(k)
        hist[d.hour] += 1
        hdays[d.hour].add(d.date())
        days.add(d.date())
    need = 2 if len(days) >= 3 else 1
    res = {"hist": hist, "active_hours": [h for h in range(24) if len(hdays[h]) >= need], "days": len(days), "signals": len(seen)}
    _act[(cid, tz)] = (time.time(), res)
    return res


async def session_live(uid: str, ch: dict) -> bool:
    sess = await db.channel_sessions.find_one({"user_id": uid, "channel_key": str(ch.get("merge_with") or ch["id"])}, {"_id": 0, "asset": 1, "updated_at": 1})
    return bool(sess and sess.get("asset") and sess.get("updated_at") and datetime.fromisoformat(sess["updated_at"]) > now() - timedelta(minutes=30))


async def schedule_recommendations(uid: str, tz: str) -> dict:
    since = iso(now() - timedelta(days=30))
    rows = await db.trades.find({"user_id": uid, "status": "closed", "opened_at": {"$gte": since},
                                 "kind": {"$in": ["virtual", "pocket", "special"]}, "result": {"$in": ["win", "loss"]}},
                                {"_id": 0, "opened_at": 1, "result": 1}).to_list(30000)
    z = ZoneInfo(tz)
    slots, weekdays = {}, {}
    for row in rows:
        local = datetime.fromisoformat(row["opened_at"]).astimezone(z)
        slot = slots.setdefault((local.weekday(), local.hour), {"n": 0, "wins": 0})
        slot["n"] += 1
        slot["wins"] += row["result"] == "win"
        day = weekdays.setdefault(local.weekday(), {"n": 0, "wins": 0})
        day["n"] += 1
        day["wins"] += row["result"] == "win"
    def wr(item: dict) -> float:
        return item["wins"] / item["n"] * 100 if item["n"] else 0
    ranked_slots = sorted(((wr(v), v["n"], wd, hour, v) for (wd, hour), v in slots.items() if v["n"] >= 3),
                          key=lambda x: (x[0], x[1]), reverse=True)
    if len(ranked_slots) < 5:
        ranked_slots = sorted(((wr(v), v["n"], wd, hour, v) for (wd, hour), v in slots.items()),
                              key=lambda x: (x[0], x[1]), reverse=True)
    ranges = [{"start": f"{hour:02d}:00", "end": f"{(hour + 1) % 24:02d}:00", "weekday": wd,
               "wr": round(score, 1), "trades": count} for score, count, wd, hour, _ in ranked_slots[:5]]
    ranked_days = sorted(((wr(v), v["n"], wd, v) for wd, v in weekdays.items() if v["n"] >= 3),
                         key=lambda x: (x[0], x[1]), reverse=True)
    if not ranked_days:
        ranked_days = sorted(((wr(v), v["n"], wd, v) for wd, v in weekdays.items()),
                             key=lambda x: (x[0], x[1]), reverse=True)
    return {"recommended_ranges": ranges, "recommended_days": [wd for _, _, wd, _ in ranked_days],
            "recommended_count": 5, "sample": len(rows)}


def _range_contains(local: datetime, item: dict) -> bool:
    try:
        start_h, start_m = [int(x) for x in str(item["start"]).split(":")]
        end_h, end_m = [int(x) for x in str(item["end"]).split(":")]
    except (KeyError, TypeError, ValueError):
        return False
    start, end = start_h * 60 + start_m, end_h * 60 + end_m
    current = local.hour * 60 + local.minute
    if start == end:
        return True
    return start <= current < end if start < end else current >= start or current < end


def in_trade_windows(s: dict) -> bool:
    local = datetime.now(ZoneInfo(s["signal_tz"]))
    return any(_range_contains(local, w) for w in s.get("trade_windows") or [])


async def schedule_block(uid: str, ch: dict, s: dict):
    mode = ch.get("schedule") or "always"
    if mode == "always":
        return None
    local = datetime.now(ZoneInfo(s["signal_tz"]))
    if mode == "custom":
        days = {int(x) for x in (ch.get("days") or [])}
        ranges = ch.get("time_ranges") or []
        if days and local.weekday() not in days:
            previous_day = (local.weekday() - 1) % 7
            overnight_previous = any(str(r.get("start", "")) > str(r.get("end", "")) and _range_contains(local, r) and previous_day in days for r in ranges)
            if not overnight_previous:
                return "вне выбранных дней торговли канала"
        if ranges:
            return None if any(_range_contains(local, r) for r in ranges) else "вне выбранных интервалов торговли канала"
        return None if local.hour in (ch.get("hours") or []) else "вне выбранных часов торговли канала"
    act = await activity(ch["id"], s["signal_tz"])
    if act["signals"] < 5 or local.hour in act["active_hours"] or await session_live(uid, ch):
        return None
    return "канал сейчас вне своего обычного времени торговли"


@router.get("/channels/activity")
async def channel_activity(channel_id: str, u: dict = Depends(get_current_user)):
    s = await get_settings(u["user_id"])
    cid = _cid(channel_id)
    ch = next((c for c in s["tg_channels"] + s.get("yt_channels", []) + s.get("own_channels", []) if c["id"] == cid), None) or {"id": cid}
    act = await activity(cid, s["signal_tz"])
    rec = await schedule_recommendations(u["user_id"], s["signal_tz"])
    block = await schedule_block(u["user_id"], ch, s)
    return {**act, **rec, "schedule": ch.get("schedule") or "always", "hours": ch.get("hours") or [],
            "days": ch.get("days") or [], "time_ranges": ch.get("time_ranges") or [], "tz": s["signal_tz"],
            "session_live": await session_live(u["user_id"], ch), "trading_now": block is None, "reason": block}


def _local(iso_s: str, z) -> datetime:
    return datetime.fromisoformat(iso_s).astimezone(z)


def _agg(rows: list) -> dict:
    w = sum(r["result"] == "win" for r in rows)
    lo = sum(r["result"] == "loss" for r in rows)
    return {"trades": len(rows), "wins": w, "losses": lo, "wr": round(w / (w + lo) * 100, 1) if w + lo else None,
            "profit": round(sum(r.get("profit") or 0 for r in rows), 2)}


def _series(rows: list) -> dict:
    series, cur = [], None
    for r in rows:
        if not r.get("overlap") or cur is None:
            cur = []
            series.append(cur)
        cur.append(r["result"])
    stages, lost = {}, 0
    for sr in series:
        k = next((i for i, x in enumerate(sr) if x == "win"), None)
        if k is None:
            lost += 1
        else:
            stages[k] = stages.get(k, 0) + 1
    streaks, run, mx = {}, 0, 0
    for r in [x for x in rows if not x.get("overlap")] + [{"result": "end"}]:
        if r["result"] == "loss":
            run += 1
            continue
        if run:
            streaks[run] = streaks.get(run, 0) + 1
            mx = max(mx, run)
        run = 0
    return {"total": len(series), "won_first": stages.get(0, 0), "won_overlap": {str(k): v for k, v in sorted(stages.items()) if k},
            "lost": lost, "max_loss_streak": mx, "loss_streaks": [{"len": k, "count": v} for k, v in sorted(streaks.items())]}


@router.get("/stats/overview")
async def stats_channels(days: int = Query(30, ge=1, le=365), u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    s = await get_settings(uid)
    since = iso(now() - timedelta(days=days))
    rows = await db.trades.find({"user_id": uid, "kind": "virtual", "strategy": "fixed", "status": "closed", "opened_at": {"$gte": since}, "overlap": {"$ne": True}},
                                {"_id": 0, "channel_id": 1, "result": 1, "profit": 1}).to_list(100000)
    acc = {c["channel_id"]: c for c in (await compare_data(uid, since))["channels"]}
    out = []
    chans = s["tg_channels"] + s.get("yt_channels", []) + s.get("own_channels", [])
    known = {c["id"] for c in chans}
    for d in await db.own_signals.find({"user_id": uid}, {"_id": 0, "id": 1, "name": 1}).to_list(500):
        if f"own:{d['id']}" not in known:
            chans.append({"id": f"own:{d['id']}", "title": f"Свой: {d.get('name') or d['id'][:6]}"})
    for c in chans:
        a = acc.get(c["id"]) or {}
        cid = str(c["id"])
        out.append({"id": c["id"], "title": c.get("title"), "kind": "youtube" if cid.startswith("yt:") else "own" if cid.startswith("own:") else "telegram",
                    **_agg([r for r in rows if r.get("channel_id") == c["id"]]), "reports": a.get("reports", 0), "match_rate": a.get("match_rate")})
    projects = await db.projects.find({"user_id": uid}, {"_id": 0, "id": 1, "name": 1}).to_list(500)
    if projects:
        sp = await db.trades.find({"user_id": uid, "kind": "special", "status": "closed", "opened_at": {"$gte": since}},
                                  {"_id": 0, "project_id": 1, "result": 1, "profit": 1}).to_list(100000)
        for p in projects:
            out.append({"id": f"proj:{p['id']}", "title": p.get("name"), "kind": "special",
                        **_agg([r for r in sp if r.get("project_id") == p["id"]]), "reports": 0, "match_rate": None})
    return sorted(out, key=lambda x: -x["trades"])


@router.get("/stats/detail")
async def stats_channel(channel_id: str, days: int = Query(30, ge=1, le=365), u: dict = Depends(get_current_user)):
    uid, cid = u["user_id"], _cid(channel_id)
    s = await get_settings(uid)
    z = ZoneInfo(s["signal_tz"])
    since = iso(now() - timedelta(days=days))
    special = str(cid).startswith("proj:")
    q = ({"kind": "special", "project_id": cid[5:]} if special else {"channel_id": cid, "kind": "virtual", "strategy": "fixed"})
    rows = await db.trades.find({"user_id": uid, **q, "status": "closed", "opened_at": {"$gte": since}},
                                {"_id": 0, "result": 1, "profit": 1, "opened_at": 1, "asset": 1, "overlap": 1, "direction": 1, "candle_check": 1}).sort("opened_at", 1).to_list(50000)
    base = [r for r in rows if not r.get("overlap")]
    hist, run = [], 0.0
    for r in rows[-600:]:
        run += r.get("profit") or 0
        c = r.get("candle_check") or {}
        hist.append({"t": r["opened_at"], "cum": round(run, 2), "asset": r["asset"], "dir": r.get("direction"), "result": r["result"],
                     "mark": "none" if not c else "nodata" if c.get("res") is None else "ok" if c.get("agree") else "bad", "candle": c.get("res"), "exact": c.get("exact")})
    chk = [r["candle_check"] for r in rows if (r.get("candle_check") or {}).get("res")]
    checks = {"checked": len(chk), "agree": sum(bool(c.get("agree")) for c in chk), "total": len(rows),
              "candle_wr": round(sum(c["res"] == "win" for c in chk) / len(chk) * 100, 1) if chk else None}
    days_map, cum = {}, 0.0
    for r in rows:
        days_map.setdefault(_local(r["opened_at"], z).date().isoformat(), []).append(r)
    daily = []
    for d, rs in sorted(days_map.items()):
        a = _agg(rs)
        cum += a["profit"]
        cc = [r["candle_check"] for r in rs if (r.get("candle_check") or {}).get("res")]
        daily.append({"date": d, **a, "cum": round(cum, 2), "ok": sum(bool(c.get("agree")) for c in cc), "bad": sum(not c.get("agree") for c in cc)})
    hours = [{"hour": h, **_agg([r for r in base if _local(r["opened_at"], z).hour == h])} for h in range(24)]
    pairs = {}
    for r in base:
        pairs.setdefault(r["asset"].replace("_otc", " OTC"), []).append(r)
    pairs = sorted(({"asset": k, **_agg(v)} for k, v in pairs.items()), key=lambda x: -x["trades"])[:12]
    acc = {"channels": [], "mismatches": []} if special else await compare_data(uid, since, cid)
    return {"channel_id": cid, "tz": s["signal_tz"], "summary": _agg(base), "with_overlaps": _agg(rows), "daily": daily, "hours": hours,
            "pairs": pairs, "series": _series(rows), "history": hist, "checks": checks, "accuracy": (acc["channels"] or [None])[0], "mismatches": acc["mismatches"][:10]}
