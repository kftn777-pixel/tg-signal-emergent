"""Канал «только виртуально» (channel.virtual_only): no Pocket Option bet — DEMO or REAL — is reachable for its signals.

A full real Goodtrade session (28.12, GBP/USD OTC: start card, plans, overlaps ×2.5, series) is replayed through the real
engine.process_signal → handle_session / gt_start / run_plan_candle / execute / run_virtual / run_real on a virtual clock,
with auto-trade ON, mirror-virtual ON and confirmed on a REAL account and «ТОРГОВАТЬ ПО ГРАФИКУ» armed. The same replay
without the flag places bets (control), so the zero below is not a harness artefact.
"""
import ast
import asyncio
import types
from datetime import datetime

import pytest

from test_goodtrade_session_chain import CH_ID, MSK, UID, seed, sim  # noqa: F401  (sets env + stubs before engine)
import test_goodtrade_first_entry as tgfe  # noqa: E402
from test_goodtrade_overlaps_1228 import MOVES_1228, SESSION_1228  # noqa: E402
import chart_trade  # noqa: E402
import db as dbmod  # noqa: E402
import engine  # noqa: E402
import mirror_virtual  # noqa: E402
import virtual_channel  # noqa: E402
from placement_gate import PlacementPaused  # noqa: E402

REAL_KEY = "real:acc-1:True"
LIVE = {"auto_trade": True, "mirror_virtual": True, "mirror_virtual_account": REAL_KEY, "mirror_virtual_real_ok": REAL_KEY,
        "chart_trade": {"on": True, "armed_at": "2026-12-20T13:34:27+00:00", "accounts": {"main": "real"}}}


def installed(monkeypatch):
    """Install the production hooks (focus.py order: chart_trade first, virtual_channel outermost) and undo them after the test."""
    import sys
    # another test of the same worker may have left a stub in sys.modules; the engine's own lazy imports (gt_start…) need the real one
    monkeypatch.setitem(sys.modules, "engine", engine)
    monkeypatch.setitem(sys.modules, "db", dbmod)
    for mod, name in ((engine, "process_signal"), (engine, "run_real"), (engine, "place_any"), (mirror_virtual, "virtual_only"),
                      (chart_trade, "applies")):
        monkeypatch.setattr(mod, name, getattr(mod, name))
    # the module objects imported above (another test may later swap sys.modules["engine"] for a stub)
    if not getattr(engine.run_real, "chart_trade", False):
        engine.run_real = chart_trade.wrap_run_real(engine.run_real)
    if not getattr(engine.place_any, "chart_trade", False):
        engine.place_any = chart_trade.wrap_place_any(engine.place_any)
    virtual_channel.install_into(engine, None, mirror_virtual, chart_trade)


def real_account(sim):
    sim.po.is_demo, sim.po.account = False, "real"


DEMO_KEY = "demo:acc-1:True"
LIVE_DEMO = {**LIVE, "mirror_virtual_account": DEMO_KEY, "mirror_virtual_real_ok": None,
             "chart_trade": {**LIVE["chart_trade"], "accounts": {"main": "demo"}}}


def replay(sim, monkeypatch, flag: bool, account: str = "real"):
    installed(monkeypatch)
    if account == "real":
        real_account(sim)
    monkeypatch.setattr(tgfe, "CH", {**tgfe.CH, "virtual_only": True} if flag else dict(tgfe.CH))
    return tgfe.run_session(sim, monkeypatch, SESSION_1228, MOVES_1228, "2026-12-28", "14:09", settings=LIVE if account == "real" else LIVE_DEMO)


