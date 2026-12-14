"""Сверка Telegram-каналов: история сообщений канала → сделки трейдера → проверка по свечам Pocket Option (REAL) →
сравнение с нашими входами + статистика канала."""
import asyncio
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from auth import get_current_user
from db import db, get_settings, iso, now, update_settings
from po_client import PocketManager

log = logging.getLogger("recon")
router = APIRouter(prefix="/api/recon")
_jobs: dict = {}
_real: dict = {}
HINT = re.compile(r"([A-Z]{3}\s*/?\s*[A-Z]{3})|вверх|вниз|выше|ниже|покуп|продаж|\bcall\b|\bput\b|\bbuy\b|\bsell\b|⬆|⬇|🔼|🔽", re.I)
MAX_LLM = 400


def _uid(u):
    return u["user_id"]


def _chan(s: dict, cid: int):
    return next((c for c in s["tg_channels"] if c["id"] == cid), None)


def candle_sync(ch) -> bool:
    """Вход по плану ровно на закрытии свечи — по умолчанию для каналов в сессионном режиме."""
    v = (ch or {}).get("candle_sync")
    return bool(v) if v is not None else (ch or {}).get("parse_mode") == "session"


async def real_feed(uid: str, force: bool = False):
    """Separate REAL connection used only for quotes/candles (never places bets); retries at most every 10 min unless forced."""
    pm = _real.get(uid)
    if pm and pm.connected:
        return pm
    s = await get_settings(uid)
    if not s.get("po_ssid_real") or (not force and pm and pm.error and time.time() - getattr(pm, "err_at", 0) < 600):
        return None
    pm = _real.setdefault(uid, PocketManager())
    pm.uid = uid
    try:
        await pm.connect(s["po_ssid_real"], "real")
        return pm
    except Exception:
        pm.err_at = time.time()
        return None


def real_feed_view(uid: str) -> dict:
    pm = _real.get(uid)
    return {"connected": bool(pm and pm.connected), "connecting": bool(pm and pm.connecting), "error": pm.error if pm else None}


async def candle_po(uid: str):
    """Свечи берём с REAL-счёта Pocket Option; если он недоступен — с подключённого счёта (помечаем источник)."""
    from hub import po_for
    main = po_for(uid)
    if main.connected and main.account == "real":
        return main, "real"
    pm = await real_feed(uid)
    if pm:
        return pm, "real"
    if main.connected:
        return main, main.account or "demo"
    raise RuntimeError("Pocket Option не подключён — свечи взять неоткуда (нужен SSID REAL или любой подключённый счёт)")


async def candles(po, asset: str, t0: int, t1: int) -> dict:
    """{start_ts: (open, close)} for 1-min candles covering [t0, t1]; cached in Mongo."""
    out = {}
    async for c in db.po_candles.find({"asset": asset, "ts": {"$gte": t0, "$lte": t1}}, {"_id": 0}):
        out[c["ts"]] = (c["o"], c["c"])
    need = [m for m in range(t0 - t0 % 60, t1 + 1, 60) if m not in out and m < time.time() - 60]
    hours = sorted({m - m % 3600 for m in need})
    for h in hours:
        for sym in (asset,) + ((asset + "_otc",) if not asset.endswith("_otc") else ()):
            try:
                rows = await asyncio.wait_for(po.client.get_candles_advanced(sym, 60, 3660, min(h + 3600, int(time.time()) - 60)), 20)
            except Exception as e:
                log.info("candles %s: %s", sym, e)
                rows = []
            docs = []
            for r in rows:
                ts = int(r.get("timestamp") or r.get("time") or 0)
                if ts and ts < time.time() - 60 and r.get("open") is not None:
                    out[ts] = (float(r["open"]), float(r["close"]))
                    docs.append({"asset": asset, "ts": ts, "o": float(r["open"]), "c": float(r["close"])})
            if docs:
                for d in docs:
                    await db.po_candles.update_one({"asset": asset, "ts": d["ts"]}, {"$set": d}, upsert=True)
                break
    return out


