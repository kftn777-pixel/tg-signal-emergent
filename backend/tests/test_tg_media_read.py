"""Offline tests for the read-only media study endpoint (/api/tg/media): auth, caps, rate limit, artefacts only."""
import importlib.util
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace as NS

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from telethon.tl.types import Channel


class Coll:
    def __init__(self):
        self.docs = {}
        self.counts = {}

    async def create_index(self, *a, **k):
        return None

    async def find_one_and_update(self, q, u, **k):
        self.counts[q["_id"]] = self.counts.get(q["_id"], 0) + 1
        return {"count": self.counts[q["_id"]]}

    async def find_one(self, q):
        d = self.docs.get(q["_id"])
        return dict(d) if d else None

    async def replace_one(self, q, doc, upsert=False):
        self.docs[q["_id"]] = dict(doc)

    async def update_one(self, q, u, upsert=False):
        self.docs.setdefault(q["_id"], {"_id": q["_id"]}).update(u.get("$set", {}))

    async def delete_many(self, q):
        for k in [k for k, v in self.docs.items() if v.get("job") == q.get("job")]:
            self.docs.pop(k)


@pytest.fixture
def api(monkeypatch, tmp_path):
    calls = []
    now = datetime(2026, 3, 23, tzinfo=timezone.utc)
    channel = Channel(id=1, title="Alex", photo=None, date=now, broadcast=True, username="goodtradealex", access_hash=1, left=True)
    sizes = {"size": 5_000_000, "duration": 120}

    def msg(mid):
        doc = NS(size=sizes["size"], mime_type="audio/ogg", attributes=[NS(duration=sizes["duration"])])
        return NS(id=mid, date=now, raw_text="voice", document=doc)

    class Telegram:
        async def get_entity(self, username):
            calls.append(("get_entity", username))
            return channel

        async def get_messages(self, entity, ids):
            calls.append(("get_messages", ids))
            return msg(ids)

        async def download_media(self, m, file):
            calls.append(("download_media", m.id))
            Path(file + ".oga").write_bytes(b"x" * 100)  # Telethon adds the extension: the returned path is the real one
            return file + ".oga"

        async def iter_download(self, doc, offset=0, request_size=0, chunk_size=0):
            calls.append(("iter_download", offset))
            data = bytes(range(256)) * 20000
            for i in range(offset, len(data), chunk_size):
                yield data[i:i + chunk_size]

        def __getattr__(self, name):  # any write method (send/join/edit) would be recorded and fail the test
            calls.append(("forbidden", name))
            raise AssertionError(name)

    manager = NS(authorized=True, client=Telegram())

    async def guarded(fn):
        return await fn()

    manager.guarded = guarded

    async def auth(request: Request):
        if request.headers.get("x-auth") != "yes":
            raise HTTPException(401, "Unauthorized")
        return {"user_id": "user"}

    dbns = NS(tg_media_limits=Coll(), tg_media_jobs=Coll(), tg_media_blobs=Coll())
    modules = {"db": NS(db=dbns), "hub": NS(tg_for=lambda uid: manager), "auth": NS(get_current_user=auth)}
    with monkeypatch.context() as patch:
        for name, value in modules.items():
            module = ModuleType(name)
            module.__dict__.update(vars(value))
            patch.setitem(sys.modules, name, module)
        spec = importlib.util.spec_from_file_location("isolated_tg_media_read", Path(__file__).parents[1] / "tg_media_read.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

    async def fake_run(args, timeout):
        calls.append(("run", args[0]))
        if args[0] == "ffprobe":
            return b"120.0\n", b""
        Path(args[-1]).write_bytes(b"ID3audio")
        return b"", b""

    async def fake_transcribe(path, dur):
        return {"text": "перекрытие только после минуса", "segments": [{"start": 0, "end": 3, "text": "перекрытие"}], "chunks": 1, "chunk_s": 600}

    monkeypatch.setattr(mod, "_run", fake_run)
    monkeypatch.setattr(mod.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(mod, "transcribe", fake_transcribe)
    app = FastAPI()
    app.include_router(mod.router)
    with TestClient(app) as client:
        yield client, calls, mod, dbns, sizes


def get(client, **p):
    return client.get("/api/tg/media", params={"chat": "goodtradealex", "id": 18, **p}, headers={"x-auth": "yes"})


def wait_done(client, mod):
    for _ in range(100):
        r = get(client).json()
        if r["state"] != "running":
            return r
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_requires_auth_and_validates(api):
    client, calls, mod, dbns, sizes = api
    assert client.get("/api/tg/media?chat=goodtradealex&id=18").status_code == 401
    assert get(client, chat="https://t.me/x").status_code == 422
    assert get(client, kind="video").status_code == 422
    assert get(client, id=0).status_code == 422
    assert calls == []


def test_voice_job_transcript_and_audio_artefact_only_read_calls(api):
    client, calls, mod, dbns, sizes = api
    r = get(client)
    assert r.status_code == 200 and r.json()["state"] == "running"
    done = wait_done(client, mod)
    assert done["state"] == "done", done
    assert done["transcript"]["text"].startswith("перекрытие")
    assert done["frames"] == []  # audio file: no frames
    a = get(client, kind="audio")
    assert a.status_code == 200 and a.headers["content-type"] == "audio/mpeg" and a.content == b"ID3audio"
    assert not any(c[0] == "forbidden" for c in calls)
    assert ("download_media", 18) in calls
    assert mod._running == {}
    assert get(client).json()["state"] == "done" and sum(1 for c in calls if c[0] == "download_media") == 1  # cached, not re-downloaded


def test_size_and_duration_caps(api):
    client, calls, mod, dbns, sizes = api
    sizes["size"] = mod.MAX_BYTES + 1
    assert get(client).status_code == 413
    sizes["size"], sizes["duration"] = 1000, mod.MAX_DURATION_S + 1
    assert get(client).status_code == 413
    assert not any(c[0] == "download_media" for c in calls)


def test_frame_before_job_404_and_rate_limit(api):
    client, calls, mod, dbns, sizes = api
    assert get(client, kind="frame", n=1).status_code == 404
    codes = [get(client, kind="frame", n=1).status_code for _ in range(mod.RATE_PER_MIN + 2)]
    assert 429 in codes


def test_not_connected_and_private_rejected(api):
    client, calls, mod, dbns, sizes = api
    m = mod.tg_for("user")
    m.authorized = False
    assert get(client).status_code == 400
    m.authorized = True
    orig = m.client.get_entity

    async def group(username):
        return Channel(id=2, title="g", photo=None, date=datetime(2026, 1, 1, tzinfo=timezone.utc), broadcast=False, username="grp", access_hash=1)

    m.client.get_entity = group
    assert get(client).status_code == 400
    assert not any(c[0] == "download_media" for c in calls)
    m.client.get_entity = orig


def test_failed_job_shows_error_until_retry(api, monkeypatch):
    client, calls, mod, dbns, sizes = api

    async def boom(path, dur):
        raise ValueError("whisper down")

    monkeypatch.setattr(mod, "transcribe", boom)
    get(client)
    r = wait_done(client, mod)
    assert r["state"] == "error" and "whisper down" in r["error"]
    assert get(client).json()["state"] == "error"
    assert sum(1 for c in calls if c[0] == "download_media") == 1
    assert get(client, retry="true").json()["state"] == "running"


def test_raw_range_read_only_and_aligned(api):
    client, calls, mod, dbns, sizes = api
    sizes["size"] = 256 * 20000
    assert get(client, kind="raw", offset=5).status_code == 422
    r = get(client, kind="raw", offset=mod.RAW_ALIGN, limit=1000)
    assert r.status_code == 200 and len(r.content) == 1000
    assert r.content == (bytes(range(256)) * 20000)[mod.RAW_ALIGN:mod.RAW_ALIGN + 1000]
    assert r.headers["x-file-size"] == str(256 * 20000)
    assert get(client, kind="raw", offset=8 * mod.RAW_ALIGN).status_code == 416
    assert not any(c[0] == "forbidden" for c in calls) and dbns.tg_media_jobs.docs == {}


def test_no_ffmpeg_on_server_reports_error(api, monkeypatch):
    client, calls, mod, dbns, sizes = api
    monkeypatch.setattr(mod.shutil, "which", lambda name: None)
    get(client)
    r = wait_done(client, mod)
    assert r["state"] == "error" and "kind=raw" in r["error"]
