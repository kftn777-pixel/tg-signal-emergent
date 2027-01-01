"""Session chart + entry comparison table (session_chart.py): PO M1 candles with our and the trader's entries/exits, the table
aligned by (pair, minute), Telegram delivery, journal endpoints, settings, backfill, and replays of real sessions
(01.01 BHD/CNY from production data; 20.12, 21.12, 24.12, 28.12 through the offline engine replays)."""
import asyncio
import io
import json
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from mongomock_motor import AsyncMongoMockClient

import test_goodtrade_session_chain  # noqa: F401  (env + stubs before engine)
from test_goodtrade_session_chain import MSK, sim  # noqa: F401,E402
import db as dbmod  # noqa: E402
import prices  # noqa: E402
import recon  # noqa: E402
import session_chart as sc  # noqa: E402

FIX = json.loads((Path(__file__).parent / "fixtures" / "session_chart_0101.json").read_text())
T0 = datetime(2026, 12, 30, 10, 0, tzinfo=MSK).timestamp()   # 10:00 МСК


def run(coro):
    return asyncio.run(coro)


def png_size(data: bytes) -> tuple:
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    return im.size


class FakeTG:
    def __init__(self, fail=0):
        self.authorized = True
        self.sent, self.fail = [], fail
        self.client = self

    async def send_file(self, to, f, caption=None, force_document=False):
        if self.fail:
            self.fail -= 1
            raise ConnectionError("flood")
        self.sent.append({"to": to, "bytes": f.getvalue(), "name": f.name, "caption": caption})


@pytest.fixture
def mdb(monkeypatch):
    d = AsyncMongoMockClient()["session_chart"]
    monkeypatch.setattr(dbmod, "db", d)
    import real_shadow
    monkeypatch.setattr(real_shadow, "db", d)
    monkeypatch.setattr(prices, "po_all", lambda uid: [])

    async def no_feed(uid, force=False):
        return None
    monkeypatch.setattr(recon, "real_feed", no_feed)
    tg = {"x": None}
    monkeypatch.setitem(sys.modules, "hub", types.SimpleNamespace(tg_for=lambda uid: tg["x"], po_for=lambda uid: None))
    texts = []

    async def send_tg(uid, text, translate=True):
        texts.append(text)
    import engine
    monkeypatch.setattr(engine, "send_tg", send_tg)
    events = []

    async def event(uid, source, level, message, detail=""):
        events.append((uid, level, message, detail))
    import elog
    monkeypatch.setattr(elog, "event", event)
    d.tg, d.texts, d.events = tg, texts, events
    return d


def candles(t0, n, start=1.1, moves=None):
    out, p = [], start
    for i in range(n):
        mv = (moves or {}).get(i, 1 if i % 3 else -1)
        c = round(p + 0.0004 * mv, 5)
        out.append({"t": int(t0 + 60 * i), "o": p, "c": c, "h": max(p, c) + 0.0001, "l": min(p, c) - 0.0001})
        p = c
    return out


def tleg(minute_i, direction, depth=0, reported="win", shot_open=None, series="s0"):
    ts = T0 + 60 * minute_i
    return {"pair": "EURUSD", "po_asset": "EURUSD_otc", "minute": int(ts), "ts": ts, "exit_ts": ts + 60, "time_src": "минута входа",
            "direction": direction, "depth": depth, "source": "текст", "series": series, "series_outcome": reported,
            "reported": reported, "how": "«С первого раза»", "shot_open": shot_open, "shot_close": None}


def otrade(minute_i, direction, op, cp, acc="virtual", result=None, **kw):
    t = {"id": f"t{minute_i}{acc}", "kind": "pocket" if acc in ("demo", "real") else "virtual", "strategy": "fixed" if acc == "virtual" else "real_shadow",
         "shadow": acc == "real_virtual", "po_trade_id": "po1" if acc in ("demo", "real") else None, "account": acc if acc in ("demo", "real") else None,
         "asset": "EURUSD_otc", "direction": direction, "opened_at": datetime.fromtimestamp(T0 + 60 * minute_i - 0.6, timezone.utc).isoformat(),
         "expiry": 60, "open_price": op, "close_price": cp, "open_price_source": "pocket-real", "close_price_source": "pocket-real",
         "result": result or sc.outcome(direction, op, cp), "profit": 0.9 if (result or sc.outcome(direction, op, cp)) == "win" else -1.0,
         "amount": 1.0, "payout": 90, "mg_step": 0, "status": "closed", **kw}
    return sc.our_leg(t, acc, None)


