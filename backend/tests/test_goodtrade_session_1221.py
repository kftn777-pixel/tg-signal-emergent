"""Real Goodtrade session of 2026-12-21 (CADCHF 09:30 → CADJPY 09:34–09:40 MSK), replayed offline: 18 channel messages as recorded.

Production (before this fix): 6 PO DEMO bets, 3 W / 3 L, while the trader reported «пять из пяти». This replay checks every audit
point: bare pair is not a bet, the plan series runs up to 3 overlaps, branches use our own PO entry, caption pair/direction beat the
chain, late screenshots are confirmations (no shift), the stake resets, virtual mirrors PO, the journal counts real trades, one
session report goes to Telegram.
"""
import asyncio
import sys
import types
from datetime import datetime, timedelta

import pytest

from test_goodtrade_session_chain import CH_ID, MSK, UID, seed, sim  # noqa: F401  (sets env + stubs before engine)
import engine  # noqa: E402
import journal  # noqa: E402
import sessrep  # noqa: E402
from session_parser import parse_session, parse_shot_caption, trader_claim  # noqa: E402

D = datetime(2026, 12, 21, 0, 0, tzinfo=MSK)


def t(hms: str) -> datetime:
    h, m, s = map(int, hms.split(":"))
    return D.replace(hour=h, minute=m, second=s)


