"""30.12 «перекрытие после ВЫИГРЫША»: Goodtrade EUR/HUF OTC 09:40–09:46 МСК (UI 10:39:59–10:45:59) and the ALEXGOODTRADE twin 17:53–17:55 МСК.

Production cause (syslog «plan result read …: read not win at 364.385, settled win (close 450.189)»): the series branch was decided with a
Yahoo quote (EURHUF=X ≈ 364, the real forex market) against a Pocket Option OTC entry (≈ 450): a CALL always read «не зашла», a PUT always
«зашла» → overlaps after wins, base stake after losses. The twin compared a Yahoo-priced entry with a PO close the same way.
Fix replayed here: decisions and recorded prices only from PO feeds (Yahoo for OTC only with allow_non_po_quotes_for_otc), every leg
settles with the price/result its decision used, the stake comes from the series chain only (win → base, loss → one overlap ×channel
multiplier, ≤ 3 overlaps), the field «Макс. N серий подряд» = fully lost series in a row before the stop.
"""
import asyncio
import types
from datetime import datetime, timedelta

import pytest

from test_goodtrade_session_chain import MSK, UID, replay, seed, sim  # noqa: F401  (sets env + stubs before engine)
import test_goodtrade_first_entry as fe  # noqa: E402
from test_goodtrade_first_entry import START_1221, run_session, shot  # noqa: E402
from test_goodtrade_overlaps_1228 import MOVES_1228, SESSION_1228, plan_rows  # noqa: E402
from test_goodtrade_plan_series import OVER_BUY, BUY, bets, first_entry, minute, moves, plans  # noqa: E402
import engine  # noqa: E402
import prices  # noqa: E402
import series_stats  # noqa: E402
import series_streak  # noqa: E402

DAY = "2026-12-30"
CARD = ("Торговый сигнал\nВалютная пара\nEUR/HUF OTC\nВремя\n09:40  мск\nНаправление\nпокупка\nЭкспирация\n1 минута\nПерекрытия\nдо 3х\n"
        "Перекрытие всегда открывается с открытием новой минутной свечи, только в случае отрицательного результата первоначальной сделки, "
        "сумма первоначальной сделки умножается на 2.5")
# the trader's texts of 30.12 as stored in production (signals of the GOODTRADE channel, received_at UTC+3)
SESSION_1230 = [
    ("09:30:49", START_1221.replace("09:30", "09:40"), {}),
    ("09:32:14", "EUR/HUF OTC", shot("EUR/HUF", "EUR/HUF OTC; 09:31:33; Автозакрытие 00:01:00; Купить; Продать", "EUR/HUF OTC")),
    ("09:39:06", CARD, {"media_class": "RichMessage"}),
    ("09:40:24", "Если сделка зайдёт, в 9 41 будем продавать, если сделка не зайдёт, в 9 41 перекрытие покупка", {"reply_to_msg_id": 2}),
    ("09:41:26", "В 9 41 открыли перекрытие покупка, если сделка зайдёт, в 9 42 купим ещё раз, если сделка не зайдёт, в 9 42 перекрытие продажа", {}),
    ("09:42:24", "В 9 42 открыли покупку, если сделка зайдёт, в 09:43 продадим, если сделка не зайдёт, в 09:43 перекрытие продажа", {}),
    ("09:43:24", "В 09:43 открыли продажу, если сделка зайдёт, в 09:44 ещё раз продадим, если сделка не зайдёт, в 09:44 перекрытия покупка", {}),
    ("09:44:38", "В 09:44 открыли продажу, если сделка зайдёт, в 09:45 купим , если сделка не зайдёт, в 09:45 перекрытие покупка", {}),
    ("09:45:26", "В 09:45 открыли покупку, если сделка не зайдёт, в 09:46 перекрытие продажа", {}),
    ("09:46:26", "Закончим на этом, за первую торговую сессию забрали пять из пяти, четыре чистыми\n\nКто заработал ставим 👍🏻", {}),
]
# Pocket Option EUR/HUF OTC at each minute boundary (the screenshot rows, «цена: pocket-real»): 449.758 → 450.189 → … → 451.448
PO_1230 = {"09:40": 449.758, "09:41": 450.189, "09:42": 450.657, "09:43": 450.394, "09:44": 450.637, "09:45": 449.718, "09:46": 450.121, "09:47": 451.448}
YAHOO_EURHUF = 364.385  # EURHUF=X: the real forex market, not the broker's OTC quote


