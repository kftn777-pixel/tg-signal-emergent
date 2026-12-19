"""Offline broker-deal fixtures; no Pocket Option connection or Mongo service."""
import asyncio
import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.fixture
def module(monkeypatch):
    db_module = ModuleType("db")
    db_module.db = SimpleNamespace(trades=SimpleNamespace(update_one=AsyncMock()))
    db_module.iso = lambda: "2026-12-19T20:00:00+00:00"
    db_module.now = lambda: None
    monkeypatch.setitem(sys.modules, "db", db_module)
    path = Path(__file__).resolve().parents[1] / "trade_reconcile.py"
    spec = importlib.util.spec_from_file_location("trade_reconcile", path)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    monkeypatch.setitem(sys.modules, "trade_reconcile", loaded)
    return loaded


def trade(**kwargs):
    return {**{"id": "local-1", "user_id": "u", "kind": "pocket", "account": "demo", "asset": "EURUSD_otc",
            "amount": 10, "po_trade_id": "123", "po_identity": "same", "status": "reconciling"}, **kwargs}


def deal(**kwargs):
    return {**{"id": 123, "asset": "EURUSD_otc", "amount": 10, "result": "win", "profit": 9.2,
            "openPrice": "1.84101", "closePrice": "1.84079"}, **kwargs}


def manager(closed, result=None):
    client = SimpleNamespace(opened_deals=AsyncMock(return_value=[]), closed_deals=AsyncMock(return_value=closed))
    return SimpleNamespace(connected=True, account="demo", is_demo=True, identity="same", client=client,
                           check_win=AsyncMock(return_value=result))


def test_settlement_keeps_broker_prices_with_source(module):
    actual = module.settlement(deal(), trade())
    assert actual == {"status": "closed", "result": "win", "profit": 9.2,
                      "open_price": 1.84101, "close_price": 1.84079, "price_source": "pocket-demo"}
    assert module.settlement(deal(), trade(account="real")) == {"status": "closed", "result": "win", "profit": 9.2}
    assert module.settlement(deal(id=124), trade()) is None


@pytest.mark.parametrize("bad", [deal(closePrice="NaN"), deal(openPrice="Infinity"), deal(openPrice="not a price"),
                                     deal(amount=11), deal(asset="GBPUSD_otc"), deal(id=124)])
def test_never_invent_or_copy_unrelated_prices(module, bad):
    prices = module.demo_prices(bad, trade())
    if bad.get("id") != 123 or bad.get("amount") != 10 or bad.get("asset") != "EURUSD_otc":
        assert prices == {}
    else:
        for field in ("open_price", "close_price"):
            if field in prices:
                assert prices[field] > 0
    assert module.demo_prices(deal(), trade(kind="virtual")) == {}


def test_closed_deal_lookup_requires_original_demo_account_and_unique_id(module):
    po = manager([deal(), deal(id=999)])
    assert asyncio.run(module.closed_demo_prices(po, trade()))["close_price"] == 1.84079
    po.client.closed_deals.assert_awaited_once()
    assert asyncio.run(module.closed_demo_prices(po, trade(po_identity="other"))) == {}
    assert asyncio.run(module.closed_demo_prices(po, trade(account="real"))) == {}
    assert asyncio.run(module.closed_demo_prices(manager([deal(), deal()]), trade())) == {}


def test_reconcile_combines_raw_prices_with_classified_result(module, monkeypatch):
    raw = deal(result=None)
    po = manager([raw], result={"id": "123", "asset": "EURUSD_otc", "amount": 10, "result": "win", "profit": 9.2})
    monkeypatch.setattr(module, "manager_for", lambda uid, t: po)
    state = asyncio.run(module.reconcile("u", trade()))
    assert state == "settled"
    fields = module.db.trades.update_one.await_args.args[1]["$set"]
    assert fields["open_price"] == 1.84101 and fields["close_price"] == 1.84079
    assert fields["price_source"] == "pocket-demo" and fields["result"] == "win"
    po.check_win.assert_awaited_once()


