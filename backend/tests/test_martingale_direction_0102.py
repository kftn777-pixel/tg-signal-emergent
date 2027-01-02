"""02.01.2027 «бот при выигрыше умножает на множитель следующую ставку, а при проигрыше нет — надо наоборот».

The rule (mg_rule, one place): LOSS → next stake × multiplier (step + 1), WIN → base stake (step 0), DRAW → draw_policy
(«refund_same_step»: same step / same stake; «count_as_loss»: as a loss); the step is read from the row's own `result` only.

Reproduced in production data (GET /api/trades, admin, 01.01–02.01):
* «Тестовая сессия Goodtrade» 01.01 19:31 and 02.01 06:27 UTC: every leg after «С первого раза» (WIN) was an overlap ×2.5
  (200 win → 500, 1250 win → 3125; 20 of 20 transitions after a win multiplied) — test_session scripted «перекрытие» after a win
  and its stake multiplied the previous leg whatever its result;
* engine.overlap_amount multiplied the previous leg's stake without looking at its result (a trader's «перекрытие» after our
  own WIN, the REAL-сверка and the Pocket Option overlap took × multiplier too);
* rows repaired by PR #48 (result back from the broker's to the row's own prices) keep the next stake that had followed the
  broker: 144 of 171 decidable pairs read «WIN → ×2.5» / «LOSS → base» (analysis only, no rewrite here — docs/MARTINGALE.md).
"""
import asyncio
from datetime import datetime, timedelta

import pytest

from test_goodtrade_session_chain import UID, seed, sim  # noqa: F401  (sets env + stubs before engine)
import engine  # noqa: E402
import mg_rule  # noqa: E402
import real_shadow  # noqa: E402
import test_session  # noqa: E402

MG_STRATEGIES = ("martingale", "fixed_martingale", "percent_martingale")
SEQ = ("win", "loss", "draw", "loss", "loss", "win")
MG = {"mg_base": 200.0, "fixed_amount": 200.0, "percent": 0.5, "mg_multiplier": 2.5, "mg_max_steps": 3, "virtual_start_balance": 50000.0}


# ---------- the helper ----------

def test_next_step_loss_up_win_reset_draw_same():
    steps, step = [], 0
    for res in SEQ:
        step = mg_rule.next_step(step, res, 3)
        steps.append(step)
    # win→0, loss→1, draw→1 (refund, same step), loss→2, loss→3, win→0
    assert steps == [0, 1, 1, 2, 3, 0]
    assert mg_rule.next_step(3, "loss", 3) == 0  # past max_steps the chain is over
    assert mg_rule.next_step(2, None, 3) == 2 and mg_rule.next_step(2, "open", 3) == 2


def test_draw_count_as_loss_advances_the_step():
    assert mg_rule.next_step(1, "draw", 3, "count_as_loss") == 2
    assert mg_rule.next_step(1, "draw", 3, "refund_same_step") == 1
    assert engine.next_mg_step(1, "draw", 3, "count_as_loss") == 2
    assert engine.next_mg_step(1, "draw", 3) == 1


@pytest.mark.parametrize("prev,policy,expected", [
    ("loss", None, 500.0), ("win", None, 200.0), ("draw", None, 200.0), ("draw", "count_as_loss", 500.0), (None, None, 500.0)])
def test_chain_stake(prev, policy, expected):
    assert mg_rule.chain_stake(200.0, prev, 2.5, 200.0, policy) == expected


def test_row_result_ignores_broker_result():
    row = {"result": "win", "broker_result": {"account": "demo", "result": "loss"}}
    assert mg_rule.row_result(row) == "win"
    assert mg_rule.next_step(1, mg_rule.row_result(row), 3) == 0


# ---------- every martingale strategy through engine.run_virtual (account step) ----------

