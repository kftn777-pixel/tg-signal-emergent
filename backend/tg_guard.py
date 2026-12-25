"""Nothing a channel posts may get lost: a receipt is written before any download/OCR, every post ends up as a signal record
(also when reading it fails), gaps in a channel's message ids are detected and fetched again, edited posts that were not
readable before are processed, and each message carries a lag breakdown (trader's posting moment vs our own latency)."""
import asyncio
import logging
import time
from datetime import datetime, timezone

log = logging.getLogger("tg_guard")

GAP_MAX = 30            # at most this many missing ids are fetched at once
GAP_WAIT_S = 3.0        # out-of-order updates get this long to arrive on their own before we fetch them
_last: dict = {}        # (uid, chat_id) → highest message id seen
_alerted: dict = {}     # uid → when the «no OpenAI credits» alert was sent
ALERT_EVERY_S = 6 * 3600


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None


def key_of(uid, chat_id, messages, edit: bool = False) -> str:
    first = messages[0]
    base = f"{uid}:{chat_id}:{first.id}"
    if edit:
        ed = getattr(first, "edit_date", None)
        base += f":e{int(ed.timestamp()) if hasattr(ed, 'timestamp') else int(time.time())}"
    return base


async def received(manager, chat_id, messages, key: str, edit: bool = False) -> None:
    """Receipt FIRST (before download / vision / OCR): Telegram date, arrival moment, what kind of post it is."""
    from db import db
    import tg_rich
    first = messages[0]
    tg_ts = first.date.timestamp() if getattr(first, "date", None) else None
    arrived = arrival(manager, chat_id, first.id)
    doc = {"user_id": manager.uid, "chat_id": chat_id, "msg_ids": [m.id for m in messages], "tg_date": _iso(tg_ts), "arrived_at": _iso(arrived),
           "arrive_lag_s": round(arrived - tg_ts, 2) if tg_ts and arrived else None,
           "media": [tg_rich.media_class(getattr(m, "orig", m)) for m in messages], "has_text": any(getattr(m, "raw_text", None) for m in messages),
           "rich": [getattr(m, "rich_kind", "") for m in messages if getattr(m, "rich_kind", "")], "edited": edit, "status": "received"}
    try:
        await db.tg_inbox.update_one({"_id": key}, {"$setOnInsert": doc}, upsert=True)
    except Exception as e:  # noqa: BLE001 — the receipt must never stop the message itself
        log.warning("tg_inbox receipt: %s", type(e).__name__)


async def finished(key: str, **fields) -> None:
    from db import db
    try:
        await db.tg_inbox.update_one({"_id": key}, {"$set": {"done_at": datetime.now(timezone.utc).isoformat(), **fields}})
    except Exception as e:  # noqa: BLE001
        log.warning("tg_inbox finish: %s", type(e).__name__)


def stamp(manager, chat_id, msg_id) -> None:
    arr = getattr(manager, "_arrived", None)
    if arr is None:
        arr = manager._arrived = {}
    arr.setdefault((str(chat_id), msg_id), time.time())
    if len(arr) > 2000:
        for k in list(arr)[:1000]:
            arr.pop(k, None)


def arrival(manager, chat_id, msg_id) -> float:
    return (getattr(manager, "_arrived", None) or {}).get((str(chat_id), msg_id)) or time.time()


