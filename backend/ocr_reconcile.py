"""Сверка с OCR для сессионных каналов (Goodtrade).

Во время сессии (после объявления времени сессии и до «Закончим») каждое сообщение канала проходит ещё и через OCR:
скриншоты трейдера читает vision в tg_media.deliver, а текстовое сообщение здесь рендерится в картинку (Pillow) и
читается тем же vision в фоне, с таймаутом. Основной путь (текст ленты) ставит сразу и ничего не ждёт.

Правила сверки (один вход = пара + направление + минута входа внутри сессии = одна ставка):
- текст ленты главнее: OCR только заполняет недостающие поля, а расхождение записывается в заметку;
- вход только из OCR добавляется, если пара и время подходят к сессии и проходят обычные правила опоздания/свечи;
- скрин закрытой сделки и отчёт («С первого раза», время закрытия) никогда не ставка;
- у каждого входа есть заметка audit: какой источник дал какое поле.
"""
import asyncio
import io
import logging
import os
import re
import time
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import get_current_user
from db import db, get_settings, iso, now, update_settings

log = logging.getLogger("ocr_reconcile")
router = APIRouter(prefix="/api/ocr-reconcile")

OCR_TIMEOUT = 30.0
WINDOW_H = 3
LIVE_FRESH_H = 2
BET = ("waiting", "executing", "done")
SRC_RU = {"feed": "лента", "shot": "скрин трейдера", "render": "OCR рендера текста", "session": "пара сессии", "default": "по умолчанию"}
ANNOUNCE_RX = re.compile(r"(\d{1,2})[:.](\d{2})[^.!?\n]{0,60}?сесси|сесси[^.!?\n]{0,60}?(\d{1,2})[:.](\d{2})", re.I)
# The feed gave up only for lack of a field (pair/direction) — OCR may complete it. Any other feed decision stays.
MISSING_RX = re.compile(r"пара ещё не объявлена|Жду недостающую|сообщение не распознано|^Не сигнал$|команды входа нет", re.I)
_TASKS: set = set()
_LOCKS: dict = {}


# ── Setting ───────────────────────────────────────────────────────────────────────────────────────────────────

def is_goodtrade(ch) -> bool:
    title = str((ch or {}).get("title") or "").lower().replace(" ", "")
    return "goodtrade" in title or "гудтрейд" in title


def session_like(ch) -> bool:
    import recon
    return bool(ch) and (ch.get("parse_mode") == "session" or recon.candle_sync(ch) or bool(ch.get("session_auto")) or is_goodtrade(ch))


def enabled(ch) -> bool:
    """Per-channel switch `ocr_reconcile`: unset = ON for Goodtrade, OFF for other channels; only session channels."""
    if not ch or str(ch.get("id", "")).startswith("yt:"):
        return False
    v = ch.get("ocr_reconcile")
    on = bool(v) if v is not None else is_goodtrade(ch)
    return on and session_like(ch)


async def enabled_for(uid: str, chat_id) -> bool:
    import engine
    return enabled(engine.channel_meta(await get_settings(uid), chat_id))


def channel_key(ch, chat_id) -> str:
    return str((ch or {}).get("merge_with") or chat_id)


class SetIn(BaseModel):
    on: Optional[bool] = None


def view(ch) -> dict:
    return {"id": ch["id"], "ocr_reconcile": ch.get("ocr_reconcile"), "enabled": enabled(ch), "default": is_goodtrade(ch), "session_channel": session_like(ch)}


@router.get("/{cid}")
async def get_setting(cid: int, u: dict = Depends(get_current_user)):
    ch = next((c for c in (await get_settings(u["user_id"]))["tg_channels"] if c["id"] == cid), None)
    if not ch:
        raise HTTPException(404, "Канал не найден")
    return view(ch)


@router.put("/{cid}")
async def put_setting(cid: int, body: SetIn, u: dict = Depends(get_current_user)):
    """`on`: true/false is stored as is (false must survive the round trip); null = back to the default."""
    chans = (await get_settings(u["user_id"]))["tg_channels"]
    ch = next((c for c in chans if c["id"] == cid), None)
    if not ch:
        raise HTTPException(404, "Канал не найден")
    ch["ocr_reconcile"] = body.on
    await update_settings(u["user_id"], {"tg_channels": chans})
    return view(ch)


# ── Session window ────────────────────────────────────────────────────────────────────────────────────────────

