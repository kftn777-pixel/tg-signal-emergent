import asyncio
import logging
import random
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException

from auth import get_current_user
from db import STRATEGIES, db, get_settings, iso, update_settings
import mg_rule

router = APIRouter(prefix="/api")
log = logging.getLogger("test_session")
_running: set[str] = set()
_trade_counts: dict[str, int] = {}
_test_signals: dict[str, str] = {}
_installed = False
_original_run_virtual = None
_original_run_real = None
_original_run_plan = None
_original_run_plan_candle = None
_original_remember_open_price = None
_original_notify_virtual = None
_original_focus_blocks = None
_tasks: set[asyncio.Task] = set()
PAIRS = ("EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD", "EUR/JPY")
STRATEGY_LABELS = {
    "fixed": "Фиксированная",
    "percent": "% от баланса",
    "martingale": "Мартингейл",
    "fixed_martingale": "Фикс. + Мартингейл",
    "percent_martingale": "% от баланса + Мартингейл",
}


def _messages(tz: str) -> list[tuple[str, datetime]]:
    zone = ZoneInfo(tz)
    now = datetime.now(zone)
    rng = random.SystemRandom()
    asset = rng.choice(PAIRS)
    messages = [(f"{asset} OTC", now)]
    signal_at = now
    for index in range(4):
        direction = rng.choice(("покупку", "продажу"))
        opposite = "продажу" if direction == "покупку" else "покупку"
        # the trader overlaps only after a LOSS: the previous report was «Минус» (odd index) → this entry is an overlap
        overlap = "перекрытие " if index and index % 2 == 0 else ""
        entry_at = (signal_at + timedelta(minutes=1)).replace(second=0, microsecond=0)
        if entry_at <= signal_at:
            entry_at += timedelta(minutes=1)
        entry_text = f"В {entry_at:%H:%M} открыл {overlap}{direction}, если зайдёт {direction}, если не зайдёт, перекрытие {opposite}"
        messages.append((entry_text, signal_at))
        messages.append(("С первого раза" if index % 2 == 0 else "Минус", signal_at + timedelta(seconds=30)))
        signal_at += timedelta(minutes=rng.randint(1, 2))
    messages.append(("Закончим на сегодня", signal_at))
    return messages


def install() -> None:
    global _installed, _original_run_virtual, _original_run_real, _original_run_plan, _original_run_plan_candle, _original_remember_open_price, _original_notify_virtual, _original_focus_blocks
    if _installed:
        return
    import engine
    import focus

    _original_focus_blocks = focus.blocks
    _original_run_virtual = engine.run_virtual
    _original_run_real = engine.run_real
    _original_run_plan = engine.run_plan
    _original_run_plan_candle = engine.run_plan_candle
    _original_remember_open_price = engine.remember_open_price
    _original_notify_virtual = engine.notify_virtual

    async def blocks(uid: str, channel_id):
        if str(channel_id or "").startswith("test-session:"):
            return False
        return await _original_focus_blocks(uid, channel_id)

    async def run_virtual(ctx: dict, parsed: dict, settings: dict):
        if str(ctx.get("channel_id") or "").startswith("test-session:"):
            return await run_test_virtual(ctx, parsed, settings)
        return await _original_run_virtual(ctx, parsed, settings)

    async def run_real(ctx: dict, parsed: dict, settings: dict):
        if str(ctx.get("channel_id") or "").startswith("test-session:"):
            ctx = {**ctx, "real_enabled": False}
        return await _original_run_real(ctx, parsed, settings)

    async def run_plan(uid, key, gen, sp, settings, channel, origin):
        if str(key.get("channel_key") or "").startswith("test-session:"):
            return
        await _original_run_plan(uid, key, gen, sp, settings, channel, origin)

    async def notify_virtual(uid: str, sig_id: str, parsed: dict):
        if sig_id in _test_signals:
            return
        await _original_notify_virtual(uid, sig_id, parsed)

    async def run_plan_candle(uid, key, gen, sp, settings, channel, origin):
        if str(key.get("channel_key") or "").startswith("test-session:"):
            return
        await _original_run_plan_candle(uid, key, gen, sp, settings, channel, origin)

    async def remember_open_price(uid, key, sig_id, parsed):
        if str(key.get("channel_key") or "").startswith("test-session:"):
            return
        await _original_remember_open_price(uid, key, sig_id, parsed)

    focus.blocks = blocks
    engine.run_virtual = run_virtual
    engine.run_real = run_real
    engine.run_plan = run_plan
    engine.run_plan_candle = run_plan_candle
    engine.remember_open_price = remember_open_price
    engine.notify_virtual = notify_virtual
    _installed = True


async def _send_signals(uid: str, channel_id: str, messages: list[tuple[str, datetime]]) -> None:
    import engine

    for text, scheduled_at in messages:
        delay = (scheduled_at - datetime.now(scheduled_at.tzinfo)).total_seconds()
        if delay > 0:
            await asyncio.sleep(delay)
        captured_at = datetime.now(scheduled_at.tzinfo)
        result = await engine.process_signal(
            uid,
            text,
            channel_id,
            captured_at=captured_at.timestamp(),
            extra={"own_virtual_only": True},
        )
        if result.get("id"):
            _test_signals[result["id"]] = channel_id