# (received MSK, text, image fields) — exactly as stored in production (signals 0fc584b5 … 5089f158)
SESSION_1221 = [
    ('09:19:11', '👍Друзья! В этом 09:30 мск проведем торговую сессию. ‼️предупреждаю, оповещаю‼️ Торговля на финансовых рынках сопряжена с рисками как частичной так и полной потери депозита, торгуя на рынке каждый трейдер берет на себя персональную ответственность за прибыль или убыток. ⚠️Волшебства тут не существует, так же как не существует безубыточных стратегий, роботов, индикаторов или чего бы то ни было. Помните об этом. Ну, а мы начинаем.📈🚀💰💸', {}),
    ('09:29:26', 'CAD/CHF OTC', {"image_status": "read", "image_pair": {"asset": "CADCHF", "otc": True}, "image_excerpt": "09:28:54; Выплата +92%, +9,600 ₽; КУПИТЬ; ПРОДАТЬ", "image_caption": "CAD/CHF OTC", "image_expiry_seconds": 60, "image_ai_seconds": 12.6, "image_context_only": False, "image_count": 1, "image_kinds": "photo:1"}),
    ('09:30:28', 'Если сделка зайдёт, в 9 31 продадим, если сделка не зайдёт, в 9 31 перекрытие покупка', {}),
    ('09:31:22', 'В 9 31 открыли перекрытие покупка, если сделка зайдёт, в 9 32 продадим, если сделка не зайдёт, в 9 32 перекрытие покупка', {}),
    ('09:32:42', 'В 9 32 открыли перекрытие покупка, если сделка зайдёт ещё раз купим в 09:33, если сделка не зайдёт, в 09:33 перекрытия продажа', {}),
    ('09:33:17', 'В 09:33 открыли перекрытие продажи, если кто-то зайдёт, продадим ещё раз 09:34, если сделка не зайдёт, фиксируем убыток останавливаем торговля', {}),
    ('09:34:24', 'Третье перекрытие\nТретье перекрытие\nCAD/JPY OTC продажа M1', {"image_status": "read", "image_pair": {"asset": "CADJPY", "otc": True}, "image_direction": "put", "image_excerpt": "CAD/JPY OTC; 09:34:02 UTC+3; ▼ 5,000 ₽; Время 00:01:00; Прибыль: +71,875 ₽", "image_caption": "Третье перекрытие", "image_expiry_seconds": 60, "image_ai_seconds": 10.0, "image_context_only": False, "image_count": 1, "image_kinds": "photo:1"}),
    ('09:34:36', 'В 09:34 открыли продажу, если сделка зайдёт, то в 09:35 будем покупать, если сделка не зайдёт, в 09:35 перекрытия покупка', {}),
    ('09:35:31', 'С первого раза\nС первого раза\nCAD/JPY OTC покупка M1', {"image_status": "read", "image_pair": {"asset": "CADJPY", "otc": True}, "image_direction": "call", "image_excerpt": "CAD/JPY OTC; 09:35:01 UTC+3; открытая сделка ▲ 5,000 ₽; результат предыдущей сделки ▼ 5,000 ₽: +9,600 ₽, прибыль +4,600 ₽; время 00:01:00", "image_caption": "С первого раза", "image_expiry_seconds": 60, "image_ai_seconds": 16.9, "image_context_only": False, "image_count": 1, "image_kinds": "photo:1"}),
    ('09:35:35', 'В 09:35 открыли покупку, если сделка зайдёт, в 09:36 будем продавать, если сделка не зайдёт, в 09:36 перекрытие продажа', {}),
    ('09:36:28', 'С первого раза\nС первого раза\nCAD/JPY OTC продажа M1 вход 09:36', {"image_status": "read", "image_pair": {"asset": "CADJPY", "otc": True}, "image_direction": "put", "image_entry_time": "09:36", "image_excerpt": "CAD/JPY OTC; 09:36:01 UTC+3; ▼ 5,000 ₽; 00:59; Время 00:01:00; Прибыль: +4,600 ₽; Выплата 9,600 ₽", "image_caption": "С первого раза", "image_expiry_seconds": 60, "image_ai_seconds": 14.9, "image_context_only": False, "image_count": 1, "image_kinds": "photo:1"}),
    ('09:36:31', 'В 09:36 открыли продажу, если сделка зайдёт, в 09:37 купим, если сделка не зайдёт, в 09:37 перекрытия покупка', {}),
    ('09:37:27', 'С первого раза\nС первого раза\nCAD/JPY OTC покупка M1', {"image_status": "read", "image_pair": {"asset": "CADJPY", "otc": True}, "image_direction": "call", "image_excerpt": "CAD/JPY OTC; 09:37:01 UTC+3; открытая сделка ▲ 5,000 ₽; время 00:01:00; прибыль по завершённой сделке +4,600 ₽; выплата +9,600 ₽.", "image_caption": "С первого раза", "image_expiry_seconds": 60, "image_ai_seconds": 15.0, "image_context_only": False, "image_count": 1, "image_kinds": "photo:1"}),
    ('09:37:31', 'В 09:37 открыли покупку, здесь обманет по-любому, если сделка не зайдёт, в 09:38 перекрытие покупка', {}),
    ('09:38:19', 'В 09:38 открыли перекрытие покупка, если сделка не зайдёт, в 09:39 перекрытие продажа', {}),
    ('09:39:19', 'В 09:39 открыли перекрытие продажа, если сделка не зайдёт, в 09:40 перекрытие покупка', {}),
    ('09:40:24', 'Второе перекрытие\nВторое перекрытие\nCAD/JPY OTC продажа M1', {"image_status": "read", "image_pair": {"asset": "CADJPY", "otc": True}, "image_direction": "put", "image_excerpt": "CAD/JPY OTC; 09:40:00 UTC+3; Время 00:01:00; Сумма 31,250 ₽; Выплата 60,000 ₽; Прибыль +28,750 ₽", "image_caption": "Второе перекрытие", "image_expiry_seconds": 60, "image_ai_seconds": 10.3, "image_context_only": False, "image_count": 1, "image_kinds": "photo:1"}),
    ('09:40:34', 'Закончим на этом, за первую торговую сессию забрали пять из пяти, сессия нервная, очень хорошо у нас обманул на уровне сопротивления, но в целом плюсики забрали хорошие\n\nКто заработал ставим 👍🏻', {}),
]
# Trader's candles (texts/screenshots): buys at 09:30–09:32 lost, sells 09:33/09:34 won, 09:35 buy won, 09:36 sell won, 09:37 buy lost,
# 09:38 buy lost, 09:39 sell lost, 09:40 buy (text plan) won → «пять из пяти» series
MOVES = {"09:29": 1, "09:30": -1, "09:31": -1, "09:32": -1, "09:33": -1, "09:34": -1, "09:35": 1, "09:36": -1, "09:37": -1, "09:38": -1,
         "09:39": 1, "09:40": 1, "09:41": 1}
PROD = {"strategy": "percent_martingale", "percent": 0.5, "mg_multiplier": 2.5, "mg_max_steps": 3, "max_overlaps": 1, "fixed_amount": 200.0}