def _tz(s: dict) -> ZoneInfo:
    return ZoneInfo(s.get("signal_tz") or "Europe/Moscow")


async def note_window(uid: str, chkey: str, text: str, s: dict) -> None:
    """«В 15:00 мск проведем торговую сессию» opens the window; «Закончим на сегодня» closes it."""
    from session_parser import END
    t = " ".join(str(text or "").split())
    wid = f"{uid}:{chkey}"
    if END.search(t):
        await db.ocr_windows.update_one({"_id": wid}, {"$set": {"until": time.time(), "closed_at": iso()}})
        return
    m = ANNOUNCE_RX.search(t)
    if m:
        hh, mm = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
    else:
        # «В 16:00 МСК продолжим работу» — the same start announcement without the word «сессия»
        from session_parser import announce_time
        at = announce_time(t)
        if not at:
            return
        hh, mm = at.split(":")
    if int(hh) > 23 or int(mm) > 59:
        return
    local = datetime.fromtimestamp(time.time(), _tz(s))
    at = local.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
    if (at - local).total_seconds() < -WINDOW_H * 3600:
        at += timedelta(days=1)
    await db.ocr_windows.update_one({"_id": wid}, {"$set": {"user_id": uid, "channel_key": chkey, "opened_at": time.time(),
                                                            "session_at": at.timestamp(), "until": at.timestamp() + WINDOW_H * 3600,
                                                            "announced": t[:200]}}, upsert=True)


async def live_session(uid: str, chkey: str) -> dict | None:
    return await db.channel_sessions.find_one({"user_id": uid, "channel_key": chkey, "asset": {"$nin": [None, ""]},
                                               "updated_at": {"$gte": iso(now() - timedelta(hours=LIVE_FRESH_H))}}, {"_id": 0})


async def window_active(uid: str, chkey: str) -> bool:
    if await live_session(uid, chkey):
        return True
    w = await db.ocr_windows.find_one({"_id": f"{uid}:{chkey}"}, {"_id": 0})
    return bool(w) and w.get("opened_at", 0) <= time.time() <= w.get("until", 0)


# ── Rendering a text message (cheap local copy, Pillow) ──────────────────────────────────────────────────────

FONTS = ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans.ttf",
         "/usr/share/fonts/TTF/DejaVuSans.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf")


def _font(size: int):
    from PIL import ImageFont
    for path in FONTS:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _wrap(draw, text: str, font, width: int) -> list:
    out = []
    for para in str(text or "").split("\n"):
        line = ""
        for word in para.split(" "):
            cand = f"{line} {word}".strip()
            if line and draw.textlength(cand, font=font) > width:
                out.append(line)
                line = word
            else:
                line = cand
        out.append(line)
    return out


def render_message(title: str, text: str, context: list | None = None, posted: str = "") -> bytes:
    """A Telegram-like card of the message (reply quote, text, preview/buttons) as PNG."""
    from PIL import Image, ImageDraw
    width, pad = 1080, 36
    font, small = _font(34), _font(26)
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    head = [f"{title}  {posted}".strip()]
    quote = [x for c in (context or []) for x in _wrap(probe, c, small, width - 3 * pad)]
    body = _wrap(probe, text, font, width - 2 * pad)
    height = pad * 3 + 34 * len(head) + 32 * len(quote) + 44 * len(body) + (pad if quote else 0)
    im = Image.new("RGB", (width, max(160, height)), (24, 33, 45))
    d = ImageDraw.Draw(im)
    y = pad
    for line in head:
        d.text((pad, y), line, font=small, fill=(110, 180, 255))
        y += 34
    if quote:
        top = y + 6
        for line in quote:
            d.text((pad * 2, y + 6), line, font=small, fill=(170, 180, 190))
            y += 32
        d.rectangle((pad, top, pad + 5, y + 6), fill=(110, 180, 255))
        y += pad
    y += 10
    for line in body:
        d.text((pad, y), line, font=font, fill=(240, 240, 240))
        y += 44
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


async def render_png(title: str, text: str, context: list, posted: str) -> bytes:
    return await asyncio.to_thread(render_message, title, text, context, posted)


async def read_png(png: bytes) -> dict:
    from tg_media import read_images
    return await read_images([png], "(картинка — копия текстового сообщения канала; перепиши текст дословно)", focus=True)


