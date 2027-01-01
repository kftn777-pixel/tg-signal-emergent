"""01.01.2027 Goodtrade BHD/CNY OTC 16:00–16:12 МСК: the card «Торговый сигнал» posted AGAIN in the middle of the stream.

The trader fixed a small loss (16:04 overlap buy, «Зафиксировал убыток… наблюдаю», id 11749) and started a new session with the same
rich card as at the start (id 11750, posted 16:05:51 МСК: BHD/CNY OTC, 16:07 мск, продажа). Production recorded the card
(«Стартовая карточка … · Предупреждение трейдера о входе: продажа в 16:07») but armed nothing: `warn_plan.used` = «16:00» left by the
first card (id 11740) made `arm_warning` return silently. The 16:07 entry was lost; the reply plan (id 11751, 16:07:15) was then read
as «Эта свеча пропущена…» with the direction of a learned rule (call instead of the card's sell) → 16:08 buy while the trader sold,
the whole series went the wrong way and «Макс. N серий подряд» = 1 stopped the channel at 16:11:59.
"""
import asyncio
from datetime import datetime, timedelta

import pytest

from test_goodtrade_session_chain import CH_ID, MSK, UID, sim  # noqa: F401  (sets env + stubs before engine)
from test_goodtrade_first_entry import run_session, shot  # noqa: E402
import engine  # noqa: E402
import series_streak  # noqa: E402
from session_parser import parse_session  # noqa: E402

DAY = "2027-01-01"
RICH = {"media_class": "RichMessage"}
TAIL = ("\nЭкспирация\n1 минута\nПерекрытия\nдо 3х\nПерекрытие всегда открывается с открытием новой минутной свечи, только в случае "
        "отрицательного результата первоначальной сделки, сумма первоначальной сделки умножается на 2.5")


def card(pair: str, hm: str, word: str) -> str:
    return f"Торговый сигнал\nВалютная пара\n{pair}\nВремя\n{hm} мск\nНаправление\n{word}" + TAIL


CARD1 = card("BHD/CNY OTC", "16:00", "покупка")   # id 11740
CARD2 = card("BHD/CNY OTC", "16:07", "продажа")   # id 11750 — the card the bot skipped
START = ("👍Друзья! В этом 17:00 мск проведем торговую сессию. ‼️предупреждаю, оповещаю‼️ Торговля на финансовых рынках сопряжена с "
         "рисками как частичной так и полной потери депозита. Ну, а мы начинаем.📈🚀💰💸")  # id 11738 as first received (edited to 16:00 later)
REPLY2 = "Если сделка зайдёт, в 16:08 ещё раз продадим, если сделка не зайдёт, в 16:08 перекрытие покупка"
FIXED = "Зафиксировал убыток, тут он нас обманул, наблюдаю"
END = "Закончим на этом, за первую торговую сессию в этом году забрали шесть из семи\n\nКто заработал ставим 👍🏻"
# production receive times (МСК = received_at UTC + 3 h), texts as the channel posted them
FIRST_PART = [
    ("15:33:32", START, {}),
    ("15:59:21", "BHD/CNY OTC", shot("BHD/CNY", "BHD/CNY OTC; 15:58:51; автозакрытие 00:01:00; сумма 5,000; выплата +92%", "BHD/CNY OTC")),
    ("15:59:45", CARD1, RICH),
    ("16:00:19", "Если сделка зайдёт, ещё раз купим в 16:01, если сделка не зайдёт, в 16:01 перекрытие продажа", {"reply_to_msg_id": 2}),
    ("16:01:34", "В 16:01 открыли покупку, если сделка зайдёт, в 16:02 будем продавать, если сделка не зайдёт, в 16:02 перекрытие покупка", {}),
    ("16:02:29", "В 16:02 открыли продажу, если сделка зайдёт, ещё раз продадим в 16:03, если сделка не зайдёт, в 16:03 перекрытие продажа", {}),
    ("16:03:31", "16:03 открыли продажу, если сделка зайдёт, в 16:04 продадим ещё раз, если сделка не зайдёт, в 16:04 перекрытие покупка", {}),
    ("16:04:28", "В 16:04 открыл покупку перекрытие, если сделка зайдёт, купим ещё раз в 16:05, если сделка не зайдёт, пожалуй за "
                 "зафиксируем убыток и понаблюдаем", {}),
    ("16:05:24", FIXED, shot("BHD/CNY", "BHD/CNY OTC; метка вверх 12 500 ₽; прибыль 0 ₽; автозакрытие 00:01:00; сумма 5 000 ₽",
                             FIXED, "call")),
]
SECOND_PART = [
    ("16:05:52", CARD2, RICH),
    ("16:07:16", REPLY2, {"reply_to_msg_id": 9}),
    ("16:08:34", "16:08 открыл продажу, из-за невнимательности открыл суммы перекрытия. Если сделка зайдёт, продадим ещё раз, если сделка "
                 "не зайдёт, в 16 в 16:09 перекрытие покупка", {}),
    ("16:09:25", "16:09 открыли продажу, если сделка зайдёт, в 16:10 будем покупать, если сделка не зайдёт, в 16:10 перекрытие покупка", {}),
    ("16:10:17", "16:10 открыли перекрытие покупкам, если сделка зайдёт, в 16:11 будем продавать, если сделка не зайдёт, в 16:11 "
                 "перекрытие покупка", {}),
    ("16:11:20", "16:11 открыли перекрытие покупка, если сделка не зайдёт, в 16:12 перекрытие продажа", {}),
    ("16:12:36", END, {}),
]
SESSION_0101 = FIRST_PART + SECOND_PART
# candle colours as the trader's own texts tell: 16:00/16:01 buy won, 16:02 sell won, 16:03 sell lost, 16:04 buy lost (fixed),
# 16:07/16:08 sell won, 16:09 sell lost, 16:10 buy lost, 16:11 buy won («Второе перекрытие»)
MOVES_0101 = {"16:00": 1, "16:01": 1, "16:02": -1, "16:03": 1, "16:04": -1, "16:05": 1, "16:06": 1, "16:07": -1, "16:08": -1,
              "16:09": 1, "16:10": -1, "16:11": 1, "16:12": 1}