def _plain_chain(sim, strategy, outcomes, policy=None):
    t0 = int(sim.clock.t // 60) * 60 + 60
    moves = {t0 + 120 * i: {"win": 1, "loss": -1, "draw": 0}[o] for i, o in enumerate(outcomes)}
    sim.market.moves = {**{t0 + 120 * i + 60: 0 for i in range(len(outcomes))}, **moves}  # one candle per trade, a flat one between

    async def go():
        await seed(sim, **MG, **({"draw_policy": policy} if policy else {}))
        from db import ensure_virtual_accounts, get_settings
        await ensure_virtual_accounts(UID)
        await sim.db.virtual_accounts.update_many({"user_id": UID}, {"$set": {"balance": MG["virtual_start_balance"], "mg_step": 0}})
        s = await get_settings(UID)
        for i in range(len(outcomes)):
            await sim.clock.advance_to(t0 + 120 * i)
            vol = asyncio.get_running_loop().create_future()
            vol.set_result(None)
            ctx = {"uid": UID, "sig_id": f"sig-{i}", "channel_id": "own:test", "channel": "Свой: тест", "mult": 1.0, "ch": None, "vol_task": vol}
            p = {"is_signal": True, "asset": "EURUSD", "po_asset": "EURUSD_otc", "direction": "call", "expiry_seconds": 60}
            task = asyncio.ensure_future(engine.run_virtual(ctx, p, s))
            await sim.clock.advance_to(t0 + 120 * i + 90)
            await asyncio.wait_for(task, 5)
        rows = await sim.db.trades.find({"user_id": UID, "kind": "virtual", "strategy": strategy, "shadow": {"$ne": True}}, {"_id": 0}).to_list(50)
        acc = await sim.db.virtual_accounts.find_one({"user_id": UID, "strategy": strategy}, {"_id": 0})
        return sorted(rows, key=lambda r: r["signal_id"]), acc, s
    return asyncio.run(go())


@pytest.mark.parametrize("strategy", MG_STRATEGIES)
def test_every_martingale_strategy_multiplies_after_loss_resets_after_win(sim, strategy):
    rows, acc, s = _plain_chain(sim, strategy, SEQ + ("win",))
    assert [r["result"] for r in rows] == list(SEQ) + ["win"]
    # stake step of each trade = the step after the previous row's own result
    assert [r["mg_step"] for r in rows] == [0, 0, 1, 1, 2, 3, 0]
    balance = s["virtual_start_balance"]
    for r in rows:
        assert r["amount"] == engine.calc_amount(strategy, s, balance, r["mg_step"]), r
        balance = r["balance_after"]
    assert acc["mg_step"] == 0
    # after a WIN never a bigger stake, after a LOSS always × multiplier
    for a, b in zip(rows, rows[1:]):
        if a["result"] == "win":
            assert b["mg_step"] == 0
        elif a["result"] == "loss":
            assert b["mg_step"] == a["mg_step"] + 1


def test_draw_count_as_loss_multiplies_the_next_stake(sim):
    rows, _, _ = _plain_chain(sim, "fixed_martingale", ("loss", "draw", "win"), policy="count_as_loss")
    assert [(r["result"], r["mg_step"], r["amount"]) for r in rows] == [("loss", 0, 200.0), ("draw", 1, 500.0), ("win", 2, 1250.0)]


# ---------- overlaps (Goodtrade/twin/trader's «перекрытие», REAL-сверка, Pocket Option) ----------

async def _prev(sim, result, status="closed", kind="virtual", strategy="martingale", amount=500.0):
    await sim.db.trades.insert_one({"id": "prev", "user_id": UID, "signal_id": "sig-prev", "kind": kind, "strategy": strategy,
                                    "amount": amount, "status": status, "result": result,
                                    "broker_result": {"account": "demo", "result": "loss" if result == "win" else "win"}})


OV = {"overlap": {"prev_signal_id": "sig-prev", "multiplier": 2.5, "depth": 2}}


@pytest.mark.parametrize("kind,strategy", [("virtual", "martingale"), ("virtual", engine.REAL_SHADOW_STRATEGY), ("pocket", None)])
@pytest.mark.parametrize("result,status,expected", [
    ("loss", "closed", 1250.0),  # a lost leg → × 2.5
    ("win", "closed", 200.0),    # 02.01: a won leg was multiplied too → now the base stake
    ("draw", "closed", 500.0),   # refund_same_step: the same stake
    (None, "open", 1250.0),      # the branch decided before the leg settled → × 2.5
])
def test_overlap_amount_follows_the_previous_leg_row(sim, kind, strategy, result, status, expected):
    async def go():
        await _prev(sim, result, status, kind, strategy or "percent_martingale")
        return await engine.overlap_amount(UID, OV, kind, strategy, 10000.0, 200.0, "refund_same_step")
    assert asyncio.run(go()) == expected


def test_overlap_amount_without_base_never_multiplies_after_win(sim):
    async def go():
        await _prev(sim, "win")
        return await engine.overlap_amount(UID, OV, "virtual", "martingale", 10000.0)
    assert asyncio.run(go()) == 500.0


def test_real_shadow_overlap_after_win_is_base(sim, monkeypatch):
    async def go():
        await _prev(sim, "win", strategy=engine.REAL_SHADOW_STRATEGY, amount=22.6)
        s = {**MG, "real_shadow_strategy": "fixed_martingale", "fixed_amount": 9.0}
        return await real_shadow.stake(UID, {"mult": 1.0}, OV, s, {"balance": 1776.18, "mg_step": 1}, engine)
    assert asyncio.run(go()) == 9.0


def test_pocket_overlap_passes_the_base_stake():
    from pathlib import Path
    src = (Path(engine.__file__).parent / "engine.py").read_text()
    assert 'overlap_amount(uid, p, "pocket", None, balance, round(min(calc_amount(s["strategy"], s, balance, 0)' in src
    assert 'overlap_amount(uid, p, "virtual", st, acc["balance"], round(min(calc_amount(st, s, acc["balance"], 0)' in src


# ---------- the test session (bug reproduced on production rows) ----------

# «Тестовая сессия Goodtrade» 02.01 06:27–06:31 UTC, strategy martingale (GET /api/trades): leg, result, stake
PROD_0102 = [(0, "win", 200.0), (1, "loss", 500.0), (2, "win", 1250.0), (3, "loss", 3125.0)]


def test_production_rows_0102_multiplied_after_win():
    # the old chain: every stake = previous × 2.5, whatever the previous result
    bad = [(a, b) for a, b in zip(PROD_0102, PROD_0102[1:]) if a[1] == "win" and b[2] > a[2]]
    assert len(bad) == 2
    # the same results replayed with the rule: after a win the base, after a loss × 2.5
    stakes, prev = [], None
    for _, res, _ in PROD_0102:
        stakes.append(200.0 if prev is None else mg_rule.chain_stake(stakes[-1], prev, 2.5, 200.0))
        prev = res
    assert stakes == [200.0, 200.0, 500.0, 200.0]


def test_generated_test_session_overlaps_only_after_minus(monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, zone=None):
            return datetime(2027, 1, 2, 9, 27, tzinfo=zone)

    monkeypatch.setattr(test_session, "datetime", FixedDatetime)
    msgs = [t for t, _ in test_session._messages("Europe/Moscow")[1:]]
    prev_report = None
    for text in msgs:
        if text in ("С первого раза", "Минус"):
            prev_report = text
        elif text.startswith("В "):
            assert ("перекрытие" in text.split(",")[0]) == (prev_report == "Минус"), (prev_report, text)


def test_test_session_stake_after_win_is_base(sim, monkeypatch):
    monkeypatch.setattr(test_session, "db", sim.db)
    settings = {**engine.DEFAULT_SETTINGS, **MG}
    channel = "test-session:t"
    ctx = {"uid": UID, "channel_id": channel, "channel": "Тестовая сессия Goodtrade", "sig_id": "s0", "mult": 1.0}
    p0 = {"asset": "USDJPY", "po_asset": "USDJPY_otc", "direction": "put", "expiry_seconds": 60, "session": True}

    async def go():
        test_session._trade_counts[channel] = 0
        await test_session.run_test_virtual(ctx, p0, settings)                     # leg 0: WIN (scripted)
        p1 = {**p0, "overlap": {"prev_signal_id": "s0", "multiplier": 2.5, "depth": 1}}
        await test_session.run_test_virtual({**ctx, "sig_id": "s1"}, p1, settings)  # overlap after the WIN → base, scripted LOSS
        p2 = {**p0, "overlap": {"prev_signal_id": "s1", "multiplier": 2.5, "depth": 2}}
        await test_session.run_test_virtual({**ctx, "sig_id": "s2"}, p2, settings)  # overlap after the LOSS → × 2.5
        rows = await sim.db.trades.find({"user_id": UID, "strategy": "martingale", "test_session": True}, {"_id": 0}).to_list(10)
        return {r["signal_id"]: (r["result"], r["amount"]) for r in rows}
    try:
        got = asyncio.run(go())
    finally:
        test_session._trade_counts.pop(channel, None)
    assert got == {"s0": ("win", 200.0), "s1": ("loss", 200.0), "s2": ("win", 500.0)}


# ---------- Goodtrade 02.01 10:00–10:11 МСК production chain stays consistent ----------

# CHF/JPY OTC legs of the martingale account (GET /api/trades): opened (UTC), series leg, result, stake
GT_0102 = [("07:01:59", 0, "win", 500.0), ("07:02:59", 0, "loss", 500.0), ("07:03:59", 1, "win", 1250.0),
           ("07:06:59", 0, "win", 500.0), ("07:07:59", 0, "win", 500.0), ("07:08:59", 0, "loss", 500.0), ("07:10:59", 2, "loss", 3125.0)]


def test_goodtrade_0102_chain_overlap_only_after_loss():
    for a, b in zip(GT_0102, GT_0102[1:]):
        if b[1] == a[1] + 1:
            assert a[2] == "loss" and b[3] == a[3] * 2.5, (a, b)
        if a[2] == "win":
            assert b[1] == 0 and b[3] == 500.0, (a, b)