async def message_context(messages: list) -> list:
    """What a screenshot of the message would also show: the quoted message, link preview, button labels."""
    out = []
    for m in messages[:1]:
        try:
            if getattr(m, "reply_to", None) and hasattr(m, "get_reply_message"):
                r = await asyncio.wait_for(m.get_reply_message(), 5)
                txt = getattr(r, "raw_text", None) or getattr(r, "message", None) if r else None
                if txt:
                    out.append("↪ " + str(txt)[:300])
        except Exception as e:  # noqa: BLE001 — context is optional
            log.info("reply context: %s", type(e).__name__)
        page = getattr(getattr(m, "media", None), "webpage", None)
        if page:
            out.append(" ".join(str(getattr(page, k, "") or "") for k in ("title", "description")).strip()[:300])
        for row in getattr(getattr(m, "reply_markup", None), "rows", None) or []:
            out.append(" | ".join(str(getattr(b, "text", "")) for b in getattr(row, "buttons", []))[:200])
    return [x for x in out if x]


# ── OCR result → entry fields ─────────────────────────────────────────────────────────────────────────────────

def ocr_fields(out: dict, s: dict, text_only: bool = False) -> dict:
    """`text_only`: the image is our own rendering of a text message — only what its text states counts
    (no vision guess of a direction, an entry time there is not a closed-trade marker)."""
    import engine
    from session_parser import parse_report, parse_session
    from tg_media import parse_goodtrade_card
    txt = "\n".join(str(out.get(k) or "") for k in ("signal_text", "visible_text")).strip()
    flat = " ".join(txt.split())
    card = parse_goodtrade_card(txt)
    sp = parse_session(flat) or {}
    pf = engine._partial_fields(flat)
    raw = re.sub(r"(?:[_\s/]*(?:OTC|ОТС))$", "", str(out.get("asset") or "").strip().upper(), flags=re.I).replace("/", "")
    asset = next((a for a in (engine.alias_asset(raw) if raw else None, card.get("asset"), pf.get("asset"), sp.get("asset")) if a and engine.known_asset(a)), None)
    otc = bool(out.get("otc") is True or card.get("otc") or pf.get("otc") or sp.get("otc") or re.search(r"OTC|ОТС", str(out.get("asset") or ""), re.I))
    opened = sp.get("direction") if sp.get("type") == "open" else None
    vision_dir = str(out.get("direction") or "").lower()
    guess = (pf.get("direction") if not re.search(r"если|в\s+случае", flat, re.I) else None) if text_only else (vision_dir if vision_dir in ("call", "put") else None)
    direction = opened or card.get("direction") or guess
    entry = sp.get("time") or card.get("entry_time") or str(out.get("entry_time") or "")[:5] or (None if sp else pf.get("entry_time"))
    if entry and not re.fullmatch(r"\d{1,2}:\d{2}", entry):
        entry = None
    expiry = sp.get("expiry") or card.get("expiry_seconds") or out.get("expiry_seconds") or pf.get("expiry_seconds")
    f = {"asset": asset, "otc": otc, "direction": direction, "entry_time": entry, "expiry_seconds": int(expiry) if expiry else None,
         "text": txt[:600], "plan_win": sp.get("plan_win"), "plan_loss": sp.get("plan_loss"), "overlap": bool(sp.get("overlap"))}
    f["report"] = parse_report(flat) if not opened else None
    f["closed"] = bool(engine.CLOSED_SHOT_RX.search(txt)) or bool(not text_only and entry and engine.closed_trade_shot(
        {"image_entry_time": entry, "image_expiry_seconds": f["expiry_seconds"]}, s))
    return f


def text_fields(text: str) -> dict:
    """Deterministic fields of the feed text itself (caption for media messages)."""
    import engine
    from session_parser import parse_session
    flat = " ".join(str(text or "").split())
    sp = parse_session(flat) or {}
    pf = engine._partial_fields(flat)
    f = {"asset": pf.get("asset") or sp.get("asset"), "otc": bool(pf.get("otc") or sp.get("otc")), "entry_time": sp.get("time") if sp else pf.get("entry_time"),
         "expiry_seconds": sp.get("expiry") or pf.get("expiry_seconds"), "sp": sp}
    f["direction"] = sp.get("direction") if sp.get("type") == "open" else (None if sp.get("type") == "plan" else pf.get("direction"))
    return f