def replay_1221(sim, monkeypatch, sent):
    import ahead
    sim.start = t("09:15:00")
    sim.clock.t = sim.start.timestamp()
    sim.market.start = sim.start.timestamp()
    for hm_, mv in MOVES.items():
        sim.market.moves[int(t(hm_ + ":00").timestamp())] = mv
    sim.po.client.latency = 0.3
    deal = {}
    place0 = sim.po.place

    async def place(asset, direction, amount, expiry):
        tid = await place0(asset, direction, amount, expiry)
        deal[tid] = round(sim.market.price(sim.clock.t), 6)
        sim.po.opened = {**(getattr(sim.po, "opened", None) or {}), tid: {"openPrice": deal[tid]}}
        return tid

    async def no_ahead(*a, **kw):
        return None

    async def fake_parse(text, memory=None):
        return {"is_signal": False}

    async def no_memory(*a, **kw):
        return None

    async def capture(uid, text, translate=True):
        sent.append(text)

    monkeypatch.setattr(sim.po, "place", place)
    monkeypatch.setattr(ahead, "read", no_ahead)
    monkeypatch.setattr(engine, "parse_signal", fake_parse)
    monkeypatch.setattr(engine, "send_tg", capture)
    monkeypatch.setitem(sys.modules, "chmodel", types.SimpleNamespace(memory=no_memory))

    async def go():
        await seed(sim, parse_mode="auto", ch_over={"candle_sync": True, "exp_override": True, "exp_override_s": 60, "session_auto": True}, **PROD)
        await sim.db.virtual_accounts.update_many({}, {"$set": {"balance": 50000.0}})
        ids = []
        for recv, text, extra in SESSION_1221:
            await sim.clock.advance_to(t(recv).timestamp())
            r = await engine.process_signal(UID, text, CH_ID, captured_at=t(recv).timestamp() - 1, extra={"tg_message_ids": [len(ids)], **extra})
            ids.append(r["id"])
        await sim.clock.advance_to(t("09:48:00").timestamp())
        docs = {d["id"]: d for d in await sim.db.signals.find({"user_id": UID}, {"_id": 0}).to_list(300)}
        trades = await sim.db.trades.find({"user_id": UID, "shadow": {"$ne": True}}, {"_id": 0}).to_list(300)
        logs = await sim.db.session_log.find({"user_id": UID}, {"_id": 0}).sort("started_at", 1).to_list(20)
        jr = await journal.sessions(limit=15, channel_id=None, u={"user_id": UID})
        return ids, docs, trades, logs, jr, deal
    return asyncio.run(go())


def minute_of(tr) -> str:
    return datetime.fromtimestamp(datetime.fromisoformat(tr["opened_at"]).timestamp() + 1.5, MSK).strftime("%H:%M")


@pytest.fixture
def run(sim, monkeypatch):
    sent = []
    ids, docs, trades, logs, jr, deal = replay_1221(sim, monkeypatch, sent)
    pocket = sorted([x for x in trades if x["kind"] == "pocket" and x.get("po_trade_id")], key=lambda x: x["opened_at"])
    by_text = {m[1]: docs[i] for m, i in zip(SESSION_1221, ids)}
    rows = "\n".join(f"{m[0]} {docs[i]['status']:8} {m[1][:45]!r} | {docs[i].get('note', '')[:110]}" for m, i in zip(SESSION_1221, ids))
    plans = "\n".join(f"{d['text'][:40]} {d['status']} {d.get('note', '')[:120]}" for d in docs.values() if d["text"].startswith("[план"))
    print("\n" + rows + "\n" + plans)
    return types.SimpleNamespace(ids=ids, docs=docs, trades=trades, pocket=pocket, logs=logs, jr=jr, sent=sent, by_text=by_text,
                                 dump=rows + "\n" + plans, deal=deal)


def test_1221_bot_entries_follow_the_trader(run):
    got = [(x["asset"], minute_of(x), x["direction"]) for x in run.pocket]
    print(got)
    assert got == [("CADCHF_otc", "09:32", "call"), ("CADCHF_otc", "09:33", "put"), ("CADCHF_otc", "09:34", "put"),
                   ("CADJPY_otc", "09:35", "call"), ("CADJPY_otc", "09:36", "put"), ("CADJPY_otc", "09:37", "call"),
                   ("CADJPY_otc", "09:38", "call"), ("CADJPY_otc", "09:39", "put"), ("CADJPY_otc", "09:40", "call")], run.dump
    # every entry went out in the last second of the previous candle
    assert all(0.5 <= x["s_before_close"] <= 1.0 for x in run.pocket), [x.get("s_before_close") for x in run.pocket]


