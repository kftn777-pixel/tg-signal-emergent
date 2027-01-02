"""Отдельные виртуальные счета веток: GOODTRADE / Двойник ALEXGOODTRADE / Симуляция тестового канала.

Сделки двойника (twin_alex) и симуляции (тестовый канал -1005623699565) идут через настоящий engine (execute → run_virtual →
series_end / reset_series_stake) на виртуальных часах и не трогают баланс, шаг мартингейла и дневные лимиты GOODTRADE — и
наоборот. Старые строки без поля ветки читаются как GOODTRADE; миграция только добавляет поле. Контрольные прогоны без изоляции
показывают, что те же сделки двигают счета (тест не пустой)."""
import ast
import asyncio
import pathlib

import pytest
from mongomock_motor import AsyncMongoMockClient

import test_goodtrade_session_chain as tsc
from test_goodtrade_session_chain import UID, sim  # noqa: F401  (sets env + stubs before engine)
import test_goodtrade_first_entry as tgfe  # noqa: E402
from test_goodtrade_overlaps_1228 import MOVES_1228, SESSION_1228  # noqa: E402
import test_twin_alex as ttw  # noqa: E402
import focus  # noqa: E402,F401  (production hook order; account_branch outermost)
import account_branch as ab  # noqa: E402
import db as dbmod  # noqa: E402
import engine  # noqa: E402
import mirror_virtual  # noqa: E402
import real_shadow  # noqa: E402
import result_repair  # noqa: E402
import twin_alex as tw  # noqa: E402
import virtual_channel  # noqa: E402
import chart_trade  # noqa: E402

SIM_CH = -1005623699565
GT_CH = -1003659359280
BACKEND = pathlib.Path(__file__).resolve().parents[1]


def isolate(sim, monkeypatch):
    """Production wiring on the test database: engine/real_shadow see the branch accounts through BranchDB."""
    import sys
    monkeypatch.setitem(sys.modules, "engine", engine)
    monkeypatch.setitem(sys.modules, "db", dbmod)
    for name in ("execute", "run_virtual", "run_first_entry", "reset_series_stake", "base_trade", "daily_guard"):
        monkeypatch.setattr(engine, name, getattr(engine, name))
    monkeypatch.setattr(mirror_virtual, "daily_loss_stop", mirror_virtual.daily_loss_stop)
    monkeypatch.setattr(real_shadow, "db", real_shadow.db)
    ab.install_into(engine, real_shadow, mirror_virtual)
    monkeypatch.setattr(engine, "db", ab.BranchDB(sim.db))
    monkeypatch.setattr(real_shadow, "db", ab.BranchDB(sim.db))


async def accounts(d, coll="virtual_accounts"):
    return {a["strategy"]: (round(a["balance"], 2), a["mg_step"]) for a in await d[coll].find({"user_id": UID}, {"_id": 0}).to_list(10)}


# ── pure helpers ─────────────────────────────────────────────────────────────────────────────────────────────────

def test_branch_by_channel_and_collections():
    assert ab.branch_of("twin_alex") == ab.TWIN
    assert ab.branch_of(SIM_CH) == ab.branch_of(str(SIM_CH)) == ab.SIM
    assert ab.branch_of(GT_CH) == ab.branch_of(None) == ab.branch_of("own:x") == ab.GOODTRADE
    assert ab.coll_name("virtual_accounts", ab.GOODTRADE) == "virtual_accounts"  # GOODTRADE keeps the old collection
    assert ab.coll_name("virtual_accounts", ab.TWIN) == "virtual_accounts_twin"
    assert ab.coll_name("trades", ab.SIM) == "trades"
    mdb = AsyncMongoMockClient()["ab"]
    bd = ab.BranchDB(mdb)
    assert bd.virtual_accounts.name == "virtual_accounts" and bd["real_shadow_accounts"].name == "real_shadow_accounts"
    with ab.use(ab.SIM):
        assert bd.virtual_accounts.name == "virtual_accounts_sim" and bd["real_shadow_accounts"].name == "real_shadow_accounts_sim"
        assert bd.trades.name == "trades" and bd.signals.name == "signals"
    assert ab.current() == ab.GOODTRADE
    # old rows (no branch / marked by the migration) settled on the shared = GOODTRADE accounts
    assert ab.account_of({"channel_id": "twin_alex"}) == ab.GOODTRADE
    assert ab.account_of({"branch": "twin", "branch_migrated": True}) == ab.GOODTRADE
    assert ab.account_of({"branch": "twin"}) == ab.TWIN


