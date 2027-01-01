"""Goodtrade conditional plans: candle-colour result, branch directions from the text, the 3-overlap series and entry timing.

Same offline simulation as test_goodtrade_session_chain (virtual clock, mongomock, fake Pocket Option DEMO).
"""
import asyncio
from datetime import datetime, timedelta

import pytest

from test_goodtrade_session_chain import MSK, UID, replay, report, seed, sim  # noqa: F401  (sets env + stubs before engine)
import engine  # noqa: E402
from session_parser import parse_session  # noqa: E402

BUY = "В {t} открыли покупку, если сделка зайдёт, в {n} продадим, если сделка не зайдёт, в {n} перекрытие покупка"
SELL = "В {t} открыли продажу, если сделка зайдёт, в {n} купим, если сделка не зайдёт, в {n} перекрытие продажа"
OVER_BUY = "В {t} открыли перекрытие покупки, если сделка зайдёт, в {n} купим, если сделка не зайдёт, в {n} перекрытие покупка"


def hm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def minute(sim, i: int) -> datetime:
    return sim.start + timedelta(minutes=i)


def moves(sim, **by_minute):
    """by_minute: m47=-1 → the 10:47 candle goes down (0 = flat)."""
    for k, v in by_minute.items():
        sim.market.moves[int(sim.start.replace(minute=int(k[1:])).timestamp())] = v


def first_entry(sim, text: str, sec: int = -3):
    """Pair, then the trader's first entry posted just before its candle (bot enters it at the boundary), so every plan decides on our own trade."""
    return [(sim.start + timedelta(seconds=5), "EUR/USD OTC"), (minute(sim, 1) + timedelta(seconds=sec), text)]


async def plans(sim):
    rows = await sim.db.signals.find({"text": {"$regex": "^\\[план"}}, {"_id": 0}).to_list(50)
    return {r["text"][6:11]: r for r in rows}


def bets(sim):
    return [{**b, "minute": datetime.fromtimestamp(b["at"] + 0.5 + 0.5, MSK).strftime("%H:%M")} for b in sim.po.placed]


# ── 1. Result of the previous entry = colour of its candle ──────────────────────────────────────────────────────

def test_candle_colour_semantics():
    assert engine.candle_color(1.0, 1.1) == "green" and engine.candle_color(1.1, 1.0) == "red" and engine.candle_color(1.0, 1.0) == "doji"
    assert engine.entry_won("call", "green") and not engine.entry_won("call", "red")
    assert engine.entry_won("put", "red") and not engine.entry_won("put", "green")
    assert not engine.entry_won("call", "doji") and not engine.entry_won("put", "doji")


@pytest.mark.parametrize("text,move,branch,direction,overlap", [
    (BUY, 1, "win", "put", False),     # BUY + green = win  → «если зайдёт» → продадим
    (BUY, -1, "loss", "call", True),   # BUY + red   = loss → «если не зайдёт» → перекрытие покупка
    (SELL, -1, "win", "call", False),  # SELL + red  = win  → купим
    (SELL, 1, "loss", "put", True),    # SELL + green = loss → перекрытие продажа
    (BUY, 0, "loss", "call", False),   # doji = not won; draw_policy refund_same_step: the same buy again, no overlap (DRAW_POLICY.md)
], ids=["buy-green-win", "buy-red-loss", "sell-red-win", "sell-green-loss", "doji-not-won"])
def test_branch_from_candle_colour_and_text_directions(sim, text, move, branch, direction, overlap):
    moves(sim, m46=0 if move == 0 else 1, m47=move)

    async def go():
        await seed(sim, candle_sync=True)
        await replay(sim, first_entry(sim, text.format(t="10:47", n="10:48")))
        return (await plans(sim))["10:48"], await sim.db.trades.find({"user_id": UID, "kind": "pocket"}, {"_id": 0}).to_list(10)

    plan, trades = asyncio.run(go())
    color = {1: "green", -1: "red", 0: "doji"}[move]
    assert plan["status"] == "done" and plan["decide"]["branch"] == branch and plan["decide"]["color"] == color, plan
    assert plan["decide"]["basis"] in ("po_entry", "po_deal", "po_stream") and bool(plan["decide"].get("doji")) is (move == 0)
    assert [(b["minute"], b["direction"]) for b in bets(sim)] == [("10:47", "call" if text == BUY else "put"), ("10:48", direction)]
    assert bool(plan["parsed"].get("overlap")) is overlap
    # the price the decision used is kept on the previous trade and compared with its real settlement later
    first = next(t for t in trades if t["signal_id"] != plan["id"])
    assert first["result_price"] == plan["decide"]["price"]
    assert first["result_read"]["won"] is (branch == "win") and first["result_read"]["settled"] in ("win", "loss", "draw")
    assert "match" in first["result_read"]