def po_path(day=DAY, points=PO_1230):
    """PO price: flat at each boundary price from :58 of the previous candle, linear inside the minute (decision :59.1 = entry :59.4)."""
    pts = sorted((datetime.strptime(f"{day} {k}", "%Y-%m-%d %H:%M").replace(tzinfo=MSK).timestamp(), v) for k, v in points.items())

    def price(ts):
        if ts <= pts[0][0]:
            return pts[0][1]
        for (t0, p0), (t1, p1) in zip(pts, pts[1:]):
            if t0 <= ts < t1:
                return round(p1 if ts >= t1 - 2 else p0 + (p1 - p0) * (ts - t0) / (t1 - t0 - 2), 6)
        return pts[-1][1]
    return price


def eurhuf(sim, monkeypatch, settings=None, ch=None, yahoo=YAHOO_EURHUF, real_shadow=True):
    import real_shadow as rs
    sim.market.price = po_path()
    monkeypatch.setattr(rs, "db", sim.db)
    monkeypatch.setattr(rs, "time", engine.time)  # the virtual clock
    monkeypatch.setattr(fe, "CH", {**fe.CH, **(ch or {})})
    calls = []

    async def market(asset, *a, **kw):
        calls.append(asset)
        return yahoo, "yahoo"

    monkeypatch.setattr(prices, "market_price", market)
    if real_shadow:
        import recon

        async def feed(uid, force=False):
            return object()
        monkeypatch.setattr(recon, "real_feed", feed)
    r = run_session(sim, monkeypatch, SESSION_1230, {}, DAY, "09:50", settings={"po_dual": bool(real_shadow), **(settings or {})})
    r.yahoo_calls = calls
    r.all = asyncio.run(sim.db.trades.find({"user_id": UID}, {"_id": 0}).to_list(500))
    return r


def legs(rows, strategy="fixed"):
    return sorted((t for t in rows if t["kind"] == "virtual" and t["strategy"] == strategy), key=lambda t: t["opened_at"])


def at(t):
    return datetime.fromisoformat(t["opened_at"]).astimezone(MSK).strftime("%H:%M:%S")


# ── 1. Goodtrade EUR/HUF 30.12 ─────────────────────────────────────────────────────────────────────────────────

def test_1230_eurhuf_replay_overlap_only_after_a_loss(sim, monkeypatch):
    r = eurhuf(sim, monkeypatch, settings={"mg_multiplier": 2.2}, ch={"mg_own": True, "mg_pct": 1, "mg_mult": 2.5, "mg_steps": 3})
    v = legs(r.all)
    got = [(at(t), t["direction"], t["amount"], t["open_price"], t["close_price"], t["result"]) for t in v]
    # our own entries, judged by the PO price: 09:40 buy won → «будем продавать»; 09:41 sell lost → overlap sell ×2.5 won → «продадим»
    # (base); 09:43 sell lost → overlap buy ×2.5 lost → overlap 2 buy ×6.25 won; the 09:46 «зайдёт» branch has no direction (skipped)
    assert got == [
        ("09:39:59", "call", 200.0, 449.758, 450.189, "win"),
        ("09:40:59", "put", 200.0, 450.189, 450.657, "loss"),
        ("09:41:59", "put", 500.0, 450.657, 450.394, "win"),
        ("09:42:59", "put", 200.0, 450.394, 450.637, "loss"),
        ("09:43:59", "call", 500.0, 450.637, 449.718, "loss"),
        ("09:44:59", "call", 1250.0, 449.718, 450.121, "win"),
    ], r.dump
    # the trader rule on every pair of legs: an overlap only after a recorded LOSS, a win → the next trade at the base stake
    for prev, nxt in zip(v, v[1:]):
        assert nxt["overlap"] is (prev["result"] != "win"), (prev, nxt)
        assert nxt["amount"] == (prev["amount"] * 2.5 if nxt["overlap"] else 200.0)  # ×2.5 of the channel, not the global ×2.2
    assert [t["series_leg"] for t in v] == [0, 0, 1, 0, 1, 2] and len({t["series_id"] for t in v}) == 3
    # every decision: Pocket Option quote, the same price the decided leg is recorded with; Yahoo never asked
    plans_ = plan_rows(r)
    decided = [p for p in plans_ if p.get("decide", {}).get("decision_price") is not None]
    assert len(decided) >= 6 and all(p["decide"]["decision_source"] in ("pocket", "pocket-real") for p in decided), r.dump
    for t in v[:-1] + [v[-1]]:
        assert t["decision_price"] == t["close_price"] and t["decision_source"] in ("pocket", "pocket-real"), t
        assert (t["decision_result"] == "win") is (t["result"] == "win")
    assert not r.yahoo_calls
    assert "решение: зайдёт по pocket" in next(p for p in plans_ if p["text"].startswith("[план 09:41"))["note"]
    # entries 0.6 s before the close
    assert all(at(t).endswith(":59") for t in v)


