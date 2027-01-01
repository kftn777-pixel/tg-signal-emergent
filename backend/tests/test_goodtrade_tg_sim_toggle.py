"""Переключатель «Симуляция торговли» (tg_sim_loop): ВКЛ/ВЫКЛ, отказ без «только виртуально», остановка с «Закончим»,
восстановление после перезапуска, защита от двойного запуска, публикация только в тестовый канал."""
import asyncio
import os
import sys
import types
from pathlib import Path

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "tg_sim_toggle_test")

from test_goodtrade_session_chain import UID  # noqa: E402,F401  (env + stubs before engine)
import cluster  # noqa: E402
import db as dbmod  # noqa: E402
import engine  # noqa: E402
import prices  # noqa: E402
import tg_sim  # noqa: E402
import tg_sim_loop as L  # noqa: E402
import virtual_channel  # noqa: E402
from session_parser import parse_session  # noqa: E402

CH = L.SIM_CHANNEL
GT = L.GOODTRADE_CHANNEL
ADMIN = {"user_id": UID, "role": "admin"}


class Clock:
    def __init__(self):
        self.t = 1_767_268_800.0  # 2026-01-01 12:00:00 UTC, on a minute boundary

    def time(self):
        return self.t


@pytest.fixture
def env(monkeypatch):
    mdb = AsyncMongoMockClient()["tg_sim_toggle"]
    for mod in (dbmod, tg_sim, engine, L):
        monkeypatch.setattr(mod, "db", mdb)
    monkeypatch.setitem(virtual_channel._mod, "engine", engine)
    monkeypatch.setitem(cluster.state, "leader", True)
    monkeypatch.setattr(L, "_tasks", {})
    monkeypatch.setattr(L, "_locks", {})
    clock = Clock()
    monkeypatch.setattr(L, "time", types.SimpleNamespace(time=clock.time))
    e = types.SimpleNamespace(db=mdb, posted=[], clock=clock, step=0.002, pause_real=0.0, results=[], checks=0)

    async def fake_until(ts):
        if ts - clock.t > 200:  # only the pause between sessions is this long
            await asyncio.sleep(e.pause_real)
        clock.t = max(clock.t, ts)
        await asyncio.sleep(e.step)

    async def fake_post(uid, method, cid, m, reply_mid):
        e.posted.append({"cid": cid, "method": method, "kind": m["kind"], "text": m.get("text") or "", "reply_mid": reply_mid,
                         "has_image": bool(m.get("image_b64")), "at": clock.t})
        return 1000 + len(e.posted)

    async def fake_check(uid, cid):
        e.checks += 1
        s = await dbmod.get_settings(uid)
        ch = virtual_channel.channel_of(s, cid)
        reasons = [] if virtual_channel.flagged(ch) else ["у канала не включено «только виртуально»"]
        return {"ok": not reasons, "reasons": reasons, "title": (ch or {}).get("title"), "method": "user", "owner_ok": True}

    async def fake_result(uid, asset, direction, minute, rnd):
        return (e.results.pop(0) if e.results else "win"), "test"

    async def fake_payout(uid, asset):
        return 92, "живая"

    monkeypatch.setattr(L, "until", fake_until)
    monkeypatch.setattr(L, "_image", lambda spec, seed: "iVBORw0KGgo=")
    monkeypatch.setattr(L, "leg_result", fake_result)
    monkeypatch.setattr(tg_sim, "post", fake_post)
    monkeypatch.setattr(tg_sim, "check", fake_check)
    monkeypatch.setattr(prices, "payout_now", fake_payout)
    return e


async def seed(env, flag=True):
    await env.db.settings.replace_one({"_id": UID}, {"_id": UID, **dbmod.DEFAULT_SETTINGS, "plan_branch_source": "quote",
                                                    "tg_channels": [{"id": CH, "title": "Му 1st Signal Channel", "virtual_only": flag},
                                                                    {"id": GT, "title": "GOODTRADE СИГНАЛЫ"}]}, upsert=True)