def candle_result(cs: dict, direction: str, start: int, expiry: int):
    o = cs.get(start)
    c = cs.get(start + max(60, expiry) - 60)
    if not (o and c):
        return None, None, None
    op, cl = o[0], c[1]
    res = "draw" if cl == op else "win" if (cl > op) == (direction == "call") else "loss"
    return res, op, cl


def _at(local_day: datetime, hhmm: str, msg_dt: datetime) -> datetime:
    hh, mm = map(int, hhmm.split(":"))
    t = local_day.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if (t - msg_dt).total_seconds() > 3600:
        t -= timedelta(days=1)
    elif (msg_dt - t).total_seconds() > 20 * 3600:
        t += timedelta(days=1)
    return t


def build_trades(msgs: list, tz, session: bool) -> list:
    """Chronological messages → trader trades {ts, asset, otc, direction, expiry, overlap, stage, reported}."""
    from session_parser import parse_report, parse_session
    trades, pair, pair_at, stage, reps = [], None, None, 0, []
    for m in msgs:
        dt = datetime.fromisoformat(m["date"]).astimezone(tz)
        text = m["text"]
        rp = parse_report(text)
        if rp:
            reps.append((dt.timestamp(), rp["result"], text[:60]))
        sp = parse_session(text) if session else None
        if sp and sp["type"] == "pair":
            pair, pair_at = (sp["asset"], sp["otc"]), dt
            continue
        if sp and sp["type"] == "stop":
            stage = 0
            continue
        if sp and sp["type"] == "open":
            t = _at(dt, sp["time"], dt) if sp.get("time") else dt.replace(second=0, microsecond=0)
            nxt = (sp.get("plan_win") or sp.get("plan_loss") or {}).get("time")
            if nxt and (dt - t).total_seconds() > 90:
                t = _at(dt, nxt, dt) - timedelta(minutes=1)
            ts = int(t.timestamp())
            if any(x["ts"] == ts for x in trades[-3:]):
                continue
            stage = stage + 1 if sp.get("overlap") else 0
            age = (dt - pair_at).total_seconds() if pair_at else 1e9
            if age > 24 * 3600:
                pair = None
            src = "announced" if pair and age < 6 * 3600 else "last" if pair else None
            trades.append({"ts": ts, "asset": pair[0] if pair else None, "otc": pair[1] if pair else False, "pair_src": src,
                           "direction": sp["direction"], "expiry": sp.get("expiry") or 60, "overlap": bool(sp.get("overlap")), "stage": stage,
                           "msg_id": m["msg_id"], "msg_at": dt.isoformat(), "late_s": int(dt.timestamp() - ts), "text": text[:160]})
            continue
        p = m.get("parsed") or {}
        if not session and p.get("is_signal") and p.get("asset") and p.get("direction") in ("call", "put"):
            t = _at(dt, p["entry_time"], dt) if p.get("entry_time") else (dt.replace(second=0, microsecond=0) + timedelta(minutes=1))
            a = str(p["asset"]).upper()
            trades.append({"ts": int(t.timestamp()), "ref_ts": int(t.timestamp()) if p.get("entry_time") else int(dt.timestamp()),
                           "asset": a, "otc": bool(p.get("otc")), "pair_src": "announced", "direction": p["direction"],
                           "expiry": int(p.get("expiry_seconds") or 60), "overlap": False, "stage": 0, "msg_id": m["msg_id"], "msg_at": dt.isoformat(),
                           "late_s": int(dt.timestamp() - t.timestamp()), "text": text[:160]})
    trades.sort(key=lambda x: x["ts"])
    for rt, res, txt in reps:
        c = [t for t in trades if t["ts"] + t["expiry"] - 5 <= rt <= t["ts"] + t["expiry"] + 55 and not t.get("reported")]
        if c:
            c[-1].update(reported=res, report_text=txt)
    return trades


