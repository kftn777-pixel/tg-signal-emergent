"""01.01.2027 17:01:59 (UI) BHDCNY_otc CALL «REAL · виртуальная сверка» $5.50: 18.29448 → 18.29583 recorded LOSS −5.50.

Production (syslog «plan result read 5a199098…: read win at 18.29583, settled loss (close 18.29583)» ×5 + the PO row «close None»):
the REAL-сверка / virtual legs settled WIN with the series decision price, then the account's own PO REAL deal on the same signal
(its own entry price, no prices stored) lost, and
  * engine.sync_virtual_to_broker rewrote result/profit of every closed virtual row of the signal to the broker's LOSS, prices kept;
  * engine.run_virtual (mirror of a PO deal without a close price) took the broker's result and the decision's close price.
Fix: a virtual row's result is read from its own recorded prices (result_guard.outcome); the broker's result is kept beside it
(broker_result); a mirrored deal without any close price is the only broker-settled row and is marked result_source=broker.
"""
import asyncio
import time
import types

import pytest
from mongomock_motor import AsyncMongoMockClient

import test_goodtrade_session_chain  # noqa: F401  (env + stubs before engine)
from test_goodtrade_overlap_after_win_1230 import eurhuf, legs  # noqa: E402
from test_goodtrade_session_chain import sim  # noqa: F401,E402
import db as dbmod  # noqa: E402
import engine  # noqa: E402
import prices  # noqa: E402
import real_shadow  # noqa: E402
import result_guard  # noqa: E402
import result_repair  # noqa: E402

UID = "user_tatyana_test"
SIG = "5a199098-test"
OPEN, CLOSE = 18.29448, 18.29583


@pytest.fixture
def mdb(monkeypatch):
    d = AsyncMongoMockClient()["result_0101"]
    for mod in (dbmod, engine, real_shadow, result_repair):
        monkeypatch.setattr(mod, "db", d)

    async def payout(*a, **kw):
        return 92, "pocket-real"

    async def settings(uid):
        return {**dbmod.DEFAULT_SETTINGS}
    monkeypatch.setattr(prices, "payout_now", payout)
    monkeypatch.setattr(result_repair, "get_settings", settings)
    monkeypatch.setattr(engine, "po_for", lambda uid: types.SimpleNamespace(connected=True, is_demo=False, account="real"))
    return d


def run(coro):
    return asyncio.run(coro)


def settings(**over):
    return {**dbmod.DEFAULT_SETTINGS, "strategy": "percent_martingale", "real_shadow_start_balance": 51.13, **over}


async def shadow_leg(d, direction="call", op=OPEN, cp=CLOSE, won=None):
    """The REAL-сверка leg of the screenshot: opened with the virtual accounts, settled with the series decision price."""
    won = result_guard.outcome(direction, op, cp) == "win" if won is None else won
    engine.register_decision(SIG, cp, "pocket-real", op, direction, won, engine.candle_color(op, cp), "next-leg")
    ctx = {"uid": UID, "sig_id": SIG, "channel_id": -1003659359280, "channel": "GOODTRADE СИГНАЛЫ", "mult": 1.0,
           "leg_open": {"t_open": time.time() - 61, "open_p": op, "src": "pocket-real"}}
    p = {"po_asset": "BHDCNY_otc", "asset": "BHDCNY_otc", "direction": direction, "expiry_seconds": 60, "session": True,
         "manual_amount": 5.5, "overlap": {"depth": 1, "prev_signal_id": "S0", "multiplier": 2.5}}
    await real_shadow.run_real_shadow(ctx, p, settings(), 0.0)
    return await d.trades.find_one({"signal_id": SIG, "kind": "virtual"}, {"_id": 0})


async def po_deal(d, result, direction="call", account="real"):
    await d.trades.insert_one({"id": "po-row", "user_id": UID, "signal_id": SIG, "kind": "pocket", "account": account, "status": "closed",
                               "direction": direction, "amount": 5.5, "result": result, "profit": -5.5 if result == "loss" else 5.06,
                               "closed_at": "2027-01-01T13:03:00+00:00", "open_price": None, "close_price": None})


