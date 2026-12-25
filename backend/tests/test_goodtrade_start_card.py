"""Goodtrade start card «Торговый сигнал» and «nothing posted by the channel is lost» (production 16.12–24.12, replayed offline).

Every session the trader posts 1) the start time, 2) the pair screenshot, 3) the card «Торговый сигнал» — pair, entry minute ~1 min
ahead, direction, expiry, «перекрытия до 3х», ×2.5. Production never stored message 3 (ids 11479, 11496, 11513, 11531): it reached
the bot as a NewMessage without text and without a photo/document the reader knew, and tg_client dropped it as «без текста и медиа».
Without the first entry every later plan decision had no entry price («Нет цены в момент решения») → no trades 22–24.12.
"""
import asyncio
import types
from datetime import datetime, timedelta, timezone

import pytest

from test_goodtrade_session_chain import CH_ID, MSK, UID, seed, sim  # noqa: F401  (sets env + stubs before engine)
from test_goodtrade_first_entry import CH, PROD, START_1221, placed, run_session, shot, virt  # noqa: F401
import db as dbmod  # noqa: E402
import engine  # noqa: E402
import focus  # noqa: E402
import gt_start  # noqa: E402
import ocr_reconcile  # noqa: E402
import tg_guard  # noqa: E402
import tg_media  # noqa: E402
import tg_rich  # noqa: E402
import trader_match  # noqa: E402

# The card as the local OCR reads it (RapidOCR eslav model on a rendered card: «mcк» in Latin letters, «Зх» with a Cyrillic З)
CARD_OCR = ("Торговый сигнал\nВалютная пара\nEUR/CHF OTC\nВремя\n08:01 mcк\nНаправление\nпродажа\nЭкспирация\n1 минута\nПерекрытия\nдо Зх\n"
            "Перекрытие всегда открывается с открытием новой\nминутной свечи, только в случае отрицательного результата\n"
            "первоначальной сделки, сумма первоначальной сделки умножается на 2.5")
CARD_VISION = "| Торговый сигнал |\n| Валютная пара | EUR/CHF OTC |\n| Время | 08:01 мск |\n| Направление | Продажа |\n| Экспирация | 1 минута |\n| Перекрытия | до 3х |"
CARD_TEXT = CARD_OCR + "\nEUR/CHF OTC продажа M1 вход 08:01"
CARD_EXTRA = {"image_status": "read", "image_count": 1, "image_kinds": "photo:1", "image_caption_present": False, "goodtrade_card": True,
              "image_pair": {"asset": "EURCHF", "otc": True}, "image_direction": "put", "image_entry_time": "08:01", "image_expiry_seconds": 60,
              "image_excerpt": CARD_OCR, "image_context_only": False, "image_reader": "локальный OCR", "image_ai_seconds": 1.4}
START_1224 = START_1221.replace("09:30", "08:00")

# 24.12 morning, real texts; receive time = Telegram date + our measured latency (texts 2–3 s, photos 17 s while vision failed)
SESSION_1224 = [
    ('07:41:26', START_1224, {}),
    ('07:59:47', 'EUR/CHF OTC', shot('EUR/CHF', 'EUR/CHF OTC; 07:59:13; M1; Время 00:01:00; КУПИТЬ; ПРОДАТЬ', 'EUR/CHF OTC')),
    ('08:00:24', CARD_TEXT, CARD_EXTRA),
    ('08:01:20', 'Если сделка зайдёт, в 08:02 будем покупать, если сделка не зайдёт, в 08:02 перекрытие продажа', {}),
    ('08:02:17', '08:02 открыли перекрытие продажа, если сделка зайдёт, в 08:03 будем покупать, если сделка не зайдёт, 08:03 перекрытие покупка', {}),
    ('08:03:17', '08:03 открыли перекрытие покупка, если сделка зайдёт, 08:04 купим ещё раз, если сделка не зайдёт, зафиксируем убыток и понаблюдаем', {}),
    ('08:04:35', '08:04 открыл покупку, если сделка зайдёт, 08:05 буду продавать, если сделка не зайдёт, в 08:05 перекрытия покупка', {}),
]
MOVES_1224 = {"08:01": 1, "08:02": 1, "08:03": 1, "08:04": 1, "08:05": -1}