async def _load(uid: str, cid: int, days: int) -> None:
    from hub import tg_for
    from signal_parser import parse_signal
    job = _jobs[(uid, cid)]
    try:
        tg = tg_for(uid)
        since = now() - timedelta(days=days)
        s = await get_settings(uid)
        ch = _chan(s, cid) or {}
        session = ch.get("parse_mode") == "session" or candle_sync(ch)
        job["stage"] = "читаю историю канала"

        async def fetch():
            n = 0
            async for m in tg.client.iter_messages(cid, limit=6000):
                if m.date < since:
                    break
                if m.raw_text:
                    await db.ch_history.update_one({"user_id": uid, "channel_id": cid, "msg_id": m.id},
                                                   {"$set": {"date": m.date.isoformat(), "text": m.raw_text}}, upsert=True)
                    n += 1
                    job["messages"] = n
        if tg.authorized:
            await tg.guarded(fetch)
        else:
            job["note"] = "Telegram не подключён — сверка по сообщениям, которые бот сохранил сам"
        if not session:
            job["stage"] = "распознаю сигналы"
            todo = await db.ch_history.find({"user_id": uid, "channel_id": cid, "date": {"$gte": since.isoformat()}, "parsed": {"$exists": False}},
                                            {"_id": 0, "msg_id": 1, "text": 1}).sort("date", -1).to_list(5000)
            todo = [m for m in todo if HINT.search(m["text"]) and len(m["text"]) < 600][:MAX_LLM]
            sem = asyncio.Semaphore(5)

            async def one(m):
                async with sem:
                    try:
                        p = await parse_signal(m["text"])
                    except Exception as e:
                        p = {"is_signal": False, "error": str(e)[:80]}
                    await db.ch_history.update_one({"user_id": uid, "channel_id": cid, "msg_id": m["msg_id"]}, {"$set": {"parsed": p}})
                    job["parsed"] = job.get("parsed", 0) + 1
            await asyncio.gather(*(one(m) for m in todo))
        job["stage"] = "сверяю со свечами Pocket Option"
        await rebuild(uid, cid, days)
        job.update(stage="готово", done=True, finished_at=iso())
    except Exception as e:
        log.exception("recon load")
        job.update(stage="ошибка", error=str(e)[:200], done=True)


async def rebuild(uid: str, cid: int, days: int) -> dict:
    s = await get_settings(uid)
    ch = _chan(s, cid) or {}
    trades, summ = await compute(uid, cid, (now() - timedelta(days=days)).isoformat(), s)
    summ["days"] = days
    await db.recon.update_one({"user_id": uid, "channel_id": cid}, {"$set": {"user_id": uid, "channel_id": cid, "title": ch.get("title"),
                                                                            "summary": summ, "trades": trades[-1500:]}}, upsert=True)
    return summ


