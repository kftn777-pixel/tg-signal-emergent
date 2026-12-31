"""Цифровой двойник ALEXGOODTRADE: детекторы на синтетических свечах (по одному сетапу из каждого из 5 видео),
тайминг входа на границе минуты, серия перекрытий через общую логику, только-виртуальность (ни PO DEMO/REAL, ни зеркало,
ни «Торговля по графику»), переключатель, стопы, устаревшие котировки, правила как данные, бэктест-статистика.
Сеть, PO и Telegram заглушены; время виртуальное (фикстура sim из test_goodtrade_session_chain)."""
import asyncio
import copy
import types

import pytest

from test_goodtrade_session_chain import UID, seed, sim  # noqa: F401  (sets env + stubs before engine)
import engine  # noqa: E402
import focus  # noqa: E402,F401
import twin_alex as tw  # noqa: E402
import twin_levels as tl  # noqa: E402

T0 = 1_766_908_800
BASE, UNIT = 10.40, 0.01
PAIR = "CHFNOK_otc"


class Tape:
    """Synthetic M1 candles in «units» of 0.01 above 10.40; each candle opens at the previous close."""

    def __init__(self, start=2.0, t0=T0):
        self.rows, self.p, self.t0 = [], start, t0

    def k(self, close, up=0.15, dn=0.15):
        o = self.p
        self.rows.append({"t": self.t0 + 60 * len(self.rows), "o": round(BASE + o * UNIT, 6), "h": round(BASE + (max(o, close) + up) * UNIT, 6),
                          "l": round(BASE + (min(o, close) - dn) * UNIT, 6), "c": round(BASE + close * UNIT, 6)})
        self.p = close
        return self

    def chop(self, n, lo=0.0, hi=4.0, step=0.8):
        d = 1
        for _ in range(n):
            q = self.p + d * step
            if q > hi or q < lo:
                d = -d
                q = self.p + d * step
            self.k(q)
        return self

    def to(self, target, n, up=0.15, dn=0.15):
        s = (target - self.p) / n
        for _ in range(n):
            self.k(self.p + s, up, dn)
        return self

    def price(self, ts: float) -> float:
        """Intra-minute path o → first extreme (15 s) → second extreme (35 s) → close (58 s)."""
        m = int(ts) // 60 * 60
        by = {r["t"]: r for r in self.rows}
        r = by.get(m)
        if r is None:
            last = max((x for x in self.rows if x["t"] < m), key=lambda x: x["t"], default=self.rows[0])
            return last["c"]
        e1, e2 = (r["h"], r["l"]) if r["c"] < r["o"] else (r["l"], r["h"])
        pts = [(0, r["o"]), (15, e1), (35, e2), (58, r["c"]), (60, r["c"])]
        s = ts - m
        for (a, pa), (b, pb) in zip(pts, pts[1:]):
            if a <= s <= b:
                return round(pa + (pb - pa) * (s - a) / (b - a), 6)
        return r["c"]


def only(rid):
    r = copy.deepcopy(tl.DEFAULT_RULES)
    for x in r["rules"]:
        x["enabled"] = x["id"] == rid
    return r


def u(p):
    return round((p - BASE) / UNIT, 2)


# ── the five training videos as synthetic setups ─────────────────────────────────────────────────────────────────

def video_6354():  # sell from a strong resistance that already left big upper wicks
    return Tape(2).chop(8, 0, 4).k(4.6).k(5.2, up=0.9).to(2.0, 4).chop(6, 0, 4).k(4.6).k(5.3, up=0.75).to(1.5, 5).chop(4, 0, 4).k(4.4).k(5.0).k(5.05, up=0.95, dn=0.1)


def video_6355():  # W: two equal lows, the middle high at resistance, a new big upper wick at the same level
    return Tape(2).chop(16, 0, 4).to(5.0, 3).k(5.6, up=0.4).to(1.0, 4).k(1.0).to(5.0, 3).k(5.4, up=0.6).to(1.0, 4).to(5.0, 3).k(5.2, up=0.8, dn=0.05)


def video_6356():  # buy from support (long lower wick); the overlap comes from the series logic
    return Tape(2).chop(8, 0, 4).k(-0.6).k(-1.2, dn=0.9).to(2.0, 4).chop(6, 0, 4).k(-0.6).k(-1.3, dn=0.75).to(2.5, 5).chop(4, 0, 4).k(-0.4).k(-1.0).k(-1.05, up=0.1, dn=0.95)


