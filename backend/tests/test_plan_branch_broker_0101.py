"""plan_branch_source (01.01 audit of PR #45: broker deal results match the trader 27/34 DEMO, 6/7 REAL; our quotes 20/39).
«quote» (default): the Goodtrade plan branch is picked by our PO quote, unchanged. «broker»: by the broker's result of the previous
leg's PO deal; no result by the deadline → the quote decides, with a note; the entry never leaves later than +0.5 s after the close.
A broker draw follows draw_policy (PR #45)."""
import asyncio
from datetime import datetime, timedelta

import pytest
from mongomock_motor import AsyncMongoMockClient

from test_goodtrade_session_chain import UID, seed, replay, sim  # noqa: F401  (sets env + stubs before engine)
from test_goodtrade_plan_series import BUY, SELL, bets, hm, first_entry, minute, moves, plans  # noqa: E402
import db as dbmod  # noqa: E402
import engine  # noqa: E402
import plan_branch  # noqa: E402



@pytest.fixture(autouse=True)
def fresh_results(monkeypatch):
    monkeypatch.setattr(plan_branch, "_RESULTS", {})  # the fake PO reuses deal ids po-1, po-2 … in every test


def broker(sim, monkeypatch, script=None, delay=0.0):
    """Fake PO check_win: script maps the bet number (1 = 10:47) to a forced broker result; delay = extra seconds after expiry."""
    orig = sim.po.check_win

    async def check_win(trade_id, timeout):
        r = await orig(trade_id, timeout)
        n = int(trade_id.split("-")[1])
        res = (script or {}).get(n)
        if res:
            amount = r["amount"]
            r = {**r, "result": res, "profit": round(amount * 0.9, 2) if res == "win" else (-amount if res == "loss" else 0.0)}
        wait = delay.get(n, 0.0) if isinstance(delay, dict) else delay
        if wait:
            await asyncio.sleep(wait)
        return r

    monkeypatch.setattr(sim.po, "check_win", check_win)


def run(sim, source=None, policy=None, ch_over=None, text=None):
    async def go():
        over = {**({"plan_branch_source": source} if source else {}), **({"draw_policy": policy} if policy else {})}
        await seed(sim, candle_sync=True, ch_over=ch_over, **over)
        await replay(sim, first_entry(sim, text or BUY.format(t="10:47", n="10:48")))
        return (await plans(sim))["10:48"]
    return asyncio.run(go())


def close_ts(sim, i=2):
    return minute(sim, i).timestamp()


# ── unit ─────────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_default_is_quote_and_values_are_validated():
    assert dbmod.DEFAULT_SETTINGS["plan_branch_source"] == "quote"
    assert plan_branch.source({}) == "quote" and plan_branch.source({"plan_branch_source": "broker"}) == "broker"
    assert plan_branch.source({"plan_branch_source": "other"}) == "quote" and plan_branch.source(None) == "quote"


def test_settings_api_accepts_only_quote_or_broker():
    from pydantic import BaseModel, Field, ValidationError
    import re
    src = open(engine.__file__.replace("engine.py", "server.py"), encoding="utf-8").read()
    line = next(x for x in src.splitlines() if x.strip().startswith("plan_branch_source:"))
    pattern = re.search(r'pattern="([^"]+)"', line).group(1)

    class M(BaseModel):
        plan_branch_source: str | None = Field(None, pattern=pattern)
    assert M(plan_branch_source="broker").plan_branch_source == "broker" and M(plan_branch_source="quote")
    with pytest.raises(ValidationError):
        M(plan_branch_source="deal")


def test_deadline_entry_window_and_reversed_result():
    c = 1000.0
    assert plan_branch.deadline(c, c - 0.6) == pytest.approx(c + 0.3)      # usual leg (sent -0.6): never past +0.3
    assert plan_branch.deadline(c, c - 1.0) == pytest.approx(c + 0.0)      # 1 s after that deal's close
    assert plan_branch.deadline(c, None) == pytest.approx(c + 0.3)
    assert engine.in_entry_window(c, c - 0.6) and not engine.in_entry_window(c, c + 0.2)
    assert engine.in_entry_window(c, c + 0.5, 0.5) and not engine.in_entry_window(c, c + 0.51, 0.5)
    assert engine.in_entry_window(c, c - 0.6, 0.5) and not engine.in_entry_window(c, c - 1.2, 0.5)
    assert plan_branch.trader_result({"direction": "put", "signal_direction": "call"}, "win") == "loss"
    assert plan_branch.trader_result({"direction": "call", "signal_direction": "call"}, "win") == "win"
    assert plan_branch.trader_result({"direction": "put", "signal_direction": "call"}, "draw") == "draw"
    plan_branch.note_result("x-1", {"result": "maybe"})
    assert "x-1" not in plan_branch._RESULTS


