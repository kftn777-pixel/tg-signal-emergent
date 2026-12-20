"""«ТОРГОВАТЬ ПО ГРАФИКУ»: offline tests with stubbed Pocket Option, Telegram and Mongo (mongomock)."""
import ast
import asyncio
import contextlib
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "chart_trade_test")
os.environ.setdefault("JWT_SECRET", "test-secret")

import chart_trade  # noqa: E402


def run(coro):
    return asyncio.run(coro)


def load_run_real(extra):
    tree = ast.parse((ROOT / "engine.py").read_text())
    nodes = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_real"]
    ns = {"datetime": datetime, "timezone": timezone, **extra}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "engine.py", "exec"), ns)
    return ns["run_real"]


class PO:
    connected = True
    error = None
    identity = None

    def __init__(self, account):
        self.account = account

    async def balance(self):
        return 100.0

    async def check_win(self, trade_id, timeout):
        return {"result": "win", "profit": 0.85}


class Harness:
    """Unmodified engine.run_real wrapped by chart_trade; every signal filter would block, every safety check passes unless flipped."""

    def __init__(self, monkeypatch, *, chart_on=True, armed=None, account="demo", auto_trade=True, daily=None, loss_block=None, acc=None):
        self.mdb = AsyncMongoMockClient()["chart_trade_test"]
        run(self.mdb.users.insert_one({"user_id": "u"}))
        monkeypatch.setattr(chart_trade, "db", self.mdb)
        self.po = PO(account)
        self.placed = []
        self.connect_calls = []
        self.calc_calls = []
        self.settings = {"auto_trade": auto_trade, "strategy": "fixed", "real_mg_step": 0, "fixed_amount": 7, "notify_pocket": False,
                         "vol_filter": True, "trade_windows_on": True, "trade_windows": [{"start": "00:00", "end": "00:01"}],
                         "max_daily_loss": 50, "max_trades_per_day": 20, "mg_max_steps": 3, "mg_multiplier": 2,
                         "chart_trade": {"on": chart_on, "armed_at": "2026-12-20T00:00:00+00:00", "accounts": armed if armed is not None else {"main": account}}}

        async def settings(*a):
            return dict(self.settings)

        async def none(*a, **kw):
            return None

        async def daily_guard(*a):
            return daily

        async def place(po, p, amount, tid):
            self.placed.append((po.account, p["po_asset"], p["direction"], p["expiry_seconds"], amount))
            return f"broker-{len(self.placed)}"

        async def connected(uid, a):
            self.connect_calls.append(a)
            return self.po

        def calc_amount(strategy, s, balance, step):
            self.calc_calls.append(strategy)
            return s["fixed_amount"]

        self.snap = AsyncMock(return_value={"p_loss": 99, "why": "stub"})
        self.vol_until = AsyncMock(return_value={"bbw": 9})
        self.schedule = AsyncMock(return_value="вне расписания канала")

        @contextlib.asynccontextmanager
        async def lock(uid):
            yield

        monkeypatch.setattr(chart_trade, "get_settings", settings)
        monkeypatch.setitem(sys.modules, "poaccounts", SimpleNamespace(route=lambda *a: acc, apply=lambda s, a: s, connected=connected, set_step=AsyncMock()))
        monkeypatch.setitem(sys.modules, "trade_reconcile", SimpleNamespace(pending_channel=AsyncMock(return_value=False), settlement=lambda r, t: {"result": "win", "profit": 0.85}))
        monkeypatch.setitem(sys.modules, "journal", SimpleNamespace(schedule_block=self.schedule, in_trade_windows=lambda s: False))
        monkeypatch.setitem(sys.modules, "placement_gate", SimpleNamespace(lock=lock, PlacementPaused=RuntimeError))
        n = [0]

        def base_trade(ctx, p, kind, st, amount, step):
            n[0] += 1
            return {"id": f"t-{n[0]}", "user_id": "u", "kind": kind, "signal_id": ctx["sig_id"], "strategy": st, "channel_id": ctx["channel_id"],
                    "asset": p["po_asset"], "direction": p["direction"], "expiry": p["expiry_seconds"], "amount": amount, "status": "open"}

        ns = {
            "db": self.mdb, "get_settings": settings, "update_settings": none, "po_for": lambda *a: self.po, "access_info": lambda u: {"full_access": True},
            "check_streak": none, "block_active": lambda *a: loss_block, "bypass": lambda s, k: bool((s.get("trade_bypass") or {}).get(k)), "daily_guard": daily_guard,
            "channel_guard": none, "manual": lambda *a: False, "gate_branch": AsyncMock(return_value=True), "entry_delay_s": AsyncMock(return_value=0),
            "wait_source_trades": none, "overlap_amount": AsyncMock(return_value=None), "calc_amount": calc_amount,
            "fire_wait": none, "set_signal": none, "place_any": chart_trade.wrap_place_any(place), "snap_check": self.snap, "_vol_until": self.vol_until,
            "asyncio": SimpleNamespace(sleep=none, wait_for=lambda aw, timeout: aw, create_task=lambda c: c.close()),
            "time": SimpleNamespace(monotonic=lambda: 0.0, time=lambda: 0.0), "base_trade": base_trade,
            "iso": lambda: "2026-12-20T10:00:00+00:00",
            "volatility": SimpleNamespace(blocked_by=lambda *a: {"blocked": True}, threshold=AsyncMock(return_value=1)), "notify_pocket": none,
            "next_mg_step": lambda *a: 0,
        }
        self.run_real = chart_trade.wrap_run_real(load_run_real(ns))

    def trades(self):
        return run(self.mdb.trades.find({"kind": "pocket"}, {"_id": 0}).to_list(50))

    def ctx(self, sig="sig-1", **kw):
        ch = {"id": 1, "title": "Goodtrade", "real": False, "blocked_assets": ["EURUSD_otc"], "snap_guard": True, "schedule": "custom"}
        base = {"uid": "u", "sig_id": sig, "channel_id": 1, "ch": ch, "real_enabled": False, "mult": 1.0, "channel": "Goodtrade"}
        base.update(kw)
        return base

    async def call(self, ctx, p=None):
        async def vol():
            return {"bbw": 9}
        ctx["vol_task"] = asyncio.ensure_future(vol())
        p = p or {"po_asset": "EURUSD_otc", "asset": "EURUSD", "direction": "put", "expiry_seconds": 60}
        return await self.run_real(ctx, dict(p), dict(self.settings))