def video_6358():  # «гора»: impulse up through ≥4 levels, back to the start, buy from the support
    return Tape(0).chop(20, -0.6, 0.6, 0.4).to(5.5, 5, up=0.05, dn=0.05).k(5.2, up=0.4).to(0.4, 4).k(0.3, up=0.1, dn=0.35)


def video_6359():  # corridor narrowing: wick at support, wick at resistance, big candle without wicks → sell at resistance
    return Tape(2).chop(24, 0, 4, 0.8).to(1.0, 2).k(1.2, dn=0.85).to(3.0, 2).k(3.2, up=0.6).k(0.8, up=0.02, dn=0.02).k(2.0).k(3.2).k(3.4, up=0.45, dn=0.1)


def corridor_buy():
    return Tape(2).chop(30, 0, 4, 0.8).to(1.2, 2).k(0.8, up=0.1, dn=0.55)


@pytest.mark.parametrize("make,rid,direction", [
    (video_6354, "resistance_rejection_sell", "put"),
    (video_6355, "w_retest_sell", "put"),
    (video_6356, "support_rejection_buy", "call"),
    (video_6358, "mountain_buy", "call"),
    (video_6359, "corridor_narrow_sell", "put"),
    (corridor_buy, "corridor_bounds", "call"),
], ids=["6354-resistance", "6355-W", "6356-support", "6358-mountain", "6359-narrowing", "corridor-bounds"])
def test_each_video_setup_fires_its_rule(make, rid, direction):
    rows = make().rows
    d = tl.evaluate(rows, only(rid))
    assert d and d["rule_id"] == rid and d["direction"] == direction, d
    full = tl.evaluate(rows)
    assert full and full["direction"] == direction, full  # with all rules on the same side is taken
    assert d["evidence"]["level"] and d["evidence"]["atr"] > 0
    assert tl.understood(d).startswith(d["rule"])


def test_levels_cluster_touches_and_wick_strength():
    cs = tl.norm(video_6354().rows)[:-1]
    a = tl.atr(cs)
    lv = tl.levels(cs, a, tl.DEFAULT_RULES["levels"])
    res = max(lv, key=lambda x: x["price"])
    assert abs(u(res["price"]) - 6.07) < 0.2 and res["wicks"] == 2 and res["touches"] >= 2
    assert all(x["strength"] > 0 for x in lv)


def test_no_entry_without_wick_or_on_breakout():
    plain = Tape(2).chop(34, 0, 4).rows
    assert tl.evaluate(plain) is None
    t = video_6354()
    t.rows[-1] = {**t.rows[-1], "c": round(BASE + 6.6 * UNIT, 6), "h": round(BASE + 6.7 * UNIT, 6)}  # closes through the resistance
    d = tl.evaluate(t.rows, only("resistance_rejection_sell"))
    assert d is None


def test_corridor_width_in_levels_and_slowing_impulse():
    cs = tl.norm(corridor_buy().rows)
    cx = tl._ctx(cs, tl.merged_rules(None))
    assert cx["corridor"] and 2 <= cx["corridor"]["width_levels"] <= 6
    # impulse down of 6 candles, correction, impulse down of 2 candles → the down impulse slowed
    t = Tape(8).to(0.0, 6).to(4.0, 4).to(1.0, 2).to(4.0, 4)
    st = tl.structure(tl.norm(t.rows), 1.0 * UNIT, 1.0 * UNIT, {"zigzag_atr": 1.2, "slow_ratio": 0.7})
    assert st["slowed"] and st["slowed"]["dir"] == "down"


def test_rules_json_edit_and_validation():
    rows = video_6354().rows
    r = only("resistance_rejection_sell")
    assert tl.evaluate(rows, r)
    r["entry"]["wick_min"] = 0.95  # stricter threshold from a new video → this candle no longer qualifies
    assert tl.evaluate(rows, r) is None
    assert not tl.validate_rules(tl.merged_rules(None))
    bad = tl.merged_rules({"rules": [{"id": "x", "kind": "nope", "side": "up"}]})
    errs = tl.validate_rules(bad)
    assert any("kind" in e for e in errs) and any("side" in e for e in errs)
    new_rule = tl.merged_rules(None)
    new_rule["rules"].append({"id": "video_7000_buy", "name": "Новое видео", "kind": "rejection", "side": "call", "priority": 90,
                              "params": {"min_strength": 1.0}})
    assert not tl.validate_rules(new_rule)