def test_branch_directions_are_taken_from_text_not_computed(sim):
    """Both branches may name the same or the «other» side — the bot trades exactly what the text says."""
    moves(sim, m47=-1)
    text = "В 10:47 открыли покупку, если сделка зайдёт, в 10:48 продадим, если сделка не зайдёт, в 10:48 продадим"
    sp = parse_session(text)
    assert sp["plan_win"]["direction"] == "put" and sp["plan_loss"]["direction"] == "put" and not sp["plan_loss"]["overlap"]

    async def go():
        await seed(sim, candle_sync=True)
        await replay(sim, first_entry(sim, text))
        return (await plans(sim))["10:48"]

    plan = asyncio.run(go())
    assert plan["decide"]["branch"] == "loss" and plan["parsed"]["direction"] == "put" and not plan["parsed"].get("overlap")
    assert [b["direction"] for b in bets(sim)] == ["call", "put"]


@pytest.mark.parametrize("text,move,branch", [
    ("В 10:47 открыли покупку, если сделка зайдёт, в 10:48 купим ещё раз, если сделка не зайдёт — перекрытие", -1, "если не зайдёт"),
    ("В 10:47 открыли покупку, если сделка не зайдёт, в 10:48 перекрытие покупка", 1, "если зайдёт"),
], ids=["loss-without-direction", "win-branch-absent"])
def test_missing_branch_direction_is_skipped_with_reason(sim, text, move, branch):
    moves(sim, m47=move)

    async def go():
        await seed(sim, candle_sync=True)
        await replay(sim, first_entry(sim, text))
        return (await plans(sim))["10:48"]

    plan = asyncio.run(go())
    assert plan["status"] == "skipped" and f"нет направления для ветки «{branch}»" in plan["note"] and "не придумываем" in plan["note"], plan
    assert [b["minute"] for b in bets(sim)] == ["10:47"]


def test_parser_marks_branch_without_direction():
    sp = parse_session("В 15:05 открыли продажу, если зайдёт — входим вниз, если не зайдёт — перекрытие")
    assert sp["plan_win"]["direction"] == "put" and "plan_loss" not in sp
    assert sp["branch_gap"] == {"loss": "перекрытие без направления"}
    full = parse_session("В 15:01 открыли продажу, если сделка зайдёт, в 15:02 купим, если сделка не зайдёт, в 15:02 перекрытие продажа")
    assert "branch_gap" not in full and full["plan_win"]["direction"] == "call" and full["plan_loss"] == {"time": "15:02", "direction": "put", "overlap": True}


# ── 2. Series: entry + up to 3 overlaps; win or the 3rd overlap's loss ends it; next new trade at the base stake ─────

def chain(sim, n_overlaps: int, tail: str = None):
    """Trader: 10:47 buy (on time), then each later minute an overlap text posted 15 s late with the plan for the next minute."""
    msgs = first_entry(sim, BUY.replace("продадим", "купим").format(t="10:47", n="10:48"))
    for i in range(1, n_overlaps + 1):
        t = minute(sim, 1 + i)
        msgs.append((t + timedelta(seconds=15), (tail if (tail and i == n_overlaps) else OVER_BUY).format(t=hm(t), n=hm(t + timedelta(minutes=1)))))
    return msgs