def test_chart_mode_bypasses_signal_filters_and_keeps_chart_bet(monkeypatch):
    h = Harness(monkeypatch)
    assert run(h.call(h.ctx())) is None
    assert h.placed == [("demo", "EURUSD_otc", "put", 60, 7)]  # same pair/direction/expiry as the chart bet, stake of the bot strategy
    assert h.calc_calls == ["fixed"]
    t = h.trades()[0]
    assert t["source"] == "chart_button" and t["chart_bet_id"] == "sig-1"
    assert set(t["chart_bypassed"]) == {"channel_pause", "blocked_assets", "schedule", "trade_windows", "volatility", "snapshot"}
    assert t["account"] == "demo" and t["strategy"] == "fixed" and t["status"] == "closed"
    h.snap.assert_not_awaited()
    h.vol_until.assert_not_awaited()


def test_without_chart_mode_filters_still_block(monkeypatch):
    h = Harness(monkeypatch, chart_on=False)
    assert run(h.call(h.ctx())) == "Pocket Option: ставки для этого канала выключены"
    r = run(h.call(h.ctx(real_enabled=True, ch={"id": 1, "title": "x", "schedule": "custom"})))
    assert r == "Pocket Option: вне расписания канала"
    assert h.placed == [] and h.trades() == []


@pytest.mark.parametrize("kw, reason", [
    ({"daily": "достигнут дневной лимит убытка"}, "Pocket Option: достигнут дневной лимит убытка"),
    ({"auto_trade": False}, "Pocket Option: автоторговля выключена"),
    ({"loss_block": {"n": 3, "title": "Goodtrade", "hours": 24, "unlocked": []}}, "все каналы на паузе"),
])
def test_chart_mode_keeps_safety_kill_switches(monkeypatch, kw, reason):
    h = Harness(monkeypatch, **kw)
    assert reason in run(h.call(h.ctx()))
    assert h.placed == []


def test_chart_mode_never_switches_account(monkeypatch):
    h = Harness(monkeypatch, account="real", armed={"main": "demo"})
    r = run(h.call(h.ctx()))
    assert "сейчас REAL, а подтверждён DEMO" in r
    assert h.placed == [] and h.po.account == "real" and h.connect_calls == []
    assert h.trades()[0]["status"] == "skipped" and h.trades()[0]["source"] == "chart_button"


def test_mode_switched_off_before_entry_places_nothing(monkeypatch):
    h = Harness(monkeypatch)
    original = chart_trade.get_settings
    calls = [0]

    async def flip(uid):
        calls[0] += 1
        s = await original(uid)
        if calls[0] > 1:
            s["chart_trade"] = {**s["chart_trade"], "on": False}
        return s

    monkeypatch.setattr(chart_trade, "get_settings", flip)
    assert "выключена до входа" in run(h.call(h.ctx()))
    assert h.placed == []