def test_hooks_installed_outermost_and_engine_untouched():
    for name in ("execute", "run_virtual", "run_first_entry", "reset_series_stake", "base_trade", "daily_guard"):
        assert getattr(getattr(engine, name), "account_branch", False), name
    assert getattr(mirror_virtual.daily_loss_stop, "account_branch", False)
    src = (BACKEND / "engine.py").read_text()
    assert "account_branch" not in src and "virtual_accounts_" not in src  # the engine itself is not edited
    tree = ast.parse((BACKEND / "server.py").read_text())
    stats = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "stats")
    body = ast.unparse(stats)
    assert "account_branch.account_q(branch)" in body and "account_branch.coll_name('virtual_accounts', branch)" in body
    assert "account_branch.GOODTRADE" in ast.unparse(stats.args)  # GET /api/stats without a parameter = GOODTRADE


# ── twin ─────────────────────────────────────────────────────────────────────────────────────────────────────────

def _twin_run(sim, monkeypatch, isolated: bool, gt_step=2):
    tape = ttw.legs_tape(ttw.video_6354, [+0.8, +0.8, +0.8, +0.8, -0.5, -0.5])  # 4 losing legs: first + 3 overlaps
    ttw.wire(sim, monkeypatch, tape)
    if isolated:
        isolate(sim, monkeypatch)
    close_at = tape.rows[len(ttw.video_6354().rows) - 1]["t"] + 60
    sim.clock.t = close_at - 30

    async def go():
        await ttw.twin_seed(sim, strategy="martingale")
        await sim.db.virtual_accounts.update_many({}, {"$set": {"mg_step": gt_step}})
        before = await accounts(sim.db)
        for k in range(6):
            await ttw.run_minute(sim, close_at + 60 * k)
        await sim.clock.advance_to(close_at + 60 * 7)
        trades = await sim.db.trades.find({"user_id": UID, "channel_id": tw.TWIN_ID, "kind": "virtual"}, {"_id": 0}).to_list(200)
        return before, await accounts(sim.db), await accounts(sim.db, "virtual_accounts_twin"), trades
    return asyncio.run(go())


def test_twin_trades_do_not_touch_goodtrade_balance_or_step(sim, monkeypatch):
    before, gt, twin, trades = _twin_run(sim, monkeypatch, isolated=True)
    assert gt == before == {st: (1000.0, 2) for st in dbmod.STRATEGIES}  # GOODTRADE: balance and martingale step as they were
    assert set(twin) == set(dbmod.STRATEGIES)
    fixed = sorted([t for t in trades if t["strategy"] == "fixed" and not t.get("shadow")], key=lambda t: t["opened_at"])
    assert [t["result"] for t in fixed] == ["loss"] * 4, fixed
    start = dbmod.DEFAULT_SETTINGS["virtual_start_balance"]  # the same start balance as the default strategy accounts
    assert twin["fixed"][0] == pytest.approx(start + sum(t["profit"] for t in fixed))
    assert fixed[-1]["balance_after"] == pytest.approx(twin["fixed"][0])
    assert all(v[1] == 0 for v in twin.values())
    assert all(t.get("branch") == ab.TWIN and not t.get("branch_migrated") for t in trades)


