"""Двойник v2: правила из постов 15/17/18 (уровни, перекрытия), вход каждую минуту ВНУТРИ сессии, лента в стиле Goodtrade.
Сеть, PO и Telegram заглушены; виртуальные часы (фикстура sim). Все подмены через monkeypatch (без глобальных sys.modules)."""
import asyncio
import types
from datetime import datetime

import pytest

from test_goodtrade_session_chain import UID, seed, sim  # noqa: F401
import engine  # noqa: E402
import focus  # noqa: E402,F401
import twin_alex as tw  # noqa: E402
import twin_feed as feed  # noqa: E402
import twin_learn as L  # noqa: E402
import twin_levels as tl  # noqa: E402
import twin_minute as tm  # noqa: E402
from test_twin_alex import Tape, legs_tape, video_6354, wire, twin_signals  # noqa: E402

PAIR = "EURCHF_otc"


# ── pure rules ───────────────────────────────────────────────────────────────────────────────────────────────────

def test_rules_v2_are_data_with_evidence_and_old_rules_kept():
    r = tl.merged_rules(None)
    assert r["version"] == 2 and not tl.validate_rules(r)
    ids = {x["id"] for x in r["learned"]}
    assert {"OV-STOP-SESSION", "OV-SAME-DIR", "OV-FLIP-BREAKOUT", "LV-TOUCHES", "LV-HISTORY", "EN-NEXT-AFTER-WIN", "SE-HOUR-START"} <= ids
    assert all(x["source"] and x["quote"] for x in r["learned"])
    assert next(x for x in r["learned"] if x["id"] == "OV-STOP-SESSION")["source"].startswith("голосовое 18")
    assert {x["id"] for x in r["rules"]} >= {"resistance_rejection_sell", "support_rejection_buy", "mountain_buy", "w_retest_sell"}
    old = tl.merged_rules({"version": 1, "session": {"max_entries": 4}})  # an older saved copy still gets the v2 sections
    assert old["minute"]["every_minute"] is True and old["learned"]


def test_minute_decision_signal_level_and_impulse():
    d = L.minute_decision(video_6354().rows)
    assert d and d["forced"] is False and d["direction"] == "put"  # a v1 rule fired → no «принудительный вход»
    up = Tape(0).to(8.0, 40, up=0.05, dn=0.05)
    d = L.minute_decision(up.rows)
    assert d["forced"] and d["direction"] == "put" and L.FORCED in d["rule"]  # against the last impulse up
    assert L.minute_decision(up.rows, force=False) is None
    res = Tape(2).chop(60, 0, 4).to(3.5, 2, up=0.05, dn=0.05)  # just under the resistance touched many times
    d = L.minute_decision(res.rows)
    assert d["forced"] and d["basis"] == "level" and d["direction"] == "put" and d["evidence"]["touches"] >= 4
    sup = Tape(2).chop(60, 0, 4).to(0.5, 2, up=0.05, dn=0.05)
    assert L.minute_decision(sup.rows)["direction"] == "call"


def test_overlap_direction_same_unless_body_breakout():
    base = Tape(2).chop(40, 0, 4)
    wick = Tape(2).chop(40, 0, 4).k(1.0, dn=0.9)  # red candle with a long lower wick → buy again (post 15, 07:59)
    assert L.overlap_direction(wick.rows, "call", tl.norm(wick.rows)[-1]["l"])[0] == "call"
    brk = Tape(2).chop(40, 0, 4)
    lvl = tl.norm(brk.rows)[-1]["c"] - 0.5 * 0.01
    brk.k(brk.p - 3.0, up=0.0, dn=0.0)  # big body, no wick, closes through the level
    assert L.overlap_direction(brk.rows, "call", lvl)[0] == "put"
    r = tl.merged_rules({"minute": {"overlap_direction": "same"}})
    assert L.overlap_direction(brk.rows, "call", lvl, r)[0] == "call"
    assert base.rows


