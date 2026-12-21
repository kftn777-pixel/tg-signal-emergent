"""Goodtrade: the session's first entry and the trader's entry warnings (2026-12-19…21 production texts, replayed offline).

The trader announces the session start («В 16:00 МСК продолжим работу»), the pair («EUR/GBP OTC» + chart screenshot) and sometimes
how he will enter («08:13 открываем покупку»). A warned entry is armed like a plan entry (0.6 s before the minute). A first entry
the bot learns about only while it is running (late screenshot / plan text) is repeated virtually from PO price history and starts
the plan chain; PO is not entered mid-candle unless first_entry_late_po is on.
"""
import asyncio
import sys
import types
from datetime import datetime, timedelta

import pytest

from test_goodtrade_session_chain import CH_ID, MSK, UID, seed, sim  # noqa: F401  (sets env + stubs before engine)
import db as dbmod  # noqa: E402
import engine  # noqa: E402
import ocr_reconcile  # noqa: E402
import real_shadow  # noqa: E402
import sessrep  # noqa: E402
from session_parser import parse_session  # noqa: E402

PROD = {"strategy": "percent_martingale", "percent": 0.5, "mg_multiplier": 2.5, "mg_max_steps": 3, "max_overlaps": 1, "fixed_amount": 200.0}
CH = {"candle_sync": True, "exp_override": True, "exp_override_s": 60, "session_auto": True}
SHOT = {"image_status": "read", "image_expiry_seconds": 60, "image_ai_seconds": 10.2, "image_context_only": False, "image_count": 1, "image_kinds": "photo:1"}
START_1221 = '👍Друзья! В этом 09:30 мск проведем торговую сессию. ‼️предупреждаю, оповещаю‼️ Торговля на финансовых рынках сопряжена с рисками как частичной так и полной потери депозита, торгуя на рынке каждый трейдер берет на себя персональную ответственность за прибыль или убыток. ⚠️Волшебства тут не существует, так же как не существует безубыточных стратегий, роботов, индикаторов или чего бы то ни было. Помните об этом. Ну, а мы начинаем.📈🚀💰💸'


def shot(pair: str, excerpt: str, caption: str, direction=None, **kw) -> dict:
    a = pair.replace("/", "")
    return {**SHOT, "image_pair": {"asset": a, "otc": True}, "image_excerpt": excerpt, "image_caption": caption,
            **({"image_direction": direction} if direction else {}), **kw}