def test_twin_control_without_isolation_moves_goodtrade(sim, monkeypatch):
    before, gt, twin, trades = _twin_run(sim, monkeypatch, isolated=False)
    assert trades and gt["fixed"][0] < before["fixed"][0]  # the old shared accounts: the twin drained GOODTRADE


# ── simulation channel ───────────────────────────────────────────────────────────────────────────────────────────

def _session(sim, monkeypatch, ch_id, isolated: bool, virtual_only: bool, pre=None, gt_step=2):
    seed0 = tgfe.seed

    async def seed(*a, **kw):
        await seed0(*a, **kw)
        await sim.db.virtual_accounts.update_many({}, {"$set": {"mg_step": gt_step}})
    monkeypatch.setattr(tgfe, "seed", seed)
    monkeypatch.setattr(tsc, "CH_ID", ch_id)
    monkeypatch.setattr(tgfe, "CH_ID", ch_id)
    monkeypatch.setattr(tgfe, "CH", {**tgfe.CH, "virtual_only": virtual_only})
    import sys
    monkeypatch.setitem(sys.modules, "engine", engine)
    for mod, name in ((engine, "process_signal"), (engine, "run_real"), (engine, "place_any"), (mirror_virtual, "virtual_only"),
                      (chart_trade, "applies")):
        monkeypatch.setattr(mod, name, getattr(mod, name))
    virtual_channel.install_into(engine, None, mirror_virtual, chart_trade)
    if isolated:
        isolate(sim, monkeypatch)
    if pre:
        asyncio.run(pre())
    r = tgfe.run_session(sim, monkeypatch, SESSION_1228, MOVES_1228, "2026-12-28", "14:09")

    async def read():
        return {c: await accounts(sim.db, c) for c in ("virtual_accounts", "virtual_accounts_sim", "virtual_accounts_twin")}
    return r, asyncio.run(read())


def test_simulation_channel_trades_on_its_own_accounts(sim, monkeypatch):
    r, acc = _session(sim, monkeypatch, SIM_CH, isolated=True, virtual_only=True)
    virt = [t for t in r.trades if t["kind"] == "virtual"]
    assert len(virt) >= 6 and any(t.get("overlap") for t in virt), r.dump
    assert acc["virtual_accounts"] == {st: (50000.0, 2) for st in dbmod.STRATEGIES}, r.dump  # GOODTRADE: balance and step untouched
    simacc = acc["virtual_accounts_sim"]
    fixed = sorted([t for t in virt if t["strategy"] == "fixed" and t["status"] == "closed"], key=lambda t: t["closed_at"])
    assert simacc["fixed"][0] == pytest.approx(50000.0 + sum(t["profit"] for t in fixed)) and simacc["fixed"][0] != 50000.0
    assert all(t["branch"] == ab.SIM for t in virt) and not acc["virtual_accounts_twin"]
    assert not [t for t in r.trades if t["kind"] == "pocket" and t.get("status") != "skipped"]  # still virtual only


def test_simulation_control_without_isolation_moves_goodtrade(sim, monkeypatch):
    r, acc = _session(sim, monkeypatch, SIM_CH, isolated=False, virtual_only=True)
    assert acc["virtual_accounts"]["fixed"][0] != 50000.0, r.dump
    assert acc["virtual_accounts"]["martingale"][1] == 0, r.dump  # the simulation's series end reset GOODTRADE's step