def lag_note(tg_ts, arrived, handed, download_s=None, ai_s=None, reader=None, tz="Europe/Moscow") -> dict:
    """«⏱ Telegram 08:00:22 (22 с от начала минуты) → у нас через 2.1 с → скачивание 0.8 с, распознавание 3.2 с → в обработку через 6.3 с»."""
    from zoneinfo import ZoneInfo
    if not tg_ts:
        return {}
    local = datetime.fromtimestamp(tg_ts, ZoneInfo(tz))
    parts = [f"⏱ Telegram {local:%H:%M:%S} ({local.second} с от начала минуты)"]
    if arrived:
        parts.append(f"дошло до нас через {max(0.0, arrived - tg_ts):.1f} с")
    work = []
    if download_s:
        work.append(f"скачивание {download_s:.1f} с")
    if ai_s:
        work.append(f"распознавание {ai_s:.1f} с" + (f" ({reader})" if reader else ""))
    if work:
        parts.append(", ".join(work))
    if handed:
        parts.append(f"в обработку через {max(0.0, handed - tg_ts):.1f} с")
    return {"text": " → ".join(parts), "tg_date": _iso(tg_ts), "tg_second": local.second, "arrive_s": round(arrived - tg_ts, 2) if arrived else None,
            "ours_s": round(handed - (arrived or tg_ts), 2) if handed else None, "download_s": download_s, "ai_s": ai_s, "reader": reader}


async def failed(manager, chat_id, messages, err: str) -> None:
    """Processing crashed before the signal was written: write one anyway, with the error (the post is never invisible)."""
    first = messages[0]
    try:
        await manager.on_message("[Медиа]", chat_id, captured_at=first.date.timestamp() if getattr(first, "date", None) else None,
                                 extra={"tg_message_ids": [m.id for m in messages], "image_status": "error",
                                        "image_error": f"Сообщение получено, обработка упала: {err}"})
    except Exception as e:  # noqa: BLE001
        log.warning("failure record for %s: %s", first.id, type(e).__name__)


# ── Gaps in a channel's message ids ──────────────────────────────────────────────────────────────────────────────────────────

def seen(manager, chat_id, msg_id: int) -> list:
    """Remember the highest id; return the ids skipped between the previous one and this one."""
    k = (manager.uid, str(chat_id))
    last = _last.get(k)
    if last is None or msg_id > last:
        _last[k] = msg_id
    if last is None or msg_id <= last + 1:
        return []
    return list(range(last + 1, msg_id))[-GAP_MAX:]


def known(manager, chat_id, msg_id: int) -> bool:
    return (str(chat_id), msg_id) in (getattr(manager, "_delivered", None) or set())


def mark_delivered(manager, chat_id, messages) -> None:
    d = getattr(manager, "_delivered", None)
    if d is None:
        d = manager._delivered = set()
    for m in messages:
        d.add((str(chat_id), m.id))
    if len(d) > 20000:
        manager._delivered = set(list(d)[-10000:])


async def fill_gap(manager, chat_id, ids: list) -> int:
    """«Пропущено сообщение id N — догоняю»: fetch the missing ids from the channel and process them like new ones."""
    await asyncio.sleep(GAP_WAIT_S)
    ids = [i for i in ids if not known(manager, chat_id, i)]
    if not ids or not manager.client:
        return 0
    await manager._ev("warn", f"Пропущено сообщение канала id {', '.join(map(str, ids[:10]))} — догоняю", f"канал={chat_id}")
    try:
        msgs = await manager.client.get_messages(chat_id, ids=ids)
    except Exception as e:  # noqa: BLE001
        log.warning("gap fetch %s: %s", chat_id, type(e).__name__)
        return 0
    n = 0
    for i, m in zip(ids, msgs or []):
        if m is None:
            await manager._ev("info", f"Сообщения id {i} в канале нет (удалено или служебное)", f"канал={chat_id}")
            continue
        if getattr(m, "action", None) is not None:
            continue
        await manager._deliver_messages([m], chat_id)
        n += 1
    return n


async def catch_up(manager) -> int:
    """Periodic/after-restart check: every post newer than the last id we saw is fetched and processed (claims dedupe)."""
    n = 0
    for chat_id in list(manager.channels):
        last = _last.get((manager.uid, str(chat_id)))
        if not last or not manager.client:
            continue
        try:
            newer = [m async for m in manager.client.iter_messages(chat_id, min_id=last, limit=50)]
        except Exception as e:  # noqa: BLE001
            log.info("catch-up %s: %s", chat_id, type(e).__name__)
            continue
        for m in sorted(newer, key=lambda x: x.id):
            if known(manager, chat_id, m.id) or getattr(m, "action", None) is not None:
                continue
            await manager._ev("warn", f"Догоняю сообщение канала id {m.id}, пришедшее мимо обновлений Telegram", f"канал={chat_id}")
            seen(manager, chat_id, m.id)
            await manager._deliver_messages([m], chat_id)
            n += 1
    return n