# 21.12 evening session (UI 17:04 = 13:04 UTC = 16:04 MSK), exactly as stored in production (signals 587f1587 … 50b63f84)
EVENING_1221 = [
    ('15:22:50', 'В 16:00 МСК продолжим работу', {}),
    ('15:56:48', 'AUD/CHF OTC', shot('AUD/CHF', '15:56:15; M1; 00:46; Выплата +92%; КУПИТЬ; ПРОДАТЬ', 'AUD/CHF OTC')),
    ('15:57:51', 'Стоп, меняем валютную пару, срезали процент', {}),
    ('16:00:53', 'CHF/NOK OTC', shot('CHF/NOK', '16:00:08; M1; 00:53; КУПИТЬ; ПРОДАТЬ; Выплата +92%', 'CHF/NOK OTC', image_ai_seconds=20.5)),
    ('16:01:27', 'Стоп, меняем валютную пару', {}),
    ('16:04:33', 'EUR/GBP OTC', shot('EUR/GBP', '16:04:02; M1; 00:58; Выплата +92%; КУПИТЬ; ПРОДАТЬ', 'EUR/GBP OTC')),
    ('16:06:19', 'Если сделка заходит, в 16:07 купим ещё раз, если сделка не заходит, в 16:07 перекрытие покупка', {}),
    ('16:07:21', 'В 16:07 открыли перекрытие покупка, здесь возможен пробой поддержки, если сделка зайдёт, и ещё раз купи купим в 16:08, если сделка не зайдёт, в 16:08 перекрытие продажа', {}),
    ('16:08:19', 'В 16:08 открыли перекрытие продажа, если сделка зайдёт, ещё раз продадим в 16:09, если сделка не зайдёт, в 16:09 перекрытие покупка', {}),
    ('16:09:25', 'Второе перекрытие\nВторое перекрытие\nEUR/GBP OTC продажа M1', shot('EUR/GBP', 'EUR/GBP OTC; 16:09:03 UTC+3; Время 00:01:00; Сумма 5,000; ▼ 5,000 ₽; КУПИТЬ; ПРОДАТЬ', 'Второе перекрытие', 'put')),
    ('16:09:29', 'В 16:09 открыли продажу, если сделка зайдёт, ещё раз продадим в 16:10, если сделка не зайдёт, в 16:10 перекрытие продажа', {}),
    ('16:10:23', 'С первого раза\nС первого раза\nEUR/GBP OTC продажа M1', shot('EUR/GBP', 'EUR/GBP OTC; 16:10:01 UTC+3; Время 00:01:00; Сумма 5,000; Прибыль: +4,600₽; +19,200₽; КУПИТЬ; ПРОДАТЬ', 'С первого раза', 'put')),
    ('16:10:32', 'В 16:10 открыли продажу, если сделка зайдёт, ещё раз продадим в 16:11, если сделка не зайдёт, в 16:11 перекрытие продажа', {}),
    ('16:11:23', '16:11 открыли перекрытие продажа, если сделка зайдёт, ещё раз продадим в 16:12, если сделка не зайдёт, в 16:12 перекрытие покупка', {}),
    ('16:12:23', 'В 16:12 открыли перекрытие покупка, если сделка зайдёт, ещё раз купим в 16:13, если сделка не зайдёт, в 16:13 перекрытие продажа', {}),
    ('16:13:32', 'Второе перекрытие\nВторое перекрытие\nEUR/GBP OTC покупка M1', shot('EUR/GBP', 'EUR/GBP OTC; 16:13:01 UTC+3; ▲ 5,000 ₽; ▲ 5,000 ₽; Время 00:01:00; Сумма 5,000; КУПИТЬ; ПРОДАТЬ', 'Второе перекрытие', 'call')),
    ('16:13:32', 'В 16:15 открыли покупку, если сделка не зайдёт, в 16:14 перекрытие покупка', {}),
    ('16:14:26', '16 14 открыл перекрытие покупка, если сделка не зайдёт, то в 16:15 перекрытие покупка', {}),
    ('16:15:27', 'Первое перекрытие\nПервое перекрытие\nEUR/GBP OTC покупка M1', shot('EUR/GBP', 'EUR/GBP OTC; 16:15:01 UTC+3; Время 00:01:00; Сумма 12,500; Прибыль: +11,500 ₽; +48,000 ₽', 'Первое перекрытие', 'call')),
    ('16:15:52', 'Закончим на этом,  за вторую торговую сессию забрали пять из пяти, рынок нервный, я тоже, но свои плюсы в копилке\n\nКто заработал ставим 👍🏻', {}),
]
# trader: 16:06 buy lost (production decide: 0.88663 → 0.88646, red), 16:07 buy lost, 16:08 sell won («Второе перекрытие»), 16:09 sell won,
# 16:10 sell lost, 16:11 sell lost, 16:12 buy won, 16:13 buy lost, 16:14 buy won
MOVES_1221 = {"16:04": 1, "16:05": 1, "16:06": -1, "16:07": -1, "16:08": -1, "16:09": -1, "16:10": 1, "16:11": 1, "16:12": 1, "16:13": -1,
              "16:14": 1, "16:15": 1}