def test_1221_bare_pair_is_never_a_bet(run):
    pair = run.by_text["CAD/CHF OTC"]
    assert pair["status"] == "ignored" and "пара CADCHF" in pair["note"], pair
    assert not [x for x in run.trades if x["signal_id"] == pair["id"]]


def test_1221_plan_series_uses_cap_3_not_user_limit_1(run):
    assert not [d for d in run.docs.values() if "Лимит перекрытий подряд (1)" in (d.get("note") or "")], run.dump
    depths = [((run.docs[x["signal_id"]].get("parsed") or {}).get("overlap") or {}).get("depth") for x in run.pocket]
    assert depths == [None, 1, None, None, None, None, 1, 2, 3], depths


def test_1221_branch_decided_by_our_po_entry(run):
    decided = [d for d in run.docs.values() if d["text"].startswith("[план") and d.get("decide", {}).get("basis")]
    ours = [d for d in decided if d["decide"]["basis"].startswith("po_")]
    assert len(ours) >= 6, run.dump
    # deal prices (openPrice of the PO order) are on the trade; in this simulation stream and deal agree
    assert all(x.get("po_open_price") == run.deal[x["po_trade_id"]] for x in run.pocket)


def test_1221_caption_pair_and_direction_beat_the_chain(run):
    third = run.by_text["Третье перекрытие\nТретье перекрытие\nCAD/JPY OTC продажа M1"]
    # switched the session to CAD/JPY; the screenshot of a running entry is a confirmation, never a CADCHF call
    assert third["image_pair"] == {"asset": "CADJPY", "otc": True}
    assert third["trader_entry"] == {"asset": "CADJPY", "otc": True, "direction": "put", "minute": "09:34", "day": "20261221", "overlap": 3, "source": "скрин"}
    assert not [x for x in run.trades if x["signal_id"] == third["id"]], run.dump
    second = run.by_text["Второе перекрытие\nВторое перекрытие\nCAD/JPY OTC продажа M1"]
    assert second["trader_entry"]["direction"] == "put" and second["divergence"]["bot"] == "call", second
    assert "Расхождение" in second["note"] and not [x for x in run.trades if x["signal_id"] == second["id"]]


def test_1221_late_screenshots_not_shifted(run):
    for text in ("С первого раза\nС первого раза\nCAD/JPY OTC продажа M1 вход 09:36", "С первого раза\nС первого раза\nCAD/JPY OTC покупка M1"):
        d = run.by_text[text]
        assert d["status"] == "ignored" and not [x for x in run.trades if x["signal_id"] == d["id"]], (text, d.get("note"))
    assert [minute_of(x) for x in run.pocket].count("09:37") == 1


def test_1221_stake_resets_after_series(run):
    amounts = [(minute_of(x), x["amount"], x.get("mg_step")) for x in run.pocket]
    base = amounts[0][1]
    # 09:34 is a new trade after the 09:33 win, 09:35 the first trade of the new pair: both at the base stake (prod: step 2, 1343.04)
    assert amounts[2][1] == base and amounts[3][1] == base and amounts[3][2] == 0, amounts
    # 09:38–09:40 overlaps grow ×2.5 from the 09:37 entry
    assert [a for _, a, _ in amounts[5:]] == [amounts[5][1], round(amounts[5][1] * 2.5, 2), round(amounts[5][1] * 2.5 ** 2, 2), round(amounts[5][1] * 2.5 ** 3, 2)], amounts


def test_1221_virtual_mirrors_po_entry(run):
    for x in run.pocket:
        v = [y for y in run.trades if y["kind"] == "virtual" and y["signal_id"] == x["signal_id"] and y["strategy"] == "fixed"]
        assert len(v) == 1, x
        assert v[0]["opened_at"] == x["sent_at"] and v[0]["open_price_source"] == "pocket-deal" and v[0]["mirror_of"] == x["id"]
        assert v[0]["result"] == x["result"], (v[0]["result"], x["result"])


def test_1221_no_overlapping_positions_on_pair_switch(run):
    spans = sorted((datetime.fromisoformat(x["opened_at"]).timestamp(), x["asset"]) for x in run.pocket)
    for (a, pa), (b, pb) in zip(spans, spans[1:]):
        assert b - a >= 59, (pa, pb, b - a)