async def wait_for(pred, timeout=5.0):
    for _ in range(int(timeout / 0.01)):
        if await pred():
            return True
        await asyncio.sleep(0.01)
    return False


async def on():
    return await L.toggle(L.ToggleIn(enabled=True), ADMIN)


async def off():
    return await L.toggle(L.ToggleIn(enabled=False), ADMIN)


def ends(posted):
    return [p for p in posted if p["text"].startswith("Закончим на сегодня")]


def test_on_trades_session_after_session_only_in_test_channel(env):
    async def go():
        await seed(env)
        before = await env.db.settings.find_one({"_id": UID})
        r = await on()
        assert r["enabled"] and r["changed"] and r["running"]
        assert await wait_for(lambda: _sessions(env, 2))
        r2 = await off()
        after = await env.db.settings.find_one({"_id": UID})
        return r2, before, after

    r2, before, after = asyncio.run(go())
    assert not r2["enabled"] and r2["sessions"] >= 2 and r2["messages_sent"] == len(env.posted)
    assert {p["cid"] for p in env.posted} == {CH} and all(p["method"] == "user" for p in env.posted)
    assert before == after  # user settings untouched
    texts = [p for p in env.posted if p["kind"] == "text"]
    assert parse_session(texts[0]["text"])["type"] == "announce"
    assert env.posted[2]["kind"] == "photo" and env.posted[2]["has_image"]  # «Торговый сигнал» card
    plans = [parse_session(p["text"]) for p in texts if "если сделка" in p["text"].lower()]
    assert plans[0]["type"] in ("plan", "open") and plans[0]["plan_win"] and plans[0]["plan_loss"]  # first reply to the card
    opens = [sp for sp in plans if sp["type"] == "open"]  # «В HH:MM открыл(и) …» (a session's first reply may be a bare plan)
    assert len(opens) >= len(plans) // 2 and all(sp["direction"] in ("call", "put") and (sp.get("plan_win") or sp.get("plan_loss")) for sp in opens)
    assert len(ends(env.posted)) >= 2 and all(parse_session(p["text"])["end"] is True for p in ends(env.posted))
    assert any(p["text"] == "С первого раза" and p["kind"] == "photo" for p in env.posted)
    announces = [i for i, p in enumerate(env.posted) if p["text"].startswith("👍Друзья!")]
    gap = env.posted[announces[1]]["at"] - next(p["at"] for p in env.posted if p["text"].startswith("Закончим"))
    assert L.PAUSE_S[0] <= gap  # a pause between sessions


async def _sessions(env, n):
    return int((await L.get_state(UID)).get("sessions") or 0) >= n


def test_refused_without_virtual_only_nothing_sent(env):
    async def go():
        await seed(env, flag=False)
        with pytest.raises(HTTPException) as e:
            await on()
        await asyncio.sleep(0.05)
        return e.value, await L.get_state(UID)

    err, st = asyncio.run(go())
    assert err.status_code == 403 and "только виртуально" in err.detail and "ничего не отправлено" in err.detail
    assert env.posted == [] and not st.get("enabled") and not L._tasks


def test_off_stops_at_once_and_closes_the_session(env):
    env.step = 0.02

    async def go():
        await seed(env)
        await on()
        assert await wait_for(lambda: _n_posted(env, 5))
        r = await off()
        n = len(env.posted)
        await asyncio.sleep(0.5)
        return r, n, await L.get_state(UID)

    r, n, st = asyncio.run(go())
    assert r["closed_session"] and not r["enabled"] and not r["running"]
    assert env.posted[-1]["text"].startswith("Закончим на сегодня") and len(env.posted) == n  # nothing after OFF
    assert len(ends(env.posted)) == 1 and not st["current"]["active"] and st["stop_reason"] == "выключено кнопкой"


async def _n_posted(env, n):
    return len(env.posted) >= n