def test_0101_screenshot_row_real_deal_loss_does_not_rewrite_a_rising_call(mdb):
    async def go():
        row = await shadow_leg(mdb)
        assert (row["open_price"], row["close_price"], row["result"], row["profit"]) == (OPEN, CLOSE, "win", 5.06)
        await po_deal(mdb, "loss")
        await engine.sync_virtual_to_broker(UID, SIG, settings())
        return await mdb.trades.find_one({"id": row["id"]}, {"_id": 0}), await mdb.trades.find_one({"id": "po-row"}, {"_id": 0})
    row, po = run(go())
    # main: result «loss», profit −5.5 with 18.29448 → 18.29583 on a CALL (the user's screenshot)
    assert row["result"] == result_guard.outcome("call", row["open_price"], row["close_price"]) == "win"
    assert row["profit"] == 5.06 and row["decision_result"] == "win" and row["decision_price"] == CLOSE
    assert row["broker_result"] == {"account": "real", "result": "loss", "trade_id": "po-row"}
    assert "broker_synced" not in row
    assert po["result"] == "loss" and po["profit"] == -5.5  # the PO deal record is never touched


@pytest.mark.parametrize("direction,op,cp,want", [
    ("call", OPEN, CLOSE, "win"), ("call", CLOSE, OPEN, "loss"), ("put", CLOSE, OPEN, "win"), ("put", OPEN, CLOSE, "loss"),
    ("call", OPEN, OPEN, "draw"), ("put", CLOSE, CLOSE, "draw"),
])
def test_outcome_both_directions_and_tie(direction, op, cp, want):
    assert result_guard.outcome(direction, op, cp) == engine.outcome(direction, op, cp) == want
    assert result_guard.profit_for(5.5, 92, want) == {"win": 5.06, "loss": -5.5, "draw": 0.0}[want]


def test_tie_ignores_float_noise():
    assert result_guard.outcome("call", 18.29583, 18.29583 + 1e-12) == "draw"
    assert result_guard.outcome("call", 0.1 + 0.2, 0.3) == "draw"
    assert result_guard.outcome("call", 18.29583, 18.29584) == "win"


@pytest.mark.parametrize("direction,op,cp,want", [("put", CLOSE, OPEN, "win"), ("put", OPEN, CLOSE, "loss"), ("call", OPEN, OPEN, "draw")])
def test_broker_disagreement_keeps_price_result_for_put_and_tie(mdb, direction, op, cp, want):
    async def go():
        row = await shadow_leg(mdb, direction, op, cp)
        await po_deal(mdb, "win" if want != "win" else "loss", direction)
        await engine.sync_virtual_to_broker(UID, SIG, settings())
        return await mdb.trades.find_one({"id": row["id"]}, {"_id": 0})
    row = run(go())
    assert row["result"] == want and row["profit"] == result_guard.profit_for(5.5, 92, want)
    assert row["broker_result"]["result"] != want


def test_guard_recomputes_a_contradicting_decision_before_the_write(mdb, caplog):
    async def go():
        # a decision that says «не зайдёт» for prices that rose: the row is written from its prices, with a warning
        return await shadow_leg(mdb, "call", OPEN, CLOSE, won=False)
    with caplog.at_level("WARNING", logger="result_guard"):
        row = run(go())
    assert row["result"] == "win" and row["profit"] == 5.06
    assert any("result guard run_real_shadow" in r.message and row["id"] in r.message for r in caplog.records)


