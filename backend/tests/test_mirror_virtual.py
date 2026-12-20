"""Offline tests for «Зеркало виртуального счёта»: every signal the virtual account takes goes to the switched-on Pocket Option account."""
import asyncio
import os
import sys
import types
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "mirror_virtual_test")

if "BinaryOptionsToolsV2" not in sys.modules:
    try:
        import BinaryOptionsToolsV2  # noqa: F401
    except ImportError:
        pkg = types.ModuleType("BinaryOptionsToolsV2")
        sub = types.ModuleType("BinaryOptionsToolsV2.pocketoption")
        sub.PocketOptionAsync = object
        pkg.pocketoption = sub
        sys.modules["BinaryOptionsToolsV2"] = pkg
        sys.modules["BinaryOptionsToolsV2.pocketoption"] = sub
try:
    import hub  # noqa: F401
except ImportError:
    stub = types.ModuleType("hub")
    stub.po_for = lambda uid: None
    stub.tg_for = lambda uid: None
    sys.modules["hub"] = stub

import auth  # noqa: E402
import db as dbmod  # noqa: E402
import elog  # noqa: E402
import engine  # noqa: E402
import journal  # noqa: E402
import mirror_virtual  # noqa: E402
import trade_reconcile  # noqa: E402
import volatility  # noqa: E402

UID = "user-1"