# 23.12 evening, real texts (CAD/JPY; the card 11513 at 15:59:14 was dropped in production)
SESSION_1223 = [
    ('15:38:30', 'В 16:00 мск продолжим работу', {}),
    ('15:59:14', 'CAD/JPY OTC', shot('CAD/JPY', 'CAD/JPY OTC; 15:58:40; M1; КУПИТЬ; ПРОДАТЬ', 'CAD/JPY OTC')),
    ('16:00:24', 'Если сделка зайдёт, 16:01 будем покупать, если сделка не зайдёт, в 16:01 перекрытие продажа', {}),
    ('16:01:32', '16:01 открыли перекрытие продажи, если сделка зайдёт, ещё раз продадим в 16:02, если сделка не зайдёт, в 16:02 перекрытие покупка', {}),
    ('16:02:27', 'В 16:02 открыли перекрытие покупка, если сделка зайдёт, в 16:03 будем продавать, если сделка не зайдёт, в 16:03 рекомендую зафиксировать убыток, сам открою перекрытие на продажу', {}),
    ('16:03:37', 'В 16:03 открыл продажу, если сделка зайдёт, в 16:04 куплю, если сделка не зайдёт, в 16:04 перекрытие покупка', {}),
    ('16:04:29', 'В 16:04 открыл покупку, если сделка зайдёт, в 16:05 будем покупать снова, если сделка не зайдёт, в 16:05 перекрытие продажа', {}),
    ('16:05:22', 'В 16:05 открыл перекрытие продажа, если сделка зайдёт, в 16:06 буду открывать покупку, если сделка не зайдёт, в 16:06 перекрытие покупку', {}),
]
# as the trader's own results tell: 16:01 sell lost, 16:02 buy won («Второе перекрытие»), 16:03 sell won («С первого раза»),
# 16:04 buy lost, 16:05 sell won («Первое перекрытие»)
MOVES_1223 = {"16:00": -1, "16:01": 1, "16:02": 1, "16:03": -1, "16:04": -1, "16:05": -1, "16:06": 1}


def no_history_ticks(sim, monkeypatch):
    """Production 22–24.12: PO gives fresh ticks only (the last seconds), never the trader-candle open from ~1 min ago."""
    fc = sim.po.client
    orig = fc.ticks

    async def ticks(sym, n):
        return [] if n > 15 else await orig(sym, n)
    monkeypatch.setattr(fc, "ticks", ticks)


def entries(sim):
    return [(datetime.fromtimestamp(b["at"] + 0.9, MSK).strftime("%H:%M"), b["direction"]) for b in sim.po.placed]


# ── parsing the card ──────────────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [CARD_OCR, CARD_VISION, CARD_TEXT,
                                  "Торговый сигнал\nВалютная пара: EUR/CHF OTC\nВремя: 08:01 мск\nНаправление: продажа\nЭкспирация: 1 минута\nПерекрытия: до 3х"])
def test_card_variants_parse_to_the_first_entry(text):
    c = gt_start.parse(text)
    assert c and (c["asset"], c["otc"], c["direction"], c["time"]) == ("EURCHF", True, "put", "08:01")
    assert c.get("expiry", 60) == 60


def test_card_rules_and_buy_direction():
    c = gt_start.parse(CARD_OCR)
    assert c["overlaps"] == 3 and c["multiplier"] == 2.5
    b = gt_start.parse("Торговый сигнал Валютная пара CAD/JPY OTC Время 16:00 мск Направление покупка Экспирация 1 минута")
    assert (b["asset"], b["direction"], b["time"]) == ("CADJPY", "call", "16:00")
    note = gt_start.rules_note(c, {"mg_multiplier": 2.0, "plan_series_max_overlaps": 3})
    assert "×2.5" in note and "×2" in note and "настройки не меняли" in note
    assert gt_start.rules_note(c, {"mg_multiplier": 2.5, "plan_series_max_overlaps": 3}) == ""


@pytest.mark.parametrize("text", ["EUR/CHF OTC", "08:02 открыли перекрытие продажа, если сделка зайдёт, в 08:03 будем покупать",
                                  "Торговый сигнал будет в 08:00", "С первого раза\nEUR/CHF OTC продажа M1 вход 08:01"])
def test_not_a_card(text):
    assert gt_start.parse(text) is None


# ── 24.12 replay: the card arms the first entry at the boundary, the chain continues from our own entry ───────────────────────

