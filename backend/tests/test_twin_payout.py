"""Payout gate for the virtual twin, with simulated PO quotes."""
import asyncio

import pytest

from test_twin_learn import UID, PAIR, live, run, seed_v2, twin_signals
from test_goodtrade_session_chain import sim  # noqa: F401
import twin_alex as tw
import twin_learn as L
import prices


def payout_map(monkeypatch, values):
    async def payout(uid, pair):
        val = values.get(pair)
        return val, "pocket-demo" if val is not None else "выплата устарела → 70%"
    monkeypatch.setattr(prices, "payout_now", payout)


def test_select_high_payout_even_if_lower_rated(sim, monkeypatch):
    _, _, b0, _ = live(sim, monkeypatch, [0.6])
    payout_map(monkeypatch, {"EURHUF_otc": 85, "CADCHF_otc": 92, PAIR: 90, "CADJPY_otc": 89})

    async def go():
        await seed_v2(sim, publish_feed=False, pairs=list(L.PAIRS))
        await tw.set_state(UID, start_request="now")
        await run(sim, b0)
        return await tw.get_state(UID), await tw.status(UID)

    st, ui = asyncio.run(go())
    assert st["session"]["pair"] == "CADCHF_otc"
    assert st["session"]["pair_payout"]["payout"] == 92
    assert ui["pair_payouts"]["EURHUF_otc"]["payout"] == 85
    assert ui["min_payout"] == 90


def test_unknown_payout_refuses_session(sim, monkeypatch):
    _, _, b0, _ = live(sim, monkeypatch, [0.6])
    payout_map(monkeypatch, {PAIR: None})

    async def go():
        await seed_v2(sim, publish_feed=False)
        await tw.set_state(UID, start_request="now")
        await run(sim, b0)
        return await tw.get_state(UID), await twin_signals(sim)

    st, sigs = asyncio.run(go())
    assert not (st.get("session") or {}).get("active") and not [x for x in sigs if x.get("parsed")]
    assert "нет пар с выплатой >= 90%" in st["health"]["note"]
    assert st["last_eval"]["payouts"][PAIR]["reason"] == "нет данных по выплате"


def test_drop_skips_overlap_then_recovers_without_counting_loss(sim, monkeypatch):
    _, _, b0, _ = live(sim, monkeypatch, [-0.6, -0.6, -0.6, -0.6])
    values = {PAIR: 92}
    payout_map(monkeypatch, values)

    async def go():
        await seed_v2(sim, publish_feed=False)
        await tw.set_state(UID, start_request="now")
        await run(sim, b0)
        await run(sim, b0 + 60)
        values[PAIR] = 85
        await run(sim, b0 + 120)
        skip = await tw.get_state(UID)
        first = await twin_signals(sim)
        values[PAIR] = 91
        await run(sim, b0 + 180)
        return skip, first, await tw.get_state(UID), await twin_signals(sim)

    skip, first, after, sigs = asyncio.run(go())
    assert len(first) == 1 and skip["series"]["depth"] == 0 and skip["series"]["pending_overlap"]
    assert skip["session"]["entries"] == 1 and skip["session"]["lost"] == 0
    assert skip["last_eval"]["note"] == "выплата 85% < 90%"
    assert len(sigs) == 2 and sigs[-1]["twin"]["depth"] == 1
    assert after["session"]["entries"] == 2 and after["session"]["payout_skips"] == 0
    assert not sim.po.placed


def test_unknown_stops_after_three_skips_and_alerts_once(sim, monkeypatch):
    _, _, b0, _ = live(sim, monkeypatch, [0.6] * 5)
    values = {PAIR: 92}
    payout_map(monkeypatch, values)
    alerts = []
    import engine

    async def alert(uid, text, translate=True):
        alerts.append(text)
    monkeypatch.setattr(engine, "send_tg", alert)

    async def go():
        await seed_v2(sim, publish_feed=True)
        await tw.set_state(UID, start_request="now")
        await run(sim, b0)
        values[PAIR] = None
        for k in range(1, 4):
            await run(sim, b0 + k * 60)
        notes = await sim.db.signals.find({"twin_feed.kind": "стоп: выплата"}, {"_id": 0}).to_list(5)
        return await tw.get_state(UID), await twin_signals(sim), notes

    st, sigs, notes = asyncio.run(go())
    assert st["session"]["active"] is False and st["session"]["entries"] == 0
    assert "нет данных по выплате" in st["session"]["end_reason"]
    assert len(notes) == 1 and len(alerts) == 1 and not [x for x in sigs if x.get("parsed")]


def test_threshold_boundaries_and_false_roundtrip(sim, monkeypatch):
    live(sim, monkeypatch, [0.6])
    payout_map(monkeypatch, {PAIR: 90})

    async def go():
        await seed_v2(sim)
        a = await tw.set_twin(UID, tw.TwinIn(min_payout=50, max_payout_skips=1, force_entry=False))
        b = await tw.set_twin(UID, tw.TwinIn(min_payout=100, max_payout_skips=3))
        return a, b, (await sim.db.settings.find_one({"_id": UID}))["twin_alex"]

    a, b, stored = asyncio.run(go())
    assert a["min_payout"] == 50 and a["minute"]["force_entry"] is False
    assert b["min_payout"] == 100 and b["max_payout_skips"] == 3
    assert stored["min_payout"] == 100 and stored["force_entry"] is False
    for bad in (0, 49, 101):
        with pytest.raises(Exception):
            tw.TwinIn(min_payout=bad)


def test_cached_six_minutes_is_unknown(monkeypatch):
    async def payout(uid, pair):
        return 92, "pocket-demo (6 мин назад)"
    monkeypatch.setattr(prices, "payout_now", payout)
    monkeypatch.setattr(prices, "_PAY", {PAIR: (92, tw.time.time() - 360, "pocket-demo")})
    result = asyncio.run(tw.pair_payout(UID, PAIR))
    assert result["payout"] is None and result["reason"] == "нет данных по выплате"


def test_backtest_filters_pairs_and_reports_current_modeled_payout(sim, monkeypatch):
    live(sim, monkeypatch, [0.6])
    payout_map(monkeypatch, {PAIR: 92, "CADCHF_otc": 85})
    seen = []
    async def candles(pair):
        seen.append(pair)
        return [{"t": 1_766_908_800, "o": 1, "h": 2, "l": 0.5, "c": 1.5}]
    async def task(fn, *args):
        return {"payout": args[2]} if fn is tw.tl.backtest else {"modes": {}}
    monkeypatch.setattr(tw, "stored_candles", candles)
    monkeypatch.setattr(tw.asyncio, "to_thread", task)

    async def go():
        await seed_v2(sim)
        return await tw.run_backtest(UID, ["CADCHF_otc", PAIR], "stored", 1)

    out = asyncio.run(go())
    assert seen == [PAIR]
    assert out["payout"] == 0.92 and out["min_payout"] == 90
    assert out["pairs"][0]["error"] == "выплата 85% < 90%"
    assert out["pairs"][1]["payout_source"] == "pocket-demo"
    assert "Исторические выплаты не сохранены" in out["note"]