# ── Edited posts ─────────────────────────────────────────────────────────────────────────────────────────────────────────────

async def on_edit(manager, chat_id, msg) -> bool:
    """An edit is processed only when the original post was not readable (no record, an error or a bare «[Медиа]»): a card or
    caption added later must not be lost. Edits of posts already understood are recorded on the signal, never traded twice."""
    from db import db
    ed = getattr(msg, "edit_date", None)
    if not ed:
        return False  # reactions / views updates carry no edit date: nothing was edited
    doc = await db.signals.find_one({"user_id": manager.uid, "channel_id": chat_id, "tg_message_ids": msg.id},
                                    {"_id": 0, "id": 1, "status": 1, "text": 1}, sort=[("received_at", -1)])
    text = getattr(msg, "raw_text", None) or ""
    if doc and doc.get("status") != "error" and doc.get("text") not in ("[Медиа]", "[Изображение]", ""):
        stamp_ = ed.isoformat() if hasattr(ed, "isoformat") else str(ed)
        await db.signals.update_one({"id": doc["id"], "edits.edit_date": {"$ne": stamp_}},
                                    {"$push": {"edits": {"edit_date": stamp_, "text": text[:500]}}})
        return False
    await manager._deliver_messages([msg], chat_id, edit=True)
    return True


async def quota_alert(uid: str) -> None:
    """One Telegram alert per 6 h when the vision provider says the key has no credits (OpenAI 429 insufficient_quota)."""
    if time.time() - _alerted.get(uid, 0) < ALERT_EVERY_S:
        return
    _alerted[uid] = time.time()
    try:
        import engine
        await engine.send_tg(uid, "⚠️ Распознавание картинок недоступно: OpenAI отвечает 429 «You have no credits remaining» — у ключа закончились "
                                  "кредиты. Пополните баланс на platform.openai.com → Billing (ключ менять не нужно) или задайте другой провайдер "
                                  "(LLM_PROVIDER / LLM_MODEL / LLM_API_KEY). До этого карточку Goodtrade «Торговый сигнал» бот читает локальным OCR, "
                                  "остальные картинки записываются как «получена, распознавание недоступно».", translate=False)
    except Exception as e:  # noqa: BLE001
        log.warning("quota alert: %s", type(e).__name__)


def reply_id(msg):
    return getattr(getattr(msg, "reply_to", None), "reply_to_msg_id", None)


async def ensure_reply(manager, chat_id, msg) -> bool:
    """A plan posted as a reply («Если сделка зайдёт…» → the card «Торговый сигнал»): if the post it answers has no readable
    record yet, it is fetched and processed FIRST, so the plan branch is decided on that entry."""
    from db import db
    rid = reply_id(msg)
    if not rid or rid >= msg.id or known(manager, chat_id, rid) or not manager.client:
        return False
    doc = await db.signals.find_one({"user_id": manager.uid, "channel_id": chat_id, "tg_message_ids": rid}, {"_id": 0, "status": 1, "text": 1})
    if doc and doc.get("status") != "error" and doc.get("text") not in ("[Медиа]", ""):
        return False
    try:
        got = await manager.client.get_messages(chat_id, ids=[rid])
    except Exception as e:  # noqa: BLE001
        log.warning("reply fetch %s/%s: %s", chat_id, rid, type(e).__name__)
        return False
    m = (got or [None])[0]
    if m is None:
        return False
    await manager._ev("warn", f"Сообщение id {rid}, на которое отвечает план id {msg.id}, не было записано — подтягиваю", f"канал={chat_id}")
    await manager._deliver_messages([m], chat_id)
    return True