def test_1221_journal_counts_real_trades(run):
    cadjpy = next(s for s in run.jr if s["asset"] == "CADJPY")
    cadchf = next(s for s in run.jr if s["asset"] == "CADCHF")
    assert cadchf["summary"]["trades"] == 3 and cadchf["summary"]["overlaps"] == 1 and cadchf["summary"]["series"] == 2, cadchf["summary"]
    assert cadjpy["summary"]["trades"] == 6 and cadjpy["summary"]["overlaps"] == 3 and cadjpy["summary"]["series"] == 3, cadjpy["summary"]


def test_1221_session_report_sent_once(run):
    assert run.logs[-1]["end_reason"] == "трейдер завершил сессию" and run.logs[-1]["trader_claim"] == {"won": 5, "total": 5}
    text = "\n".join(run.sent)
    print(text)
    assert len([p for p in run.sent if p.startswith("🧾 Итог сессии")]) == 1
    assert "Точность: повторили 7 из 10 входов трейдера" in text and "«5 из 5»" in text and "CADCHF → CADJPY" in text
    assert "09:34 CADCHF вниз — лишний вход" in text and "Расхождения:" in text
    assert "Мы (PO):" in text and "виртуально" in text


# ── parser over every Goodtrade wording seen (sessions 19–21.12) ──────────────────────────────────────────────────

PLAN_CASES = [
    ("Если сделка зайдёт, в 9 31 продадим, если сделка не зайдёт, в 9 31 перекрытие покупка", None, ("09:31", "put"), ("09:31", "call", True)),
    ("Если телка зайдёт, ещё раз продадим в 16:01, если сделка не зайдёт, в 16:01 перекрытие продажа", None, ("16:01", "put"), ("16:01", "put", True)),
    ("В 9 31 открыли перекрытие покупка, если сделка зайдёт, в 9 32 продадим, если сделка не зайдёт, в 9 32 перекрытие покупка",
     ("call", True, "09:31"), ("09:32", "put"), ("09:32", "call", True)),
    ("В 9 32 открыли перекрытие покупка, если сделка зайдёт ещё раз купим в 09:33, если сделка не зайдёт, в 09:33 перекрытия продажа",
     ("call", True, "09:32"), ("09:33", "call"), ("09:33", "put", True)),
    ("В 09:33 открыли перекрытие продажи, если кто-то зайдёт, продадим ещё раз 09:34, если сделка не зайдёт, фиксируем убыток останавливаем торговля",
     ("put", True, "09:33"), ("09:34", "put"), "stop"),
    ("В 09:34 открыли продажу, если сделка зайдёт, то в 09:35 будем покупать, если сделка не зайдёт, в 09:35 перекрытия покупка",
     ("put", False, "09:34"), ("09:35", "call"), ("09:35", "call", True)),
    ("В 09:37 открыли покупку, здесь обманет по-любому, если сделка не зайдёт, в 09:38 перекрытие покупка",
     ("call", False, "09:37"), None, ("09:38", "call", True)),
    ("В 09:38 открыли перекрытие покупка, если сделка не зайдёт, в 09:39 перекрытие продажа", ("call", True, "09:38"), None, ("09:39", "put", True)),
    ("В 15:01 открыли продажу, если сделка зайдет, в 15:02 купим, если сделка не зайдет, в 15:02 перекрытие продажа",
     ("put", False, "15:01"), ("15:02", "call"), ("15:02", "put", True)),
    ("В 15:02 открыли перекрытие продажи, если сделка зайдёт, в 15:03 ещё раз продадим, если сделка не зайдёт, в 15:03 перекрытие продажа",
     ("put", True, "15:02"), ("15:03", "put"), ("15:03", "put", True)),
    ("В 15:05 открыли продажу, если сделка не зайдёт, в 15:06 перекрытие покупка", ("put", False, "15:05"), None, ("15:06", "call", True)),
    ("В 10:47 открыли покупку, если сделка зайдёт — ещё раз, если не зайдёт — фиксируем убыток, останавливаем торговлю",
     ("call", False, "10:47"), (None, "call"), "stop"),
    ("10:47 открыл покупку, если зайдёт — в 10:48 покупка, если не зайдёт — перекрытие в 10:48 покупка", ("call", False, "10:47"), ("10:48", "call"), ("10:48", "call", True)),
    # wordings found by reading the whole channel history (11–21.12, 127 conditional messages)
    ("08:19 открыли продажу, если сделка зайдёт, в 08:20 будем покупать, если сделка не зайдёт на третье не пойдём, вытворяет непонятно что",
     ("put", False, "08:19"), ("08:20", "call"), "stop"),
    ("8 32 открыл перекрытие покупка, тут может обмануть, если сделка не зайдёт, рекомендую отказаться от второго перекрытия, сам пойду на продажу",
     ("call", True, "08:32"), None, "stop"),
    ("08:10 открыл покупку, если сделка зайдёт, 08:11 куплю ещё раз, если сделка не зайдёт, 08:11 перекрытием покупка",
     ("call", False, "08:10"), ("08:11", "call"), ("08:11", "call", True)),
    ("08:15 открыл продажу, если сделка зайдёт, то в 08:16 буду покупать, если сделка не зайдёт, 08:16 перекрытие покупка",
     ("put", False, "08:15"), ("08:16", "call"), ("08:16", "call", True)),
    ("В 16:06 купил, если сделка зайдёт, в 16:07 буду продавать, если сделка не зайдёт, в 16:07 перекрытие покупка",
     ("call", False, "16:06"), ("16:07", "put"), ("16:07", "call", True)),
    ("В 09:05 открыли продажу, если сделка зайдёт, в 09:06 будем открывать покупку, если сделка не зайдёт, в 09:06 перекрытия и продажа",
     ("put", False, "09:05"), ("09:06", "call"), ("09:06", "put", True)),
    ("Если сделка зайдёт, в 16:01 снова купим, если сделка не зайдёт, в 16:01 перекрытие покупка", None, ("16:01", "call"), ("16:01", "call", True)),
    ("В 10:47 открыл покупку, в случае если сделка зайдёт, в 10:48 покупка, в случае если сделка не зайдёт, в 10:48 перекрытие покупка",
     ("call", False, "10:47"), ("10:48", "call"), ("10:48", "call", True)),
]


