"""Offline tests for «Заморозка по волатильности» (vol_freeze.py, setting red_skip): hysteresis, freeze, open trades untouched,
journal with a hypothetical result, API round-trip of false, default, OTC apart, Goodtrade session/series never frozen."""
import asyncio
import os
import sys
import types
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "vol_freeze_test")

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
import engine  # noqa: E402
import prices  # noqa: E402
import vol_freeze as vf  # noqa: E402
import volatility  # noqa: E402

UID = "user-vf"
LV = {s: {"on": 1.0, "off": 0.8} for s in vf.SEGMENTS}


def run_seq(ratios, on=1.0, off=0.8):
    st, acts = {"frozen": False, "low": 0}, []
    for r in ratios:
        st, act, _ = vf.step(st, r, on, off)
        acts.append(act)
    return acts, st


# ---------- pure logic ----------

def test_freeze_at_level_and_resume_after_two_low_signals_in_a_row():
    acts, st = run_seq([0.5, 1.0, 0.7, 0.85, 0.79, 0.8, 0.6])
    # 1.0 freezes; 0.7 = 1 of 2; 0.85 resets the streak; 0.79 + 0.8 = two in a row → the second trades
    assert acts == ["trade", "skip", "skip", "skip", "skip", "trade", "trade"]
    assert st == {"frozen": False, "low": 0}


def test_hysteresis_does_not_flap_near_the_threshold():
    acts, _ = run_seq([1.02, 0.97, 0.99, 0.95, 1.01, 0.9])
    assert acts == ["skip"] * 6  # between 0.8 and 1.0 nothing resumes
    simple = ["skip" if r >= 1.0 else "trade" for r in [1.02, 0.97, 0.99, 0.95, 1.01, 0.9]]
    assert simple.count("trade") == 4  # what a plain threshold would have done: 4 flips


def test_no_reading_keeps_the_state():
    acts, st = run_seq([None, 1.2, None, 0.5, None, 0.5])
    assert acts == ["trade", "skip", "skip", "skip", "skip", "trade"]
    assert st["frozen"] is False


def test_goodtrade_session_plan_first_entry_and_series_are_exempt():
    s = {}
    ch = {"id": -100, "title": "GOODTRADE"}
    assert vf.exempt({"session": True}, ch, s) == "session"
    assert vf.exempt({"gate_id": "g1"}, ch, s) == "plan"
    assert vf.exempt({"fire_at": 123.0}, ch, s) == "plan"
    assert vf.exempt({"first_entry": True}, ch, s) == "first_entry"
    assert vf.exempt({"po_only": True}, ch, s) == "first_entry"
    assert vf.exempt({"overlap": {"depth": 1, "prev_signal_id": "x"}}, ch, s) == "series"
    assert vf.exempt({"asset": "EURUSD"}, ch, s) is None
    # only an explicit per-channel switch lets the freeze touch series of that channel
    assert vf.exempt({"session": True, "overlap": {"depth": 2}}, ch, {"vol_freeze_series_channels": ["-100"]}) is None
    assert vf.exempt({"session": True}, {"id": 5}, {"vol_freeze_series_channels": ["-100"]}) == "session"


def _row(asset, bbw, result, i, profit=None):
    return {"asset": asset, "vol": {"bbw": bbw, "atr": bbw / 3}, "result": result, "opened_at": f"2026-12-{10 + i // 100:02d}T{(i // 60) % 24:02d}:{i % 60:02d}:00+00:00",
            "profit": profit if profit is not None else (90 if result == "win" else -100)}


def _history():
    rows = []
    for i in range(60):  # OTC: high volatility loses
        hot = i % 3 == 0
        rows.append(_row("EURUSD_otc", 0.9 if hot else 0.2, "loss" if hot else "win", i))
    for i in range(60):  # exchange: much lower scale, its own threshold
        hot = i % 3 == 0
        rows.append(_row("EURUSD", 0.09 if hot else 0.02, "loss" if hot else "win", 60 + i))
    return rows