def test_pick_pair_rating_setting_and_empty_whitelist():
    assert L.pick_pair(list(L.PAIRS))[0] == "EURHUF_otc"
    assert L.pick_pair(["CADJPY_otc", "EURCHF_otc"])[0] == "EURCHF_otc"
    assert L.pick_pair(list(L.PAIRS), fixed="CADCHF_otc")[0] == "CADCHF_otc"
    assert L.pick_pair([], None)[0] is None
    assert L.pick_pair(list(L.PAIRS), live={"CADJPY_otc"})[0] == "CADJPY_otc"


def test_settings_defaults_and_hour_schedule():
    v = tm.settings({"twin_alex": {"enabled": True}})
    assert v["every_minute"] and v["force_entry"] and v["publish_feed"] and v["pairs"] == list(L.PAIRS)
    assert v["schedule"][0] == "08:00" and all(x.endswith(":00") for x in v["schedule"])
    v = tm.settings({"twin_alex": {"every_minute": False, "force_entry": False, "publish_feed": False, "pairs": [], "schedule": []}})
    assert not v["every_minute"] and not v["force_entry"] and not v["publish_feed"] and v["pairs"] == [] and v["schedule"] == []
    assert tw.cfg({"twin_alex": {"pairs": []}})["pairs"] == [] and tw.cfg({})["pairs"] == list(L.PAIRS)


def test_backtest_modes_report_both():
    t = Tape(2).chop(400, 0, 4)
    rows = [{**r, "t": 1_798_700_400 + 60 * k} for k, r in enumerate(t.rows)]
    out = L.backtest_modes({PAIR: rows})
    assert set(out["modes"]) == {"minute", "signal"}
    m = out["modes"]["minute"]["all"]
    assert m["sessions"] >= 4 and m["entries_per_session"] >= 5 and m["break_even"]["leg_wr"] == pytest.approx(52.08, abs=0.01)


# ── live: every minute inside a session ──────────────────────────────────────────────────────────────────────────

def live(sim, monkeypatch, moves, direction="call"):
    tape = legs_tape(video_6354, moves)
    sent = wire(sim, monkeypatch, tape)
    monkeypatch.setattr(tm, "db", sim.db)
    monkeypatch.setattr(feed, "db", sim.db)
    monkeypatch.setattr(tm, "time", types.SimpleNamespace(time=sim.clock.time))
    monkeypatch.setattr(feed, "time", types.SimpleNamespace(time=sim.clock.time))

    def decide(rows, rules=None, force=True):
        if not force:
            return None
        return {"rule_id": "EN-CORRECTION", "rule": f"{L.FORCED} каждую минуту: тест", "direction": direction, "forced": True,
                "basis": "impulse", "why": "направление по последнему импульсу: тест", "evidence": {"level": None}, "video": "пост 15"}

    monkeypatch.setattr(L, "minute_decision", decide)
    monkeypatch.setattr(L, "overlap_direction", lambda rows, d, lvl, rules=None: (d, "перекрытие в ту же сторону (пост 17)"))
    posts = []
    monkeypatch.setattr(feed, "schedule", lambda at, fn: posts.append((at, fn)))
    b0 = tape.rows[len(video_6354().rows) - 1]["t"]  # boundary: the session is created here, first entry one minute later
    sim.clock.t = b0 - 30
    return tape, sent, b0, posts


async def seed_v2(sim, **tw_over):
    await seed(sim, mg_multiplier=2.5, mirror_virtual=True, chart_trade={"on": True, "accounts": {"main": "demo"}})
    await sim.db.settings.update_one({"_id": UID}, {"$set": {"twin_alex": {"enabled": True, "pairs": [PAIR], "schedule": [], **tw_over}}})
    await tw.ensure_channel(UID)


async def run(sim, close_at):
    await sim.clock.advance_to(close_at - tw.PREFETCH_S - 0.2)
    task = asyncio.ensure_future(tw.minute(UID, close_at))
    await sim.clock.advance_to(close_at + 0.5)
    await task


def legs(sigs):
    return [(s["parsed"]["close_at"], s["twin"]["depth"]) for s in sigs if not s.get("twin_feed")]