def test_1224_card_first_entry_at_the_boundary_and_chain(sim, monkeypatch):
    no_history_ticks(sim, monkeypatch)
    r = run_session(sim, monkeypatch, SESSION_1224, MOVES_1224, "2026-12-24", "08:07")
    card = r.by(CARD_TEXT)
    assert card["role"] == "first_plan" and "Стартовая карточка «Торговый сигнал»: EURCHF OTC продажа в 08:01" in card["note"], r.dump
    assert "вход на границе минуты (за 0.6 с до 08:01)" in card["note"]
    assert card["start_card"]["overlaps"] == 3 and card["start_card"]["multiplier"] == 2.5
    first = sim.po.placed[0]
    assert first["direction"] == "put" and 0.5 <= datetime(2026, 12, 24, 8, 1, tzinfo=MSK).timestamp() - first["at"] <= 1.0
    assert [hm for hm, _ in entries(sim)][:4] == ["08:01", "08:02", "08:03", "08:04"], r.dump
    assert entries(sim)[:3] == [("08:01", "put"), ("08:02", "put"), ("08:03", "call")]
    v = virt(r)
    assert v and v[0]["direction"] == "put"
    plan02 = next(d for d in r.docs.values() if d["text"].startswith("[план 08:02"))
    assert plan02["decide"]["basis"] in ("po_entry", "po_deal", "po_stream") and plan02["decide"]["branch"] == "loss"
    assert not [d for d in r.docs.values() if "Нет цены в момент решения" in (d.get("note") or "")], r.dump
    over = [t for t in r.trades if t["kind"] == "pocket"]
    assert any((engine.db is not None) for _ in [0]) and len(over) >= 3


def test_1224_card_after_the_minute_opened_is_replayed_from_history(sim, monkeypatch):
    late = [m if m[1] != CARD_TEXT else ('08:01:12', CARD_TEXT, CARD_EXTRA) for m in SESSION_1224[:3]]
    r = run_session(sim, monkeypatch, late, MOVES_1224, "2026-12-24", "08:03")
    card = r.by(CARD_TEXT)
    assert "повторён по истории цен" in card["note"], r.dump
    fe = [t for t in r.trades if t.get("first_entry") and t["strategy"] == "fixed"]
    assert fe and fe[0]["direction"] == "put" and not sim.po.placed


def test_1224_without_card_production_behaviour_is_explained(sim, monkeypatch):
    r = run_session(sim, monkeypatch, [m for m in SESSION_1224 if m[1] != CARD_TEXT][:4], MOVES_1224, "2026-12-24", "08:03")
    plan = r.by('Если сделка зайдёт, в 08:02 будем покупать, если сделка не зайдёт, в 08:02 перекрытие продажа')
    assert "первый вход трейдера: направление этой сделки в сообщении не названо" in plan["note"]
    assert [hm for hm, _ in entries(sim)][:1] == ["08:03"]  # 08:01 and 08:02 lost without the card


# ── 23.12 replay: card lost → the chain no longer collapses into «Нет цены в момент решения» for the whole session ────────────

def test_1223_missed_entry_does_not_cascade(sim, monkeypatch):
    no_history_ticks(sim, monkeypatch)
    r = run_session(sim, monkeypatch, SESSION_1223, MOVES_1223, "2026-12-23", "16:08")
    skipped = [d for d in r.docs.values() if "Нет цены в момент решения" in (d.get("note") or "")]
    assert len(skipped) <= 1, r.dump  # only 16:02 (nobody has its entry price); production 23.12: every plan entry skipped
    assert entries(sim)[:3] == [("16:03", "put"), ("16:04", "call"), ("16:05", "put")], r.dump  # = the trader's 16:03, 16:04, 16:05
    plan03 = next(d for d in r.docs.values() if d["text"].startswith("[план 16:03"))
    assert plan03["decide"]["basis"] == "trader_candle" and plan03["decide"]["open"] is not None


# ── nothing is lost: unknown media, albums, edits, gaps, receipts before downloads ─────────────────────────────────────────────

class Photo:
    pass


class Document:
    mime_type = "image/jpeg"


def tl(name, **kw):
    return type(name, (), {})() if not kw else type(name, (), {"__init__": lambda self: self.__dict__.update(kw)})()


class FakeMsg:
    def __init__(self, mid, text="", media=None, photo=None, grouped_id=None, date=None, edit_date=None):
        self.id, self.raw_text, self.message, self.media, self.photo = mid, text, text, media, photo
        self.grouped_id, self.edit_date = grouped_id, edit_date
        self.date = date or datetime(2026, 12, 24, 5, 0, 22, tzinfo=timezone.utc)
        self.document = self.sticker = self.gif = self.video = self.video_note = self.voice = self.audio = self.sizes = None
        self.file = self.reply_markup = self.action = self.fwd_from = None


