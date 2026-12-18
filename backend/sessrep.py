"""Read-only session comparisons delivered to Telegram Saved Messages."""
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException

from auth import get_current_user
from db import db, get_settings, iso, now
from recon import _chan, _uid, candle_po, candles, candle_result
from session_table import sessions, reconstruct, compare, render, stamp
from html import escape
import re

log = logging.getLogger("sessrep")
router = APIRouter(prefix="/api/recon/session")
GAP = 40 * 60



def is_session_ch(ch):
    return ch.get("enabled") is not False


async def history(uid, cid):
    since = iso(now() - timedelta(hours=24))
    docs = await db.signals.find({"user_id": uid, "channel_id": cid, "received_at": {"$gte": since}},
        {"_id": 0, "id": 1, "received_at": 1, "text": 1, "tg_message_ids": 1, "parsed": 1, "note": 1, "status": 1}
        ).sort("received_at", -1).to_list(20000)
    return sessions(list(reversed(docs)), now().timestamp(), GAP)


async def build(uid, cid, batch, s, automatic=False):
    tz = ZoneInfo(s["signal_tz"])
    start, end = [stamp(m["received_at"]) for m in (batch[0], batch[-1])]
    title = (_chan(s, cid) or {}).get("title") or str(cid)
    trades = reconstruct(batch, tz)
    depths = {}
    for m in batch:
        ov = (m.get("parsed") or {}).get("overlap")
        if isinstance(ov, dict):
            depths[m["id"]] = ov.get("depth")
    query = {"user_id": uid, "channel_id": cid, "kind": "pocket",
             "$or": [{"signal_id": {"$in": [m["id"] for m in batch]}},
                     {"signal_id": None, "opened_at": {"$gte": batch[0]["received_at"], "$lte": iso(datetime.fromtimestamp(end + 120, timezone.utc))}}]}
    orders = await db.trades.find(query, {"_id": 0, **{k: 1 for k in (
        "signal_id", "opened_at", "asset", "overlap", "direction", "account", "status",
        "amount", "broker_entry", "broker_exit", "closed_at", "profit", "result", "expiry", "po_trade_id", "error")}}).sort("opened_at", 1).to_list(20000)
    if automatic and (
        (now().timestamp() < end + 5*3600 and any(o.get("status") in ("open", "reconciling") for o in orders)) or
        (now().timestamp() < end + 300 and any(m.get("status") in ("executing", "waiting") for m in batch)) or
        any(t["ts"] + t["expiry"] > now().timestamp() for t in trades)):
        return None
    symbols = {}
    for t in trades:
        if not t["estimated"] and t["asset"] != "?" and t["expiry"] % 60 == 0:
            symbols.setdefault(t["asset"], []).append(t)
    if symbols:
        try:
            po, _ = await candle_po(uid)
            for asset, group in symbols.items():
                cs = await candles(po, asset, int(min(t["ts"] for t in group)), int(max(t["ts"]+t["expiry"] for t in group)))
                for t in group:
                    t["candle"], _, _ = candle_result(cs, t["direction"], int(t["ts"]), t["expiry"])
        except Exception as exc:
            log.info("session candles unavailable: %s", type(exc).__name__)
    from session_context import analyse, explain
    plans = analyse(batch, trades, tz)
    rows = compare(trades, orders, depths)
    parts = render(title, rows, tz, start, end)
    if parts:
        notes = explain(plans, trades, tz)
        for i in range(0, len(notes), 6):
            parts.insert(-1, "Условия следующей свечи · номера сообщений\n" + "\n".join(notes[i:i+6]))
    if automatic and parts and (_chan(s, cid) or {}).get("learn") is not False:
        try:
            from session_learning import update
            parts[-1] += "\n" + await update(db, uid, cid, batch, trades, rows)
        except Exception as exc:
            log.warning("session learning %s: %s", cid, type(exc).__name__)
            parts[-1] += "\nПамять канала не обновлена"
    return parts


