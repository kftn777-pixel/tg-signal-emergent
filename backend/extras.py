from llm_cfg import stt_key
import uuid
import asyncio
from typing import List, Optional, Annotated
import io
import re
import os
from fastapi import Form, File, UploadFile, APIRouter, HTTPException, Depends
from pydantic import BaseModel, Field
from datetime import timedelta
from db import db, iso, now, get_settings, update_settings, get_config
from auth import get_current_user, require_admin
from hub import tg_for
import yt_monitor
import voice

router = APIRouter(prefix="/api")


async def register_channel(cid, title: str, kind: str, link: str = None) -> None:
    fields = {"channel_id": cid, "title": title, "kind": kind}
    if link:
        fields["link"] = link.strip().lower()
    await db.channel_registry.update_one({"channel_id": cid}, {"$set": fields}, upsert=True)


# YouTube
class YtAddIn(BaseModel):
    link: str = Field(min_length=2)
    chat_all: bool = False


class YtTimeRange(BaseModel):
    start: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    end: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class YtItem(BaseModel):
    id: str
    title: str = ""
    url: str
    real: bool = True
    mult: float = Field(1.0, gt=0, le=20)
    chat_all: bool = False
    preset: Optional[dict] = None
    preset_enabled: bool = False
    merge_with: Optional[int] = None
    voice: bool = False
    video: bool = False
    video_rect: Optional[dict] = None
    sequential: bool = False
    priority: str = Field("", pattern="^(|signal|manual)$")
    learn: bool = True
    lang: str = Field("auto", pattern="^(auto|ru-RU|en-US|uk-UA|es-ES|pt-BR|hi-IN)$")
    parse_mode: str = Field("auto", pattern="^(auto|session|ai)$")
    schedule: str = Field("always", pattern="^(always|auto|custom)$")
    hours: List[Annotated[int, Field(ge=0, le=23)]] = []
    days: List[Annotated[int, Field(ge=0, le=6)]] = []
    time_ranges: List[YtTimeRange] = []
    candle_sync: Optional[bool] = None
    reverse_signal: bool = False
    mg_own: Optional[bool] = None
    mg_pct: Optional[float] = Field(None, ge=0.1, le=100)
    mg_mult: Optional[float] = Field(None, ge=1, le=10)
    mg_steps: Optional[int] = Field(None, ge=0, le=15)


class YtListIn(BaseModel):
    channels: List[YtItem]


class VideoRectIn(BaseModel):
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)


async def _save_yt(uid: str, chans: list) -> list:
    old = {c["id"] for c in (await get_settings(uid))["yt_channels"]}
    upd = {"yt_channels": chans}
    if {c["id"] for c in chans} - old:
        upd["yt_cookies_need"] = True
    await update_settings(uid, upd)
    await yt_monitor.sync(yt_monitor.fan_out)
    return chans


@router.get("/youtube/channels")
async def yt_list(u: dict = Depends(get_current_user)):
    s = await get_settings(u["user_id"])
    return [{**c, **yt_monitor.state(c["id"]), "voice_state": voice.browser_state(u["user_id"], c["id"]),
             "lang_auto": await _guess_lang(c)} for c in s["yt_channels"]]


_lang_cache: dict = {}


async def _guess_lang(c: dict) -> str:
    hit = _lang_cache.get(c["id"])
    if hit and hit[0] > now() - timedelta(minutes=30):
        return hit[1]
    rows = await db.signals.find({"channel_id": c["id"], "source": "youtube", "origin": {"$ne": "voice"}, "parsed.report": {"$exists": False},
                                  "parsed.session": {"$exists": False}}, {"_id": 0, "text": 1}).sort("received_at", -1).limit(80).to_list(80)
    title = c.get("title") or ""
    text = " ".join(r["text"] for r in rows) + (" " + title) * 5
    cyr = sum(1 for ch in text if "а" <= ch.lower() <= "я" or ch.lower() == "ё")
    lat = sum(1 for ch in text if "a" <= ch.lower() <= "z")
    lang = "ru-RU" if cyr >= max(lat * 0.4, 1) else "en-US"
    if rows:
        _lang_cache[c["id"]] = (now(), lang)
    return lang


