"""Имитация сессий трейдера в собственном тестовом канале (tg_sim + tg_sim_plan): сценарий, тайминги, разбор, публикация."""
import asyncio
import os
import sys
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from mongomock_motor import AsyncMongoMockClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "tg_sim_test")

from test_goodtrade_session_chain import UID  # noqa: E402,F401  (env + stubs before engine)
import db as dbmod  # noqa: E402
import engine  # noqa: E402
import gt_start  # noqa: E402
import tg_sim  # noqa: E402
import virtual_channel  # noqa: E402
import tg_sim_plan as P  # noqa: E402
from session_parser import parse_session  # noqa: E402

CH = -1005623699565
LAUNCH = datetime(2026, 12, 28, 13, 50, 10, tzinfo=timezone.utc)


def plan():
    return P.build(LAUNCH)


def test_three_sessions_with_requested_outcomes_and_pairs():
    p = plan()
    assert [s["pair"] for s in p["sessions"]] == ["EUR/CHF OTC", "GBP/USD OTC", "AUD/CAD OTC"]
    by = {i: [t for t in p["ledger"] if t["session"] == i] for i in range(3)}
    assert all(t["stage"] == 0 and t["result"] == "win" for t in by[0])  # wins at once
    s1 = [(t["stage"], t["result"]) for t in by[1] if t["series"] == 0]
    assert s1 == [(0, "loss"), (1, "loss"), (2, "win")]  # wins on the 2nd overlap
    s2 = [(t["stage"], t["result"], t["stake"]) for t in by[2] if t["series"] == 1]
    assert s2 == [(0, "loss", 5000), (1, "loss", 12500), (2, "loss", 31250), (3, "loss", 78125)]  # all 3 overlaps lost, ×2.5
    for i in range(3):
        assert 4 <= len(by[i]) <= 7
        s = p["sessions"][i]
        assert 6 * 60 <= s["end_at"] - s["start_at"] <= 11 * 60
    first = p["sessions"][0]["start_at"]
    assert 0 < first - LAUNCH.timestamp() < 60 and p["messages"][-1]["at"] - LAUNCH.timestamp() < 42 * 60
    e0 = datetime.strptime("2026-12-28 " + p["sessions"][0]["first_entry"], "%Y-%m-%d %H:%M").replace(tzinfo=P.MSK).timestamp()
    assert 3 * 60 <= e0 - LAUNCH.timestamp() <= 5 * 60


def test_timings_follow_real_sessions():
    p = plan()
    ms = p["messages"]
    assert all(a["at"] <= b["at"] for a, b in zip(ms, ms[1:]))
    for s in p["sessions"]:
        e = datetime.strptime("2026-12-28 " + s["first_entry"], "%Y-%m-%d %H:%M").replace(tzinfo=P.MSK).timestamp()
        own = [m for m in ms if m["session"] == s["session"]]
        card = next(m for m in own if m["kind"] == "photo" and m["image"]["type"] == "card")
        pair = next(m for m in own if m["kind"] == "photo" and m["image"]["type"] == "terminal")
        assert 38 <= e - card["at"] <= 46 and 55 <= e - pair["at"] <= 80
        for m in own:
            if m["at"] >= e:
                assert 10 <= (m["at"] - e) % 60 <= 45, m  # trader posts 10–45 s after the candle opened