# 20.12 AUD/USD session (14:38–15:06 MSK)
SESSION_1220 = [
    ('14:38:23', START_1221.replace('09:30', '15:00'), {}),
    ('14:53:44', 'AUD/CHF OTC', shot('AUD/CHF', 'Подпись: AUD/CHF OTC. На графике: M1, 00:19, 14:52:42. Кнопки: КУПИТЬ, ПРОДАТЬ.', 'AUD/CHF OTC')),
    ('14:55:39', 'Меняем валютную пару, упал %', {}),
    ('14:58:35', 'AUD/USD OTC', shot('AUD/USD', 'Подпись: AUD/USD OTC. На графике: M1, 00:07, 14:57:53. Кнопки: КУПИТЬ, ПРОДАТЬ.', 'AUD/USD OTC')),
    ('15:00:17', 'Если сделка зайдёт, 15:01 продадим, если сделка не зайдёт, в 15:01 перекрытие покупка', {}),
    ('15:01:36', 'С первого раза\nС первого раза\nAUD/USD OTC продажа M1', shot('AUD/USD', 'AUD/USD OTC; 15:01:02 UTC+3; Время 00:01:00; Сумма 5,000 ₽; Выплата 9,600 ₽; Прибыль +4,600 ₽; +92%', 'С первого раза', 'put')),
    ('15:01:42', 'В 15:01 открыли продажу, если сделка зайдёт, в 15:02 купим, если сделка не зайдёт, в 15:02 перекрытие продажа', {}),
    ('15:02:26', 'В 15:02 открыли перекрытие продажи, если сделка зайдёт, в 15:03 ещё раз продадим, если сделка не зайдёт, в 15:03 перекрытие продажа', {}),
    ('15:03:26', 'Первое перекрытие\nПервое перекрытие\nAUD/USD OTC продажа M1', shot('AUD/USD', 'AUD/USD OTC; 15:03:01 UTC+3; ▼ 5,000 ₽; Время 00:01:00; Сумма 5,000; Выплата 9,600 ₽; +92%; Прибыль +4,600 ₽', 'Первое перекрытие', 'put')),
    ('15:03:35', 'В 15:03 открыли продажу, если сделка зайдёт, в 15:04 будем покупать, если сделка не зайдёт, в 15:04 перекрытие продажа', {}),
    ('15:04:35', 'С первого раза', {**SHOT, "image_direction": "put", "image_entry_time": "15:02", "image_excerpt": 'Время открытия: 15:02:59.934; M1; Время закрытия: 15:03:59.169; Ваш прогноз: ПРОДАТЬ; Выплата: 9,600 ₽; Прибыль: +4,600 ₽. В истории сделок виден AUD/USD OTC; название актива раскрытой сделки обрезано.', "image_caption": 'С первого раза'}),
    ('15:05:39', 'В 15:04 открыли покупку, если сделка зайдёт, в 15:05 будем продавать, если сделка не зайдёт, в 15:05 перекрытия покупка', {}),
    ('15:05:54', 'С первого раза\nС первого раза\nAUD/USD OTC продажа M1', shot('AUD/USD', 'AUD/USD OTC; 15:05:01 UTC+3; ▼ 5,000 ₽; 00:59; Время 00:01:00; Прибыль: +4,600 ₽; +9,600 ₽', 'С первого раза', 'put')),
    ('15:06:10', 'В 15:05 открыли продажу, если сделка не зайдёт, в 15:06 перекрытие покупка', {}),
    ('15:06:21', 'С первого раза\nС первого раза\nAUD/USD OTC продажа M1', shot('AUD/USD', 'AUD/USD OTC; Время 00:01:00; Сумма 5,000 ₽; Прибыль: +4,600 ₽; Выплата 9,600 ₽; +92%', 'С первого раза', 'put')),
    ('15:06:29', 'На этом закончим, за торговую сессию забрали пять из пяти, четыре чистыми\n\nКто заработал ставим 👍🏻', {}),
]
MOVES_1220 = {"15:00": -1, "15:01": -1, "15:02": 1, "15:03": -1, "15:04": 1, "15:05": -1, "15:06": -1}


