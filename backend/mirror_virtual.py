"""«Зеркало виртуального счёта»: каждый сигнал, который берёт виртуальный счёт, бот ставит на включённый счёт Pocket Option (DEMO или REAL).

Ставка — по выбранной стратегии бота (calc_amount, перекрытия/мартин как обычно). Из стопов действуют только текущие
«Лимит убытка/день $» и блок после N проигрышей подряд; при срабатывании — строка сделки «пропущена» с причиной и запись в лог.
Фильтры каналов/ИИ/расписаний/интервалов/волатильности/снимка, лимит сделок в день, стоп канала и привязка к доп. счетам не действуют.
Остаются: главный выключатель автоторговли, сверка с брокером, подписка, баланс. Тестовые сигналы (own_virtual_only) — только виртуально.
REAL требует отдельного подтверждения для конкретного счёта; смена счёта сбрасывает подтверждение.
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from pymongo.errors import DuplicateKeyError

from auth import get_current_user
from db import db, get_settings, iso, now, update_settings

router = APIRouter(prefix="/api/bot/mirror-virtual")
SOURCE = "mirror_virtual"


def account_key(po) -> Optional[str]:
    """Which broker account is live right now; the identity pins REAL confirmation to one exact account."""
    if po is None or not getattr(po, "connected", False):
        return None
    kind = "real" if po.is_demo is False or (po.is_demo is None and po.account == "real") else "demo"
    return f"{kind}:{getattr(po, 'identity', None) or po.account or ''}"


def account_label(key: Optional[str]) -> Optional[str]:
    if not key:
        return None
    return "REAL" if key.startswith("real:") else "DEMO"


def virtual_only(ctx: dict) -> bool:
    return bool(ctx.get("virtual_only")) or str(ctx.get("channel_id") or "").startswith("test-session:")


async def state(uid: str, s: dict, po) -> dict:
    """Mirror status; persists an account switch so REAL always needs a fresh confirmation."""
    enabled = bool(s.get("mirror_virtual"))
    key = account_key(po)
    seen = s.get("mirror_virtual_account")
    real_ok = s.get("mirror_virtual_real_ok")
    switch = s.get("mirror_virtual_switch")
    upd = {}
    if enabled and key and seen and key != seen:
        switch = {"from": account_label(seen), "to": account_label(key), "at": iso()}
        real_ok = None
        upd = {"mirror_virtual_account": key, "mirror_virtual_real_ok": None, "mirror_virtual_switch": switch}
    elif enabled and key and not seen:
        upd = {"mirror_virtual_account": key}
    if upd:
        await update_settings(uid, upd)
    real = account_label(key) == "REAL"
    confirmed = (not real) or (real_ok is not None and real_ok == key)
    return {"enabled": enabled, "connected": key is not None, "account": account_label(key) or (str(getattr(po, "account", None) or s.get("po_account") or "demo").upper() if po is not None else None),
            "needs_confirm": bool(enabled and real and not confirmed), "active": bool(enabled and key and confirmed),
            "auto_trade": bool(s.get("auto_trade")), "switch": switch}


async def applies(uid: str, s: dict, po, ctx: dict) -> bool:
    if virtual_only(ctx) or not s.get("mirror_virtual"):
        return False
    return (await state(uid, s, po))["active"]


async def claim(uid: str, sig_id: str) -> bool:
    """One Pocket Option bet per signal: atomic claim keyed by _id (False = already sent)."""
    if await db.trades.find_one({"user_id": uid, "signal_id": sig_id, "kind": "pocket"}, {"_id": 0, "id": 1}):
        return False
    try:
        r = await db.mirror_claims.update_one({"_id": f"{uid}:{sig_id}"}, {"$setOnInsert": {"user_id": uid, "signal_id": sig_id, "at": iso()}}, upsert=True)
    except DuplicateKeyError:
        return False
    return r.upserted_id is not None


async def daily_loss_stop(uid: str, s: dict) -> Optional[str]:
    """The bot's «Лимит убытка/день $» on the main account, counted like engine.daily_guard (from midnight or the manual reset)."""
    start = iso(now().replace(hour=0, minute=0, second=0, microsecond=0))
    start = max(start, s.get("limits_reset_at") or start)
    agg = await db.trades.aggregate([{"$match": {"user_id": uid, "kind": "pocket", "opened_at": {"$gte": start}, "po_acc": {"$exists": False}, "status": "closed"}},
                                     {"$group": {"_id": None, "p": {"$sum": "$profit"}}}]).to_list(1)
    if agg and agg[0]["p"] <= -s["max_daily_loss"]:
        return "достигнут дневной лимит убытка"
    return None


async def skip(ctx: dict, p: dict, s: dict, po, reason: str) -> str:
    """A stop blocked the mirrored bet: keep a visible skipped Pocket row and a log line with the reason."""
    import engine
    from elog import event
    t = {**engine.base_trade(ctx, p, "pocket", s["strategy"], 0.0, None), "account": getattr(po, "account", None),
         "po_identity": getattr(po, "identity", None), "po_trade_id": None, "status": "skipped", "error": reason,
         "skip_reason": reason, "closed_at": iso(), "source": SOURCE}
    await db.trades.insert_one(dict(t))
    await event(ctx["uid"], "pocket", "warn", f"Зеркало виртуального: ставка {p['po_asset']} пропущена", reason)
    return reason


async def observe(uid: str) -> None:
    """Call after the main Pocket Option account was (re)connected."""
    from hub import po_for
    s = await get_settings(uid)
    if s.get("mirror_virtual"):
        await state(uid, s, po_for(uid))


class MirrorIn(BaseModel):
    enabled: bool
    confirm_real: bool = False
    account: Optional[str] = None  # label the user saw in the confirmation dialog


async def set_mirror(uid: str, body: MirrorIn, po) -> dict:
    s = await get_settings(uid)
    if not body.enabled:
        await update_settings(uid, {"mirror_virtual": False, "mirror_virtual_real_ok": None, "mirror_virtual_switch": None})
        return await state(uid, await get_settings(uid), po)
    key = account_key(po)
    label = account_label(key)
    if label == "REAL":
        if not body.confirm_real:
            raise HTTPException(409, "Включён REAL-счёт: подтвердите, что все входящие сигналы пойдут на реальные деньги")
        if body.account and body.account.upper() != label:
            raise HTTPException(409, "Счёт Pocket Option переключился — подтвердите ещё раз")
    upd = {"mirror_virtual": True, "mirror_virtual_account": key, "mirror_virtual_switch": None,
           "mirror_virtual_real_ok": key if label == "REAL" else None}
    await update_settings(uid, upd)
    from elog import event
    await event(uid, "pocket", "warn" if label == "REAL" else "info", "Зеркало виртуального счёта включено",
                f"Все сигналы виртуального счёта → Pocket Option {label or 'не подключён'}")
    return await state(uid, {**s, **upd}, po)


@router.get("")
async def get_mirror(u: dict = Depends(get_current_user)):
    from hub import po_for
    uid = u["user_id"]
    return await state(uid, await get_settings(uid), po_for(uid))


@router.put("")
async def put_mirror(body: MirrorIn, u: dict = Depends(get_current_user)):
    from hub import po_for
    uid = u["user_id"]
    return await set_mirror(uid, body, po_for(uid))