def test_rich_reader_finds_text_and_image_in_new_media_types():
    photo = Photo()
    poll = tl("MessageMediaPoll", poll=tl("Poll", question=tl("TextWithEntities", text="Торговый сигнал EUR/CHF OTC 08:01 продажа"), answers=[]),
              results=None, attached_media=tl("MessageMediaPhoto", photo=photo))
    info = tg_rich.rich(FakeMsg(1, media=poll))
    assert "Торговый сигнал" in info["text"] and info["targets"] == [photo]
    paid = tl("MessageMediaPaidMedia", stars_amount=5, extended_media=[tl("MessageExtendedMedia", media=tl("MessageMediaPhoto", photo=photo))])
    assert tg_rich.rich(FakeMsg(2, media=paid))["targets"] == [photo]
    preview = tl("MessageMediaPaidMedia", stars_amount=5, extended_media=[tl("MessageExtendedMediaPreview", w=1, h=1)])
    assert "не куплено" in tg_rich.rich(FakeMsg(3, media=preview))["note"]
    story = tl("MessageMediaStory", peer=None, id=7, story=tl("StoryItem", caption="Время 08:01", media=tl("MessageMediaPhoto", photo=photo)))
    s = tg_rich.rich(FakeMsg(4, media=story))
    assert s["text"] == "Время 08:01" and s["targets"] == [photo]
    unsup = tg_rich.rich(FakeMsg(5, media=tl("MessageMediaUnsupported")))
    assert unsup["kind"] == "MessageMediaUnsupported" and "Telethon" in unsup["note"]
    d = tg_rich.describe(FakeMsg(6, media=poll, grouped_id=99))
    assert d["media_class"] == "MessageMediaPoll" and d["grouped_id"] == 99 and d["rich_images"] == 1


def test_rich_message_is_downloadable_like_a_photo():
    photo = Photo()
    poll = tl("MessageMediaPoll", poll=tl("Poll", question="?", answers=[]), results=None, attached_media=tl("MessageMediaPhoto", photo=photo))
    out = asyncio.run(tg_rich.expand(None, [FakeMsg(11, media=poll)]))
    rm = out[0]
    assert isinstance(rm, tg_rich.RichMessage) and rm.download_target is photo and tg_media.classify(rm) == "visual" and rm.id == 11


@pytest.fixture
def mgr(monkeypatch):
    from mongomock_motor import AsyncMongoMockClient
    mdb = AsyncMongoMockClient()["tgguard"]
    monkeypatch.setattr(dbmod, "db", mdb)
    tg_guard._last.clear()
    got, events = [], []

    async def no_focus(uid, cid):
        return False

    async def off(uid, cid):
        return False
    monkeypatch.setattr(focus, "blocks", no_focus)
    monkeypatch.setattr(ocr_reconcile, "enabled_for", off)

    class Client:
        def __init__(self):
            self.downloads, self.fetch = [], {}

        async def download_media(self, target, file=None):
            self.downloads.append((target, asyncio.run_coroutine_threadsafe if False else None))
            rec = await mdb.tg_inbox.find_one({})
            self.receipt_before_download = rec is not None
            return b"jpegdata" * 20

        async def get_messages(self, chat, ids=None):
            return [self.fetch.get(i) for i in ids]

    from tg_client import TelegramManager
    m = TelegramManager()
    m.uid, m.client, m.channels = UID, Client(), {CH_ID}

    async def on_message(text, chat_id, captured_at=None, extra=None):
        got.append((text, chat_id, captured_at, extra))

    async def ev(level, msg, detail=""):
        events.append((level, msg, detail))
    m.on_message = on_message
    m._ev = ev

    async def to_img(data, msg):
        return data
    monkeypatch.setattr(tg_media, "to_image_bytes", to_img)
    return types.SimpleNamespace(m=m, got=got, events=events, db=mdb)


def test_unknown_media_post_is_recorded_not_dropped(mgr):
    asyncio.run(mgr.m._deliver_messages([FakeMsg(11531, media=tl("MessageMediaUnsupported"))], CH_ID))
    assert len(mgr.got) == 1
    text, _, captured, extra = mgr.got[0]
    assert text == "[Медиа]" and extra["image_status"] == "error" and "MessageMediaUnsupported" in extra["image_error"]
    assert captured == datetime(2026, 12, 24, 5, 0, 22, tzinfo=timezone.utc).timestamp()
    assert any("не пропущен" in e[1] for e in mgr.events)
    rec = asyncio.run(mgr.db.tg_inbox.find_one({}))
    assert rec["msg_ids"] == [11531] and rec["media"] == ["MessageMediaUnsupported"] and rec["status"] == "error"


