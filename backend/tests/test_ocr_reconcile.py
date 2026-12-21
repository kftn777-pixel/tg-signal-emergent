"""Goodtrade OCR reconcile: the feed text, the trader's screenshots and an OCR copy of every text message give ONE result per entry.

Runs the real engine (process_signal / handle_session / session_trade / execute) on the virtual clock and mongomock of
test_goodtrade_session_chain; vision/OCR, Telegram, Pocket Option and prices are stubbed.
"""
import asyncio
import itertools
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_goodtrade_session_chain as gt  # noqa: E402
from test_goodtrade_session_chain import sim  # noqa: E402,F401 — fixture

import ahead  # noqa: E402
import engine  # noqa: E402
import ocr_reconcile  # noqa: E402
import tg_media  # noqa: E402

UID, CH = gt.UID, gt.CH_ID


@pytest.fixture
def osim(sim, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ocr_reconcile, "db", sim.db)
    monkeypatch.setattr(ocr_reconcile, "time", types.SimpleNamespace(time=sim.clock.time))
    monkeypatch.setattr(ocr_reconcile, "now", lambda: datetime.fromtimestamp(sim.clock.t, timezone.utc))
    sim.ocr, sim.rendered = {}, []

    async def render(title, text, context, posted):
        sim.rendered.append({"title": title, "text": text, "context": context, "posted": posted})
        return text.encode()

    async def read(png):
        delay, out = sim.ocr.get(png.decode(), (2, None))
        await asyncio.sleep(delay)
        return out if out is not None else {"signal_text": png.decode()}

    async def no_ahead(*a, **kw):
        return None

    async def not_signal(text, memory=None):
        return {"is_signal": False}

    async def no_memory(*a, **kw):
        return None

    monkeypatch.setattr(ocr_reconcile, "render_png", render)
    monkeypatch.setattr(ocr_reconcile, "read_png", read)
    monkeypatch.setattr(ahead, "read", no_ahead)
    monkeypatch.setattr(engine, "parse_signal", not_signal)
    monkeypatch.setitem(sys.modules, "chmodel", types.SimpleNamespace(memory=no_memory))
    sim.ids = itertools.count(1)
    return sim


async def post(sm, text, extra=None, posted=None, msgs=None):
    """What tg_media.deliver does: the feed path first, then the OCR copy in the background."""
    cap = sm.clock.t if posted is None else posted
    ex = {"tg_message_ids": [next(sm.ids)], **(extra or {})}
    r = await engine.process_signal(UID, text, CH, captured_at=cap, extra=ex)
    task = ocr_reconcile.after_feed(UID, CH, msgs or [], text, cap, ex)
    return r, task


async def finish(sm, task, limit=120):
    """Run the virtual clock until the background OCR task is done."""
    for _ in range(limit):
        if task.done():
            break
        await sm.clock.advance_to(sm.clock.t + 1)
    return task.result()


async def go_to(sm, hms):
    h, m, s = map(int, hms.split(":"))
    await sm.clock.advance_to(sm.start.replace(hour=h, minute=m, second=s).timestamp())


async def doc(sm, sig_id):
    return await sm.db.signals.find_one({"id": sig_id}, {"_id": 0})


def bets(sm):
    return [(datetime.fromtimestamp(b["at"] + 1, gt.MSK).strftime("%H:%M"), b["asset"], b["direction"]) for b in sm.po.placed]


SHOT = {**gt.IMG, "image_pair": {"asset": "EURUSD", "otc": True}, "image_direction": "put", "image_ai_seconds": 9.0,
        "image_excerpt": "EUR/USD OTC; 10:47:01 UTC+3; ▼ 5,000 ₽; 00:41"}


# ── setting ─────────────────────────────────────────────────────────────────────────────────────────────────────

def test_default_on_for_goodtrade_off_for_others_and_only_session_channels():
    assert ocr_reconcile.enabled({"id": 1, "title": "GOODTRADE СИГНАЛЫ", "parse_mode": "auto"})
    assert ocr_reconcile.enabled({"id": 1, "title": "Good Trade signals", "parse_mode": "auto"})
    assert not ocr_reconcile.enabled({"id": 1, "title": "GOODTRADE СИГНАЛЫ", "ocr_reconcile": False})
    assert not ocr_reconcile.enabled({"id": 2, "title": "Pocket Option Signals", "parse_mode": "session"})
    assert ocr_reconcile.enabled({"id": 2, "title": "Pocket Option Signals", "parse_mode": "session", "ocr_reconcile": True})
    assert not ocr_reconcile.enabled({"id": 3, "title": "Калашников", "parse_mode": "auto", "ocr_reconcile": True})
    assert not ocr_reconcile.enabled(None)


