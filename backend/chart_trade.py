"""«ТОРГОВАТЬ ПО ГРАФИКУ»: Pocket Option takes every bet the first (main) dashboard chart takes.

The main chart («Внутренний демо-счёт · сравнение стратегий») draws the virtual DEMO trades that engine.run_virtual
opens for each executed signal. run_virtual and run_real start together from engine.execute, so the bot already
receives every chart bet with the same pair, direction, entry moment and expiry; run_real then drops some of them
through signal filters the virtual chart does not have. While this mode is on, run_real runs with those filters
switched off (channel pause / auto-disable, AI-blocked pairs, channel schedule, bot trade windows, volatility filter,
chart snapshot) and keeps every safety check: auto-trade switch, subscription, broker reconciliation, connected
account, daily trade/loss limits, loss-streak block, martingale steps and the stake of the strategy chosen in
«Управление ботом». Installed from focus.py like real_shadow/test_session: engine.py and server.py are not changed."""
from contextvars import ContextVar

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from auth import get_current_user
from db import db, get_settings, iso, update_settings

router = APIRouter(prefix="/api/chart-trade")
SOURCE = "chart_button"
MAIN = "main"
DUPLICATE = "Торговля по графику: эта ставка графика уже отправлена — повтор пропущен"
BYPASSED = {
    "channel_pause": "пауза / автовыключение канала",
    "blocked_assets": "пары, отключённые ИИ-аналитикой",
    "schedule": "расписание канала",
    "trade_windows": "интервалы торговли бота",
    "volatility": "фильтр волатильности",
    "snapshot": "снимок графика",
}
KEPT = ["автоторговля включена", "тот же счёт DEMO/REAL, без переключения", "подписка", "сверка зависших сделок",
        "дневной лимит сделок и убытка", "блок после серии проигрышей", "шаги мартингейла", "стратегия и сумма из «Управление ботом»"]
ACCOUNT_RU = {"demo": "DEMO", "real": "REAL"}


def state(s: dict) -> dict:
    return s.get("chart_trade") or {}


_bet: ContextVar = ContextVar("chart_trade_bet", default=None)


def applies(s: dict, ctx: dict) -> bool:
    """Chart mode never turns synthetic test-session signals into broker orders."""
    return bool(state(s).get("on")) and not str(ctx.get("channel_id") or "").startswith("test-session:")


def _bypass(s: dict, key: str) -> bool:
    return bool((s.get("trade_bypass") or {}).get(key))


async def would_block(uid: str, ctx: dict, p: dict, s: dict) -> list:
    """Signal filters of run_real that this chart bet would otherwise hit (stored on the trade as chart_bypassed)."""
    ch = ctx.get("ch") or {}
    out = []
    if not ctx.get("real_enabled"):
        out.append("channel_pause")
    if p.get("po_asset") in (ch.get("blocked_assets") or []):
        out.append("blocked_assets")
    if not _bypass(s, "schedule"):
        from journal import schedule_block, in_trade_windows
        if ch and await schedule_block(uid, ch, s):
            out.append("schedule")
        if s.get("trade_windows_on") and s.get("trade_windows") and not in_trade_windows(s):
            out.append("trade_windows")
    if s.get("vol_filter") and not _bypass(s, "volatility"):
        out.append("volatility")
    if ch.get("snap_guard") and not _bypass(s, "snapshot") and not p.get("gate_id"):
        out.append("snapshot")
    return out


def wrap_run_real(original):
    async def run_real(ctx: dict, p: dict, s: dict):
        uid = ctx["uid"]
        if not applies(await get_settings(uid), ctx):
            return await original(ctx, p, s)
        sig = await db.signals.find_one({"id": ctx["sig_id"]}, {"_id": 0, "own_virtual_only": 1}) or {}
        if sig.get("own_virtual_only"):
            return await original(ctx, p, s)
        bypassed = await would_block(uid, ctx, p, s)
        ch = ctx.get("ch")
        open_ctx = {**ctx, "real_enabled": True, "ch": {**ch, "blocked_assets": [], "snap_guard": False} if ch else ch}
        open_s = {**s, "trade_bypass": {**(s.get("trade_bypass") or {}), "schedule": True, "volatility": True, "snapshot": True}}
        token = _bet.set({"uid": uid, "sig_id": ctx["sig_id"], "bypassed": bypassed})
        try:
            return await original(open_ctx, p, open_s)
        finally:
            _bet.reset(token)
    run_real.chart_trade = True
    return run_real


