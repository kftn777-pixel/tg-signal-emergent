import asyncio
import os
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_session")
os.environ.setdefault("CORS_ORIGINS", "https://example.com")
os.environ.setdefault("JWT_SECRET", "test-secret")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import test_session
from session_parser import parse_report, parse_session


@pytest.mark.parametrize("tz", ["Europe/Moscow", "UTC"])
def test_generated_goodtrade_messages_use_future_msk_times_and_session_format(tz, monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, zone=None):
            return datetime(2026, 12, 31, 12, 0, tzinfo=zone)

    monkeypatch.setattr(test_session, "datetime", FixedDatetime)
    messages = test_session._messages(tz)
    pair, *rest = messages

    assert parse_session(pair[0]) == {"type": "pair", "asset": pair[0].split()[0].replace("/", ""), "otc": True}
    entries = [text for text, _ in rest if text.startswith("В ")]
    reports = [text for text, _ in rest if text in ("С первого раза", "Минус")]
    parsed_entries = [parse_session(text) for text in entries]
    assert len(entries) == 4
    assert len(reports) == 4
    assert all(p["type"] == "open" and p["plan_win"] and p["plan_loss"] for p in parsed_entries)
    assert all(p["time"] for p in parsed_entries)
    assert not parsed_entries[0].get("overlap")
    # overlap only after a «Минус» (index 1 reports a loss → entry 2 is the overlap); after «С первого раза» a new trade (02.01 fix)
    assert [bool(p.get("overlap")) for p in parsed_entries] == [False, False, True, False]
    assert parse_report("С первого раза")["result"] == "win"
    assert parse_report("Минус")["result"] == "loss"

    zone = ZoneInfo(tz)
    now = datetime.now(zone)
    signal_times = [captured_at for text, captured_at in rest if text.startswith("В ")]
    for text, captured_at in rest:
        if not text.startswith("В "):
            continue
        hour, minute = map(int, parse_session(text)["time"].split(":"))
        entry_at = captured_at.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if entry_at <= captured_at:
            entry_at += timedelta(days=1)
        assert 30 < (entry_at - captured_at).total_seconds() <= 120
    assert all(1 <= (later - earlier).total_seconds() / 60 <= 2 for earlier, later in zip(signal_times, signal_times[1:]))
    assert rest[-1][0] == "Закончим на сегодня"


@pytest.mark.asyncio
async def test_every_generated_message_uses_engine_and_forces_virtual_only(monkeypatch):
    calls = []

    async def process_signal(uid, text, chat_id, captured_at=None, extra=None):
        calls.append((uid, text, chat_id, captured_at, extra))
        return {"id": f"sig-{len(calls)}"}

    async def no_wait(_):
        return None

    monkeypatch.setattr(test_session.asyncio, "sleep", no_wait)
    monkeypatch.setitem(sys.modules, "engine", SimpleNamespace(process_signal=process_signal))
    messages = test_session._messages("Europe/Moscow")
    await test_session._send_signals("user-1", "test-session:abc", messages)

    assert len(calls) == len(messages)
    assert all(call[0] == "user-1" and call[2] == "test-session:abc" for call in calls)
    assert all(call[3] is not None for call in calls)
    assert all(call[4] == {"own_virtual_only": True} for call in calls)


@pytest.mark.asyncio
async def test_engine_never_enables_real_trading_for_test_session(monkeypatch):
    monkeypatch.setitem(sys.modules, "hub", SimpleNamespace(po_for=lambda uid: object(), tg_for=lambda uid: object()))
    import engine

    observed = {}
    settings = {
        "red_skip": False,
        "vol_reverse": False,
        "vol_stop_otc": False,
        "notify_virtual": False,
        "auto_disable_manual": False,
        "auto_disable_wr": 0,
        "signal_tz": "Europe/Moscow",
    }

    class Signals:
        async def find_one(self, *args, **kwargs):
            return {"own_virtual_only": True}

    async def no_result(*args, **kwargs):
        return None

    async def zero(*args, **kwargs):
        return 0

    async def check_context(ctx, *args, **kwargs):
        observed["real_enabled"] = ctx["real_enabled"]
        return None

    monkeypatch.setattr(engine, "db", SimpleNamespace(signals=Signals()))
    monkeypatch.setattr(engine, "get_settings", no_result)
    monkeypatch.setattr(engine, "sequential_wait", zero)
    monkeypatch.setattr(engine, "set_signal", no_result)
    monkeypatch.setattr(engine, "wait_entry", no_result)
    monkeypatch.setattr(engine, "po_for", lambda uid: object())
    monkeypatch.setattr(engine, "tag_vol", no_result)
    monkeypatch.setattr(engine, "run_virtual", no_result)
    monkeypatch.setattr(test_session, "run_test_virtual", no_result)
    monkeypatch.setattr(engine, "run_real", check_context)
    monkeypatch.setattr(engine, "sync_virtual_to_broker", no_result)
    monkeypatch.setattr(engine.volatility, "indicators", no_result)
    monkeypatch.setattr(engine, "get_settings", lambda uid: _settings(settings))

    channel = {"id": "test-session:abc", "title": "test", "real": True}
    await engine.execute(
        "user-1",
        "signal-1",
        {"asset": "EURUSD", "po_asset": "EURUSD_otc", "direction": "call", "expiry_seconds": 60},
        channel,
    )

    assert observed["real_enabled"] is False