def test_setting_off_persists_through_the_api(sim, monkeypatch):  # noqa: F811
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import auth
    monkeypatch.setattr(ocr_reconcile, "db", sim.db)
    app = FastAPI()
    app.include_router(ocr_reconcile.router)
    app.dependency_overrides[auth.get_current_user] = lambda: {"user_id": UID}
    asyncio.run(gt.seed(sim, parse_mode="auto"))
    c = TestClient(app)
    assert c.get(f"/api/ocr-reconcile/{CH}").json()["enabled"] is True
    r = c.put(f"/api/ocr-reconcile/{CH}", json={"on": False}).json()
    assert r["ocr_reconcile"] is False and r["enabled"] is False
    got = c.get(f"/api/ocr-reconcile/{CH}").json()
    assert got["ocr_reconcile"] is False and got["enabled"] is False and got["default"] is True
    stored = asyncio.run(sim.db.settings.find_one({"_id": UID}))["tg_channels"][0]
    assert stored["ocr_reconcile"] is False
    assert c.put(f"/api/ocr-reconcile/{CH}", json={"on": None}).json()["enabled"] is True
    assert c.put("/api/ocr-reconcile/123", json={"on": True}).status_code == 404


def test_channel_list_put_keeps_false():
    """PUT /telegram/channels merges {defaults, stored, sent}: a sent false must win over a stored true."""
    try:
        if "BinaryOptionsToolsV2" not in sys.modules:
            raise ImportError
        import server
    except Exception:  # noqa: BLE001 — server needs the full runtime; the model below mirrors it
        server = None
    from pydantic import BaseModel
    from typing import Optional
    if server is not None:
        Item = server.ChannelItem
    else:
        src = (Path(__file__).resolve().parents[1] / "server.py").read_text()
        assert "    ocr_reconcile: Optional[bool] = None\n" in src

        class Item(BaseModel):
            id: int
            title: str = ""
            ocr_reconcile: Optional[bool] = None
    old = {"id": CH, "title": "GOODTRADE", "ocr_reconcile": True}
    sent = Item(id=CH, title="GOODTRADE", ocr_reconcile=False)
    merged = {**sent.model_dump(), **old, **sent.model_dump(exclude_unset=True)}
    assert merged["ocr_reconcile"] is False
    untouched = Item(id=CH, title="GOODTRADE")
    assert {**untouched.model_dump(), **{"id": CH, "ocr_reconcile": False}, **untouched.model_dump(exclude_unset=True)}["ocr_reconcile"] is False
    import db as dbmod
    assert "ocr_reconcile" in dbmod.WATCHED_CHANNEL_KEYS


def test_setting_off_runs_no_ocr(osim):
    async def go():
        await gt.seed(osim, parse_mode="session", ch_over={"candle_sync": False, "ocr_reconcile": False})
        await go_to(osim, "10:46:05")
        await post(osim, "EUR/USD OTC")
        await go_to(osim, "10:47:02")
        _, task = await post(osim, "В 10:47 открыл продажу")
        res = await finish(osim, task)
        await go_to(osim, "10:49:00")
        return res

    res = asyncio.run(go())
    assert res == {"action": "off"} and osim.rendered == []
    assert bets(osim) == [("10:47", "EURUSD_otc", "put")]


# ── reconciliation ───────────────────────────────────────────────────────────────────────────────────────────────

def test_same_entry_from_text_screenshot_and_render_is_one_bet(osim):
    async def go():
        await gt.seed(osim, parse_mode="session", ch_over={"candle_sync": False})
        await go_to(osim, "10:46:05")
        await post(osim, "EUR/USD OTC")
        await go_to(osim, "10:47:02")
        feed, t1 = await post(osim, "В 10:47 открыл продажу")
        await go_to(osim, "10:47:20")
        shot, t2 = await post(osim, "EUR/USD OTC продажа M1", extra=SHOT, posted=osim.clock.t - 9)
        r1, r2 = await finish(osim, t1), await finish(osim, t2)
        await go_to(osim, "10:49:00")
        led = await osim.db.entry_ledger.find({}, {"_id": 0}).to_list(10)
        return feed, shot, r1, r2, await doc(osim, feed["id"]), await doc(osim, shot["id"]), led

    feed, shot, r1, r2, fd, sd, led = asyncio.run(go())
    assert bets(osim) == [("10:47", "EURUSD_otc", "put")], (fd, sd)
    assert r1["action"] == "duplicate" and sd["status"] == "ignored"
    assert len(led) == 1 and led[0]["signal_id"] == feed["id"]
    assert [x["source"] for x in led[0]["sources"]] == ["feed", "render"]
    assert fd["audit"]["fields"]["direction"] == "лента" and fd["audit"]["fields"]["asset"] == "пара сессии"
    assert "OCR рендера текста" in fd["audit"]["sources"] and fd["audit"]["key"] == "EURUSD put 10:47"