def test_routed_account_needs_its_own_confirmation(monkeypatch):
    acc = {"id": "acc-2", "name": "Второй", "account": "real", "mg_step": 0}
    h = Harness(monkeypatch, account="real", armed={"main": "demo"}, acc=acc)
    assert "счёт «Второй» сейчас REAL, а подтверждён не подтверждён" in run(h.call(h.ctx()))
    h2 = Harness(monkeypatch, account="real", armed={"main": "demo", "acc-2": "real"}, acc=acc)
    assert run(h2.call(h2.ctx())) is None
    assert h2.placed[0][0] == "real" and h2.connect_calls == [acc]


def test_same_chart_bet_is_placed_once(monkeypatch):
    h = Harness(monkeypatch)
    assert run(h.call(h.ctx("sig-7"))) is None
    assert run(h.call(h.ctx("sig-7"))) == "Pocket Option: " + chart_trade.DUPLICATE
    assert len(h.placed) == 1
    assert run(h.call(h.ctx("sig-8"))) is None
    assert len(h.placed) == 2


def test_test_session_and_virtual_only_signals_never_reach_broker(monkeypatch):
    h = Harness(monkeypatch)
    assert run(h.call(h.ctx(channel_id="test-session:abc"))) == "Pocket Option: ставки для этого канала выключены"
    run(h.mdb.signals.insert_one({"id": "own-1", "own_virtual_only": True}))
    assert run(h.call(h.ctx("own-1"))) == "Pocket Option: ставки для этого канала выключены"
    assert h.placed == [] and h.trades() == []


def test_install_wraps_engine_once_and_engine_is_untouched(monkeypatch):
    async def run_real(ctx, p, s):
        return "orig"

    async def place_any(po, p, amount, tid):
        return "orig"

    fake = SimpleNamespace(run_real=run_real, place_any=place_any)
    monkeypatch.setitem(sys.modules, "engine", fake)
    chart_trade.install()
    wrapped = fake.run_real
    chart_trade.install()
    assert fake.run_real is wrapped and wrapped.chart_trade and fake.place_any.chart_trade
    assert "chart_trade.install()" in (ROOT / "focus.py").read_text()
    assert "chart_trade" not in (ROOT / "engine.py").read_text()


class Switch:
    def __init__(self, monkeypatch, settings, account="demo", connected=True):
        self.mdb = AsyncMongoMockClient()["chart_trade_test"]
        monkeypatch.setattr(chart_trade, "db", self.mdb)
        self.settings = settings
        self.events = []

        async def get_settings(uid):
            return dict(self.settings)

        async def update_settings(uid, fields):
            self.settings.update(fields)

        async def event(*a):
            self.events.append(a)

        monkeypatch.setattr(chart_trade, "get_settings", get_settings)
        monkeypatch.setattr(chart_trade, "update_settings", update_settings)
        monkeypatch.setitem(sys.modules, "elog", SimpleNamespace(event=event))
        monkeypatch.setitem(sys.modules, "hub", SimpleNamespace(po_for=lambda uid: SimpleNamespace(account=account if connected else None, connected=connected)))

    def post(self, **body):
        return run(chart_trade.switch(chart_trade.ChartTradeIn(**body), {"user_id": "u"}))


BASE = {"auto_trade": True, "strategy": "martingale", "po_account": "demo", "fixed_amount": 1, "mg_base": 2, "mg_multiplier": 2.2, "mg_max_steps": 3,
        "max_daily_loss": 50, "max_trades_per_day": 20}