# ── pure parts: prices, sources, alignment, chart coordinates ─────────────────────────────────────────────────────

def test_parse_shot_reads_open_time_and_prices():
    got = sc.parse_shot("EUR/USD OTC; Время открытия 15:02:59.934; Цена открытия 1,08421; Цена закрытия 1.08437; Сумма 5,000 ₽")
    assert got == {"open_hms": (15, 2, 59, 934), "open_price": 1.08421, "close_price": 1.08437}
    # the chart clock of a screenshot and money amounts are not entry data
    assert sc.parse_shot("BHD/CNY OTC; 16:01:01 UTC+3; Сумма 5,000 ₽; Выплата 9,600 ₽") == {}


def test_price_at_entry_and_exit_from_candles():
    cm = sc.candle_map(candles(T0, 5))
    c = {x["t"]: x for x in candles(T0, 5)}
    assert sc.price_at(cm, T0 + 60, "entry") == c[T0 + 60]["o"]
    assert sc.price_at(cm, T0 + 60 + 59.9, "entry") == c[T0 + 60]["c"]       # 10:01:59.9 ≈ the 10:02 open
    assert sc.price_at(cm, T0 + 120, "exit") == c[T0 + 60]["c"]
    assert sc.price_at(cm, T0 + 179.9, "exit") == c[T0 + 120]["c"]
    assert sc.price_at({}, T0, "entry") is None


def test_trader_price_sources_screenshot_history_and_no_data():
    cm = sc.candle_map(candles(T0, 5))
    a = sc.trader_price(tleg(1, "call", shot_open=1.2345), cm, "PO REAL")
    assert a["open"] == 1.2345 and a["open_src"] == "по скрину" and a["close_src"] == "по истории PO REAL"
    b = sc.trader_price(tleg(1, "call"), cm, "PO DEMO")
    assert b["open_src"] == "по истории PO DEMO" and b["open"] == cm[int(T0) + 60]["o"]
    c = sc.trader_price(tleg(1, "call"), {}, None)
    assert c == {"open": None, "open_src": "нет данных", "close": None, "close_src": "нет данных"}


def test_rows_align_by_pair_and_minute_and_flag_missed_and_extra():
    cm = sc.candle_map(candles(T0, 8))
    trader = [tleg(1, "call"), tleg(2, "put", depth=1, series="s1"), tleg(4, "call", series="s2")]
    for lg in trader:
        lg.update(sc.trader_price(lg, cm, "PO REAL"))
    ours = [otrade(1, "call", 1.1, 1.1004), otrade(1, "call", 1.1, 1.1004, acc="demo"), otrade(2, "call", 1.1004, 1.1008), otrade(3, "put", 1.1, 1.09)]
    rows = sc.build_rows(trader, ours, {("EURUSD", int(T0 + 240)): "Сессия: план без текущей сделки"})
    st = [(datetime.fromtimestamp(r["minute"], MSK).strftime("%H:%M"), r["status"]) for r in rows]
    assert st == [("10:01", "совпал"), ("10:02", "против трейдера"), ("10:03", "лишний вход"), ("10:04", "пропуск")]
    r1 = rows[0]
    assert r1["our_account"] == "demo" and set(r1["results"]) == {"virtual", "demo"}    # PO deal first, the virtual result beside it
    assert r1["offset_s"] == -0.6 and r1["diff_points"] == sc.points(1.1, r1["trader_open"])
    assert rows[3]["note"] == "Сессия: план без текущей сделки" and rows[2]["note"].startswith("у трейдера нет входа")
    assert rows[0]["trader_open_src"] == "по истории PO REAL"


def test_virtual_result_follows_its_own_prices_and_broker_result_is_kept_apart():
    o = otrade(1, "call", 1.1, 1.2, result="loss", broker_result="loss")
    assert o["result"] == "win" and o["recomputed"] and o["broker_result"] == "loss" and o["profit"] > 0
    p = otrade(1, "call", 1.1, 1.2, acc="demo", result="loss")
    assert p["result"] == "loss" and not p["recomputed"]     # a PO deal is the broker's own result


