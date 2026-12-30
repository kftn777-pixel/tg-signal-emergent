"""Тестовый канал «только виртуально» (channel.virtual_only, по умолчанию выключено).

Сигналы такого канала идут в виртуальный счёт как обычно (парсинг, сессия, план, серии, перекрытия), но ни одна ставка
не уходит на Pocket Option — ни DEMO, ни REAL, ни через «Зеркало виртуального», ни через «ТОРГОВАТЬ ПО ГРАФИКУ», ни через
доп. счета. Защита в несколько слоёв (каждый сам по себе достаточен):
1. engine.process_signal: каждому сигналу канала ставится own_virtual_only (механизм тестовой сессии, PR #10);
2. engine.run_real (внешняя обёртка поверх chart_trade/test_session): для канала с флагом сразу возвращает причину,
   до выбора счёта, зеркала и любых заявок — строка pocket-сделки даже не создаётся;
3. mirror_virtual.virtual_only / chart_trade.applies: канал с флагом считается тестовым;
4. engine.place_any (последний вызов перед брокером): по сделке находит канал/сигнал и отказывает PlacementPaused.
Флаг читается из свежих настроек при каждой проверке, поэтому выключение/включение действует сразу.
Ставится через PUT /api/channels/virtual-only или обычным PUT /api/telegram/channels (поле virtual_only)."""
import functools
import logging
from contextvars import ContextVar

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import get_current_user
from db import CHANNEL_LISTS

log = logging.getLogger("virtual_channel")
router = APIRouter(prefix="/api/channels/virtual-only")
FLAG = "virtual_only"
NOTE = "Pocket Option: тестовый канал «только виртуально» — ставки на Pocket Option (DEMO и REAL) не отправляются"
_active: ContextVar = ContextVar("virtual_only_channel", default=False)
_mod: dict = {}


def flagged(ch) -> bool:
    return bool((ch or {}).get(FLAG))


def channel_of(s: dict, chat_id):
    if chat_id is None:
        return None
    for key in CHANNEL_LISTS:
        for c in s.get(key) or []:
            if str(c.get("id")) == str(chat_id):
                return c
    return None


def _engine():
    """The engine module the hooks were installed into: its db/get_settings are the handles run_real and place_any use."""
    if "engine" not in _mod:
        import engine
        _mod["engine"] = engine
    return _mod["engine"]


async def is_virtual(uid: str, chat_id) -> bool:
    if chat_id is None:
        return False
    return flagged(channel_of(await _engine().get_settings(uid), chat_id))


async def ctx_blocked(ctx: dict) -> bool:
    if flagged(ctx.get("ch")) or _active.get():
        return True
    if await is_virtual(ctx["uid"], ctx.get("channel_id")):
        return True
    sig = await _engine().db.signals.find_one({"id": ctx.get("sig_id")}, {"_id": 0, "virtual_only_channel": 1}) if ctx.get("sig_id") else None
    return bool((sig or {}).get("virtual_only_channel"))


async def trade_blocked(tid: str) -> bool:
    db = _engine().db
    t = await db.trades.find_one({"id": tid}, {"_id": 0, "user_id": 1, "channel_id": 1, "signal_id": 1}) or {}
    if t.get("user_id") and await is_virtual(t["user_id"], t.get("channel_id")):
        return True
    if t.get("signal_id"):
        sig = await db.signals.find_one({"id": t["signal_id"]}, {"_id": 0, "virtual_only_channel": 1, "channel_id": 1}) or {}
        if sig.get("virtual_only_channel"):
            return True
    # Inside a virtual-only channel's processing, a placement whose trade row names no channel is refused too
    return _active.get() and t.get("channel_id") is None


def wrap_process_signal(original):
    @functools.wraps(original)
    async def process_signal(uid: str, text: str, chat_id=None, captured_at=None, extra: dict = None) -> dict:
        if not await is_virtual(uid, chat_id):
            return await original(uid, text, chat_id, captured_at=captured_at, extra=extra)
        token = _active.set(True)
        try:
            return await original(uid, text, chat_id, captured_at=captured_at,
                                  extra={**(extra or {}), "own_virtual_only": True, "virtual_only_channel": True})
        finally:
            _active.reset(token)
    process_signal.virtual_channel = True
    return process_signal


