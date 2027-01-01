"""result-repair apply with a full snapshot and an exact, idempotent rollback (01.01.2027).

Production dry run: 1464 VIRTUAL rows contradict their own prices (loss→win 723, win→loss 686, 55 draws) on four accounts. The first
apply (PR #43) kept only `was`/`was_profit` per row: the account's previous martingale step, the later rows' balance_after and the
account balances before were not kept, and a failure half-way left a half-applied state. Now every document the apply changes is saved
whole under a repair_run_id before the first write, and POST /api/admin/result-repair/rollback puts it back byte for byte.
"""
import asyncio

import bson
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

import db as dbmod
import result_repair
from auth import require_admin

U1, U2 = "user_a_test", "user_b_test"
OPEN, CLOSE = 18.29448, 18.29583
DATA = ("trades", "virtual_accounts", "real_shadow_accounts")


@pytest.fixture
def mdb(monkeypatch):
    d = AsyncMongoMockClient()["result_rollback_0101"]
    monkeypatch.setattr(dbmod, "db", d)
    monkeypatch.setattr(result_repair, "db", d)

    async def settings(uid):
        return {**dbmod.DEFAULT_SETTINGS}
    monkeypatch.setattr(result_repair, "get_settings", settings)
    return d


def run(coro):
    return asyncio.run(coro)


def row(id_, uid, strategy, direction, op, cp, result, profit, opened, **kw):
    return {"id": id_, "user_id": uid, "kind": "virtual", "status": "closed", "strategy": strategy, "channel": "GOODTRADE СИГНАЛЫ",
            "asset": "BHDCNY_otc", "direction": direction, "amount": 5.5, "payout": 92, "open_price": op, "close_price": cp,
            "result": result, "profit": profit, "opened_at": f"2027-01-01T13:{opened:02d}:00", "closed_at": f"2027-01-01T13:{opened + 1:02d}:00",
            "signal_id": f"sig-{id_}", **kw}


async def seed(d):
    await d.virtual_accounts.insert_many([
        {"user_id": U1, "strategy": "fixed", "balance": 989.0, "mg_step": 1},
        {"user_id": U1, "strategy": "martingale", "balance": 994.5, "mg_step": 1},
        {"user_id": U1, "strategy": "percent", "balance": 50000, "mg_step": 0},  # an int balance keeps its type after the rollback
        {"user_id": U2, "strategy": "fixed", "balance": 100.0, "mg_step": 2, "note": "other fields stay"},
    ])
    await d.real_shadow_accounts.insert_one({"user_id": U1, "balance": 56.19, "mg_step": 0})
    await d.trades.insert_many([
        row("f1", U1, "fixed", "call", OPEN, CLOSE, "loss", -5.5, 1, balance_after=994.5, overlap=True, mg_step=1),
        row("f2", U1, "fixed", "put", CLOSE, 18.296, "loss", -5.5, 3, balance_after=989.0, overlap=False, mg_step=0),
        row("f3", U1, "fixed", "call", CLOSE, 18.296, "win", 5.06, 5, balance_after=994.06, candle_check={"ok": True}),
        row("m1", U1, "martingale", "call", OPEN, CLOSE, "loss", -5.5, 1, balance_after=994.5, overlap=False, mg_step=0,
            broker_synced={"account": "real", "was": "win", "was_profit": 5.06}),
        row("p1", U1, "percent", "put", OPEN, OPEN, "win", 5.06, 2, balance_after=50005.06, overlap=True, mg_step=0),
        row("p2", U1, "percent", "call", OPEN, CLOSE, "win", 5.06, 4, balance_after=50010.12),
        row("s1", U1, "real_shadow", "call", OPEN, CLOSE, "loss", -5.5, 1, shadow=True, balance_after=56.19,
            broker_synced={"account": "real", "was": "win", "was_profit": 5.06}),
        row("u1", U2, "fixed", "call", CLOSE, OPEN, "win", 5.06, 7, balance_after=105.06, overlap=False, mg_step=2,
            broker_synced={"account": "demo", "was": "loss", "was_profit": -5.5}, broker_result={"account": "demo", "result": "x", "trade_id": "po9"}),
        row("u2", U2, "fixed", "put", CLOSE, OPEN, "win", 5.06, 9, balance_after=100.0),
        row("ok", U1, "fixed", "call", OPEN, CLOSE, "win", 5.06, 11),
    ])
    await d.trades.insert_one({"id": "po", "user_id": U1, "signal_id": "sig-f1", "kind": "pocket", "account": "real", "status": "closed",
                               "direction": "call", "open_price": OPEN, "close_price": CLOSE, "result": "loss", "profit": -5.5})