def away_window():
    """A bot trade window that does not contain the current Moscow time."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    h = (datetime.now(ZoneInfo("Europe/Moscow")).hour + 2) % 24
    return [{"start": f"{h:02d}:00", "end": f"{(h + 1) % 24:02d}:00"}]


class FakePO:
    def __init__(self, demo=True, identity="acc-1"):
        self.client = object()
        self.is_demo = demo
        self.account = "demo" if demo else "real"
        self.identity = f"{identity}:{demo}"
        self.error = None
        self.placed = []

    @property
    def connected(self):
        return self.client is not None

    async def balance(self):
        return 1000.0

    async def place(self, asset, direction, amount, expiry):
        await asyncio.sleep(0)
        self.placed.append({"asset": asset, "direction": direction, "amount": amount, "expiry": expiry})
        return f"po-{len(self.placed)}"

    async def check_win(self, trade_id, timeout):
        n = int(trade_id.split("-")[1]) - 1
        bet = self.placed[n]
        return {"id": trade_id, "asset": bet["asset"], "amount": bet["amount"], "profit": round(bet["amount"] * 0.9, 2), "result": "win"}


@pytest.fixture
def env(monkeypatch):
    mdb = AsyncMongoMockClient()["mirror"]
    for mod in (dbmod, engine, mirror_virtual, trade_reconcile, journal, volatility):
        monkeypatch.setattr(mod, "db", mdb)
    po = FakePO()
    holder = {"po": po}
    monkeypatch.setattr(engine, "po_for", lambda uid: holder["po"])
    monkeypatch.setitem(sys.modules, "hub", types.SimpleNamespace(po_for=lambda uid: holder["po"], tg_for=lambda uid: None))
    monkeypatch.setattr(engine, "access_info", lambda user: {"full_access": True})

    async def noop(*a, **kw):
        return None

    async def no_threshold(*a, **kw):
        return {}

    async def high_risk(uid, ch, p):
        return {"p_loss": 99, "why": "test"}

    events = []

    async def record(*a, **kw):
        events.append(a)

    monkeypatch.setattr(elog, "event", record)
    monkeypatch.setattr(engine, "send_tg", noop)
    monkeypatch.setattr(engine, "notify_pocket", noop)
    monkeypatch.setattr(engine, "snap_check", high_risk)
    monkeypatch.setattr(volatility, "threshold", no_threshold)
    monkeypatch.setattr(volatility, "blocked_by", lambda th, vol: bool(vol and vol.get("hot")))
    sleeps = []
    real_sleep = asyncio.sleep

    async def fast_sleep(s, *a):
        sleeps.append(s)
        await real_sleep(0)

    monkeypatch.setattr(engine.asyncio, "sleep", fast_sleep)
    return types.SimpleNamespace(db=mdb, holder=holder, sleeps=sleeps, events=events)


async def seed(env, **over):
    s = {"_id": UID, **dbmod.DEFAULT_SETTINGS, "auto_trade": True, "notify_pocket": False, "strategy": "fixed", "fixed_amount": 3.0,
         "red_skip": False, **over}
    await env.db.settings.replace_one({"_id": UID}, s, upsert=True)
    await env.db.users.insert_one({"user_id": UID})


def ctx_for(sig_id, ch, **over):
    async def vol():
        return {"hot": True}
    return {"uid": UID, "sig_id": sig_id, "channel_id": ch["id"] if ch else None, "ch": ch, "channel": "c",
            "real_enabled": ch.get("real", True) if ch else True, "virtual_only": False, "mult": float((ch or {}).get("mult", 1.0)),
            "vol_task": asyncio.ensure_future(vol()), **over}


def parsed(asset="EURUSD", direction="call", expiry=60, **over):
    return {"is_signal": True, "asset": asset, "otc": True, "po_asset": asset + "_otc", "direction": direction, "expiry_seconds": expiry, "entry_time": None, **over}


# Channels the virtual account trades but the normal Pocket Option path refuses.
PO_ONLY_FILTERS = {
    "real_off": {"id": 1, "title": "real off", "real": False},
    "blocked_asset": {"id": 2, "title": "blocked", "blocked_assets": ["EURUSD_otc"]},
    "schedule": {"id": 3, "title": "sched", "schedule": "custom", "days": [], "time_ranges": [], "hours": []},
    "snap_guard": {"id": 4, "title": "snap", "snap_guard": True, "snap_threshold": 10},
    "extra_account": {"id": 5, "title": "routed"},
    "own_mg": {"id": 6, "title": "own mg", "mg_own": True, "mg_pct": 5, "mg_mult": 2},
}


async def _vol_hot(ctx, p):
    return {"hot": True}


@pytest.mark.asyncio
async def test_mirror_on_demo_places_every_signal_with_bot_strategy_and_source(env, monkeypatch):
    monkeypatch.setattr(engine, "_vol_until", _vol_hot)
    await seed(env, mirror_virtual=True, vol_filter=True, trade_windows_on=True, trade_windows=away_window(),
               po_accounts=[{"id": "x", "name": "Extra", "ssid": "s", "account": "demo", "channels": ["5"]}])
    for i, (name, ch) in enumerate(PO_ONLY_FILTERS.items()):
        note = await engine.run_real(ctx_for(f"sig-{name}", ch), parsed(direction="put" if i % 2 else "call", expiry=60 + i), {**await dbmod.get_settings(UID)})
        assert note is None, (name, note)
    placed = env.holder["po"].placed
    assert len(placed) == len(PO_ONLY_FILTERS)
    assert [p["direction"] for p in placed] == ["put" if i % 2 else "call" for i in range(len(PO_ONLY_FILTERS))]
    assert [p["expiry"] for p in placed] == [60 + i for i in range(len(PO_ONLY_FILTERS))]
    assert all(p["amount"] == 3.0 for p in placed)  # calc_amount("fixed") for every channel, incl. own-martingale one
    trades = await env.db.trades.find({"kind": "pocket"}, {"_id": 0}).to_list(50)
    assert {t["source"] for t in trades} == {"mirror_virtual"}
    assert all(t["account"] == "demo" and "po_acc" not in t and t["strategy"] == "fixed" and t["status"] == "closed" for t in trades)


@pytest.mark.asyncio
async def test_mirror_off_keeps_existing_po_filters(env, monkeypatch):
    monkeypatch.setattr(engine, "_vol_until", _vol_hot)
    await seed(env, mirror_virtual=False)
    for name in ("real_off", "blocked_asset", "schedule", "snap_guard"):
        note = await engine.run_real(ctx_for(f"sig-{name}", PO_ONLY_FILTERS[name]), parsed(), await dbmod.get_settings(UID))
        assert note, name
    assert env.holder["po"].placed == []
    s = await dbmod.get_settings(UID)
    assert await engine.run_real(ctx_for("w", {"id": 9, "title": "w"}), parsed(), {**s, "trade_windows_on": True, "trade_windows": away_window()}) == "Pocket Option: вне интервалов торговли бота"
    assert "волатильность" in await engine.run_real(ctx_for("v", {"id": 9, "title": "w"}), parsed(), {**s, "vol_filter": True})


@pytest.mark.asyncio
async def test_execute_mirrors_exactly_the_virtual_signal_set(env, monkeypatch):
    await seed(env, mirror_virtual=True)
    virtual = []

    async def run_virtual(ctx, p, s):
        virtual.append((ctx["sig_id"], p["po_asset"], p["direction"], p["expiry_seconds"]))
        return None

    async def nothing(*a, **kw):
        return None

    monkeypatch.setattr(engine, "run_virtual", run_virtual)
    monkeypatch.setattr(engine, "tag_vol", nothing)
    monkeypatch.setattr(engine.volatility, "indicators", nothing)
    signals = [("a", PO_ONLY_FILTERS["real_off"], parsed("EURUSD", "call", 60)),
               ("b", PO_ONLY_FILTERS["blocked_asset"], parsed("EURUSD", "put", 120)),
               ("c", PO_ONLY_FILTERS["schedule"], parsed("GBPUSD", "call", 300)),
               ("d", None, parsed("AUDCAD", "put", 60))]
    for sid, ch, p in signals:
        await env.db.signals.insert_one({"id": sid, "user_id": UID, "source": "telegram"})
        await engine.execute(UID, sid, dict(p), ch)
    trades = await env.db.trades.find({"kind": "pocket"}, {"_id": 0}).to_list(50)
    assert sorted((t["signal_id"], t["asset"], t["direction"], t["expiry"]) for t in trades) == sorted(virtual)
    assert len(virtual) == 4


@pytest.mark.asyncio
async def test_own_virtual_only_and_test_session_stay_virtual(env, monkeypatch):
    await seed(env, mirror_virtual=True)
    ch = {"id": "own:1", "title": "own", "real": True}
    assert await engine.run_real(ctx_for("s1", ch, real_enabled=False, virtual_only=True), parsed(), await dbmod.get_settings(UID))
    tch = {"id": "test-session:abc", "title": "test"}
    assert await engine.run_real(ctx_for("s2", tch, real_enabled=False), parsed(), await dbmod.get_settings(UID))
    assert env.holder["po"].placed == []

    async def nothing(*a, **kw):
        return None

    seen = {}

    async def run_real(ctx, p, s):
        seen.update(ctx)
        return await engine_run_real(ctx, p, s)

    engine_run_real = engine.run_real
    monkeypatch.setattr(engine, "run_virtual", nothing)
    monkeypatch.setattr(engine, "run_real", run_real)
    monkeypatch.setattr(engine, "tag_vol", nothing)
    monkeypatch.setattr(engine.volatility, "indicators", nothing)
    await env.db.signals.insert_one({"id": "s3", "user_id": UID, "source": "telegram", "own_virtual_only": True})
    await engine.execute(UID, "s3", parsed(), ch)
    assert seen["virtual_only"] is True and seen["real_enabled"] is False
    assert env.holder["po"].placed == []


@pytest.mark.asyncio
async def test_one_signal_never_places_two_po_bets(env):
    await seed(env, mirror_virtual=True)
    await env.db.signals.insert_one({"id": "dup", "user_id": UID})
    ch = {"id": 7, "title": "x"}
    s = await dbmod.get_settings(UID)
    notes = await asyncio.gather(*(engine.run_real(ctx_for("dup", ch), parsed(), s) for _ in range(3)))
    assert len(env.holder["po"].placed) == 1
    assert sum(1 for n in notes if n and "уже отправлена" in n) == 2
    assert await env.db.trades.count_documents({"kind": "pocket", "signal_id": "dup"}) == 1
    assert "уже отправлена" in await engine.run_real(ctx_for("dup", ch), parsed(), s)
    assert await mirror_virtual.claim(UID, "dup") is False


@pytest.mark.asyncio
async def test_daily_loss_stop_blocks_mirror_with_visible_reason(env):
    await seed(env, mirror_virtual=True, max_daily_loss=5.0)
    await env.db.trades.insert_one({"user_id": UID, "kind": "pocket", "status": "closed", "profit": -6.0, "opened_at": dbmod.iso(), "signal_id": "old", "channel_id": 99})
    note = await engine.run_real(ctx_for("k1", {"id": 8, "title": "k"}), parsed(), await dbmod.get_settings(UID))
    assert note == "Pocket Option: достигнут дневной лимит убытка"
    row = await env.db.trades.find_one({"signal_id": "k1"})
    assert row["status"] == "skipped" and row["source"] == "mirror_virtual" and row["skip_reason"] == note
    assert env.events[-1][3].startswith("Зеркало виртуального") and env.events[-1][4] == note
    assert env.holder["po"].placed == []


@pytest.mark.asyncio
async def test_consecutive_loss_stop_blocks_mirror(env):
    await seed(env, mirror_virtual=True, max_loss_streak=2)
    for i in range(2):
        await env.db.trades.insert_one({"user_id": UID, "kind": "pocket", "status": "closed", "result": "loss", "profit": -1.0,
                                        "opened_at": dbmod.iso(), "signal_id": f"l{i}", "channel_id": 8})
    note = await engine.run_real(ctx_for("k2", {"id": 8, "title": "k"}), parsed(), await dbmod.get_settings(UID))
    assert "на паузе" in note and "2 проигрышей подряд" in note
    assert (await env.db.trades.find_one({"signal_id": "k2"}))["skip_reason"] == note
    # the block covers every channel, mirrored or not
    assert "на паузе" in await engine.run_real(ctx_for("k3", {"id": 9, "title": "other"}), parsed(), await dbmod.get_settings(UID))
    assert env.holder["po"].placed == []


@pytest.mark.asyncio
async def test_only_strategy_and_two_stops_apply_in_mirror(env):
    # trades/day limit and per-channel daily stop are not mirror stops; the bot's strategy sets the stake
    await seed(env, mirror_virtual=True, max_trades_per_day=1, daily_stop_pct=0.1, strategy="percent", percent=2.0)
    await env.db.trades.insert_one({"user_id": UID, "kind": "pocket", "status": "closed", "result": "loss", "profit": -1.0,
                                    "opened_at": dbmod.iso(), "signal_id": "x", "channel_id": 8})
    assert await engine.run_real(ctx_for("t1", {"id": 8, "title": "k"}), parsed(), await dbmod.get_settings(UID)) is None
    assert env.holder["po"].placed[-1]["amount"] == 20.0  # percent: 2% of 1000
    await env.db.settings.update_one({"_id": UID}, {"$set": {"mirror_virtual": False}})
    assert "лимит сделок" in await engine.run_real(ctx_for("t2", {"id": 8, "title": "k"}), parsed(), await dbmod.get_settings(UID))


@pytest.mark.asyncio
async def test_master_switch_still_applies(env):
    await seed(env, mirror_virtual=True, auto_trade=False)
    assert await engine.run_real(ctx_for("k4", {"id": 8, "title": "k"}), parsed(), await dbmod.get_settings(UID)) == "Pocket Option: автоторговля выключена"
    assert env.holder["po"].placed == []


@pytest.mark.asyncio
async def test_entry_delay_still_applies_to_mirrored_bets(env):
    await seed(env, mirror_virtual=True)
    ch = {"id": 11, "title": "d", "entry_delay": True, "entry_delay_s": 7, "entry_delay_auto": False}
    assert await engine.run_real(ctx_for("ed", ch), parsed(), await dbmod.get_settings(UID)) is None
    assert 7 in env.sleeps
    t = await env.db.trades.find_one({"kind": "pocket", "signal_id": "ed"})
    assert t["source"] == "mirror_virtual" and t["entry_delay_applied"] >= 0


@pytest.mark.asyncio
async def test_real_requires_confirmation_and_switch_requires_reconfirm(env):
    env.holder["po"] = FakePO(demo=False)
    await seed(env)
    with pytest.raises(HTTPException) as e:
        await mirror_virtual.set_mirror(UID, mirror_virtual.MirrorIn(enabled=True), env.holder["po"])
    assert e.value.status_code == 409
    assert (await dbmod.get_settings(UID))["mirror_virtual"] is False
    st = await mirror_virtual.set_mirror(UID, mirror_virtual.MirrorIn(enabled=True, confirm_real=True, account="REAL"), env.holder["po"])
    assert st["active"] and st["account"] == "REAL" and not st["needs_confirm"]
    s = await dbmod.get_settings(UID)
    assert await engine.run_real(ctx_for("r1", PO_ONLY_FILTERS["real_off"]), parsed(), s) is None
    assert (await env.db.trades.find_one({"signal_id": "r1"}))["account"] == "real"

    env.holder["po"] = FakePO(demo=True)  # user switched to DEMO
    st = await mirror_virtual.state(UID, await dbmod.get_settings(UID), env.holder["po"])
    assert st["enabled"] and st["active"] and st["switch"]["from"] == "REAL" and st["switch"]["to"] == "DEMO"
    env.holder["po"] = FakePO(demo=False)  # and back to REAL: confirmation is required again
    st = await mirror_virtual.state(UID, await dbmod.get_settings(UID), env.holder["po"])
    assert st["enabled"] and not st["active"] and st["needs_confirm"] and st["switch"]["to"] == "REAL"
    before = len(env.holder["po"].placed)
    note = await engine.run_real(ctx_for("r2", PO_ONLY_FILTERS["real_off"]), parsed(), await dbmod.get_settings(UID))
    assert note == "Pocket Option: ставки для этого канала выключены"  # unconfirmed REAL: normal bot rules, no mirror
    assert len(env.holder["po"].placed) == before
    with pytest.raises(HTTPException):
        await mirror_virtual.set_mirror(UID, mirror_virtual.MirrorIn(enabled=True, confirm_real=True, account="DEMO"), env.holder["po"])
    st = await mirror_virtual.set_mirror(UID, mirror_virtual.MirrorIn(enabled=True, confirm_real=True, account="REAL"), env.holder["po"])
    assert st["active"] and st["switch"] is None


@pytest.mark.asyncio
async def test_demo_to_real_switch_needs_confirmation(env):
    await seed(env)
    st = await mirror_virtual.set_mirror(UID, mirror_virtual.MirrorIn(enabled=True), env.holder["po"])
    assert st["active"] and st["account"] == "DEMO"
    env.holder["po"] = FakePO(demo=False)
    await mirror_virtual.observe(UID)
    st = await mirror_virtual.state(UID, await dbmod.get_settings(UID), env.holder["po"])
    assert st["needs_confirm"] and not st["active"] and st["switch"] == {**st["switch"], "from": "DEMO", "to": "REAL"}


@pytest.mark.asyncio
async def test_generic_settings_path_never_confirms_real(env):
    import ast
    tree = ast.parse((ROOT / "server.py").read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "write_settings")
    src = ast.get_source_segment((ROOT / "server.py").read_text(), fn)
    assert 'fields.update(mirror_virtual_real_ok=None' in src
    model = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "SettingsIn")
    from typing import Optional
    from pydantic import BaseModel, Field
    ns = {"BaseModel": BaseModel, "Optional": Optional, "Field": Field, "TradeWindow": dict}
    exec(compile(ast.Module(body=[model], type_ignores=[]), "server.py", "exec"), ns)
    assert ns["SettingsIn"](mirror_virtual=False).model_dump(exclude_none=True) == {"mirror_virtual": False}


def test_api_off_round_trips_false(env):
    app = FastAPI()
    app.include_router(mirror_virtual.router)
    app.dependency_overrides[auth.get_current_user] = lambda: {"user_id": UID}
    asyncio.get_event_loop_policy()
    with TestClient(app) as c:
        assert c.get("/api/bot/mirror-virtual").json()["enabled"] is False
        r = c.put("/api/bot/mirror-virtual", json={"enabled": True})
        assert r.status_code == 200 and r.json()["active"] is True
        assert c.get("/api/bot/mirror-virtual").json()["enabled"] is True
        r = c.put("/api/bot/mirror-virtual", json={"enabled": False})
        assert r.status_code == 200 and r.json()["enabled"] is False
        assert c.get("/api/bot/mirror-virtual").json()["enabled"] is False
        env.holder["po"] = FakePO(demo=False)
        r = c.put("/api/bot/mirror-virtual", json={"enabled": True})
        assert r.status_code == 409 and "REAL" in r.json()["detail"]
        assert c.get("/api/bot/mirror-virtual").json() == {**c.get("/api/bot/mirror-virtual").json(), "enabled": False, "account": "REAL"}


@pytest.mark.asyncio
async def test_mirror_and_chart_trade_together_place_one_bet(env, monkeypatch):
    import chart_trade
    monkeypatch.setattr(chart_trade, "db", env.db)
    monkeypatch.setattr(engine, "place_any", chart_trade.wrap_place_any(engine.place_any))
    run_real = chart_trade.wrap_run_real(engine.run_real)
    await seed(env, mirror_virtual=True, chart_trade={"on": True, "armed_at": dbmod.iso(), "accounts": {"main": "demo"}})
    await env.db.signals.insert_one({"id": "both", "user_id": UID})
    s = await dbmod.get_settings(UID)
    await asyncio.gather(*(run_real(ctx_for("both", PO_ONLY_FILTERS["real_off"]), parsed(), s) for _ in range(2)))
    assert len(env.holder["po"].placed) == 1
    assert await env.db.trades.count_documents({"kind": "pocket", "signal_id": "both", "status": "closed"}) == 1