@router.post("/youtube/channels/add")
async def yt_add(body: YtAddIn, u: dict = Depends(get_current_user)):
    try:
        ch = await yt_monitor.resolve_channel(body.link)
    except Exception as e:
        raise HTTPException(400, str(e))
    s = await get_settings(u["user_id"])
    chans = [c for c in s["yt_channels"] if c["id"] != ch["id"]] + [{**ch, "real": True, "mult": 1.0, "chat_all": body.chat_all}]
    await register_channel(ch["id"], ch["title"], "youtube", body.link)
    return {"channels": await _save_yt(u["user_id"], chans), "added": ch}


@router.put("/youtube/channels")
async def yt_put(body: YtListIn, u: dict = Depends(get_current_user)):
    old = {c["id"]: c for c in (await get_settings(u["user_id"]))["yt_channels"]}
    return {"channels": await _save_yt(u["user_id"], [{**old.get(c.id, {}), **c.model_dump(exclude_unset=True)} for c in body.channels])}


@router.put("/youtube/channels/{cid}/video-rect")
async def yt_video_rect(cid: str, body: VideoRectIn, u: dict = Depends(get_current_user)):
    s = await get_settings(u["user_id"])
    chans = s["yt_channels"]
    if not any(c["id"] == cid for c in chans):
        raise HTTPException(404, "YouTube-канал не найден")
    rect = body.model_dump()
    if rect["x"] + rect["w"] > 1 or rect["y"] + rect["h"] > 1:
        raise HTTPException(422, "Рамка выходит за границы видео")
    chans = [{**c, "video_rect": rect} if c["id"] == cid else c for c in chans]
    await _save_yt(u["user_id"], chans)
    return {"video_rect": body.model_dump()}


@router.delete("/youtube/channels/{cid}/video-rect")
async def yt_video_rect_clear(cid: str, u: dict = Depends(get_current_user)):
    s = await get_settings(u["user_id"])
    chans = s["yt_channels"]
    if not any(c["id"] == cid for c in chans):
        raise HTTPException(404, "YouTube-канал не найден")
    chans = [{k: v for k, v in c.items() if k != "video_rect"} if c["id"] == cid else c for c in chans]
    await _save_yt(u["user_id"], chans)
    return {"video_rect": None}


class CookiesIn(BaseModel):
    cookies: str = Field(min_length=20, max_length=200000)


@router.put("/youtube/cookies")
async def yt_cookies(body: CookiesIn, u: dict = Depends(get_current_user)):
    lines = [x for x in body.cookies.splitlines() if x.strip() and not x.startswith("#")]
    if not any("youtube.com" in x and len(x.split("\t")) >= 7 for x in lines):
        raise HTTPException(400, "Это не файл cookies YouTube (нужен формат Netscape cookies.txt)")
    await update_settings(u["user_id"], {"yt_cookies": body.cookies, "yt_cookies_at": iso(), "yt_cookies_src": "file", "yt_cookies_need": False})
    await yt_monitor.sync(yt_monitor.fan_out)
    return {"ok": True, "lines": len(lines)}


@router.delete("/youtube/cookies")
async def yt_cookies_del(u: dict = Depends(get_current_user)):
    await update_settings(u["user_id"], {"yt_cookies": ""})
    return {"ok": True}


async def _my_yt(uid: str, cid: str) -> dict:
    s = await get_settings(uid)
    ch = next((c for c in s["yt_channels"] if c["id"] == cid), None)
    if not ch:
        raise HTTPException(404, "YouTube-канал не найден")
    return ch


class IngestIn(BaseModel):
    channel_id: str
    text: str = Field(min_length=1, max_length=1000)
    interim: bool = False