@pytest.mark.parametrize("account", ["real", "demo"])
def test_flagged_goodtrade_session_places_no_pocket_bet_but_trades_virtually(sim, monkeypatch, account):
    r = replay(sim, monkeypatch, flag=True, account=account)
    assert sim.po.placed == [], r.dump
    assert not [t for t in r.trades if t["kind"] == "pocket"], r.dump  # no PO row at all (mirror / chart / plan / series)
    virt = tgfe.virt(r)
    assert len(virt) >= 6, r.dump  # the session itself is still traded virtually: first entry, plan entries, overlaps
    assert any(t.get("overlap") for t in virt), r.dump
    plans = [d for d in r.docs.values() if d["text"].startswith("[план")]
    assert plans and all(virtual_channel.NOTE in (d.get("note") or "") for d in plans if d["status"] == "done"), r.dump
    originals = [r.docs[i] for i in r.ids]
    assert all(d.get("own_virtual_only") and d.get("virtual_only_channel") for d in originals), r.dump


@pytest.mark.parametrize("account", ["real", "demo"])
def test_same_session_without_flag_does_bet_control(sim, monkeypatch, account):
    r = replay(sim, monkeypatch, flag=False, account=account)
    assert sim.po.placed, r.dump  # mirror/chart/plan paths are live in this harness
    assert {b["direction"] for b in sim.po.placed} <= {"call", "put"}


def ctx(sig_id="s1", ch=None, channel_id=CH_ID):
    return {"uid": UID, "sig_id": sig_id, "channel_id": channel_id, "ch": ch, "channel": "T", "real_enabled": True, "virtual_only": False,
            "mult": 1.0}


def parsed():
    return {"is_signal": True, "asset": "EURCHF", "otc": True, "po_asset": "EURCHF_otc", "direction": "put", "expiry_seconds": 60}


async def seed_flag(sim, flag=True, **over):
    await seed(sim, ch_over={"virtual_only": flag, "session_auto": True}, **{**LIVE, **over})


def test_run_real_refuses_before_any_account_logic(sim, monkeypatch):
    installed(monkeypatch)
    real_account(sim)
    called = []

    async def go():
        await seed_flag(sim)
        await sim.db.signals.insert_one({"id": "s1", "user_id": UID, "channel_id": CH_ID})
        s = await dbmod.get_settings(UID)
        ch = engine.channel_meta(s, CH_ID)
        orig = mirror_virtual.applies

        async def spy(*a, **kw):
            called.append(1)
            return await orig(*a, **kw)
        monkeypatch.setattr(mirror_virtual, "applies", spy)
        # stale channel meta without the flag (flag switched on mid-session): fresh settings still win
        out = [await engine.run_real(ctx(ch=ch), parsed(), s), await engine.run_real(ctx(ch={**ch, "virtual_only": False}), parsed(), s),
               await engine.run_real(ctx(ch=None), parsed(), s)]
        return out, await sim.db.trades.count_documents({"kind": "pocket"})

    out, n = asyncio.run(go())
    assert out == [virtual_channel.NOTE] * 3 and n == 0 and not called and sim.po.placed == []


def test_place_any_is_refused_for_a_flagged_channel_trade(sim, monkeypatch):
    installed(monkeypatch)

    async def go():
        await seed_flag(sim)
        await sim.db.trades.insert_one({"id": "t1", "user_id": UID, "channel_id": CH_ID, "signal_id": "x", "kind": "pocket"})
        await sim.db.trades.insert_one({"id": "t2", "user_id": UID, "channel_id": 777, "signal_id": "y", "kind": "pocket"})
        await sim.db.signals.insert_one({"id": "y", "user_id": UID, "virtual_only_channel": True})
        res = []
        for tid in ("t1", "t2"):
            try:
                await engine.place_any(sim.po, parsed(), 5.0, tid)
                res.append("placed")
            except PlacementPaused as e:
                res.append(str(e))
        return res

    assert asyncio.run(go()) == [virtual_channel.NOTE, virtual_channel.NOTE] and sim.po.placed == []


def test_mirror_and_chart_never_apply_to_a_flagged_channel(sim, monkeypatch):
    installed(monkeypatch)

    async def go():
        await seed_flag(sim)
        return await dbmod.get_settings(UID)

    s = asyncio.run(go())
    ch = engine.channel_meta(s, CH_ID)
    assert mirror_virtual.virtual_only(ctx(ch=ch)) is True
    assert chart_trade.applies(s, ctx(ch=ch)) is False and chart_trade.applies(s, ctx(ch=None)) is False
    other = ctx(ch={"id": 5, "title": "GOODTRADE"}, channel_id=5)
    assert mirror_virtual.virtual_only(other) is False and chart_trade.applies(s, other) is True