def test_goodtrade_session_leaves_twin_and_sim_accounts_alone(sim, monkeypatch):
    async def pre():
        for c in ("virtual_accounts_twin", "virtual_accounts_sim"):
            for st in dbmod.STRATEGIES:
                await sim.db[c].insert_one({"user_id": UID, "strategy": st, "balance": 777.0, "mg_step": 2})
    r, acc = _session(sim, monkeypatch, GT_CH, isolated=True, virtual_only=False, pre=pre)
    virt = [t for t in r.trades if t["kind"] == "virtual"]
    assert virt and all(t["branch"] == ab.GOODTRADE for t in virt), r.dump
    assert acc["virtual_accounts"]["fixed"][0] != 50000.0  # GOODTRADE trades as before
    assert acc["virtual_accounts"]["martingale"][1] == 0  # …and its own series end resets its own step
    assert acc["virtual_accounts_twin"] == acc["virtual_accounts_sim"] == {st: (777.0, 2) for st in dbmod.STRATEGIES}


# ── daily limits per branch ──────────────────────────────────────────────────────────────────────────────────────

def test_daily_loss_limit_counts_only_own_branch(sim, monkeypatch):
    isolate(sim, monkeypatch)
    monkeypatch.setattr(mirror_virtual, "now", engine.now)
    s = {**dbmod.DEFAULT_SETTINGS, "max_daily_loss": 50.0, "max_trades_per_day": 3}
    today = dbmod.iso(engine.now())

    async def go():
        await sim.db.trades.insert_many([
            {"id": "a", "user_id": UID, "kind": "pocket", "channel_id": "twin_alex", "status": "closed", "profit": -80.0, "opened_at": today},
            {"id": "b", "user_id": UID, "kind": "pocket", "channel_id": SIM_CH, "status": "closed", "profit": -10.0, "opened_at": today},
            {"id": "c", "user_id": UID, "kind": "pocket", "channel_id": SIM_CH, "status": "closed", "profit": -10.0, "opened_at": today},
            {"id": "d", "user_id": UID, "kind": "pocket", "channel_id": SIM_CH, "status": "closed", "profit": 5.0, "opened_at": today}])
        out = {"gt": await engine.daily_guard(UID, s), "gt_mirror": await mirror_virtual.daily_loss_stop(UID, s)}
        with ab.use(ab.TWIN):
            out["twin"] = await engine.daily_guard(UID, s)
            out["twin_mirror"] = await mirror_virtual.daily_loss_stop(UID, s)
        with ab.use(ab.SIM):
            out["sim"] = await engine.daily_guard(UID, s)
        await sim.db.trades.insert_one({"id": "e", "user_id": UID, "kind": "pocket", "channel_id": GT_CH, "status": "closed", "profit": -60.0,
                                        "opened_at": today})
        out["gt2"] = await engine.daily_guard(UID, s)
        with ab.use(ab.SIM):
            out["sim2_mirror"] = await mirror_virtual.daily_loss_stop(UID, s)
        return out
    o = asyncio.run(go())
    assert o["gt"] is None and o["gt_mirror"] is None  # the twin's −80 and the simulation's rows are not GOODTRADE's
    assert o["twin"] == o["twin_mirror"] == "достигнут дневной лимит убытка"
    assert o["sim"] == "достигнут дневной лимит сделок"  # 3 simulation rows = its own trade limit
    assert o["gt2"] == "достигнут дневной лимит убытка" and o["sim2_mirror"] is None


# ── old rows, migration, API views, estimate ─────────────────────────────────────────────────────────────────────