def test_reconcile_path_guard_fixes_a_stored_contradiction_and_balance(mdb, caplog):
    async def go():
        await mdb.virtual_accounts.insert_one({"user_id": UID, "strategy": "fixed", "balance": 94.5, "mg_step": 1})
        await mdb.trades.insert_one({"id": "v1", "user_id": UID, "signal_id": SIG, "kind": "virtual", "strategy": "fixed", "status": "closed",
                                     "direction": "call", "amount": 5.5, "payout": 92, "open_price": OPEN, "close_price": CLOSE,
                                     "result": "loss", "profit": -5.5, "balance_after": 94.5, "overlap": False, "mg_step": 0})
        await po_deal(mdb, "loss")
        await engine.sync_virtual_to_broker(UID, SIG, settings())
        return await mdb.trades.find_one({"id": "v1"}, {"_id": 0}), await mdb.virtual_accounts.find_one({"user_id": UID}, {"_id": 0})
    with caplog.at_level("WARNING", logger="result_repair"):
        row, acc = run(go())
    assert (row["result"], row["profit"], row["balance_after"]) == ("win", 5.06, 105.06)
    assert row["result_guard"]["was"] == "loss" and acc["balance"] == 105.06
    assert any("result guard sync_virtual_to_broker" in r.message and "v1" in r.message for r in caplog.records)


def test_step_after_corrected_win_is_base(mdb):
    """A non-series virtual entry that won by its prices while the PO deal lost: the account's martingale step stays at the base
    (main: the broker sync rewrote the row to LOSS and moved mg_step 0 → 1, the next stake went up a step)."""
    async def go():
        await mdb.virtual_accounts.insert_one({"user_id": UID, "strategy": "martingale", "balance": 1005.06, "mg_step": 0})
        await mdb.trades.insert_one({"id": "v2", "user_id": UID, "signal_id": SIG, "kind": "virtual", "strategy": "martingale", "status": "closed",
                                     "direction": "call", "amount": 5.5, "payout": 92, "open_price": OPEN, "close_price": CLOSE,
                                     "result": "win", "profit": 5.06, "balance_after": 1005.06, "overlap": False, "mg_step": 0,
                                     "entry_correction_applied": 0.0})
        await po_deal(mdb, "loss")
        await engine.sync_virtual_to_broker(UID, SIG, settings())
        acc = await mdb.virtual_accounts.find_one({"user_id": UID}, {"_id": 0})
        return acc, await mdb.trades.find_one({"id": "v2"}, {"_id": 0})
    acc, row = run(go())
    assert acc["mg_step"] == 0 and acc["balance"] == 1005.06
    assert row["result"] == "win" and engine.calc_amount("martingale", settings(), acc["balance"], acc["mg_step"]) == \
        engine.calc_amount("martingale", settings(), acc["balance"], 0)


def test_mirror_deal_without_prices_is_the_only_broker_row_and_is_marked():
    assert result_guard.mismatch({"kind": "virtual", "status": "closed", "direction": "call", "open_price": OPEN, "close_price": None,
                                  "result": "loss", "result_source": "broker"}) is None
    assert result_guard.mismatch({"kind": "virtual", "status": "closed", "direction": "call", "open_price": OPEN, "close_price": CLOSE,
                                  "result": "loss"}) == "win"
    assert result_guard.mismatch({"kind": "pocket", "status": "closed", "direction": "call", "open_price": OPEN, "close_price": CLOSE,
                                  "result": "loss"}) is None


# ── maintenance: dry run by default, VIRTUAL rows only ──────────────────────────────────────────────────────────