def run_session(sim, monkeypatch, msgs, moves, day, end, settings=None, history=True, sent=None):
    import ahead
    import sys as _sys
    t0 = datetime.strptime(day + " " + msgs[0][0], "%Y-%m-%d %H:%M:%S").replace(tzinfo=MSK) - timedelta(minutes=2)
    sim.start = t0
    sim.clock.t = t0.timestamp()
    sim.market.start = t0.timestamp()
    for hm_, mv in moves.items():
        sim.market.moves[int(datetime.strptime(day + " " + hm_, "%Y-%m-%d %H:%M").replace(tzinfo=MSK).timestamp())] = mv

    async def no_ahead(*a, **kw):
        return None

    async def fake_parse(text, memory=None):
        return {"is_signal": False}

    async def no_memory(*a, **kw):
        return None

    async def capture(uid, text, translate=True):
        (sent if sent is not None else []).append(text)

    async def hist(uid, po_asset, ts):
        if not history:
            return None, None
        return sim.market.price(ts), "тики pocket-real (до секунды)"

    deal = {}
    place0 = sim.po.place

    async def place(asset, direction, amount, expiry):
        tid = await place0(asset, direction, amount, expiry)
        deal[tid] = round(sim.market.price(sim.clock.t), 6)
        sim.po.opened = {**(getattr(sim.po, "opened", None) or {}), tid: {"openPrice": deal[tid]}}
        return tid

    monkeypatch.setattr(sim.po, "place", place)
    monkeypatch.setattr(ahead, "read", no_ahead)
    monkeypatch.setattr(engine, "parse_signal", fake_parse)
    monkeypatch.setattr(engine, "send_tg", capture)
    monkeypatch.setattr(real_shadow, "history_entry", hist)
    monkeypatch.setattr(ocr_reconcile, "db", sim.db)
    monkeypatch.setitem(_sys.modules, "chmodel", types.SimpleNamespace(memory=no_memory))

    async def go():
        await seed(sim, parse_mode="auto", ch_over=CH, **{**PROD, **(settings or {})})
        await sim.db.virtual_accounts.update_many({}, {"$set": {"balance": 50000.0}})
        ids = []
        for recv, text, extra in msgs:
            at = datetime.strptime(day + " " + recv, "%Y-%m-%d %H:%M:%S").replace(tzinfo=MSK).timestamp()
            await sim.clock.advance_to(at)
            r = await engine.process_signal(UID, text, CH_ID, captured_at=at - 1, extra={"tg_message_ids": [len(ids)], **extra})
            ids.append(r["id"])
        await sim.clock.advance_to(datetime.strptime(day + " " + end, "%Y-%m-%d %H:%M").replace(tzinfo=MSK).timestamp())
        docs = {d["id"]: d for d in await sim.db.signals.find({"user_id": UID}, {"_id": 0}).to_list(500)}
        trades = await sim.db.trades.find({"user_id": UID, "shadow": {"$ne": True}}, {"_id": 0}).to_list(500)
        return ids, docs, trades
    ids, docs, trades = asyncio.run(go())
    rows = "\n".join(f"{m[0]} {docs[i]['status']:9} {str(docs[i].get('role') or ''):11} {m[1][:40]!r} | {docs[i].get('note', '')[:150]}"
                     for m, i in zip(msgs, ids))
    extra = "\n".join(f"{d['received_at'][11:19]} {d['status']:9} {d['text'][:60]} | {d.get('note', '')[:110]}" for d in docs.values() if d["text"].startswith("["))
    print("\n" + rows + "\n" + extra)
    return types.SimpleNamespace(ids=ids, docs=docs, trades=trades, deal=deal, sent=sent, dump=rows + "\n" + extra,
                                 by=lambda text: docs[ids[[m[1] for m in msgs].index(text)]])


def hmo(tr) -> str:
    return datetime.fromisoformat(tr["opened_at"]).astimezone(MSK).strftime("%H:%M:%S")


def virt(r, strategy="fixed"):
    return sorted((t for t in r.trades if t["kind"] == "virtual" and t["strategy"] == strategy), key=lambda t: t["opened_at"])


def placed(sim):
    return [(datetime.fromtimestamp(b["at"], MSK).strftime("%H:%M:%S"), b["direction"], b["amount"], b["expiry"]) for b in sim.po.placed]


@pytest.fixture
def evening(sim, monkeypatch):
    return run_session(sim, monkeypatch, EVENING_1221, MOVES_1221, "2026-12-21", "16:20")


def test_1221_evening_first_entry_is_repeated_from_history(evening, sim):
    r = evening
    first = r.by("Если сделка заходит, в 16:07 купим ещё раз, если сделка не заходит, в 16:07 перекрытие покупка")
    assert first["status"] == "done" and first["role"] == "first_entry", r.dump
    assert first["note"].startswith("Первый вход трейдера 16:06 (покупка") and "по истории цен (опоздание 19 с)" in first["note"]
    assert first["first_entry"]["source"] == "first_entry_history" and first["first_entry"]["message_lag_s"] == 19.0
    fe = [t for t in r.trades if t["signal_id"] == first["id"]]
    assert {t["strategy"] for t in fe} == set(dbmod.STRATEGIES) and all(t["kind"] == "virtual" for t in fe)  # virtual only, all strategies
    t = next(t for t in fe if t["strategy"] == "fixed")
    entry = datetime(2026, 12, 21, 16, 6, tzinfo=MSK).timestamp()
    assert hmo(t) == "16:06:00" and t["first_entry"] and t["source"] == "first_entry_history" and t["trader_entry_ts"] == t["opened_at"]
    assert t["open_price"] == sim.market.price(entry) and t["close_price"] == sim.market.price(entry + 60)
    assert t["open_price_source"].startswith("тики pocket-real") and t["result"] == "loss"  # red candle: the trader's buy lost
    assert not [b for b in sim.po.placed if b["at"] < entry + 50]  # PO: never mid-candle (setting off)
    assert "в середине свечи не входим" in first["first_entry_po"]


