# Unit tests for the global OTC-volatility stop (otc_stop_block) in engine.py
import os
import sys
import types
import asyncio
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_vol_stop")

LOOP = asyncio.new_event_loop()
asyncio.set_event_loop(LOOP)


def run(coro):
    return LOOP.run_until_complete(coro)


class FakeCol:
    async def find_one(self, *a, **k):
        return None

    async def update_one(self, *a, **k):
        return None

    def find(self, *a, **k):
        class _Q:
            def sort(self, *a, **k):
                return self

            async def to_list(self, n):
                return []
        return _Q()


class FakeDB:
    def __getattr__(self, name):
        return FakeCol()


def load_engine():
    stubs = {}
    for name in ("emergentintegrations", "emergentintegrations.llm", "emergentintegrations.llm.chat", "BinaryOptionsToolsV2",
                 "BinaryOptionsToolsV2.pocketoption", "focus", "telethon", "telethon.events", "telethon.tl", "telethon.tl.types",
                 "telethon.sessions", "telethon.errors", "telethon.utils", "telethon.tl.functions",
                 "telethon.tl.functions.channels", "apscheduler", "apscheduler.schedulers", "apscheduler.schedulers.asyncio"):
        stubs[name] = types.ModuleType(name)
    for err in ("AuthKeyDuplicatedError", "AuthKeyUnregisteredError", "SessionRevokedError", "UserDeactivatedError",
                "SessionPasswordNeededError", "PhoneCodeInvalidError", "PhoneCodeExpiredError", "PasswordHashInvalidError",
                "FloodWaitError", "PhoneNumberInvalidError", "ApiIdInvalidError"):
        setattr(stubs["telethon.errors"], err, type(err, (Exception,), {}))
    stubs["telethon.utils"].get_peer_id = lambda *a, **k: 0
    stubs["telethon.tl.functions.channels"].JoinChannelRequest = object
    stubs["telethon"].events = types.SimpleNamespace(NewMessage=types.SimpleNamespace(), MessageEdited=types.SimpleNamespace())
    stubs["telethon.sessions"].StringSession = object
    stubs["telethon"].TelegramClient = object
    pkg = types.ModuleType("telethon")
    pkg.__path__ = []
    pkg.TelegramClient = object
    pkg.events = stubs["telethon"].events
    pkg.sessions = stubs["telethon.sessions"]
    sys.modules["telethon"] = pkg
    pkgpo = types.ModuleType("BinaryOptionsToolsV2")
    pkgpo.__path__ = []
    sys.modules["BinaryOptionsToolsV2"] = pkgpo
    sys.modules["BinaryOptionsToolsV2.pocketoption"] = stubs["BinaryOptionsToolsV2.pocketoption"]

    class FakeLlmChat:
        def __init__(self, **k):
            pass

        def with_model(self, *a, **k):
            return self

        async def send_message(self, m):
            return '{"is_signal": false}'

    class FakeUserMessage:
        def __init__(self, **k):
            pass
    stubs["emergentintegrations.llm.chat"].LlmChat = FakeLlmChat
    stubs["emergentintegrations.llm.chat"].UserMessage = FakeUserMessage
    for name, mod in stubs.items():
        sys.modules.setdefault(name, mod)
    sys.modules["BinaryOptionsToolsV2.pocketoption"].PocketOptionAsync = object
    try:
        import db  # noqa
        return __import__("engine")
    except Exception:
        pass
    fake_db_mod = types.ModuleType("db")
    fake_db_mod.db = FakeDB()
    from datetime import datetime, timezone
    fake_db_mod.now = lambda: datetime.now(timezone.utc)
    fake_db_mod.iso = lambda d=None: (d or fake_db_mod.now()).isoformat()
    fake_db_mod.STRATEGIES = ["fixed"]
    fake_db_mod.get_settings = None
    fake_db_mod.update_settings = None
    sys.modules["db"] = fake_db_mod
    return __import__("engine")


engine = load_engine()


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