def _legacy_db():
    mdb = AsyncMongoMockClient()["legacy"]

    async def go():
        await mdb.settings.insert_one({"_id": UID, **dbmod.DEFAULT_SETTINGS, "virtual_reset_at": "2027-01-02T00:00:00+00:00"})
        for st, bal in zip(dbmod.STRATEGIES, (980.0, 990.0, 978.0, 918.0, 1000.0)):
            await mdb.virtual_accounts.insert_one({"user_id": UID, "strategy": st, "balance": bal, "mg_step": 1})
        await mdb.real_shadow_accounts.insert_one({"user_id": UID, "balance": 50000.0, "mg_step": 0})
        rows = [("t1", "twin_alex", -20.0), ("t2", "twin_alex", 8.0), ("s1", SIM_CH, -5.0), ("s2", str(SIM_CH), 3.0), ("g1", GT_CH, 12.0)]
        for i, (rid, ch, p) in enumerate(rows):
            await mdb.trades.insert_one({"id": rid, "user_id": UID, "kind": "virtual", "strategy": "fixed", "channel_id": ch, "status": "closed",
                                         "result": "win" if p > 0 else "loss", "profit": p, "opened_at": f"2027-01-02T0{i}:00:00+00:00",
                                         "closed_at": f"2027-01-02T0{i}:01:00+00:00", "balance_after": 1000.0})
        await mdb.trades.insert_one({"id": "old", "user_id": UID, "kind": "virtual", "strategy": "fixed", "channel_id": "twin_alex", "status": "closed",
                                     "result": "loss", "profit": -99.0, "opened_at": "2027-01-01T10:00:00+00:00", "closed_at": "2027-01-01T10:01:00+00:00"})
    asyncio.run(go())
    return mdb


def test_old_rows_read_as_goodtrade_and_migration_only_adds_the_field(monkeypatch):
    mdb = _legacy_db()
    monkeypatch.setattr(dbmod, "db", mdb)

    async def go():
        before_view = await ab.view(UID, ab.GOODTRADE, mdb)
        accs0 = await mdb.virtual_accounts.find({}, {"_id": 0, "branch": 0}).to_list(10)
        m1 = await ab.migrate(mdb)
        m2 = await ab.migrate(mdb)
        accs1 = await mdb.virtual_accounts.find({}, {"_id": 0}).to_list(10)
        tr = {t["id"]: (t["branch"], t.get("branch_migrated")) for t in await mdb.trades.find({}, {"_id": 0}).to_list(10)}
        idx = await mdb.virtual_accounts_twin.index_information()
        return before_view, accs0, m1, m2, accs1, tr, idx, await ab.view(UID, ab.GOODTRADE, mdb), await ab.view(UID, ab.TWIN, mdb)
    bv, accs0, m1, m2, accs1, tr, idx, gv, tv = asyncio.run(go())
    assert [{k: v for k, v in a.items() if k != "branch"} for a in accs1] == accs0  # balances and steps exactly as before
    assert all(a["branch"] == ab.GOODTRADE for a in accs1)
    assert tr == {"t1": ("twin", True), "t2": ("twin", True), "s1": ("sim", True), "s2": ("sim", True), "g1": ("goodtrade", True),
                  "old": ("twin", True)}
    assert m1["trades_twin"] == 3 and m1["trades_sim"] == 2 and m1["trades_goodtrade"] == 1 and m1["virtual_accounts"] == 5
    assert m2["trades_twin"] == m2["trades_sim"] == m2["trades_goodtrade"] == m2["virtual_accounts"] == 0  # idempotent
    assert idx["user_strategy"]["unique"]
    # GOODTRADE view before/after the migration: the same balances and the same history (old twin/sim rows settled on it)
    assert bv["strategies"] == gv["strategies"]
    assert gv["strategies"]["fixed"]["balance"] == 980.0 and gv["strategies"]["fixed"]["trades"] == 5 and gv["strategies"]["fixed"]["mg_step"] == 1
    assert tv["strategies"]["fixed"] == {**tv["strategies"]["fixed"], "balance": 50000.0, "trades": 0, "exists": False}