async def seed_history(d):
    await d.virtual_accounts.insert_one({"user_id": UID, "strategy": "fixed", "balance": 989.0, "mg_step": 1})
    await d.real_shadow_accounts.insert_one({"user_id": UID, "balance": 56.19, "mg_step": 0})
    base = {"user_id": UID, "kind": "virtual", "status": "closed", "channel": "GOODTRADE СИГНАЛЫ", "asset": "BHDCNY_otc", "amount": 5.5, "payout": 92}
    rows = [
        # the mirror path: the fixed account was charged −5.5 for a rising CALL
        {**base, "id": "f1", "signal_id": "a", "strategy": "fixed", "direction": "call", "open_price": OPEN, "close_price": CLOSE, "result": "loss",
         "profit": -5.5, "balance_after": 994.5, "opened_at": "2027-01-01T13:01:59", "closed_at": "2027-01-01T13:02:59", "close_price_source": "pocket-real · решение серии",
         "overlap": True, "mg_step": 1},
        # a later fixed row: its balance_after moves with the correction
        {**base, "id": "f2", "signal_id": "b", "strategy": "fixed", "direction": "put", "open_price": CLOSE, "close_price": 18.296, "result": "loss",
         "profit": -5.5, "balance_after": 989.0, "opened_at": "2027-01-01T13:03:59", "closed_at": "2027-01-01T13:04:59", "overlap": False, "mg_step": 0},
        # REAL-сверка rewritten by the old broker sync: its balance never followed the broker → no balance delta
        {**base, "id": "s1", "signal_id": "a", "strategy": "real_shadow", "shadow": True, "direction": "call", "open_price": OPEN, "close_price": CLOSE,
         "result": "loss", "profit": -5.5, "balance_after": 56.19, "opened_at": "2027-01-01T13:01:59", "closed_at": "2027-01-01T13:02:59",
         "broker_synced": {"account": "real", "was": "win", "was_profit": 5.06}},
        {**base, "id": "ok", "signal_id": "c", "strategy": "fixed", "direction": "call", "open_price": OPEN, "close_price": CLOSE, "result": "win",
         "profit": 5.06, "opened_at": "2027-01-01T13:05:59", "closed_at": "2027-01-01T13:06:59"},
    ]
    await d.trades.insert_many([dict(r) for r in rows])
    # a PO deal record that «contradicts» the stream: never touched
    await d.trades.insert_one({"id": "po", "user_id": UID, "signal_id": "a", "kind": "pocket", "account": "real", "status": "closed", "direction": "call",
                               "open_price": OPEN, "close_price": CLOSE, "result": "loss", "profit": -5.5, "opened_at": "2027-01-01T13:01:59"})


def test_maintenance_dry_run_reports_and_changes_nothing(mdb):
    async def go():
        await seed_history(mdb)
        before = await mdb.trades.find({}, {"_id": 0}).to_list(100)
        rep = await result_repair.run()
        rep_post = await result_repair.repair(result_repair.RepairIn())
        after = await mdb.trades.find({}, {"_id": 0}).to_list(100)
        return rep, rep_post, before, after
    rep, rep_post, before, after = run(go())
    assert before == after
    assert rep["dry_run"] is True and rep_post["dry_run"] is True and "applied" not in rep
    assert rep["affected"] == 2 and {c["id"] for c in rep["samples"]} == {"f1", "s1"}
    assert rep["by_change"] == {"loss→win": 2} and rep["by_date"] == {"2027-01-01": 2} and rep["broker_synced"] == 1
    assert rep["balance_delta"] == {f"{UID}:fixed": 10.56, f"{UID}:real_shadow": 0.0}
    assert rep["first_opened_at"] == "2027-01-01T13:01:59"


def test_maintenance_apply_only_with_flag_virtual_rows_only(mdb):
    async def go():
        await seed_history(mdb)
        out = await result_repair.repair(result_repair.RepairIn(apply=True))
        rows = {t["id"]: t for t in await mdb.trades.find({}, {"_id": 0}).to_list(100)}
        fixed = await mdb.virtual_accounts.find_one({"user_id": UID}, {"_id": 0})
        shadow = await mdb.real_shadow_accounts.find_one({"user_id": UID}, {"_id": 0})
        again = await result_repair.run()
        return out, rows, fixed, shadow, again
    out, rows, fixed, shadow, again = run(go())
    assert out["dry_run"] is False and out["applied"] == 2 and again["affected"] == 0
    assert (rows["f1"]["result"], rows["f1"]["profit"], rows["f1"]["balance_after"]) == ("win", 5.06, 1005.06)
    assert rows["f2"]["balance_after"] == 999.56 and rows["f2"]["result"] == "loss"
    assert (rows["s1"]["result"], rows["s1"]["profit"], rows["s1"]["balance_after"]) == ("win", 5.06, 56.19)
    assert rows["s1"]["broker_result"] == {"account": "real", "result": "loss"}
    assert fixed["balance"] == 999.56 and shadow["balance"] == 56.19
    assert rows["po"]["result"] == "loss" and rows["po"]["profit"] == -5.5 and "result_repair" not in rows["po"]
    assert rows["ok"].get("result_repair") is None


