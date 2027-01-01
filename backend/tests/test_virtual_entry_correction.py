"""Offline regressions for the channel correction control and virtual/PO execution paths."""
import ast
import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import List, Optional, Annotated
from unittest.mock import AsyncMock

import pytest
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "entry_correction_test")


def load_functions(filename, names, extra=None):
    if "run_virtual" in names:  # quote-family helpers run_virtual calls since 30.12 (no Yahoo for OTC, decided series settlement)
        names = set(names) | {"non_po_ok", "is_otc", "po_family", "decided_settlement", "leg_decision"}
        import result_guard  # 01.01: the last check before a closed virtual row is written
        extra = {"LEG_DECISIONS": {}, "LEG_DECISION_WAIT_S": 0, "NO_PO_OTC": "нет котировок Pocket Option для OTC", "result_guard": result_guard, **(extra or {})}
    tree = ast.parse((ROOT / filename).read_text())
    nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    ns = {"datetime": datetime, "timezone": timezone, "asyncio": asyncio, **(extra or {})}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), filename, "exec"), ns)
    return ns


class Cursor:
    def __init__(self, docs):
        self.docs = docs

    def sort(self, *a):
        return self

    def limit(self, *a):
        return self

    async def to_list(self, n):
        return self.docs[:n]


class Trades:
    def __init__(self, docs=None):
        self.docs = docs or []
        self.queries = []

    def find(self, query, *a):
        self.queries.append(query)
        return Cursor([r for r in self.docs if r.get("kind") == query.get("kind") and r.get("channel_id") == query.get("channel_id")])

    async def find_one(self, query, *a, **kw):
        return next((r for r in self.docs if all(r.get(k) == v for k, v in query.items() if not isinstance(v, dict))), None)

    async def insert_one(self, doc):
        self.docs.append(doc)

    async def update_one(self, query, update):
        for r in self.docs:
            if r.get("id") == query.get("id"):
                r.update(update["$set"])
                return


def run(coro):
    return asyncio.run(coro)


def test_api_accepts_signed_value_and_persists_auto(monkeypatch):
    import db
    server = ast.parse((ROOT / "server.py").read_text())
    model = next(n for n in server.body if isinstance(n, ast.ClassDef) and n.name == "ChannelItem")
    ns = {"BaseModel": BaseModel, "Optional": Optional, "List": List, "Annotated": Annotated, "Field": Field, "TimeRange": type("TimeRange", (BaseModel,), {"__annotations__": {"start": str, "end": str}})}
    exec(compile(ast.Module(body=[model], type_ignores=[]), "server.py", "exec"), ns)
    c = ns["ChannelItem"](id=1, entry_delay=True, entry_delay_s=-12, entry_delay_auto=True)
    assert c.model_dump(exclude_unset=True)["entry_delay_s"] == -12
    assert c.model_dump(exclude_unset=True)["entry_delay_auto"] is True
    own = ast.parse((ROOT / "ownsig.py").read_text())
    ns["OwnTimeRange"] = ns["TimeRange"]
    own_model = next(n for n in own.body if isinstance(n, ast.ClassDef) and n.name == "OwnChIn")
    exec(compile(ast.Module(body=[own_model], type_ignores=[]), "ownsig.py", "exec"), ns)
    assert ns["OwnChIn"](entry_delay_s=-4, entry_delay_auto=True).model_dump(exclude_unset=True)["entry_delay_auto"]
    stored = {}

    async def find_one(*a, **kw):
        return stored or None

    async def update_one(*a, **kw):
        stored.update(a[1]["$set"])

    monkeypatch.setattr(db, "db", SimpleNamespace(settings=SimpleNamespace(find_one=find_one, update_one=update_one), settings_log=SimpleNamespace(insert_many=AsyncMock())))
    run(db.update_settings("u", {"tg_channels": [c.model_dump(exclude_unset=True)]}))
    assert run(db.get_settings("u"))["tg_channels"][0]["entry_delay_s"] == -12