def test_off_in_pause_just_stops(env):
    env.pause_real = 2.0

    async def go():
        await seed(env)
        await on()
        assert await wait_for(lambda: _sessions(env, 1))
        await asyncio.sleep(0.05)  # now in the pause before the next session
        n = len(env.posted)
        r = await off()
        await asyncio.sleep(0.3)
        return r, n

    r, n = asyncio.run(go())
    assert not r["closed_session"] and len(env.posted) == n and len(ends(env.posted)) == 1


def _first_session(env, results):
    env.results = list(results)

    async def go():
        await seed(env)
        await on()
        assert await wait_for(lambda: _sessions(env, 1))
        await off()

    asyncio.run(go())
    return env.posted[:next(i for i, p in enumerate(env.posted) if p["text"].startswith("Закончим")) + 1]


def test_loss_then_win_is_first_overlap(env):
    first = _first_session(env, ["loss", "win"])
    plans = [parse_session(p["text"]) for p in first if "сделка" in p["text"].lower()]
    assert plans[1]["type"] == "open" and plans[1]["overlap"] is True  # «В HH:MM открыл(и) перекрытие …»
    assert [p["text"] for p in first if p["kind"] == "photo"][1] == "Первое перекрытие"


def test_three_lost_overlaps_end_with_minus(env):
    first = _first_session(env, ["loss"] * 4)
    plans = [parse_session(p["text"]) for p in first if "сделка" in p["text"].lower()]
    assert len(plans) == 4 and [bool(sp.get("overlap")) for sp in plans] == [False, True, True, True]
    assert plans[-1]["plan_loss"] == {"stop": True}
    assert first[-2]["text"].startswith("Минус") and first[-1]["text"].startswith("Закончим на сегодня, взяли 0 из 1")


def test_restart_resumes_when_on_and_stays_quiet_when_off(env):
    async def go():
        await seed(env)
        # OFF in the DB: a restart (supervisor on the new leader) starts nothing
        await env.db.tg_sim_toggle.insert_one({"_id": UID, "enabled": False, "sessions": 3})
        await L.supervise_once()
        await asyncio.sleep(0.05)
        quiet = (list(env.posted), dict(L._tasks))
        # ON with a session cut by the restart: it is closed with «Закончим», then trading goes on after a pause
        await env.db.tg_sim_toggle.update_one({"_id": UID}, {"$set": {
            "enabled": True, "method": "user", "next_session_at": 0, "last_message": {"at": dbmod.iso()},
            "current": {"n": 3, "active": True, "sent": 6, "series_won": 1, "series_done": 1,
                        "legs": [{"result": "win"}, {"result": "loss"}], "started_at": dbmod.iso()}}})
        await L.supervise_once()
        await L.supervise_once()  # second pass must not spawn a twin task
        assert len(L._tasks) == 1
        assert await wait_for(lambda: _n_posted(env, 3))
        await off()
        return quiet

    (posted0, tasks0) = asyncio.run(go())
    assert posted0 == [] and tasks0 == {}
    assert env.posted[0]["text"].startswith("Закончим на сегодня, взяли 1 из 2")
    assert env.posted[1]["text"].startswith("👍Друзья!")
    assert env.posted[1]["at"] - env.posted[0]["at"] >= L.PAUSE_S[0]


def test_non_leader_does_not_trade(env, monkeypatch):
    async def go():
        await seed(env)
        monkeypatch.setitem(cluster.state, "leader", False)
        r = await on()
        await L.supervise_once()
        await asyncio.sleep(0.05)
        return r

    r = asyncio.run(go())
    assert r["enabled"] and not r["running"] and env.posted == []