def test_maintenance_resets_step_a_broker_sync_had_moved(mdb):
    async def go():
        await mdb.virtual_accounts.insert_one({"user_id": UID, "strategy": "martingale", "balance": 994.5, "mg_step": 1})
        await mdb.trades.insert_one({"id": "m1", "user_id": UID, "signal_id": "a", "kind": "virtual", "status": "closed", "strategy": "martingale",
                                     "direction": "call", "amount": 5.5, "payout": 92, "open_price": OPEN, "close_price": CLOSE, "result": "loss",
                                     "profit": -5.5, "balance_after": 994.5, "opened_at": "2027-01-01T13:01:59", "closed_at": "2027-01-01T13:02:59",
                                     "overlap": False, "mg_step": 0, "broker_synced": {"account": "real", "was": "win", "was_profit": 5.06}})
        out = await result_repair.run(do_apply=True)
        return out, await mdb.virtual_accounts.find_one({"user_id": UID}, {"_id": 0})
    out, acc = run(go())
    assert out["mg_steps_set"] == [{"user_id": UID, "strategy": "martingale", "mg_step": 0}]
    assert acc["mg_step"] == 0 and acc["balance"] == 1005.06


def test_repair_endpoint_is_admin_only():
    from auth import require_admin
    deps = {d.dependency for d in result_repair.router.dependencies}
    assert require_admin in deps and result_repair.router.prefix == "/api/admin/result-repair"


# ── replay: the 30.12 EUR/HUF session with a broker that disagrees with the quote stream on every deal ─────────

def test_1230_replay_broker_disagreeing_on_every_deal_leaves_rows_consistent(sim, monkeypatch):  # noqa: F811
    async def contrary(trade_id, timeout):
        bet = sim.po.placed[int(trade_id.split("-")[1]) - 1]
        await asyncio.sleep(bet["expiry"])
        res = {"win": "loss", "loss": "win"}.get(engine.outcome(bet["direction"], bet["open"], sim.market.price(sim.clock.t)), "draw")
        profit = round(bet["amount"] * 0.9, 2) if res == "win" else (-bet["amount"] if res == "loss" else 0.0)
        return {"id": trade_id, "asset": bet["asset"], "amount": bet["amount"], "profit": profit, "result": res}
    monkeypatch.setattr(sim.po, "check_win", contrary)
    monkeypatch.setattr(result_repair, "db", sim.db)
    r = eurhuf(sim, monkeypatch, settings={"mg_multiplier": 2.2}, ch={"mg_own": True, "mg_pct": 1, "mg_mult": 2.5, "mg_steps": 3})
    virtual = [t for t in r.all if t["kind"] == "virtual" and t["status"] == "closed"]
    pocket = [t for t in r.all if t["kind"] == "pocket" and t["status"] == "closed"]
    assert pocket and virtual, r.dump
    for t in virtual:  # every virtual row (5 strategies + REAL-сверка) reads as its prices say
        assert t["close_price"] is not None and t["result"] == engine.outcome(t["direction"], t["open_price"], t["close_price"]), t
        assert t["profit"] == result_guard.profit_for(t["amount"], t["payout"], t["result"]), t
    # the same legs, stakes and results as the 30.12 replay with an agreeing broker (test_1230_eurhuf_replay_overlap_only_after_a_loss)
    got = [(t["direction"], t["amount"], t["open_price"], t["close_price"], t["result"]) for t in legs(r.all)]
    assert got == [
        ("call", 200.0, 449.758, 450.189, "win"),
        ("put", 200.0, 450.189, 450.657, "loss"),
        ("put", 500.0, 450.657, 450.394, "win"),
        ("put", 200.0, 450.394, 450.637, "loss"),
        ("call", 500.0, 450.637, 449.718, "loss"),
        ("call", 1250.0, 449.718, 450.121, "win"),
    ], r.dump
    shadow = [t for t in virtual if t.get("shadow")]
    assert shadow and all(t["result"] == engine.outcome(t["direction"], t["open_price"], t["close_price"]) for t in shadow)
    assert any(t.get("broker_result") for t in virtual), "the broker's disagreeing result is kept beside the rows"
    assert run(result_repair.run())["affected"] == 0