def test_otc_and_non_otc_thresholds_are_separate():
    lim = vf.learn_limits(_history())
    th_otc, src_otc = vf.limit_for(lim, "EURUSD_otc")
    th_mk, src_mk = vf.limit_for(lim, "EURUSD")
    assert src_otc == src_mk == "asset"
    assert th_otc["threshold"]["value"] > 5 * th_mk["threshold"]["value"]
    m = vf.measure(lim, "EURUSD_otc", {"bbw": 0.9, "atr": 0.3})
    assert m["ratio"] == round(m["value"] / m["limit"], 3) and m["ratio"] >= 1.0
    assert vf.measure(lim, "EURUSD", {"bbw": 0.2, "atr": 0.07})["ratio"] > 1.0   # 0.2 is hot for the exchange pair
    assert vf.measure(lim, "EURUSD_otc", {"bbw": 0.2, "atr": 0.07})["ratio"] < 1.0  # but normal for OTC
    # an OTC pair without own history falls back to the OTC group, never to the exchange group
    th_g, src_g = vf.limit_for(lim, "GBPUSD_otc")
    assert src_g == "market" and th_g is lim["group"]["forex:otc"]
    assert vf.measure(lim, "EURUSD_otc", None) is None


def test_simulate_skips_and_stats():
    rows = [{**r, "ratio": r["vol"]["bbw"] / 0.5} for r in _history() if r["asset"] == "EURUSD_otc"]
    sim = vf.simulate(rows, LV)
    assert len(sim["kept"]) + len(sim["skipped"]) == len(rows)
    assert all(r["result"] == "loss" for r in sim["skipped"] if r["ratio"] >= 1.0)
    cmp_ = vf.compare(rows, LV)
    assert cmp_["with"]["profit"] > cmp_["without"]["profit"]
    st = vf.stats([{"result": "win", "profit": 10}, {"result": "loss", "profit": -30}, {"result": "loss", "profit": -5}, {"result": "win", "profit": 50}])
    assert st["max_drawdown"] == 35 and st["profit"] == 25 and st["winrate"] == 50.0
    lo, hi = vf.wilson(40, 81)
    assert lo < 49.4 < hi and hi - lo > 20  # 81 trades: CI wider than 20 pp
    exempt_all = vf.simulate(rows, LV, is_exempt=lambda r: True)
    assert exempt_all["skipped"] == []


def test_auto_threshold_needs_200_trades():
    rows = [{**r, "ratio": r["vol"]["bbw"] / 0.5} for r in _history()]
    assert vf.suggest(rows, "otc") is None
    big = [{**r, "ratio": (1.5 if i % 3 == 0 else 0.4), "asset": "EURUSD_otc"} for i, r in enumerate(_history() * 2)]
    sug = vf.suggest(big, "otc")
    assert sug["trades"] == 240 and sug["found"] and sug["on"] <= 1.5
    assert vf.levels({"vol_freeze_auto": False}, "otc", sug)["source"] == "manual"
    lv = vf.levels({"vol_freeze_auto": True}, "otc", sug)
    assert lv["source"] == "auto" and lv["on"] == sug["on"]
    assert vf.levels({}, "market") == {"on": 1.0, "off": 0.8, "source": "manual"}


def test_time_cells_need_8_trades():
    rows = [{"result": "win" if i % 2 else "loss", "opened_at": f"2026-12-16T05:{i:02d}:00+00:00"} for i in range(9)]
    rows += [{"result": "loss", "opened_at": "2026-12-17T10:00:00+00:00"}]
    tc = vf.time_cells(rows, "Europe/Moscow")
    assert tc["hours"]["8"]["n"] == 9 and tc["hours"]["8"]["enough"] is True
    assert tc["hours"]["13"]["enough"] is False
    assert tc["days"]["2"]["n"] == 9 and tc["grid"]["2:8"]["n"] == 9 and tc["min_n"] == 8


def test_default_is_off_and_settings_false_survives():
    assert dbmod.DEFAULT_SETTINGS["red_skip"] is False
    assert "red_skip" in dbmod.WATCHED_SETTINGS
    src = (ROOT / "server.py").read_text()
    assert "    red_skip: Optional[bool] = None\n" in src and "fields = body.model_dump(exclude_none=True)" in src
    from typing import Optional
    from pydantic import BaseModel

    class Mirror(BaseModel):
        red_skip: Optional[bool] = None
    assert Mirror(red_skip=False).model_dump(exclude_none=True) == {"red_skip": False}