def test_reconcile_backfills_closed_demo_without_changing_outcome(module, monkeypatch):
    po = manager([deal(result=None)])
    monkeypatch.setattr(module, "manager_for", lambda uid, t: po)
    state = asyncio.run(module.reconcile("u", trade(status="closed", result="loss", profit=-10, open_price=1.8)))
    assert state == "prices_backfilled"
    query, update = module.db.trades.update_one.await_args.args
    assert query == {"id": "local-1", "user_id": "u", "status": "closed"}
    assert update == {"$set": {"close_price": 1.84079, "price_source": "pocket-demo"}}
    po.check_win.assert_not_awaited()


def test_missing_broker_price_does_not_get_candle_or_tick_substitute(module, monkeypatch):
    po = manager([deal(openPrice=None, closePrice=None)])
    monkeypatch.setattr(module, "manager_for", lambda uid, t: po)
    assert asyncio.run(module.reconcile("u", trade(status="closed"))) == "already_closed"
    module.db.trades.update_one.assert_not_awaited()
    assert module.settlement(deal(openPrice=None, closePrice=None), trade()) == {
        "status": "closed", "result": "win", "profit": 9.2}


def test_reconcile_cannot_backfill_from_wrong_account(module, monkeypatch):
    po = manager([deal()])
    po.is_demo = False
    monkeypatch.setattr(module, "manager_for", lambda uid, t: po)
    assert asyncio.run(module.reconcile("u", trade(status="closed"))) == "already_closed"
    po.client.closed_deals.assert_not_awaited()
    module.db.trades.update_one.assert_not_awaited()


def pocket_module(monkeypatch):
    sdk = ModuleType("BinaryOptionsToolsV2")
    sdk_pocket = ModuleType("BinaryOptionsToolsV2.pocketoption")
    sdk_pocket.PocketOptionAsync = object
    monkeypatch.setitem(sys.modules, "BinaryOptionsToolsV2", sdk)
    monkeypatch.setitem(sys.modules, "BinaryOptionsToolsV2.pocketoption", sdk_pocket)
    path = Path(__file__).resolve().parents[1] / "po_client.py"
    spec = importlib.util.spec_from_file_location("po_client_demo_test", path)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def test_check_win_writes_exact_prices_from_closed_deal(module, monkeypatch):
    pocket = pocket_module(monkeypatch)
    po = pocket.PocketManager()
    po.uid, po.account, po.is_demo, po.identity = "u", "demo", True, "same"
    po.client = manager([deal()]).client
    po.client.check_win = AsyncMock(return_value=deal(openPrice=None, closePrice=None))
    module.db.trades.find_one = AsyncMock(return_value=trade())
    result = asyncio.run(po.check_win("123", 65))
    assert result["openPrice"] is None
    assert module.db.trades.update_one.await_args.args[1] == {"$set": {
        "open_price": 1.84101, "close_price": 1.84079, "price_source": "pocket-demo"}}


def test_check_win_writes_direct_prices_without_extra_lookup(module, monkeypatch):
    pocket = pocket_module(monkeypatch)
    po = pocket.PocketManager()
    po.uid, po.account, po.is_demo, po.identity = "u", "demo", True, "same"
    po.client = manager([]).client
    po.client.check_win = AsyncMock(return_value=deal())
    module.db.trades.find_one = AsyncMock(return_value=trade())
    asyncio.run(po.check_win("123", 65))
    po.client.closed_deals.assert_not_awaited()
    assert module.db.trades.update_one.await_args.args[1]["$set"]["close_price"] == 1.84079


def test_real_check_win_does_not_write_or_query_demo_data(module, monkeypatch):
    pocket = pocket_module(monkeypatch)
    po = pocket.PocketManager()
    po.uid, po.account, po.is_demo = "u", "real", False
    po.client = SimpleNamespace(check_win=AsyncMock(return_value=deal()))
    module.db.trades.find_one = AsyncMock()
    assert asyncio.run(po.check_win("123", 65))["id"] == 123
    module.db.trades.find_one.assert_not_awaited()
    module.db.trades.update_one.assert_not_awaited()