async def dump(d) -> bytes:
    """Every stored document of the repaired collections, BSON-encoded (field order and value types included)."""
    out = b""
    for name in DATA:
        for doc in sorted(await d[name].find({}).to_list(None), key=lambda x: x["_id"]):
            out += name.encode() + bson.BSON.encode(doc)
    return out


def test_apply_then_rollback_restores_every_document_byte_for_byte(mdb):
    async def go():
        await seed(mdb)
        before = await dump(mdb)
        out = await result_repair.run(do_apply=True)
        applied = await dump(mdb)
        rows = {t["id"]: t for t in await mdb.trades.find({}, {"_id": 0}).to_list(None)}
        acc = {(a["user_id"], a["strategy"]): a for a in await mdb.virtual_accounts.find({}, {"_id": 0}).to_list(None)}
        run_doc = await mdb.result_repair_runs.find_one({"id": out["repair_run_id"]}, {"_id": 0})
        snaps = await mdb.result_repair_snapshots.find({"run_id": out["repair_run_id"]}).to_list(None)
        again = await result_repair.run()
        rb = await result_repair.rollback(out["repair_run_id"])
        return before, out, applied, rows, acc, run_doc, snaps, again, rb, await dump(mdb)
    before, out, applied, rows, acc, run_doc, snaps, again, rb, restored = run(go())
    assert applied != before and again["affected"] == 0
    assert out["applied"] == 5 and out["status"] == "applied" and out["repair_run_id"]
    assert {t: rows[t]["result"] for t in ("f1", "m1", "p1", "s1", "u1")} == {"f1": "win", "m1": "win", "p1": "draw", "s1": "win", "u1": "loss"}
    assert rows["f1"]["result_repair"]["repair_run_id"] == out["repair_run_id"]
    assert (rows["f1"]["balance_after"], rows["f2"]["balance_after"]) == (1005.06, 999.56)
    assert rows["f3"]["balance_after"] == pytest.approx(1004.62)  # the same float arithmetic as the earlier one $inc per row
    assert acc[(U1, "fixed")]["balance"] == 999.56 and acc[(U1, "martingale")] == {"user_id": U1, "strategy": "martingale", "balance": 1005.06, "mg_step": 0}
    assert acc[(U1, "percent")]["balance"] == pytest.approx(49994.94) and acc[(U2, "fixed")]["balance"] == pytest.approx(89.44)
    # the per-account summary before / after, kept with the run
    a = out["accounts"]
    assert a[f"{U1}:martingale"] == {"rows": 1, "by_change": {"loss→win": 1}, "results_before": {"loss": 1}, "results_after": {"win": 1},
                                     "profit_before": -5.5, "profit_after": 5.06, "balance_delta": 10.56, "balance_before": 994.5,
                                     "balance_after": 1005.06, "mg_step_before": 1, "mg_step_after": 0}
    assert a[f"{U1}:real_shadow"]["balance_before"] == a[f"{U1}:real_shadow"]["balance_after"] == 56.19
    assert out["by_user_summary"][U1]["rows"] == 4 and out["by_user_summary"][U2]["balance_delta"] == -10.56
    assert run_doc["status"] == "applied" and run_doc["accounts"] == a and run_doc["counts"]["rows"] == 5
    # the snapshot holds whole documents: every changed trade row, every later row whose balance_after moved, every account
    by_role = {}
    for s in snaps:
        by_role.setdefault(s["role"], set()).add(s.get("trade_id") or s["account"])
    assert by_role == {"row": {"f1", "m1", "p1", "s1", "u1"}, "later": {"f2", "f3", "p2", "u2"},
                       "account": {f"{U1}:fixed", f"{U1}:martingale", f"{U1}:percent", f"{U2}:fixed"}}
    m1 = next(s for s in snaps if s.get("trade_id") == "m1")
    assert m1["before"]["result"] == "loss" and m1["before"]["mg_step"] == 0 and "_id" in m1["before"]
    f3 = next(s for s in snaps if s.get("trade_id") == "f3")
    assert f3["fields"] == ["balance_after"] and f3["before"]["balance_after"] == 994.06 and f3["before"]["result"] == "win"
    assert set(f3["before"]) <= set(result_repair.LATER_FIELDS)
    mg = next(s for s in snaps if s["account"] == f"{U1}:martingale")
    assert mg["before"]["mg_step"] == 1 and mg["after"] == {"balance": 1005.06, "mg_step": 0}
    assert rb["status"] == "rolled_back" and rb["restored"] == 13 and rb["drift"] == rb["conflict"] == rb["uncertain"] == 0
    assert restored == before


