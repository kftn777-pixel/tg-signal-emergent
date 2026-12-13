"""Policy and persistent deduplication for the existing real-time market scanner."""
import asyncio
import logging
import time
import uuid
from datetime import datetime, timedelta
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from db import db, get_settings, iso, now

log = logging.getLogger("ownscan")

_inflight: set = set()


def history_allowed(d, combo):
    if not d.get("wr_filter", True):
        return True
    h = ((d.get("history") or {}).get("combos") or {}).get(combo, {})
    return h.get("n", 0) >= 5 and h.get("wr") is not None and h["wr"] > float(d.get("min_wr", 55))


async def publish_once(uid, d, asset, tf, candles, status):
    from ownsig import fire
    if not candles:
        return False
    candle_time = candles[-1].get("time")
    if candle_time is None:
        return False
    key = f"{uid}:{d['id']}:{asset}:{tf}:{int(candle_time)}"
    try:
        await db.own_fires.insert_one({"_id": key, "user_id": uid, "signal_id": d["id"], "at": iso(), "status": "claimed"})
    except DuplicateKeyError:
        return False
    try:
        await fire(uid, d, asset, tf, candles, status)
        await db.own_fires.update_one({"_id": key}, {"$set": {"status": "sent"}})
    except Exception:
        await db.own_fires.update_one({"_id": key}, {"$set": {"status": "uncertain"}})
        raise
    return True


async def _refresh_history(uid, d):
    """Re-run the history check so the winners list matches recent results."""
    import ownsig
    if d.get("hist_refresh_enabled", True) is False:
        return
    period = int(d.get("hist_refresh_sec", 3600) or 0)
    if period <= 0:
        return
    hist = d.get("history") or {}
    if hist.get("running") or (uid, d["id"]) in ownsig._hist_busy:
        return
    at = hist.get("at")
    if at:
        try:
            age = (now() - datetime.fromisoformat(at)).total_seconds()
        except ValueError:
            age = period
        if age < period:
            return
    log.info("own scan: refreshing winners list for %s/%s", uid[:12], d["id"])
    await db.own_signals.update_one({"user_id": uid, "id": d["id"]}, {"$set": {"history.running": True}})
    asyncio.create_task(ownsig.run_history(uid, d["id"]))


async def _ensure_history(uid, d, po_connected):
    """Trigger history computation if it's missing and PO is connected.
    Returns True if history is available (has combos)."""
    import ownsig
    history = d.get("history") or {}
    if history.get("combos"):
        return True
    if history.get("running"):
        # Stale flag after a server restart: run_history only sets it while in-process.
        if (uid, d["id"]) not in ownsig._hist_busy:
            log.info("own scan: clearing stale history flag for %s/%s", uid[:12], d["id"])
            await db.own_signals.update_one({"user_id": uid, "id": d["id"]}, {"$set": {"history.running": False}})
            if po_connected:
                asyncio.create_task(ownsig.run_history(uid, d["id"]))
        return False
    if not po_connected:
        return False
    # History was never computed or failed silently — trigger it now.
    log.info("own scan: auto-triggering history for %s/%s", uid[:12], d["id"])
    asyncio.create_task(ownsig.run_history(uid, d["id"]))
    return False


async def scan_user(uid, sigs):
    import ownsig
    import candle_rules as cr
    import focus
    from hub import po_for
    if uid in _inflight:
        return
    _inflight.add(uid)
    try:
        return await _scan_user(uid, sigs, ownsig, cr, focus, po_for)
    finally:
        _inflight.discard(uid)