async def send(uid, parts, record=None):
    from hub import tg_for
    tg = tg_for(uid)
    if not tg.authorized:
        raise RuntimeError("Telegram не подключён")
    for index, part in enumerate(parts):
        if record and index < record.get("delivered", 0):
            continue
        html = re.sub(r"```\n(.*?)\n```", r"<pre>\1</pre>", escape(part), flags=re.S)
        await tg.client.send_message("me", html, parse_mode="html", link_preview=False)
        if record:
            await db.session_reports.update_one({"_id": record["_id"]}, {"$set": {"delivered": index+1}})


async def deliver(uid, cid, batch, s, enabled_at):
    start, end = [int(stamp(m["received_at"])) for m in (batch[0], batch[-1])]
    key = {"user_id": uid, "channel_id": cid, "start": start}
    from session_parser import END
    delay = 180 if END.search(batch[-1].get("text") or "") else GAP
    if end + delay < enabled_at:
        return
    old = await db.session_reports.find_one({"user_id": uid, "channel_id": cid, "$or": [{"start": start}, {"end": end}]})
    if old and (old.get("sent_at") or old.get("empty")):
        return
    ident = old["_id"] if old else f"{uid}:{cid}:{batch[0]['id']}"
    if not old:
        parts = await build(uid, cid, batch, s, automatic=True)
        if parts is None:
            return
        await db.session_reports.update_one({"_id": ident}, {"$setOnInsert": {
            **key, "end": end, "parts": parts, "empty": not parts}}, upsert=True)
        if not parts:
            return
    record = await db.session_reports.find_one_and_update(
        {"_id": ident, "sent_at": {"$exists": False}, "$or": [
            {"lease": {"$exists": False}}, {"lease": {"$lt": iso()}}]},
        {"$set": {"lease": iso(now()+timedelta(minutes=10))}})
    if not record:
        return
    try:
        await send(uid, record["parts"], record)
        await db.session_reports.update_one({"_id": ident}, {"$set": {"sent_at": iso()}, "$unset": {"parts": "", "lease": ""}})
    except Exception:
        await db.session_reports.update_one({"_id": ident}, {"$unset": {"lease": ""}})
        raise


async def tick():
    from hub import tg_for
    async for doc in db.settings.find({"session_report": {"$ne": False}, "tg_session": {"$nin": ["", None]}, "focus": {"$exists": False}}, {"_id": 1}):
        uid = doc["_id"]
        if not tg_for(uid).authorized:
            continue
        s = await get_settings(uid)
        marker = {"_id": f"session-table-start:{uid}"}
        first = await db.session_reports.find_one_and_update(marker, {"$setOnInsert": {"enabled_at": now().timestamp()}}, upsert=True, return_document=True)
        for ch in s["tg_channels"]:
            if not is_session_ch(ch):
                continue
            try:
                for batch, done in await history(uid, ch["id"]):
                    if done:
                        await deliver(uid, ch["id"], batch, s, first["enabled_at"])
            except Exception as exc:
                log.warning("session report %s: %s", ch["id"], type(exc).__name__)


@router.get("/{cid}")
async def preview(cid: int, u: dict = Depends(get_current_user)):
    uid = _uid(u)
    s = await get_settings(uid)
    if not _chan(s, cid):
        raise HTTPException(404, "Канал не найден")
    groups = await history(uid, cid)
    parts = await build(uid, cid, groups[-1][0], s) if groups else []
    return {"parts": parts, "enabled": s.get("session_report") is not False,
            "channels": [{"id": c["id"], "title": c.get("title")} for c in s["tg_channels"] if is_session_ch(c)]}


@router.post("/{cid}/send")
async def send_now(cid: int, u: dict = Depends(get_current_user)):
    from hub import tg_for
    uid = _uid(u)
    if not tg_for(uid).authorized:
        raise HTTPException(400, "Telegram не подключен — отправить разбор некуда")
    s = await get_settings(uid)
    if not _chan(s, cid):
        raise HTTPException(404, "Канал не найден")
    groups = await history(uid, cid)
    parts = await build(uid, cid, groups[-1][0], s) if groups else []
    if not parts:
        raise HTTPException(400, "За последние 24 часа сессии с сделками не найдено")
    await send(uid, parts)
    return {"sent": len(parts)}