def test_missing_pair_is_filled_from_ocr_of_the_message_copy(osim):
    """No pair announced yet; the text replies to the trader's pair message — the OCR copy shows the quoted pair."""
    class Reply:
        raw_text = "AUD/USD OTC"

    class Msg:
        id, reply_to, raw_text, media, reply_markup = 7, object(), "В 10:47 открыл продажу", None, None

        async def get_reply_message(self):
            return Reply()

    async def go():
        await gt.seed(osim, parse_mode="session", ch_over={"candle_sync": False})
        await go_to(osim, "10:40:00")
        _, t0 = await post(osim, "Друзья! В 10:47 мск проведем торговую сессию. Торговля на OTC")
        await finish(osim, t0)
        await go_to(osim, "10:47:02")
        osim.ocr["В 10:47 открыл продажу"] = (2, {"signal_text": "↪ AUD/USD OTC\nВ 10:47 открыл продажу"})
        feed, task = await post(osim, "В 10:47 открыл продажу", msgs=[Msg()])
        first = await doc(osim, feed["id"])
        status_before = (first["status"], first["note"])
        res = await finish(osim, task)
        await go_to(osim, "10:49:00")
        return feed, status_before, res, await doc(osim, feed["id"])

    feed, before, res, d = asyncio.run(go())
    assert before[0] == "ignored" and "пара ещё не объявлена" in before[1]
    assert osim.rendered[-1]["context"] == ["↪ AUD/USD OTC"]
    assert res["action"] == "added", res
    assert bets(osim) == [("10:47", "AUDUSD_otc", "put")]
    assert d["audit"]["fields"]["asset"] == "OCR рендера текста" and d["audit"]["fields"]["direction"] == "лента"
    assert d["ocr_fill"]["fields"] == ["пара"] and d["status"] == "done"


def test_conflicting_direction_feed_wins_and_is_noted(osim):
    async def go():
        await gt.seed(osim, parse_mode="session", ch_over={"candle_sync": False})
        await go_to(osim, "10:46:05")
        await post(osim, "EUR/USD OTC")
        await go_to(osim, "10:47:02")
        osim.ocr["В 10:47 открыл продажу"] = (2, {"signal_text": "В 10:47 открыл покупку", "direction": "call"})
        feed, task = await post(osim, "В 10:47 открыл продажу")
        res = await finish(osim, task)
        await go_to(osim, "10:49:00")
        return res, await doc(osim, feed["id"])

    res, d = asyncio.run(go())
    assert bets(osim) == [("10:47", "EURUSD_otc", "put")]
    assert res["action"] == "duplicate"
    assert any("OCR call ≠ лента put — оставлено из ленты" in n for n in d["audit"]["notes"]), d["audit"]


def test_conflicting_direction_when_ocr_fills_the_pair_keeps_feed_direction(osim):
    async def go():
        await gt.seed(osim, parse_mode="session", ch_over={"candle_sync": False})
        await go_to(osim, "10:40:00")
        await finish(osim, (await post(osim, "В 10:47 проведем торговую сессию"))[1])
        await go_to(osim, "10:47:02")
        osim.ocr["В 10:47 открыл продажу"] = (2, {"signal_text": "AUD/USD OTC\nВ 10:47 открыл покупку"})
        feed, task = await post(osim, "В 10:47 открыл продажу")
        res = await finish(osim, task)
        await go_to(osim, "10:49:00")
        return res, await doc(osim, feed["id"])

    res, d = asyncio.run(go())
    assert res["action"] == "added" and bets(osim) == [("10:47", "AUDUSD_otc", "put")]
    assert any("оставлено из ленты" in n for n in d["audit"]["notes"])