def test_wait_result_states():
    mdb = AsyncMongoMockClient()["pb"]
    c = datetime(2027, 1, 1, 9, 0).timestamp()
    iso = lambda ts: datetime.fromtimestamp(ts).isoformat()  # noqa: E731

    async def go():
        t = {"id": "t1", "user_id": "u", "signal_id": "s1", "kind": "pocket", "po_trade_id": "po-a", "status": "open", "amount": 5.0,
             "asset": "EURUSD_otc", "direction": "call", "expiry": 60, "account": "real", "sent_at": iso(c - 60.6)}
        await mdb.trades.insert_one(dict(t))
        none = await plan_branch.wait_result(mdb, "u", "nope", c, lambda: c - 0.9)
        plan_branch.note_result("po-a", {"id": "po-a", "asset": "EURUSD_otc", "amount": 5.0, "profit": -5.0, "result": "loss"})
        got = await plan_branch.wait_result(mdb, "u", "s1", c, lambda: c - 0.4)
        await mdb.trades.insert_one({**t, "id": "t2", "signal_id": "s2", "po_trade_id": "po-b", "sent_at": iso(c - 59.5)})
        late = await plan_branch.wait_result(mdb, "u", "s2", c, lambda: c - 0.9)
        return none, got, late

    none, got, late = asyncio.run(go())
    assert none["state"] == "none"
    assert got["state"] == "result" and got["result"] == "loss" and got["account"] == "real"
    # a deal sent at +0.5 closes at +0.5: after the last decision moment (+0.3) — no waiting at all, the quote decides
    assert late["state"] == "late" and late["waited_s"] == 0.0 and "ветка по котировке" in plan_branch.fallback_note(late)


# ── simulation (virtual clock, fake PO DEMO) ────────────────────────────────────────────────────────────────────────

def test_quote_mode_unchanged_even_when_broker_disagrees(sim, monkeypatch):
    moves(sim, m47=1)                              # our quotes: the 10:47 buy won → «если зайдёт» → продадим
    broker(sim, monkeypatch, {1: "loss"})          # the broker says it lost
    plan = run(sim)
    assert plan["decide"]["branch"] == "win" and "branch_source" not in plan["decide"], plan["decide"]
    assert [(b["minute"], b["direction"]) for b in bets(sim)] == [("10:47", "call"), ("10:48", "put")]
    assert not plan["parsed"].get("overlap") and "брокер" not in plan["note"]
    assert close_ts(sim) - bets(sim)[1]["at"] >= 0.5


def test_broker_mode_follows_broker_result(sim, monkeypatch):
    moves(sim, m47=1)
    broker(sim, monkeypatch, {1: "loss"})
    plan = run(sim, "broker")
    d = plan["decide"]
    assert d["branch_source"] == "broker" and d["branch"] == "loss" and d["broker_result"] == "loss", d
    assert d["quote_result"] == "win" and d["broker_vs_quote"] == "расходится"
    b = bets(sim)
    assert [(x["minute"], x["direction"]) for x in b] == [("10:47", "call"), ("10:48", "call")]     # перекрытие покупка
    assert plan["parsed"]["overlap"]["depth"] == 1 and b[1]["amount"] > b[0]["amount"]
    assert "по итогу брокера PO DEMO (проигрыш" in plan["note"] and "расходится" in plan["note"], plan["note"]
    # the broker answered at the deal's close (-0.6 s): the entry still left inside the usual window, not later than :00.5
    assert -0.5 <= close_ts(sim) - b[1]["at"] <= 1.0


def test_broker_mode_agreeing_result(sim, monkeypatch):
    moves(sim, m47=1)
    plan = run(sim, "broker")
    d = plan["decide"]
    assert d["branch_source"] == "broker" and d["branch"] == "win" and d["broker_vs_quote"] == "совпадает", d
    assert [(b["minute"], b["direction"]) for b in bets(sim)] == [("10:47", "call"), ("10:48", "put")]