def test_backtest_math_break_even_ruin_and_halves():
    be = tl.break_even(0.92, 2.5, 3)
    assert be["leg_wr"] == pytest.approx(52.08, abs=0.01) and be["single_bet_wr"] == pytest.approx(52.08, abs=0.01)
    assert be["series_wr"] == pytest.approx(94.73, abs=0.05)
    assert tl.ev_series(0.5, 0.92, 2.5, 3) < 0 < tl.ev_series(0.6, 0.92, 2.5, 3)
    assert tl.series_pnl(["loss", "win"], 0.92, 2.5) == pytest.approx(-1 + 2.3)
    assert tl.series_pnl(["loss"] * 4, 0.92, 2.5) == pytest.approx(-(1 + 2.5 + 6.25 + 15.625))
    ser = [{"pair": "X", "t": i, "direction": "call", "rule_id": "r", "legs": legs, "won": legs[-1] == "win", "complete": True}
           for i, legs in enumerate([["win"], ["loss", "win"], ["loss"] * 4, ["win"]])]
    s = tl.stats(ser, 0.92, 2.5, 3)
    assert s["series"] == 4 and s["first_leg_wr"] == 50.0 and s["ruin_series"] == 1 and s["series_wr"] == 75.0
    assert s["max_drawdown_units"] == pytest.approx(25.375, abs=0.01) and s["worst_series_units"] == pytest.approx(-25.375, abs=0.01)
    cs = video_6354().rows + Tape(5.05, t0=video_6354().rows[-1]["t"] + 60).k(4.0).k(3.0).rows
    bt = tl.backtest({PAIR: cs}, None, 0.92, 2.5, 3)
    assert bt["all"]["series"] >= 1 and "first_half" in bt and "second_half" in bt


# ── live twin on a virtual clock ─────────────────────────────────────────────────────────────────────────────────

def wire(sim, monkeypatch, tape):
    import real_shadow
    monkeypatch.setattr(tw, "db", sim.db)
    monkeypatch.setattr(real_shadow, "db", sim.db)
    monkeypatch.setattr(tw, "time", types.SimpleNamespace(time=sim.clock.time))
    monkeypatch.setattr(tw, "now", __import__("db").now)
    monkeypatch.setattr(sim.market, "price", tape.price)

    async def candles(asset, period, count, end_time=None):
        rows = [r for r in tape.rows if r["t"] + 60 <= sim.clock.t][-count:]
        return [{"time": r["t"], "open": r["o"], "high": r["h"], "low": r["l"], "close": r["c"]} for r in rows]

    sim.po.client.candles = candles
    sent = []

    async def send_tg(uid, text, translate=True):
        sent.append(text)

    monkeypatch.setattr(engine, "send_tg", send_tg)
    return sent


async def twin_seed(sim, mult=2.5, enabled=True, **over):
    await seed(sim, mg_multiplier=mult, mirror_virtual=True, chart_trade={"on": True, "accounts": {"main": "demo"}}, **over)
    await sim.db.settings.update_one({"_id": UID}, {"$set": {"twin_alex": {"enabled": enabled, "pairs": [PAIR], "every_minute": False}}})
    await tw.ensure_channel(UID)


async def run_minute(sim, close_at):
    await sim.clock.advance_to(close_at - tw.PREFETCH_S - 0.2)
    task = asyncio.ensure_future(tw.minute(UID, close_at))
    await sim.clock.advance_to(close_at + 0.5)
    await task


def legs_tape(make, moves):
    t = make()
    for mv in moves:
        t.k(t.p + mv)
    return t


async def twin_signals(sim):
    return await sim.db.signals.find({"user_id": UID, "channel_id": tw.TWIN_ID}, {"_id": 0}).sort("received_at", 1).to_list(50)