def test_rollback_is_idempotent_and_unknown_id_is_404(mdb):
    async def go():
        await seed(mdb)
        before = await dump(mdb)
        rid = (await result_repair.run(do_apply=True))["repair_run_id"]
        first = await result_repair.rollback(rid)
        second = await result_repair.rollback(rid)
        third = await result_repair.rollback(rid)
        with pytest.raises(HTTPException) as e:
            await result_repair.rollback("nope")
        return before, first, second, third, await dump(mdb), e.value.status_code, await result_repair.run()
    before, first, second, third, after, code, dry = run(go())
    assert first["already"] is False and first["restored"] == 13
    assert second["already"] is True and second["restored"] == 0 and third == second
    assert after == before and code == 404
    assert dry["affected"] == 5  # rolled back: the contradictions are there again, a new apply is possible


class Killed(BaseException):
    """The process dies mid-apply: no handler runs."""


def _fail_on(monkeypatch, d, method, coll, nth, exc):
    cls = type(d[coll])
    orig = getattr(cls, method)
    calls = {"n": 0}

    async def wrapper(self, *a, **kw):
        if self.name == coll:
            calls["n"] += 1
            if calls["n"] == nth:
                raise exc
        return await orig(self, *a, **kw)
    monkeypatch.setattr(cls, method, wrapper)


@pytest.mark.parametrize("method,coll,nth", [("update_one", "trades", 4), ("find_one_and_update", "virtual_accounts", 3),
                                              ("update_one", "trades", 9)])
def test_failure_half_way_is_rolled_back_before_the_error(mdb, monkeypatch, method, coll, nth):
    async def go():
        await seed(mdb)
        before = await dump(mdb)
        with monkeypatch.context() as m:
            _fail_on(m, mdb, method, coll, nth, RuntimeError("mongo write failed"))
            with pytest.raises(HTTPException) as e:
                await result_repair.run(do_apply=True)
        rid = e.value.detail["repair_run_id"]
        return before, e.value, await dump(mdb), await mdb.result_repair_runs.find_one({"id": rid}, {"_id": 0}), rid
    before, err, after, run_doc, rid = run(go())
    assert err.status_code == 500 and err.detail["rolled_back"]["status"] == "failed_rolled_back"
    assert run_doc["status"] == "failed_rolled_back" and "mongo write failed" in run_doc["error"]
    assert after == before, "nothing half-applied"
    assert run(result_repair.rollback(rid))["already"] is True


def test_killed_mid_apply_leaves_a_run_that_rollback_restores_exactly(mdb, monkeypatch):
    async def go():
        await seed(mdb)
        before = await dump(mdb)
        with monkeypatch.context() as m:
            _fail_on(m, mdb, "update_one", "trades", 5, Killed())
            with pytest.raises(Killed):
                await result_repair.run(do_apply=True)
        half = await dump(mdb)
        left = await mdb.result_repair_runs.find_one({}, {"_id": 0})
        with pytest.raises(HTTPException) as busy:
            await result_repair.run(do_apply=True)
        rb = await result_repair.rollback(left["id"])
        return before, half, left, busy.value.status_code, rb, await dump(mdb), await result_repair.run(do_apply=True)
    before, half, left, busy, rb, after, again = run(go())
    assert half != before and left["status"] == "applying"
    assert busy == 409, "no second apply over an unfinished run"
    assert rb["status"] == "rolled_back" and rb["uncertain"] == rb["conflict"] == 0
    assert after == before
    assert again["applied"] == 5 and again["repair_run_id"] != left["id"]


def test_rollback_after_live_trades_moves_balances_back_and_keeps_new_results(mdb):
    async def go():
        await seed(mdb)
        rid = (await result_repair.run(do_apply=True))["repair_run_id"]
        # a new virtual trade settles on the martingale account after the repair: +5.06, step stays 0
        await mdb.virtual_accounts.update_one({"user_id": U1, "strategy": "martingale"}, {"$inc": {"balance": 5.06}})
        # and the fixed account moves its step
        await mdb.virtual_accounts.update_one({"user_id": U1, "strategy": "fixed"}, {"$set": {"mg_step": 3}})
        rb = await result_repair.rollback(rid)
        acc = {a["strategy"]: a for a in await mdb.virtual_accounts.find({"user_id": U1}, {"_id": 0}).to_list(None)}
        rows = {t["id"]: t for t in await mdb.trades.find({}, {"_id": 0}).to_list(None)}
        return rb, acc, rows
    rb, acc, rows = run(go())
    assert acc["martingale"]["balance"] == pytest.approx(994.5 + 5.06) and acc["martingale"]["mg_step"] == 1
    assert acc["fixed"]["balance"] == 989.0 and acc["fixed"]["mg_step"] == 3, "a step moved by a later trade is not overwritten"
    assert rb["drift"] == 1 and rb["conflict"] == 0 and rb["restored"] == 12
    assert all("result_repair" not in rows[t] for t in ("f1", "m1", "p1", "s1", "u1")) and rows["f1"]["result"] == "loss"


