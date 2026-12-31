"""28.12 Goodtrade session (GBP/USD OTC, 14:00 МСК): the bot traded only the first entry, no overlaps.

Two production causes, both replayed here with the real texts:
1. every plan decision that HAD a price crashed: Motor returns a Future, `asyncio.create_task(db…update_one(…))` raised TypeError
   (syslog 26–28.12: «Task exception was never retrieved … a coroutine was expected, got <Future pending …>»), the branch was never
   released and the [план …] rows stayed «executing»;
2. the PO connection was half-dead (every bet «trade_with_id … after 60s», no ticks, cached balance): the decision had no price
   and the self-heal saw «баланс 43553.54» and never reconnected.
"""
import asyncio
import types
from datetime import datetime

from test_goodtrade_session_chain import CH_ID, MSK, UID, seed, sim  # noqa: F401  (sets env + stubs before engine)
from test_goodtrade_first_entry import START_1221, run_session, shot, virt  # noqa: F401
import elog  # noqa: E402
import engine  # noqa: E402
import po_client  # noqa: E402
import prices  # noqa: E402

CARD = ("Торговый сигнал\nВалютная пара\nGBP/USD OTC\nВремя\n14:00 мск\nНаправление\nпокупка\nЭкспирация\n1 минута\nПерекрытия\nдо 3х\n"
        "Перекрытие всегда открывается с открытием новой минутной свечи, только в случае отрицательного результата первоначальной сделки, "
        "сумма первоначальной сделки умножается на 2.5")
# real texts and receive times (UTC+3) of 28.12, messages 11623…11637
SESSION_1228 = [
    ('13:27:58', START_1221.replace("09:30", "14:00"), {}),
    ('13:54:12', 'GBP/USD OTC', shot('GBP/USD', 'Подпись: GBP/USD OTC. На графике: M1, 13:53:34. Кнопки: КУПИТЬ, ПРОДАТЬ.', 'GBP/USD OTC')),
    ('13:59:02', CARD, {"media_class": "RichMessage"}),
    ('14:00:20', 'Если сделка зайдёт, ещё раз купим в 14:01, если сделка не зайдёт, в 14:01 перекрытие покупка', {"reply_to_msg_id": 2}),
    ('14:01:21', '14:01 открыли перекрытие покупка, если сделка зайдёт, ещё раз купим в 14:02, если сделка не зайдёт, в 14:02 перекрытие покупка', {}),
    ('14:02:38', 'В 14:02 открыли покупку, если сделка зайдёт, в 14:03 откроем продажу, если сделка не зайдёт, в 14:03 перекрытие покупка', {}),
    ('14:03:45', 'В 14:03 открыли продажу, если сделка зайдёт, будем покупать, если сделка не зайдёт, в 14:04 перекрытие продажа', {}),
    ('14:04:21', '14:04 открыли перекрытие продажа, если сделка зайдёт, в 14:05 будем покупать, если сделка не зайдёт, в 14:05 перекрытие продажа', {}),
    ('14:05:46', 'В 14:05 открыли покупку, если сделка зайдёт, в 14:06 снова купим, если сделка не зайдёт, в 14:06 перекрытие покупка', {}),
    ('14:06:41', 'В 14:06 открыли покупку, если сделка зайдёт, в 14:07 купим ещё раз, если сделка не зайдёт, в 14:07 перекрытие покупка', {}),
]
# candles as the trader's next messages / screenshots tell: 14:00 buy lost, 14:01 overlap won («Первое перекрытие»), 14:02 won
# («С первого раза»), 14:03 sell lost, 14:04 overlap sell won («Первое перекрытие»), 14:05 buy won, 14:06 buy lost (14:07 overlap)
MOVES_1228 = {"14:00": -1, "14:01": 1, "14:02": 1, "14:03": 1, "14:04": -1, "14:05": 1, "14:06": -1, "14:07": 1}
TRADER_1228 = [("14:00", "call"), ("14:01", "call"), ("14:02", "call"), ("14:03", "put"), ("14:04", "put"), ("14:05", "call"),
               ("14:06", "call"), ("14:07", "call")]