def test_correction_manual_auto_and_no_history():
    t = datetime.now(timezone.utc)
    docs = [{"kind": "pocket", "channel_id": 1, "opened_at": (t + timedelta(seconds=4)).isoformat(), "signal_id": "a"},
            {"kind": "pocket", "channel_id": 1, "opened_at": (t + timedelta(seconds=6)).isoformat(), "signal_id": "b"}]
    trades = Trades(docs)
    virtuals = {"a": {"virtual_reference_at": t.isoformat()}, "b": {"virtual_reference_at": t.isoformat()}}
    async def find_one(q, *a):
        return virtuals.get(q["signal_id"])
    trades.find_one = find_one
    ns = load_functions("engine.py", {"virtual_correction_s", "entry_delay_s"}, {"db": SimpleNamespace(trades=trades), "ENTRY_DELAY_MAX": 300})
    ch = {"id": 1, "entry_delay": True, "entry_delay_s": -8, "entry_delay_auto": False}
    assert run(ns["virtual_correction_s"]("u", ch)) == -8
    assert run(ns["entry_delay_s"]("u", ch)) == 0
    ch["entry_delay_auto"] = True
    assert run(ns["virtual_correction_s"]("u", ch)) == 5
    trades.docs.clear()
    assert run(ns["virtual_correction_s"]("u", ch)) == -8
    assert run(ns["virtual_correction_s"]("u", {**ch, "entry_delay": False})) == 0


def test_negative_virtual_uses_historical_price_and_shifted_close(monkeypatch):
    calls = []
    async def sleep(s):
        calls.append(("sleep", s))
    async def hist(uid, asset, ts):
        calls.append(("history", ts))
        return 1.05, "тики pocket-real"
    async def close(uid, p, ts, op, src):
        calls.append(("close", ts, src))
        return op, 1.06, src
    trades = Trades()
    accounts = SimpleNamespace(find_one=AsyncMock(return_value={"balance": 100, "mg_step": 0}), find_one_and_update=AsyncMock(return_value={"balance": 101}))
    price = SimpleNamespace(live_price=AsyncMock(return_value=(1.1, "pocket-real")), market_price=AsyncMock(), payout_now=AsyncMock(return_value=(80, "stub")), real_live_price=AsyncMock(return_value=(1.06, "pocket-real")))
    async def correction(uid, ch):
        return -5
    async def threshold(*a):
        return None
    monkeypatch.setitem(sys.modules, "real_shadow", SimpleNamespace(history_entry=hist))
    ns = load_functions("engine.py", {"run_virtual"}, {
        "db": SimpleNamespace(trades=trades, virtual_accounts=accounts), "asyncio": SimpleNamespace(sleep=sleep, create_task=asyncio.create_task),
        "time": SimpleNamespace(time=lambda: 1000.0), "iso": lambda: datetime.fromtimestamp(1000, timezone.utc).isoformat(),
        "prices": price, "virtual_correction_s": correction, "history_entry": hist, "virtual_close": close,
        "_vol_until": AsyncMock(return_value=None), "gate_branch": AsyncMock(return_value=True), "fire_wait": AsyncMock(),
        "volatility": SimpleNamespace(threshold=threshold, blocked_by=lambda *a: False),
        "STRATEGIES": ["fixed"], "calc_amount": lambda *a: 1, "base_trade": lambda *a: {"id": "v1", "amount": 1, "strategy": "fixed", "overlap": False, "direction": "call", "status": "open", "opened_at": datetime.fromtimestamp(1000, timezone.utc).isoformat()},
        "run_real_shadow": AsyncMock(), "demo_delay_average": AsyncMock(return_value=0), "outcome": lambda *a: "win", "next_mg_step": lambda *a: 0,
        "ReturnDocument": SimpleNamespace(AFTER=True), "virtual_corrected_close": close,
    })
    ctx = {"uid": "u", "ch": {"id": 1}, "mult": 1, "channel_id": 1}
    p = {"po_asset": "EURUSD", "asset": "EURUSD", "expiry_seconds": 60, "direction": "call"}
    run(ns["run_virtual"](ctx, p, {"mg_max_steps": 0}))
    assert ("history", 995.0) in calls
    assert ("sleep", 55) in calls
    assert trades.docs[0]["entry_correction_applied"] == -5
    assert trades.docs[0]["open_price"] == 1.05
    assert trades.docs[0]["open_price_source"] == "тики pocket-real"
    assert ("close", 995.0, "тики pocket-real") in calls


def test_shadow_uses_same_channel_correction_not_global():
    source = (ROOT / "real_shadow.py").read_text()
    assert "await engine.virtual_correction_s(uid, ctx.get(\"ch\"))" in source
    assert "real_shadow_corr_on\" or s.get(\"real_shadow_corr_auto" not in source