def test_outside_session_nothing(sim, monkeypatch):
    tape, sent, b0, posts = live(sim, monkeypatch, [0.5] * 4)

    async def go():
        await seed_v2(sim)
        for k in range(4):
            await run(sim, b0 + 60 * k)
        return await twin_signals(sim)

    assert asyncio.run(go()) == [] and not posts and not sim.po.placed


def test_session_every_minute_win_new_series_loss_overlaps_full_loss_stops(sim, monkeypatch):
    # entry legs from b0+60: win, loss, loss, loss, loss (cap 3 overlaps) → session stops; later minutes nothing
    tape, sent, b0, posts = live(sim, monkeypatch, [0.6, -0.6, -0.6, -0.6, -0.6, 0.6, 0.6, 0.6])

    async def go():
        await seed_v2(sim, publish_feed=False)
        await tw.set_state(UID, start_request="now")
        for k in range(9):
            await run(sim, b0 + 60 * k)
            if k == 3:
                await run(sim, b0 + 60 * k)  # a second call for the same candle must not enter twice
        await sim.clock.advance_to(b0 + 60 * 10)
        return await twin_signals(sim), await tw.get_state(UID), \
            await sim.db.trades.find({"user_id": UID, "channel_id": tw.TWIN_ID, "kind": "virtual", "strategy": "fixed"}, {"_id": 0}).to_list(50)

    sigs, st, trades = asyncio.run(go())
    got = legs(sigs)
    assert got == [(b0 + 60, 0), (b0 + 120, 0), (b0 + 180, 1), (b0 + 240, 2), (b0 + 300, 3)], got
    assert len({c for c, _ in got}) == len(got)  # one entry per candle
    assert all(s["own_virtual_only"] is True for s in sigs) and not sim.po.placed
    assert "принудительный вход" in sigs[0]["twin"]["understood"] and sigs[0]["twin"]["rule_id"] == "EN-CORRECTION"
    assert st["session"]["active"] is False and "голосовое 18" in st["session"]["end_reason"]
    assert st["series"] is None
    ov = [s for s in sigs if s["twin"]["depth"]]
    assert all(s["parsed"]["overlap"]["multiplier"] == 2.5 for s in ov)
    first_leg = next(t for t in trades if t["signal_id"] == sigs[1]["id"])
    third = next(t for t in trades if t["signal_id"] == sigs[3]["id"])
    assert third["amount"] == pytest.approx(first_leg["amount"] * 2.5 ** 2)


def test_max_series_in_a_row_stops_session(sim, monkeypatch):
    tape, sent, b0, posts = live(sim, monkeypatch, [-0.6, -0.6, -0.6, -0.6, 0.6, 0.6, 0.6])

    async def go():
        await seed_v2(sim, publish_feed=False)
        await sim.db.settings.update_one({"_id": UID}, {"$set": {"max_loss_streak": 1}})
        await sim.db.twin_rules.update_one({"_id": UID}, {"$set": {"rules": tl.merged_rules({"minute": {"stop_on_full_loss": False}})}}, upsert=True)
        await tw.set_state(UID, start_request="now")
        for k in range(7):
            await run(sim, b0 + 60 * k)
        return await twin_signals(sim), await tw.get_state(UID)

    sigs, st = asyncio.run(go())
    assert [d for _, d in legs(sigs)] == [0, 1, 2, 3]
    assert st["session"]["active"] is False and "серий подряд" in st["session"]["end_reason"]


def test_signal_mode_inside_session_waits_for_rule(sim, monkeypatch):
    tape, sent, b0, posts = live(sim, monkeypatch, [0.6, 0.6, 0.6, 0.6])

    async def go():
        await seed_v2(sim, publish_feed=False, force_entry=False)
        await tw.set_state(UID, start_request="now")
        for k in range(4):
            await run(sim, b0 + 60 * k)
        return await twin_signals(sim), await tw.get_state(UID)

    sigs, st = asyncio.run(go())
    assert legs(sigs) == [] and st["session"]["active"] and "только по сигналу" in st["last_eval"]["note"]


