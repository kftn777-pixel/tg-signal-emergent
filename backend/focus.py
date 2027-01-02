"""«Фокус на канал»: пока включён, работает только приём сигналов и торговля одного канала — всё остальное на паузе (разгрузка системы)."""
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from auth import get_current_user
from db import db, iso

router = APIRouter(prefix="/api/focus")
_cache: dict = {}
TTL = 3

# REAL-виртуальная сверка по стратегии DEMO. Подключается здесь, чтобы не менять большие engine.py и server.py:
# server.py уже делает `app.include_router(focus.router)`, поэтому эндпоинты /api/real-shadow вешаем на тот же router.
try:
    import real_shadow
    real_shadow.install()
    router.routes.extend(real_shadow.router.routes)
except Exception:  # noqa: BLE001 — при любой ошибке остаётся прежнее поведение (фиксированная ставка)
    import logging
    logging.getLogger("focus").exception("real_shadow не подключён")

try:
    import test_session
    router.routes.extend(test_session.router.routes)
except Exception:  # noqa: BLE001
    import logging
    logging.getLogger("focus").exception("test_session не подключён")

try:
    import chart_trade
    chart_trade.install()
    router.routes.extend(chart_trade.router.routes)
except Exception:  # noqa: BLE001
    import logging
    logging.getLogger("focus").exception("chart_trade не подключён")

try:
    import mirror_virtual
    router.routes.extend(mirror_virtual.router.routes)
except Exception:  # noqa: BLE001
    import logging
    logging.getLogger("focus").exception("mirror_virtual не подключён")

try:
    import ocr_reconcile
    router.routes.extend(ocr_reconcile.router.routes)
except Exception:  # noqa: BLE001
    import logging
    logging.getLogger("focus").exception("ocr_reconcile не подключён")

try:
    import understanding
    understanding.install()
    router.routes.extend(understanding.router.routes)
except Exception:  # noqa: BLE001
    import logging
    logging.getLogger("focus").exception("understanding не подключён")

try:
    import trader_match
    router.routes.extend(trader_match.router.routes)
except Exception:  # noqa: BLE001
    import logging
    logging.getLogger("focus").exception("trader_match не подключён")

try:
    import ssid_refresh
    router.routes.extend(ssid_refresh.router.routes)
except Exception:  # noqa: BLE001
    import logging
    logging.getLogger("focus").exception("ssid_refresh не подключён")

try:
    import tg_inspect
    router.routes.extend(tg_inspect.router.routes)
except Exception:  # noqa: BLE001
    import logging
    logging.getLogger("focus").exception("tg_inspect не подключён")

try:
    import tg_media_read
    router.routes.extend(tg_media_read.router.routes)
except Exception:  # noqa: BLE001
    import logging
    logging.getLogger("focus").exception("tg_media_read не подключён")


async def get(uid: str) -> dict | None:
    c = _cache.get(uid)
    if c and time.time() - c[1] < TTL:
        return c[0]
    d = await db.settings.find_one({"_id": uid}, {"_id": 0, "focus": 1})
    f = (d or {}).get("focus") or None
    _cache[uid] = (f, time.time())
    return f


async def blocks(uid: str, cid) -> bool:
    """True when another channel is in focus — this channel's signals/processing are skipped."""
    f = await get(uid)
    return bool(f) and cid is not None and str(cid) != f["id"]


async def paused(uid: str) -> bool:
    """Background work (reports, reconciliation, AI analysis, snapshots, diagnostics) pauses while any focus is on."""
    return bool(await get(uid))


async def focused_uids() -> dict:
    return {d["_id"]: d["focus"] async for d in db.settings.find({"focus.id": {"$exists": True}}, {"focus": 1})}


class FocusIn(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    title: str = Field("", max_length=200)


async def _known(s: dict, cid: str) -> bool:
    if cid.startswith("proj:"):
        return bool(await db.projects.find_one({"id": cid[5:], "user_id": s["_id"]}, {"_id": 1}))
    chans = (s.get("tg_channels") or []) + (s.get("yt_channels") or []) + (s.get("own_channels") or [])
    return any(str(c["id"]) == cid for c in chans)


async def _apply_yt() -> None:
    import yt_monitor
    await yt_monitor.sync(yt_monitor.fan_out)


@router.get("")
async def current(u: dict = Depends(get_current_user)):
    return {"focus": await get(u["user_id"])}


@router.put("")
async def set_focus(body: FocusIn, u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    s = await db.settings.find_one({"_id": uid}) or {"_id": uid}
    if not await _known(s, body.id):
        raise HTTPException(404, "Канал не найден")
    f = {"id": body.id, "title": body.title or body.id, "since": iso()}
    await db.settings.update_one({"_id": uid}, {"$set": {"focus": f}}, upsert=True)
    _cache.pop(uid, None)
    await _apply_yt()
    return {"focus": f}


@router.delete("")
async def clear_focus(u: dict = Depends(get_current_user)):
    await db.settings.update_one({"_id": u["user_id"]}, {"$unset": {"focus": ""}})
    _cache.pop(u["user_id"], None)
    await _apply_yt()
    return {"focus": None}

try:
    import test_session
    test_session.install()
except Exception:  # noqa: BLE001
    import logging
    logging.getLogger("focus").exception("test_session hooks не установлены")

try:
    import twin_alex
    twin_alex.install()
    router.routes.extend(twin_alex.router.routes)
    router.add_event_handler("startup", twin_alex.start_loop)
except Exception:  # noqa: BLE001
    import logging
    logging.getLogger("focus").exception("twin_alex не подключён")

try:
    import virtual_channel
    virtual_channel.install()
    router.routes.extend(virtual_channel.router.routes)
except Exception:  # noqa: BLE001
    import logging
    logging.getLogger("focus").exception("virtual_channel не подключён")

try:
    import tg_sim
    router.routes.extend(tg_sim.router.routes)
except Exception:  # noqa: BLE001
    import logging
    logging.getLogger("focus").exception("tg_sim не подключён")

try:
    import tg_sim_loop
    router.routes.extend(tg_sim_loop.router.routes)
    router.add_event_handler("startup", tg_sim_loop.start_supervisor)
except Exception:  # noqa: BLE001
    import logging
    logging.getLogger("focus").exception("tg_sim_loop не подключён")

try:
    import series_stats
    router.routes.extend(series_stats.router.routes)
except Exception:  # noqa: BLE001
    import logging
    logging.getLogger("focus").exception("series_stats не подключён")

try:
    import result_repair
    router.routes.extend(result_repair.router.routes)
except Exception:  # noqa: BLE001
    import logging
    logging.getLogger("focus").exception("result_repair не подключён")

try:
    import account_branch
    account_branch.install()
    router.routes.extend(account_branch.router.routes)
    router.add_event_handler("startup", account_branch.startup)
except Exception:  # noqa: BLE001
    import logging
    logging.getLogger("focus").exception("account_branch не подключён")