async def compute(uid: str, cid: int, since: str, s: dict) -> tuple:
    tz = ZoneInfo(s["signal_tz"])
    ch = _chan(s, cid) or {}
    session = ch.get("parse_mode") == "session" or candle_sync(ch)
    msgs = await db.ch_history.find({"user_id": uid, "channel_id": cid, "date": {"$gte": since}}, {"_id": 0}).sort("date", 1).to_list(20000)
    notes = {}
    last_sig = await db.signals.find_one({"user_id": uid, "channel_id": cid, "received_at": {"$gte": since}}, {"_id": 0, "received_at": 1}, sort=[("received_at", -1)])
    if msgs and last_sig and msgs[-1]["date"] < (datetime.fromisoformat(last_sig["received_at"]) - timedelta(minutes=30)).isoformat():
        msgs = []
    if not msgs:
        live = await db.signals.find({"user_id": uid, "channel_id": cid, "received_at": {"$gte": since}}, {"_id": 0, "id": 1, "text": 1, "received_at": 1, "parsed": 1, "note": 1}).sort("received_at", 1).to_list(20000)
        msgs = [{"msg_id": x["id"], "date": x["received_at"], "text": x["text"], "parsed": x.get("parsed") if isinstance(x.get("parsed"), dict) else None, "note": x.get("note")} for x in live]
    notes = {m["msg_id"]: m.get("note") for m in msgs if m.get("note")}
    trades = build_trades(msgs, tz, session)
    src = None
    try:
        po, src = await candle_po(uid)
    except Exception as e:
        po, src = None, f"нет свечей: {e}"
    by_asset = {}
    for t in trades:
        if t["asset"]:
            by_asset.setdefault(t["asset"] + ("_otc" if t["otc"] else ""), []).append(t)
    for a, ts in by_asset.items():
        cs = await candles(po, a, min(x["ts"] for x in ts), max(x["ts"] + x["expiry"] for x in ts)) if po else {}
        for t in ts:
            t["po_asset"] = a
            t["candle"], t["open"], t["close"] = candle_result(cs, t["direction"], t["ts"], t["expiry"])
    ours = await db.trades.find({"user_id": uid, "channel_id": cid, "kind": "pocket", "opened_at": {"$gte": since}},
                                {"_id": 0, "id": 1, "opened_at": 1, "direction": 1, "asset": 1, "status": 1, "result": 1, "profit": 1, "account": 1, "error": 1, "signal_id": 1}).to_list(20000)
    for o in ours:
        o["_t"] = datetime.fromisoformat(o["opened_at"]).timestamp()
    sigs = await db.signals.find({"user_id": uid, "channel_id": cid, "received_at": {"$gte": since}}, {"_id": 0, "received_at": 1, "note": 1, "status": 1}).to_list(20000)
    for x in sigs:
        x["_t"] = datetime.fromisoformat(x["received_at"]).timestamp()
    used = set()
    for t in trades:
        ref = t.get("ref_ts", t["ts"])
        near = [o for o in ours if o["id"] not in used and -3 <= o["_t"] - ref <= 45]
        o = min(near, key=lambda o: abs(o["_t"] - ref), default=None)
        if o:
            used.add(o["id"])
            off = round(o["_t"] - ref, 1)
            t["our"] = {"at": o["opened_at"], "offset_s": off, "direction": o["direction"], "result": o.get("result"), "profit": o.get("profit"),
                        "status": o["status"], "account": o.get("account"), "error": (o.get("error") or "")[:80]}
            t["match"] = "against" if o["direction"] != t["direction"] else "ok" if abs(off) <= 3 else "late"
        else:
            why = notes.get(t.get("msg_id")) or next((x["note"] for x in sorted(sigs, key=lambda x: abs(x["_t"] - t["ts"])) if -30 <= x["_t"] - t["ts"] <= 120 and x.get("note")), None)
            t["match"], t["why"] = "missed", why or "нет сигнала в боте в эту минуту"
    for o in ours:
        if o["id"] not in used:
            m0 = int(o["_t"] + 3) // 60 * 60
            trades.append({"ts": m0, "asset": (o.get("asset") or "").replace("_otc", ""), "otc": str(o.get("asset", "")).endswith("_otc"), "po_asset": o.get("asset"),
                           "direction": o["direction"], "expiry": 60, "overlap": False, "stage": 0, "late_s": 0, "text": "", "trader": False, "match": "our_only",
                           "our": {"at": o["opened_at"], "offset_s": round(o["_t"] - m0, 1), "direction": o["direction"], "result": o.get("result"), "profit": o.get("profit"),
                                   "status": o["status"], "account": o.get("account"), "error": (o.get("error") or "")[:80]}})
    trades.sort(key=lambda x: x["ts"])
    summ = summarize([t for t in trades if t.get("trader", True)], tz)
    summ["our_only"] = sum(t.get("match") == "our_only" for t in trades)
    summ.update(candles_src=src, built_at=iso(), session=session, tz=s["signal_tz"])
    return trades, summ