def test_1230_real_shadow_follows_the_same_series_at_the_same_instant(sim, monkeypatch):
    r = eurhuf(sim, monkeypatch, ch={"mg_own": True, "mg_pct": 1, "mg_mult": 2.5, "mg_steps": 3})
    sh = legs(r.all, "real_shadow")
    v = legs(r.all)
    assert len(sh) == len(v) == 6, r.dump
    # the 10:45:00 row: the REAL-сверка used to open ~1 s late (after the 5 virtual inserts); now the same moment and price as the leg
    assert [at(t) for t in sh] == [at(t) for t in v] and all(at(t).endswith(":59") for t in sh)
    assert [(t["open_price"], t["close_price"], t["result"], t["overlap"]) for t in sh] == \
           [(t["open_price"], t["close_price"], t["result"], t["overlap"]) for t in v]
    for prev, nxt in zip(sh, sh[1:]):
        if nxt["overlap"]:
            assert nxt["amount"] == pytest.approx(prev["amount"] * 2.5, abs=0.01)
        else:
            assert nxt["mg_step"] == 0  # base stake: never a stale account step after a win


def test_1230_old_yahoo_decision_is_gone_even_when_demo_ticks_are_silent(sim, monkeypatch):
    """Production: DEMO gave no fresh tick, REAL neither → Yahoo 364.x decided. Now: no PO quote → skip with the reason + one alert."""
    async def dead(*a, **kw):
        await asyncio.sleep(30)
        return []

    async def no_quote(*a, **kw):
        return None, None

    alerts = []

    async def diag(uid, chk, reason):
        alerts.append(chk["key"])

    import watch
    monkeypatch.setattr(watch, "diag_alert", diag)
    monkeypatch.setattr(sim.po.client, "ticks", dead)
    for name in ("real_live_price", "live_price", "get_price"):
        monkeypatch.setattr(prices, name, no_quote)
    r = eurhuf(sim, monkeypatch, real_shadow=False)
    plans_ = plan_rows(r)
    assert plans_ and all(p["status"] == "skipped" for p in plans_), r.dump
    assert all(engine.NO_PO_OTC in p["note"] for p in plans_ if "Нет цены в момент решения" in p["note"])
    assert not [t for t in r.all if (t.get("open_price_source") or "") == "yahoo" or (t.get("price_source") or "") == "yahoo"]
    assert not [d for d in r.docs.values() if (d.get("decide") or {}).get("price_source") == "yahoo"]
    assert alerts and set(alerts) == {"otc_po_quote"}


def test_allow_non_po_quotes_flag_round_trips_and_defaults_off():
    import ast
    from pathlib import Path
    from typing import Optional
    from pydantic import BaseModel, Field
    import db as dbmod
    assert dbmod.DEFAULT_SETTINGS["allow_non_po_quotes_for_otc"] is False
    src = Path(engine.__file__).with_name("server.py").read_text()
    ns = {"BaseModel": BaseModel, "Field": Field, "Optional": Optional}
    for node in ast.parse(src).body:
        if isinstance(node, ast.ClassDef) and node.name in ("TradeWindow", "SettingsIn"):
            exec(compile(ast.Module([node], []), "server.py", "exec"), ns)
    assert ns["SettingsIn"](allow_non_po_quotes_for_otc=False).model_dump(exclude_none=True) == {"allow_non_po_quotes_for_otc": False}
    assert not engine.non_po_ok({}, "EURHUF_otc") and engine.non_po_ok({}, "EURUSD") and engine.non_po_ok({"allow_non_po_quotes_for_otc": True}, "EURHUF_otc")
    assert engine.po_family("pocket-real") and engine.po_family("свечи pocket-demo") and engine.po_family("сохранённые свечи PO")
    assert not engine.po_family("yahoo") and not engine.po_family("coinbase") and not engine.po_family(None)