# ---------- engine / API with an in-memory database ----------

@pytest.fixture
def env(monkeypatch):
    mdb = AsyncMongoMockClient()["volfreeze"]
    for mod in (dbmod, engine, vf, volatility):
        monkeypatch.setattr(mod, "db", mdb)
    monkeypatch.setattr(engine, "po_for", lambda uid: types.SimpleNamespace(connected=False, client=None))
    monkeypatch.setitem(sys.modules, "hub", types.SimpleNamespace(po_for=lambda uid: None, tg_for=lambda uid: None))
    vf._limits_cache.clear()
    vf._report_cache.clear()
    calls = {"virtual": [], "real": []}
    hot = {"vol": {"bbw": 0.9, "atr": 0.3}}

    async def indicators(*a, **kw):
        return hot["vol"]

    async def run_virtual(ctx, p, s):
        calls["virtual"].append(ctx["sig_id"])

    async def run_real(ctx, p, s):
        calls["real"].append(ctx["sig_id"])

    async def nothing(*a, **kw):
        return None

    async def limits(uid):
        return vf.learn_limits(_history())

    hypo = []

    async def fake_hypo(uid, sig_id, p, s, note):
        hypo.append((sig_id, note))

    monkeypatch.setattr(engine.volatility, "indicators", indicators)
    monkeypatch.setattr(engine, "run_virtual", run_virtual)
    monkeypatch.setattr(engine, "run_real", run_real)
    monkeypatch.setattr(engine, "tag_vol", nothing)
    monkeypatch.setattr(engine, "sync_virtual_to_broker", nothing)
    monkeypatch.setattr(vf, "limits", limits)
    real_hypo = vf.hypothetical
    monkeypatch.setattr(vf, "hypothetical", fake_hypo)
    return types.SimpleNamespace(db=mdb, calls=calls, hot=hot, hypo=hypo, real_hypo=real_hypo)


async def seed(env, **over):
    s = {"_id": UID, **dbmod.DEFAULT_SETTINGS, "auto_trade": True, "strategy": "fixed", "fixed_amount": 200.0, **over}
    await env.db.settings.replace_one({"_id": UID}, s, upsert=True)


def parsed(asset="EURUSD", otc=True, direction="call", **over):
    return {"is_signal": True, "asset": asset, "otc": otc, "po_asset": asset + ("_otc" if otc else ""), "direction": direction,
            "expiry_seconds": 60, "entry_time": None, **over}


async def signal(env, sid, p, ch=None):
    await env.db.signals.insert_one({"id": sid, "user_id": UID, "source": "telegram"})
    await engine.execute(UID, sid, dict(p), ch)
    return await env.db.signals.find_one({"id": sid}, {"_id": 0})


@pytest.mark.asyncio
async def test_off_by_default_nothing_is_frozen(env):
    await seed(env)
    sig = await signal(env, "a", parsed())
    assert sig["status"] == "done" and env.calls["virtual"] == ["a"] and env.calls["real"] == ["a"]
    assert await env.db.vol_freeze.count_documents({}) == 0