def test_1221_evening_chain_counts_the_first_entry(evening, sim):
    r = evening
    got = [(hmo(t), t["direction"], t["amount"], t.get("result")) for t in virt(r)][:3]
    # 16:06 first entry (base) lost → 16:07 first overlap ×2.5 lost → 16:08 second overlap ×6.25 won («Второе перекрытие» of the trader)
    assert got == [("16:06:00", "call", 200.0, "loss"), ("16:06:59", "call", 500.0, "loss"), ("16:07:59", "put", 1250.0, "win")], r.dump
    plan07 = next(d for d in r.docs.values() if d["text"].startswith("[план 16:07"))
    first = r.by("Если сделка заходит, в 16:07 купим ещё раз, если сделка не заходит, в 16:07 перекрытие покупка")
    assert plan07["decide"]["basis"] == "bot_trade" and plan07["decide"]["branch"] == "loss"  # branch from the first entry's own price
    assert plan07["parsed"]["overlap"] == {"prev_signal_id": first["id"], "multiplier": 2.5, "depth": 1}
    assert placed(sim)[:2] == [("16:06:59", "call", 12.5, 60), ("16:07:59", "put", 31.25, 60)]


def test_1221_evening_pair_screenshot_without_direction_is_not_invented(evening):
    pair = evening.by("EUR/GBP OTC")
    assert pair["status"] == "ignored" and pair["role"] == "session"
    assert "скрин трейдера 16:04:02" in pair["note"] and "направление не придумываем" in pair["note"]
    assert pair["first_shot"]["late_s"] == 33.0
    assert not [t for t in evening.trades if t["signal_id"] == pair["id"]]
    # the announced start opens the plan of the first entry; the screenshots before the start are previews
    start = evening.by("В 16:00 МСК продолжим работу")
    assert start["role"] == "session" and start["note"].startswith("Старт сессии трейдера в 16:00 МСК")
    assert "не хватает: направление" in evening.by("AUD/CHF OTC")["note"]
    assert not [d for d in evening.docs.values() if d.get("role") == "first_entry" and d["text"] in ("AUD/CHF OTC", "CHF/NOK OTC")]


def test_1221_evening_confirmations_are_not_labelled_not_a_signal(evening):
    for text in ("В 16:07 открыли перекрытие покупка, здесь возможен пробой поддержки, если сделка зайдёт, и ещё раз купи купим в 16:08, если сделка не зайдёт, в 16:08 перекрытие продажа",
                 "Второе перекрытие\nВторое перекрытие\nEUR/GBP OTC продажа M1"):
        d = evening.by(text)
        assert d["status"] == "ignored" and d["role"] == "confirm", d


def test_1221_evening_one_entry_per_candle(evening):
    seen = {}
    for t in virt(evening):
        m = datetime.fromtimestamp(datetime.fromisoformat(t["opened_at"]).timestamp() + 1.5, MSK).strftime("%H:%M")
        assert m not in seen, (m, evening.dump)
        seen[m] = t


def test_1221_evening_report_lists_the_first_entry(sim, monkeypatch):
    sent = []
    r = run_session(sim, monkeypatch, EVENING_1221, MOVES_1221, "2026-12-21", "16:20", sent=sent)
    log_id = r.by("Закончим на этом,  за вторую торговую сессию забрали пять из пяти, рынок нервный, я тоже, но свои плюсы в копилке\n\nКто заработал ставим 👍🏻")["session_id"]
    parts = asyncio.run(sessrep.plan_report(UID, log_id))
    text = "\n".join(parts)
    print(text)
    assert "#1 16:06 EURGBP OTC вверх · вход (текст)" in text
    assert "первый вход трейдера повторён по истории цен" in text and "PO: не входили" in text
    assert "из них по истории цен (без PO): 1" in text


def test_first_entry_screenshot_with_direction_opens_at_its_second(sim, monkeypatch):
    msgs = EVENING_1221[:5] + [('16:04:33', 'EUR/GBP OTC', shot('EUR/GBP', '16:04:02; M1; 00:58; Выплата +92%; КУПИТЬ; ПРОДАТЬ', 'EUR/GBP OTC', 'call'))]
    r = run_session(sim, monkeypatch, msgs, MOVES_1221, "2026-12-21", "16:07")
    d = r.by("EUR/GBP OTC")
    assert d["role"] == "first_entry" and d["status"] == "done" and "опоздание 33 с" in d["note"], r.dump
    t = virt(r)[0]
    ts = datetime(2026, 12, 21, 16, 4, 2, tzinfo=MSK).timestamp()
    assert hmo(t) == "16:04:02" and t["open_price"] == sim.market.price(ts) and t["close_price"] == sim.market.price(ts + 60)
    assert t["result"] == "win" and d["trader_entry"]["minute"] == "16:04"  # green 16:04 candle, buy
    assert not sim.po.placed