def test_twin_buys_from_support_overlaps_same_direction_then_wins_virtual_only(sim, monkeypatch):
    """Video 6356: buy from support, the first entry loses, overlap buy at the next candle start wins. No Pocket Option bet at all,
    although auto-trade, mirror-virtual and chart-trade are on."""
    tape = legs_tape(video_6356, [-0.8, +1.2, 0.4])
    sent = wire(sim, monkeypatch, tape)
    close_at = tape.rows[len(video_6356().rows) - 1]["t"] + 60
    sim.clock.t = close_at - 30

    async def go():
        await twin_seed(sim)
        for k in range(3):
            await run_minute(sim, close_at + 60 * k)
        await sim.clock.advance_to(close_at + 60 * 4)
        return await twin_signals(sim), await sim.db.trades.find({"user_id": UID, "channel_id": tw.TWIN_ID}, {"_id": 0}).to_list(100), \
            await tw.get_state(UID), await sim.db.twin_series.find({}, {"_id": 0}).to_list(10)

    sigs, trades, st, ser = asyncio.run(go())
    assert [(s["parsed"]["direction"], s["twin"]["depth"]) for s in sigs] == [("call", 0), ("call", 1)], [s["note"] for s in sigs]
    assert all(s["own_virtual_only"] is True for s in sigs)
    first, ov = sigs
    assert first["twin"]["rule_id"] in ("support_rejection_buy", "mountain_buy") and "Что я понял" not in first["note"] and first["twin"]["evidence"]["level"]
    # entry timing: decided DECIDE s before the close, sent ENTRY_BEFORE_CLOSE_S before it, i.e. «ровно с новой минуты»
    assert first["parsed"]["close_at"] == close_at and first["parsed"]["fire_at"] == pytest.approx(close_at - engine.entry_lead())
    assert ov["parsed"]["close_at"] == close_at + 60 and ov["parsed"]["overlap"]["depth"] == 1
    assert ov["parsed"]["overlap"]["multiplier"] == 2.5 and ov["parsed"]["overlap"]["prev_signal_id"] == first["id"]
    assert not sim.po.placed and not [t for t in trades if t["kind"] == "pocket" and t.get("status") != "skipped"]
    fixed = sorted([t for t in trades if t["kind"] == "virtual" and t["strategy"] == "fixed" and not t.get("shadow")], key=lambda t: t["opened_at"])
    assert [t["result"] for t in fixed] == ["loss", "win"] and fixed[1]["amount"] == pytest.approx(fixed[0]["amount"] * 2.5)
    assert ser and ser[0]["result"] == "win" and ser[0]["depth"] == 1 and st["series"] is None
    assert not sent  # session still running: no report yet


def test_series_stops_after_cap_and_resets_stake(sim, monkeypatch):
    """Four losing legs (first + 3 overlaps = plan_series_max_overlaps): no 5th entry, martingale step back to base."""
    tape = legs_tape(video_6354, [+0.8, +0.8, +0.8, +0.8, -0.5, -0.5])
    wire(sim, monkeypatch, tape)
    close_at = tape.rows[len(video_6354().rows) - 1]["t"] + 60
    sim.clock.t = close_at - 30

    async def go():
        await twin_seed(sim, strategy="martingale")
        for k in range(6):
            await run_minute(sim, close_at + 60 * k)
        await sim.clock.advance_to(close_at + 60 * 7)
        acc = await sim.db.virtual_accounts.find_one({"user_id": UID, "strategy": "martingale"}, {"_id": 0})
        return await twin_signals(sim), await sim.db.twin_series.find({}, {"_id": 0}).to_list(10), acc

    sigs, ser, acc = asyncio.run(go())
    depths = [s["twin"]["depth"] for s in sigs if s["twin"]["series_id"] == sigs[0]["twin"]["series_id"]]
    assert depths == [0, 1, 2, 3], depths
    assert ser[0]["result"] == "loss" and "серия закрыта" in ser[0]["why"]
    assert acc["mg_step"] == 0  # series_end → stake back to base (shared series code in run_virtual)
    assert not sim.po.placed