def test_apply_skips_a_row_fixed_meanwhile_and_accounts_follow_only_applied_rows(mdb):
    async def go():
        await seed(mdb)
        changes = await result_repair.scan()
        await mdb.trades.update_one({"id": "u1"}, {"$set": {"result": "loss", "profit": -5.5}})  # fixed by the live guard meanwhile
        out = await result_repair.apply(changes)
        return out, await mdb.virtual_accounts.find_one({"user_id": U2}, {"_id": 0})
    out, u2 = run(go())
    assert out["applied"] == 4 and f"{U2}:fixed" not in out["accounts"] and u2["balance"] == 100.0


def test_dry_run_full_returns_every_row_and_predicts_the_balances(mdb):
    async def go():
        await mdb.virtual_accounts.insert_one({"user_id": U1, "strategy": "fixed", "balance": 1000.0, "mg_step": 0})
        await mdb.trades.insert_many([row(f"r{i:02d}", U1, "fixed", "call", OPEN, CLOSE, "loss", -5.5, 0, balance_after=None,
                                          opened_at=f"2027-01-01T10:{i:02d}:00", closed_at=f"2027-01-01T10:{i:02d}:59") for i in range(60)])
        short, full = await result_repair.run(), await result_repair.run(full=True)
        out = await result_repair.run(do_apply=True)
        return short, full, out, await mdb.virtual_accounts.find_one({}, {"_id": 0}), await result_repair.run(full=True)
    short, full, out, acc, again = run(go())
    assert short["affected"] == full["affected"] == 60 and len(short["samples"]) == 50 and "rows" not in short
    assert [c["id"] for c in full["rows"]] == [f"r{i:02d}" for i in range(60)]
    pred = full["accounts"][f"{U1}:fixed"]
    assert pred["balance_before"] == 1000.0 and pred["balance_after"] == pytest.approx(acc["balance"]) == pytest.approx(1000 + 60 * 10.56)
    assert out["accounts"][f"{U1}:fixed"]["balance_after"] == acc["balance"]
    assert full["by_user_summary"][U1]["rows"] == 60
    assert again["affected"] == 0 and again["rows"] == []


def test_http_routes_admin_only_full_apply_rollback_runs(mdb):
    paths = {(r.path, tuple(sorted(r.methods))) for r in result_repair.router.routes}
    assert ("/api/admin/result-repair/rollback", ("POST",)) in paths and ("/api/admin/result-repair/runs", ("GET",)) in paths
    assert all(require_admin in {d.dependency for d in r.dependencies} for r in result_repair.router.routes)
    app = FastAPI()
    app.include_router(result_repair.router)
    app.dependency_overrides[require_admin] = lambda: {"user_id": "admin"}
    c = TestClient(app)
    run(seed(mdb))
    before = run(dump(mdb))
    dry = c.get("/api/admin/result-repair", params={"full": 1}).json()
    assert dry["dry_run"] is True and len(dry["rows"]) == dry["affected"] == 5
    out = c.post("/api/admin/result-repair", json={"apply": True}).json()
    assert out["applied"] == 5 and c.get("/api/admin/result-repair").json()["affected"] == 0
    listed = c.get("/api/admin/result-repair/runs").json()
    assert listed[0]["id"] == out["repair_run_id"] and listed[0]["status"] == "applied"
    det = c.get(f"/api/admin/result-repair/runs/{out['repair_run_id']}", params={"rows": 1}).json()
    assert {s.get("trade_id") or s["account"] for s in det["snapshot"]} >= {"f1", "m1", "p1", "s1", "u1"}
    r1 = c.post("/api/admin/result-repair/rollback", json={"repair_run_id": out["repair_run_id"]}).json()
    r2 = c.post("/api/admin/result-repair/rollback", json={"repair_run_id": out["repair_run_id"]}).json()
    assert r1["status"] == "rolled_back" and r2["already"] is True
    assert run(dump(mdb)) == before