def test_caption_less_card_is_read_by_local_ocr_without_vision(mgr, monkeypatch):
    import local_ocr
    calls = []

    async def vision(*a, **kw):
        calls.append(1)
        raise AssertionError("vision must not be called for the card")

    async def ocr(data):
        return CARD_OCR
    monkeypatch.setattr(local_ocr, "available", lambda: True)
    monkeypatch.setattr(local_ocr, "read_text", ocr)
    monkeypatch.setattr(tg_media, "read_images", vision)
    asyncio.run(mgr.m._deliver_messages([FakeMsg(11531, media=tl("MessageMediaPhoto", photo=Photo()), photo=Photo())], CH_ID))
    text, _, _, extra = mgr.got[0]
    assert not calls and mgr.m.client.receipt_before_download
    assert extra["image_reader"] == "локальный OCR" and extra["image_direction"] == "put" and extra["image_entry_time"] == "08:01"
    assert gt_start.parse(text, extra)["time"] == "08:01"
    assert extra["lag"]["tg_second"] == 22 and "⏱ Telegram 08:00:22 (22 с от начала минуты)" in extra["lag_note"]


def test_vision_without_credits_is_not_retried_and_falls_back(mgr, monkeypatch):
    import local_ocr
    calls = []

    async def vision(*a, **kw):
        calls.append(1)
        raise RuntimeError("Error code: 429 - {'error': {'message': 'You have no credits remaining.', 'type': 'insufficient_quota'}}")

    async def ocr(data):
        return "Первое перекрытие 08:09:01 UTC+3"
    alerts = []

    async def alert(uid):
        alerts.append(uid)
    monkeypatch.setattr(local_ocr, "available", lambda: True)
    monkeypatch.setattr(local_ocr, "read_text", ocr)
    monkeypatch.setattr(tg_media, "read_images", vision)
    monkeypatch.setattr(tg_guard, "quota_alert", alert)
    asyncio.run(mgr.m._deliver_messages([FakeMsg(11543, "Первое перекрытие", media=tl("MessageMediaPhoto", photo=Photo()), photo=Photo())], CH_ID))
    text, _, _, extra = mgr.got[0]
    assert len(calls) == 1  # 23–24.12: 3 attempts + sleeps = 12 s of our own latency per screenshot
    assert extra["image_status"] == "error" and "нужно пополнить кредиты OpenAI" in extra["image_error"] and extra["vision_quota"]
    assert extra["image_excerpt_local"].startswith("Первое перекрытие") and text == "Первое перекрытие" and alerts == [UID]


def test_album_image_and_caption_are_one_message(mgr, monkeypatch):
    async def vision(images, caption, focus=False):
        return {"asset": "EURCHF", "otc": True, "direction": None, "signal_text": "", "visible_text": "07:59:13; M1"}
    monkeypatch.setattr(tg_media, "read_images", vision)

    async def go():
        a = FakeMsg(100, "", media=tl("MessageMediaPhoto", photo=Photo()), photo=Photo(), grouped_id=5)
        b = FakeMsg(101, "EUR/CHF OTC", media=tl("MessageMediaPhoto", photo=Photo()), photo=Photo(), grouped_id=5)
        await asyncio.gather(mgr.m._deliver_messages([a], CH_ID), mgr.m._deliver_messages([b], CH_ID))
    asyncio.run(go())
    assert len(mgr.got) == 1
    text, _, _, extra = mgr.got[0]
    assert extra["tg_message_ids"] == [100, 101] and extra["image_count"] == 2 and text.startswith("EUR/CHF OTC")


def test_edit_of_an_unreadable_post_is_processed_once(mgr, monkeypatch):
    ed = datetime(2026, 12, 24, 5, 0, 40, tzinfo=timezone.utc)
    msg = FakeMsg(11531, "Торговый сигнал EUR/CHF OTC Время 08:01 Направление продажа", edit_date=ed)
    asyncio.run(tg_guard.on_edit(mgr.m, CH_ID, msg))
    asyncio.run(tg_guard.on_edit(mgr.m, CH_ID, msg))  # the same edit update twice → one delivery
    assert len(mgr.got) == 1 and mgr.got[0][3]["edited"] is True
    asyncio.run(mgr.db.signals.insert_one({"id": "s1", "user_id": UID, "channel_id": CH_ID, "tg_message_ids": [11532], "status": "ignored",
                                           "text": "Если сделка зайдёт…", "received_at": "2026-12-24T05:01:20+00:00"}))
    asyncio.run(tg_guard.on_edit(mgr.m, CH_ID, FakeMsg(11532, "Если сделка зайдёт… (исправлено)", edit_date=ed)))
    assert len(mgr.got) == 1
    doc = asyncio.run(mgr.db.signals.find_one({"id": "s1"}))
    assert doc["edits"][0]["text"].endswith("(исправлено)")
    assert asyncio.run(tg_guard.on_edit(mgr.m, CH_ID, FakeMsg(11533, "x"))) is False  # reaction updates (no edit date) are ignored