async def day_report(uid: str, s: dict, start: str) -> str | None:
    """Evening Telegram summary: trader WR by PO candles, our entries and misses per channel for today."""
    if s.get("recon_report") is False:
        return None
    tz = ZoneInfo(s["signal_tz"])
    cids = set(await db.signals.distinct("channel_id", {"user_id": uid, "source": "telegram", "received_at": {"$gte": start}}))
    blocks = []
    for ch in s["tg_channels"]:
        if ch["id"] not in cids:
            continue
        trades, m = await compute(uid, ch["id"], start, s)
        if not m["trades"]:
            continue
        wr = lambda v: "—" if v is None else f"{v}%"  # noqa: E731
        lines = [f"📋 {ch.get('title')}: сделок трейдера {m['trades']}, WR по свечам {wr(m['trader_wr'])} (с 1-го раза {wr(m['first_wr'])}, серии {wr(m['series_wr'])})",
                 f"  Отчёты трейдера = свечи: {wr(m['report_agree'])} из {m['reports']}" if m["reports"] else "  Отчётов трейдера не было",
                 f"  Мы вошли {m['our_n']}/{m['trades']} ({wr(m['coverage'])}): точно {m['exact']}, поздно {m['late']}, против {m['against']}"
                 + (f", по плану сверх трейдера {m['our_only']}" if m.get("our_only") else ""),
                 f"  Наш WR {wr(m['our_wr'])}, P/L {'+' if m['our_pl'] >= 0 else ''}{m['our_pl']}" + (f", сдвиг входа {m['offset_avg']} с" if m["offset_avg"] is not None else ""),
                 f"  Пропущено {m['missed']}:" if m["missed"] else "  Пропусков нет ✅"]
        for t in [t for t in trades if t.get("match") == "missed"][:5]:
            hm = datetime.fromtimestamp(t["ts"], tz).strftime("%H:%M")
            res = {"win": "плюс", "loss": "минус", "draw": "ничья"}.get(t.get("candle"), "свеча ?")
            lines.append(f"   ✗ {hm} {t.get('po_asset') or 'пара ?'} {'вверх' if t['direction'] == 'call' else 'вниз'} ({res}) — {(t.get('why') or '')[:70]}")
        if m["candles_src"] != "real":
            lines.append(f"  ⚠️ свечи не с REAL-счёта ({str(m['candles_src'])[:40]})")
        blocks.append("\n".join(lines))
    return ("🧾 Сверка дня с Pocket Option\n\n" + "\n\n".join(blocks)) if blocks else None


def _wr(xs):
    d = [x for x in xs if x in ("win", "loss")]
    return round(sum(x == "win" for x in d) / len(d) * 100, 1) if d else None


def summarize(trades: list, tz) -> dict:
    cand = [t.get("candle") for t in trades]
    rep = [(t.get("reported"), t.get("candle")) for t in trades if t.get("reported") and t.get("candle") in ("win", "loss")]
    first = [t.get("candle") for t in trades if not t["overlap"]]
    series, cur = [], None
    for t in trades:
        if not t["overlap"]:
            if cur is not None:
                series.append(cur)
            cur = t.get("candle")
        elif cur == "loss" or cur is None:
            cur = t.get("candle")
    if cur is not None:
        series.append(cur)
    ours = [t["our"] for t in trades if t.get("our")]
    hours, pairs = {}, {}
    for t in trades:
        if t.get("candle") in ("win", "loss"):
            h = datetime.fromtimestamp(t["ts"], tz).hour
            hours.setdefault(h, []).append(t["candle"])
            pairs.setdefault(t.get("po_asset") or "—", []).append(t["candle"])
    offs = [o["offset_s"] for o in ours]
    return {"trades": len(trades), "checked": sum(c in ("win", "loss", "draw") for c in cand), "trader_wr": _wr(cand), "first_wr": _wr(first),
            "series_wr": _wr(series), "series": len(series), "overlaps": sum(t["overlap"] for t in trades),
            "reports": len(rep), "report_agree": round(sum(a == b for a, b in rep) / len(rep) * 100, 1) if rep else None,
            "our_n": len(ours), "coverage": round(len(ours) / len(trades) * 100, 1) if trades else None,
            "our_wr": _wr([o.get("result") for o in ours]), "our_pl": round(sum(o.get("profit") or 0 for o in ours), 2),
            "exact": sum(t.get("match") == "ok" for t in trades), "late": sum(t.get("match") == "late" for t in trades),
            "against": sum(t.get("match") == "against" for t in trades), "missed": sum(t.get("match") == "missed" for t in trades),
            "offset_avg": round(sum(offs) / len(offs), 1) if offs else None, "msg_late_avg": round(sum(t["late_s"] for t in trades) / len(trades), 1) if trades else None,
            "no_pair": sum(not t.get("asset") for t in trades),
            "hours": [{"h": h, "n": len(v), "wr": _wr(v)} for h, v in sorted(hours.items())],
            "pairs": sorted([{"pair": p, "n": len(v), "wr": _wr(v)} for p, v in pairs.items()], key=lambda x: -x["n"])[:12]}