def test_multiplier_from_the_channel_settings():
    s = {"mg_multiplier": 2.2}
    assert engine.series_multiplier(s, {"mg_own": True, "mg_mult": 2.5}) == 2.5
    assert engine.series_multiplier(s, {"preset_enabled": True, "preset": {"mg_multiplier": 2.5}}) == 2.5
    assert engine.series_multiplier(s, {}) == 2.2


def test_settlement_uses_the_decided_result_not_a_later_price():
    dec = engine.register_decision("leg-1", 450.189, "pocket", 449.758, "call", True, "green", "plan-2")
    assert engine.decided_settlement(dec, 449.758, "pocket-demo") == (449.758, 450.189, "win")
    lost = engine.register_decision("leg-2", 450.0, "pocket-real", 450.0, "call", False, "doji", "plan-3")
    assert engine.decided_settlement(lost, 450.0, "pocket-real")[2] == "draw"  # doji: not a win (series continues), no profit
    assert engine.decided_settlement(dec, 364.3, "yahoo") is None  # never mixes a Yahoo entry with a PO decision
    assert engine.decided_settlement({**dec, "decision_source": "yahoo"}, 449.758, "pocket") is None


def test_stale_martingale_step_never_raises_the_first_series_stake(sim, monkeypatch):
    async def stale():
        await sim.db.virtual_accounts.update_many({}, {"$set": {"mg_step": 2}})
    orig = fe.seed

    async def seed_stale(*a, **kw):
        await orig(*a, **kw)
        await stale()
    monkeypatch.setattr(fe, "seed", seed_stale)
    r = eurhuf(sim, monkeypatch, settings={"strategy": "martingale", "mg_base": 200.0}, real_shadow=False)
    m = legs(r.all, "martingale")
    assert m and m[0]["amount"] == 200.0 and m[0]["mg_step"] == 0, [(at(t), t["amount"], t["mg_step"]) for t in m]


# ── 2. «Макс. N серий подряд» (max_overlaps) = fully lost series in a row before the stop; the series length stays the trader's 3 ──────

def two_series(sim, n=12):
    """10:47 buy, then every minute «если зайдёт — купим, если не зайдёт — перекрытие покупка» (posted 15 s late)."""
    msgs = first_entry(sim, BUY.replace("продадим", "купим").format(t="10:47", n="10:48"))
    for i in range(2, n):
        t = minute(sim, i)
        msgs.append((t + timedelta(seconds=15), OVER_BUY.format(t=t.strftime("%H:%M"), n=(t + timedelta(minutes=1)).strftime("%H:%M"))))
    return msgs


MG2 = {"strategy": "martingale", "mg_base": 2.0, "mg_multiplier": 2.0, "mg_max_steps": 5, "max_daily_loss": 100000.0}
TWO_LOST = dict(m47=-1, m48=-1, m49=-1, m50=-1, m51=1, m52=-1, m53=-1, m54=-1, m55=-1, m56=1, m57=1)


def run_series(sim, limit, mv, n=12):
    moves(sim, **mv)

    async def go():
        await seed(sim, candle_sync=True, **{**MG2, "max_overlaps": limit})
        await replay(sim, two_series(sim, n))
        st = await sim.db.settings.find_one({"_id": UID}, {"_id": 0, "max_overlaps": 1})
        return await plans(sim), st, await sim.db.series_streaks.find({}, {"_id": 0}).to_list(10)

    p, st, streak = asyncio.run(go())
    return [(b["minute"], b["amount"]) for b in bets(sim)], p, st, streak


SERIES1 = [("10:47", 2.0), ("10:48", 4.0), ("10:49", 8.0), ("10:50", 16.0)]
SERIES2 = [("10:52", 2.0), ("10:53", 4.0), ("10:54", 8.0), ("10:55", 16.0)]


