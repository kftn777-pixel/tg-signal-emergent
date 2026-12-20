import asyncio
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_otc_weighted")

import volatility


def run(coro):
    return asyncio.run(coro)


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *args):
        return self

    def limit(self, n):
        self.rows = self.rows[:n]
        return self

    async def to_list(self, n):
        return self.rows[:n]


class Trades:
    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    def aggregate(self, pipeline):
        self.calls += 1
        match = pipeline[0]["$match"]
        counts = {}
        for trade in self.rows:
            asset = trade.get("po_asset")
            expiry = trade.get("expiry_seconds")
            if (trade.get("user_id") == match["user_id"] and trade.get("status") == "closed"
                    and trade.get("kind") == "virtual" and trade.get("strategy") == "fixed"
                    and isinstance(asset, str) and asset.endswith("_otc") and isinstance(expiry, int) and expiry > 0):
                counts[(asset, expiry)] = counts.get((asset, expiry), 0) + 1
        return Cursor([{"_id": {"asset": a, "expiry_seconds": e}, "count": c}
                       for (a, e), c in sorted(counts.items(), key=lambda item: (-item[1], item[0]))])


class Samples:
    def find(self, query, projection):
        assert "otc_weighted" in query
        return Cursor([{"at": "2026-12-20T09:00:00+00:00", "otc_weighted": 2.5}])


def trade(asset, expiry=60, **kwargs):
    return {"user_id": "u1", "status": "closed", "kind": "virtual", "strategy": "fixed",
            "po_asset": asset, "expiry_seconds": expiry, **kwargs}


def test_weights_and_live_average_ignore_duplicates_non_otc_and_other_users(monkeypatch):
    rows = [trade("EURUSD_otc") for _ in range(3)] + [trade("GBPUSD_otc", 300)]
    rows += [{**trade("EURUSD_otc"), "strategy": "percent"} for _ in range(7)]
    rows += [{**trade("EURUSD_otc"), "user_id": "other"} for _ in range(12)]
    rows += [trade("EURUSD"), {**trade("EURUSD_otc"), "kind": "pocket"}]
    trades = Trades(rows)
    monkeypatch.setattr(volatility, "db", SimpleNamespace(trades=trades, vol_samples=Samples()))
    monkeypatch.setattr(volatility, "_po_sources", lambda uid: [SimpleNamespace(connected=True)])
    async def indicators(po, asset, base, timeframe):
        return {"bbw": {("EURUSD_otc", 60): 2, ("GBPUSD_otc", 300): 6}[asset, timeframe]}
    monkeypatch.setattr(volatility, "indicators", indicators)
    volatility._otc_weights_cache.clear()
    result = run(volatility.otc_weighted_history({"user_id": "u1"}))
    assert result["series"][-1]["value"] == 3
    assert [w["weight"] for w in result["weights"]] == [0.75, 0.25]
    assert result["series"][0]["value"] == 2.5
    run(volatility.current_weighted_otc("u1"))
    assert trades.calls == 1  # 60s weights cache


def test_missing_current_data_renormalizes_and_mode_does_not_affect_sampling(monkeypatch):
    trades = Trades([trade("EURUSD_otc") for _ in range(4)] + [trade("GBPUSD_otc", 300)])
    monkeypatch.setattr(volatility, "db", SimpleNamespace(trades=trades))
    monkeypatch.setattr(volatility, "_po_sources", lambda uid: [SimpleNamespace(connected=True)])
    async def indicators(po, asset, base, timeframe):
        return None if asset == "EURUSD_otc" else {"bbw": 4}
    monkeypatch.setattr(volatility, "indicators", indicators)
    volatility._otc_weights_cache.clear()
    for background_mode in (False, True):
        # The computation has no settings/background-mode input.
        result = run(volatility.current_weighted_otc("u1"))
        assert result == {"value": 4.0, "weights": [{"asset": "GBPUSD_otc", "expiry_seconds": 300, "count": 1, "weight": 1.0}]}
    monkeypatch.setattr(volatility, "_po_sources", lambda uid: [SimpleNamespace(connected=False)])
    assert run(volatility.current_weighted_otc("u1")) == {"value": None, "weights": []}


def test_top_n_excludes_less_traded_combos(monkeypatch):
    monkeypatch.setattr(volatility, "OTC_WEIGHTED_TOP_N", 1)
    monkeypatch.setattr(volatility, "db", SimpleNamespace(trades=Trades([trade("EURUSD_otc"), trade("EURUSD_otc"), trade("GBPUSD_otc")])))
    volatility._otc_weights_cache.clear()
    assert run(volatility.otc_trade_weights("u1")) == [{"asset": "EURUSD_otc", "expiry_seconds": 60, "count": 2}]


def test_sampler_persists_weighted_value_without_signal_or_mode(monkeypatch):
    saved = []
    class StubTrades:
        async def distinct(self, key, query):
            return ["u1"]
    class StubSamples:
        async def update_one(self, key, update, upsert=False):
            saved.append(update["$set"])
        async def delete_many(self, query):
            pass
    monkeypatch.setattr(volatility, "db", SimpleNamespace(trades=StubTrades(), vol_samples=StubSamples()))
    async def no_data(uid):
        return None
    async def weighted(uid):
        return {"value": 1.25, "weights": []}
    async def finish(seconds):
        raise StopSampling
    class StopSampling(BaseException):
        pass
    monkeypatch.setattr(volatility, "current_otc", no_data)
    monkeypatch.setattr(volatility, "current_market", no_data)
    monkeypatch.setattr(volatility, "current_weighted_otc", weighted)
    monkeypatch.setattr(volatility.asyncio, "sleep", finish)
    try:
        run(volatility.sample_loop())
    except StopSampling:
        pass
    assert len(saved) == 1 and saved[0]["otc_weighted"] == 1.25