class LoadIn(BaseModel):
    days: int = Field(7, ge=1, le=60)


@router.get("/channels")
async def channels(u: dict = Depends(get_current_user)):
    s = await get_settings(_uid(u))
    docs = {d["channel_id"]: d for d in await db.recon.find({"user_id": _uid(u)}, {"_id": 0, "channel_id": 1, "summary": 1}).to_list(200)}
    return [{"id": c["id"], "title": c.get("title"), "parse_mode": c.get("parse_mode", "auto"), "candle_sync": candle_sync(c),
             "summary": (docs.get(c["id"]) or {}).get("summary"), "job": _jobs.get((_uid(u), c["id"]))} for c in s["tg_channels"]]


def _day_start(s: dict) -> str:
    local = datetime.now(ZoneInfo(s["signal_tz"]))
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()


@router.get("/day-report")
async def day_report_preview(u: dict = Depends(get_current_user)):
    s = await get_settings(_uid(u))
    txt = await day_report(_uid(u), {**s, "recon_report": True}, _day_start(s))
    return {"text": txt, "enabled": s.get("recon_report") is not False, "hour": s["report_hour"], "daily_report": s.get("daily_report") is not False}


@router.post("/day-report/send")
async def day_report_send(u: dict = Depends(get_current_user)):
    from hub import tg_for
    from reports import send_tg
    uid = _uid(u)
    if not tg_for(uid).authorized:
        raise HTTPException(400, "Telegram не подключен — отправить отчёт некуда")
    s = await get_settings(uid)
    txt = await day_report(uid, {**s, "recon_report": True}, _day_start(s))
    if not txt:
        raise HTTPException(400, "Сегодня сделок трейдеров для сверки нет")
    await send_tg(uid, txt)
    return {"sent": True}


@router.post("/{cid}/load")
async def load(cid: int, body: LoadIn, u: dict = Depends(get_current_user)):
    uid = _uid(u)
    if not _chan(await get_settings(uid), cid):
        raise HTTPException(404, "Канал не найден")
    j = _jobs.get((uid, cid))
    if j and not j.get("done"):
        return j
    _jobs[(uid, cid)] = {"stage": "старт", "messages": 0, "days": body.days, "started_at": iso(), "done": False}
    asyncio.create_task(_load(uid, cid, body.days))
    return _jobs[(uid, cid)]


@router.post("/{cid}/rebuild")
async def rebuild_ep(cid: int, body: LoadIn, u: dict = Depends(get_current_user)):
    if not _chan(await get_settings(_uid(u)), cid):
        raise HTTPException(404, "Канал не найден")
    return await rebuild(_uid(u), cid, body.days)


@router.get("/{cid}")
async def detail(cid: int, u: dict = Depends(get_current_user)):
    if not _chan(await get_settings(_uid(u)), cid):
        raise HTTPException(404, "Канал не найден")
    d = await db.recon.find_one({"user_id": _uid(u), "channel_id": cid}, {"_id": 0}) or {}
    return {"summary": d.get("summary"), "trades": list(reversed(d.get("trades") or []))[:400], "job": _jobs.get((_uid(u), cid))}


class SyncIn(BaseModel):
    on: bool


@router.put("/{cid}/candle-sync")
async def set_sync(cid: int, body: SyncIn, u: dict = Depends(get_current_user)):
    s = await get_settings(_uid(u))
    chans = s["tg_channels"]
    c = next((c for c in chans if c["id"] == cid), None)
    if not c:
        raise HTTPException(404, "Канал не найден")
    c["candle_sync"] = body.on
    await update_settings(_uid(u), {"tg_channels": chans})
    return {"candle_sync": body.on}