def test_first_entry_put_wins_on_red_and_history_missing_falls_back(sim, monkeypatch):
    msgs = [('16:04:33', 'EUR/GBP OTC', shot('EUR/GBP', '16:04:02; M1; 00:58; КУПИТЬ; ПРОДАТЬ', 'EUR/GBP OTC', 'put'))]
    r = run_session(sim, monkeypatch, msgs, {"16:04": -1}, "2026-12-21", "16:07", history=False)
    t = virt(r)[0]
    assert t["result"] == "win" and t["direction"] == "put"
    # no PO history: the live PO price at the moment the bot learnt of the entry, stated on the trade
    assert t["open_price_source"].startswith("истории цен PO нет — живая цена") and hmo(t) == "16:04:02"
    assert t["open_price"] == sim.market.price(datetime(2026, 12, 21, 16, 4, 33, tzinfo=MSK).timestamp())


def test_first_entry_late_po_setting_bets_the_rest_of_the_candle(sim, monkeypatch):
    msgs = [('16:04:33', 'EUR/GBP OTC', shot('EUR/GBP', '16:04:02; M1; 00:58; КУПИТЬ; ПРОДАТЬ', 'EUR/GBP OTC', 'call'))]
    r = run_session(sim, monkeypatch, msgs, {"16:04": 1}, "2026-12-21", "16:07", settings={"first_entry_late_po": True})
    assert [(b["direction"], b["expiry"]) for b in sim.po.placed] == [("call", 29)]  # ends with the trader's deal at 16:05:02
    po = [t for t in r.trades if t["kind"] == "pocket"][0]
    assert po["first_entry"] and po["first_entry_late"] and po["expiry"] == 29
    d = r.by("EUR/GBP OTC")
    assert d["status"] == "done" and d["role"] == "first_entry" and "экспирацией 29 с" in d["first_entry_po"]
    assert virt(r)[0]["result"] == "win"  # the virtual (trader's) result is kept, not overwritten by the PO deal


def test_first_entry_late_po_setting_default_off_and_false_round_trips(sim):
    import ast
    from pathlib import Path
    assert dbmod.DEFAULT_SETTINGS["first_entry_late_po"] is False
    tree = ast.parse((Path(dbmod.__file__).parent / "server.py").read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "SettingsIn")
    field = next(n for n in cls.body if isinstance(n, ast.AnnAssign) and n.target.id == "first_entry_late_po")
    assert ast.unparse(field.annotation) == "Optional[bool]" and ast.unparse(field.value) == "None"  # False is kept by exclude_none

    async def go():
        await seed(sim)
        before = (await dbmod.get_settings(UID))["first_entry_late_po"]
        await dbmod.update_settings(UID, {"first_entry_late_po": True})
        on = (await dbmod.get_settings(UID))["first_entry_late_po"]
        await dbmod.update_settings(UID, {"first_entry_late_po": False})
        return before, on, (await dbmod.get_settings(UID))["first_entry_late_po"]
    assert asyncio.run(go()) == (False, True, False)


def test_closed_trade_screenshot_at_session_start_is_not_a_first_entry(sim, monkeypatch):
    rep = SESSION_1220[10]
    r = run_session(sim, monkeypatch, [SESSION_1220[3], ('15:04:35', rep[1], rep[2])], MOVES_1220, "2026-12-20", "15:07")
    assert not virt(r) and not sim.po.placed, r.dump
    assert r.by(rep[1])["status"] == "ignored"


def test_ocr_copy_of_the_first_entry_is_one_trade(sim, monkeypatch):
    r = run_session(sim, monkeypatch, EVENING_1221[:7], MOVES_1221, "2026-12-21", "16:07")
    first = r.by(EVENING_1221[6][1])

    async def go():
        out = await ocr_reconcile.reconcile(UID, CH_ID, first["id"], "render", {"direction": "call", "entry_time": "16:07"}, None)
        return out, await sim.db.trades.count_documents({"signal_id": first["id"], "kind": "virtual", "strategy": "fixed"})
    out, n = asyncio.run(go())
    assert out["action"] == "duplicate" and n == 1