def test_broker_sync_keeps_corrected_virtual_outcome():
    # since 01.01 the broker sync rewrites no virtual row (corrected or not): the deal's result is kept beside it as broker_result
    source = (ROOT / "engine.py").read_text()
    body = source[source.index("async def sync_virtual_to_broker"):source.index("async def overlap_amount")]
    assert "broker_result" in body and '"result": res' not in body and "virtual_accounts" not in body


@pytest.mark.parametrize("correction,has_history,expected", [(-8, True, -8), (-8, False, 0), (6, True, 6)])
def test_virtual_correction_paths(monkeypatch, correction, has_history, expected):
    calls = []
    clock = [1000.0]

    async def sleep(s):
        calls.append(("sleep", s))
        clock[0] += s

    async def hist(*a):
        return (1.05, "тики pocket-real") if has_history else (None, None)

    async def close(*a):
        return 1.05, 1.06, "pocket-real"

    trades = Trades()
    accounts = SimpleNamespace(find_one=AsyncMock(return_value={"balance": 100, "mg_step": 0}), find_one_and_update=AsyncMock(return_value={"balance": 101}))
    price = SimpleNamespace(live_price=AsyncMock(return_value=(1.1, "pocket-demo")), real_live_price=AsyncMock(return_value=(1.2, "pocket-real")), market_price=AsyncMock(), payout_now=AsyncMock(return_value=(80, "stub")))
    monkeypatch.setitem(sys.modules, "real_shadow", SimpleNamespace(history_entry=hist))
    ns = load_functions("engine.py", {"run_virtual"}, {
        "db": SimpleNamespace(trades=trades, virtual_accounts=accounts), "asyncio": SimpleNamespace(sleep=sleep, create_task=asyncio.create_task),
        "time": SimpleNamespace(time=lambda: clock[0]), "iso": lambda: datetime.fromtimestamp(clock[0], timezone.utc).isoformat(),
        "prices": price, "virtual_correction_s": AsyncMock(return_value=correction), "virtual_close": close,
        "_vol_until": AsyncMock(), "gate_branch": AsyncMock(return_value=True), "fire_wait": AsyncMock(),
        "volatility": SimpleNamespace(threshold=AsyncMock(), blocked_by=lambda *a: False),
        "STRATEGIES": ["fixed"], "calc_amount": lambda *a: 1,
        "base_trade": lambda *a: {"id": "v1", "amount": 1, "strategy": "fixed", "overlap": False, "direction": "call", "opened_at": datetime.fromtimestamp(clock[0], timezone.utc).isoformat()},
        "run_real_shadow": AsyncMock(), "demo_delay_average": AsyncMock(return_value=0), "outcome": lambda *a: "win", "next_mg_step": lambda *a: 0,
        "ReturnDocument": SimpleNamespace(AFTER=True), "virtual_corrected_close": close,
    })
    run(ns["run_virtual"]({"uid": "u", "ch": {"id": 1}, "mult": 1, "channel_id": 1}, {"po_asset": "EURUSD", "asset": "EURUSD", "expiry_seconds": 60, "direction": "call"}, {"mg_max_steps": 0}))
    row = trades.docs[0]
    assert row["entry_correction_applied"] == expected
    assert row["virtual_reference_at"] == datetime.fromtimestamp(1000, timezone.utc).isoformat()
    if expected < 0:
        assert row["opened_at"] == datetime.fromtimestamp(992, timezone.utc).isoformat()
        assert row["open_price_source"] == "тики pocket-real"
        assert ("sleep", 52) in calls
    elif expected > 0:
        assert ("sleep", 6) in calls and ("sleep", 60) in calls
        assert row["open_price_source"] == "pocket-real"
    else:
        assert row["open_price_source"] == "pocket-demo"
        assert price.real_live_price.await_count == 0


def test_historical_entry_ticks_then_saved_candle(monkeypatch):
    import real_shadow
    class Real:
        account = "real"
        client = SimpleNamespace(ticks=AsyncMock(return_value=[(1700000000000, 1.25)]))
    real = Real()
    engine = SimpleNamespace(prices=SimpleNamespace(po_all=lambda uid: [real]))
    monkeypatch.setitem(sys.modules, "engine", engine)
    monkeypatch.setitem(sys.modules, "recon", SimpleNamespace(candles=AsyncMock(return_value={})))
    monkeypatch.setattr(real_shadow, "db", SimpleNamespace(po_candles=SimpleNamespace(find_one=AsyncMock(return_value={"o": 1.3}))))
    assert run(real_shadow.history_entry("u", "EURUSD", 1700000000)) == (1.25, "тики pocket-real (до секунды)")
    real.client.ticks = AsyncMock(return_value=[])
    assert run(real_shadow.history_entry("u", "EURUSD", 1700000000)) == (1.3, "сохранённые свечи PO (до минуты)")