MG = {"strategy": "martingale", "mg_base": 2.0, "mg_multiplier": 2.0, "mg_max_steps": 5, "max_overlaps": 1}


def test_win_ends_series_next_trade_base_stake(sim):
    moves(sim, m47=-1, m48=1, m49=1)

    async def go():
        await seed(sim, candle_sync=True, **MG)
        await replay(sim, chain(sim, 1))
        return await plans(sim)

    p = asyncio.run(go())
    b = bets(sim)
    assert [(x["minute"], x["direction"], x["amount"]) for x in b] == [("10:47", "call", 2.0), ("10:48", "call", 4.0), ("10:49", "call", 2.0)], b
    assert p["10:48"]["parsed"]["overlap"]["depth"] == 1 and p["10:49"]["decide"]["branch"] == "win" and not p["10:49"]["parsed"].get("overlap")


def test_three_overlaps_then_reset_to_base_stake(sim):
    # every buy loses up to 10:50 (entry + 3 overlaps), the trader's 10:51 overlap wins → «купим» = a NEW trade at 10:52
    moves(sim, m47=-1, m48=-1, m49=-1, m50=-1, m51=1, m52=1)

    async def go():
        # «Перекрытий подряд» = fully lost series in a row before the stop (since 30.12): 2 lets the next series start after this one
        await seed(sim, candle_sync=True, **{**MG, "max_overlaps": 2})
        await replay(sim, chain(sim, 4))
        sess = await sim.db.channel_sessions.find_one({"user_id": UID}, {"_id": 0})
        st = await sim.db.settings.find_one({"_id": UID}, {"_id": 0, "max_overlaps": 1, "real_mg_step": 1})
        virt = await sim.db.trades.find({"user_id": UID, "kind": "virtual", "strategy": "martingale", "shadow": {"$ne": True}}, {"_id": 0}).to_list(20)
        return await plans(sim), sess, st, virt, await report(sim)

    p, sess, st, virt, rows = asyncio.run(go())
    b = bets(sim)
    assert [(x["minute"], x["amount"]) for x in b] == [("10:47", 2.0), ("10:48", 4.0), ("10:49", 8.0), ("10:50", 16.0), ("10:52", 2.0)], (b, rows)
    assert [p[m]["parsed"]["overlap"]["depth"] for m in ("10:48", "10:49", "10:50")] == [1, 2, 3]
    # the 4th overlap is not taken: the series is over, stated in the row
    assert p["10:51"]["status"] == "skipped" and "3-е перекрытие подряд не зашло: серия сброшена" in p["10:51"]["note"], p["10:51"]
    assert p["10:52"]["status"] == "done" and not p["10:52"]["parsed"].get("overlap") and p["10:52"]["decide"]["basis"] == "trader_candle"
    # the user's field stays as stored (2); the series length is the trader's rule (3), not the field
    assert st["max_overlaps"] == 2
    vm = sorted(virt, key=lambda t: t["opened_at"])
    assert [t["amount"] for t in vm] == [2.0, 4.0, 8.0, 16.0, 2.0] and vm[-1]["mg_step"] == 0