def test_broker_result_late_falls_back_to_quote_and_enters_by_half_second(sim, monkeypatch):
    moves(sim, m47=1)
    broker(sim, monkeypatch, {1: "loss"}, delay=2.0)    # the broker's answer comes ~+1.4 s after the close
    plan = run(sim, "broker")
    d = plan["decide"]
    assert d["branch_source"] == "quote" and d["branch"] == "win" and d["branch_broker"]["state"] == "timeout", d
    assert "итог брокера не пришёл" in plan["note"] and "ветка по котировке" in plan["note"], plan["note"]
    assert "итог брокера не пришёл" in d["branch_fallback"]
    b = bets(sim)
    assert [(x["minute"], x["direction"]) for x in b] == [("10:47", "call"), ("10:48", "put")]
    assert 0.0 <= b[1]["at"] - close_ts(sim) <= 0.5, b[1]["at"] - close_ts(sim)
    pocket = asyncio.run(sim.db.trades.find_one({"kind": "pocket", "signal_id": plan["id"]}, {"_id": 0}))
    assert pocket["status"] != "skipped" and pocket["s_before_close"] >= -0.5, pocket


def test_broker_mode_without_broker_deal_uses_quote(sim, monkeypatch):
    moves(sim, m47=1)
    plan = run(sim, "broker", ch_over={"real": False})
    d = plan["decide"]
    assert not sim.po.placed and d["branch_source"] == "quote" and d["branch"] == "win" and d["branch_broker"]["state"] == "none", d
    assert "сделки брокера по прошлому входу нет" in d["branch_fallback"] and "сделки брокера по прошлому входу нет" in plan["note"], plan["note"]


@pytest.mark.parametrize("policy,overlap,amount_x", [(None, False, 1.0), ("count_as_loss", True, None)], ids=["refund", "as-loss"])
def test_broker_draw_follows_draw_policy(sim, monkeypatch, policy, overlap, amount_x):
    moves(sim, m47=1)                               # quotes: win; the broker: draw (stake refunded)
    broker(sim, monkeypatch, {1: "draw"})
    plan = run(sim, "broker", policy=policy)
    d = plan["decide"]
    assert d["branch_source"] == "broker" and d["broker_result"] == "draw", d
    b = bets(sim)
    assert [(x["minute"], x["direction"]) for x in b] == [("10:47", "call"), ("10:48", "call")]
    assert bool(plan["parsed"].get("overlap")) is overlap
    if overlap:
        assert d["branch"] == "loss" and b[1]["amount"] > b[0]["amount"]
    else:
        assert d.get("draw") is True and d["draw_policy"] == "refund_same_step" and b[1]["amount"] == b[0]["amount"] * amount_x
        assert "ничья по итогу брокера PO DEMO (ничья" in plan["note"], plan["note"]


def test_late_broker_entry_does_not_cascade(sim, monkeypatch):
    """10:48 entered late (+0.3 s, the broker's 10:47 result was late) → its deal closes at 10:49:00.3, after the last decision
    moment: 10:49 is decided by the quote at once and entered at the usual moment (no wait, no drift into the next minute)."""
    moves(sim, m47=1, m48=-1)
    broker(sim, monkeypatch, delay={1: 2.0})

    async def go():
        await seed(sim, candle_sync=True, plan_branch_source="broker")
        msgs = first_entry(sim, BUY.format(t="10:47", n="10:48"))
        t = minute(sim, 2)
        msgs.append((t + timedelta(seconds=15), SELL.format(t=hm(t), n=hm(t + timedelta(minutes=1)))))
        await replay(sim, msgs)
        return await plans(sim)

    p = asyncio.run(go())
    d48, d49 = p["10:48"]["decide"], p["10:49"]["decide"]
    assert d48["branch_broker"]["state"] == "timeout" and d48.get("entry_late_s") == 0.5, d48
    assert d49["branch_broker"]["state"] == "late" and not d49.get("entry_late_s"), d49
    b = bets(sim)
    assert [(x["minute"], x["direction"]) for x in b] == [("10:47", "call"), ("10:48", "put"), ("10:49", "call")], b
    assert 0.5 <= close_ts(sim, 3) - b[2]["at"] <= 1.0