def test_po_demo_never_reaches_real_even_when_enabled(sim, monkeypatch):
    tape = legs_tape(video_6354, [-1.0, -0.5])
    wire(sim, monkeypatch, tape)
    close_at = tape.rows[len(video_6354().rows) - 1]["t"] + 60
    sim.clock.t = close_at - 30
    sim.po.is_demo, sim.po.account = False, "real"

    async def go():
        await twin_seed(sim)
        with pytest.raises(Exception) as e:
            await tw.set_twin(UID, tw.TwinIn(po_demo=True, confirm_demo=True, account="DEMO"))
        assert getattr(e.value, "status_code", None) == 409
        # even a forged setting (po_demo on, confirmed for some DEMO key) cannot bet while REAL is active
        await sim.db.settings.update_one({"_id": UID}, {"$set": {"twin_alex.po_demo": True, "twin_alex.po_demo_ok": "demo:acc-1:True"}})
        await run_minute(sim, close_at)
        await sim.clock.advance_to(close_at + 200)
        sigs = await twin_signals(sim)
        sig = await sim.db.signals.find_one({"id": sigs[0]["id"]}, {"_id": 0})
        return sigs, sig

    sigs, sig = asyncio.run(go())
    assert sigs and not sim.po.placed
    assert tw.REAL_BLOCK in (sig.get("note") or "")


def test_po_demo_confirmed_bets_only_on_demo(sim, monkeypatch):
    tape = legs_tape(video_6354, [-1.0, -0.5])
    wire(sim, monkeypatch, tape)
    close_at = tape.rows[len(video_6354().rows) - 1]["t"] + 60
    sim.clock.t = close_at - 30

    async def go():
        await twin_seed(sim)
        with pytest.raises(Exception):
            await tw.set_twin(UID, tw.TwinIn(po_demo=True))  # no in-app confirmation
        st = await tw.set_twin(UID, tw.TwinIn(po_demo=True, confirm_demo=True, account="DEMO"))
        assert st["po_demo"] and st["po_demo_confirmed"]
        await run_minute(sim, close_at)
        await sim.clock.advance_to(close_at + 90)

    asyncio.run(go())
    assert len(sim.po.placed) == 1 and sim.po.placed[0]["direction"] == "put"


def test_place_any_and_run_real_guards():
    assert getattr(engine.run_real, "twin_alex", False) and getattr(engine.place_any, "twin_alex", False)

    async def go():
        calls = []

        async def orig(*a, **kw):
            calls.append(a)
            return "placed"

        rr = tw.wrap_run_real(orig)
        pa = tw.wrap_place_any(orig)
        real_po = types.SimpleNamespace(is_demo=False, account="real")
        from placement_gate import PlacementPaused
        with pytest.raises(PlacementPaused):
            await pa(real_po, {"twin": True}, 1.0, "t1")  # no twin bet context
        assert await pa(real_po, {"asset": "x"}, 1.0, "t2") == "placed"  # other channels untouched
        return calls, rr

    calls, rr = asyncio.run(go())
    assert len(calls) == 1


def test_toggle_off_persists_and_round_trips(sim, monkeypatch):
    wire(sim, monkeypatch, video_6354())

    async def go():
        await twin_seed(sim, enabled=False)
        a = await tw.status(UID)
        b = await tw.set_twin(UID, tw.TwinIn.model_validate_json('{"enabled": true}'))
        c = await tw.set_twin(UID, tw.TwinIn.model_validate_json('{"enabled": false}'))
        raw = (await sim.db.settings.find_one({"_id": UID}))["twin_alex"]
        chs = (await sim.db.settings.find_one({"_id": UID}))["own_channels"]
        return a, b, c, raw, chs

    a, b, c, raw, chs = asyncio.run(go())
    assert a["enabled"] is False and b["enabled"] is True and c["enabled"] is False
    assert raw["enabled"] is False and raw["po_demo"] is False
    tw_ch = [x for x in chs if x["id"] == tw.TWIN_ID]
    assert len(tw_ch) == 1 and tw_ch[0]["real"] is False and tw_ch[0]["title"] == tw.TITLE


def test_off_twin_does_nothing(sim, monkeypatch):
    tape = video_6354()
    wire(sim, monkeypatch, tape)
    close_at = tape.rows[-1]["t"] + 60
    sim.clock.t = close_at - 30

    async def go():
        await twin_seed(sim, enabled=False)
        await run_minute(sim, close_at)
        return await twin_signals(sim)

    assert asyncio.run(go()) == []