async def run_test_virtual(ctx: dict, parsed: dict, settings: dict) -> None:
    import engine

    uid = ctx["uid"]
    channel_id = ctx["channel_id"]
    if parsed.get("overlap"):
        await engine.wait_source_trades(uid, parsed, "virtual")
    await engine.fire_wait(parsed)
    trade_index = _trade_counts.get(channel_id, 0)
    _trade_counts[channel_id] = trade_index + 1
    result = "win" if trade_index % 2 == 0 else "loss"
    balance = float(settings.get("virtual_start_balance") or 50000)
    payout = int(settings.get("virtual_payout") or 70)
    for strategy in STRATEGIES:
        amount = engine.calc_amount(strategy, settings, balance, 0)
        if parsed.get("overlap"):
            previous = await db.trades.find_one(
                {"user_id": uid, "signal_id": parsed["overlap"]["prev_signal_id"], "kind": "virtual",
                 "strategy": strategy, "test_session": True},
                {"_id": 0, "amount": 1, "result": 1},
            )
            if previous:
                # × multiplier only after the previous leg's LOSS; after its WIN the base stake (it used to multiply after every leg)
                amount = min(mg_rule.chain_stake(previous["amount"], mg_rule.row_result(previous), parsed["overlap"]["multiplier"], amount,
                                                 settings.get("draw_policy")), balance)
        trade = engine.base_trade(ctx, parsed, "virtual", strategy, amount, 0)
        profit = round(amount * payout / 100, 2) if result == "win" else -amount
        trade.update({"test_session": True, "status": "closed", "result": result, "profit": profit,
                      "payout": payout, "closed_at": iso(), "balance_after": None})
        await db.trades.insert_one(dict(trade))


async def _summary(uid: str, channel_id: str) -> str:
    rows = await db.trades.find(
        {"user_id": uid, "channel_id": channel_id, "kind": "virtual", "shadow": {"$ne": True}},
        {"_id": 0, "strategy": 1, "status": 1, "result": 1, "profit": 1},
    ).to_list(500)
    lines = ["🧪 Тестовая сессия завершена", "Синтетическая симуляция: ордера Pocket Option не выставлялись.",
             "Итоги виртуальной торговли по стратегиям:"]
    for strategy in STRATEGIES:
        trades = [row for row in rows if row.get("strategy") == strategy]
        settled = [row for row in trades if row.get("status") == "closed"]
        wins = sum(row.get("result") == "win" for row in settled)
        losses = sum(row.get("result") == "loss" for row in settled)
        profit = sum(float(row.get("profit") or 0) for row in settled)
        lines.append(
            f"• {STRATEGY_LABELS.get(strategy, strategy)}: {wins}W / {losses}L · прибыль {profit:+.2f}"
        )
    pending = sum(row.get("status") == "open" for row in rows)
    errors = sum(row.get("status") == "error" for row in rows)
    if pending or errors:
        lines.append(f"Не рассчитано: {pending} в ожидании, {errors} без результата.")
    if not rows:
        lines.append("Сигналы не создали виртуальных сделок.")
    return "\n".join(lines)


async def _wait_for_trades(uid: str, channel_id: str) -> None:
    for attempt in range(180):
        await asyncio.sleep(1)
        active_signals = await db.signals.count_documents(
            {"user_id": uid, "channel_id": channel_id, "status": {"$in": ["executing", "waiting"]},
             "parsed.is_signal": True}
        )
        active_trades = await db.trades.count_documents(
            {"user_id": uid, "channel_id": channel_id, "kind": "virtual", "status": "open", "shadow": {"$ne": True}}
        )
        if not active_signals and not active_trades and attempt >= 2:
            return


async def _remove_channel(uid: str, channel_id: str) -> None:
    settings = await get_settings(uid)
    channels = [c for c in settings.get("own_channels", []) if str(c.get("id")) != channel_id]
    if len(channels) != len(settings.get("own_channels", [])):
        await update_settings(uid, {"own_channels": channels})


async def run_test_session(uid: str) -> None:
    import engine

    settings = await get_settings(uid)
    timezone = settings.get("signal_tz") or "Europe/Moscow"
    channel_id = f"test-session:{uuid.uuid4().hex}"
    channel = {
        "id": channel_id,
        "title": "Тестовая сессия Goodtrade",
        "real": False,
        "mult": 1.0,
        "parse_mode": "session",
        "priority": "signal",
        "candle_sync": True,
        "preset_enabled": True,
        "preset": {"max_overlaps": 4},
    }
    channels = list(settings.get("own_channels", []))
    channels.append(channel)
    try:
        await update_settings(uid, {"own_channels": channels})
        _trade_counts[channel_id] = 0
        await _send_signals(uid, channel_id, _messages(timezone))
        await _wait_for_trades(uid, channel_id)
        await engine.send_tg(uid, await _summary(uid, channel_id), translate=False)
    except Exception:
        log.exception("Test session failed for %s", uid)
        try:
            await engine.send_tg(uid, "⚠️ Тестовая сессия завершилась с ошибкой. Проверьте журнал событий.", translate=False)
        except Exception:
            log.exception("Could not notify Telegram about failed test session for %s", uid)
    finally:
        try:
            await _remove_channel(uid, channel_id)
        except Exception:
            log.exception("Could not remove temporary test channel %s", channel_id)
        _trade_counts.pop(channel_id, None)
        for signal_id, owner in list(_test_signals.items()):
            if owner == channel_id:
                _test_signals.pop(signal_id, None)
        _running.discard(uid)


async def _background(uid: str) -> None:
    try:
        await run_test_session(uid)
    except Exception:
        log.exception("Test session could not start for %s", uid)
        _running.discard(uid)


@router.post("/test-session", status_code=202)
async def start_test_session(u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    if uid in _running:
        raise HTTPException(409, "Тестовая сессия уже запущена")
    _running.add(uid)
    task = asyncio.create_task(_background(uid))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return {"ok": True, "status": "started"}