def test_unflagged_channel_unchanged(sim, monkeypatch):
    """Flag off (default and explicit false): run_real goes on to the normal path and bets as before."""
    installed(monkeypatch)

    async def go():
        await seed_flag(sim, flag=False, chart_trade={"on": False}, mirror_virtual=False)
        s = await dbmod.get_settings(UID)
        ch = engine.channel_meta(s, CH_ID)
        return await virtual_channel.ctx_blocked(ctx(ch=ch)), await virtual_channel.is_virtual(UID, CH_ID), virtual_channel.flagged({})

    assert asyncio.run(go()) == (False, False, False)


def test_api_sets_one_field_and_false_round_trips(sim, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import auth
    import elog

    async def noop(*a, **kw):
        return None
    monkeypatch.setattr(elog, "event", noop)
    asyncio.run(seed(sim, ch_over={"session_auto": False, "bot_listen": True}))
    app = FastAPI()
    app.include_router(virtual_channel.router)
    app.dependency_overrides[auth.get_current_user] = lambda: {"user_id": UID}
    before = asyncio.run(dbmod.get_settings(UID))["tg_channels"][0]
    with TestClient(app) as c:
        assert c.put("/api/channels/virtual-only", json={"channel_id": str(CH_ID), "enabled": True}).json()["virtual_only"] is True
        assert c.get("/api/channels/virtual-only").json()["channels"][0]["virtual_only"] is True
        after = asyncio.run(dbmod.get_settings(UID))["tg_channels"][0]
        assert after == {**before, "virtual_only": True}  # nothing else touched
        assert c.put("/api/channels/virtual-only", json={"channel_id": str(CH_ID), "enabled": False}).json()["virtual_only"] is False
        assert asyncio.run(dbmod.get_settings(UID))["tg_channels"][0]["virtual_only"] is False
        assert c.put("/api/channels/virtual-only", json={"channel_id": "-100", "enabled": True}).status_code == 404


def test_channels_api_model_round_trips_the_flag():
    """PUT /api/telegram/channels (server.ChannelItem + merge with the stored channel) keeps true, sets false, defaults false."""
    from pathlib import Path
    from typing import Annotated, List, Optional
    from pydantic import BaseModel, Field
    src = (Path(__file__).resolve().parents[1] / "server.py").read_text()
    tree = ast.parse(src)
    ns = {"BaseModel": BaseModel, "Optional": Optional, "Field": Field, "List": List, "Annotated": Annotated}
    for name in ("TimeRange", "ChannelItem"):
        node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name)
        exec(compile(ast.Module(body=[node], type_ignores=[]), "server.py", "exec"), ns)
    fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "tg_channels")
    assert "**c.model_dump(), **old.get(c.id, {}), **c.model_dump(exclude_unset=True)" in ast.get_source_segment(src, fn)
    Item = ns["ChannelItem"]

    def merge(old, body):
        c = Item(**body)
        return {**c.model_dump(), **old, **c.model_dump(exclude_unset=True)}
    old = {"id": CH_ID, "title": "Му 1st Signal Channel", "virtual_only": True}
    assert Item(id=1).virtual_only is False
    assert merge(old, {"id": CH_ID})["virtual_only"] is True  # UI save without the field keeps it
    assert merge(old, {"id": CH_ID, "virtual_only": False})["virtual_only"] is False
    assert merge({}, {"id": CH_ID, "virtual_only": True})["virtual_only"] is True


def test_installed_from_focus_outermost():
    src = (__import__("pathlib").Path(__file__).resolve().parents[1] / "focus.py").read_text()
    assert src.index("virtual_channel.install()") > max(src.index("chart_trade.install()"), src.index("test_session.install()"))
    import focus  # noqa: F401  (imported by the harness: hooks are live for the whole app)
    assert all(getattr(f, "virtual_channel", False) for f in (engine.process_signal, engine.run_real, engine.place_any))