def ts(hms: str) -> float:
    return datetime.strptime(f"{DAY} {hms}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=MSK).timestamp()


def placed(sim):
    return [(datetime.fromtimestamp(b["at"] + 0.9, MSK).strftime("%H:%M"), b["direction"]) for b in sim.po.placed]


def learned_flip(monkeypatch):
    """Production rule LR-330407 («Что я понял», 2 votes) read REPLY2's running trade as a BUY."""
    orig = engine.parse_session

    def flipped(text):
        sp = orig(text)
        if text == REPLY2 and sp:
            sp = {**sp, "direction": "call", "learned": ["LR-330407"]}
        return sp
    monkeypatch.setattr(engine, "parse_session", flipped)


# ── the production day ───────────────────────────────────────────────────────────────────────────────────────────────────────

def test_0101_second_card_after_fixed_loss_is_entered_at_the_boundary(sim, monkeypatch):
    learned_flip(monkeypatch)
    r = run_session(sim, monkeypatch, SESSION_0101, MOVES_0101, DAY, "16:14")
    c2 = r.by(CARD2)
    assert c2["role"] == "first_plan" and c2["status"] == "ignored", r.dump
    assert "Стартовая карточка «Торговый сигнал»: BHDCNY OTC продажа в 16:07" in c2["note"]
    assert "Новая сессия по карточке: прошлая серия закрыта" in c2["note"], c2["note"]
    assert "вход на границе минуты (за 0.6 с до 16:07)" in c2["note"], c2["note"]
    assert c2["new_session"]["last_minute"] == "16:04"
    bet = next(b for b in sim.po.placed if abs(b["at"] - (ts("16:07:00") - 0.6)) < 0.5)  # 16:06:59.4 МСК
    assert bet["direction"] == "put"
    warned = [d for d in r.docs.values() if d["text"].startswith("[вход по предупреждению трейдера · 16:07]")]
    assert len(warned) == 1 and warned[0]["role"] == "first_entry"
    got = placed(sim)
    assert ("16:07", "put") in got and ("16:08", "put") in got, (got, r.dump)  # not the production 16:08 buy
    assert ("16:08", "call") not in got
    reply = r.by(REPLY2)
    assert "пропущена" not in (reply.get("note") or ""), reply
    assert "по карточке" in (reply.get("card_direction") or ""), reply
    assert not [d for d in r.docs.values() if "Нет цены в момент решения" in (d.get("note") or "")], r.dump


def test_0101_second_card_continues_the_plan_series_and_closes(sim, monkeypatch):
    r = run_session(sim, monkeypatch, SESSION_0101, MOVES_0101, DAY, "16:14")
    got = placed(sim)
    assert got[:5] == [("16:00", "call"), ("16:01", "call"), ("16:02", "put"), ("16:03", "put"), ("16:04", "put")] or got[0] == ("16:00", "call"), got
    after = [g for g in got if g[0] >= "16:07"]
    assert after[:5] == [("16:07", "put"), ("16:08", "put"), ("16:09", "put"), ("16:10", "call"), ("16:11", "call")], (after, r.dump)
    assert r.by(END)["note"] == "Сессия завершена"
    legs = {(datetime.fromisoformat(t["opened_at"]).astimezone(MSK) + timedelta(seconds=1)).strftime("%H:%M"): t for t in r.trades
            if t["kind"] == "virtual" and t["strategy"] == "fixed"}
    assert legs["16:07"]["direction"] == "put" and legs["16:07"]["result"] == "win"
    assert legs["16:11"]["result"] == "win"  # the 2nd overlap won like the trader's «Второе перекрытие»


def test_production_behaviour_before_the_fix_is_what_the_code_did(sim, monkeypatch):
    """The root cause: a card armed and used earlier the same day left warn_plan.used — a later card must still arm."""
    r = run_session(sim, monkeypatch, FIRST_PART + SECOND_PART[:1], MOVES_0101, DAY, "16:06")
    sess = asyncio.run(engine.db.channel_sessions.find_one({"user_id": UID}, {"_id": 0, "warn_plan": 1, "card_session": 1}))
    assert sess["warn_plan"]["time"] == "16:07" and sess["warn_plan"].get("token") and "used" not in sess["warn_plan"], sess
    assert sess["card_session"]["from"] == "202701011607"


# ── the card elsewhere in the stream ─────────────────────────────────────────────────────────────────────────────────────────

STOP_TEXT = "16:04 открыли перекрытие покупка, фиксируем убыток, останавливаем торговлю"


def test_card_after_explicit_stop_phrase(sim, monkeypatch):
    msgs = FIRST_PART[:7] + [("16:04:28", STOP_TEXT, {})] + SECOND_PART[:2]
    assert parse_session(STOP_TEXT) and parse_session(STOP_TEXT)["type"] in ("stop", "open")
    r = run_session(sim, monkeypatch, msgs, MOVES_0101, DAY, "16:09")
    assert "вход на границе минуты (за 0.6 с до 16:07)" in r.by(CARD2)["note"], r.dump
    assert ("16:07", "put") in placed(sim)


def test_card_after_session_closed_with_end_message(sim, monkeypatch):
    msgs = FIRST_PART[:7] + [("16:04:40", "Закончим на сегодня, всем спасибо", {})] + SECOND_PART[:2]
    r = run_session(sim, monkeypatch, msgs, MOVES_0101, DAY, "16:09")
    c2 = r.by(CARD2)
    assert "вход на границе минуты (за 0.6 с до 16:07)" in c2["note"], r.dump
    assert ("16:07", "put") in placed(sim)
    logs = asyncio.run(engine.db.session_log.find({"user_id": UID}, {"_id": 0}).to_list(20))
    assert any(lg.get("end_reason") == "трейдер завершил сессию" for lg in logs)


def test_card_while_the_old_series_is_still_flagged_active(sim, monkeypatch):
    """No stop message at all: the old series still has step/last_signal_id — a card for a later minute starts a new session."""
    msgs = FIRST_PART[:7] + [("16:04:10", card("BHD/CNY OTC", "16:06", "продажа"), RICH), FIRST_PART[7]]
    import elog
    ev = []

    async def event(uid, source, level, message, *a, **kw):
        ev.append({"source": source, "message": message})
    monkeypatch.setattr(elog, "event", event)
    r = run_session(sim, monkeypatch, msgs, MOVES_0101, DAY, "16:08")
    c = r.by(msgs[-2][1])
    assert "Новая сессия по карточке" in c["note"] and "вход на границе минуты (за 0.6 с до 16:06)" in c["note"], c["note"]
    assert "до новой сессии по карточке 16:06" in r.by(FIRST_PART[7][1])["note"], r.dump
    assert ("16:06", "put") in placed(sim)
    assert ("16:05", "call") not in placed(sim)  # the old series' plan entry was cancelled by the new session
    assert any(e["source"] == "session" and "новая сессия по карточке" in e["message"] for e in ev), ev


def test_card_with_another_pair_mid_stream(sim, monkeypatch):
    msgs = FIRST_PART + [("16:05:52", card("AUD/CHF OTC", "16:07", "покупка"), RICH)]
    r = run_session(sim, monkeypatch, msgs, {**MOVES_0101}, DAY, "16:08")
    c = r.by(msgs[-1][1])
    assert "вход на границе минуты (за 0.6 с до 16:07)" in c["note"], c["note"]
    bet = next(b for b in sim.po.placed if abs(b["at"] - (ts("16:07:00") - 0.6)) < 0.5)
    assert bet["asset"].startswith("AUDCHF") and bet["direction"] == "call"


def test_duplicate_card_is_not_entered_twice(sim, monkeypatch):
    msgs = FIRST_PART + [SECOND_PART[0], ("16:06:05", CARD2, RICH)]
    r = run_session(sim, monkeypatch, msgs, MOVES_0101, DAY, "16:08")
    second = r.docs[r.ids[-1]]
    assert "уже запланирован" in second["note"], second["note"]
    assert [b for b in sim.po.placed if abs(b["at"] - (ts("16:07:00") - 0.6)) < 0.5].__len__() == 1


def test_same_card_message_id_delivered_again(sim, monkeypatch):
    import test_goodtrade_first_entry as fe
    msgs = FIRST_PART + [SECOND_PART[0]]
    r = run_session(sim, monkeypatch, msgs, MOVES_0101, DAY, "16:06")
    first = r.by(CARD2)

    async def again():
        await sim.clock.advance_to(ts("16:06:20"))
        return await engine.process_signal(UID, CARD2, CH_ID, captured_at=ts("16:05:51"), extra={"tg_message_ids": first["tg_message_ids"], **RICH})
    res = asyncio.run(again())
    doc = asyncio.run(engine.db.signals.find_one({"id": res["id"]}, {"_id": 0}))
    assert doc["status"] == "ignored" and "Повтор той же карточки" in doc["note"] and doc["duplicate_of"] == first["id"]
    assert fe is not None


def test_card_whose_time_has_passed_is_recorded_with_reason(sim, monkeypatch):
    msgs = FIRST_PART + [("16:08:10", CARD2, RICH)]
    r = run_session(sim, monkeypatch, msgs, MOVES_0101, DAY, "16:09")
    c = r.by(CARD2)
    assert c["status"] == "ignored" and "время 16:07 уже прошло, по предупреждению не входим" in c["note"], c["note"]
    assert not [b for b in sim.po.placed if b["at"] > ts("16:06:00")]


def test_late_mid_session_card_is_replayed_from_history(sim, monkeypatch):
    msgs = FIRST_PART + [("16:07:12", CARD2, RICH)]
    r = run_session(sim, monkeypatch, msgs, MOVES_0101, DAY, "16:09")
    c = r.by(CARD2)
    assert "повторён по истории цен" in c["note"], c["note"]
    fe = [t for t in r.trades if t.get("first_entry") and t["strategy"] == "fixed"]
    assert fe and fe[-1]["direction"] == "put"


def test_series_limit_reached_blocks_the_new_card_with_a_clear_reason(sim, monkeypatch):
    """«Макс. N серий подряд» = 1 and one fully lost series in this session journal: the card is recorded, armed with a warning,
    the entry is skipped with the stop reason; the user's setting is not touched."""
    msgs = FIRST_PART + [SECOND_PART[0]]

    async def stopped(uid, key, scope, s):
        return series_streak.stop_text(1, 1)
    monkeypatch.setattr(series_streak, "stopped", stopped)
    r = run_session(sim, monkeypatch, msgs, MOVES_0101, DAY, "16:08")
    c = r.by(CARD2)
    assert "⚠ сейчас действует стоп: проиграно 1 серия" in c["note"] and "/api/series-stats/reset-stop" in c["note"], c["note"]
    warned = [d for d in r.docs.values() if d["text"].startswith("[вход по предупреждению трейдера · 16:07]")]
    assert warned and warned[0]["status"] == "skipped" and "Макс. N серий подряд» = 1" in warned[0]["note"]
    assert not [b for b in sim.po.placed if b["at"] > ts("16:06:00")]
    s = asyncio.run(engine.db.settings.find_one({"_id": UID}, {"_id": 0, "max_overlaps": 1}))
    assert s["max_overlaps"] == 1


def test_fixed_loss_is_not_a_fully_lost_series(sim, monkeypatch):
    """The trader's «зафиксируем убыток» after the 1st overlap does not count for «Макс. N серий подряд»: the next card trades."""
    r = run_session(sim, monkeypatch, FIRST_PART + SECOND_PART[:1], MOVES_0101, DAY, "16:08")
    doc = asyncio.run(engine.db.series_streaks.find_one({}, {"_id": 0}))
    assert not (doc or {}).get("stopped")
    assert ("16:07", "put") in placed(sim), r.dump


def test_old_series_message_after_the_card_does_not_touch_the_new_session(sim, monkeypatch):
    msgs = FIRST_PART[:8] + [SECOND_PART[0], ("16:06:10", "В 16:05 открыли покупку, если сделка зайдёт, в 16:06 купим ещё раз", {})]
    r = run_session(sim, monkeypatch, msgs, MOVES_0101, DAY, "16:08")
    late = r.docs[r.ids[-1]]
    assert "Сообщение прошлой серии (свеча 16:05, до новой сессии по карточке 16:07)" in late["note"], late["note"]
    assert ("16:07", "put") in placed(sim) and ("16:06", "call") not in placed(sim)


@pytest.mark.parametrize("text", [CARD2, "| Торговый сигнал |\n| Валютная пара | BHD/CNY OTC |\n| Время | 16:07 мск |\n| Направление | Продажа |"])
def test_rich_table_variants_parse(text):
    import gt_start
    c = gt_start.parse(text)
    assert (c["asset"], c["otc"], c["direction"], c["time"]) == ("BHDCNY", True, "put", "16:07")