def caption_direction(caption: str) -> str | None:
    """Entry direction the caption states itself («открыл продажу»): beats the direction vision read on the screenshot."""
    from session_parser import parse_session
    sp = parse_session(" ".join(str(caption or "").split())) or {}
    return sp.get("direction") if sp.get("type") == "open" and not sp.get("implied") else None


# ── Ledger & audit ────────────────────────────────────────────────────────────────────────────────────────────

def minute_of(sig: dict, s: dict) -> str:
    p = sig.get("parsed") or {}
    tf = text_fields(sig.get("image_caption") if sig.get("image_status") else sig.get("text"))
    m = tf.get("entry_time") or sig.get("image_entry_time") or p.get("entry_time")
    if m and re.fullmatch(r"\d{1,2}:\d{2}", str(m)):
        hh, mm = str(m).split(":")
        return f"{int(hh):02d}:{mm}"
    try:
        return datetime.fromisoformat(sig["received_at"]).astimezone(_tz(s)).strftime("%H:%M")
    except (KeyError, ValueError, TypeError):
        return datetime.fromtimestamp(time.time(), _tz(s)).strftime("%H:%M")


def entry_key(uid: str, chkey: str, s: dict, asset: str, direction: str, minute: str) -> str:
    day = datetime.fromtimestamp(time.time(), _tz(s)).strftime("%Y%m%d")
    return f"{uid}:{chkey}:{day}{minute.replace(':', '')}:{asset}:{direction}"


async def audit(sig_id: str, fields: dict | None = None, source: str | None = None, note: str | None = None, key: str | None = None) -> None:
    upd: dict = {}
    if fields:
        upd["$set"] = {f"audit.fields.{k}": v for k, v in fields.items()}
    if key:
        upd.setdefault("$set", {})["audit.key"] = key
    if source:
        upd["$addToSet"] = {"audit.sources": source}
    if note:
        upd["$push"] = {"audit.notes": note}
    if upd:
        await db.signals.update_one({"id": sig_id}, upd)


async def ledger(key: str, uid: str, chkey: str, sig: dict, source: str, fields: dict, bet: bool) -> dict:
    """One document per entry; the first bet owns it, every other source is listed on it."""
    doc = await db.entry_ledger.find_one({"_id": key})
    src = {"source": source, "signal_id": sig["id"], "at": iso(), "fields": {k: v for k, v in fields.items() if k in ("asset", "direction", "entry_time", "expiry_seconds")}}
    if not doc:
        await db.entry_ledger.update_one({"_id": key}, {"$setOnInsert": {"user_id": uid, "channel_key": chkey, "session_id": sig.get("session_id"),
                                                                         "signal_id": sig["id"] if bet else None, "created_at": iso()},
                                                         "$push": {"sources": src}}, upsert=True)
    else:
        upd = {"$push": {"sources": src}}
        if bet and not doc.get("signal_id"):
            upd["$set"] = {"signal_id": sig["id"]}
        await db.entry_ledger.update_one({"_id": key}, upd)
    return await db.entry_ledger.find_one({"_id": key}) or {}


def field_sources(sig: dict) -> dict:
    """Which source gave each field of the entry the feed path produced."""
    p = sig.get("parsed") or {}
    tf = text_fields(sig.get("image_caption") if sig.get("image_status") else sig.get("text"))
    shot = sig.get("image_status") == "read"
    pair = sig.get("image_pair") or {}
    out = {}
    if p.get("asset"):
        out["asset"] = SRC_RU["feed"] if tf.get("asset") == p["asset"] else SRC_RU["shot"] if shot and pair.get("asset") == p["asset"] and not sig.get("pair_note") \
            else SRC_RU["session"]
    d = p.get("signal_direction") or p.get("direction")
    if d:
        out["direction"] = SRC_RU["feed"] if tf.get("direction") == d else SRC_RU["shot"] if shot and sig.get("image_direction") == d else "разбор ленты"
    m = tf.get("entry_time") or (sig.get("image_entry_time") if shot else None)
    out["time"] = (SRC_RU["feed"] if tf.get("entry_time") else SRC_RU["shot"]) if m else "время получения"
    out["expiry"] = SRC_RU["feed"] if tf.get("expiry_seconds") else SRC_RU["shot"] if shot and sig.get("image_expiry_seconds") else SRC_RU["default"]
    return out