def wrap_place_any(original):
    async def place_any(po, p: dict, amount: float, tid: str) -> str:
        """Runs inside run_real's placement lock, right before the broker call: last account and duplicate check."""
        bet = _bet.get()
        if not bet:
            return await original(po, p, amount, tid)
        from placement_gate import PlacementPaused
        await db.trades.update_one({"id": tid}, {"$set": trade_fields(bet["sig_id"], bet["bypassed"])})
        t = await db.trades.find_one({"id": tid}, {"_id": 0, "po_acc": 1, "po_acc_name": 1}) or {}
        acc = {"id": t["po_acc"], "name": t.get("po_acc_name") or t["po_acc"]} if t.get("po_acc") else None
        fresh = await get_settings(bet["uid"])
        if not state(fresh).get("on"):
            raise PlacementPaused("Торговля по графику выключена до входа — ставка не отправлена")
        changed = account_changed(fresh, acc, po)
        if changed:
            raise PlacementPaused(changed)
        if not await claim(bet["uid"], bet["sig_id"], acc):
            raise PlacementPaused(DUPLICATE)
        return await original(po, p, amount, tid)
    place_any.chart_trade = True
    return place_any


def install() -> None:
    import engine
    if not getattr(engine.run_real, "chart_trade", False):
        engine.run_real = wrap_run_real(engine.run_real)
    if not getattr(engine.place_any, "chart_trade", False):
        engine.place_any = wrap_place_any(engine.place_any)


def account_key(acc) -> str:
    return acc["id"] if acc else MAIN


def account_changed(s: dict, acc, po) -> str | None:
    """Orders go only to the account type the owner confirmed; a later DEMO→REAL switch needs a new confirmation."""
    armed = (state(s).get("accounts") or {}).get(account_key(acc))
    if armed and armed == po.account:
        return None
    name = f"«{acc['name']}»" if acc else "основной"
    now_ru = ACCOUNT_RU.get(po.account, str(po.account))
    was = ACCOUNT_RU.get(armed, "не подтверждён") if armed else "не подтверждён"
    return f"Торговля по графику: счёт {name} сейчас {now_ru}, а подтверждён {was} — ставка не отправлена, нажмите кнопку заново"


async def claim(uid: str, sig_id: str, acc) -> bool:
    """Idempotency key per chart bet and account: a second run for the same chart bet places nothing."""
    try:
        await db.chart_bets.insert_one({"_id": f"{uid}:{sig_id}:{account_key(acc)}", "user_id": uid, "signal_id": sig_id, "account_key": account_key(acc), "at": iso()})
        return True
    except DuplicateKeyError:
        return False


def trade_fields(sig_id: str, bypassed: list) -> dict:
    return {"source": SOURCE, "chart_bet_id": sig_id, "chart_bypassed": list(bypassed)}


def accounts_view(uid: str, s: dict) -> list:
    from hub import po_for
    po = po_for(uid)
    out = [{"key": MAIN, "name": "Основной счёт", "account": po.account or s.get("po_account") or "demo", "connected": bool(po.connected)}]
    for a in s.get("po_accounts", []):
        if a.get("ssid") and a.get("channels"):
            out.append({"key": a["id"], "name": a.get("name") or a["id"], "account": a.get("account") or "demo", "connected": None})
    return out


def stake_view(s: dict) -> dict:
    keys = ("fixed_amount", "percent", "mg_base", "mg_base_pct", "mg_multiplier", "mg_max_steps", "max_daily_loss", "max_trades_per_day", "max_loss_streak")
    return {k: s.get(k) for k in keys}


def _bet_row(r: dict) -> dict:
    return {"id": r.get("signal_id"), "asset": r.get("asset"), "direction": r.get("direction"), "expiry": r.get("expiry"),
            "channel": r.get("channel"), "opened_at": r.get("opened_at"), "status": r.get("status"), "result": r.get("result")}