def test_screenshot_direction_conflicting_with_caption_keeps_caption(osim, monkeypatch):
    class Photo:
        pass

    class Msg:
        id, grouped_id, media, reply_markup = 11, None, None, None
        raw_text = "В 10:47 открыл продажу"
        photo, sticker, document, voice, audio, gif, video, video_note, file = Photo(), None, None, None, None, None, None, None, None
        date = None

    seen = []

    class Manager:
        uid = UID
        client = types.SimpleNamespace(download_media=None)

        async def on_message(self, text, chat_id, captured_at=None, extra=None):
            seen.append((text, extra))
            return await engine.process_signal(UID, text, chat_id, captured_at=osim.clock.t, extra=extra)

    async def download(m, file=None):
        return b"x" * 200

    async def read(images, caption, retries=1, focus=False):
        return {"asset": "EURUSD", "otc": True, "direction": "call", "signal_text": "EUR/USD OTC", "visible_text": "EUR/USD OTC ▲"}

    async def as_image(data, m):
        return data

    async def blocks(*a):
        return False

    Manager.client.download_media = download
    monkeypatch.setattr(tg_media, "_read_with_retry", read)
    monkeypatch.setattr(tg_media, "to_image_bytes", as_image)
    monkeypatch.setattr(tg_media, "lower_region", lambda b: b)
    import focus
    monkeypatch.setattr(focus, "blocks", blocks)
    import db as dbmod
    monkeypatch.setattr(dbmod, "db", osim.db)

    async def go():
        await gt.seed(osim, parse_mode="session", ch_over={"candle_sync": False})
        await go_to(osim, "10:46:05")
        await post(osim, "EUR/USD OTC")
        await go_to(osim, "10:47:02")
        await tg_media.deliver(Manager(), [Msg()], CH)
        for t in list(ocr_reconcile._TASKS):
            await finish(osim, t)
        await go_to(osim, "10:49:00")
        return await osim.db.signals.find_one({"tg_message_ids": 11}, {"_id": 0})

    d = asyncio.run(go())
    assert seen[0][1]["image_direction"] == "put" and seen[0][1]["image_direction_ocr"] == "call"
    assert bets(osim) == [("10:47", "EURUSD_otc", "put")]
    assert any("оставлено из текста" in n for n in d["audit"]["notes"])


def test_ocr_only_entry_fitting_the_session_is_added(osim):
    async def go():
        await gt.seed(osim, parse_mode="session", ch_over={"candle_sync": False})
        await go_to(osim, "10:46:05")
        await post(osim, "EUR/USD OTC")
        await go_to(osim, "10:47:03")
        osim.ocr["Вход 10:47 👇"] = (2, {"signal_text": "EUR/USD OTC продажа M1 вход 10:47", "direction": "put"})
        feed, task = await post(osim, "Вход 10:47 👇")
        res = await finish(osim, task)
        await go_to(osim, "10:49:00")
        return feed, res, await doc(osim, feed["id"])

    feed, res, d = asyncio.run(go())
    assert feed["status"] == "ignored" and "Жду недостающую" in feed["note"]
    assert res["action"] == "added" and "вход только из OCR" in res["note"]
    assert bets(osim) == [("10:47", "EURUSD_otc", "put")]
    assert d["audit"]["fields"]["direction"] == "OCR рендера текста"


def test_ocr_only_entry_with_other_pair_is_rejected(osim):
    async def go():
        await gt.seed(osim, parse_mode="session", ch_over={"candle_sync": False})
        await go_to(osim, "10:46:05")
        await post(osim, "EUR/USD OTC")
        await go_to(osim, "10:47:03")
        osim.ocr["Вход 10:47 👇"] = (2, {"signal_text": "GBP/JPY OTC продажа M1 вход 10:47"})
        _, task = await post(osim, "Вход 10:47 👇")
        res = await finish(osim, task)
        await go_to(osim, "10:49:00")
        return res

    res = asyncio.run(go())
    assert res["action"] == "rejected" and "пара сессии" in res["note"] and bets(osim) == [], (res, bets(osim))


def test_ocr_only_late_entry_is_rejected(osim):
    async def go():
        await gt.seed(osim, parse_mode="session", ch_over={"candle_sync": False})
        await go_to(osim, "10:46:05")
        await post(osim, "EUR/USD OTC")
        await go_to(osim, "10:47:40")
        osim.ocr["Вход 10:47 👇"] = (2, {"signal_text": "EUR/USD OTC продажа M1 вход 10:47"})
        feed, task = await post(osim, "Вход 10:47 👇", posted=osim.clock.t - 35)
        res = await finish(osim, task)
        await go_to(osim, "10:50:00")
        return res, await doc(osim, feed["id"])

    res, d = asyncio.run(go())
    assert res["action"] == "rejected" and "опоздание" in res["note"]
    assert bets(osim) == [] and d["status"] == "ignored"


