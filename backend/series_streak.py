"""Fully lost overlap series in a row → stop (field «Макс. N серий подряд», setting max_overlaps).

A Goodtrade/twin series = the first entry + up to 3 overlaps (series_cap, the trader's rule), each only after a loss. When the last
allowed overlap also loses, the series is fully lost: the next new trade goes at the base stake and the counter of fully lost series
in a row grows by one. Any win (first entry or any overlap) ends the series and resets the counter. When the counter reaches
max_overlaps (≥ 1; 0 = no stop) the channel (or the twin) takes no new entries until the end of the current session (a new session
starts from zero) or a manual reset. The user's field value is only read, never written.
"""
import logging

import db as dbmod
from db import iso

log = logging.getLogger("series_streak")


def _coll():
    return dbmod.db.series_streaks  # resolved per call: tests swap the database


def limit(s: dict) -> int:
    try:
        v = int(s.get("max_overlaps") or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, v)


def key_for(channel_id) -> str:
    return f"ch:{channel_id}"


def _id(uid: str, key: str) -> str:
    return f"{uid}|{key}"


def stop_text(n: int, lim: int) -> str:
    return (f"стоп: проиграно {n} {'серия' if n == 1 else 'серии' if n < 5 else 'серий'} перекрытий подряд (лимит «Макс. N серий подряд» = {lim}) — "
            f"новые входы канала остановлены до конца сессии (новая сессия начнёт с нуля)")


async def state(uid: str, key: str, scope) -> dict:
    doc = await _coll().find_one({"_id": _id(uid, key)}) or {}
    if doc.get("scope") != scope:
        return {"lost": 0, "stopped": False, "scope": scope}
    return doc


async def won(uid: str, key: str, scope, series_id=None) -> None:
    """A series won (on the entry or any overlap): the counter of fully lost series in a row goes back to zero."""
    cur = await state(uid, key, scope)
    if cur.get("stopped"):
        return
    await _coll().update_one({"_id": _id(uid, key)}, {"$set": {"user_id": uid, "key": key, "scope": scope, "lost": 0, "stopped": False,
                                                                       "last_series": series_id, "last_result": "win", "updated_at": iso()}}, upsert=True)


async def lost(uid: str, key: str, scope, s: dict, series_id=None, title: str = "") -> str | None:
    """A series is fully lost (its last allowed overlap did not win). Returns the stop note once the limit is reached."""
    cur = await state(uid, key, scope)
    if series_id and cur.get("last_series") == series_id and cur.get("last_result") == "loss":
        return stop_text(cur["lost"], limit(s)) if cur.get("stopped") else None  # the same series reported twice
    n = int(cur.get("lost") or 0) + 1
    lim = limit(s)
    stop = bool(lim) and n >= lim
    await _coll().update_one({"_id": _id(uid, key)}, {"$set": {"user_id": uid, "key": key, "scope": scope, "lost": n, "stopped": stop,
                                                                       "limit": lim, "last_series": series_id, "last_result": "loss",
                                                                       "updated_at": iso(), **({"stopped_at": iso()} if stop else {})}}, upsert=True)
    if not stop:
        return None
    note = stop_text(n, lim)
    try:
        import engine
        from elog import event
        await event(uid, "series", "warn", f"{title or key}: {note}")
        await engine.send_tg(uid, f"⛔ {title or key}: {note}. Сбросить вручную: кнопка/API «Сбросить стоп серий».")
    except Exception as e:  # noqa: BLE001 — the alert must not break the trade path
        log.info("series stop alert: %s", type(e).__name__)
    return note


async def stopped(uid: str, key: str, scope, s: dict) -> str | None:
    cur = await state(uid, key, scope)
    if cur.get("stopped"):
        return stop_text(int(cur.get("lost") or 0), int(cur.get("limit") or limit(s)))
    return None


async def reset(uid: str, key: str | None = None) -> int:
    q = {"user_id": uid, **({"key": key} if key else {})}
    r = await _coll().update_many(q, {"$set": {"lost": 0, "stopped": False, "updated_at": iso(), "reset_at": iso()}})
    return getattr(r, "modified_count", 0)