def test_1220_first_screenshot_entry_is_repeated(sim, monkeypatch):
    r = run_session(sim, monkeypatch, SESSION_1220, MOVES_1220, "2026-12-20", "15:10")
    d = r.by(SESSION_1220[5][1])
    assert d["role"] == "first_entry" and "Первый вход трейдера 15:01 (продажа" in d["note"], r.dump
    t = virt(r)[0]
    assert hmo(t) == "15:01:02" and t["direction"] == "put" and t["result"] == "win"
    assert r.by(SESSION_1220[4][1])["note"].startswith("Сессия: план без текущей сделки — первый вход трейдера: направление")
    assert r.by(SESSION_1220[0][1])["note"].startswith("Старт сессии трейдера в 15:00 МСК")
    # PO is entered only at boundaries, the first-entry candle is not
    assert all(b["at"] % 60 > 58 for b in sim.po.placed) and not [b for b in sim.po.placed if hmo({"opened_at": datetime.fromtimestamp(b["at"], MSK).isoformat()}) < "15:01:30"]


# ── The trader's warning «как будем заходить» ────────────────────────────────────────────────────────────────
WARNED_1215 = [  # 15.12 morning, EUR/GBP: after «Стоп» the trader warns «08:13 открываем покупку» 42 s ahead (production signal ignored then)
    ('08:03:58', 'EUR/GBP OTC', shot('EUR/GBP', 'EUR/GBP OTC; 08:03:28; Время: 00:01:00; КУПИТЬ; ПРОДАТЬ', 'EUR/GBP OTC')),
    ('08:11:58', 'Стоп', {}),
    ('08:12:18', 'Отвлекли звонком суки. 08:13 открываем покупку', {}),
    ('08:13:25', 'Если сделка зайдёт, 08:14 ещё раз куплю, если сделка не зайдёт, 08:14 перекрытия продажа', {}),
    ('08:14:22', 'С первого раза\nС первого раза\nEUR/GBP OTC покупка M1', shot('EUR/GBP', 'EUR/GBP OTC; 08:14:01 UTC+3; Время 00:01:00; Сумма 12,500 ₽;', 'С первого раза', 'call')),
]


def test_1215_warned_entry_goes_in_at_the_minute_boundary(sim, monkeypatch):
    r = run_session(sim, monkeypatch, WARNED_1215, {"08:13": 1, "08:14": 1}, "2026-12-15", "08:16")
    w = r.by('Отвлекли звонком суки. 08:13 открываем покупку')
    assert w["role"] == "first_plan" and "вход на границе минуты (за 0.6 с до 08:13)" in w["note"], r.dump
    assert [(p[0][:5], p[1]) for p in placed(sim)] == [("08:12", "call"), ("08:13", "call")]
    b = sim.po.placed[0]
    assert 0.5 <= datetime(2026, 12, 15, 8, 13, tzinfo=MSK).timestamp() - b["at"] <= 1.0
    entry = next(d for d in r.docs.values() if d["text"].startswith("[вход по предупреждению трейдера · 08:13]"))
    assert entry["role"] == "first_entry" and entry["warned_by"] == w["id"]
    # the trader's own late message of that candle is the same entry, the plan in it decides 08:14 from OUR entry
    later = r.by('Если сделка зайдёт, 08:14 ещё раз куплю, если сделка не зайдёт, 08:14 перекрытия продажа')
    assert later["role"] == "confirm" and later["status"] == "ignored"
    plan14 = next(d for d in r.docs.values() if d["text"].startswith("[план 08:14"))
    assert plan14["decide"]["basis"] in ("po_entry", "po_deal", "po_stream") and plan14["decide"]["branch"] == "win"
    assert len([t for t in r.trades if t["kind"] == "virtual" and t["strategy"] == "fixed"]) == 2


