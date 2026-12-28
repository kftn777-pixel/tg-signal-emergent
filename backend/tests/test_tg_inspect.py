"""Offline tests for authenticated read-only channel inspection."""
import importlib.util
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace as NS

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from telethon.tl.types import Channel, DocumentAttributeVideo, MessageMediaDocument, MessageMediaWebPage, WebPage


@pytest.fixture
def api(monkeypatch):
    calls = []
    now = datetime(2026, 3, 23, tzinfo=timezone.utc)
    channel = Channel(id=123, title="Alex", photo=None, date=now, broadcast=True,
                      username="goodtradealex", access_hash=1, left=True)
    video = NS(size=123456, mime_type="video/mp4", attributes=[DocumentAttributeVideo(duration=95, w=720, h=1280)])
    page = WebPage(id=1, url="https://youtu.be/abc", display_url="youtu.be/abc", hash=1,
                   title="A lesson", description="The description")

    def msg(mid, text="", media=None, grouped_id=None):
        return NS(id=mid, date=now, edit_date=None, raw_text=text, media=media,
                  document=video if isinstance(media, MessageMediaDocument) else None,
                  photo=None, grouped_id=grouped_id, views=4000, forwards=3,
                  reply_to=None, fwd_from=None, entities=[], action=None)

    messages = {14: msg(14, "Before"), 15: msg(15, "Full caption", MessageMediaDocument(document=video), 9),
                16: msg(16, "Sibling", MessageMediaDocument(document=video), 9),
                17: msg(17, "See link", MessageMediaWebPage(webpage=page)), 18: msg(18, "After"),
                50: msg(50, "Pinned")}

    class Telegram:
        async def get_entity(self, username):
            calls.append(("get_entity", username))
            return channel

        async def __call__(self, request):
            calls.append(("request", type(request).__name__))
            return NS(full_chat=NS(about="Public description", participants_count=99, pinned_msg_id=50))

        async def get_messages(self, entity, ids):
            calls.append(("get_messages", ids))
            return messages.get(ids) if isinstance(ids, int) else [messages.get(i) for i in ids]

    class Limits:
        counts = {}

        async def create_index(self, name, **kwargs):
            assert name == "expires_at" and kwargs == {"expireAfterSeconds": 0}

        async def find_one_and_update(self, query, update, **kwargs):
            key = query["_id"]
            self.counts[key] = self.counts.get(key, 0) + 1
            return {"count": self.counts[key]}

    manager = NS(authorized=True, client=Telegram())

    async def guarded(fn):
        return await fn()

    manager.guarded = guarded
    async def auth(request: Request):
        if request.headers.get("x-auth") != "yes":
            raise HTTPException(401, "Unauthorized")
        return {"user_id": "user"}

    modules = {"db": NS(db=NS(tg_inspect_limits=Limits())),
               "hub": NS(tg_for=lambda uid: manager), "auth": NS(get_current_user=auth)}
    with monkeypatch.context() as patch:
        for name, value in modules.items():
            module = ModuleType(name)
            module.__dict__.update(vars(value))
            patch.setitem(sys.modules, name, module)
        spec = importlib.util.spec_from_file_location("isolated_tg_inspect", Path(__file__).parents[1] / "tg_inspect.py")
        inspect = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(inspect)
    app = FastAPI()
    app.include_router(inspect.router)
    with TestClient(app) as client:
        yield client, manager, channel, calls, inspect


def read(client, ids="15,17,18", chat="goodtradealex"):
    return client.get("/api/tg/inspect", params={"ids": ids, "chat": chat}, headers={"x-auth": "yes"})


def test_nonmember_video_album_webpage_context_and_channel(api):
    client, manager, channel, calls, inspect = api
    r = read(client)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["channel"]["description"] == "Public description"
    assert data["channel"]["participants_count"] == 99
    assert data["channel"]["pinned_message"]["text"] == "Pinned"
    video, link, other = data["messages"]
    assert (video["text"], video["duration"], video["width"], video["height"]) == ("Full caption", 95, 720, 1280)
    assert video["media_type"] == "video" and video["file_size"] == 123456
    assert video["album_siblings"] == [16]
    assert link["webpage"]["title"] == "A lesson" and link["webpage"]["url"] == "https://youtu.be/abc"
    assert [m["id"] for m in data["context"]["15"]] == [14, 16, 17, 18]
    assert calls[0] == ("get_entity", "@goodtradealex") and channel.left
    assert [x for x in calls if x[0] == "request"] == [("request", "GetFullChannelRequest")]


def test_auth_limit_validation_missing_and_not_connected(api):
    client, manager, channel, calls, inspect = api
    assert client.get("/api/tg/inspect?chat=goodtradealex&ids=15").status_code == 401
    assert read(client, "0").status_code == 422
    assert read(client, ",".join(str(i) for i in range(1, 22))).status_code == 422
    assert read(client, "15", "https://t.me/goodtradealex").status_code == 422
    assert calls == []
    manager.authorized = False
    assert read(client, "15").status_code == 400 and calls == []
    manager.authorized = True
    assert read(client, "19").json()["messages"] == [{"id": 19, "missing": True}]
    assert read(client, "15").status_code == 200
    assert read(client, "15").status_code == 429


def test_private_or_group_rejected_before_read(api):
    client, manager, channel, calls, inspect = api
    channel.username = None
    assert read(client, "15").status_code == 400
    assert not any(name == "get_messages" for name, _ in calls)