def test_closed_trade_screenshot_reading_is_never_a_bet(osim):
    async def go():
        await gt.seed(osim, parse_mode="session", ch_over={"candle_sync": False})
        await go_to(osim, "10:46:05")
        await post(osim, "EUR/USD OTC")
        await go_to(osim, "10:48:20")
        feed, t0 = await post(osim, "С первого раза")
        await finish(osim, t0)
        f = ocr_reconcile.ocr_fields({"asset": "EURUSD", "otc": True, "direction": "put", "entry_time": "10:47",
                                      "visible_text": "Время открытия: 10:47:00; Время закрытия: 10:47:59; Ваш прогноз: ПРОДАТЬ"},
                                     {"signal_tz": "Europe/Moscow"})
        res = await ocr_reconcile.reconcile(UID, CH, feed["id"], "shot", f, osim.clock.t)
        await go_to(osim, "10:50:00")
        return f, res

    f, res = asyncio.run(go())
    assert f["closed"] and res["action"] == "report"
    assert bets(osim) == []


def test_trader_reports_are_not_bets(osim):
    async def go():
        await gt.seed(osim, parse_mode="session", ch_over={"candle_sync": False})
        await go_to(osim, "10:46:05")
        await post(osim, "EUR/USD OTC")
        out = []
        for i, text in enumerate(["С первого раза", "Первое перекрытие", "Минус"]):
            await go_to(osim, f"10:4{7 + i}:10")
            osim.ocr[text] = (1, {"signal_text": f"{text}\nEUR/USD OTC продажа M1", "direction": "put"})
            feed, task = await post(osim, text)
            out.append((feed["status"], (await finish(osim, task))["action"]))
        await go_to(osim, "10:52:00")
        return out

    out = asyncio.run(go())
    assert bets(osim) == [], out
    # «С первого раза» / «Минус» read as reports; «Первое перекрытие» without a direction is not an entry either
    assert [a for _, a in out] == ["report", "none", "report"], out


def test_ocr_timeout_does_not_block_the_feed_bet(osim):
    async def go():
        await gt.seed(osim, parse_mode="session", ch_over={"candle_sync": False})
        await go_to(osim, "10:46:05")
        await post(osim, "EUR/USD OTC")
        await go_to(osim, "10:47:02")
        osim.ocr["В 10:47 открыл продажу"] = (999, None)
        feed, task = await post(osim, "В 10:47 открыл продажу")
        await osim.clock.advance_to(osim.clock.t + 1)
        placed_early = bets(osim)
        pending = not task.done()
        await go_to(osim, "10:48:00")
        return feed, placed_early, pending, task.result(), await doc(osim, feed["id"])

    feed, early, pending, res, d = asyncio.run(go())
    assert feed["status"] == "executing" and pending
    assert early == [("10:47", "EURUSD_otc", "put")]
    assert res == {"action": "timeout"} and any("нет ответа за 30 с" in n for n in d["audit"]["notes"])


def test_outside_announced_session_no_render(osim):
    async def go():
        await gt.seed(osim, parse_mode="session", ch_over={"candle_sync": False})
        await go_to(osim, "10:46:05")
        _, task = await post(osim, "Всем доброе утро")
        return await finish(osim, task)

    assert asyncio.run(go()) == {"action": "outside"} and osim.rendered == []


def test_render_message_draws_a_png_card():
    png = ocr_reconcile.render_message("GOODTRADE", "В 15:01 открыли продажу, если сделка зайдёт, в 15:02 купим\nAUD/USD OTC",
                                       ["↪ AUD/USD OTC"], "15:01:16")
    from PIL import Image
    import io
    im = Image.open(io.BytesIO(png))
    assert im.format == "PNG" and im.width == 1080 and im.height > 160


def test_ocr_fields_of_a_rendered_plan_text():
    f = ocr_reconcile.ocr_fields({"signal_text": "В 15:01 открыли продажу, если сделка зайдёт, в 15:02 купим, если сделка не зайдёт, в 15:02 перекрытие продажа",
                                  "direction": "call"}, {"signal_tz": "Europe/Moscow"}, text_only=True)
    assert f["direction"] == "put" and f["entry_time"] == "15:01" and f["plan_win"]["direction"] == "call"
    assert not f["closed"] and not f["report"]
    plan_only = ocr_reconcile.ocr_fields({"signal_text": "Если сделка зайдёт, 15:01 продадим", "direction": "put"}, {"signal_tz": "Europe/Moscow"}, text_only=True)
    assert plan_only["direction"] is None


# ── the real 2026-12-20 session, now with the OCR copy of every text message ──────────────────────────────────