@router.post("/youtube/voice/ingest")
async def voice_ingest(body: IngestIn, u: dict = Depends(get_current_user)):
    if await __import__("focus").blocks(u["user_id"], body.channel_id):
        return {"paused": True, "note": "Фокус на другом канале"}
    ch = await _my_yt(u["user_id"], body.channel_id)
    if not ch.get("voice"):
        raise HTTPException(400, "Для канала выключен «голос»")
    st = await voice.ingest(u["user_id"], body.channel_id, body.text, ch.get("learn", True), body.interim)
    if ch.get("candle_sync") and not body.interim:
        import ahead_live
        asyncio.create_task(ahead_live.yt_text(u["user_id"], ch, body.text, "voice"))
    return {"detections": st["detections"], "learned": st["learned"]}


WHISPER_JUNK = re.compile(r"^(продолжение следует|субтитры (сделал|создавал|подогнал)|спасибо за просмотр|редактор субтитров|thank you for watching|thanks for watching)|amara\.org|dimatorzok", re.I)
WHISPER_PROMPT = "Прямой эфир трейдера на русском или английском, валютные пары: евро доллар, фунт доллар, OTC."


def _seg(x, k):
    return x.get(k) if isinstance(x, dict) else getattr(x, k, None)


def clean_transcript(r) -> str:
    segs = _seg(r, "segments") or []
    parts = [(_seg(x, "text") or "").strip() for x in segs
             if (_seg(x, "no_speech_prob") or 0) < 0.6 and (_seg(x, "avg_logprob") or 0) > -1.0] if segs else [(_seg(r, "text") or "").strip()]
    text = " ".join(p for p in parts if p).strip()
    low = re.sub(r"[^\w ]", "", text.lower())
    pl = re.sub(r"[^\w ]", "", WHISPER_PROMPT.lower())
    echo = len(low) >= 0.6 * len(pl) and low in pl
    junk_chars = len(low.replace(" ", "")) > 4 and len(set(low.replace(" ", ""))) <= 2
    if not low or WHISPER_JUNK.search(text) or echo or junk_chars:
        return ""
    return text


@router.post("/youtube/voice/audio")
async def voice_audio(channel_id: str = Form(...), lang: str = Form("ru-RU"), file: UploadFile = File(...), u: dict = Depends(get_current_user)):
    if await __import__("focus").blocks(u["user_id"], channel_id):
        return {"paused": True, "note": "Фокус на другом канале"}
    from emergentintegrations.llm.openai import OpenAISpeechToText
    ch = await _my_yt(u["user_id"], channel_id)
    if not ch.get("voice"):
        raise HTTPException(400, "Для канала выключен «голос»")
    data = await file.read()
    if len(data) > 3_000_000:
        raise HTTPException(413, "Слишком большой кусок аудио")
    if len(data) < 2000:
        return {"text": "", "detections": 0}
    buf = io.BytesIO(data)
    ext = (file.filename or "").rsplit(".", 1)[-1].lower()
    buf.name = f"chunk.{ext if ext in ('webm', 'mp3', 'wav', 'm4a', 'mp4', 'ogg') else 'webm'}"
    stt = OpenAISpeechToText(api_key=stt_key())
    try:
        r = await stt.transcribe(file=buf, model="whisper-1", response_format="verbose_json", language=lang.split("-")[0],
                                 prompt=WHISPER_PROMPT, timestamp_granularities=["segment"])
    except Exception as e:
        raise HTTPException(422, f"Распознавание не удалось: {str(e)[:120]}")
    text = clean_transcript(r)
    if not text:
        return {"text": "", "detections": 0}
    before = voice.browser_state(u["user_id"], channel_id).get("detections", 0)
    st = await voice.ingest(u["user_id"], channel_id, text, ch.get("learn", True))
    if ch.get("candle_sync"):
        import ahead_live
        asyncio.create_task(ahead_live.yt_text(u["user_id"], ch, text, "voice"))
    if ch.get("video"):
        import prep
        asyncio.create_task(prep.observe(u["user_id"], channel_id, text))
    return {"text": text, "detections": st["detections"] - before, "total_detections": st["detections"], "learned": st["learned"]}


class FrameIn(BaseModel):
    channel_id: str
    image: str = Field(min_length=100, max_length=2_000_000)