def test_series_cap_setting_zero_and_default_round_trip():
    import db as dbmod
    assert dbmod.DEFAULT_SETTINGS["plan_series_max_overlaps"] == 3
    assert engine.series_cap({}) == 3 and engine.series_cap({"plan_series_max_overlaps": 0}) == 0
    assert engine.series_cap({"plan_series_max_overlaps": 2, "max_overlaps": 1}) == 2
    # API model (server.SettingsIn, extracted from source: importing server needs the live hub) keeps 0 — exclude_none drops only None
    import ast
    from pathlib import Path
    from typing import Optional
    from pydantic import BaseModel, Field
    src = Path(engine.__file__).with_name("server.py").read_text()
    tree = ast.parse(src)
    ns = {"BaseModel": BaseModel, "Field": Field, "Optional": Optional}
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name in ("TradeWindow", "SettingsIn"):
            exec(compile(ast.Module([node], []), "server.py", "exec"), ns)
    model = ns["SettingsIn"]
    assert model(plan_series_max_overlaps=0).model_dump(exclude_none=True) == {"plan_series_max_overlaps": 0}
    assert model(max_overlaps=0).model_dump(exclude_none=True) == {"max_overlaps": 0}
    with pytest.raises(Exception):
        model(plan_series_max_overlaps=11)


def test_series_cap_zero_persists_through_settings(sim):
    import db as dbmod

    async def go():
        await seed(sim)
        await dbmod.update_settings(UID, {"plan_series_max_overlaps": 0, "max_overlaps": 0})
        return await dbmod.get_settings(UID)

    s = asyncio.run(go())
    assert s["plan_series_max_overlaps"] == 0 and s["max_overlaps"] == 0 and engine.series_cap(s) == 0


def test_real_account_series_length_does_not_depend_on_the_field(sim, monkeypatch):
    """«Перекрытий подряд» (1) counts lost SERIES, not overlaps: REAL also takes overlaps 1-2 of the series; REAL steps keep their rules."""
    import real_shadow
    monkeypatch.setattr(real_shadow, "db", sim.db)
    sim.po.is_demo = False
    moves(sim, m47=-1, m48=-1, m49=-1)

    async def go():
        await seed(sim, candle_sync=True, **MG)
        await replay(sim, chain(sim, 2))
        return await plans(sim), await sim.db.trades.find({"user_id": UID, "kind": "virtual", "strategy": "fixed"}, {"_id": 0}).to_list(20)

    p, virt = asyncio.run(go())
    st = asyncio.run(sim.db.settings.find_one({"_id": UID}, {"_id": 0, "real_mg_step": 1}))
    assert [x["minute"] for x in bets(sim)] == ["10:47", "10:48", "10:49", "10:50"]
    assert st["real_mg_step"] == 0  # REAL keeps its own step rule: the 10:50 overlap won → step back to 0
    assert "сверх лимита" not in (p["10:49"].get("note") or "") and len([t for t in virt if not t.get("shadow")]) == 4


# ── 3. Timing and missing prices ───────────────────────────────────────────────────────────────────────────────

def test_plan_entry_sent_in_the_last_second_window(sim):
    assert engine.ENTRY_BEFORE_CLOSE_S == 0.6 and engine.ENTRY_WINDOW_S == (0.5, 1.0) and engine.ENTRY_WINDOW_S[1] >= engine.DECIDE > 0.6
    moves(sim, m47=-1)

    async def go():
        await seed(sim, candle_sync=True)
        await replay(sim, first_entry(sim, BUY.format(t="10:47", n="10:48")))
        plan = (await plans(sim))["10:48"]
        return plan, await sim.db.trades.find_one({"signal_id": plan["id"], "kind": "pocket"}, {"_id": 0})

    plan, trade = asyncio.run(go())
    boundary = minute(sim, 2).timestamp()
    plan_bet = bets(sim)[1]
    assert abs(plan["parsed"]["fire_at"] - (boundary - 0.6)) < 1e-6 and plan["parsed"]["close_at"] == boundary
    assert 0.5 <= boundary - plan_bet["at"] <= 1.0, boundary - plan_bet["at"]
    # the send moment and the time left to the close are recorded on the trade
    assert trade["sent_at"] and 0.5 <= trade["s_before_close"] <= 1.0 and trade["ack_s"] >= 0
    decided = datetime.fromisoformat(plan["decide"]["at"]).timestamp()
    assert boundary - 1.0 <= decided <= boundary - 0.6 + 1e-6, boundary - decided