def test_goodtrade_session_2026_12_20_replay_with_ocr_has_no_regression(osim, monkeypatch):
    sim_ = osim
    gt.at(sim_, gt.t("14:38:00"))
    for hm_, mv in gt.MOVES.items():
        sim_.market.moves[int(gt.t(hm_ + ":00").timestamp())] = mv
    sim_.po.client.latency = 0.7

    async def fake_ahead(uid, chat_id, text, tz=None):
        return gt.AHEAD.get(f"{text}@{datetime.fromtimestamp(sim_.clock.t, gt.MSK):%H:%M}")

    async def fake_parse(text, memory=None):
        for k, v in gt.AI.items():
            if text.startswith(k):
                return dict(v)
        return {"is_signal": False}

    monkeypatch.setattr(ahead, "read", fake_ahead)
    monkeypatch.setattr(engine, "parse_signal", fake_parse)
    results = []

    async def go():
        await gt.seed(sim_, parse_mode="auto", ch_over={"candle_sync": True, "exp_override": True, "exp_override_s": 60, "session_auto": True})
        ids = []
        for recv, posted, text, extra in gt.SESSION_1220:
            if recv == "RESTART":
                await sim_.clock.advance_to(gt.t("15:04:50").timestamp())
                await gt.restart(sim_)
                await sim_.db.trades.update_many({"status": "reconciling"}, {"$set": {"status": "closed", "recovery.state": "done"}})
                continue
            await sim_.clock.advance_to(gt.t(recv).timestamp())
            ex = {"tg_message_ids": [len(ids)], **extra}
            r = await engine.process_signal(UID, text, CH, captured_at=gt.t(posted).timestamp(), extra=ex)
            ids.append(r["id"])
            results.append(ocr_reconcile.after_feed(UID, CH, [], text, gt.t(posted).timestamp(), ex))
        await sim_.clock.advance_to(gt.t("15:12:00").timestamp())
        docs = {d["id"]: d for d in await sim_.db.signals.find({"user_id": UID}, {"_id": 0}).to_list(200)}
        return ids, docs, await gt.virtual_entries(sim_), gt.pocket_entries(sim_), [t.result() for t in results if t.done()]

    ids, docs, virt, pocket, res = asyncio.run(go())
    # 15:05/15:06 were mid-candle screenshot entries before: a candle-synced session now enters only at the candle boundary
    expected = [("15:02", "put"), ("15:03", "put"), ("15:04", "call")]
    # the session's first entry (screenshot 15:01:02, delivered 15:01:36) is repeated virtually from price history, never on PO;
    # the OCR copy of it is the same entry (one virtual trade per candle)
    assert pocket == expected and virt == [("15:01", "put")] + expected, (pocket, virt)
    # every text message got an OCR copy; none of them added a bet (texts were all read by the feed)
    texts = [m for m in gt.SESSION_1220 if m[0] != "RESTART" and not m[3]]
    assert len(sim_.rendered) == len(texts)  # the announcement opens the window and is copied too
    assert not [r for r in res if r.get("action") == "added"], res
    closed = next(docs[i] for m, i in zip([m for m in gt.SESSION_1220 if m[0] != "RESTART"], ids) if m[2] == "С первого раза")
    assert closed["status"] == "ignored" and "закрытой сделки" in closed["note"]
    assert any("не ставка" in n for n in closed["audit"]["notes"])


def test_rendered_copy_goes_to_vision_as_an_image(monkeypatch):
    seen = {}

    async def fake_read(images, caption, focus=False):
        seen.update(n=len(images), focus=focus, head=images[0][:8], caption=caption)
        return {"signal_text": "AUD/USD OTC"}

    monkeypatch.setattr(tg_media, "read_images", fake_read)
    png = ocr_reconcile.render_message("GOODTRADE", "В 15:01 открыли продажу", [], "")
    out = asyncio.run(ocr_reconcile.read_png(png))
    assert out == {"signal_text": "AUD/USD OTC"} and seen["n"] == 1 and seen["focus"] is True and seen["head"] == b"\x89PNG\r\n\x1a\n"