class MotorLike:
    """Production driver behaviour: collection methods return asyncio Futures (Motor), not coroutines (mongomock_motor)."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return _Coll(getattr(self._inner, name))

    def __getitem__(self, name):
        return _Coll(self._inner[name])


class _Coll:
    FUT = {"update_one", "update_many", "insert_one", "find_one", "find_one_and_update", "replace_one", "delete_one", "delete_many",
           "count_documents"}

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        attr = getattr(self._inner, name)
        if name in self.FUT:
            return lambda *a, **kw: asyncio.ensure_future(attr(*a, **kw))
        return attr


def motor_db(sim, monkeypatch):
    import chart_trade, focus, journal, mirror_virtual, ocr_reconcile, sessrep, trade_reconcile, volatility  # noqa: E401
    import db as dbmod
    md = MotorLike(sim.db)
    for mod in (dbmod, engine, mirror_virtual, trade_reconcile, journal, volatility, focus, chart_trade, sessrep, ocr_reconcile):
        if hasattr(mod, "db"):
            monkeypatch.setattr(mod, "db", md)
    for name in ("gt_start", "tg_guard", "trader_match", "real_shadow"):
        mod = __import__(name)
        if hasattr(mod, "db"):
            monkeypatch.setattr(mod, "db", md)


def entries(sim):
    return [(datetime.fromtimestamp(b["at"] + 0.9, MSK).strftime("%H:%M"), b["direction"]) for b in sim.po.placed]


def plan_rows(r):
    return sorted((d for d in r.docs.values() if d["text"].startswith("[план")), key=lambda d: d["received_at"])


def test_1228_overlaps_are_traded_with_the_production_driver(sim, monkeypatch):
    errors = []
    loop_errors = lambda loop, ctx: errors.append(ctx.get("exception") or ctx.get("message"))  # noqa: E731
    orig_run = asyncio.run

    def run(coro):
        async def wrapped():
            asyncio.get_running_loop().set_exception_handler(loop_errors)
            return await coro
        return orig_run(wrapped())

    monkeypatch.setattr(asyncio, "run", run)
    motor_db(sim, monkeypatch)
    r = run_session(sim, monkeypatch, SESSION_1228, MOVES_1228, "2026-12-28", "14:09")
    assert not [e for e in errors if isinstance(e, TypeError)], errors
    assert entries(sim) == TRADER_1228, r.dump
    plans = plan_rows(r)
    assert plans and all(p["status"] != "executing" for p in plans), r.dump
    assert [p["decide"]["branch"] for p in plans[:7]] == ["loss", "win", "win", "loss", "win", "win", "loss"], r.dump
    assert all(p["decide"]["price_source"] == "pocket" and "не дал котировку" not in p["note"] for p in plans), r.dump
    over = [(datetime.fromtimestamp(b["at"] + 0.9, MSK).strftime("%H:%M"), round(b["amount"] / sim.po.placed[0]["amount"], 2))
            for b in sim.po.placed]
    assert over[1][1] == 2.5 and over[4][1] == 2.5 and over[2][1] == 1.0, over  # overlaps ×2.5, a new trade at the base stake


def test_1228_dead_po_stream_still_decides_by_the_backup_quote(sim, monkeypatch):
    """28.12: PO ticks never answered; the virtual account settled on yahoo, the branch now uses the same quote instead of skipping."""
    fc = sim.po.client

    async def dead_ticks(sym, n):
        await asyncio.sleep(30)
        return []

    async def quote(*a, **kw):
        return sim.market.price(sim.clock.t), "yahoo"

    async def no_order(*a, **kw):
        raise RuntimeError("PocketOptionError, Timeout error: trade_with_id in GBPUSD_otc 217.77 Call after 60s")

    monkeypatch.setattr(fc, "ticks", dead_ticks)
    for name in ("market_price", "get_price", "live_price"):
        monkeypatch.setattr(prices, name, quote)
    monkeypatch.setattr(sim.po, "place", no_order)
    # since 30.12 Yahoo may decide an OTC branch only with allow_non_po_quotes_for_otc switched on (default off)
    r = run_session(sim, monkeypatch, SESSION_1228, MOVES_1228, "2026-12-28", "14:09", settings={"allow_non_po_quotes_for_otc": True})
    v = [(datetime.fromisoformat(t["opened_at"]).astimezone(MSK).strftime("%H:%M"), t["direction"]) for t in virt(r)]
    minutes = [(datetime.fromtimestamp(datetime.fromisoformat(t["opened_at"]).timestamp() + 0.9, MSK).strftime("%H:%M"), t["direction"])
               for t in virt(r)]
    assert minutes == TRADER_1228, (v, r.dump)
    plans = plan_rows(r)
    assert not [p for p in plans if "Нет цены в момент решения" in (p.get("note") or "")], r.dump
    assert all(p["decide"]["price_source"] == "yahoo" for p in plans[:7]), r.dump
    assert all("Pocket Option: ошибка ставки" in (p.get("note") or "") for p in plans[:7] if p["status"] != "skipped"), r.dump


def test_no_backup_quote_either_is_still_skipped_and_names_the_dead_connection(sim, monkeypatch):
    async def dead_ticks(sym, n):
        await asyncio.sleep(30)
        return []

    async def slow(*a, **kw):
        await asyncio.sleep(30)
        return None, None

    monkeypatch.setattr(sim.po.client, "ticks", dead_ticks)
    monkeypatch.setattr(prices, "market_price", slow)
    sim.po.responsive = lambda: False
    r = run_session(sim, monkeypatch, SESSION_1228[:5], MOVES_1228, "2026-12-28", "14:02")
    plans = plan_rows(r)
    assert plans and plans[0]["status"] == "skipped", r.dump
    assert "Нет цены в момент решения" in plans[0]["note"] and "подключён, но не отвечает" in plans[0]["note"], plans[0]["note"]


# ── half-dead Pocket Option connection: detected, reported, healed ───────────────────────────────────────────────────────────

class Client:
    def __init__(self, silent=1.0, fail=None):
        self.silent, self.fail = silent, fail

    def seconds_since_last_frame(self):
        return self.silent

    async def balance(self):
        return 43553.54

    async def buy(self, asset, amount, expiry):
        if self.fail:
            raise self.fail
        return "t-1", {"openPrice": 1.2771}

    sell = buy


def manager(client):
    m = po_client.PocketManager()
    m.client, m.account = client, "demo"
    return m


def test_order_timeout_marks_the_connection_stalled_until_a_good_order():
    c = Client(fail=RuntimeError("PocketOptionError, Timeout error: trade_with_id in GBPUSD_otc 217.77 Call after 60s"))
    m = manager(c)
    assert m.responsive()
    try:
        asyncio.run(m.place("GBPUSD_otc", "call", 217.77, 60))
    except RuntimeError:
        pass
    assert not m.responsive() and "trade_with_id" in m.stall_note()
    c.fail = None
    assert asyncio.run(m.place("GBPUSD_otc", "call", 217.77, 60)) == "t-1"
    assert m.responsive() and m.stall_note() is None


def test_other_order_errors_do_not_mark_a_stall():
    m = manager(Client(fail=RuntimeError("Amount is too small")))
    try:
        asyncio.run(m.place("GBPUSD_otc", "call", 0.1, 60))
    except RuntimeError:
        pass
    assert m.responsive()


def test_silent_socket_is_not_responsive():
    assert not manager(Client(silent=600)).responsive()
    assert manager(Client(silent=None)).responsive()  # nothing known yet: not a stall
    assert manager(Client(silent=5)).responsive()


def test_self_heal_check_sees_a_stalled_connection_behind_the_cached_balance(monkeypatch):
    m = manager(Client(silent=600))
    monkeypatch.setitem(__import__("sys").modules, "hub", types.SimpleNamespace(po_for=lambda uid: m, tg_for=lambda uid: None))
    chk = asyncio.run(elog._po_check("u", {}))
    assert chk["ok"] is False and chk["fix"] == "po_reconnect" and "нет данных 600 с" in chk["detail"], chk
    m.client.silent = 3
    chk = asyncio.run(elog._po_check("u", {}))
    assert chk["ok"] is True and chk["detail"] == "demo · баланс 43553.54"


def test_get_price_skips_a_dead_po_and_uses_the_market(monkeypatch):
    calls = []

    class PO:
        connected = True

        def responsive(self):
            return False

        async def last_price(self, a):
            calls.append(a)
            await asyncio.sleep(10)

    async def market(asset):
        return 1.2771, "yahoo"

    monkeypatch.setattr(prices, "market_price", market)
    assert asyncio.run(prices.get_price(PO(), "GBPUSD_otc", "GBPUSD")) == (1.2771, "yahoo") and not calls


# ── «уже исполнено по плану» only when our trade is really there ─────────────────────────────────────────────────────────────

SHOT_1402 = ('14:02:26', 'Первое перекрытие\nПервое перекрытие\nGBP/USD OTC покупка M1 вход 14:02',
             shot('GBP/USD', 'GBP/USD OTC; 14:02:02 UTC+3; ▲ 5,000 ₽; Время 00:01:00; Сумма 5,000', 'Первое перекрытие', 'call', image_entry_time='14:02'))


def _no_price(sim, monkeypatch):
    async def dead_ticks(sym, n):
        await asyncio.sleep(30)
        return []

    async def slow(*a, **kw):
        await asyncio.sleep(30)
        return None, None
    monkeypatch.setattr(sim.po.client, "ticks", dead_ticks)
    monkeypatch.setattr(prices, "market_price", slow)


def test_confirm_of_a_candle_we_did_not_trade_is_not_called_executed(sim, monkeypatch):
    """28.12 11:02:38: «В 14:02 открыли покупку» was noted «Сессия: уже исполнено по плану» although the 14:02 plan entry was skipped."""
    _no_price(sim, monkeypatch)
    msgs = SESSION_1228[:5] + [SHOT_1402, SESSION_1228[5]]
    r = run_session(sim, monkeypatch, msgs, MOVES_1228, "2026-12-28", "14:03")
    assert not [b for b in sim.po.placed if b["at"] > datetime(2026, 12, 28, 14, 1, tzinfo=MSK).timestamp()], r.dump
    note = r.by(SESSION_1228[5][1])["note"]
    assert "уже исполнено по плану" not in note and "нашей сделки на ней нет" in note, r.dump


def test_confirm_of_a_traded_candle_stays_executed(sim, monkeypatch):
    msgs = SESSION_1228[:5] + [SHOT_1402, SESSION_1228[5]]
    r = run_session(sim, monkeypatch, msgs, MOVES_1228, "2026-12-28", "14:03")
    assert ("14:02", "call") in entries(sim), r.dump
    assert r.by(SESSION_1228[5][1])["note"] == "Сессия: уже исполнено по плану", r.dump


# ── a slow screenshot read no longer holds the next plan text ────────────────────────────────────────────────────────────────

def test_captioned_screenshot_read_is_capped_and_caption_still_delivered(monkeypatch):
    import tg_media
    from test_goodtrade_start_card import FakeMsg, Photo, tl
    calls = []

    async def slow_vision(images, caption, focus=False):
        calls.append(focus)
        await asyncio.sleep(30)
        return {}

    monkeypatch.setattr(tg_media, "read_images", slow_vision)
    monkeypatch.setattr(tg_media, "VISION_BUDGET_S", 0.3)
    m = _mgr(monkeypatch)
    loop_t = []

    async def go():
        t0 = asyncio.get_running_loop().time()
        await m.m._deliver_messages([FakeMsg(11653, "Второе перекрытие", media=tl("MessageMediaPhoto", photo=Photo()), photo=Photo())], CH_ID)
        loop_t.append(asyncio.get_running_loop().time() - t0)
    asyncio.run(go())
    text, _, _, extra = m.got[0]
    assert loop_t[0] < 3 and text == "Второе перекрытие" and extra["image_status"] == "error", (loop_t, extra)


def _mgr(monkeypatch):
    import test_goodtrade_start_card as sc
    return sc.mgr.__wrapped__(monkeypatch)