def test_stale_quotes_and_no_po_mean_no_trading(sim, monkeypatch):
    tape = video_6354()
    wire(sim, monkeypatch, tape)
    close_at = tape.rows[-1]["t"] + 60
    sim.clock.t = close_at - 30

    async def stale(sym, n):
        return [(close_at - 40, tape.rows[-1]["c"])]

    async def go():
        await twin_seed(sim)
        sim.po.client.ticks = stale
        await run_minute(sim, close_at)
        st1 = await tw.get_state(UID)
        monkeypatch.setattr(tw, "quote_po", lambda uid: (None, None))
        await run_minute(sim, close_at + 60)
        st2 = await tw.get_state(UID)
        return await twin_signals(sim), st1, st2

    sigs, st1, st2 = asyncio.run(go())
    assert sigs == []
    assert "котировки устарели" in st1["health"]["note"] and st1["health"]["ok"] is False
    assert st2["health"]["ok"] is False


@pytest.mark.parametrize("over,needle", [({"max_daily_loss": 5.0}, "дневной лимит убытка"), ({"max_loss_streak": 1}, "стоп после 1")])
def test_daily_loss_and_stop_after_n_end_the_session(sim, monkeypatch, over, needle):
    tape = video_6354()
    wire(sim, monkeypatch, tape)
    close_at = tape.rows[-1]["t"] + 60
    sim.clock.t = close_at - 30

    async def go():
        await twin_seed(sim, **over)
        sess = tw.new_session(close_at - 600, tl.merged_rules(None), [PAIR], "test")
        if "max_loss_streak" in over:
            sess["lost_streak"] = 1
        await tw.set_state(UID, session=sess, series=None)
        await sim.db.trades.insert_one({"user_id": UID, "channel_id": tw.TWIN_ID, "kind": "virtual", "strategy": "fixed", "status": "closed",
                                        "profit": -6.0, "opened_at": __import__("db").iso()})
        await run_minute(sim, close_at)
        return await twin_signals(sim), await tw.get_state(UID)

    sigs, st = asyncio.run(go())
    assert sigs == [] and st["session"]["active"] is False and needle in st["session"]["end_reason"]


def test_rules_edit_in_db_takes_effect(sim, monkeypatch):
    tape = video_6354()
    wire(sim, monkeypatch, tape)
    close_at = tape.rows[-1]["t"] + 60
    sim.clock.t = close_at - 30

    async def go():
        await twin_seed(sim)
        r = tl.merged_rules(None)
        for x in r["rules"]:
            x["enabled"] = False
        await sim.db.twin_rules.insert_one({"_id": UID, "rules": r})
        await run_minute(sim, close_at)
        return await twin_signals(sim)

    assert asyncio.run(go()) == []


def test_session_report_and_trader_comparison(sim, monkeypatch):
    tape = legs_tape(video_6354, [-1.0, -0.5])
    sent = wire(sim, monkeypatch, tape)
    close_at = tape.rows[len(video_6354().rows) - 1]["t"] + 60
    sim.clock.t = close_at - 30

    async def go():
        await twin_seed(sim)
        r = tl.merged_rules(None)
        r["session"]["max_entries"] = 1
        await sim.db.twin_rules.insert_one({"_id": UID, "rules": r})
        await run_minute(sim, close_at)
        await sim.clock.advance_to(close_at + 50)
        # the real trader sold the same pair in the same minute
        from datetime import datetime, timezone
        await sim.db.signals.insert_one({"user_id": UID, "channel_id": -1003659359280, "received_at": datetime.fromtimestamp(close_at + 5, timezone.utc).isoformat(),
                                         "trader_entry": {"asset": "CHFNOK", "otc": True, "direction": "put",
                                                          "minute": datetime.fromtimestamp(close_at, engine.ZoneInfo("Europe/Moscow")).strftime("%H:%M")}})
        await run_minute(sim, close_at + 60)  # series won → max_entries reached → session ends
        await run_minute(sim, close_at + 120)
        await sim.clock.advance_to(close_at + 120 + tw.REPORT_DELAY_S + 5)
        return await tw.get_state(UID)

    st = asyncio.run(go())
    assert st["session"]["active"] is False and "лимит входов" in st["session"]["end_reason"]
    text = "\n".join(sent)
    assert "Двойник ALEXGOODTRADE" in text and "Что я понял" in text and "Двойник vs трейдер" in text
    assert "пара+направление 1" in text and "ставки Pocket Option по двойнику не выставлялись" in text