@router.post("/youtube/voice/caption")
async def voice_caption(body: FrameIn, u: dict = Depends(get_current_user)):
    if await __import__("focus").blocks(u["user_id"], body.channel_id):
        return {"paused": True, "note": "Фокус на другом канале"}
    import captions
    ch = await _my_yt(u["user_id"], body.channel_id)
    if not ch.get("voice"):
        raise HTTPException(400, "Для канала выключен «голос»")
    try:
        full = await captions.read_caption(body.image.split(",", 1)[-1])
    except Exception as e:
        raise HTTPException(422, f"Субтитры не прочитаны: {str(e)[:120]}")
    text = captions.new_part((u["user_id"], body.channel_id), full) if full else ""
    if not text:
        return {"text": "", "caption": full, "detections": 0, "new": []}
    st = await voice.ingest(u["user_id"], body.channel_id, text, ch.get("learn", True), caption=True)
    return {"text": text, "caption": full, "detections": st["detections"], "new": []}


@router.post("/youtube/video/frame")
async def video_frame(body: FrameIn, u: dict = Depends(get_current_user)):
    if await __import__("focus").blocks(u["user_id"], body.channel_id):
        return {"paused": True, "note": "Фокус на другом канале"}
    import time
    import video
    from engine import process_voice
    ch = await _my_yt(u["user_id"], body.channel_id)
    if not ch.get("video"):
        raise HTTPException(400, "Для канала выключено «видео»")
    ts = time.time()
    try:
        b64 = body.image.split(",", 1)[-1]
        if ch.get("candle_sync"):
            import ahead_live
            trades, _, ann = await video.read_frame_ahead(b64)
            for a in ann:
                if ahead_live.fresh_text(f"yt:{ch['id']}", a):
                    asyncio.create_task(ahead_live.yt_text(u["user_id"], ch, a, "screen"))
        else:
            trades = await video.read_frame(b64)
    except Exception as e:
        raise HTTPException(422, f"Кадр не прочитан: {str(e)[:120]}")
    fresh = video.new_trades(u["user_id"], body.channel_id, trades)
    from engine import video_trade_in_work
    fresh = [t for t in fresh if not await video_trade_in_work(u["user_id"], body.channel_id, t["asset"], t["direction"])]
    import delay
    import prep
    for t in fresh:
        asyncio.create_task(prep.on_confirm(u["user_id"], body.channel_id, t["direction"]))
        det = {"kind": "open", "asset": t["asset"] if len(t["asset"]) == 6 else None, "otc": t["otc"], "direction": t["direction"],
               "overlap": video.is_overlap(u["user_id"], body.channel_id, t["amount"]), "expiry": t["expiry"]}
        text = f"[видео] {t['asset']}{' OTC' if t['otc'] else ''} {'вверх' if t['direction'] == 'call' else 'вниз'} ${t['amount'] or '?'}"
        asyncio.create_task(process_voice(u["user_id"], body.channel_id, det, ts, text, origin="video",
                                          more={"trader_ts": delay.trader_ts(ts, t), "screen_open": t.get("open_price")}))
    return {"trades": trades, "new": fresh, "ms": int((time.time() - ts) * 1000), **video.state(u["user_id"], body.channel_id),
            "prep": prep.current(u["user_id"], body.channel_id)}


@router.get("/youtube/prep")
async def yt_prep(channel_id: str, u: dict = Depends(get_current_user)):
    import prep
    await _my_yt(u["user_id"], channel_id)
    return {"prep": prep.current(u["user_id"], channel_id), "phrases": await prep.top(u["user_id"], channel_id)}


@router.get("/youtube/dialect")
async def dialect_list(channel_id: str, u: dict = Depends(get_current_user)):
    await _my_yt(u["user_id"], channel_id)
    rows = await db.dialects.find({"channel_id": channel_id, "user_id": u["user_id"]}, {"_id": 0}).sort("created_at", -1).to_list(1000)
    return {"rules": rows, "builtin": len(voice.BUILTIN)}


class RuleIn(BaseModel):
    channel_id: str
    phrase: str = Field(min_length=2, max_length=40)
    meaning: str