def test_id_gap_is_detected_and_fetched(mgr, monkeypatch):
    async def no_wait(*a, **kw):
        return None
    monkeypatch.setattr(tg_guard, "GAP_WAIT_S", 0)
    assert tg_guard.seen(mgr.m, CH_ID, 11530) == []
    gap = tg_guard.seen(mgr.m, CH_ID, 11533)
    assert gap == [11531, 11532]
    mgr.m.client.fetch = {11531: FakeMsg(11531, "Торговый сигнал EUR/CHF OTC 08:01 продажа")}
    n = asyncio.run(tg_guard.fill_gap(mgr.m, CH_ID, gap))
    assert n == 1 and mgr.got[0][3]["tg_message_ids"] == [11531]
    assert any("Пропущено сообщение канала id 11531, 11532 — догоняю" in e[1] for e in mgr.events)
    assert any("id 11532 в канале нет" in e[1] for e in mgr.events)


def test_failure_still_writes_a_record(mgr, monkeypatch):
    async def boom(*a, **kw):
        raise KeyError("x")
    monkeypatch.setattr(tg_media, "deliver", boom)
    asyncio.run(mgr.m._deliver_messages([FakeMsg(7, "08:02 открыли перекрытие продажа")], CH_ID))
    assert mgr.got and mgr.got[0][0] == "[Медиа]" and "обработка упала: KeyError" in mgr.got[0][3]["image_error"]


def test_lag_breakdown_separates_trader_and_us():
    tg = datetime(2026, 12, 24, 5, 2, 15, tzinfo=timezone.utc).timestamp()
    lag = tg_guard.lag_note(tg, tg + 2.1, tg + 3.0, 0.4, None, None)
    assert lag["tg_second"] == 15 and lag["arrive_s"] == 2.1 and lag["ours_s"] == 0.9
    assert lag["text"].startswith("⏱ Telegram 08:02:15 (15 с от начала минуты) → дошло до нас через 2.1 с")


# ── the user's metric: won series incl. overlaps ───────────────────────────────────────────────────────────────────────────────

def _sig(at, text, **kw):
    return {"id": f"s{at}", "received_at": datetime(2026, 12, 21, *map(int, at.split(":")), tzinfo=MSK).isoformat(), "text": text, **kw}


def _tr(minute, d, res, kind="virtual", **kw):
    h, m = map(int, minute.split(":"))
    opened = (datetime(2026, 12, 21, h, m, tzinfo=MSK) - timedelta(seconds=0.6)).isoformat()
    base = {"kind": kind, "direction": d, "result": res, "status": "closed", "opened_at": opened}
    if kind == "virtual":
        base.update(strategy="fixed")
    else:
        base.update(account="demo", po_trade_id="po-1")
    return {**base, **kw}