def chart_case():
    cs = candles(T0 - 300, 14)
    cm = sc.candle_map(cs)
    trader = [tleg(1, "call"), tleg(2, "put", depth=1)]
    for lg in trader:
        lg.update(sc.trader_price(lg, cm, "PO REAL"))
        lg["price_result"] = sc.outcome(lg["direction"], lg["open"], lg["close"])
    ours = [otrade(1, "call", 1.1, 1.1004), otrade(2, "put", 1.1004, 1.1, acc="demo")]
    return sc.chart_model("EURUSD", "EURUSD_otc", trader, ours, cs, "PO REAL", "GOODTRADE · EUR/USD OTC", "kpi"), trader, ours


def test_chart_model_places_our_and_trader_markers_in_chart_coordinates():
    m, trader, ours = chart_case()
    assert m["t0"] == int((T0 + 60 - 0.6 - sc.PRE_S) // 60 * 60) and m["candle_source"] == "PO REAL" and not m["no_candles"]
    by = {(x["who"], x["account"], x["kind"], round(x["ts"])): x for x in m["markers"]}
    te = by[("trader", "trader", "entry", round(T0 + 60))]
    assert te["x"] == round((T0 + 60 - m["t0"]) / 60, 4) and te["y"] == trader[0]["open"] and te["direction"] == "call"
    assert "[PO REAL]" in te["label"]
    tx = by[("trader", "trader", "exit", round(T0 + 120))]
    assert tx["y"] == trader[0]["close"] and tx["result"] == "win"
    oe = by[("our", "virtual", "entry", round(T0 + 60 - 0.6))]
    assert oe["x"] == round((T0 + 60 - 0.6 - m["t0"]) / 60 + sc.X_OFF["virtual"], 4) and oe["y"] == 1.1
    ox = by[("our", "demo", "exit", round(T0 + 120 - 0.6 + 60))]
    assert ox["y"] == 1.1 and ox["result"] == "win"
    assert len(m["lines"]) == 4 and {ln["account"] for ln in m["lines"]} == {"virtual", "demo", "trader"}
    # candles sit on integer minutes of the window
    assert all(c["x"] == (c["t"] - m["t0"]) / 60 for c in m["candles"])


def test_chart_renders_png_with_markers_and_fallback_without_candles():
    m, trader, ours = chart_case()
    png = sc.render_chart(m)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and png_size(png) == (1600, 900) and len(png) > 20000
    empty = sc.chart_model("EURUSD", "EURUSD_otc", [tleg(1, "call") | {"open": None, "close": None, "open_src": "нет данных", "close_src": "нет данных"}],
                           [], [], None, "t", "k")
    assert empty["no_candles"] and empty["candle_source"] is None
    assert [x["kind"] for x in empty["markers"]] == ["entry_time"]
    assert png_size(sc.render_chart(empty)) == (1600, 900)


def test_table_image_and_text_fallback():
    m, trader, ours = chart_case()
    rows = sc.build_rows(trader, ours)
    sm = sc.summarize(rows, trader, ours)
    png = sc.render_table("GOODTRADE · 30.12", rows, sm)
    w, h = png_size(png)
    assert w <= sc.MAX_PX + 30 and h > 150
    txt = sc.text_table("t", rows, sm)
    assert "#1 10:01 EUR/USD OTC" in txt and "(PO REAL)" in txt and "отчёт W, по ценам" in txt and len(txt) < 3900


def test_compress_keeps_small_png_and_jpeg_for_huge():
    from PIL import Image
    small, mime = sc._compress(sc.render_chart(chart_case()[0]))
    assert mime == "image/png"
    noise = Image.frombytes("RGB", (1800, 1200), __import__("os").urandom(1800 * 1200 * 3))
    buf = io.BytesIO()
    noise.save(buf, format="PNG")
    data, mime = sc._compress(buf.getvalue())
    assert mime == "image/jpeg" and max(png_size(data)) <= sc.MAX_PX


# ── candles: Pocket Option only ─────────────────────────────────────────────────────────────────────────────────

class Conn:
    def __init__(self, account, rows):
        self.account, self.rows, self.calls = account, rows, []
        self.client = self

    async def get_candles_advanced(self, sym, period, offset, end):
        self.calls.append(sym)
        return [{"time": r["t"], "open": r["o"], "close": r["c"], "high": r["h"], "low": r["l"]} for r in self.rows if end - offset <= r["t"] <= end]


def no_yahoo(monkeypatch):
    def boom(*a, **kw):
        raise AssertionError("Yahoo/market feed must not be used")
    monkeypatch.setattr(prices, "market_price", boom)
    monkeypatch.setattr(prices, "yahoo_symbol", boom)


def test_candles_real_first_then_demo_then_stored_never_yahoo(mdb, monkeypatch):
    no_yahoo(monkeypatch)
    cs = candles(T0, 10)
    real, demo = Conn("real", cs), Conn("demo", cs)
    monkeypatch.setattr(prices, "po_all", lambda uid: [demo, real])
    rows, src = run(sc.fetch_candles("u", "EURUSD_otc", int(T0), int(T0 + 540)))
    assert src == "PO REAL" and len(rows) == 10 and not demo.calls
    real.rows = []
    rows, src = run(sc.fetch_candles("u", "EURUSD_otc", int(T0), int(T0 + 540)))
    assert src == "PO DEMO" and rows[0]["h"] == cs[0]["h"]
    demo.rows = []

    async def seed():
        for c in cs:
            await mdb.po_candles.insert_one({"asset": "EURUSD_otc", "ts": c["t"], "o": c["o"], "c": c["c"]})
    run(seed())
    rows, src = run(sc.fetch_candles("u", "EURUSD_otc", int(T0), int(T0 + 540)))
    assert src == sc.STORED and len(rows) == 10 and rows[0]["h"] == max(cs[0]["o"], cs[0]["c"])
    monkeypatch.setattr(prices, "po_all", lambda uid: [])
    rows, src = run(sc.fetch_candles("u", "GBPJPY_otc", int(T0), int(T0 + 540)))
    assert rows == [] and src is None


def test_module_has_no_other_price_feed():
    import ast
    tree = ast.parse(Path(sc.__file__).read_text())
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not [n for n in names if "yahoo" in n.lower() or n in ("market_price", "get_price", "yfinance")]


# ── production session 01.01.2027 (GOODTRADE, BHD/CNY OTC 16:00–16:12 МСК) ─────────────────────────────────────

async def seed_0101(d, uid=None, candles_on=True):
    uid = uid or FIX["session_log"]["user_id"]
    await d.settings.insert_one({"_id": uid, **dbmod.DEFAULT_SETTINGS, "strategy": "percent_martingale"})
    await d.session_log.insert_one({**FIX["session_log"], "user_id": uid})
    await d.signals.insert_many([{**x, "user_id": uid} for x in FIX["signals"]])
    await d.trades.insert_many([{**x, "user_id": uid} for x in FIX["trades"]])
    if candles_on:
        rs = sorted([t for t in FIX["trades"] if t["strategy"] == "real_shadow"], key=lambda t: t["opened_at"])
        by = {int(datetime.fromisoformat(t["opened_at"]).timestamp() + 1.5) // 60 * 60: (t["open_price"], t["close_price"]) for t in rs}
        p = by[min(by)][0]
        for m in range(min(by) - 600, max(by) + 600, 60):
            o, c = by.get(m, (p, p))
            await d.po_candles.insert_one({"asset": "BHDCNY_otc", "ts": m, "o": o, "c": c})
            p = c
    return uid


def test_0101_bhdcny_session_report_from_production_data(mdb):
    uid = run(seed_0101(mdb))
    doc = run(sc.generate(uid, FIX["session_log"]["id"]))
    tj = doc["table_json"]
    rows = tj["rows"]
    assert len(doc["charts"]) == 1 and doc["charts"][0]["pair"] == "BHDCNY" and png_size(bytes(doc["charts"][0]["data"])) == (1600, 900)
    assert png_size(bytes(doc["table_png"]))[1] > 300
    mins = [datetime.fromtimestamp(r["minute"], MSK).strftime("%H:%M") for r in rows]
    assert mins == ["16:00", "16:01", "16:02", "16:03", "16:04", "16:05", "16:07", "16:08", "16:09", "16:10", "16:11", "16:12"]
    st = {m: r["status"] for m, r in zip(mins, rows)}
    assert st["16:00"] == "совпал" and st["16:02"] == "против трейдера" and st["16:05"] == "пропуск" and st["16:12"] == "пропуск"
    # 16:01:59.348 CALL 18.29448 → 18.29583: the REAL-сверка row of the 01.01 screenshot is a WIN by its prices
    r02 = rows[mins.index("16:02")]
    assert r02["our_open"] == 18.29448 and r02["our_close"] == 18.29583 and r02["results"]["real_virtual"]["result"] == "win"
    assert all(r["trader_open_src"] == "по истории " + sc.STORED for r in rows)
    sm = tj["summary"]
    assert sm["trader_claim"] == {"won": 6, "total": 7} and sm["trader_legs"] == 12 and sm["trader_prices"]["по скрину"] == 0
    assert set(sm["accounts"]) == {"virtual", "real_virtual"}
    assert tj["charts"][0]["candle_source"] == sc.STORED and tj["charts"][0]["markers"] > 20
    assert "нет свечей" not in doc["text"]


def test_0101_without_any_po_candles_still_builds_the_table(mdb):
    uid = run(seed_0101(mdb, candles_on=False))

    async def no_hist(uid, po_asset, ts):
        return None, None
    import real_shadow
    real_shadow_hist = real_shadow.history_entry
    real_shadow.history_entry = no_hist
    try:
        doc = run(sc.generate(uid, FIX["session_log"]["id"]))
    finally:
        real_shadow.history_entry = real_shadow_hist
    tj = doc["table_json"]
    assert tj["charts"][0]["no_candles"] and tj["charts"][0]["candle_source"] is None
    miss = [r for r in tj["rows"] if r["status"] == "пропуск"]
    assert miss and all(r["trader_open"] is None and r["trader_open_src"] == "нет данных" for r in miss)
    assert tj["summary"]["trader_prices"]["нет данных"] == 12
    assert png_size(bytes(doc["charts"][0]["data"])) == (1600, 900)


# ── Telegram delivery and the session close ─────────────────────────────────────────────────────────────────────

def test_deliver_sends_chart_table_and_kpi_text(mdb):
    uid = run(seed_0101(mdb))
    mdb.tg["x"] = FakeTG(fail=1)
    doc = run(sc.generate(uid, FIX["session_log"]["id"], send=True))
    sent = mdb.tg["x"].sent
    assert [x["to"] for x in sent] == ["me", "me"] and sent[0]["caption"].startswith("📈 ") and sent[1]["caption"].startswith("🧾 Таблица")
    assert sent[0]["bytes"] == bytes(doc["charts"][0]["data"]) and png_size(sent[1]["bytes"])[0] <= sc.MAX_PX + 30
    assert mdb.texts and "Совпало входов" in mdb.texts[-1]
    stored = run(mdb.session_charts.find_one({"user_id": uid}))
    assert stored["sent"]["photos"] == 2 and not stored["sent"]["errors"] and not mdb.events   # first failure retried once


def test_telegram_failure_is_logged_and_falls_back_to_text(mdb):
    uid = run(seed_0101(mdb))
    mdb.tg["x"] = FakeTG(fail=99)
    doc = run(sc.generate(uid, FIX["session_log"]["id"], send=True))
    assert doc["sent"]["photos"] == 0 and len(doc["sent"]["errors"]) == 2
    assert mdb.events and mdb.events[0][1] == "warn"
    assert mdb.texts and mdb.texts[-1].startswith("📈 ")          # compact text table instead of the images


def test_after_session_once_respects_settings_and_never_raises(mdb, monkeypatch):
    uid = run(seed_0101(mdb))
    sid = FIX["session_log"]["id"]
    mdb.tg["x"] = FakeTG()
    run(sc.after_session(uid, sid))
    run(sc.after_session(uid, sid))
    assert len(mdb.tg["x"].sent) == 2 and run(mdb.session_charts.count_documents({})) == 1
    run(mdb.settings.update_one({"_id": uid}, {"$set": {"session_chart_tg": False}}))
    run(mdb.session_charts.delete_many({}))
    run(sc.after_session(uid, sid))
    assert len(mdb.tg["x"].sent) == 2 and run(mdb.session_charts.count_documents({})) == 1    # journal yes, Telegram no
    run(mdb.settings.update_one({"_id": uid}, {"$set": {"session_chart_on": False}}))
    run(mdb.session_charts.delete_many({}))
    run(sc.after_session(uid, sid))
    assert run(mdb.session_charts.count_documents({})) == 0

    async def boom(*a, **kw):
        raise RuntimeError("PO down")
    run(mdb.settings.update_one({"_id": uid}, {"$set": {"session_chart_on": True}}))
    monkeypatch.setattr(sc, "generate", boom)
    run(sc.after_session(uid, sid))                                  # no exception
    assert any("не построен" in e[2] for e in mdb.events)


def test_session_close_report_still_goes_out_when_the_chart_fails(mdb, monkeypatch):
    import engine
    import sessrep
    monkeypatch.setattr(sessrep, "db", mdb)
    sent = []

    async def plan_report(uid, log_id, tz="Europe/Moscow"):
        return ["📊 Сессия", "🧾 Итог"]

    async def send_tg(uid, text, translate=True):
        sent.append(text)
    spawned = []
    monkeypatch.setattr(sessrep, "plan_report", plan_report)
    monkeypatch.setattr(engine, "send_tg", send_tg)

    def spawn(uid, sid, kind="session"):
        spawned.append((uid, sid, kind))
        raise RuntimeError("no loop")
    monkeypatch.setattr(sc, "spawn_after", spawn)
    run(sessrep.plan_report_later("u1", "log1", delay=0))
    assert sent == ["📊 Сессия", "🧾 Итог"] and spawned == [("u1", "log1", "session")]


def test_twin_report_later_spawns_the_chart_even_without_text_report(mdb, monkeypatch):
    import twin_alex
    monkeypatch.setattr(twin_alex, "db", mdb)

    async def settings(uid):
        return {**dbmod.DEFAULT_SETTINGS, "session_report": False}
    monkeypatch.setattr(twin_alex, "get_settings", settings)
    spawned = []
    monkeypatch.setattr(sc, "spawn_after", lambda uid, sid, kind="session": spawned.append((uid, sid, kind)))
    run(twin_alex.report_later("u1", "tw1", delay=0))
    assert spawned == [("u1", "tw1", "twin")]


# ── API: journal endpoints (user-scoped), rebuild, backfill, settings ───────────────────────────────────────────

@pytest.fixture
def client(mdb):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from auth import get_current_user
    app = FastAPI()
    app.include_router(sc.router)
    who = {"uid": "alice"}
    app.dependency_overrides[get_current_user] = lambda: {"user_id": who["uid"]}
    with TestClient(app) as c:
        c.who = who
        yield c


def test_settings_round_trip_including_false(client):
    assert client.get("/api/session-chart/settings").json() == {"session_chart_on": True, "session_chart_tg": True}
    assert client.put("/api/session-chart/settings", json={"session_chart_tg": False}).json() == {"session_chart_on": True, "session_chart_tg": False}
    assert client.get("/api/session-chart/settings").json()["session_chart_tg"] is False
    client.who["uid"] = "bob"
    assert client.get("/api/session-chart/settings").json()["session_chart_tg"] is True       # per user
    client.who["uid"] = "alice"
    client.put("/api/session-chart/settings", json={"session_chart_on": False, "session_chart_tg": True})
    assert client.get("/api/session-chart/settings").json() == {"session_chart_on": False, "session_chart_tg": True}


def test_journal_endpoints_are_user_scoped_and_rebuild_is_idempotent(client, mdb):
    sid = FIX["session_log"]["id"]
    asyncio.run(seed_0101(mdb, uid="alice"))
    assert client.get(f"/api/sessions/{sid}/chart.png").status_code == 404
    r = client.post(f"/api/sessions/{sid}/chart", json={})
    assert r.status_code == 200 and r.json()["charts"][0]["pair"] == "BHDCNY"
    assert client.post(f"/api/sessions/{sid}/chart").status_code == 200
    assert asyncio.run(mdb.session_charts.count_documents({})) == 1
    img = client.get(f"/api/sessions/{sid}/chart.png")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png" and png_size(img.content) == (1600, 900)
    assert client.get(f"/api/sessions/{sid}/chart.png?n=3").status_code == 404
    assert client.get(f"/api/sessions/{sid}/table.png").headers["content-type"] == "image/png"
    tj = client.get(f"/api/sessions/{sid}/table.json").json()
    assert len(tj["rows"]) == 12 and tj["meta"]["charts"][0]["pair"] == "BHDCNY"
    assert client.get("/api/session-chart/reports").json()["reports"][0]["id"] == sid
    client.who["uid"] = "mallory"
    for path in ("chart.png", "table.png", "table.json"):
        assert client.get(f"/api/sessions/{sid}/{path}").status_code == 404
    assert client.post(f"/api/sessions/{sid}/chart").status_code == 404
    assert client.get("/api/session-chart/reports").json()["reports"] == []


def test_backfill_builds_only_the_last_five_finished_sessions(client, mdb):
    async def seed():
        await mdb.settings.insert_one({"_id": "alice", **dbmod.DEFAULT_SETTINGS})
        for i in range(7):
            start = datetime(2026, 12, 20 + i, 9, 30, tzinfo=MSK).astimezone(timezone.utc)
            lid = f"log{i}"
            await mdb.session_log.insert_one({"id": lid, "user_id": "alice", "asset": "EURUSD", "otc": True, "title": "GOODTRADE",
                                              "channel_id": 1, "started_at": start.isoformat(), "ended_at": (start + timedelta(minutes=5)).isoformat(),
                                              "end_reason": "трейдер завершил сессию"})
            await mdb.signals.insert_one({"id": f"s{i}", "user_id": "alice", "session_id": lid, "received_at": (start + timedelta(seconds=70)).isoformat(),
                                          "text": "В 09:31 открыли покупку", "trader_entry": {"asset": "EURUSD", "otc": True, "direction": "call",
                                                                                               "minute": "09:31", "overlap": 0, "source": "текст"}})
    asyncio.run(seed())
    r = client.post("/api/session-chart/backfill", json={}).json()["sessions"]
    assert [x["id"] for x in r] == ["log6", "log5", "log4", "log3", "log2"] and all(x["status"] == "построен" for x in r)
    again = client.post("/api/session-chart/backfill", json={"n": 2}).json()["sessions"]
    assert [x["status"] for x in again] == ["уже есть", "уже есть"]
    assert client.post("/api/session-chart/backfill", json={"n": 50}).status_code == 422
    assert asyncio.run(mdb.session_charts.count_documents({})) == 5
    tj = client.get("/api/sessions/log6/table.json").json()
    assert tj["rows"][0]["status"] == "пропуск" and tj["rows"][0]["trader_open_src"] == "нет данных"


# ── twin ALEXGOODTRADE: its own entries vs the real trader's entries of the same pair and window ───────────────

def test_twin_session_compared_with_the_trader_of_the_same_pair(mdb, monkeypatch):
    import twin_alex
    monkeypatch.setattr(twin_alex, "db", mdb)
    cs = candles(T0 - 600, 30)

    async def seed():
        await mdb.settings.insert_one({"_id": "u", **dbmod.DEFAULT_SETTINGS})
        for c in cs:
            await mdb.po_candles.insert_one({"asset": "EURUSD_otc", "ts": c["t"], "o": c["o"], "c": c["c"]})
        for i, d in enumerate(("call", "put")):
            close_at = T0 + 60 * (i + 1)
            sid = f"tw-sig{i}"
            await mdb.signals.insert_one({"id": sid, "user_id": "u", "channel_id": twin_alex.TWIN_ID, "received_at": datetime.fromtimestamp(close_at - 5, timezone.utc).isoformat(),
                                          "text": "[двойник]", "parsed": {"po_asset": "EURUSD_otc", "direction": d, "close_at": close_at},
                                          "twin": {"session_id": "TW1", "series_id": "x", "depth": 0}, "status": "done"})
            await mdb.trades.insert_one({"id": f"tt{i}", "user_id": "u", "signal_id": sid, "kind": "virtual", "strategy": "fixed", "asset": "EURUSD_otc",
                                         "direction": d, "opened_at": datetime.fromtimestamp(close_at - 0.6, timezone.utc).isoformat(), "expiry": 60,
                                         "open_price": 1.1, "close_price": 1.1005, "result": "win" if d == "call" else "loss", "profit": 0.9,
                                         "amount": 1, "payout": 90, "status": "closed"})
        start = datetime.fromtimestamp(T0 - 120, timezone.utc)
        await mdb.session_log.insert_one({"id": "gt1", "user_id": "u", "asset": "EURUSD", "otc": True, "title": "GOODTRADE", "channel_id": 5,
                                          "started_at": start.isoformat(), "ended_at": (start + timedelta(minutes=8)).isoformat(), "end_reason": "трейдер завершил сессию"})
        await mdb.session_log.insert_one({"id": "gt2", "user_id": "u", "asset": "GBPJPY", "otc": True, "title": "GOODTRADE", "channel_id": 5,
                                          "started_at": start.isoformat(), "ended_at": (start + timedelta(minutes=8)).isoformat(), "end_reason": "новая пара"})
        for sess, asset, hm_ in (("gt1", "EURUSD", "10:01"), ("gt2", "GBPJPY", "10:02")):
            await mdb.signals.insert_one({"id": f"g{hm_}", "user_id": "u", "session_id": sess, "received_at": datetime.fromtimestamp(T0 + 70, timezone.utc).isoformat(),
                                          "text": f"В {hm_} открыли покупку", "trader_entry": {"asset": asset, "otc": True, "direction": "call", "minute": hm_,
                                                                                              "overlap": 0, "source": "текст"}})
    run(seed())
    doc = run(sc.generate("u", "TW1", "twin"))
    rows = doc["table_json"]["rows"]
    assert doc["kind"] == "twin" and doc["key"] == "twin:TW1" and [r["status"] for r in rows] == ["совпал", "лишний вход"]
    assert rows[0]["trader_open_src"] == "по истории " + sc.STORED and "1 входов в других парах" in doc["table_json"]["kpi"]
    assert png_size(bytes(doc["charts"][0]["data"])) == (1600, 900)


# ── replays of the recorded sessions 20.12, 21.12, 24.12, 28.12 through the offline engine ──────────────────────

def po_history(sim, monkeypatch):
    def rows(sym, period, offset, end):
        out = []
        for m in range(int(end - offset) // 60 * 60, int(end), 60):
            o, c = sim.market.price(m), sim.market.price(m + 59.999)
            out.append({"time": m, "open": o, "close": c, "high": max(o, c) + 0.0002, "low": min(o, c) - 0.0002})
        return out

    async def adv(sym, period, offset, end):
        return rows(sym, period, offset, end)
    monkeypatch.setattr(sim.po.client, "get_candles_advanced", adv, raising=False)


def report_of(sim, uid):
    async def go():
        logs = await sim.db.session_log.find({"user_id": uid}, {"_id": 0}).sort("started_at", -1).to_list(20)
        return await sc.generate(uid, logs[0]["id"])
    return asyncio.run(go())


def check_replay(doc, min_rows):
    assert doc and doc["charts"] and all(png_size(bytes(c["data"])) == (1600, 900) for c in doc["charts"])
    tj = doc["table_json"]
    assert len(tj["rows"]) >= min_rows and tj["charts"][0]["candle_source"] == "PO DEMO"
    assert all(r["trader_open_src"] in ("по истории PO DEMO", "по скрину", "нет данных") for r in tj["rows"] if r["trader_time"] is not None)
    assert png_size(bytes(doc["table_png"]))[1] > 150
    return tj


def test_replay_1220_session_chart(sim, monkeypatch):
    from test_goodtrade_session_chain import UID, replay_1220
    replay_1220(sim, monkeypatch)
    po_history(sim, monkeypatch)
    tj = check_replay(report_of(sim, UID), 3)
    assert any(r["status"] == "совпал" for r in tj["rows"])


def test_replay_1221_session_chart(sim, monkeypatch):
    from test_goodtrade_session_chain import UID
    from test_goodtrade_session_1221 import replay_1221
    replay_1221(sim, monkeypatch, [])
    po_history(sim, monkeypatch)
    doc = report_of(sim, UID)
    tj = check_replay(doc, 6)
    assert {c["pair"] for c in tj["charts"]} >= {"CADJPY"}
    assert tj["summary"]["trader_claim"] == {"won": 5, "total": 5}


def test_replay_1224_session_chart(sim, monkeypatch):
    from test_goodtrade_session_chain import UID
    from test_goodtrade_first_entry import run_session
    from test_goodtrade_start_card import MOVES_1224, SESSION_1224, no_history_ticks
    no_history_ticks(sim, monkeypatch)
    run_session(sim, monkeypatch, SESSION_1224, MOVES_1224, "2026-12-24", "08:07")
    po_history(sim, monkeypatch)
    tj = check_replay(report_of(sim, UID), 4)
    assert tj["summary"]["accounts"].get("demo", {}).get("trades", 0) >= 3


def test_replay_1228_session_chart(sim, monkeypatch):
    from test_goodtrade_session_chain import UID
    from test_goodtrade_first_entry import run_session
    from test_goodtrade_overlaps_1228 import MOVES_1228, SESSION_1228
    run_session(sim, monkeypatch, SESSION_1228, MOVES_1228, "2026-12-28", "14:09")
    po_history(sim, monkeypatch)
    tj = check_replay(report_of(sim, UID), 7)
    legs = [(datetime.fromtimestamp(r["minute"], MSK).strftime("%H:%M"), r["trader_direction"]) for r in tj["rows"] if r["trader_time"] is not None]
    assert legs[:7] == [("14:00", "call"), ("14:01", "call"), ("14:02", "call"), ("14:03", "put"), ("14:04", "put"), ("14:05", "call"), ("14:06", "call")]