@router.post("/youtube/dialect")
async def dialect_add(body: RuleIn, u: dict = Depends(get_current_user)):
    await _my_yt(u["user_id"], body.channel_id)
    m = body.meaning.strip()
    m = m.upper() if voice.PAIR_TOKEN.match(m.upper()) or m.upper() == "OTC" else m.lower()
    if not voice.valid_meaning(m):
        raise HTTPException(400, "Значение: вверх, вниз, вход, перекрытие, пара, стоп, OTC, пара вида EUR/USD или «1 мин» / «30 сек»")
    return await voice.add_rule(body.channel_id, u["user_id"], body.phrase, m, "user")


@router.delete("/youtube/dialect/{rule_id}")
async def dialect_del(rule_id: str, u: dict = Depends(get_current_user)):
    r = await db.dialects.find_one({"id": rule_id, "user_id": u["user_id"]}, {"_id": 0})
    if not r:
        raise HTTPException(404, "Правило не найдено")
    await db.dialects.delete_one({"id": rule_id, "user_id": u["user_id"]})
    voice._rules_cache.pop((r["channel_id"], u["user_id"]), None)
    return {"ok": True}


class VoiceParseIn(BaseModel):
    channel_id: str
    text: str = Field(min_length=1, max_length=2000)
    execute: bool = False


@router.post("/youtube/voice/parse")
async def voice_parse(body: VoiceParseIn, u: dict = Depends(get_current_user)):
    from engine import process_voice
    await _my_yt(u["user_id"], body.channel_id)
    res = voice.analyze(body.text, await voice.get_rules(body.channel_id, u["user_id"]))
    if body.execute and res["detection"]:
        import time as _t
        res["signals"] = await process_voice(u["user_id"], body.channel_id, res["detection"], _t.time(), body.text, force=True)
    return res


# Ratings
def _stats(rows: list) -> dict:
    closed = [r for r in rows if r["status"] == "closed"]
    w = sum(1 for r in closed if r["result"] == "win")
    lo = sum(1 for r in closed if r["result"] == "loss")
    stake = sum(r["amount"] for r in closed) or 1
    profit = sum(r["profit"] or 0 for r in closed)
    return {"trades": len(closed), "wins": w, "losses": lo, "winrate": round(w / (w + lo) * 100, 1) if w + lo else 0.0,
            "roi": round(profit / stake * 100, 1)}


@router.get("/ratings")
async def ratings(u: dict = Depends(get_current_user)):
    rows = await db.trades.find({"kind": "virtual", "strategy": "fixed", "channel_id": {"$ne": None}, "overlap": {"$ne": True}},
                                {"_id": 0, "channel_id": 1, "channel": 1, "status": 1, "result": 1, "amount": 1, "profit": 1, "user_id": 1}).to_list(100000)
    reg = {r["channel_id"]: r async for r in db.channel_registry.find({}, {"_id": 0})}
    by = {}
    for r in rows:
        by.setdefault(r["channel_id"], []).append(r)
    out = []
    for cid, rs in by.items():
        st = _stats(rs)
        if not st["trades"]:
            continue
        info = reg.get(cid, {})
        out.append({"channel_id": cid, "title": info.get("title") or rs[0].get("channel"), "link": info.get("link"),
                    "kind": "youtube" if str(cid).startswith("yt:") else "telegram",
                    "users": len({r["user_id"] for r in rs}), **st})
    from journal import compare_data
    mine = {c["channel_id"]: c for c in (await compare_data(u["user_id"], iso(now() - timedelta(days=90))))["channels"]}
    for x in out:
        m = mine.get(x["channel_id"])
        x["my_accuracy"] = {"reports": m["reports"], "match_rate": m["match_rate"]} if m else None
    out.sort(key=lambda x: (x["trades"] >= 10, x["winrate"], x["roi"]), reverse=True)
    cfg = await get_config()
    by_link = {x["link"]: x for x in out if x.get("link")}
    rec = [{**r, "stats": by_link.get(r["link"].strip().lower())} for r in cfg.get("recommended", [])]
    return {"rating": out, "recommended": rec}


class RecItem(BaseModel):
    kind: str
    title: str
    link: str
    note: str = ""