async def _settings(value):
    return value


@pytest.mark.asyncio
async def test_summary_reports_settled_counts_and_profit_per_strategy(monkeypatch):
    rows = [
        {"strategy": "fixed", "status": "closed", "result": "win", "profit": 0.85},
        {"strategy": "fixed", "status": "closed", "result": "loss", "profit": -1},
        {"strategy": "percent", "status": "open", "result": None, "profit": None},
    ]

    class Cursor:
        async def to_list(self, limit):
            return rows

    class Trades:
        def find(self, query, projection):
            assert query["channel_id"] == "test-session:abc"
            assert query["kind"] == "virtual"
            return Cursor()

    monkeypatch.setattr(test_session, "db", SimpleNamespace(trades=Trades()))
    text = await test_session._summary("user-1", "test-session:abc")

    assert "Фиксированная: 1W / 1L · прибыль -0.15" in text
    assert "% от баланса: 0W / 0L · прибыль +0.00" in text
    assert "Не рассчитано: 1 в ожидании" in text


@pytest.mark.asyncio
async def test_test_virtual_trade_results_are_isolated_and_include_each_strategy(monkeypatch):
    import engine

    inserted = []
    trades = SimpleNamespace(
        count_documents=lambda query: _count_zero(),
        find_one=lambda *args, **kwargs: _no_previous(),
        insert_one=lambda row: _append_trade(inserted, row),
    )
    monkeypatch.setattr(test_session, "db", SimpleNamespace(trades=trades))
    monkeypatch.setattr(engine, "calc_amount", lambda strategy, settings, balance, step: 1.0)
    monkeypatch.setattr(engine, "base_trade", lambda ctx, parsed, kind, strategy, amount, step: {
        "user_id": ctx["uid"], "channel_id": ctx["channel_id"], "signal_id": ctx["sig_id"],
        "kind": kind, "strategy": strategy, "amount": amount, "status": "open",
    })

    await test_session.run_test_virtual(
        {"uid": "user-1", "channel_id": "test-session:abc", "sig_id": "signal-1"},
        {"direction": "call"},
        {"virtual_start_balance": 50000, "virtual_payout": 85},
    )

    assert [trade["strategy"] for trade in inserted] == test_session.STRATEGIES
    assert all(trade["status"] == "closed" and trade["test_session"] for trade in inserted)
    assert all(trade["result"] == "win" and trade["profit"] == 0.85 for trade in inserted)


async def _count_zero():
    return 0


async def _no_previous():
    return None


async def _append_trade(rows, trade):
    rows.append(trade)
    return None


@pytest.mark.asyncio
async def test_endpoint_starts_background_job_and_rejects_duplicate(monkeypatch):
    started = []

    async def run(uid):
        started.append(uid)
        test_session._running.discard(uid)

    monkeypatch.setattr(test_session, "run_test_session", run)
    test_session._running.clear()
    response = await test_session.start_test_session({"user_id": "user-1"})
    assert response == {"ok": True, "status": "started"}
    with pytest.raises(HTTPException) as error:
        await test_session.start_test_session({"user_id": "user-1"})
    assert getattr(error.value, "status_code", None) == 409
    await asyncio.gather(*list(test_session._tasks))
    assert started == ["user-1"]
    assert "user-1" not in test_session._running
    assert test_session.router.routes[0].path == "/api/test-session"


@pytest.mark.asyncio
async def test_background_session_sends_summary_and_removes_temporary_channel(monkeypatch):
    settings = {"signal_tz": "Europe/Moscow", "own_channels": []}
    updates = []
    sent = []

    async def get_settings(uid):
        return settings

    async def update_settings(uid, changes):
        settings.update(changes)
        updates.append(changes)

    async def send_signals(uid, channel_id, messages):
        assert len(messages) > 5

    async def summary(uid, channel_id):
        return "test results"

    async def send_tg(uid, text, translate=True):
        sent.append((uid, text, translate))

    async def no_wait(uid, channel_id):
        return None

    monkeypatch.setattr(test_session, "get_settings", get_settings)
    monkeypatch.setattr(test_session, "update_settings", update_settings)
    monkeypatch.setattr(test_session, "_send_signals", send_signals)
    monkeypatch.setattr(test_session, "_wait_for_trades", no_wait)
    monkeypatch.setattr(test_session, "_summary", summary)
    monkeypatch.setitem(sys.modules, "engine", SimpleNamespace(send_tg=send_tg))

    await test_session.run_test_session("user-1")

    assert len(updates) == 2
    assert updates[0]["own_channels"][0]["parse_mode"] == "session"
    assert updates[0]["own_channels"][0]["real"] is False
    assert updates[0]["own_channels"][0]["preset"]["max_overlaps"] == 4
    assert settings["own_channels"] == []
    assert sent == [("user-1", "test results", False)]