async def record_feed(uid: str, ch: dict, s: dict, sig: dict) -> None:
    """Feed path finished (text + the trader's screenshot read in deliver): put its entry in the ledger with an audit note."""
    chkey = channel_key(ch, sig["channel_id"])
    p = sig.get("parsed") or {}
    shot = sig.get("image_status") == "read"
    if sig.get("ocr_conflict"):
        await audit(sig["id"], note=sig["ocr_conflict"])
    rep = p.get("report") or (sig.get("status") == "ignored" and "закрытой сделки" in str(sig.get("note") or ""))
    if rep:
        await audit(sig["id"], source=SRC_RU["shot"] if shot else SRC_RU["feed"], note="отчёт / скрин закрытой сделки — не ставка")
        return
    if sig.get("status") not in BET or not p.get("is_signal") or not p.get("asset"):
        return
    direction = p.get("signal_direction") or p.get("direction")
    minute = minute_of(sig, s)
    key = entry_key(uid, chkey, s, p["asset"], direction, minute)
    src = "shot" if shot and not text_fields(sig.get("image_caption")).get("direction") else "feed"
    doc = await ledger(key, uid, chkey, sig, src, {"asset": p["asset"], "direction": direction, "entry_time": minute,
                                                   "expiry_seconds": p.get("expiry_seconds")}, bet=True)
    await audit(sig["id"], fields=field_sources(sig), source=SRC_RU[src], key=f"{p['asset']} {direction} {minute}")
    if shot:
        await audit(sig["id"], source=SRC_RU["shot"])
    if doc.get("signal_id") and doc["signal_id"] != sig["id"]:
        await audit(sig["id"], note=f"тот же вход уже есть у сигнала {doc['signal_id'][:8]}")


# ── Reconcile one OCR reading against the feed ────────────────────────────────────────────────────────────────

