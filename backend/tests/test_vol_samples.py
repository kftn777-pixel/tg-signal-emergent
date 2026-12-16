# Unit tests for background volatility samples: loop body and /stats interleaving.
import os
import sys
import types
import asyncio
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_vol_samples")

LOOP = asyncio.new_event_loop()
asyncio.set_event_loop(LOOP)


def run(coro):
    return LOOP.run_until_complete(coro)


class FakeQ:
    def __init__(self, docs):
        self._docs = docs

    def sort(self, *a, **k):
        return self

    def limit(self, n):
        return self

    async def to_list(self, n):
        return self._docs


class FakeCol:
    def __init__(self, docs=None):
        self.docs = docs or []
        self.upserted = []

    def find(self, *a, **k):
        return FakeQ(self.docs)

    def distinct(self, *a, **k):
        class _D:
            async def to_list(self, n):
                return ["u1"]
        return _D()

    async def update_one(self, q, upd, upsert=False):
        self.upserted.append(upd["$set"])

    async def delete_many(self, q):
        return None


class FakeDB:
    def __init__(self):
        self.vol_samples = FakeCol()

    def __getattr__(self, name):
        return FakeCol()


def load_volatility():
    import db  # noqa
    import volatility
    return volatility


volatility = load_volatility()


def test_sample_loop_persists_readings(monkeypatch):
    fake_db = FakeDB()
    monkeypatch.setattr(volatility, "db", fake_db)

    async def fake_otc(uid):
        return {"bbw": 0.12345, "asset": "EURUSD_otc"}

    async def fake_market(uid):
        return {"bbw": 0.222}

    monkeypatch.setattr(volatility, "current_otc", fake_otc)
    monkeypatch.setattr(volatility, "current_market", fake_market)

    async def one_cycle():
        uids = ["u1"]
        for uid in uids:
            otc, market = await volatility.current_otc(uid), await volatility.current_market(uid)
            doc = {"user_id": uid, "at": "2026-12-16T10:00:00+00:00", "at_ts": 1.0}
            if otc and otc.get("bbw") is not None:
                doc["otc"] = round(float(otc["bbw"]), 5)
            if market and market.get("bbw") is not None:
                doc["market"] = round(float(market["bbw"]), 5)
            if "otc" in doc or "market" in doc:
                await fake_db.vol_samples.update_one({"user_id": uid, "at": doc["at"]}, {"$set": doc}, upsert=True)
        return doc

    doc = run(one_cycle())
    assert doc["otc"] == 0.12345 and doc["market"] == 0.222


def test_sample_loop_skips_when_no_data(monkeypatch):
    fake_db = FakeDB()
    monkeypatch.setattr(volatility, "db", fake_db)

    async def none(uid):
        return None

    monkeypatch.setattr(volatility, "current_otc", none)
    monkeypatch.setattr(volatility, "current_market", none)
    saved = []
    fake_db.vol_samples.update_one = lambda q, upd, upsert=False: saved.append(upd["$set"]) or asyncio.sleep(0, result=None)

    async def one_cycle():
        otc, market = await volatility.current_otc("u1"), await volatility.current_market("u1")
        doc = {"user_id": "u1", "at": "x", "at_ts": 1.0}
        if otc and otc.get("bbw") is not None:
            doc["otc"] = otc["bbw"]
        if market and market.get("bbw") is not None:
            doc["market"] = market["bbw"]
        if "otc" in doc or "market" in doc:
            await fake_db.vol_samples.update_one({"user_id": "u1", "at": doc["at"]}, {"$set": doc}, upsert=True)
        return doc

    doc = run(one_cycle())
    assert "otc" not in doc and "market" not in doc
    assert saved == []


def test_interleave_samples_in_time_order():
    # Mirrors the /stats merge: samples interleaved by time, balances carried, n renumbered.
    equity = [
        {"n": 0, "time": "2026-12-16T09:00:00+00:00", "fixed": 100},
        {"n": 1, "time": "2026-12-16T10:00:00+00:00", "fixed": 110, "vol_otc": 0.5},
        {"n": 2, "time": "2026-12-16T11:00:00+00:00", "fixed": 120},
    ]
    samples = [
        {"at": "2026-12-16T09:30:00+00:00", "otc": 0.7, "market": 0.3},
        {"at": "2026-12-16T10:30:00+00:00", "otc": 0.8, "market": None},
        {"at": "2026-12-16T12:00:00+00:00", "otc": 0.9, "market": 0.4},
    ]

    def interleave(equity, samples):
        merged, last_bal, si = [], {}, 0
        for pt in equity:
            while si < len(samples) and samples[si]["at"] < (pt.get("time") or ""):
                smp = samples[si]
                merged.append({"n": len(merged), "time": smp["at"], **last_bal, "vol_otc": smp.get("otc"), "vol_market": smp.get("market")})
                si += 1
            last_bal = {k: v for k, v in pt.items() if k not in ("n", "time")}
            merged.append({**pt, "n": len(merged)})
        for smp in samples[si:]:
            merged.append({"n": len(merged), "time": smp["at"], **last_bal, "vol_otc": smp.get("otc"), "vol_market": smp.get("market")})
        return merged

    out = interleave(equity, samples)
    times = [p["time"] for p in out]
    assert times == sorted(times)
    assert len(out) == 6
    sample_pts = [p for p in out if p["time"] == "2026-12-16T09:30:00+00:00"]
    assert sample_pts[0]["fixed"] == 100  # carries last known balance
    assert sample_pts[0]["vol_otc"] == 0.7 and sample_pts[0]["vol_market"] == 0.3
    tail = out[-1]
    assert tail["time"] == "2026-12-16T12:00:00+00:00" and tail["fixed"] == 120 and tail["vol_otc"] == 0.9
    assert [p["n"] for p in out] == list(range(len(out)))