def test_match_five_of_five_with_overlaps():
    sigs = [_sig("15:00:17", "Если сделка зайдёт, 15:01 продадим, если сделка не зайдёт, в 15:01 перекрытие покупка"),
            _sig("15:01:36", "С первого раза", image_count=1, image_caption="С первого раза"),
            _sig("15:01:42", "В 15:01 открыли продажу, если сделка зайдёт, в 15:02 купим, если сделка не зайдёт, в 15:02 перекрытие продажа"),
            _sig("15:02:26", "В 15:02 открыли перекрытие продажи, если сделка зайдёт, в 15:03 ещё раз продадим, если сделка не зайдёт, в 15:03 перекрытие продажа"),
            _sig("15:03:26", "Первое перекрытие", image_count=1, image_caption="Первое перекрытие"),
            _sig("15:03:35", "В 15:03 открыли продажу, если сделка зайдёт, в 15:04 будем покупать, если сделка не зайдёт, в 15:04 перекрытие продажа"),
            _sig("15:04:35", "С первого раза", image_count=1, image_caption="С первого раза"),
            _sig("15:06:29", "На этом закончим, за торговую сессию забрали пять из пяти, четыре чистыми")]
    trades = [_tr("15:01", "put", "loss"), _tr("15:02", "put", "win"), _tr("15:03", "put", "win"),
              _tr("15:01", "put", "loss", kind="pocket"), _tr("15:03", "call", "loss", kind="pocket")]
    m = trader_match.compute(sigs, trades, MSK, "fixed")
    rows = [(r["legs"], r["trader"]) for r in m["rows"]]
    assert rows[0] == (["15:00 ?"], "win") and rows[1] == (["15:01 ↓", "15:02 ↓·п1"], "win") and rows[2][1] == "win"
    assert m["trader_claim"] == {"won": 5, "total": 5} and m["trader_won"] == 3
    v, d = m["accounts"]["virtual"], m["accounts"]["demo"]
    assert (v["won_series_matched"], v["won_series"]) == (2, 3)  # the 15:01 series won on the overlap: counts as matched
    assert (d["won_series_matched"], d["legs_same"]) == (0, 1)
    assert "цель 95%" in trader_match.report_lines(m)[0]


def test_match_ledger_of_1224_production_texts():
    texts = [("08:01:20", "Если сделка зайдёт, в 08:02 будем покупать, если сделка не зайдёт, в 08:02 перекрытие продажа"),
             ("08:02:17", "08:02 открыли перекрытие продажа, если сделка зайдёт, в 08:03 будем покупать, если сделка не зайдёт, 08:03 перекрытие покупка"),
             ("08:03:17", "08:03 открыли перекрытие покупка, если сделка зайдёт, 08:04 купим ещё раз, если сделка не зайдёт, зафиксируем убыток и понаблюдаем"),
             ("08:04:26", "Возврат"),
             ("08:04:35", "08:04 открыл покупку, если сделка зайдёт, 08:05 буду продавать, если сделка не зайдёт, в 08:05 перекрытия покупка"),
             ("08:05:22", "08:05 открыл перекрытие покупка, если сделка зайдёт, в 08:06 снова куплю, если сделка не зайдёт, 08:06 перекрытия покупка"),
             ("08:07:23", "Второе перекрытие"),
             ("08:07:30", "08:07 открыл покупку, если сделка зайдёт, ещё раз куплю в 08:08, если сделка не зайдёт, в 08:08 перекрытие продажа"),
             ("08:16:52", "Стоп торговля")]
    sigs = [{"id": str(i), "received_at": datetime(2026, 12, 24, *map(int, at.split(":")), tzinfo=MSK).isoformat(), "text": t,
             **({"image_count": 1, "image_caption": t} if t in ("Возврат", "Второе перекрытие") else {})} for i, (at, t) in enumerate(texts)]
    m = trader_match.compute(sigs, [], MSK)
    assert [r["trader"] for r in m["rows"]] == ["draw", "win", "loss"]
    assert m["rows"][0]["legs"] == ["08:01 ?", "08:02 ↓·п1", "08:03 ↑·п2"]


def test_describe_lists_raw_fields_of_an_empty_post():
    class Raw(FakeMsg):
        def to_dict(self):
            return {"_": "Message", "id": self.id, "message": "", "entities": [{"_": "MessageEntityCustomEmoji", "offset": 0}],
                    "restriction_reason": [{"_": "RestrictionReason", "platform": "all"}], "media": None, "ttl_period": 0,
                    "reply_markup": {"_": "ReplyInlineMarkup", "rows": [1]}}
    d = tg_rich.describe(Raw(11531))
    assert d["msg_class"] == "Raw" and set(d["raw_fields"]) == {"entities", "restriction_reason", "reply_markup"}
    assert d["raw_fields"]["entities"].startswith("[1] MessageEntityCustomEmoji")


# ── 11531 is a Telegram «rich message» (raw field rich_message: RichMessage blocks, no text, no media; production diagnose 25.12) ──

def plain_t(s):
    return tl("TextPlain", text=s)