async def chart_bets(uid: str, since: str | None = None, limit: int = 5) -> list:
    """Chart bets = the «Фикс.» virtual trade of each signal (one per signal; the chart's check dots sit on it)."""
    q = {"user_id": uid, "kind": "virtual", "strategy": "fixed", "shadow": {"$ne": True}}
    if since:
        q["opened_at"] = {"$gte": since}
    rows = await db.trades.find(q, {"_id": 0}).sort("opened_at", -1).limit(limit).to_list(limit)
    return [_bet_row(r) for r in rows]


async def results(uid: str, since: str) -> list:
    """What happened to each chart bet since the mode was switched on: sent to Pocket Option or skipped with the reason."""
    out = []
    for bet in await chart_bets(uid, since, 10):
        sent = await db.trades.find({"user_id": uid, "kind": "pocket", "chart_bet_id": bet["id"]}, {"_id": 0}).to_list(5)
        if sent:
            for t in sent:
                out.append({**bet, "outcome": "skipped" if t.get("status") == "skipped" else "sent", "account": t.get("account"), "amount": t.get("amount"), "strategy": t.get("strategy"),
                            "trade_status": t.get("status"), "trade_result": t.get("result"), "profit": t.get("profit"),
                            "bypassed": [BYPASSED.get(k, k) for k in t.get("chart_bypassed") or []], "reason": t.get("error")})
            continue
        sig = await db.signals.find_one({"user_id": uid, "id": bet["id"]}, {"_id": 0, "note": 1, "status": 1}) or {}
        if bet["status"] == "open" and sig.get("status") not in ("done", "skipped", "error"):
            out.append({**bet, "outcome": "pending", "reason": "ставка графика открыта — бот обрабатывает"})
            continue
        notes = [n for n in str(sig.get("note") or "").split("; ") if "Pocket Option" in n or "по графику" in n]
        out.append({**bet, "outcome": "skipped", "reason": "; ".join(notes) or "в Pocket Option не отправлена"})
    return out


async def view(uid: str) -> dict:
    s = await get_settings(uid)
    st = state(s)
    accounts = accounts_view(uid, s)
    armed = st.get("accounts") or {}
    on = bool(st.get("on"))
    bets = await chart_bets(uid)
    return {"on": on, "armed_at": st.get("armed_at") if on else None, "armed_accounts": armed if on else {},
            "accounts": accounts, "account_changed": on and armed != {a["key"]: a["account"] for a in accounts},
            "auto_trade": bool(s.get("auto_trade")), "strategy": s.get("strategy"), "stake": stake_view(s),
            "chart_bets": bets, "open_bets": sum(1 for b in bets if b["status"] == "open"),
            "results": await results(uid, st["armed_at"]) if on and st.get("armed_at") else [],
            "bypassed": list(BYPASSED.values()), "kept": KEPT}


class ChartTradeIn(BaseModel):
    on: bool
    accounts: dict[str, str] = Field(default_factory=dict)


@router.get("")
async def read(u: dict = Depends(get_current_user)):
    return await view(u["user_id"])


@router.post("")
async def switch(body: ChartTradeIn, u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    s = await get_settings(uid)
    st = state(s)
    if not body.on:
        if st.get("on"):
            await update_settings(uid, {"chart_trade": {**st, "on": False, "stopped_at": iso()}})
            await _event(uid, "info", "Торговля по графику выключена", "")
        return await view(uid)
    if not s.get("auto_trade"):
        raise HTTPException(400, "Сначала включите «Автоторговля» в панели «Управление ботом» — кнопка её не включает")
    current = {a["key"]: a["account"] for a in accounts_view(uid, s)}
    if body.accounts != current:
        raise HTTPException(409, "Счёт изменился после показа окна подтверждения — проверьте счёт и подтвердите заново")
    if st.get("on") and st.get("accounts") == current:
        return await view(uid)  # repeated press / double click: already on for exactly these accounts
    await update_settings(uid, {"chart_trade": {"on": True, "armed_at": iso(), "accounts": current}})
    await _event(uid, "warn", "Торговля по графику включена", ", ".join(f"{k}: {ACCOUNT_RU.get(v, v)}" for k, v in current.items()))
    return await view(uid)


async def _event(uid: str, level: str, msg: str, detail: str) -> None:
    import elog
    await elog.event(uid, "pocket", level, msg, detail)