def test_texts_are_understood_like_goodtrade():
    p = plan()
    for s in p["sessions"]:
        trades = [t for t in p["ledger"] if t["session"] == s["session"]]
        texts = [m for m in p["messages"] if m["session"] == s["session"] and m["kind"] == "text"]
        assert parse_session(texts[0]["text"])["type"] == "announce"
        plans = [parse_session(m["text"]) for m in texts if "если сделка" in m["text"]]
        assert len(plans) == len(trades)
        for k, (sp, t) in enumerate(zip(plans, trades)):
            assert sp["direction"] == t["direction"] and bool(sp.get("overlap")) == bool(t["stage"]), (k, sp, t)
            if k + 1 < len(trades):
                nxt = trades[k + 1]
                branch = sp["plan_win"] if t["result"] == "win" else sp["plan_loss"]
                assert branch["direction"] == nxt["direction"] and branch["time"] == nxt["minute"], (k, sp, nxt)
        assert parse_session(texts[-1]["text"])["end"] is True
    card_text = ("Торговый сигнал\nВалютная пара\nEUR/CHF OTC\nВремя\n16:54 мск\nНаправление\nпродажа\nЭкспирация\n1 минута\n"
                 "Перекрытия\nдо 3х\n" + P.CARD_FOOTER)
    c = gt_start.parse(card_text)
    assert c == {**c, "asset": "EURCHF", "otc": True, "direction": "put", "time": "16:54", "expiry": 60, "overlaps": 3, "multiplier": 2.5}


def test_replies_chain_like_the_trader():
    ms = plan()["messages"]
    for i, m in enumerate(ms):
        if m["reply"] is not None:
            assert m["reply"] < i and ms[m["reply"]]["session"] == m["session"]
    first_plans = [m for m in ms if m["text"].startswith("Если сделка")]
    assert all(ms[m["reply"]]["image"]["type"] == "card" for m in first_plans)


# ── server runner ──────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def env(monkeypatch):
    mdb = AsyncMongoMockClient()["tg_sim"]
    monkeypatch.setattr(dbmod, "db", mdb)
    monkeypatch.setattr(tg_sim, "db", mdb)
    monkeypatch.setattr(engine, "db", mdb)
    monkeypatch.setitem(virtual_channel._mod, "engine", engine)
    posted = []

    async def fake_post(uid, method, cid, m, reply_mid):
        posted.append({"i": m["i"], "reply_mid": reply_mid, "kind": m["kind"], "at": time.time(), "due": m["at"]})
        return 100 + len(posted)

    monkeypatch.setattr(tg_sim, "post", fake_post)
    return types.SimpleNamespace(db=mdb, posted=posted)


async def seed(env, flag=True):
    await env.db.settings.replace_one({"_id": UID}, {"_id": UID, **dbmod.DEFAULT_SETTINGS,
                                                    "tg_channels": [{"id": CH, "title": "Му 1st Signal Channel", "virtual_only": flag},
                                                                    {"id": -1003659359280, "title": "GOODTRADE СИГНАЛЫ"}]}, upsert=True)


def owned(monkeypatch, ok=True):
    async def fake_check(uid, cid):
        s = await dbmod.get_settings(uid)
        import virtual_channel
        ch = virtual_channel.channel_of(s, cid)
        reasons = [] if virtual_channel.flagged(ch) and ok else ["нет"]
        return {"ok": not reasons, "reasons": reasons, "title": (ch or {}).get("title"), "method": "bot", "owner_ok": ok,
                "user": {}, "bot": {"can_post": True}}
    monkeypatch.setattr(tg_sim, "check", fake_check)


def body(n=4, step=0.3, **kw):
    t0 = time.time() + 0.2
    msgs = [tg_sim.SimMessage(at=t0 + i * step, kind="text", text=f"m{i}", reply_to=i - 1 if i else None) for i in range(n)]
    return tg_sim.StartIn(channel_id=str(CH), messages=msgs, **kw)


def test_runner_posts_in_order_on_time_with_reply_ids(env, monkeypatch):
    owned(monkeypatch)

    async def go():
        await seed(env)
        r = await tg_sim.start(body(), {"user_id": UID})
        await asyncio.sleep(2.5)
        return r, await env.db.tg_sim_runs.find_one({"_id": r["run_id"]})

    r, run = asyncio.run(go())
    assert run["status"] == "done" and [p["i"] for p in env.posted] == [0, 1, 2, 3]
    assert [p["reply_mid"] for p in env.posted] == [None, 101, 102, 103]
    assert all(-0.05 <= p["at"] - p["due"] < 1.0 for p in env.posted)
    assert all(m["status"] == "sent" for m in run["messages"]) and run["method"] == "bot"