def test_two_fully_lost_series_with_field_2_stop_after_the_second(sim):
    b, p, st, streak = run_series(sim, 2, TWO_LOST)
    assert b == SERIES1 + SERIES2, b  # 3 overlaps each (field 2 ≠ series length); base stake after the first lost series
    assert "3-е перекрытие подряд не зашло" in p["10:51"]["note"] and "3-е перекрытие подряд не зашло" in p["10:56"]["note"]
    assert p["10:57"]["status"] == "skipped" and "стоп: проиграно 2 серии перекрытий подряд" in p["10:57"]["note"], p["10:57"]
    assert st["max_overlaps"] == 2 and streak[0]["stopped"] is True and streak[0]["lost"] == 2  # the field is never overwritten


def test_field_1_stops_after_the_first_fully_lost_series(sim):
    b, p, st, streak = run_series(sim, 1, TWO_LOST)
    assert b == SERIES1, b  # still 3 overlaps inside the series: the field does not cut it (21.12: «Лимит перекрытий подряд (1)»)
    assert p["10:52"]["status"] == "skipped" and "стоп: проиграно 1 серия перекрытий подряд" in p["10:52"]["note"], p["10:52"]
    assert not [x for x in p.values() if "Лимит перекрытий подряд (1)" in (x.get("note") or "")]
    assert st["max_overlaps"] == 1


def test_field_3_keeps_trading_after_two_lost_series(sim):
    b, p, _, streak = run_series(sim, 3, TWO_LOST)
    assert b[:9] == SERIES1 + SERIES2 + [("10:57", 2.0)], b  # a new series at the base stake after 2 lost ones
    assert not streak[0]["stopped"] and "стоп" not in p["10:57"]["note"]


def test_win_on_the_third_overlap_resets_the_lost_series_counter(sim):
    # series 1 fully lost, series 2 wins on its 3rd overlap (10:55), series 3 fully lost → only 1 lost series in a row: field 2 keeps trading
    mv = dict(m47=-1, m48=-1, m49=-1, m50=-1, m51=1, m52=-1, m53=-1, m54=-1, m55=1, m56=-1, m57=-1, m58=-1, m59=-1)
    sim.market.moves[int(sim.start.replace(minute=0, hour=11).timestamp())] = 1  # 11:00 candle up
    b, p, _, streak = run_series(sim, 2, mv, n=15)
    assert b[:8] == SERIES1 + SERIES2, b  # the 10:55 overlap 3 won
    assert b[8:12] == [("10:56", 2.0), ("10:57", 4.0), ("10:58", 8.0), ("10:59", 16.0)], b
    assert ("11:01", 2.0) in b, (b, {k: v["note"][:120] for k, v in p.items()})  # without the reset this would be the stop
    assert streak[0]["lost"] == 1 and not streak[0]["stopped"], streak


def test_series_streak_unit_and_new_session_starts_from_zero(sim):
    async def go():
        s = {"max_overlaps": 2}
        k = series_streak.key_for(-1)
        assert await series_streak.lost(UID, k, "S1", s, "a") is None
        assert await series_streak.lost(UID, k, "S1", s, "a") is None  # the same series reported twice counts once
        await series_streak.won(UID, k, "S1", "b")
        assert await series_streak.lost(UID, k, "S1", s, "c") is None
        note = await series_streak.lost(UID, k, "S1", s, "d")
        assert note and "проиграно 2 серии" in note and await series_streak.stopped(UID, k, "S1", s)
        assert not await series_streak.stopped(UID, k, "S2", s)  # the next session starts from zero
        assert await series_streak.reset(UID) == 1 and not await series_streak.stopped(UID, k, "S1", s)
        assert series_streak.limit({"max_overlaps": 0}) == 0 and await series_streak.lost(UID, k, "S3", {"max_overlaps": 0}, "e") is None
    asyncio.run(go())


# ── 3. Series statistics (report «Серии перекрытий») ──────────────────────────────────────────────────────────

def _leg(sid, n, res, amount, kind="virtual", **kw):
    return {"kind": kind, "strategy": "fixed" if kind == "virtual" else None, "channel_id": -1, "signal_id": f"{sid}{n}", "series_id": sid,
            "series_leg": n, "overlap": n > 0, "result": res, "status": "closed", "amount": amount,
            "profit": -amount if res == "loss" else round(amount * 0.9, 2), "opened_at": f"2026-12-30T10:{10 + n:02d}:{sid}", **kw}