def test_schedule_starts_at_the_hour(sim, monkeypatch):
    tape, sent, b0, posts = live(sim, monkeypatch, [0.6, 0.6, 0.6])
    hm = datetime.fromtimestamp(b0 + 60, tm.MSK).strftime("%H:%M")

    async def go():
        await seed_v2(sim, publish_feed=False, schedule=[hm])
        for k in range(3):
            await run(sim, b0 + 60 * k)
        return await twin_signals(sim), await tw.get_state(UID)

    sigs, st = asyncio.run(go())
    assert st["session"]["why"] == f"по расписанию {hm} МСК" and legs(sigs)[0] == (b0 + 60, 0)


def test_feed_messages_order_timing_and_never_ingested(sim, monkeypatch):
    tape, sent, b0, posts = live(sim, monkeypatch, [0.6, -0.6, 0.6, 0.6])

    async def go():
        await seed_v2(sim)
        await tw.set_state(UID, start_request="now")
        for k in range(4):
            await run(sim, b0 + 60 * k)
        await tw.set_state(UID, stop_request="now")
        await run(sim, b0 + 240)
        for at, fn in sorted(posts, key=lambda x: x[0]):
            task = asyncio.ensure_future(fn())
            await sim.clock.advance_to(sim.clock.t + 3)
            await task
        rows = await sim.db.signals.find({"user_id": UID, "twin_feed": {"$exists": True}}, {"_id": 0}).sort("received_at", 1).to_list(50)
        return rows, await tw.twin_legs(UID, {}), await twin_signals(sim)

    rows, tlegs, sigs = asyncio.run(go())
    order = sorted(posts, key=lambda x: x[0])
    first_at = b0 + 60
    kinds = [r["twin_feed"]["kind"] for r in rows]
    assert kinds[:3] == ["анонс сессии", "пара", "таблица «Торговый сигнал»"], kinds
    assert "план входа" in kinds and "результат серии" in kinds and kinds[-1] == "финал сессии"
    ats = [a for a, _ in order]
    assert first_at - 75 <= ats[1] <= first_at - 62 and first_at - 46 <= ats[2] <= first_at - 38
    assert any(first_at + 20 <= a <= first_at + 35 for a in ats)  # plan after the first entry
    assert all(r["ignore_for_ingest"] and r["status"] == "ignored" and r["source"] == "twin" and r["simulation"] for r in rows)
    assert all(r["own_virtual_only"] for r in rows) and "parsed" not in rows[0]
    card = rows[2]
    assert card["image_url"] and card["twin_feed"]["direction"] == "call"
    assert all(not x["id"] in {r["id"] for r in rows} for x in tlegs)  # feed rows are not twin legs (no double trades)
    plan = next(r for r in rows if r["twin_feed"]["kind"] == "план входа")
    assert plan["text"].startswith("Если сделка зайд") and plan["reply_to_feed"] == card["id"]
    assert not sim.po.placed


def test_session_buttons_and_settings_persist_false(sim, monkeypatch):
    tape, sent, b0, posts = live(sim, monkeypatch, [0])

    async def go():
        await seed_v2(sim)
        out = await tw.set_twin(UID, tw.TwinIn(every_minute=False, force_entry=False, publish_feed=False, schedule=["09:00", "10:00"],
                                               session_pair="EUR/CHF", pairs=[]))
        raw = (await sim.db.settings.find_one({"_id": UID}))["twin_alex"]
        r1 = await tm.start_session({"user_id": UID})
        st1 = await tw.get_state(UID)
        r2 = await tm.stop_session({"user_id": UID})
        st2 = await tw.get_state(UID)
        return out, raw, r1, st1, r2, st2

    out, raw, r1, st1, r2, st2 = asyncio.run(go())
    assert raw["every_minute"] is False and raw["force_entry"] is False and raw["publish_feed"] is False and raw["pairs"] == []
    assert raw["schedule"] == ["09:00", "10:00"] and raw["session_pair"] == "EURCHF_otc"
    assert out["minute"]["every_minute"] is False and out["pairs"] == []
    assert r1["ok"] and st1["start_request"] and r2["ok"] and st2["start_request"] is None
    with pytest.raises(Exception):
        tw.TwinIn(schedule=["25:00"]) and asyncio.run(tw.set_twin(UID, tw.TwinIn(schedule=["25:00"])))