async def reconcile(uid: str, chat_id, sig_id: str, source: str, f: dict, captured_at: float | None) -> dict:
    """OCR reading `f` (from ocr_fields) of the message whose feed result is signal `sig_id`."""
    import engine
    s0 = await get_settings(uid)
    ch = engine.channel_meta(s0, chat_id)
    s = engine.effective(s0, ch)
    chkey = channel_key(ch, chat_id)
    label = SRC_RU[source]
    sig = await db.signals.find_one({"id": sig_id}, {"_id": 0})
    if not sig:
        return {"action": "none", "why": "нет сигнала ленты"}

    async def done(action: str, note: str, **kw) -> dict:
        await audit(sig_id, source=label, note=f"{label}: {note}")
        return {"action": action, "note": note, **kw}

    if f.get("closed") or f.get("report"):
        return await done("report", "отчёт / закрытая сделка — не ставка")
    tf = text_fields(sig.get("image_caption") if sig.get("image_status") else sig.get("text"))
    p = sig.get("parsed") or {}
    feed_dir = p.get("signal_direction") or p.get("direction") if p.get("is_signal") else None
    feed_dir = feed_dir or tf.get("direction") or (p.get("partial") or {}).get("direction")
    direction = feed_dir or f.get("direction")
    if direction not in ("call", "put"):
        return await done("none", "команды входа нет")
    conflicts = []
    if f.get("direction") and feed_dir and f["direction"] != feed_dir:
        conflicts.append(f"направление: OCR {f['direction']} ≠ лента {feed_dir} — оставлено из ленты")
    live = await live_session(uid, chkey)
    feed_asset = p.get("asset") if p.get("is_signal") else None
    feed_asset = feed_asset or tf.get("asset") or (p.get("partial") or {}).get("asset")
    if f.get("asset") and feed_asset and f["asset"] != feed_asset:
        conflicts.append(f"пара: OCR {f['asset']} ≠ лента {feed_asset} — оставлено из ленты")
    feed_min = tf.get("entry_time")
    if f.get("entry_time") and feed_min and f["entry_time"] != feed_min:
        conflicts.append(f"время: OCR {f['entry_time']} ≠ лента {feed_min} — оставлено из ленты")
    for c in conflicts:
        await audit(sig_id, note=f"{label}: {c}")

    if sig.get("status") in BET and p.get("is_signal"):
        minute = minute_of(sig, s)
        key = entry_key(uid, chkey, s, p["asset"], feed_dir or direction, minute)
        await ledger(key, uid, chkey, sig, source, f, bet=False)
        return await done("duplicate", f"тот же вход уже из ленты ({p['asset']} {feed_dir} {minute}) — одна ставка", conflicts=conflicts)
    note = str(sig.get("note") or "")
    if sig.get("status") not in ("ignored", "parsing", "error") or (note and not MISSING_RX.search(note)):
        return await done("kept", f"лента уже решила («{note[:80]}») — OCR решение не меняет", conflicts=conflicts)

    # The feed lacked a field: fill only the missing ones, and only if they fit the session
    if not await window_active(uid, chkey):
        return await done("rejected", "вне окна сессии — OCR вход не добавлен")
    sess_asset = (live or {}).get("asset")
    ctx_asset = feed_asset or sess_asset
    if f.get("asset") and ctx_asset and f["asset"] != ctx_asset:
        # OCR read another pair: its other fields do not belong to this session either
        return await done("rejected", f"пара OCR {f['asset']} ≠ пара сессии {ctx_asset} — вход не добавлен")
    asset, otc, asset_src = feed_asset, bool(tf.get("otc")), "feed"
    if not asset:
        if f.get("asset"):
            asset, otc, asset_src = f["asset"], bool(f.get("otc")), source
        elif sess_asset:
            asset, otc, asset_src = sess_asset, bool(live.get("otc")), "session"
    elif sess_asset and asset != sess_asset:
        return await done("rejected", f"пара {asset} ≠ пара сессии {sess_asset} — вход не добавлен")
    if not asset:
        return await done("rejected", "пары нет ни в ленте, ни в OCR, ни в сессии")
    minute = feed_min or f.get("entry_time")
    min_src = ("feed" if feed_min else source) if minute else "received"
    if minute:
        late_m = engine._late_s(s, minute)
        if late_m < -1800 or late_m > 1800:
            return await done("rejected", f"время {minute} не подходит к сессии")
    max_delay = engine.MAX_DELAY_IMAGE if source == "shot" else engine.MAX_DELAY
    sp = dict(tf.get("sp") or {})
    if not sp.get("plan_win") and not sp.get("plan_loss") and (f.get("plan_win") or f.get("plan_loss")):
        sp.update(plan_win=f.get("plan_win"), plan_loss=f.get("plan_loss"))
    sp.update(type="open", direction=direction, time=minute, overlap=bool(sp.get("overlap") or f.get("overlap")),
              expiry=sp.get("expiry") or f.get("expiry_seconds"))
    delay = time.time() - captured_at if captured_at else 0
    if delay > max_delay and not engine.entry_is_pending(minute, s["signal_tz"]) and not engine.plan_ahead(sp, s):
        return await done("rejected", f"опоздание {int(delay)} с (> {max_delay}) — вход не добавлен")
    async with _LOCKS.setdefault(f"{uid}:{chkey}", asyncio.Lock()):
        # one fill at a time per channel: the dedupe checks and the bet's claim of the candle must not interleave
        return await _fill(uid, sig, sig_id, ch, s, chkey, source, f, tf, sp, live, asset, otc, asset_src, direction, feed_dir,
                           minute, min_src, conflicts, done)


async def _fill(uid, sig, sig_id, ch, s, chkey, source, f, tf, sp, live, asset, otc, asset_src, direction, feed_dir, minute, min_src, conflicts, done) -> dict:
    import engine
    label = SRC_RU[source]
    live = await live_session(uid, chkey) or live
    sess_asset = (live or {}).get("asset")
    day = datetime.fromtimestamp(time.time(), _tz(s)).strftime("%Y%m%d")
    m_now = minute or datetime.fromtimestamp(time.time(), _tz(s)).strftime("%H:%M")
    if live and live.get("asset") == asset and ((live.get("executed") or {}).get(day + m_now.replace(":", "")) == direction):
        return await done("duplicate", f"вход {asset} {direction} {m_now} уже исполнен — одна ставка")
    key = entry_key(uid, chkey, s, asset, direction, m_now)
    prior = await db.entry_ledger.find_one({"_id": key})
    if prior and prior.get("signal_id"):
        return await done("duplicate", f"вход {asset} {direction} {m_now} уже есть (сигнал {prior['signal_id'][:8]}) — одна ставка")
    if not sess_asset or asset_src == source:
        await engine.ensure_pair(uid, sig, ch, asset, otc)
    engine._clear_partial(uid, sig, ch)
    filled = [k for k, src in (("пара", asset_src), ("направление", "feed" if feed_dir else source), ("время", min_src)) if src == source]
    await engine.set_signal(sig_id, status="parsing", ocr_fill={"source": source, "fields": filled, "at": iso()})
    r = await engine.handle_session(uid, {**sig, "status": "parsing"}, sp, s, ch)
    fresh = await db.signals.find_one({"id": sig_id}, {"_id": 0}) or {}
    bet = fresh.get("status") in BET and (fresh.get("parsed") or {}).get("is_signal")
    await ledger(key, uid, chkey, fresh or sig, source, {**f, "asset": asset, "direction": direction, "entry_time": m_now}, bet=bool(bet))
    fields = {"asset": SRC_RU.get(asset_src, asset_src), "direction": SRC_RU["feed"] if feed_dir else label,
              "time": SRC_RU.get(min_src, "время получения"), "expiry": SRC_RU["feed"] if tf.get("expiry_seconds") else label if f.get("expiry_seconds") else SRC_RU["default"]}
    await audit(sig_id, fields=fields, source=SRC_RU["feed"], key=f"{asset} {direction} {m_now}")
    what = "дополнил " + ", ".join(filled) if filled and feed_dir else "вход только из OCR"
    return await done("added" if bet else "plan" if r.get("plan_only") else "rejected", f"{what} → {r.get('status')}: {str(r.get('note') or fresh.get('note') or '')[:90]}", conflicts=conflicts, result=r)


