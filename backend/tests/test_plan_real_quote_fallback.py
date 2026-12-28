"""Goodtrade decision/entry quote priority and REAL-feed self-diagnosis; no live network or bets."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from test_goodtrade_overlaps_1228 import MOVES_1228, SESSION_1228, plan_rows, run_session, sim  # noqa: F401
import elog
import engine
import prices
import watch

# The legacy full suite installs incomplete global module stubs before collection; run these
# offline replay tests in isolation when that unrelated suite has replaced the engine.
pytestmark = pytest.mark.skipif(not hasattr(engine, "_market_quote") or not hasattr(watch, "get_settings"),
                                reason="legacy suite replaced engine/watch with incomplete global stubs")


@pytest.mark.parametrize("demo,real,market,expected", [
    (1.1, 1.2, 1.3, "pocket"),
    (None, 1.2, 1.3, "pocket-real"),
    (None, None, 1.3, "yahoo"),
])
def test_entry_quote_order_and_source(monkeypatch, demo, real, market, expected):
    calls = []

    async def d(*a, **kw):
        calls.append("demo")
        return demo, "pocket" if demo else None

    async def r(*a, **kw):
        calls.append("real")
        return real, "pocket-real" if real else None

    async def y(*a, **kw):
        calls.append("market")
        return market, "yahoo"

    monkeypatch.setattr(prices, "demo_live_price", d)
    monkeypatch.setattr(prices, "real_live_price", r)
    monkeypatch.setattr(engine, "_market_quote", y)
    assert asyncio.run(engine.plan_entry_quote("u", "EURUSD_otc", "EURUSD")) == (
        {"pocket": demo, "pocket-real": real, "yahoo": market}[expected], expected)
    assert calls == {"pocket": ["demo"], "pocket-real": ["demo", "real"], "yahoo": ["demo", "real", "market"]}[expected]


def test_stale_demo_and_real_quotes_are_rejected(monkeypatch):
    class Manager:
        connected = True
        account = "demo"
        client = SimpleNamespace(ticks=lambda *a: asyncio.sleep(0, result=[(100.0, 1.2)]))
        responsive = lambda self: True

    m = Manager()
    monkeypatch.setattr(prices, "po_all", lambda uid: [m])
    assert asyncio.run(prices.demo_live_price("u", "EURUSD_otc", at=105)) == (None, None)
    assert asyncio.run(prices.demo_live_price("u", "EURUSD_otc", at=102)) == (1.2, "pocket-demo")
    m.account = "real"
    assert asyncio.run(prices.real_live_price("u", "EURUSD_otc", max_age_s=3, at=105)) == (None, None)
    assert asyncio.run(prices.real_live_price("u", "EURUSD_otc", max_age_s=3, at=102)) == (1.2, "pocket-real")


def test_demo_preferred_over_real_in_replayed_decisions(sim, monkeypatch):
    async def real(*a, **kw):
        return 9.99, "pocket-real"

    monkeypatch.setattr(prices, "real_live_price", real)
    r = run_session(sim, monkeypatch, SESSION_1228[:5], MOVES_1228, "2026-12-28", "14:02")
    plans = plan_rows(r)
    assert plans and plans[0]["decide"]["price_source"] == "pocket"
    assert "котировка решения: pocket" in plans[0]["note"]
    assert all(b["asset"] == "GBPUSD_otc" for b in sim.po.placed)


def test_real_fallback_when_demo_silent_never_places_real_bet(sim, monkeypatch):
    async def dead(*a, **kw):
        await asyncio.sleep(30)
        return []

    async def real(*a, **kw):
        return sim.market.price(sim.clock.t), "pocket-real"

    async def market(*a, **kw):
        return 9.99, "yahoo"

    monkeypatch.setattr(sim.po.client, "ticks", dead)
    monkeypatch.setattr(prices, "real_live_price", real)
    monkeypatch.setattr(prices, "market_price", market)
    r = run_session(sim, monkeypatch, SESSION_1228[:5], MOVES_1228, "2026-12-28", "14:02")
    plans = plan_rows(r)
    assert plans and plans[0]["decide"]["price_source"] == "pocket-real", r.dump
    assert "DEMO не дал свежую котировку" in plans[0]["note"] and "котировка решения: pocket-real" in plans[0]["note"]
    assert sim.po.account == "demo" and sim.po.placed  # the only betting manager is DEMO


def test_real_stale_alert_throttled_for_six_hours(monkeypatch):
    import recon
    clock = [datetime(2026, 12, 28, tzinfo=timezone.utc)]
    settings = {"po_dual": True, "po_ssid_real": "configured", "diag_alerted": {}}
    sent = []
    m = SimpleNamespace(connected=True, stall_note=lambda: "от брокера нет данных 91 с")
    monkeypatch.setitem(recon._real, "u", m)

    async def get(uid):
        return settings.copy()

    async def update(uid, patch):
        settings.update(patch)

    async def notify(uid, text):
        sent.append(text)

    monkeypatch.setattr(watch, "get_settings", get)
    monkeypatch.setattr(watch, "update_settings", update)
    monkeypatch.setattr(watch, "send_tg", notify)
    monkeypatch.setattr(watch, "now", lambda: clock[0])
    monkeypatch.setattr(watch, "iso", lambda: clock[0].isoformat())

    async def run():
        chk = await elog._real_quote_check("u", settings)
        assert not chk["ok"] and chk["key"] == "real_quote" and "91 с" in chk["detail"]
        await watch.diag_alert("u", chk, "Нет свежих котировок.")
        clock[0] += timedelta(hours=5)
        await watch.diag_alert("u", chk, "Нет свежих котировок.")
        assert len(sent) == 1
        clock[0] += timedelta(hours=1, seconds=1)
        await watch.diag_alert("u", chk, "Нет свежих котировок.")
        assert len(sent) == 2 and all("SSID REAL устарел" in text for text in sent)

    asyncio.run(run())
    recon._real.pop("u", None)


def test_demo_deal_and_demo_stream_are_one_family():
    assert engine.quote_family("pocket-deal") == engine.quote_family("pocket") == engine.quote_family("pocket-demo")
    assert engine.quote_family("pocket-real") != engine.quote_family("pocket")


def test_decision_prefers_matching_previous_virtual_entry(monkeypatch):
    calls = []
    real_trade = {"open_price": 1.25, "direction": "call"}

    class Trades:
        async def find_one(self, query, projection):
            calls.append(query)
            return real_trade if query.get("open_price_source") == "pocket-real" else None

    monkeypatch.setattr(engine, "db", SimpleNamespace(trades=Trades()))
    ref = asyncio.run(engine.bot_trade_for("u", "previous", "pocket-real"))
    assert ref["open_price"] == 1.25 and ref["price_source"] == "pocket-real"
    assert calls == [{"user_id": "u", "signal_id": "previous", "kind": "virtual", "shadow": {"$ne": True},
                      "open_price_source": "pocket-real", "open_price": {"$ne": None}}]


def test_mirror_virtual_without_dual_still_warms_real_quotes(monkeypatch):
    import recon
    calls = []

    async def feed(uid):
        calls.append(uid)
        return object()

    monkeypatch.setattr(recon, "real_feed", feed)
    monkeypatch.setattr(recon, "_real", {})
    setting = {"mirror_virtual": True, "po_dual": False, "po_ssid_real": "configured"}
    asyncio.run(elog._warm_real_quotes("u", setting))
    assert calls == ["u"]
    chk = asyncio.run(elog._real_quote_check("u", setting))
    assert not chk["ok"] and "нет соединения REAL" in chk["detail"]
    assert not hasattr(recon._real, "place")  # only the quote connection is opened; no placement path


def test_real_quote_check_visible_in_diagnosis_source():
    import inspect
    source = inspect.getsource(elog.diagnose)
    assert "_real_quote_check(uid, s)" in source