@pytest.mark.asyncio
async def test_freeze_skips_new_signals_journals_them_and_leaves_open_trades(env):
    await seed(env, red_skip=True)
    open_docs = [{"id": f"o{k}", "user_id": UID, "kind": k, "status": "open", "asset": "EURUSD_otc", "result": None, "profit": None}
                 for k in ("virtual", "pocket")]
    await env.db.trades.insert_many([dict(d) for d in open_docs])
    sig = await signal(env, "s1", parsed())
    assert sig["status"] == "skipped" and sig["vol_skip"] is True
    assert sig["note"].startswith("Пропущено по волатильности (×") and "заморозка OTC" in sig["note"]
    assert sig["vol_freeze"]["action"] == "skip" and sig["vol_freeze"]["ratio"] >= 1.0
    assert env.calls == {"virtual": [], "real": []}
    st = await env.db.vol_freeze.find_one({"_id": f"{UID}:otc"})
    assert st["frozen"] is True and st["last"]["ratio"] >= 1.0
    skip = await env.db.vol_freeze_skips.find_one({"id": "s1"}, {"_id": 0})
    assert skip["status"] == "pending" and skip["asset"] == "EURUSD_otc" and skip["direction"] == "call" and skip["seg"] == "otc"
    await asyncio.sleep(0)
    assert env.hypo and env.hypo[0][0] == "s1"
    # open trades are untouched by the freeze
    for d in open_docs:
        assert await env.db.trades.find_one({"id": d["id"]}, {"_id": 0}) == d
    assert await env.db.trades.count_documents({}) == 2
    # still frozen: a calmer (0.9×) signal is skipped too; non-OTC segment is independent and trades
    env.hot["vol"] = {"bbw": 0.81, "atr": 0.27}  # ×0.90: between resume (0.8) and freeze (1.0)
    assert (await signal(env, "s2", parsed()))["status"] == "skipped"
    env.hot["vol"] = {"bbw": 0.01, "atr": 0.003}
    assert (await signal(env, "m1", parsed(otc=False)))["status"] == "done"
    # two low OTC signals in a row → the second one trades
    env.hot["vol"] = {"bbw": 0.1, "atr": 0.03}
    assert (await signal(env, "s3", parsed()))["status"] == "skipped"
    assert (await signal(env, "s4", parsed()))["status"] == "done"
    assert env.calls["virtual"] == ["m1", "s4"]
    assert (await env.db.vol_freeze.find_one({"_id": f"{UID}:otc"}))["frozen"] is False


@pytest.mark.asyncio
async def test_goodtrade_session_and_series_entries_never_frozen(env):
    await seed(env, red_skip=True)
    await env.db.vol_freeze.insert_one({"_id": f"{UID}:otc", "user_id": UID, "seg": "otc", "frozen": True, "low": 0})
    gt = {"id": -1003659359280, "title": "GOODTRADE СИГНАЛЫ"}
    cases = {"plan": parsed(session=True, gate_id="g1", resolved=True), "session": parsed(session=True),
             "overlap": parsed(overlap={"prev_signal_id": "x", "multiplier": 2, "depth": 1}),
             "first": parsed(session=True, first_entry=True)}
    for sid, p in cases.items():
        sig = await signal(env, sid, p, gt)
        assert sig["status"] == "done", sid
    assert env.calls["virtual"] == list(cases)
    st = await env.db.vol_freeze.find_one({"_id": f"{UID}:otc"})
    assert st["frozen"] is True and st["low"] == 0  # exempt entries do not move the freeze state
    assert await env.db.vol_freeze_skips.count_documents({}) == 0


@pytest.mark.asyncio
async def test_per_channel_switch_lets_the_freeze_cover_series(env):
    gt = {"id": -1003659359280, "title": "GOODTRADE СИГНАЛЫ"}
    await seed(env, red_skip=True, vol_freeze_series_channels=[str(gt["id"])])
    sig = await signal(env, "x", parsed(session=True, overlap={"prev_signal_id": "p", "depth": 1}), gt)
    assert sig["status"] == "skipped" and env.calls["virtual"] == []


@pytest.mark.asyncio
async def test_red_zone_bypass_disables_the_freeze(env):
    await seed(env, red_skip=True, trade_bypass={**dbmod.DEFAULT_SETTINGS["trade_bypass"], "red_zone": True})
    assert (await signal(env, "b", parsed()))["status"] == "done"