def test_corrected_fallback_keeps_historical_open_price():
    price = SimpleNamespace(real_live_price=AsyncMock(return_value=(None, None)), live_price=AsyncMock(return_value=(None, None)))
    async def candles(*a):
        return 1.3, 1.4, "свечи pocket-real"
    ns = load_functions("engine.py", {"virtual_corrected_close"}, {"prices": price, "virtual_close": candles})
    assert run(ns["virtual_corrected_close"]("u", {"po_asset": "EURUSD"}, 1000, 1.25, "тики pocket-real")) == (1.25, 1.4, "свечи pocket-real")


@pytest.mark.parametrize("account,mode,correction", [
    ("demo", "regular", 2), ("real", "regular", 2),
    ("demo", "session", 2), ("real", "session", 2),
    ("demo", "overlap", 2), ("real", "overlap", 2),
    ("demo", "plan", 2), ("real", "plan", 2),
    ("demo", "dual", 2), ("demo", "prefetch", 2),
    ("demo", "session", -5),
])
def test_po_placement_waits_after_fire_for_every_route(monkeypatch, account, mode, correction):
    import contextlib
    events = []
    clock = [1000.0]
    async def sleep(seconds):
        events.append(("sleep", seconds))
        clock[0] += seconds
    async def fire(p):
        events.append(("fire", p.get("fire_at")))
        if p.get("fire_at"):
            clock[0] = p["fire_at"]
    async def place(po, p, amount, tid):
        events.append(("place", clock[0], amount, p["expiry_seconds"]))
        return "broker-id"
    async def none(*args, **kwargs):
        return None
    async def settings(*args):
        return {"auto_trade": True}
    class PO:
        connected = True
        error = None
        identity = None
        def __init__(self, name):
            self.account = name
        async def balance(self):
            return 100.0
        async def check_win(self, trade_id, timeout):
            events.append(("check", timeout))
            return {"result": "win", "profit": 1}
    po = PO(account)
    trades = Trades()
    async def find_one_trade(q, *a):
        return None
    trades.find_one = find_one_trade
    db = SimpleNamespace(trades=trades, users=SimpleNamespace(find_one=AsyncMock(return_value={"user_id": "u"})))
    acc = {"id": "bound", "name": "bound", "mg_step": 0} if mode == "session" else None
    monkeypatch.setitem(sys.modules, "poaccounts", SimpleNamespace(route=lambda *a: acc, apply=lambda s, a: s, connected=AsyncMock(return_value=po)))
    monkeypatch.setitem(sys.modules, "trade_reconcile", SimpleNamespace(pending_channel=AsyncMock(return_value=False), settlement=lambda *a: {"result": "win", "profit": 1}))
    monkeypatch.setitem(sys.modules, "journal", SimpleNamespace(schedule_block=none))
    @contextlib.asynccontextmanager
    async def lock(uid):
        yield
    monkeypatch.setitem(sys.modules, "placement_gate", SimpleNamespace(lock=lock, PlacementPaused=RuntimeError))
    ns = load_functions("engine.py", {"run_real"}, {
        "db": db, "get_settings": settings, "po_for": lambda *a: po, "access_info": lambda u: {"full_access": True},
        "check_streak": none, "block_active": lambda *a: None, "bypass": lambda *a: False, "daily_guard": none,
        "channel_guard": none, "manual": lambda *a: False, "gate_branch": AsyncMock(return_value=True), "entry_delay_s": AsyncMock(return_value=max(0, correction)),
        "wait_source_trades": none, "overlap_amount": AsyncMock(return_value=1), "calc_amount": lambda *a: 1,
        "fire_wait": fire, "set_signal": none, "place_any": place, "asyncio": SimpleNamespace(sleep=sleep, wait_for=lambda awaitable, timeout: awaitable),
        "time": SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0]),
        "base_trade": lambda *a: {"id": "p1", "status": "open", "opened_at": datetime.fromtimestamp(clock[0], timezone.utc).isoformat()},
        "iso": lambda: datetime.fromtimestamp(clock[0], timezone.utc).isoformat(),
        "volatility": SimpleNamespace(blocked_by=lambda *a: False, threshold=none), "notify_pocket": none,
        "next_mg_step": lambda *a: 0,
    })
    p = {"po_asset": "EURUSD", "asset": "EURUSD", "direction": "call", "expiry_seconds": 60}
    if mode == "overlap":
        p["overlap"] = {"prev_signal_id": "previous", "multiplier": 2, "depth": 1}
    if mode in ("session", "prefetch"):
        p["session"] = True
    if mode == "prefetch":
        p.update(fire_at=1010, gate_id="s1")
    if mode == "plan":
        p.update(candle_entry=True, fire_at=1010, session=True, gate_id="s1")
    s = {"auto_trade": True, "strategy": "fixed", "real_mg_step": 0, "fixed_amount": 1, "notify_pocket": False,
         "vol_filter": False, "po_dual": mode == "dual", "max_daily_loss": 100, "max_trades_per_day": 50}
    ctx = {"uid": "u", "sig_id": "s1", "channel_id": 1, "ch": {"id": 1, "title": "channel"},
           "real_enabled": True, "mult": 1, "vol_task": None}
    async def execute():
        ctx["vol_task"] = asyncio.create_task(none())
        return await ns["run_real"](ctx, p, s)
    assert run(execute()) is None
    fire_idx = next(i for i, e in enumerate(events) if e[0] == "fire")
    place_idx = next(i for i, e in enumerate(events) if e[0] == "place")
    assert place_idx > fire_idx
    expected = max(correction, 0)
    if expected:
        assert any(e[0] == "sleep" and e[1] == expected for e in events[fire_idx + 1:place_idx])
    else:
        assert not any(e[0] == "sleep" for e in events[fire_idx + 1:place_idx])
    placed = events[place_idx]
    assert placed[1] == (1010 if mode in ("plan", "prefetch") else 1000) + expected
    assert placed[3] == 60
    assert trades.docs[0]["entry_delay_applied"] == expected
    assert trades.docs[0]["opened_at"] == datetime.fromtimestamp(placed[1], timezone.utc).isoformat()
    assert trades.docs[0]["broker_placed_at"] == trades.docs[0]["opened_at"]