def test_series_stats_won_at_leg_and_fully_lost_cost():
    rows = [_leg("a", 0, "loss", 1), _leg("a", 1, "loss", 2.5), _leg("a", 2, "win", 6.25)]
    rows += [_leg("b", n, "loss", 2.5 ** n) for n in range(4)] + [_leg("c", n, "loss", 2.5 ** n) for n in range(4)]
    rows += [_leg("d", 0, "win", 1, kind="pocket", account="demo", po_trade_id="x")]
    s = series_stats.summarize(rows, 3)
    v = s["Виртуально"]
    assert v["won_at"] == [0, 0, 1, 0] and v["lost_full"] == 2 and v["streak"] == 2
    assert v["lost_units"] == pytest.approx(2 * 25.375) and v["lost_cost"] == pytest.approx(2 * 25.375)
    assert s["PO DEMO"]["won_at"] == [1, 0, 0, 0]
    lines = series_stats.lines(rows, 2, 3)
    assert lines[0] == "Серии перекрытий:" and any("проиграно полностью подряд 2 (лимит «Макс. N серий подряд» 2)" in ln for ln in lines)
    assert any("2 × 3 перекрытия не зашли, ставка вернулась к базе после каждой" in ln for ln in lines)


def test_series_stats_older_rows_chain_by_the_overlap_flag_and_twin_separately():
    rows = [{**_leg("x", n, "loss" if n < 3 else "win", 2.5 ** n), "series_id": None} for n in range(4)]
    rows += [{**_leg("t", 0, "win", 1), "channel_id": "twin_alex"}]
    s = series_stats.summarize(rows, 3)
    assert s["Виртуально"]["won_at"] == [0, 0, 0, 1] and s["Двойник · Виртуально"]["won_at"] == [1, 0, 0, 0]


# ── 4. Twin ALEXGOODTRADE 30.12 17:53–17:55 МСК (UI 18:53:59): WIN on overlap 1 was followed by overlap 2 ───────────

def test_1230_twin_win_ends_the_series_no_overlap_after_a_win(sim, monkeypatch):
    import test_twin_alex as tt
    tape = tt.legs_tape(tt.video_6356, [-0.8, +1.2, -0.4, -0.4])  # first entry loses, overlap 1 WINS, then the market falls
    tt.wire(sim, monkeypatch, tape)

    async def none(*a, **kw):
        return None, None

    async def yahoo(*a, **kw):
        return 11.0, "yahoo"  # production: the virtual entry was priced by Yahoo (another market) when PO was slow

    for name in ("demo_live_price", "real_live_price", "live_price"):
        monkeypatch.setattr(prices, name, none)
    monkeypatch.setattr(prices, "market_price", yahoo)
    close_at = tape.rows[len(tt.video_6356().rows) - 1]["t"] + 60
    sim.clock.t = close_at - 30

    async def go():
        await tt.twin_seed(sim)
        for k in range(4):
            await tt.run_minute(sim, close_at + 60 * k)
        await sim.clock.advance_to(close_at + 60 * 6)
        return await tt.twin_signals(sim), await sim.db.trades.find({"user_id": UID, "channel_id": "twin_alex"}, {"_id": 0}).to_list(100), \
            await sim.db.twin_series.find({}, {"_id": 0}).to_list(10)

    sigs, trades, ser = asyncio.run(go())
    first_series = [s for s in sigs if s["twin"]["series_id"] == sigs[0]["twin"]["series_id"]]
    assert [s["twin"]["depth"] for s in first_series] == [0, 1], [s["note"] for s in sigs]  # no overlap 2 after the WIN
    fixed = sorted([t for t in trades if t["kind"] == "virtual" and t["strategy"] == "fixed"], key=lambda t: t["opened_at"])
    assert [t["result"] for t in fixed[:2]] == ["loss", "win"] and fixed[1]["amount"] == pytest.approx(fixed[0]["amount"] * 2.5)
    assert all(engine.po_family(t["open_price_source"]) for t in fixed), [t["open_price_source"] for t in fixed]
    assert fixed[1]["close_price"] == fixed[1]["decision_price"] and fixed[1]["decision_result"] == "win"
    assert ser[0]["result"] == "win" and ser[0]["depth"] == 1
    later = [s for s in sigs if s["twin"]["series_id"] != sigs[0]["twin"]["series_id"]]
    assert all(s["twin"]["depth"] == 0 for s in later[:1])  # a next entry (if the rules fire) is a NEW series at the base stake
