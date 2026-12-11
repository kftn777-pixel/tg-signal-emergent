# Tests for multi-part signal accumulation (_partial buffer) in engine.py
import os
import sys
import time
import types
import asyncio

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_partial")

LOOP = asyncio.new_event_loop()
asyncio.set_event_loop(LOOP)


def run(coro):
    return LOOP.run_until_complete(coro)


class FakeCol:
    def __init__(self):
        self.docs = {}
        self._id = 0

    async def insert_one(self, doc):
        self.docs[doc["id"]] = dict(doc)

    async def find_one(self, q, proj=None):
        docs = list(self.docs.values())
        return docs[0] if docs else None

    async def update_one(self, q, upd, upsert=False):
        for d in self.docs.values():
            if d.get("id") == q.get("id"):
                d.update(upd.get("$set", {}))
                return
        self._id += 1
        nd = {"id": q.get("id", f"x{self._id}")}
        nd.update(upd.get("$set", {}))
        nd.update(upd.get("$setOnInsert", {}))
        self.docs[nd["id"]] = nd

    def find(self, q, proj=None):
        docs = list(self.docs.values())
        return FakeQuery(docs)


class FakeQuery:
    def __init__(self, docs):
        self._docs = docs

    def sort(self, *a, **k):
        return self

    async def to_list(self, n):
        return self._docs[:n]


class FakeDB:
    def __init__(self):
        self.signals = FakeCol()
        self.settings = FakeCol()

    def __getitem__(self, name):
        return FakeCol()


def load_engine():
    # Heavy deps unavailable in sandbox — stub them before importing engine.
    stubs = {}
    for name in ("emergentintegrations", "emergentintegrations.llm", "emergentintegrations.llm.chat", "BinaryOptionsToolsV2",
                 "BinaryOptionsToolsV2.pocketoption", "focus", "telethon", "telethon.events", "telethon.tl", "telethon.tl.types",
                 "telethon.sessions", "telethon.errors", "telethon.utils", "telethon.tl.functions",
                 "telethon.tl.functions.channels", "apscheduler", "apscheduler.schedulers", "apscheduler.schedulers.asyncio"):
        stubs[name] = types.ModuleType(name)

    class FakeErr(Exception):
        pass
    for err in ("AuthKeyDuplicatedError", "AuthKeyUnregisteredError", "SessionRevokedError", "UserDeactivatedError",
                "SessionPasswordNeededError", "PhoneCodeInvalidError", "PhoneCodeExpiredError", "PasswordHashInvalidError",
                "FloodWaitError", "PhoneNumberInvalidError", "ApiIdInvalidError"):
        setattr(stubs["telethon.errors"], err, type(err, (Exception,), {}))
    stubs["telethon.utils"].get_peer_id = lambda *a, **k: 0
    stubs["telethon.tl.functions.channels"].JoinChannelRequest = object
    stubs["telethon"].events = types.SimpleNamespace(NewMessage=types.SimpleNamespace(), MessageEdited=types.SimpleNamespace())
    stubs["telethon.sessions"].StringSession = object
    stubs["telethon"].TelegramClient = object
    stubs["telethon.sessions"] = types.ModuleType("telethon.sessions")
    stubs["telethon.sessions"].StringSession = object
    pkgpo = types.ModuleType("BinaryOptionsToolsV2")
    pkgpo.__path__ = []
    sys.modules["BinaryOptionsToolsV2"] = pkgpo
    sys.modules["BinaryOptionsToolsV2.pocketoption"] = stubs["BinaryOptionsToolsV2.pocketoption"]
    pkg = types.ModuleType("telethon")
    pkg.__path__ = []
    pkg.TelegramClient = object
    pkg.events = stubs["telethon"].events
    pkg.sessions = stubs["telethon.sessions"]
    sys.modules["telethon"] = pkg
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
    pkgpo = types.ModuleType("BinaryOptionsToolsV2")
    pkgpo.__path__ = []
    sys.modules["BinaryOptionsToolsV2"] = pkgpo
    sys.modules["BinaryOptionsToolsV2.pocketoption"] = stubs["BinaryOptionsToolsV2.pocketoption"]
    # Provide a fake db module if MONGO_URL not reachable
    if os.environ.get("MONGO_URL"):
        try:
            import db  # noqa
            return __import__("engine")
        except Exception:
            pass
    fake_db_mod = types.ModuleType("db")
    fdb = FakeDB()
    fake_db_mod.db = fdb
    fake_db_mod.now = __import__("datetime").datetime.now
    from datetime import datetime, timezone
    fake_db_mod.now = lambda: datetime.now(timezone.utc)
    fake_db_mod.iso = lambda d=None: (d or fake_db_mod.now()).isoformat()
    fake_db_mod.STRATEGIES = ["fixed"]
    fake_db_mod.get_settings = None
    fake_db_mod.update_settings = None
    sys.modules["db"] = fake_db_mod
    return __import__("engine")


