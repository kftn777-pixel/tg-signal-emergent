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
    source = (ROOT / "engine.py").read_text()
    assert '"entry_correction_applied": {"$in": [None, 0]}' in source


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