def test_confirmation_payload_lists_account_strategy_and_chart_bets(monkeypatch):
    sw = Switch(monkeypatch, {**BASE, "po_accounts": [{"id": "a2", "name": "Второй", "account": "real", "ssid": "x", "channels": ["5"]}]}, account="real")
    run(sw.mdb.trades.insert_many([
        {"user_id": "u", "kind": "virtual", "strategy": "fixed", "signal_id": "s1", "asset": "EURUSD_otc", "direction": "call", "expiry": 60, "opened_at": "2026-12-20T09:00:00", "status": "closed"},
        {"user_id": "u", "kind": "virtual", "strategy": "percent", "signal_id": "s1", "asset": "EURUSD_otc", "direction": "call", "expiry": 60, "opened_at": "2026-12-20T09:00:00", "status": "closed"},
        {"user_id": "u", "kind": "virtual", "strategy": "fixed", "signal_id": "s2", "asset": "GBPUSD_otc", "direction": "put", "expiry": 120, "opened_at": "2026-12-20T09:05:00", "status": "open"},
        {"user_id": "u", "kind": "virtual", "strategy": "real_shadow", "shadow": True, "signal_id": "s2", "asset": "GBPUSD_otc", "direction": "put", "expiry": 120, "opened_at": "2026-12-20T09:05:00", "status": "open"},
    ]))
    v = run(chart_trade.view("u"))
    assert v["on"] is False
    assert v["accounts"] == [{"key": "main", "name": "Основной счёт", "account": "real", "connected": True},
                             {"key": "a2", "name": "Второй", "account": "real", "connected": None}]
    assert v["strategy"] == "martingale" and v["stake"]["mg_base"] == 2 and v["stake"]["mg_max_steps"] == 3
    assert [(b["id"], b["asset"], b["direction"], b["expiry"]) for b in v["chart_bets"]] == [("s2", "GBPUSD_otc", "put", 120), ("s1", "EURUSD_otc", "call", 60)]
    assert v["open_bets"] == 1
    assert "фильтр волатильности" in v["bypassed"] and "дневной лимит сделок и убытка" in v["kept"]


def test_switch_requires_exact_confirmed_accounts_and_is_idempotent(monkeypatch):
    sw = Switch(monkeypatch, dict(BASE))
    with pytest.raises(HTTPException) as e:
        sw.post(on=True, accounts={"main": "real"})
    assert e.value.status_code == 409 and "chart_trade" not in sw.settings
    with pytest.raises(HTTPException):
        sw.post(on=True)
    v = sw.post(on=True, accounts={"main": "demo"})
    assert v["on"] and sw.settings["chart_trade"]["accounts"] == {"main": "demo"}
    armed_at = sw.settings["chart_trade"]["armed_at"]
    sw.post(on=True, accounts={"main": "demo"})  # double click / re-press
    assert sw.settings["chart_trade"]["armed_at"] == armed_at and len(sw.events) == 1
    assert sw.settings["po_account"] == "demo" and sw.settings["auto_trade"] is True and sw.settings["strategy"] == "martingale"
    v = sw.post(on=False)
    assert v["on"] is False and sw.settings["chart_trade"]["on"] is False


def test_switch_refuses_when_auto_trade_off(monkeypatch):
    sw = Switch(monkeypatch, {**BASE, "auto_trade": False})
    with pytest.raises(HTTPException) as e:
        sw.post(on=True, accounts={"main": "demo"})
    assert e.value.status_code == 400 and sw.settings["auto_trade"] is False


def test_results_show_sent_and_skipped_with_reasons(monkeypatch):
    sw = Switch(monkeypatch, {**BASE, "chart_trade": {"on": True, "armed_at": "2026-12-20T09:00:00", "accounts": {"main": "demo"}}})
    run(sw.mdb.trades.insert_many([
        {"user_id": "u", "kind": "virtual", "strategy": "fixed", "signal_id": "s1", "asset": "EURUSD_otc", "direction": "call", "expiry": 60, "opened_at": "2026-12-20T09:01:00", "status": "closed"},
        {"user_id": "u", "kind": "virtual", "strategy": "fixed", "signal_id": "s2", "asset": "GBPUSD_otc", "direction": "put", "expiry": 60, "opened_at": "2026-12-20T09:02:00", "status": "closed"},
        {"user_id": "u", "kind": "virtual", "strategy": "fixed", "signal_id": "old", "asset": "AUDUSD", "direction": "put", "expiry": 60, "opened_at": "2026-12-20T08:00:00", "status": "closed"},
        {"user_id": "u", "kind": "pocket", "signal_id": "s1", "source": "chart_button", "chart_bet_id": "s1", "account": "demo", "amount": 2, "strategy": "martingale",
         "status": "closed", "result": "win", "chart_bypassed": ["schedule"]},
    ]))
    run(sw.mdb.signals.insert_one({"user_id": "u", "id": "s2", "status": "done", "note": "Pocket Option: достигнут дневной лимит убытка"}))
    res = {r["id"]: r for r in run(chart_trade.view("u"))["results"]}
    assert set(res) == {"s1", "s2"}
    assert res["s1"]["outcome"] == "sent" and res["s1"]["account"] == "demo" and res["s1"]["bypassed"] == ["расписание канала"]
    assert res["s2"]["outcome"] == "skipped" and res["s2"]["reason"] == "Pocket Option: достигнут дневной лимит убытка"


def test_router_is_mounted_through_focus():
    src = (ROOT / "focus.py").read_text()
    assert "router.routes.extend(chart_trade.router.routes)" in src
    assert {r.path for r in chart_trade.router.routes} == {"/api/chart-trade"}