if __name__ == "__main__":
    e = load_engine()
    calls = []

    async def fake_set(sig_id, **fields):
        calls.append((sig_id, fields))

    # inject fakes
    uid = "u1"
    ch = None
    # manual source (channel_id None) is skipped by design; use channel_id set
    sig = {"id": "s1", "channel_id": -100123}

    # case: pair-only message
    e.set_signal = fake_set
    e.alias_asset = lambda a: a
    r = run(e._merge_partial(uid, sig, ch, "EUR/USD OTC"))
    assert r and "result" in r and "parsed" not in r, f"pair-only should buffer, got {r}"
    assert "EURUSD" in calls[0][1]["note"], calls
    assert calls[0][1]["status"] == "ignored"
    print("pair-only buffered OK")

    # case: direction-only message -> merge -> complete
    calls.clear()
    sig2 = {"id": "s2", "channel_id": -100123}
    r2 = run(e._merge_partial(uid, sig2, ch, "вверх 3 мин, вход в 14:05"))
    assert r2 and "parsed" in r2, f"direction-only should complete, got {r2}"
    p = r2["parsed"]
    assert p["is_signal"] is True and p["asset"] == "EURUSD" and p["otc"] is True and p["direction"] == "call", p
    assert p["expiry_seconds"] == 180 and p["entry_time"] == "14:05", p
    print("direction-only merged OK ->", p)

    # case: complete in one message with no prior buffer -> None (normal flow untouched)
    calls.clear()
    sig3 = {"id": "s3", "channel_id": -100123}
    r3 = run(e._merge_partial(uid, sig3, ch, "EUR/USD вниз"))
    assert r3 is None, f"complete signal should not be buffered, got {r3}"
    print("complete-in-one-message passthrough OK")

    # case: order direction-first
    sig4 = {"id": "s4", "channel_id": -100123}
    r4 = run(e._merge_partial(uid, sig4, ch, "вход вверх"))
    assert r4 and "result" in r4, f"direction-first should buffer, got {r4}"
    sig5 = {"id": "s5", "channel_id": -100123}
    r5 = run(e._merge_partial(uid, sig5, ch, "EUR/USD OTC"))
    assert r5 and "parsed" in r5, f"pair-after-direction should complete, got {r5}"
    assert r5["parsed"]["asset"] == "EURUSD" and r5["parsed"]["direction"] == "call" and r5["parsed"]["otc"] is True, r5
    print("direction-first then pair OK ->", r5["parsed"])

    # case: skip report/overlap texts
    r6 = run(e._merge_partial("u2", {"id": "s6", "channel_id": -100123}, None, "С первого раза плюс"))
    assert r6 is None, "report text should not be buffered"
    r7 = run(e._merge_partial("u2", {"id": "s7", "channel_id": -100123}, None, "перекрытие x2"))
    assert r7 is None, "overlap text should not be buffered"
    print("report/overlap skip OK")

    # case: TTL expiry
    key = e._partial_key("u3", -100123, None)
    e._PARTIAL[key] = {"asset": "X", "expires_at": time.time() - 10}
    r8 = run(e._merge_partial("u3", {"id": "s8", "channel_id": -100123}, None, "вверх"))
    assert r8 and "result" in r8 and "parsed" not in r8, f"stale buffer should be dropped, got {r8}"
    assert e._PARTIAL[key].get("direction") == "call" and "asset" not in e._PARTIAL[key], e._PARTIAL.get(key)
    print("TTL expiry OK")

    print("ALL PARTIAL TESTS PASSED")