def test_estimate_is_read_only(monkeypatch):
    mdb = _legacy_db()
    monkeypatch.setattr(dbmod, "db", mdb)

    async def go():
        await ab.migrate(mdb)
        snap = await mdb.virtual_accounts.find({}, {"_id": 0}).to_list(10), await mdb.trades.find({}, {"_id": 0}).to_list(20)
        # a row after the isolation on the twin's own accounts is not part of GOODTRADE
        await mdb.trades.insert_one({"id": "new", "user_id": UID, "kind": "virtual", "strategy": "fixed", "channel_id": "twin_alex", "status": "closed",
                                     "result": "loss", "profit": -500.0, "branch": "twin", "opened_at": "2027-01-02T09:00:00+00:00",
                                     "closed_at": "2027-01-02T09:01:00+00:00"})
        e = await ab.estimate(UID, mdb)
        after = await mdb.virtual_accounts.find({}, {"_id": 0}).to_list(10), await mdb.trades.find({"id": {"$ne": "new"}}, {"_id": 0}).to_list(20)
        return snap, e, after
    snap, e, after = asyncio.run(go())
    assert snap == after  # nothing written
    f = e["strategies"]["fixed"]
    assert f["twin_profit"] == -12.0 and f["sim_profit"] == -2.0 and f["rows"] == 4  # since the reset only ("old" is before it)
    assert f["balance"] == 980.0 and f["balance_without"] == 994.0


def test_result_repair_moves_the_account_the_row_settled_on(monkeypatch):
    mdb = AsyncMongoMockClient()["rr"]
    monkeypatch.setattr(result_repair, "db", mdb)

    async def go():
        for c in ("virtual_accounts", "virtual_accounts_twin"):
            await mdb[c].insert_one({"user_id": UID, "strategy": "fixed", "balance": 100.0, "mg_step": 0})
        new = {"id": "n", "user_id": UID, "kind": "virtual", "status": "closed", "strategy": "fixed", "channel_id": "twin_alex", "branch": "twin",
               "direction": "call", "amount": 10.0, "payout": 90, "open_price": 1.0, "close_price": 1.1, "result": "loss", "profit": -10.0}
        old = {**new, "id": "o", "branch_migrated": True}
        for t in (new, old):
            await mdb.trades.insert_one(dict(t))
        await result_repair.fix_row(new, "test")
        twin_after_new = await accounts(mdb, "virtual_accounts_twin")
        await result_repair.fix_row(old, "test")
        ch = result_repair.change_for(new)
        return twin_after_new, await accounts(mdb), await accounts(mdb, "virtual_accounts_twin"), ch
    twin1, gt, twin2, ch = asyncio.run(go())
    assert twin1 == {"fixed": (119.0, 0)}  # a new twin row: the twin's account
    assert gt == {"fixed": (119.0, 0)} and twin2 == twin1  # a migrated (pre-isolation) row: the shared = GOODTRADE account
    assert result_repair._key(ch) == f"{UID}:twin:fixed" and result_repair._acc_where(ch)[0] == "virtual_accounts_twin"
    assert result_repair._key({**ch, "account_ns": "goodtrade"}) == f"{UID}:fixed"  # GOODTRADE keys as before


def test_real_shadow_account_per_branch(monkeypatch):
    mdb = AsyncMongoMockClient()["rs"]
    monkeypatch.setattr(real_shadow, "db", ab.BranchDB(mdb))
    s = {**dbmod.DEFAULT_SETTINGS, "virtual_reset_at": None}

    async def go():
        await mdb.real_shadow_accounts.insert_one({"user_id": UID, "balance": 123.0, "mg_step": 1, "reset_at": None})
        gt = await real_shadow.get_account(UID, s)
        with ab.use(ab.TWIN):
            tw_acc = await real_shadow.get_account(UID, s)
            await real_shadow.db.real_shadow_accounts.find_one_and_update({"user_id": UID}, {"$inc": {"balance": -40.0}})
        return gt, tw_acc, await mdb.real_shadow_accounts.find_one({}, {"_id": 0}), await mdb.real_shadow_accounts_twin.find_one({}, {"_id": 0})
    gt, tw_acc, gt_doc, tw_doc = asyncio.run(go())
    assert gt["balance"] == 123.0 and gt_doc == {"user_id": UID, "balance": 123.0, "mg_step": 1, "reset_at": None}
    assert tw_acc["balance"] == 50000.0 and tw_doc["balance"] == 49960.0