# ── Background pipeline after the feed path ───────────────────────────────────────────────────────────────────

def spawn(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _TASKS.add(task)

    def _done(t):
        _TASKS.discard(t)
        if not t.cancelled() and t.exception():
            log.warning("ocr reconcile task failed: %r", t.exception())
    task.add_done_callback(_done)
    return task


async def drain() -> None:
    while _TASKS:
        await asyncio.gather(*list(_TASKS), return_exceptions=True)


async def feed_signal(uid: str, chat_id, ids: list) -> dict | None:
    if not ids:
        return None
    return await db.signals.find_one({"user_id": uid, "channel_id": chat_id, "tg_message_ids": ids[0]}, {"_id": 0}, sort=[("received_at", -1)])


def after_feed(uid: str, chat_id, messages: list, text: str, captured_at: float | None, extra: dict) -> asyncio.Task:
    """Called by tg_media.deliver right after the feed path; returns at once, everything runs in the background."""
    return spawn(_after(uid, chat_id, messages, text, captured_at, dict(extra or {})))


async def _after(uid: str, chat_id, messages: list, text: str, captured_at: float | None, extra: dict) -> dict:
    import engine
    s0 = await get_settings(uid)
    ch = engine.channel_meta(s0, chat_id)
    if not enabled(ch):
        return {"action": "off"}
    s = engine.effective(s0, ch)
    chkey = channel_key(ch, chat_id)
    await note_window(uid, chkey, extra.get("image_caption") or text, s)
    if not await window_active(uid, chkey):
        return {"action": "outside"}
    ids = extra.get("tg_message_ids") or [getattr(m, "id", None) for m in messages]
    sig = await feed_signal(uid, chat_id, ids)
    if not sig:
        return {"action": "none"}
    await record_feed(uid, ch, s, sig)
    if extra.get("image_count") or extra.get("audio_count") or extra.get("other_docs") or not str(text or "").strip():
        return {"action": "fed"}
    started = time.time()
    try:
        context = await message_context(messages)
        posted = datetime.fromtimestamp(captured_at, _tz(s)).strftime("%H:%M:%S") if captured_at else ""
        png = await render_png(ch.get("title") or str(chat_id), text, context, posted)
        out = await asyncio.wait_for(read_png(png), OCR_TIMEOUT)
    except asyncio.TimeoutError:
        await audit(sig["id"], note=f"{SRC_RU['render']}: нет ответа за {int(OCR_TIMEOUT)} с — лента не задерживалась")
        return {"action": "timeout"}
    except Exception as e:  # noqa: BLE001 — the OCR stream never breaks the feed
        log.warning("render OCR failed for %s: %s", chat_id, type(e).__name__)
        await audit(sig["id"], note=f"{SRC_RU['render']}: ошибка {type(e).__name__}")
        return {"action": "error"}
    await db.signals.update_one({"id": sig["id"]}, {"$set": {"ocr_render": {"text": str(out.get("signal_text") or out.get("visible_text") or "")[:600],
                                                                           "seconds": round(time.time() - started, 1)}}})
    return await reconcile(uid, chat_id, sig["id"], "render", ocr_fields(out, s, text_only=True), captured_at)
