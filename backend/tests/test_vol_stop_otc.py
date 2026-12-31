# Unit tests for the global OTC-volatility stop (otc_stop_block) in engine.py
import os
import sys
import asyncio
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_vol_stop")

@pytest.fixture(autouse=True)
def test_loop():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    yield
    loop.close()
    asyncio.set_event_loop(None)


def run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


import engine  # noqa: E402


def mkctx(vol):
    return {"uid": "u1", "sig_id": "s1", "vol_task": _fut(vol)}


def _fut(vol):
    f = asyncio.get_event_loop().create_future()

    async def _set():
        f.set_result(vol)
    asyncio.get_event_loop().create_task(_set())
    return f


# --- stop disabled or no level → never blocks
def test_stop_off():
    s = {"vol_stop_otc": False, "vol_stop_otc_level": 1.0}
    assert run(engine.otc_stop_block("u1", mkctx({"bbw": 5.0}), {"po_asset": "EURUSD_otc"}, s)) is None


def test_stop_on_no_level():
    s = {"vol_stop_otc": True, "vol_stop_otc_level": None}
    assert run(engine.otc_stop_block("u1", mkctx({"bbw": 5.0}), {"po_asset": "EURUSD_otc"}, s)) is None


# --- vol missing (no candles) → fail-open, trade allowed
def test_no_vol_data(monkeypatch):
    async def current(uid):
        return None
    monkeypatch.setattr(engine.volatility, "current_otc", current)
    s = {"vol_stop_otc": True, "vol_stop_otc_level": 1.0}
    assert run(engine.otc_stop_block("u1", mkctx(None), {"po_asset": "EURUSD_otc"}, s)) is None


def test_no_bbw_key(monkeypatch):
    async def current(uid):
        return {"atr": 0.1}
    monkeypatch.setattr(engine.volatility, "current_otc", current)
    s = {"vol_stop_otc": True, "vol_stop_otc_level": 1.0}
    assert run(engine.otc_stop_block("u1", mkctx({"atr": 0.1}), {"po_asset": "EURUSD_otc"}, s)) is None


# --- below threshold → allowed, above → blocked with a readable reason
def test_below_threshold(monkeypatch):
    async def current(uid):
        return {"asset": "EURUSD_otc", "bbw": 1.2}
    monkeypatch.setattr(engine.volatility, "current_otc", current)
    s = {"vol_stop_otc": True, "vol_stop_otc_level": 1.5}
    assert run(engine.otc_stop_block("u1", mkctx({"bbw": 1.2}), {"po_asset": "EURUSD_otc"}, s)) is None


def test_above_threshold_blocks(monkeypatch):
    async def current(uid):
        return {"asset": "EURUSD_otc", "bbw": 2.0}
    monkeypatch.setattr(engine.volatility, "current_otc", current)
    s = {"vol_stop_otc": True, "vol_stop_otc_level": 1.5}
    r = run(engine.otc_stop_block("u1", mkctx({"bbw": 2.0}), {"po_asset": "EURUSD_otc"}, s))
    assert r and "Стоп по волатильности OTC" in r and "2.000" in r and "1.500" in r


# --- applies to OTC and non-OTC alike (global stop) and string level from the UI
def test_non_otc_asset_also_stopped(monkeypatch):
    async def current(uid):
        return {"asset": "EURUSD_otc", "bbw": 0.9}
    monkeypatch.setattr(engine.volatility, "current_otc", current)
    s = {"vol_stop_otc": True, "vol_stop_otc_level": "0.8"}
    assert run(engine.otc_stop_block("u1", mkctx({"bbw": 0.1}), {"po_asset": "EURUSD"}, s))


def test_merge_stop_intervals():
    from volatility import merge_stop_intervals
    ev = ["2026-12-16T10:00:00+00:00", "2026-12-16T10:05:00+00:00", "2026-12-16T12:00:00+00:00"]
    ivs = merge_stop_intervals(ev, False)
    assert len(ivs) == 2
    assert ivs[0]["from"].startswith("2026-12-16T10:00") and ivs[0]["to"].startswith("2026-12-16T10:05")
    assert ivs[1]["from"].startswith("2026-12-16T12:00") and ivs[1]["to"].startswith("2026-12-16T12:00")
    open_ivs = merge_stop_intervals(ev, True)
    assert open_ivs[-1]["to"] is None and open_ivs[-1]["from"].startswith("2026-12-16T12:00")
    assert merge_stop_intervals([], True) == []


def test_string_level_parsed(monkeypatch):
    async def current(uid):
        return {"asset": "EURUSD_otc", "bbw": 0.4}
    monkeypatch.setattr(engine.volatility, "current_otc", current)
    s = {"vol_stop_otc": True, "vol_stop_otc_level": "0.5"}
    assert run(engine.otc_stop_block("u1", mkctx({"bbw": 0.4}), {"po_asset": "EURUSD_otc"}, s)) is None


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-n", "0"]))