@pytest.mark.asyncio
async def test_hypothetical_result_is_written_to_the_journal(env, monkeypatch):
    await seed(env, red_skip=True)
    await env.db.signals.insert_one({"id": "h1", "user_id": UID, "note": "x"})
    await env.db.vol_freeze_skips.insert_one({"id": "h1", "user_id": UID, "status": "pending"})

    async def live_price(uid, a):
        return 1.1000, "pocket-demo"

    async def payout_now(uid, a):
        return 92, "pocket-demo"

    async def vclose(uid, p, t_open, open_p, src):
        return open_p, 1.1010, src

    async def fast_sleep(s, *a):
        return None

    monkeypatch.setattr(prices, "live_price", live_price)
    monkeypatch.setattr(prices, "payout_now", payout_now)
    monkeypatch.setattr(engine, "virtual_close", vclose)
    monkeypatch.setattr(vf.asyncio, "sleep", fast_sleep)
    await env.real_hypo(UID, "h1", parsed(direction="call"), {"fixed_amount": 200.0}, "Пропущено по волатильности (×1.20 ≥ 1.00 — заморозка OTC)")
    sk = await env.db.vol_freeze_skips.find_one({"id": "h1"}, {"_id": 0})
    assert sk["status"] == "closed" and sk["result"] == "win" and sk["profit"] == 184.0
    sig = await env.db.signals.find_one({"id": "h1"}, {"_id": 0})
    assert sig["note"].endswith("гипотетически: выигрыш +184.00$") and sig["vol_freeze"]["hypo"]["result"] == "win"

    async def vclose_down(uid, p, t_open, open_p, src):
        return open_p, 1.0990, src
    monkeypatch.setattr(engine, "virtual_close", vclose_down)
    await env.db.vol_freeze_skips.insert_one({"id": "h2", "user_id": UID, "status": "pending"})
    await env.db.signals.insert_one({"id": "h2", "user_id": UID})
    await env.real_hypo(UID, "h2", parsed(direction="call"), {"fixed_amount": 200.0}, "n")
    assert (await env.db.vol_freeze_skips.find_one({"id": "h2"}))["profit"] == -200.0
    assert vf.outcome("put", 1.0, 0.9) == "win" and vf.outcome("put", 1.0, 1.0) == "draw" and vf.outcome("call", None, 1) is None


def test_switch_false_round_trips_through_the_api(env):
    app = FastAPI()
    app.include_router(vf.router)
    app.dependency_overrides[auth.get_current_user] = lambda: {"user_id": UID}
    asyncio.run(seed(env, red_skip=True))
    c = TestClient(app)
    assert c.get("/api/vol-freeze").json()["enabled"] is True
    r = c.put("/api/vol-freeze", json={"enabled": False}).json()
    assert r["enabled"] is False
    assert c.get("/api/vol-freeze").json()["enabled"] is False
    assert asyncio.run(env.db.settings.find_one({"_id": UID}))["red_skip"] is False
    assert c.put("/api/vol-freeze", json={"enabled": True}).json()["enabled"] is True
    assert c.put("/api/vol-freeze", json={"enabled": False}).json()["enabled"] is False
    # other fields untouched by a partial PUT
    r = c.put("/api/vol-freeze", json={"levels": {"otc": {"on": 1.2, "off": 0.9}}}).json()
    assert r["enabled"] is False and r["segments"]["otc"]["levels"] == {"on": 1.2, "off": 0.9, "source": "manual"}
    assert r["segments"]["market"]["levels"]["on"] == 1.0
    assert c.put("/api/vol-freeze", json={"levels": {"otc": {"on": 0.8, "off": 0.9}}}).status_code == 400
    assert c.put("/api/vol-freeze", json={"levels": {"xx": {"on": 1, "off": 0.5}}}).status_code == 400
    r = c.put("/api/vol-freeze", json={"auto": False, "series_channels": ["-100"]}).json()
    assert r["auto"] is False and r["series_channels"] == ["-100"]
    assert set(r["segments"]) == {"otc", "market"} and r["segments"]["otc"]["state"] == "trading"
    assert c.get("/api/vol-freeze/time-stats?days=30").json()["min_n"] == 8


def test_switching_off_lifts_the_freeze(env):
    app = FastAPI()
    app.include_router(vf.router)
    app.dependency_overrides[auth.get_current_user] = lambda: {"user_id": UID}
    asyncio.run(seed(env, red_skip=True))
    asyncio.run(env.db.vol_freeze.insert_one({"_id": f"{UID}:otc", "user_id": UID, "seg": "otc", "frozen": True, "low": 1}))
    c = TestClient(app)
    assert c.get("/api/vol-freeze").json()["segments"]["otc"]["state"] == "frozen"
    assert c.put("/api/vol-freeze", json={"enabled": False}).json()["segments"]["otc"]["state"] == "trading"


def test_router_is_mounted_with_the_volatility_router():
    paths = {r.path for r in volatility.router.routes}
    assert "/api/vol-freeze" in paths and "/api/vol-freeze/time-stats" in paths