def test_auto_off_survives_reload_and_restores_manual_value(monkeypatch):
    import db
    stored = {}
    class Settings:
        async def find_one(self, *a, **kw):
            return dict(stored) if stored else None
        async def update_one(self, q, update, upsert=False):
            stored.update(update["$set"])
    monkeypatch.setattr(db, "db", SimpleNamespace(settings=Settings(), settings_log=SimpleNamespace(insert_many=AsyncMock())))
    server = ast.parse((ROOT / "server.py").read_text())
    model = next(n for n in server.body if isinstance(n, ast.ClassDef) and n.name == "ChannelItem")
    ns = {"BaseModel": BaseModel, "Optional": Optional, "List": List, "Annotated": Annotated, "Field": Field,
          "TimeRange": type("TimeRange", (BaseModel,), {"__annotations__": {"start": str, "end": str}})}
    exec(compile(ast.Module(body=[model], type_ignores=[]), "server.py", "exec"), ns)
    channel = ns["ChannelItem"](id=1, entry_delay=True, entry_delay_s=7, entry_delay_auto=True)
    run(db.update_settings("u", {"tg_channels": [channel.model_dump(exclude_unset=True)]}))
    assert run(db.get_settings("u"))["tg_channels"][0]["entry_delay_auto"] is True
    off = ns["ChannelItem"](id=1, entry_delay_auto=False).model_dump(exclude_unset=True)
    assert off["entry_delay_auto"] is False
    previous = run(db.get_settings("u"))["tg_channels"][0]
    run(db.update_settings("u", {"tg_channels": [{**previous, **off}]}))
    reloaded = run(db.get_settings("u"))["tg_channels"][0]
    assert reloaded["entry_delay_auto"] is False
    assert reloaded["entry_delay_s"] == 7
    correction = load_functions("engine.py", {"virtual_correction_s", "entry_delay_s"},
                                {"db": SimpleNamespace(trades=Trades()), "ENTRY_DELAY_MAX": 300})
    assert run(correction["virtual_correction_s"]("u", reloaded)) == 7
    assert run(correction["entry_delay_s"]("u", reloaded)) == 7