def test_entry_outside_window_is_skipped_not_sent_mid_minute(sim, monkeypatch):
    """The order cannot leave inside 0.5–1 s before the close (slow broker checks) → the candle is skipped with the reason."""
    import trade_reconcile
    moves(sim, m47=-1)

    async def slow(*a, **kw):
        await asyncio.sleep(0.7)
        return False

    async def go():
        await seed(sim, candle_sync=True)
        monkeypatch.setattr(trade_reconcile, "pending_channel", slow)
        await replay(sim, first_entry(sim, BUY.format(t="10:47", n="10:48")))
        return await sim.db.trades.find({"kind": "pocket"}, {"_id": 0}).to_list(10), await report(sim)

    trades, rows = asyncio.run(go())
    engine._SEND_LAG.clear()
    assert not sim.po.placed, sim.po.placed
    assert trades and all(t["status"] == "skipped" and "не успели в окно 0.5–1 с" in t["error"] for t in trades), trades
    assert trades[0]["s_before_close"] < 0.5


def test_late_entry_message_is_confirmation_not_moved_to_next_candle(sim):
    """Trader's entry (text or screenshot) arriving 20 s into its candle: no mid-candle bet and no shift to the next boundary.
    The session's first one is repeated virtually from price history; a later one (non-first) stays a plain confirmation."""
    async def go():
        await seed(sim, candle_sync=True)
        await replay(sim, [(sim.start + timedelta(seconds=5), "EUR/USD OTC"), (minute(sim, 1) + timedelta(seconds=20), "В 10:47 открыл покупку"),
                           (minute(sim, 2) + timedelta(seconds=20), "В 10:48 открыл покупку")])
        return [await sim.db.signals.find_one({"text": t}, {"_id": 0}) for t in ("В 10:47 открыл покупку", "В 10:48 открыл покупку")]

    first, sig = asyncio.run(go())
    assert first["status"] == "done" and first["role"] == "first_entry" and first["note"].startswith("Первый вход трейдера 10:47"), first
    assert sig["status"] == "ignored" and "не переносим" in sig["note"] and "подтверждение" in sig["note"], sig
    assert sig["trader_entry"]["minute"] == "10:48" and sig["trader_entry"]["direction"] == "call"
    assert not sim.po.placed


def test_no_price_at_decision_skips_with_reason(sim):
    sim.po.client.latency = 30  # broker silent: neither ticks nor the live price arrive in time

    async def go():
        await seed(sim, candle_sync=True)
        await replay(sim, [(sim.start + timedelta(seconds=5), "EUR/USD OTC"),
                           (minute(sim, 1) + timedelta(seconds=15), "В 10:47 открыли покупку, если сделка зайдёт, в 10:48 купим ещё раз, если сделка не зайдёт, в 10:48 перекрытие покупка")])
        return (await plans(sim))["10:48"]

    plan = asyncio.run(go())
    assert plan["status"] == "skipped" and plan["note"].startswith("Нет цены в момент решения") and "не угадываем" in plan["note"], plan
    assert plan["decide"]["branch"] is None and plan["decide"]["why"]
    assert not sim.po.placed


def test_pair_switch_cancels_the_armed_plan_of_the_old_pair(sim):
    """A new pair mid-series closes the old series: its armed boundary entry is cancelled, no two positions run at once."""
    moves(sim, m47=-1)

    async def go():
        await seed(sim, candle_sync=True)
        await replay(sim, first_entry(sim, BUY.format(t="10:47", n="10:48")) + [(minute(sim, 1) + timedelta(seconds=55), "GBP/USD OTC")])
        sess = await sim.db.channel_sessions.find_one({"user_id": UID}, {"_id": 0})
        return (await plans(sim))["10:48"], sess

    plan, sess = asyncio.run(go())
    assert plan["status"] == "skipped" and "смена пары на GBPUSD" in plan["note"], plan
    assert [b["minute"] for b in bets(sim)] == ["10:47"] and sess["asset"] == "GBPUSD" and sess["step"] == 0