def rich_card_1224():
    row = lambda a, b: tl("PageTableRow", cells=[tl("PageTableCell", text=plain_t(a), header=True), tl("PageTableCell", text=tl("TextBold", text=plain_t(b)))])  # noqa: E731
    quote = tl("PageBlockBlockquote", text=tl("TextConcat", texts=[plain_t("Перекрытие всегда открывается с открытием новой минутной свечи, только в случае "
                                                                         "отрицательного результата первоначальной сделки, сумма первоначальной сделки умножается на "),
                                                                 tl("TextBold", text=plain_t("2.5"))]), caption=tl("TextEmpty"))
    table = tl("PageBlockTable", title=tl("TextBold", text=plain_t("Торговый сигнал")),
               rows=[row("Валютная пара", "EUR/CHF OTC"), row("Время", "08:01 мск"), row("Направление", "продажа"), row("Экспирация", "1 минута"),
                     row("Перекрытия", "до 3х")])
    msg = FakeMsg(11531, date=datetime(2026, 12, 24, 5, 0, 22, tzinfo=timezone.utc))
    msg.rich_message = tl("RichMessage", blocks=[table, quote], photos=[], documents=[])
    return msg


def test_rich_message_card_is_read_without_any_ai():
    m = rich_card_1224()
    assert tg_rich.media_class(m) == "RichMessage" and not tg_rich.plain(m)
    info = tg_rich.rich(m)
    assert info["kind"] == "RichMessage" and "Торговый сигнал" in info["text"] and "EUR/CHF OTC" in info["text"]
    c = gt_start.parse(info["text"])
    assert (c["asset"], c["otc"], c["direction"], c["time"], c["expiry"], c["overlaps"], c["multiplier"]) == ("EURCHF", True, "put", "08:01", 60, 3, 2.5)


def test_plan_reply_pulls_the_unrecorded_card_first(mgr):
    card = rich_card_1224()
    plan = FakeMsg(11532, "Если сделка зайдёт, в 08:02 будем покупать, если сделка не зайдёт, в 08:02 перекрытие продажа",
                   date=datetime(2026, 12, 24, 5, 1, 17, tzinfo=timezone.utc))
    plan.reply_to = tl("MessageReplyHeader", reply_to_msg_id=11531)
    mgr.m.client.fetch = {11531: card}
    asyncio.run(mgr.m._handler(types.SimpleNamespace(chat_id=CH_ID, message=plan)))
    assert [g[3]["tg_message_ids"] for g in mgr.got] == [[11531], [11532]]
    card_text, _, card_ts, card_extra = mgr.got[0]
    assert gt_start.parse(card_text)["time"] == "08:01" and card_extra["media_class"] == "RichMessage"
    assert card_ts == datetime(2026, 12, 24, 5, 0, 22, tzinfo=timezone.utc).timestamp()
    assert mgr.got[1][3]["reply_to_msg_id"] == 11531
    assert any("на которое отвечает план id 11532" in e[1] for e in mgr.events)
    asyncio.run(mgr.m._handler(types.SimpleNamespace(chat_id=CH_ID, message=plan)))
    assert len(mgr.got) == 2  # already recorded: neither the card nor the plan is processed twice


def test_1224_rich_card_and_reply_plan_replay(sim, monkeypatch):
    no_history_ticks(sim, monkeypatch)
    text = tg_rich.rich(rich_card_1224())["text"]
    msgs = [SESSION_1224[0], SESSION_1224[1], ('08:00:24', text, {"media_class": "RichMessage", "tg_message_ids": [11531]}),
            ('08:01:20', SESSION_1224[3][1], {"reply_to_msg_id": 11531}), SESSION_1224[4]]
    r = run_session(sim, monkeypatch, msgs, MOVES_1224, "2026-12-24", "08:04")
    card = r.by(text)
    assert "Стартовая карточка «Торговый сигнал»: EURCHF OTC продажа в 08:01" in card["note"] and card["start_card"]["expiry"] == 60, r.dump
    first = sim.po.placed[0]
    assert first["direction"] == "put" and 0.5 <= datetime(2026, 12, 24, 8, 1, tzinfo=MSK).timestamp() - first["at"] <= 1.0
    v = virt(r)
    assert v and v[0]["direction"] == "put"
    plan02 = next(d for d in r.docs.values() if d["text"].startswith("[план 08:02"))
    entry = next(d for d in r.docs.values() if d["text"].startswith("[вход по предупреждению трейдера · 08:01]"))
    # «зайдёт / не зайдёт» = the result of THIS entry (sell 08:01, candle up → lost → overlap sell 08:02)
    assert plan02["decide"]["basis"] in ("po_entry", "po_deal", "po_stream") and plan02["decide"]["branch"] == "loss"
    assert entries(sim)[:2] == [("08:01", "put"), ("08:02", "put")]
    assert r.by(SESSION_1224[3][1])["reply_to_msg_id"] == 11531 and entry["role"] == "first_entry"