async def _scan_user(uid, sigs, ownsig, cr, focus, po_for):
    token = str(uuid.uuid4())
    stamp = iso()
    try:
        claim = await db.own_scan_locks.find_one_and_update(
            {"_id": uid, "$or": [{"until": {"$lte": stamp}}, {"until": {"$exists": False}}]},
            {"$set": {"until": iso(now() + timedelta(minutes=6)), "token": token}}, upsert=True,
            return_document=ReturnDocument.AFTER, projection={"_id": 0})
    except DuplicateKeyError:
        return
    if not claim:
        return
    try:
        due = []
        for d in sigs:
            if d.get("active") and (d.get("next_check_at") or "") <= stamp and not await focus.blocks(uid, ownsig._cid(d["id"])):
                due.append(d)
        if not due:
            return
        po = po_for(uid)
        for d in due:
            await db.own_signals.update_one({"user_id": uid, "id": d["id"]}, {"$set": {
                "last_checked_at": stamp, "next_check_at": iso(now() + timedelta(seconds=d.get("check_interval_sec", 60))),
                "scan": {"state": "checking", "at": stamp}}})
        if not po.connected:
            for d in due:
                await _status(uid, d, "waiting_connection", "Pocket Option не подключён — нет свечей")
            return
        assets = await ownsig._assets(po)
        # Fetch candles per-TF; partial success is better than total failure.
        # Keep the whole pass within ~5 min even with many (second-based) timeframes.
        tfs = sorted({t for d in due for t in (d.get("timeframes") or ownsig.TFS)})
        # Shared budget: time unused by fast timeframes goes to the slow (5m/15m) ones.
        end = time.time() + 300
        data, errors = {}, []
        for n, tf in enumerate(tfs):
            budget = max(40, min(150, (end - time.time()) / (len(tfs) - n)))
            try:
                data[tf] = await ownsig._candles(po, assets, tf, 80, budget)
            except Exception as e:
                errors.append(f"{ownsig.tf_label(tf)}: {type(e).__name__}")
                log.warning("own candles tf=%s: %s", tf, e)
        for original in due:
            d = await db.own_signals.find_one({"user_id": uid, "id": original["id"]}, {"_id": 0})
            if not d or not d.get("active") or await focus.blocks(uid, ownsig._cid(d["id"])):
                continue
            wr_on = d.get("wr_filter", True)
            # Auto-trigger history if WR filter is on but history is missing.
            if wr_on:
                has_hist = await _ensure_history(uid, d, po.connected)
                if not has_hist:
                    running = (d.get("history") or {}).get("running")
                    note = "Идёт проверка на истории — ожидайте 5–15 мин" if running else "Запущена проверка на истории — ожидайте 5–15 мин"
                    await _status(uid, d, "waiting_history", note)
                    continue
                await _refresh_history(uid, d)
            combos = await ownsig.combo_stats(uid, d["id"], d.get("history"))
            matches, filtered, sent, checked = 0, 0, 0, 0
            tf_errors = []
            for tf in d.get("timeframes") or ownsig.TFS:
                tf_data = data.get(tf, {})
                if not tf_data and any(error.startswith(f"{ownsig.tf_label(tf)}:") for error in errors):
                    tf_errors.append(ownsig.tf_label(tf))
                for asset, candles in tf_data.items():
                    checked += 1
                    if time.gmtime().tm_hour in (d["rules"].get("skip_hours_utc") or []):
                        continue
                    if not cr.match(candles, d["rules"]):
                        continue
                    matches += 1
                    combo = f"{asset}|{tf}"
                    if wr_on and not history_allowed(d, combo):
                        filtered += 1
                        continue
                    status = "winner" if wr_on else combos.get(combo, {}).get("status", "explore")
                    sent += int(await publish_once(uid, d, asset, tf, candles, status))
            # Build informative status.
            if tf_errors and not checked:
                state, note = "error", "Не удалось загрузить свечи: " + ", ".join(tf_errors)
            elif sent:
                state, note = "sent", ""
            elif filtered:
                hist = (d.get("history") or {}).get("combos") or {}
                above = sum(1 for v in hist.values() if v.get("n", 0) >= 5 and v.get("wr") is not None and v["wr"] > float(d.get("min_wr", 55)))
                total_hist = len(hist)
                note = f"Совпало {matches} · отсеяно по WR {filtered} (из {total_hist} пар·ТФ прошли WR: {above})"
                state = "filtered"
            elif matches:
                state, note = "filtered", f"Совпало {matches}, но все отсеяны по WR"
            elif not checked:
                state, note = "waiting_candles", "Нет закрытых свечей доступных пар"
            else:
                state, note = "no_match", f"Проверено {checked} пар·ТФ, сетапов нет"
            if tf_errors and checked:
                note = (note + " · " if note else "") + "Часть ТФ не загрузилась: " + ", ".join(tf_errors)
            await _status(uid, d, state, note, checked=checked, matches=matches, filtered=filtered, sent=sent)
    except Exception as e:
        log.exception("own scan %s", uid[:12])
        for d in locals().get("due", []):
            await _status(uid, d, "error", f"Ошибка проверки: {type(e).__name__}")
    finally:
        await db.own_scan_locks.update_one({"_id": uid, "token": token}, {"$set": {"until": iso()}})


async def _status(uid, d, state, note, **counts):
    log.info("own scan %s/%s «%s»: %s %s %s", uid[:12], d["id"], d.get("name"), state, note, counts or "")
    await db.own_signals.update_one({"user_id": uid, "id": d["id"]}, {"$set": {
        "scan": {"state": state, "note": note, "at": iso(), **counts}}})