@pytest.mark.parametrize("text,open_,win,loss", PLAN_CASES, ids=[c[0][:28] for c in PLAN_CASES])
def test_parser_reads_every_goodtrade_plan_wording(text, open_, win, loss):
    sp = parse_session(text)
    if open_:
        assert (sp["type"], sp["direction"], bool(sp.get("overlap")), sp["time"]) == ("open", *open_), sp
    else:
        assert sp["type"] == "plan" or sp.get("implied"), sp
    if win:
        assert (sp["plan_win"]["time"], sp["plan_win"]["direction"]) == win, sp
    else:
        assert not sp.get("plan_win"), sp
    if loss == "stop":
        assert sp["plan_loss"] == {"stop": True}, sp
    else:
        assert (sp["plan_loss"]["time"], sp["plan_loss"]["direction"], sp["plan_loss"]["overlap"]) == loss, sp


def test_parser_session_end_claim_and_captions():
    end = parse_session("Закончим на этом, за первую торговую сессию забрали пять из пяти, сессия нервная, очень хорошо у нас обманул на уровне "
                        "сопротивления, но в целом плюсики забрали хорошие\n\nКто заработал ставим 👍🏻")
    assert end == {"type": "stop", "end": True, "claim": {"won": 5, "total": 5}}
    assert trader_claim("забрали 4 из 5") == {"won": 4, "total": 5} and trader_claim("без итога") is None
    assert parse_session("CAD/CHF OTC") == {"type": "pair", "asset": "CADCHF", "otc": True}
    assert parse_shot_caption("Третье перекрытие\nТретье перекрытие\nCAD/JPY OTC продажа M1") == {"asset": "CADJPY", "otc": True, "direction": "put", "overlap": 3}
    assert parse_shot_caption("С первого раза\nCAD/JPY OTC продажа M1 вход 09:36")["time"] == "09:36"
    assert parse_shot_caption("Второе перекрытие\nCAD/JPY OTC покупка M1")["direction"] == "call"


def test_shot_minute_reads_deal_time_not_duration():
    assert engine.shot_minute({"image_excerpt": "AUD/USD OTC; Время 00:01:00; Сумма 5,000 ₽"}, {}) is None
    assert engine.shot_minute({"image_excerpt": "CAD/JPY OTC; 09:34:02 UTC+3; ▼ 5,000 ₽"}, {}) == "09:34"
    assert engine.shot_minute({"image_excerpt": "Время открытия: 15:02:59.934; M1"}, {}) == "15:03"
    assert engine.shot_minute({"image_entry_time": "9:36"}, {}) == "09:36"