def wrap_run_real(original):
    @functools.wraps(original)
    async def run_real(ctx: dict, p: dict, s: dict):
        if await ctx_blocked(ctx):
            return NOTE
        return await original(ctx, p, s)
    run_real.virtual_channel = True
    return run_real


def wrap_place_any(original):
    @functools.wraps(original)
    async def place_any(po, p: dict, amount: float, tid: str) -> str:
        if await trade_blocked(tid):
            from placement_gate import PlacementPaused
            log.warning("virtual-only channel: broker placement refused for trade %s", tid)
            raise PlacementPaused(NOTE)
        return await original(po, p, amount, tid)
    place_any.virtual_channel = True
    return place_any


def install() -> None:
    import chart_trade
    import engine
    import hub
    import mirror_virtual
    install_into(engine, hub, mirror_virtual, chart_trade)


def install_into(engine, hub, mirror_virtual, chart_trade) -> None:
    _mod["engine"] = engine
    if not getattr(engine.process_signal, "virtual_channel", False):
        cur = engine.process_signal
        engine.process_signal = wrap_process_signal(cur)
        handler = getattr(hub, "_handler", None) if hub is not None else None
        if handler is cur:
            hub.set_message_handler(engine.process_signal)
        elif handler is not None and not getattr(handler, "virtual_channel", False):
            hub.set_message_handler(wrap_process_signal(handler))
    if not getattr(engine.run_real, "virtual_channel", False):
        engine.run_real = wrap_run_real(engine.run_real)
    if not getattr(engine.place_any, "virtual_channel", False):
        engine.place_any = wrap_place_any(engine.place_any)
    if not getattr(mirror_virtual.virtual_only, "virtual_channel", False):
        orig_vo = mirror_virtual.virtual_only

        def virtual_only(ctx: dict) -> bool:
            return orig_vo(ctx) or flagged(ctx.get("ch")) or _active.get()
        virtual_only.virtual_channel = True
        mirror_virtual.virtual_only = virtual_only
    if not getattr(chart_trade.applies, "virtual_channel", False):
        orig_ap = chart_trade.applies

        def applies(s: dict, ctx: dict) -> bool:
            return orig_ap(s, ctx) and not flagged(ctx.get("ch")) and not flagged(channel_of(s, ctx.get("channel_id"))) and not _active.get()
        applies.virtual_channel = True
        chart_trade.applies = applies


class VirtualOnlyIn(BaseModel):
    channel_id: str
    enabled: bool


def _view(c: dict) -> dict:
    return {"id": c.get("id"), "title": c.get("title"), FLAG: bool(c.get(FLAG))}


@router.get("")
async def list_flags(u: dict = Depends(get_current_user)):
    s = await _engine().get_settings(u["user_id"])
    return {"channels": [_view(c) for key in CHANNEL_LISTS for c in s.get(key) or []]}


@router.put("")
async def set_flag(body: VirtualOnlyIn, u: dict = Depends(get_current_user)):
    """Changes only this one field of one channel; every other channel and setting stays as it is."""
    uid = u["user_id"]
    eng = _engine()
    s = await eng.get_settings(uid)
    for key in CHANNEL_LISTS:
        chans = list(s.get(key) or [])
        for i, c in enumerate(chans):
            if str(c.get("id")) == str(body.channel_id):
                chans[i] = {**c, FLAG: bool(body.enabled)}
                await eng.update_settings(uid, {key: chans})
                try:
                    import elog
                    await elog.event(uid, "pocket", "warn" if body.enabled else "info",
                                     f"Канал «{c.get('title')}»: «только виртуально» {'включено' if body.enabled else 'выключено'}",
                                     "ставки на Pocket Option по этому каналу запрещены" if body.enabled else "обычный режим канала")
                except Exception:  # noqa: BLE001 — the journal line is informational only
                    log.warning("virtual_only journal event failed")
                return _view(chans[i])
    raise HTTPException(404, "Канал не найден")