class RecIn(BaseModel):
    items: List[RecItem]


@router.put("/admin/recommended", dependencies=[Depends(require_admin)])
async def set_recommended(body: RecIn):
    await db.app_config.update_one({"_id": "main"}, {"$set": {"recommended": [i.model_dump() for i in body.items]}}, upsert=True)
    return {"ok": True}


# Support chat & feedback
class MsgIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class FeedbackIn(BaseModel):
    rating: int = Field(ge=1, le=5)
    text: str = Field("", max_length=4000)


async def _notify_admins(text: str) -> None:
    from engine import send_tg
    async for a in db.users.find({"role": "admin"}, {"user_id": 1}):
        await send_tg(a["user_id"], text, translate=False)


async def _add_msg(uid: str, sender: str, text: str) -> dict:
    m = {"id": str(uuid.uuid4()), "user_id": uid, "sender": sender, "text": text.strip(), "created_at": iso(),
         "read_admin": sender == "admin", "read_user": sender == "user"}
    await db.support_messages.insert_one(dict(m))
    return m


@router.get("/support/messages")
async def my_messages(u: dict = Depends(get_current_user)):
    await db.support_messages.update_many({"user_id": u["user_id"], "read_user": False}, {"$set": {"read_user": True}})
    return await db.support_messages.find({"user_id": u["user_id"]}, {"_id": 0}).sort("created_at", 1).to_list(500)


@router.get("/support/unread")
async def my_unread(u: dict = Depends(get_current_user)):
    return {"unread": await db.support_messages.count_documents({"user_id": u["user_id"], "read_user": False})}


@router.post("/support/messages")
async def send_message(body: MsgIn, u: dict = Depends(get_current_user)):
    m = await _add_msg(u["user_id"], "user", body.text)
    asyncio.create_task(_notify_admins(f"💬 Поддержка · {u['email']}:\n{body.text[:500]}"))
    return m


@router.post("/support/feedback")
async def feedback(body: FeedbackIn, u: dict = Depends(get_current_user)):
    await db.feedback.insert_one({"id": str(uuid.uuid4()), "user_id": u["user_id"], "email": u["email"],
                                  "rating": body.rating, "text": body.text.strip(), "created_at": iso()})
    asyncio.create_task(_notify_admins(f"⭐ Отзыв {body.rating}/5 · {u['email']}:\n{body.text[:500]}"))
    return {"ok": True}


@router.get("/admin/support/threads", dependencies=[Depends(require_admin)])
async def threads():
    agg = db.support_messages.aggregate([
        {"$sort": {"created_at": 1}},
        {"$group": {"_id": "$user_id", "last": {"$last": "$text"}, "last_at": {"$last": "$created_at"},
                    "unread": {"$sum": {"$cond": [{"$eq": ["$read_admin", False]}, 1, 0]}}}},
        {"$sort": {"last_at": -1}}])
    out = []
    async for t in agg:
        usr = await db.users.find_one({"user_id": t["_id"]}, {"_id": 0, "email": 1})
        out.append({"user_id": t["_id"], "email": (usr or {}).get("email"), "last": t["last"], "last_at": t["last_at"], "unread": t["unread"]})
    return out


@router.get("/admin/support/{user_id}", dependencies=[Depends(require_admin)])
async def thread(user_id: str):
    await db.support_messages.update_many({"user_id": user_id, "read_admin": False}, {"$set": {"read_admin": True}})
    return await db.support_messages.find({"user_id": user_id}, {"_id": 0}).sort("created_at", 1).to_list(1000)


@router.post("/admin/support/{user_id}", dependencies=[Depends(require_admin)])
async def reply(user_id: str, body: MsgIn):
    if not await db.users.find_one({"user_id": user_id}):
        raise HTTPException(404, "Пользователь не найден")
    return await _add_msg(user_id, "admin", body.text)


@router.get("/admin/feedback", dependencies=[Depends(require_admin)])
async def feedback_list():
    return await db.feedback.find({}, {"_id": 0}).sort("created_at", -1).limit(300).to_list(300)