def test_double_start_is_one_loop(env):
    env.step = 0.05

    async def go():
        await seed(env)
        a, b = await asyncio.gather(on(), on())
        c = await on()
        tasks = dict(L._tasks)
        assert await wait_for(lambda: _n_posted(env, 3))
        await off()
        return a, b, c, tasks

    a, b, c, tasks = asyncio.run(go())
    assert sorted([a["changed"], b["changed"]]) == [False, True] and c.get("already") and len(tasks) == 1
    assert sum(1 for p in env.posted if p["text"].startswith("👍Друзья!")) == 1


def test_never_posts_to_another_channel(env):
    async def go():
        await seed(env)
        await env.db.tg_sim_toggle.insert_one({"_id": UID, "enabled": True})
        out = []
        for cid in (GT, str(GT), -100123, "abc", None):
            with pytest.raises(L.Stopped):
                await L.send(UID, "user", "x", "test", cid=cid)
            out.append(cid)
        return out

    asyncio.run(go())
    assert env.posted == [] and L.allowed(CH) and not L.allowed(GT) and not L.allowed(-100123)


def test_flag_removed_mid_run_turns_off_without_posting(env):
    env.step = 0.02

    async def go():
        await seed(env)
        await on()
        assert await wait_for(lambda: _n_posted(env, 2))
        await seed(env, flag=False)
        n = len(env.posted)
        await asyncio.sleep(0.6)
        return n, await L.get_state(UID)

    n, st = asyncio.run(go())
    assert len(env.posted) <= n + 1 and not st["enabled"] and "сняли «только виртуально»" in st["stop_reason"]
    assert not ends(env.posted)  # «Закончим» is not sent either: the channel is no longer virtual-only
    assert not L._tasks


def test_one_shot_and_toggle_exclude_each_other(env):
    async def go():
        await seed(env)
        await env.db.tg_sim_runs.insert_one({"_id": "r1", "user_id": UID, "status": "running", "created_at": dbmod.iso()})
        with pytest.raises(HTTPException) as e1:
            await on()
        await env.db.tg_sim_runs.delete_many({})
        await on()
        msgs = [tg_sim.SimMessage(at=L.time.time() + 5, text="x")]
        with pytest.raises(HTTPException) as e2:
            await tg_sim.start(tg_sim.StartIn(channel_id=str(CH), messages=msgs), {"user_id": UID})
        await off()
        return e1.value.status_code, e2.value.status_code

    assert asyncio.run(go()) == (409, 409)


def test_admin_only():
    from auth import require_admin
    for route in L.router.routes:
        assert any(d.call is require_admin for d in route.dependant.dependencies), route.path
    with pytest.raises(HTTPException) as e:
        asyncio.run(require_admin({"user_id": "u", "role": "user"}))
    assert e.value.status_code == 403


def test_leg_result_by_po_prices_or_coin(monkeypatch):
    import random
    quotes = {}

    async def fake_price(uid, asset, ts):
        return quotes.get(ts), "pocket-real"

    monkeypatch.setattr(engine, "_price_at", fake_price)
    real = L.__dict__["leg_result"]
    quotes.update({600: 1.1000, 660: 1.1005})
    assert asyncio.run(real(UID, "EURCHF_otc", "call", 600, random.Random(1)))[0] == "win"
    assert asyncio.run(real(UID, "EURCHF_otc", "put", 600, random.Random(1)))[0] == "loss"
    quotes.clear()
    res, src = asyncio.run(real(UID, "EURCHF_otc", "put", 600, random.Random(1)))
    assert res in ("win", "loss") and "жребий" in src


def test_card_and_screens_render_with_cyrillic_font():
    import tg_sim_render
    png = tg_sim_render.image_for({"type": "card", "pair": "EUR/CHF OTC", "time": "12:34", "direction": "продажа"}, "x", 1)
    shot = tg_sim_render.image_for({"type": "trade", "pair": "EUR/CHF OTC", "clock": 1.7e9, "direction": "call", "stake": 5000,
                                    "profit": 4600, "note": "EUR/CHF OTC покупка M1"}, "x", 2)
    assert png[:4] == b"\x89PNG" and shot[:4] == b"\x89PNG"