def test_deliver_text_message_feeds_first_then_copies_in_background(osim, monkeypatch):
    class Msg:
        id, grouped_id, media, reply_markup, reply_to = 21, None, None, None, None
        raw_text = "В 10:47 открыл продажу"
        photo = sticker = document = voice = audio = gif = video = video_note = file = date = None

    order = []

    class Manager:
        uid = UID

        async def on_message(self, text, chat_id, captured_at=None, extra=None):
            order.append(("feed", [r["text"] for r in osim.rendered]))
            return await engine.process_signal(UID, text, chat_id, captured_at=osim.clock.t, extra=extra)

    async def blocks(*a):
        return False

    import focus
    import db as dbmod
    monkeypatch.setattr(focus, "blocks", blocks)
    monkeypatch.setattr(dbmod, "db", osim.db)

    async def go():
        await gt.seed(osim, parse_mode="session", ch_over={"candle_sync": False})
        await go_to(osim, "10:46:05")
        await post(osim, "EUR/USD OTC")
        await go_to(osim, "10:47:02")
        await tg_media.deliver(Manager(), [Msg()], CH)
        await osim.clock.settle()
        placed = bets(osim)
        res = [await finish(osim, t) for t in list(ocr_reconcile._TASKS)]
        await go_to(osim, "10:49:00")
        return placed, res

    placed, res = asyncio.run(go())
    assert order == [("feed", ["EUR/USD OTC"])] and placed == [("10:47", "EURUSD_otc", "put")]
    assert [r["action"] for r in res] == ["duplicate"] and osim.rendered[-1]["text"] == "В 10:47 открыл продажу"
    assert bets(osim) == [("10:47", "EURUSD_otc", "put")]


def test_two_ocr_fills_of_one_entry_at_the_same_time_make_one_bet(osim):
    async def go():
        await gt.seed(osim, parse_mode="session", ch_over={"candle_sync": False})
        await go_to(osim, "10:46:05")
        await post(osim, "EUR/USD OTC")
        await go_to(osim, "10:47:02")
        for text in ("Вход 10:47 👇", "Вход 10:47 👇👇"):
            osim.ocr[text] = (2, {"signal_text": "EUR/USD OTC продажа вход 10:47"})
        _, t1 = await post(osim, "Вход 10:47 👇")
        _, t2 = await post(osim, "Вход 10:47 👇👇")
        r1, r2 = await finish(osim, t1), await finish(osim, t2)
        await go_to(osim, "10:49:00")
        return r1, r2

    r1, r2 = asyncio.run(go())
    assert sorted([r1["action"], r2["action"]]) == ["added", "duplicate"], (r1, r2)
    assert bets(osim) == [("10:47", "EURUSD_otc", "put")]


# ── production audit 21.12 ──────────────────────────────────────────────────────────────────────────────────────

OVERLAP_AI = {"is_signal": False, "is_overlap": True, "multiplier": None}


async def old_trade(sm, asset, direction, minutes_ago, overlap_depth=None):
    p = {"is_signal": True, "asset": asset, "otc": True, "direction": direction, "expiry_seconds": 60, "entry_time": None,
         "po_asset": asset + "_otc", "session": True, **({"overlap": {"depth": overlap_depth, "multiplier": 2}} if overlap_depth else {})}
    sid = f"old-{asset}-{minutes_ago}"
    await sm.db.signals.insert_one({"id": sid, "user_id": UID, "channel": "GOODTRADE СИГНАЛЫ", "channel_id": CH, "source": "telegram",
                                    "text": "old", "status": "done", "parsed": p, "note": "",
                                    "received_at": datetime.fromtimestamp(sm.clock.t - 60 * minutes_ago, timezone.utc).isoformat()})
    return sid


@pytest.mark.parametrize("sync", [False, True], ids=["immediate", "candle-sync"])
@pytest.mark.parametrize("caption,extra", [
    ("Третье перекрытие CAD/JPY OTC продажа M1", {}),
    ("Третье перекрытие", {"image_pair": {"asset": "CADJPY", "otc": True}, "image_direction": "put"}),
], ids=["caption", "screenshot-ocr"])
def test_overlap_takes_pair_and_direction_from_caption_not_previous_session_chain(osim, monkeypatch, caption, extra, sync):
    """21.12: «Третье перекрытие CAD/JPY OTC продажа M1» was traded as CADCHF call — the chain of the previous session's pair."""
    async def ai(text, memory=None):
        return dict(OVERLAP_AI) if "перекрытие" in text else {"is_signal": False}

    monkeypatch.setattr(engine, "parse_signal", ai)

    async def go():
        await gt.seed(osim, parse_mode="auto", ch_over={"candle_sync": sync})
        await go_to(osim, "10:46:05")
        await old_trade(osim, "CADCHF", "call", 12)
        await post(osim, "CAD/JPY OTC")
        await go_to(osim, "10:47:20")
        shot = {**gt.IMG, "image_caption": caption, "image_excerpt": "CAD/JPY OTC; 10:47:02 UTC+3; ▼", **extra}
        r, _ = await post(osim, caption + "\nCAD/JPY OTC продажа M1", extra=shot, posted=osim.clock.t - 10)
        await go_to(osim, "10:49:00")
        return await doc(osim, r["id"])

    d = asyncio.run(go())
    if not sync:
        assert bets(osim) == [("10:47", "CADJPY_otc", "put")], d
        assert d["parsed"]["po_asset"] == "CADJPY_otc" and d["parsed"]["direction"] == "put" and not d["parsed"].get("overlap")
        assert "CADJPY" in d["stated_note"]
    else:
        # candle-synced session: the screenshot of a running entry is a confirmation (no mid-candle bet), still read as CADJPY put
        assert bets(osim) == [] and d["trader_entry"]["asset"] == "CADJPY" and d["trader_entry"]["direction"] == "put", d