def test_refuses_channel_without_virtual_only_or_not_owned(env, monkeypatch):
    from fastapi import HTTPException

    async def go(flag, ok):
        owned(monkeypatch, ok)
        await seed(env, flag)
        with pytest.raises(HTTPException) as e:
            await tg_sim.start(body(), {"user_id": UID})
        return e.value.status_code

    assert asyncio.run(go(False, True)) == 403 and asyncio.run(go(True, False)) == 403 and env.posted == []


def test_stops_when_flag_is_removed_and_on_stop(env, monkeypatch):
    owned(monkeypatch)

    async def go():
        await seed(env)
        r = await tg_sim.start(body(6, 0.4), {"user_id": UID})
        await asyncio.sleep(0.9)
        await seed(env, flag=False)
        await asyncio.sleep(1.5)
        run = await env.db.tg_sim_runs.find_one({"_id": r["run_id"]})
        await seed(env)
        r2 = await tg_sim.start(body(6, 0.4), {"user_id": UID})
        await asyncio.sleep(0.5)
        await tg_sim.stop(tg_sim.StopIn(run_id=r2["run_id"]), {"user_id": UID})
        n = len(env.posted)
        await asyncio.sleep(2.0)
        run2 = await env.db.tg_sim_runs.find_one({"_id": r2["run_id"]})
        return run, run2, n

    run, run2, n = asyncio.run(go())
    assert run["status"] == "stopped" and "сняли" in run["stop_reason"] and run["sent"] < 6
    assert run2["status"] == "stopped" and len(env.posted) == n  # nothing after stop


def test_validation(env, monkeypatch):
    from fastapi import HTTPException
    owned(monkeypatch)

    async def go(b):
        await seed(env)
        with pytest.raises(HTTPException) as e:
            await tg_sim.start(b, {"user_id": UID})
        return e.value.status_code

    late = tg_sim.StartIn(channel_id=str(CH), messages=[tg_sim.SimMessage(at=time.time() - 60, text="x")])
    bad_reply = tg_sim.StartIn(channel_id=str(CH), messages=[tg_sim.SimMessage(at=time.time() + 5, text="x", reply_to=0)])
    no_img = tg_sim.StartIn(channel_id=str(CH), messages=[tg_sim.SimMessage(at=time.time() + 5, kind="photo")])
    assert [asyncio.run(go(b)) for b in (late, bad_reply, no_img)] == [400, 400, 400] and env.posted == []


def test_check_never_returns_the_bot_token(env, monkeypatch):
    calls = []

    async def fake_bot(token, method, data=None, files=None):
        calls.append(method)
        if method == "getMe":
            return {"id": 9, "username": "relay_bot"}
        if method == "getChat":
            return {"title": "Му 1st Signal Channel", "type": "channel"}
        return [{"status": "creator", "user": {"id": 1339563278}}, {"status": "administrator", "user": {"id": 9}, "can_post_messages": True}]

    monkeypatch.setattr(tg_sim, "_bot", fake_bot)
    monkeypatch.setattr(tg_sim, "_tg", lambda uid: types.SimpleNamespace(authorized=False, me=None))

    async def go():
        await seed(env)
        await env.db.settings.update_one({"_id": UID}, {"$set": {"tg_bot_token": "123:SECRET", "tg_owner_id": 1339563278}})
        return await tg_sim.check(UID, str(CH)), await tg_sim.check(UID, "-1003659359280")

    c, other = asyncio.run(go())
    assert c["ok"] and c["method"] == "bot" and c["owner_ok"] and "SECRET" not in repr(c), c
    assert c["guard"] == {"process_signal": True, "run_real": True, "place_any": True, "run_real_refuses_channel": True}
    assert not other["ok"] and "у канала не включено «только виртуально»" in other["reasons"]
