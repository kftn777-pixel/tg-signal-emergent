"""01.01 simulation: a GBP/USD leg ended at its own entry price (tie) — counted «не зашла» and the bot opened an overlap after it.
Pocket Option refunds a tie. draw_policy «refund_same_step» (default): the drawn leg is a draw (profit 0), the series does not
advance — the next entry repeats the drawn leg (same direction, same stake step), no overlap is opened by a draw.
«count_as_loss» keeps the old rule (doji → the loss branch → overlap)."""
import asyncio

from test_goodtrade_session_chain import UID, seed, replay, sim  # noqa: F401  (sets env + stubs before engine)
from test_goodtrade_plan_series import BUY, OVER_BUY, bets, first_entry, hm, minute, moves, plans  # noqa: E402
from datetime import timedelta
import engine  # noqa: E402

# the 10:48 leg opens at its entry quote 1.099017 (10:47:59.4 on the virtual clock) and closes at 10:48:59.1 on the same price
TIE48 = 0.017 / 0.985
MG = {"strategy": "martingale", "mg_base": 2.0, "mg_multiplier": 2.0, "mg_max_steps": 5, "max_overlaps": 2}


def chain(sim, n_overlaps):
    msgs = first_entry(sim, BUY.replace("продадим", "купим").format(t="10:47", n="10:48"))
    for i in range(1, n_overlaps + 1):
        t = minute(sim, 1 + i)
        msgs.append((t + timedelta(seconds=15), OVER_BUY.format(t=hm(t), n=hm(t + timedelta(minutes=1)))))
    return msgs


def run(sim, mv, policy=None, n=2):
    moves(sim, **mv)

    async def go():
        await seed(sim, candle_sync=True, **MG, **({"draw_policy": policy} if policy else {}))
        await replay(sim, chain(sim, n))
        virt = await sim.db.trades.find({"user_id": UID, "kind": "virtual", "strategy": "martingale", "shadow": {"$ne": True}}, {"_id": 0}).to_list(20)
        return await plans(sim), sorted(virt, key=lambda t: t["opened_at"])
    return asyncio.run(go())


def test_policy_default_and_switch():
    assert engine.draw_refunds({}) is True
    assert engine.draw_refunds({"draw_policy": "refund_same_step"}) is True
    assert engine.draw_refunds({"draw_policy": "count_as_loss"}) is False


def test_draw_on_first_entry_repeats_base_stake_no_overlap(sim):
    # 10:47 buy ends flat (tie) → 10:48: the same buy again at the base stake, not an overlap ×2
    p, virt = run(sim, dict(m46=0, m47=0, m48=1, m49=1), n=1)
    b = bets(sim)
    assert [(x["minute"], x["direction"], x["amount"]) for x in b][:2] == [("10:47", "call", 2.0), ("10:48", "call", 2.0)], b
    d = p["10:48"]
    assert d["decide"].get("draw") is True and not d["parsed"].get("overlap"), (d["decide"], d["note"], d["status"])
    assert "ничья" in d["note"] and d["decide"]["draw_policy"] == "refund_same_step"
    first = virt[0]
    assert first["result"] == "draw" and first["profit"] == 0.0, first


def test_draw_on_overlap_repeats_the_same_step(sim):
    # 10:47 loses → 10:48 overlap №1 (4.0) ends flat → 10:49 repeats overlap №1 with the same 4.0 (not №2 with 8.0)
    p, virt = run(sim, dict(m46=0, m47=-1, m48=TIE48, m49=1), n=2)
    b = bets(sim)
    assert p["10:49"]["decide"]["color"] == "doji", p["10:49"]["decide"]
    assert [(x["minute"], x["amount"]) for x in b][:3] == [("10:47", 2.0), ("10:48", 4.0), ("10:49", 4.0)], b
    ov = p["10:49"]["parsed"]["overlap"]
    assert ov["depth"] == 1 and ov["multiplier"] == 1.0 and ov.get("repeat_after_draw"), ov
    assert [t["result"] for t in virt][:3] == ["loss", "draw", "win"], [(t["amount"], t["result"]) for t in virt]
    assert [t["amount"] for t in virt][:3] == [2.0, 4.0, 4.0]


def test_count_as_loss_keeps_old_overlap_rule(sim):
    p, virt = run(sim, dict(m46=0, m47=-1, m48=TIE48, m49=1), policy="count_as_loss", n=2)
    assert p["10:49"]["decide"]["color"] == "doji", p["10:49"]["decide"]
    b = bets(sim)
    assert [(x["minute"], x["amount"]) for x in b][:3] == [("10:47", 2.0), ("10:48", 4.0), ("10:49", 8.0)], b
    assert p["10:49"]["parsed"]["overlap"]["depth"] == 2