def test_warning_split_over_messages_and_divergent_screenshot(sim, monkeypatch):
    msgs = [('09:19:11', START_1221, {}),
            ('09:29:10', 'CAD/CHF OTC', shot('CAD/CHF', '09:28:54; Выплата +92%, +9,600 ₽; КУПИТЬ; ПРОДАТЬ', 'CAD/CHF OTC')),
            ('09:29:30', 'Будем заходить на продажу', {}),
            ('09:30:28', 'Ой\nCAD/CHF OTC покупка M1', shot('CAD/CHF', 'CAD/CHF OTC; 09:30:01 UTC+3; ▲ 5,000 ₽; Время 00:01:00', 'Ой', 'call'))]
    r = run_session(sim, monkeypatch, msgs, {"09:30": -1}, "2026-12-21", "09:32")
    start = r.by(START_1221)
    assert start["status"] == "ignored" and "Часть сигнала" not in start["note"] and not (start.get("parsed") or {}).get("partial")
    w = r.by('Будем заходить на продажу')
    assert "CADCHF OTC продажа в 09:30 — вход на границе минуты" in w["note"], r.dump
    assert [(p[0][:5], p[1]) for p in placed(sim)] == [("09:29", "put")]
    late = r.by('Ой\nCAD/CHF OTC покупка M1')
    assert late["role"] == "confirm" and "факт трейдера — его скрин" in late["note"] and late["divergence"]["trader"] == "call"
    assert len(sim.po.placed) == 1  # the entry is not replayed


def test_announce_and_pair_without_direction_never_enter(sim, monkeypatch):
    msgs = [('09:19:11', START_1221, {}), ('09:29:10', 'CAD/CHF OTC', {})]
    r = run_session(sim, monkeypatch, msgs, {}, "2026-12-21", "09:32")
    note = r.by('CAD/CHF OTC')["note"]
    assert "время 09:30 (старт сессии)" in note and "не хватает: направление" in note and "не придумываем" in note
    assert not sim.po.placed and not virt(r)


def test_warning_without_time_after_the_start_waits_for_the_minute(sim, monkeypatch):
    msgs = [('09:31:10', 'CAD/CHF OTC', {}), ('09:31:30', 'Будем заходить на продажу', {})]
    r = run_session(sim, monkeypatch, msgs, {}, "2026-12-21", "09:34")
    note = r.by('Будем заходить на продажу')["note"]
    assert "не хватает: время" in note and "повторим по истории цен" in note and not sim.po.placed


def test_announce_opens_ocr_window_for_prodolzhim_rabotu(sim, monkeypatch):
    monkeypatch.setattr(ocr_reconcile, "db", sim.db)

    async def go():
        await ocr_reconcile.note_window(UID, str(CH_ID), "В 16:00 МСК продолжим работу", {"signal_tz": "Europe/Moscow"})
        return await sim.db.ocr_windows.find_one({"_id": f"{UID}:{CH_ID}"})
    w = asyncio.run(go())
    assert w and datetime.fromtimestamp(w["session_at"], MSK).strftime("%H:%M") == "16:00"


@pytest.mark.parametrize("text,want", [
    ('👍Друзья! В этом 10:00 мск проведем торговую сессию. ‼️предупреждаю, оповещаю‼️', {"type": "announce", "time": "10:00"}),
    ('16:00 МСК продолжим работу', {"type": "announce", "time": "16:00"}),
    ('В 16:00 МСК продолжим работу', {"type": "announce", "time": "16:00"}),
    ('Отвлекли звонком суки. 08:13 открываем покупку', {"type": "first_plan", "direction": "call", "time": "08:13"}),
    ('08:09 буду открывать сделку на покупку', {"type": "first_plan", "direction": "call", "time": "08:09"}),
    ('в 17:04 откроем покупку', {"type": "first_plan", "direction": "call", "time": "17:04"}),
    ('Будем заходить на продажу', {"type": "first_plan", "direction": "put", "time": None}),
    ('EUR/GBP OTC, в 16:04 будем покупать', {"type": "first_plan", "direction": "call", "time": "16:04", "asset": "EURGBP", "otc": True}),
    ('Начнём с продажи', {"type": "first_plan", "direction": "put", "time": None}),
])
def test_parser_announce_and_warnings(text, want):
    assert parse_session(text) == want


@pytest.mark.parametrize("text", [
    'Зафиксировали убыток с первой сделки\nЗафиксировали убыток с первой сделки\nGBP/USD OTC покупка M1',
    'Кто открывал перекрытие на продажу, оно зашло, в 08:09 открыли сделку на покупку, в моем случае это перекрытие',
    'Если сделка зайдёт, в 9 31 продадим, если сделка не зайдёт, в 9 31 перекрытие покупка',
    'Входим в покупку', 'Тьфу, на минуту фальстарт сделал 🤣', 'Закончим на этом, за вторую торговую сессию забрали пять из пяти',
])
def test_parser_not_a_warning(text):
    assert (parse_session(text) or {}).get("type") not in ("announce", "first_plan")