def test_overlap_chain_of_the_same_pair_keeps_its_step_but_caption_direction_wins(osim, monkeypatch):
    async def ai(text, memory=None):
        return dict(OVERLAP_AI) if "перекрытие" in text else {"is_signal": False}

    monkeypatch.setattr(engine, "parse_signal", ai)

    async def go():
        # chain logic of the immediate (not candle-synced) path; a candle-synced session never bets on a running entry's screenshot
        await gt.seed(osim, parse_mode="auto", ch_over={"candle_sync": False})
        await go_to(osim, "10:46:05")
        await post(osim, "CAD/JPY OTC")
        await old_trade(osim, "CADCHF", "call", 1)
        cj = await old_trade(osim, "CADJPY", "call", 2, overlap_depth=1)
        await go_to(osim, "10:47:20")
        r, _ = await post(osim, "Второе перекрытие CAD/JPY OTC продажа M1\nCAD/JPY OTC продажа M1",
                          extra={**gt.IMG, "image_caption": "Второе перекрытие CAD/JPY OTC продажа M1", "image_pair": {"asset": "CADJPY", "otc": True},
                                 "image_direction": "put", "image_excerpt": "CAD/JPY OTC; 10:47:02 UTC+3"}, posted=osim.clock.t - 10)
        await go_to(osim, "10:49:00")
        return cj, await doc(osim, r["id"])

    cj, d = asyncio.run(go())
    # chained to our CADJPY trade (not the newer CADCHF one), the caption's put beats the chain's call
    # (the fake source signal has no trades, so execute() places nothing: «нет исходной ставки для перекрытия»)
    assert d["parsed"]["po_asset"] == "CADJPY_otc" and d["parsed"]["direction"] == "put", d
    assert d["parsed"]["overlap"]["prev_signal_id"] == cj and d["parsed"]["overlap"]["depth"] == 2
    assert not [b for b in bets(osim) if b[1] != "CADJPY_otc" or b[2] != "put"]


@pytest.mark.parametrize("mode", ["auto", "session"])
def test_screenshot_entry_at_0936_arriving_0936_28_is_not_moved_to_the_next_candle(osim, monkeypatch, mode):
    """21.12: «С первого раза … вход 09:36» delivered at 09:36:28 must not become a 09:37 bet."""
    async def ahead_open(uid, chat_id, text, tz=None):
        return {"type": "open", "direction": "put", "time": "09:36", "overlap": False, "expiry": 60, "plan_win": None, "plan_loss": None, "ai": True}

    monkeypatch.setattr(ahead, "read", ahead_open)
    gt.at(osim, datetime(2026, 12, 21, 9, 30, 0, tzinfo=gt.MSK))

    async def go():
        await gt.seed(osim, parse_mode=mode, ch_over={"candle_sync": True})
        await go_to(osim, "09:30:05")
        await post(osim, "AUD/USD OTC")
        await go_to(osim, "09:35:20")
        await post(osim, "В 09:35 открыли покупку")  # the session's first entry (repeated virtually): 09:36 is a later one
        await go_to(osim, "09:36:28")
        shot = {**gt.IMG, "image_pair": {"asset": "AUDUSD", "otc": True}, "image_direction": "put", "image_entry_time": "09:36",
                "image_caption": "С первого раза", "image_ai_seconds": 12.0, "image_excerpt": "AUD/USD OTC; вход 09:36; ▼ 5,000 ₽"}
        r, _ = await post(osim, "С первого раза\nAUD/USD OTC продажа M1 вход 09:36", extra=shot, posted=osim.clock.t - 14)
        await go_to(osim, "09:39:00")
        return await doc(osim, r["id"])

    d = asyncio.run(go())
    assert [b for b in bets(osim) if b[0] == "09:37"] == [], (bets(osim), d)
    assert bets(osim) == [] and d["status"] == "ignored" and "не переносим" in d["note"], d
