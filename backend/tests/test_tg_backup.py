"""Smoke test: tg_backup dedupe + routing, isolated from pymongo/fastapi imports."""
import asyncio
import sys
import types
from pathlib import Path


def test_tg_backup_smoke(monkeypatch):
    # ── stub db (motor-like) ──
    class FakeResult:
        def __init__(self, upserted):
            self.upserted_id = upserted

    class FakeCollection:
        def __init__(self, store, name):
            self.store, self.name = store, name

        async def update_one(self, q, upd, upsert=False):
            _id = q["_id"]
            if _id in self.store:
                return FakeResult(None)
            self.store[_id] = {"user_id": upd["$setOnInsert"]["user_id"]}
            return FakeResult(_id)

    class FakeDB:
        def __init__(self):
            self.tg_deliveries = FakeCollection({}, "tg_deliveries")

    db_mod = types.ModuleType("db")
    db_mod.db = FakeDB()
    db_mod.iso = lambda: "2026-12-11T00:00:00"
    async def fake_get_settings(uid):
        return {"tg_channels": [{"id": -100111, "bot_listen": True}, {"id": -100222, "bot_listen": False}]}
    db_mod.get_settings = fake_get_settings
    monkeypatch.setitem(sys.modules, "db", db_mod)

    # ── stub engine / focus / tg_media used lazily inside tg_backup ──
    engine_mod = types.ModuleType("engine")
    calls = []
    async def fake_process(uid, text, cid, captured_at=None, extra=None):
        calls.append((uid, text, cid, extra))
    engine_mod.process_signal = fake_process
    engine_mod.alias_asset = lambda a: a
    engine_mod.known_asset = lambda a: True
    monkeypatch.setitem(sys.modules, "engine", engine_mod)

    if "httpx" not in sys.modules:
        httpx_stub = types.ModuleType("httpx")
        class _StubClient:
            def __init__(self, *a, **k):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                return False
        httpx_stub.AsyncClient = _StubClient
        monkeypatch.setitem(sys.modules, "httpx", httpx_stub)

    focus_mod = types.ModuleType("focus")
    focus_mod.blocks = asyncio.coroutine(lambda *a: False) if hasattr(asyncio, "coroutine") else (lambda *a: _cf(False))
    def _cf(v):
        async def f(*a):
            return v
        return f
    focus_mod.blocks = _cf(False)
    monkeypatch.setitem(sys.modules, "focus", focus_mod)

    tg_media_mod = types.ModuleType("tg_media")
    async def fake_read(images, caption):
        return {"asset": "EURUSD", "otc": True, "direction": "call", "signal_text": "EUR/USD OTC покупка"}
    tg_media_mod.read_images = fake_read
    monkeypatch.setitem(sys.modules, "tg_media", tg_media_mod)

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    monkeypatch.delitem(sys.modules, "tg_backup", raising=False)
    import tg_backup

    # ── 1: claim dedupe — second claim for same id returns None ──
    async def main():
        uid = "u1"
        listen = {"-100111"}
        upd = {"channel_post": {"message_id": 7, "chat": {"id": -100111}, "text": "EURUSD покупка"}}
        await tg_backup.handle(uid, listen, upd, "tok", None)
        assert calls and calls[0][1] == "EURUSD покупка" and calls[0][2] == -100111, calls
        assert calls[0][3]["backup_bot"] is True
        n_before = len(calls)
        # same message again (Telethon claimed it elsewhere / duplicate update) → no second process
        await tg_backup.handle(uid, listen, upd, "tok", None)
        assert len(calls) == n_before, "duplicate was processed twice!"

        # 2: channel not in listen set → ignored
        upd2 = {"channel_post": {"message_id": 8, "chat": {"id": -100222}, "text": "x"}}
        await tg_backup.handle(uid, listen, upd2, "tok", None)
        assert len(calls) == n_before

        # 3: photo message → vision path appends signal text (read_photo stubbed: no network in test)
        async def fake_read_photo(token, client, msg, caption, extra):
            return "EUR/USD OTC покупка"
        tg_backup.read_photo = fake_read_photo
        upd3 = {"channel_post": {"message_id": 9, "chat": {"id": -100111}, "caption": "вход", "photo": [{"file_id": "f", "width": 100, "height": 100}]}}
        await tg_backup.handle(uid, listen, upd3, "tok", None)
        assert len(calls) == n_before + 1 and "покупка" in calls[-1][1], calls
        # photo read claimed too: re-handle same photo → no dup
        await tg_backup.handle(uid, listen, upd3, "tok", None)
        assert len(calls) == n_before + 1

        # 4: empty body (no text, no media) → nothing processed
        upd4 = {"channel_post": {"message_id": 10, "chat": {"id": -100111}}}
        await tg_backup.handle(uid, listen, upd4, "tok", None)
        # claim was still taken; that's fine — invisible post, Telethon path would also skip
        print("ALL_BACKUP_CHECKS_PASSED")

    asyncio.run(main())
