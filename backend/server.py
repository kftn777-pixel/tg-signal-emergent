import asyncio
import uuid
import logging
import os
import re
from contextlib import suppress
from datetime import timedelta
from typing import Optional, List, Dict, Annotated
from fastapi import FastAPI, APIRouter, HTTPException, Query, Depends
from starlette.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from db import db, client, get_settings, update_settings, ensure_virtual_accounts, get_config, now, iso, STRATEGIES
from auth import router as auth_router, get_current_user, require_admin, seed_admin, public_user, _parse_dt, ensure_ref_codes
from reports import report_loop
from optimizer import autotune_loop as optimizer_autotune_loop
from billing import router as billing_router, poller, methods, cryptopay_secret
from hub import tg_for, po_for, set_message_handler, all_managers
import engine
import yt_monitor
from extras import router as extras_router, register_channel
from optimizer import router as optimizer_router
from journal import router as journal_router
from volatility import router as volatility_router, zone_loop, sample_loop
from special import router as special_router
import elog
import cluster

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

INDEXES = {
    "wallet_requests": [IndexModel([("expires_at", ASCENDING)], name="expires", expireAfterSeconds=0),
                        IndexModel([("id", ASCENDING)], name="id", unique=True)],
    "phrases": [IndexModel([("user_id", ASCENDING), ("channel_id", ASCENDING), ("phrase", ASCENDING)], name="phrase", unique=True),
                IndexModel([("user_id", ASCENDING), ("channel_id", ASCENDING), ("hits", ASCENDING)], name="hits")],
    "users": [IndexModel([("email", ASCENDING)], name="email", unique=True),
              IndexModel([("user_id", ASCENDING)], name="user_id", unique=True)],
    "login_attempts": [IndexModel([("identifier", ASCENDING)], name="identifier")],
    "signals": [IndexModel([("id", ASCENDING)], name="id", unique=True),
                IndexModel([("user_id", ASCENDING), ("received_at", DESCENDING)], name="user_received")],
    "trades": [IndexModel([("id", ASCENDING)], name="id", unique=True),
               IndexModel([("user_id", ASCENDING), ("kind", ASCENDING), ("opened_at", DESCENDING)], name="user_kind_opened"),
               IndexModel([("status", ASCENDING)], name="status")],
    "virtual_accounts": [IndexModel([("user_id", ASCENDING), ("strategy", ASCENDING)], name="user_strategy", unique=True)],
    "session_log": [IndexModel([("user_id", ASCENDING), ("started_at", DESCENDING)], name="user_started")],
    "dialects": [IndexModel([("channel_id", ASCENDING), ("user_id", ASCENDING), ("phrase", ASCENDING)], name="channel_user_phrase")],
    "orders": [IndexModel([("order_id", ASCENDING)], name="order_id", unique=True),
               IndexModel([("status", ASCENDING), ("method", ASCENDING)], name="status_method")],
    "po_candles": [IndexModel([("asset", ASCENDING), ("ts", ASCENDING)], name="asset_ts")],
}

SECRET_FIELDS = ["tg_api_hash", "tg_session", "tg_bot_token", "po_ssid_demo", "po_ssid_real", "yt_cookies", "yt_ext_token_hash"]

app = FastAPI()
ALLOWED_ORIGINS = [x.strip().rstrip("/") for x in os.environ["CORS_ORIGINS"].split(",") if x.strip() and x.strip() != "*"]
api = APIRouter(prefix="/api")
admin = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])

set_message_handler(engine.process_signal)


class TradeWindow(BaseModel):
    start: str = Field(..., pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    end: str = Field(..., pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


class SettingsIn(BaseModel):
    strategy: Optional[str] = None
    trade_windows_on: Optional[bool] = None
    trade_windows: Optional[list[TradeWindow]] = Field(None, max_length=5)
    fixed_amount: Optional[float] = Field(None, ge=1)
    percent: Optional[float] = Field(None, gt=0, le=100)
    mg_base: Optional[float] = Field(None, ge=1)
    mg_multiplier: Optional[float] = Field(None, ge=1)
    mg_max_steps: Optional[int] = Field(None, ge=0, le=10)
    max_trades_per_day: Optional[int] = Field(None, ge=1)
    max_daily_loss: Optional[float] = Field(None, ge=0)
    max_overlaps: Optional[int] = Field(None, ge=0, le=10)
    notify_pocket: Optional[bool] = None
    notify_virtual: Optional[bool] = None
    auto_disable_wr: Optional[float] = Field(None, ge=0, le=100)
    sequential: Optional[bool] = None
    auto_disable_manual: Optional[bool] = None
    morning_advice: Optional[bool] = None
    advice_hour: Optional[int] = Field(None, ge=0, le=23)
    charts_every_h: Optional[float] = Field(None, ge=0, le=48)
    vol_filter: Optional[bool] = None
    red_skip: Optional[bool] = None
    vol_stop_otc: Optional[bool] = None
    vol_stop_otc_level: Optional[float] = Field(None, ge=0, le=100)
    vol_reverse: Optional[bool] = None
    auto_disable_min: Optional[int] = Field(None, ge=5, le=500)
    daily_report: Optional[bool] = None
    report_hour: Optional[int] = Field(None, ge=0, le=23)
    recon_report: Optional[bool] = None
    session_report: Optional[bool] = None
    default_expiry: Optional[int] = Field(None, ge=5)
    priority: Optional[str] = Field(None, pattern="^(signal|manual)$")
    manual_stop_losses: Optional[int] = Field(None, ge=0, le=20)
    max_loss_streak: Optional[int] = Field(None, ge=0, le=20)
    loss_block_hours: Optional[float] = Field(None, ge=0.25, le=168)
    signal_tz: Optional[str] = None
    virtual_start_balance: Optional[float] = Field(None, ge=1)
    virtual_payout: Optional[int] = Field(None, ge=1, le=100)
    po_ssid_demo: Optional[str] = None
    po_ssid_real: Optional[str] = None
    po_dual: Optional[bool] = None


class TgKeysIn(BaseModel):
    api_id: str
    api_hash: str = ""
    phone: str = ""


class VerifyIn(BaseModel):
    code: str = ""
    password: str = ""


class TimeRange(BaseModel):
    start: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    end: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class ChannelItem(BaseModel):
    id: int
    title: str = ""
    real: bool = True
    bot_listen: bool = False
    session_auto: bool = False
    sequential: bool = False
    mult: float = Field(1.0, gt=0, le=20)
    preset: Optional[dict] = None
    preset_enabled: bool = False
    parse_mode: str = Field("auto", pattern="^(auto|session|ai)$")
    priority: str = Field("", pattern="^(|signal|manual)$")
    schedule: str = Field("always", pattern="^(always|auto|custom)$")
    hours: List[Annotated[int, Field(ge=0, le=23)]] = []
    days: List[Annotated[int, Field(ge=0, le=6)]] = []
    time_ranges: List[TimeRange] = []
    candle_sync: Optional[bool] = None
    exp_override: Optional[bool] = None
    exp_override_s: Optional[int] = Field(None, ge=5, le=14400)
    entry_delay: Optional[bool] = None
    entry_delay_s: Optional[int] = Field(None, ge=1, le=600)
    snap_guard: Optional[bool] = None
    snap_threshold: Optional[int] = Field(None, ge=30, le=95)
    reverse_signal: bool = False
    mg_own: Optional[bool] = None
    mg_pct: Optional[float] = Field(None, ge=0.1, le=100)
    mg_mult: Optional[float] = Field(None, ge=1, le=10)
    mg_steps: Optional[int] = Field(None, ge=0, le=15)


class ChannelsIn(BaseModel):
    channels: List[ChannelItem]


class LinkIn(BaseModel):
    link: str = Field(min_length=2)


class ToggleIn(BaseModel):
    enabled: bool


class BlockBypassIn(BaseModel):
    all: Optional[bool] = None
    focus: Optional[bool] = None
    channel_pause: Optional[bool] = None
    schedule: Optional[bool] = None
    loss_streak: Optional[bool] = None
    daily_limits: Optional[bool] = None
    volatility: Optional[bool] = None
    red_zone: Optional[bool] = None
    snapshot: Optional[bool] = None


class AccountIn(BaseModel):
    account: str


class TestSignalIn(BaseModel):
    text: str = Field(min_length=1)


class PlanIn(BaseModel):
    title: str
    days: int = Field(ge=1)
    price: float = Field(gt=0)


class ConfigIn(BaseModel):
    plans: Optional[Dict[str, PlanIn]] = None
    trial_days: Optional[int] = Field(None, ge=0, le=60)
    trc20_wallet: Optional[str] = None
    referral_days: Optional[int] = Field(None, ge=0, le=90)


class ExtendIn(BaseModel):
    days: int


def public_settings(s: dict) -> dict:
    out = {k: v for k, v in s.items() if k not in SECRET_FIELDS}
    out["po_accounts"] = [{k: v for k, v in a.items() if k != "ssid"} for a in s.get("po_accounts", [])]
    for k in SECRET_FIELDS:
        out[f"has_{k}"] = bool(s.get(k))
    return out


def uid_of(u: dict) -> str:
    return u["user_id"]


@api.get("/volatility/otc-level")
async def volatility_otc_level(u: dict = Depends(get_current_user)):
    """Auto level for the OTC trade stop: highest BBW of the last 30 days of virtual OTC trades' 90th percentile."""
    uid = uid_of(u)
    rows = await db.trades.find({"user_id": uid, "kind": "virtual", "status": "closed", "vol": {"$ne": None},
                                 "asset": {"$regex": "_otc$"}, "opened_at": {"$gte": iso(now() - timedelta(days=30))}},
                                {"_id": 0, "vol": 1, "result": 1}).sort("opened_at", 1).to_list(20000)
    vals = sorted(r["vol"]["bbw"] for r in rows if (r.get("vol") or {}).get("bbw"))
    if len(vals) < 20:
        return {"level": None, "n": len(vals), "reason": "Мало данных: нужно хотя бы 20 сделок по OTC-парам за 30 дней"}
    import volatility
    from statistics import median
    learned = volatility.learn(rows)
    learned_thr = learned.get("threshold") or {}
    lvl = round(learned_thr["value"], 3) if learned_thr.get("indicator") == "bbw" else round(vals[int(0.9 * (len(vals) - 1))], 3)
    basis = "history_loss" if learned_thr.get("indicator") == "bbw" else "p90"
    above = [r for r in rows if (r.get("vol") or {}).get("bbw") is not None and r["vol"]["bbw"] >= lvl]
    below = [r for r in rows if (r.get("vol") or {}).get("bbw") is not None and r["vol"]["bbw"] < lvl]
    wr = lambda rs: round(sum(r["result"] == "win" for r in rs) / len(rs) * 100, 1) if rs else None
    return {"level": lvl, "n": len(vals), "median": round(median(vals), 3), "p90": round(vals[int(0.9 * (len(vals) - 1))], 3), "basis": basis,
            "wr_above": wr(above), "wr_below": wr(below),
            "share_above": round(len(above) / len(vals) * 100, 1)}


@api.get("/")
async def root():
    return {"message": "ok"}


@api.get("/status")
async def status(u: dict = Depends(get_current_user)):
    uid = uid_of(u)
    s = await get_settings(uid)
    tg, po = tg_for(uid), po_for(uid)
    bal = None
    if po.connected:
        with suppress(Exception):
            bal = await po.balance()
    return {
        "telegram": {"authorized": tg.authorized, **tg.pending_info(), "session_error": None if tg.authorized else (tg.error or s.get("tg_session_error") or None),
                     "user": (tg.me.first_name or tg.me.username) if tg.me else None, "channels": s["tg_channels"]},
        "pocket": {"connected": po.connected, "connecting": po.connecting, "account": po.account or s["po_account"],
                   "is_demo": po.is_demo, "balance": bal, "error": po.error,
                   "dual": bool(s.get("po_dual")), "real_feed": __import__("recon").real_feed_view(uid)},
        "auto_trade": s["auto_trade"], "strategy": s["strategy"], "user": public_user(u),
        "loss_block": engine.block_active(s), "daily_block": await engine.daily_guard(uid, s), "trade_bypass": {**{k: False for k in engine.BYPASS_KEYS}, **(s.get("trade_bypass") or {})}, "limits_reset_at": s.get("limits_reset_at"), "ssid_health": __import__("watch").ssid_view(s), "trade_channels": [{"id": str(c["id"]), "title": c.get("title")} for c in s["tg_channels"] + s.get("yt_channels", []) + s.get("own_channels", [])],
    }


@api.get("/settings")
async def read_settings(u: dict = Depends(get_current_user)):
    s = await get_settings(uid_of(u))
    from assistant import interval_recommendations
    return {**public_settings(s), "interval_recommendations": await interval_recommendations(uid_of(u))}


@api.put("/settings")
async def write_settings(body: SettingsIn, u: dict = Depends(get_current_user)):
    uid = uid_of(u)
    fields = body.model_dump(exclude_none=True)
    if "strategy" in fields and fields["strategy"] not in STRATEGIES:
        raise HTTPException(400, "Неизвестная стратегия")
    if "strategy" in fields:
        fields["real_mg_step"] = 0
    if "po_ssid_demo" in fields or "po_ssid_real" in fields:
        from po_client import fix_ssid
        for k in ("po_ssid_demo", "po_ssid_real"):
            if fields.get(k):
                try:
                    fields[k] = fix_ssid(fields[k])
                except ValueError as e:
                    raise HTTPException(400, str(e))
        po_for(uid).error = None
        import watch
        fields.update(watch.on_ssid_saved(await get_settings(uid), fields))
    await update_settings(uid, fields)
    if fields.get("po_dual") or (fields.get("po_ssid_real") and (await get_settings(uid)).get("po_dual")):
        import recon
        await recon.real_feed(uid, force=True)
    return public_settings(await get_settings(uid))


# Telegram
async def _tg_keys(uid: str, body: TgKeysIn):
    s = await get_settings(uid)
    api_hash = body.api_hash.strip() or s["tg_api_hash"]
    if not body.api_id.strip() or not api_hash:
        raise HTTPException(400, "Укажите API ID и API Hash")
    if not body.api_id.strip().isdigit():
        raise HTTPException(400, "API ID должен состоять только из цифр")
    await update_settings(uid, {"tg_api_id": body.api_id.strip(), "tg_api_hash": api_hash,
                                "tg_phone": body.phone.strip() or s["tg_phone"]})
    return body.api_id.strip(), api_hash


@api.post("/telegram/send-code")
async def tg_send_code(body: TgKeysIn, u: dict = Depends(get_current_user)):
    api_id, api_hash = await _tg_keys(uid_of(u), body)
    if not body.phone.strip():
        raise HTTPException(400, "Укажите номер телефона")
    try:
        via = await tg_for(uid_of(u)).send_code(api_id, api_hash, body.phone.strip())
    except Exception as e:
        raise HTTPException(400, f"Не удалось отправить код: {e}")
    return {"ok": True, "code_via": via}


@api.post("/telegram/resend-code")
async def tg_resend(u: dict = Depends(get_current_user)):
    try:
        return {"ok": True, "code_via": await tg_for(uid_of(u)).resend_code()}
    except Exception as e:
        raise HTTPException(400, str(e))


@api.post("/telegram/qr-start")
async def tg_qr(body: TgKeysIn, u: dict = Depends(get_current_user)):
    api_id, api_hash = await _tg_keys(uid_of(u), body)
    try:
        await tg_for(uid_of(u)).qr_start(api_id, api_hash)
    except Exception as e:
        raise HTTPException(400, f"Не удалось создать QR-код: {e}")
    return {"ok": True}


@api.post("/telegram/verify")
async def tg_verify(body: VerifyIn, u: dict = Depends(get_current_user)):
    try:
        ok = await tg_for(uid_of(u)).verify(body.code, body.password)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": ok, "need_password": not ok}


@api.post("/telegram/cancel")
async def tg_cancel(u: dict = Depends(get_current_user)):
    await tg_for(uid_of(u)).cancel()
    return {"ok": True}


@api.get("/telegram/dialogs")
async def tg_dialogs(u: dict = Depends(get_current_user)):
    tg = tg_for(uid_of(u))
    if not tg.authorized:
        raise HTTPException(400, "Telegram не подключен")
    try:
        return await tg.guarded(tg.dialogs)
    except Exception as e:
        raise HTTPException(400, f"Не удалось получить каналы: {e}")


async def _save_channels(uid: str, channels: list) -> list:
    await update_settings(uid, {"tg_channels": channels})
    tg = tg_for(uid)
    tg.channels = {c["id"] for c in channels}
    if tg.authorized:
        asyncio.create_task(tg.replay_recent())
    return channels


@api.put("/telegram/channels")
async def tg_channels(body: ChannelsIn, u: dict = Depends(get_current_user)):
    old = {c["id"]: c for c in (await get_settings(uid_of(u)))["tg_channels"]}
    chans = [{**c.model_dump(), **old.get(c.id, {}), **c.model_dump(exclude_unset=True)} for c in body.channels]
    for c in chans:
        c["title"] = c.get("title") or str(c["id"])
    for c in chans:
        await register_channel(c["id"], c["title"], "telegram")
    return {"channels": await _save_channels(uid_of(u), chans)}


@api.post("/telegram/channels/add")
async def tg_add_channel(body: LinkIn, u: dict = Depends(get_current_user)):
    uid = uid_of(u)
    tg = tg_for(uid)
    if not tg.authorized:
        raise HTTPException(400, "Telegram не подключен")
    try:
        ch = await tg.guarded(lambda: tg.resolve(body.link))
    except Exception as e:
        raise HTTPException(400, f"Канал не найден: {e}")
    s = await get_settings(uid)
    chans = [c for c in s["tg_channels"] if c["id"] != ch["id"]] + [{**ch, "real": True, "mult": 1.0}]
    await register_channel(ch["id"], ch["title"], "telegram", body.link)
    return {"channels": await _save_channels(uid, chans), "added": ch}


@api.get("/telegram/history")
async def tg_history(chat_id: int, limit: int = Query(100, ge=1, le=500), u: dict = Depends(get_current_user)):
    tg = tg_for(uid_of(u))
    if not tg.authorized:
        raise HTTPException(400, "Telegram не подключен")

    async def fetch():
        out = []
        async for m in tg.client.iter_messages(chat_id, limit=limit):
            if m.raw_text:
                out.append({"date": m.date.isoformat(), "text": m.raw_text})
        return out
    try:
        return await tg.guarded(fetch)
    except Exception as e:
        raise HTTPException(400, f"Не удалось прочитать историю: {e}")


@api.get("/telegram/analyze")
async def tg_analyze(chat_id: int, u: dict = Depends(get_current_user)):
    from collections import Counter
    from zoneinfo import ZoneInfo
    from session_parser import parse_session
    msgs = await tg_history(chat_id, 300, u)
    s = await get_settings(uid_of(u))
    tz = ZoneInfo(s["signal_tz"])
    types, examples, hours = Counter(), {}, Counter()
    for m in msgs:
        r = parse_session(m["text"])
        t = (r or {}).get("type") or "other"
        types[t] += 1
        examples.setdefault(t, m["text"][:160])
        if t == "pair":
            from datetime import datetime as _dt
            hours[_dt.fromisoformat(m["date"]).astimezone(tz).hour] += 1
    total = sum(types.values()) or 1
    session_share = (types["open"] + types["pair"] + types["plan"]) / total
    return {"total": total, "types": dict(types), "examples": examples,
            "session_hours": sorted(hours, key=lambda h: -hours[h])[:4],
            "suggested_mode": "session" if session_share >= 0.2 else "auto", "session_share": round(session_share * 100, 1)}


@api.get("/telegram/diagnose")
async def tg_diagnose(chat_id: int, message_id: Optional[int] = Query(None, ge=1, le=2147483647), u: dict = Depends(get_current_user)):
    """Read-only inspection. Never submit the message to the trade engine."""
    from tg_rich import message_text, describe
    from goodtrade import parse_table
    uid = uid_of(u)
    title = next((c.get("title", "") for c in (await get_settings(uid))["tg_channels"] if c["id"] == chat_id), "")
    from signal_parser import quick_parse, wide_pair, DIR_WORD, expiry_from_text
    tg = tg_for(uid_of(u))
    if not tg.authorized:
        raise HTTPException(400, "Telegram не подключен")

    async def fetch():
        from tg_media import classify, is_web_preview, is_sticker, is_gif, is_video, is_video_note, is_voice, is_audio, is_photo, is_image_doc
        out = []
        opts = {"ids": [message_id]} if message_id else {"limit": 50}
        async for m in tg.client.iter_messages(chat_id, **opts):
            if not m or not getattr(m, "date", None) or (message_id and m.id != message_id):
                continue
            text = message_text(m)
            info = describe(m)
            buttons = bool(getattr(m, "reply_markup", None))
            page = getattr(getattr(m, "media", None), "webpage", None)
            if is_photo(m) or is_image_doc(m):
                kind = "фото"
            elif is_sticker(m):
                kind = "стикер"
            elif is_gif(m):
                kind = "gif"
            elif is_video_note(m):
                kind = "видеокружность"
            elif is_video(m):
                kind = "видео"
            elif is_voice(m) or is_audio(m):
                kind = "аудио"
            elif page:
                kind = "ссылка с превью"
            elif getattr(m, "document", None):
                kind = "файл"
            else:
                kind = ""
            if info["rich"]:
                kind = "RichMessage" + (" + " + kind if kind else "")
            issue = None
            try:
                q = parse_table(title, text, {}, expiry_from_text) or (quick_parse(text) if text else None)
            except ValueError as exc:
                issue, q = str(exc), None
            if issue:
                verdict, reason = "НЕ ДОЧИТАН", issue
            elif q:
                verdict, reason = "СИГНАЛ", f"{q['asset']} {'OTC' if q.get('otc') else ''} · {q['direction']} · вход {q.get('entry_time') or '—'} · экспирация {q.get('expiry_seconds') or '—'} с"
            elif text and DIR_WORD.search(text) and (wide_pair(text) or kind):
                verdict, reason = "НЕ ДОЧИТАН", "текст не разобран — нужен ИИ/память канала"
            elif info["rich"]:
                verdict, reason = "НЕ ДОЧИТАН", "RichMessage без полной команды"
            elif kind:
                verdict, reason = "МЕДИА", "читается через зрение/транскрипцию при доставке"
            else:
                verdict, reason = "НЕ СИГНАЛ", "нет пары и направления"
            out.append({"date": m.date.isoformat(), "id": m.id, "kind": kind, "buttons": buttons, **info,
                        "text": str(text)[:500], "verdict": verdict, "reason": reason})
        return out
    try:
        msgs = await tg.guarded(fetch)
    except Exception as e:
        raise HTTPException(400, f"Не удалось прочитать сообщения: {e}")
    if message_id:
        previous = await db.signals.find_one(
            {"user_id": uid, "channel_id": chat_id, "tg_message_ids": message_id},
            {"_id": 0, "status": 1, "note": 1, "image_status": 1, "image_note": 1, "received_at": 1},
            sort=[("received_at", -1)])
        claimed = await db.tg_deliveries.find_one({"_id": f"{uid}:{chat_id}:{message_id}"}, {"_id": 1})
    counts = {"СИГНАЛ": 0, "НЕ ДОЧИТАН": 0, "МЕДИА": 0, "НЕ СИГНАЛ": 0}
    for m in msgs:
        counts[m["verdict"]] = counts.get(m["verdict"], 0) + 1
    return {"messages": msgs, "counts": counts, "message_id": message_id,
            "previous": previous if message_id else None, "claimed": bool(message_id and claimed)}


@api.post("/telegram/logout")
async def tg_logout(u: dict = Depends(get_current_user)):
    await tg_for(uid_of(u)).logout()
    await update_settings(uid_of(u), {"tg_session": ""})
    return {"ok": True}


class BotTokenIn(BaseModel):
    token: str = Field("", max_length=60)


@api.post("/telegram/bot-token")
async def tg_bot_token(body: BotTokenIn, u: dict = Depends(get_current_user)):
    """Save (or clear) the backup relay bot token; token stays in settings, never in the frontend."""
    uid = uid_of(u)
    token = body.token.strip()
    if token and not re.fullmatch(r"\d{6,}:[A-Za-z0-9_-]{20,}", token):
        raise HTTPException(400, "Токен бота выглядит неправильно — скопируйте его из @BotFather целиком")
    if token:
        import tg_backup
        info = await tg_backup.bot_info(token)
        if not info:
            raise HTTPException(400, "Telegram не принял этот токен — проверьте его у @BotFather")
        await update_settings(uid, {"tg_bot_token": token})
        return {"ok": True, "bot_username": info.get("username")}
    await update_settings(uid, {"tg_bot_token": ""})
    return {"ok": True}


@api.get("/telegram/bot-token")
async def tg_bot_token_get(u: dict = Depends(get_current_user)):
    s = await get_settings(uid_of(u))
    import tg_backup
    token = s.get("tg_bot_token") or ""
    info = await tg_backup.bot_info(token) if token else None
    return {"saved": bool(token), "bot_username": (info or {}).get("username"),
            "listening": sorted({str(c["id"]) for c in s.get("tg_channels", []) if c.get("bot_listen")})}


# Pocket Option
@api.post("/pocket/connect")
async def po_connect(body: AccountIn, u: dict = Depends(get_current_user)):
    uid = uid_of(u)
    if body.account not in ("demo", "real"):
        raise HTTPException(400, "account: demo | real")
    s = await get_settings(uid)
    ssid = s["po_ssid_demo"] if body.account == "demo" else s["po_ssid_real"]
    if not ssid:
        raise HTTPException(400, "Сначала сохраните SSID для этого счёта")
    po = po_for(uid)
    try:
        await po.connect(ssid, body.account)
    except Exception as e:
        raise HTTPException(400, f"Не удалось подключиться к Pocket Option: {po.error or e}")
    await update_settings(uid, {"po_account": body.account, "po_autoconnect": True})
    return {"ok": True, "is_demo": po.is_demo, "balance": await po.balance()}


@api.post("/pocket/disconnect")
async def po_disconnect(u: dict = Depends(get_current_user)):
    await po_for(uid_of(u)).disconnect()
    await update_settings(uid_of(u), {"po_autoconnect": False})
    return {"ok": True}


async def _close_test(uid: str, po, tid: str, rid: str) -> None:
    try:
        r = await po.check_win(tid, 150)
        from trade_reconcile import settlement
        t = await db.trades.find_one({"user_id": uid, "id": rid}, {"_id": 0})
        verified = settlement(r, t) if t else None
        if not verified:
            await db.trades.update_one({"user_id": uid, "id": rid}, {"$set": {"status": "reconciling", "recovery": {
                "state": "pending", "at": iso(), "reason": "Неполный результат брокера"}}})
            return
        await db.trades.update_one({"user_id": uid, "id": rid}, {"$set": {**verified, "closed_at": iso()}})
    except Exception as e:
        await db.trades.update_one({"id": rid}, {"$set": {"status": "error", "error": str(e)[:300], "closed_at": iso()}})


@api.post("/pocket/test-trade")
async def po_test_trade(u: dict = Depends(get_current_user)):
    uid = uid_of(u)
    po = po_for(uid)
    if not po.connected:
        raise HTTPException(400, "Pocket Option не подключён")
    from placement_gate import lock
    async with lock(uid):
        if ((await get_settings(uid)).get("recovery_running_until") or "") > iso():
            raise HTTPException(409, "Идёт восстановление торговли — дождитесь сверки")
        try:
            tid = await po.place("EURUSD_otc", "call", 100, 60)
        except Exception as e:
            raise HTTPException(400, f"Pocket Option отклонил ставку: {e}")
        rec = {"id": str(uuid.uuid4()), "user_id": uid, "kind": "test", "account": po.account, "po_identity": getattr(po, "identity", None), "asset": "EURUSD_otc", "direction": "call",
               "amount": 100, "expiry_seconds": 60, "po_trade_id": tid, "status": "open", "result": None, "profit": None, "opened_at": iso(), "closed_at": None}
        await db.trades.insert_one(dict(rec))
    asyncio.create_task(_close_test(uid, po, tid, rec["id"]))
    return {"ok": True, "trade_id": tid, "account": po.account}


@api.post("/reports/charts-now")
async def charts_now(u: dict = Depends(get_current_user)):
    import watch
    if not tg_for(uid_of(u)).authorized:
        raise HTTPException(400, "Telegram не подключён")
    n = await watch.send_charts(uid_of(u))
    await update_settings(uid_of(u), {"last_charts_at": iso()})
    return {"ok": True, "sent": n}


@api.post("/bot/reset-limits")
async def bot_reset_limits(u: dict = Depends(get_current_user)):
    """Manual restart: daily trade/loss limits are counted from now; auto-trading is switched on. Channel pauses stay."""
    uid = uid_of(u)
    await update_settings(uid, {"limits_reset_at": iso(), "auto_trade": True})
    return {"ok": True, "daily_block": await engine.daily_guard(uid, await get_settings(uid))}


class UnlockIn(BaseModel):
    channel_id: Optional[str] = None


@api.post("/bot/unlock")
async def bot_unlock(body: UnlockIn, u: dict = Depends(get_current_user)):
    uid = uid_of(u)
    s = await get_settings(uid)
    since, t = dict(s.get("streak_since") or {}), iso()
    if body.channel_id:
        b = engine.block_active(s)
        since[body.channel_id] = t
        upd = {"streak_since": since}
        if b:
            upd["loss_block"] = {**b, "unlocked": sorted({*b.get("unlocked", []), body.channel_id})}
        await update_settings(uid, upd)
    else:
        for c in s["tg_channels"] + s.get("yt_channels", []):
            since[str(c["id"])] = t
        await update_settings(uid, {"loss_block": None, "streak_since": since})
    return {"ok": True, "loss_block": engine.block_active(await get_settings(uid))}


@api.post("/bot/auto-trade")
async def bot_toggle(body: ToggleIn, u: dict = Depends(get_current_user)):
    await update_settings(uid_of(u), {"auto_trade": body.enabled})
    return {"auto_trade": body.enabled}


@api.put("/bot/block-bypasses")
async def block_bypasses(body: BlockBypassIn, u: dict = Depends(get_current_user)):
    uid = uid_of(u)
    current = {**{k: False for k in engine.BYPASS_KEYS}, **(await get_settings(uid)).get("trade_bypass", {})}
    fields = body.model_dump(exclude_none=True)
    if "all" in fields:
        current.update({k: fields["all"] for k in engine.BYPASS_KEYS})
    current.update({k: bool(v) for k, v in fields.items() if k in engine.BYPASS_KEYS})
    await update_settings(uid, {"trade_bypass": current})
    await elog.event(uid, "pocket", "warn" if any(current.values()) else "info", "Настройки блокировок входящих сделок изменены", ", ".join(k for k, v in current.items() if v) or "все блокировки включены")
    return {"trade_bypass": current, "all": engine.all_bypasses({"trade_bypass": current})}


@api.post("/bot/force-start")
async def bot_force_start(u: dict = Depends(get_current_user)):
    """Quick unblock: clear every signal block and enable trading for all channels.
    No broker reconciliation — just remove obstacles and go."""
    from recovery import enable
    uid = uid_of(u)
    s = await get_settings(uid)
    # Refuse if reconciliation is currently running
    if (s.get("recovery_running_until") or "") > iso():
        raise HTTPException(409, "Дождитесь окончания сверки с брокером")
    counts = {}
    # Content filters are blocks too: a 100% unlock turns them off for real placements.
    filter_keys = [k for k in ("vol_filter", "red_skip") if s.get(k)]
    channels_off_guard = []
    for key in ("tg_channels", "yt_channels", "own_channels"):
        for c in s.get(key, []):
            if c.get("snap_guard") or (c.get("schedule") or "always") != "always":
                channels_off_guard.append(str(c["id"]))
    await enable(uid, counts)
    fields = {}
    if filter_keys:
        fields.update({k: False for k in filter_keys})
    if channels_off_guard:
        for key in ("tg_channels", "yt_channels", "own_channels"):
            chans = (await get_settings(uid)).get(key, [])
            changed = False
            for c in chans:
                if str(c["id"]) in channels_off_guard and (c.get("snap_guard") or (c.get("schedule") or "always") != "always"):
                    c.pop("snap_guard", None)
                    c["schedule"], c["hours"], c["days"], c["time_ranges"] = "always", [], [], []
                    changed = True
            if changed:
                fields[key] = chans
    if fields:
        await update_settings(uid, fields)
        if "tg_channels" in fields:
            tg_for(uid).channels = {c["id"] for c in fields["tg_channels"]}
    removed = ["блокировка серии проигрышей", "дневные лимиты", "пауза каналов", "фокус"] + \
        ["фильтр волатильности" if "vol_filter" in filter_keys else None, "пропуск красной зоны" if "red_skip" in filter_keys else None,
         f"снимок графика / расписание у {len(channels_off_guard)} кан." if channels_off_guard else None]
    from elog import event as elog_event
    await elog_event(uid, "pocket", "warn", "Быстрый запуск торговли: все блокировки сняты",
                     f"Каналы: {counts.get('channels_enabled')}, спецпроекты: {counts.get('projects_enabled')}, фильтры: {len(filter_keys) + len(channels_off_guard)}")
    fresh = await get_settings(uid)
    return {
        "ok": True,
        "auto_trade": fresh.get("auto_trade"),
        "loss_block": engine.block_active(fresh),
        "channels_enabled": counts.get("channels_enabled", 0),
        "projects_enabled": counts.get("projects_enabled", 0),
        "removed": [x for x in removed if x],
    }


# Signals & trades
class OverrideIn(BaseModel):
    chat_id: str
    action: str = Field(pattern="^(force|cancel)$")
    direction: Optional[str] = Field(None, pattern="^(call|put)$")


@api.post("/bot/plan-override")
async def bot_plan_override(body: OverrideIn, u: dict = Depends(get_current_user)):
    """Force (pick direction) or cancel the upcoming plan entry before the 1-s decision window."""
    r = await engine.plan_override(uid_of(u), body.chat_id, body.action, body.direction)
    if not r.get("ok"):
        raise HTTPException(409, r.get("error", "Не удалось изменить вход"))
    return r


class SessionStartIn(BaseModel):
    chat_id: str
    direction: str = Field(pattern="^(call|put)$")
    asset: Optional[str] = Field(None, max_length=20)
    entry_time: Optional[str] = Field(None, pattern="^\\d{1,2}[:.]\\d{2}$")
    expiry_seconds: Optional[int] = Field(None, ge=5, le=14400)
    amount: Optional[float] = Field(None, ge=1, le=100000)
    otc: Optional[bool] = None


@api.post("/bot/session-start")
async def bot_session_start(body: SessionStartIn, u: dict = Depends(get_current_user)):
    """Manually launch the session's first trade for a channel."""
    r = await engine.start_session_trade(uid_of(u), body.chat_id, body.direction, body.asset, body.entry_time,
                                     body.expiry_seconds, body.amount, body.otc)
    if not r.get("ok"):
        raise HTTPException(409, r.get("error", "Не удалось запустить сделку"))
    return r


@api.get("/bot/session-preview")
async def bot_session_preview(chat_id: str, u: dict = Depends(get_current_user)):
    uid = uid_of(u)
    s = await get_settings(uid)
    ch = next((c for group in ("tg_channels", "yt_channels", "own_channels") for c in s.get(group, []) if str(c.get("id")) == str(chat_id)), None)
    channel_key = str((ch or {}).get("merge_with") or chat_id)
    sess = await db.channel_sessions.find_one({"user_id": uid, "channel_key": channel_key}, {"_id": 0})
    if not sess or not sess.get("asset"):
        return {"session_active": False, "auto": bool((ch or {}).get("session_auto"))}
    session_log = await db.session_log.find_one({"id": sess.get("log_id")}, {"_id": 0, "started_at": 1})
    query = {"user_id": uid, "channel_id": chat_id, "parsed.is_signal": True}
    if session_log and session_log.get("started_at"):
        query["received_at"] = {"$gte": session_log["started_at"]}
    sig = await db.signals.find_one(query, {"_id": 0, "id": 1, "received_at": 1, "parsed": 1}, sort=[("received_at", -1)])
    parsed = (sig or {}).get("parsed") or {}
    return {"session_active": True, "auto": bool((ch or {}).get("session_auto")), "asset": sess["asset"],
            "otc": bool(sess.get("otc")), "direction": parsed.get("direction"), "entry_time": parsed.get("entry_time"),
            "expiry_seconds": parsed.get("expiry_seconds"), "signal_id": (sig or {}).get("id"),
            "signal_at": (sig or {}).get("received_at")}


@api.post("/signals/test")
async def signal_test(body: TestSignalIn, u: dict = Depends(get_current_user)):
    return await engine.process_signal(uid_of(u), body.text, None)


@api.get("/signals")
async def signals(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    status: Optional[str] = None,
    q: Optional[str] = None,
    u: dict = Depends(get_current_user),
):
    filt: dict = {"user_id": uid_of(u)}
    if status:
        filt["status"] = status
    if q:
        filt["$or"] = [
            {"text": {"$regex": re.escape(q), "$options": "i"}},
            {"channel": {"$regex": re.escape(q), "$options": "i"}},
        ]
    cur = db.signals.find(filt, {"_id": 0}).sort("received_at", -1).skip(offset)
    return await cur.limit(limit).to_list(limit)


@api.get("/trades")
async def trades(kind: Optional[str] = None, limit: int = Query(100, ge=1, le=500), u: dict = Depends(get_current_user)):
    q = {"user_id": uid_of(u), "kind": kind or {"$ne": "special"}}
    return await db.trades.find(q, {"_id": 0}).sort("opened_at", -1).limit(limit).to_list(limit)


def summarize(rows: list) -> dict:
    closed = [r for r in rows if r["status"] == "closed"]
    wins = sum(1 for r in closed if r["result"] == "win")
    losses = sum(1 for r in closed if r["result"] == "loss")
    decided = wins + losses
    return {"trades": len(closed), "wins": wins, "losses": losses,
            "draws": sum(1 for r in closed if r["result"] == "draw"),
            "open": sum(1 for r in rows if r["status"] == "open"),
            "winrate": round(wins / decided * 100, 1) if decided else 0.0,
            "profit": round(sum(r.get("profit") or 0 for r in closed), 2)}


@api.get("/stats")
async def stats(u: dict = Depends(get_current_user)):
    uid = uid_of(u)
    s = await get_settings(uid)
    accounts = {a["strategy"]: a for a in await db.virtual_accounts.find({"user_id": uid}, {"_id": 0}).to_list(10)}
    reset = s.get("virtual_reset_at")
    vq = {"user_id": uid, "kind": "virtual", **({"$or": [{"opened_at": {"$gte": reset}}, {"closed_at": {"$gte": reset}}]} if reset else {})}
    all_vrows = (await db.trades.find(vq, {"_id": 0}).sort("closed_at", -1).to_list(6000))[::-1]
    shadow_rows = [r for r in all_vrows if r.get("strategy") == engine.REAL_SHADOW_STRATEGY]
    vrows = [r for r in all_vrows if r.get("strategy") in STRATEGIES]
    strategies = {}
    for st in STRATEGIES:
        rows = [r for r in vrows if r["strategy"] == st]
        acc = accounts.get(st, {"balance": s["virtual_start_balance"], "mg_step": 0})
        strategies[st] = {**summarize(rows), "balance": round(acc["balance"], 2), "mg_step": acc["mg_step"]}
    start = s["virtual_start_balance"]
    cur = {st: start for st in STRATEGIES}
    equity = [{"n": 0, **cur}]
    fixed = [r for r in vrows if r["strategy"] == "fixed"]
    vbar = vol_bars(fixed)
    import chartx
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(s["signal_tz"])
    titles = {str(c["id"]): c.get("title") for c in s["tg_channels"] + s.get("yt_channels", []) + s.get("own_channels", [])}
    split, ch_names = chartx.channel_split([r for r in fixed if r["status"] == "closed"], titles)
    carry: dict = {}
    for r in vrows:
        if r["status"] == "closed" and r.get("balance_after") is not None:
            cur[r["strategy"]] = r["balance_after"]
            m = split.get(r["id"])
            if m:
                if m["pre"]:
                    equity[-1].update(m["pre"])
                carry = m["vals"]
            pt = {"n": len(equity), "time": r["closed_at"], **chartx.tags(r, tz), **cur, **carry, **vbar["by_id"].get(r["id"], {})}
            if (r.get("vol") or {}).get("bbw") is not None:
                vol_key = "vol_otc" if str(r.get("asset") or "").lower().endswith("_otc") else "vol_market"
                pt[vol_key] = round(float(r["vol"]["bbw"]), 5)
                pt["vol_source"] = "trade"
            cc = r.get("candle_check") or {}
            if r["strategy"] == "fixed" and cc.get("res"):
                pt["chk"] = "ok" if cc.get("agree") else "bad"
            if m and m["end"]:
                carry = {}
            equity.append(pt)
    prows = await db.trades.find({"user_id": uid, "kind": "pocket"}, {"_id": 0}).to_list(5000)
    import delay
    log_since = iso(now() - timedelta(days=30))
    marks = []
    async for e in db.settings_log.find({"user_id": uid, "at": {"$gte": log_since}}, {"_id": 0}).sort("at", 1).limit(100):
        marks.append({"at": e["at"], "scope": e.get("scope"), "key": e.get("key"), "channel": e.get("channel"),
                      "old": e.get("old"), "new": e.get("new")})
    ts_rows = await db.trades.find(
        {"user_id": uid, "kind": "virtual", "strategy": "fixed", "status": "closed", "overlap": {"$ne": True}, "opened_at": {"$gte": iso(now() - timedelta(days=30))}},
        {"_id": 0, "result": 1, "opened_at": 1, "closed_at": 1, "channel_id": 1}).to_list(20000)
    po = po_for(uid)
    real_shadow = {**summarize(shadow_rows), "connected": bool(po.connected and po.is_demo is False) or (bool(s.get("po_dual")) and __import__("recon").real_feed_view(uid)["connected"]), "dual": bool(s.get("po_dual")), "delay_s": await engine.demo_delay_average(uid)}
    import volatility
    import chartx
    otc_now = await volatility.current_otc(uid)
    otc_plot = otc_now or await volatility.latest_otc_volatility(uid)
    market_now = await volatility.current_market(uid)
    # Background readings so vol lines move between trades; interleaved into the equity timeline in time order.
    since_t = next((pt["time"] for pt in equity if pt.get("time")), iso(now() - timedelta(days=1)))
    samples = [s for s in await db.vol_samples.find({"user_id": uid, "at": {"$gte": since_t}},
                                                    {"_id": 0, "at": 1, "otc": 1, "market": 1}).sort("at", 1).to_list(50000)
               if s.get("otc") is not None or s.get("market") is not None]
    if samples:
        merged, last_bal, si = [], {}, 0
        tz = ZoneInfo(s["signal_tz"])
        for pt in equity:
            while si < len(samples) and samples[si]["at"] < (pt.get("time") or ""):
                smp = samples[si]
                merged.append({"n": len(merged), "time": smp["at"], **chartx.tags({"closed_at": smp["at"]}, tz), **last_bal, "vol_source": "background", "vol_otc": smp.get("otc"), "vol_market": smp.get("market")})
                si += 1
            last_bal = {k: v for k, v in pt.items() if k not in ("n", "time", "vol_source", "vol_otc", "vol_market")}
            merged.append({**pt, "n": len(merged)})
        for smp in samples[si:]:
            merged.append({"n": len(merged), "time": smp["at"], **chartx.tags({"closed_at": smp["at"]}, tz), **last_bal, "vol_source": "background", "vol_otc": smp.get("otc"), "vol_market": smp.get("market")})
        equity = merged
    if otc_plot or market_now:
        live = {"n": len(equity), "time": iso(), **cur, **carry, "vol_source": "live"}
        if otc_plot and otc_plot.get("bbw") is not None:
            live["vol_otc"] = round(float(otc_plot["bbw"]), 5)
        if market_now and market_now.get("bbw") is not None:
            live["vol_market"] = round(float(market_now["bbw"]), 5)
        equity.append(live)
    stop_events = [r["received_at"] async for r in db.signals.find(
        {"user_id": uid, "vol_skip": True, "note": {"$regex": "Стоп по волатильности OTC"}, "received_at": {"$gte": log_since}},
        {"_id": 0, "received_at": 1}).sort("received_at", 1)]
    stop_events += [r["closed_at"] async for r in db.trades.find(
        {"user_id": uid, "skip_reason": "otc_volatility", "closed_at": {"$gte": log_since}},
        {"_id": 0, "closed_at": 1}).sort("closed_at", 1)]
    stop_events = sorted(t for t in stop_events if t)
    stop_active = bool(s.get("vol_stop_otc") and s.get("vol_stop_otc_level") and otc_now
                       and otc_now.get("bbw") is not None and otc_now["bbw"] >= float(s["vol_stop_otc_level"]))
    return {"delay": delay.summary([r for r in prows if r.get("delay")]), "reset_at": s.get("virtual_reset_at"), "start_balance": start, "strategies": strategies, "real_shadow": real_shadow, "equity": equity, "pocket": summarize(prows), "vol_link": vbar["summary"],
            "otc_volatility": otc_now, "bbw_sampling": volatility.sample_status(uid, samples),
            "otc_stop_intervals": volatility.merge_stop_intervals(stop_events, stop_active),
            "settings_marks": marks,
            "channels": ch_names, "time_stats": chartx.time_stats(ts_rows, s["signal_tz"]),
            "per_channel": chartx.per_channel(vrows, ts_rows, titles, start, list(STRATEGIES), s["signal_tz"])}


def vol_bars(rows: list) -> dict:
    """One bar per signal (fixed strategy): volatility at entry relative to the instrument's own loss-history level."""
    import volatility
    from statistics import median
    rows = [r for r in rows if r.get("status") == "closed" and r.get("vol")]
    by_asset: dict = {}
    for r in rows:
        by_asset.setdefault(r["asset"].replace("_otc", ""), []).append(r)
    import prices
    by_cat: dict = {}
    for r in rows:
        by_cat.setdefault(prices.category(r["asset"]), []).append(r)
    cat_learned = {c: volatility.learn(rs) for c, rs in by_cat.items()}
    learned = {}
    for a, rs in by_asset.items():
        th = volatility.learn(rs)
        has = th.get("threshold") or th.get("loss_series_bbw")
        learned[a] = (th, "asset") if has else (cat_learned[prices.category(a)], "market")
    med = median(r["vol"]["bbw"] for r in rows) if rows else None
    out, cnt = {}, {"pattern": 0, "exception": 0, "red": 0, "red_loss": 0, "green": 0, "green_loss": 0, "unknown": 0}
    for r in rows:
        th, src = learned[r["asset"].replace("_otc", "")]
        z = volatility.zone(th, r["vol"])
        res = r.get("result")
        if z["basis"] in ("threshold", "loss_series") and z["limit"]:
            ratio, danger = (r["vol"][z["ind"]]) / z["limit"], z["danger"]
        else:
            ratio, danger = (r["vol"]["bbw"] / med if med else None), None
        if danger is None:
            cnt["unknown"] += 1
        elif res in ("win", "loss"):
            k = "red" if danger else "green"
            cnt[k] += 1
            cnt[k + "_loss"] += res == "loss"
            cnt["pattern" if danger == (res == "loss") else "exception"] += 1
        out[r["id"]] = {"vr": round(ratio, 3) if ratio is not None else None, "vz": danger, "vres": res, "vasset": r["asset"],
                        "vval": r["vol"][z["ind"]], "vind": z["ind"], "vlimit": z["limit"] if danger is not None else None,
                        "vsrc": src if danger is not None else None}
    pct = lambda a, b: round(cnt[a] / cnt[b] * 100, 1) if cnt[b] else None  # noqa: E731
    return {"by_id": out, "summary": {**cnt, "red_loss_rate": pct("red_loss", "red"), "green_loss_rate": pct("green_loss", "green")}}


@api.get("/stats/channels")
async def channel_stats(u: dict = Depends(get_current_user)):
    uid = uid_of(u)
    s = await get_settings(uid)
    rows = await db.trades.find({"user_id": uid, "kind": {"$ne": "special"}}, {"_id": 0}).to_list(20000)
    sig_counts = {}
    async for d in db.signals.aggregate([{"$match": {"user_id": uid, "parsed.is_signal": True, "parsed.overlap": {"$exists": False}}},
                                         {"$group": {"_id": "$channel_id", "n": {"$sum": 1}, "title": {"$last": "$channel"}}}]):
        sig_counts[d["_id"]] = d
    keys = {r.get("channel_id") for r in rows} | set(sig_counts) | {c["id"] for c in s["tg_channels"]}
    titles = {c["id"]: c["title"] for c in s["tg_channels"]}
    out = []
    for k in keys:
        cr = [r for r in rows if r.get("channel_id") == k]
        title = titles.get(k) or (sig_counts.get(k) or {}).get("title") or (cr[0]["channel"] if cr and cr[0].get("channel") else None)
        out.append({"channel_id": k, "title": title or ("Ручной тест" if k is None else str(k)),
                    "signals": (sig_counts.get(k) or {}).get("n", 0),
                    "virtual": {st: summarize([r for r in cr if r["kind"] == "virtual" and r["strategy"] == st]) for st in STRATEGIES},
                    "pocket": summarize([r for r in cr if r["kind"] == "pocket"])})
    out.sort(key=lambda x: x["virtual"]["fixed"]["profit"], reverse=True)
    return out


@api.post("/virtual/reset")
async def virtual_reset(u: dict = Depends(get_current_user)):
    uid = uid_of(u)
    await update_settings(uid, {"virtual_reset_at": iso()})
    await ensure_virtual_accounts(uid, reset=True)
    return {"ok": True}


# Admin
@api.post("/reports/send-now")
async def report_now(u: dict = Depends(get_current_user)):
    from reports import build_report
    tg = tg_for(uid_of(u))
    if not tg.authorized:
        raise HTTPException(400, "Telegram не подключен")
    s = await get_settings(uid_of(u))
    from zoneinfo import ZoneInfo
    from datetime import datetime
    local = datetime.now(ZoneInfo(s["signal_tz"]))
    start = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(ZoneInfo("UTC")).isoformat()
    from engine import send_tg
    from i18n import tr
    text = await build_report(uid_of(u), s, start)
    await send_tg(uid_of(u), text)
    from special import build_special_report
    sp = await build_special_report(uid_of(u), start)
    if sp:
        await send_tg(uid_of(u), sp)
        text += "\n\n" + sp
    return {"ok": True, "text": tr(text, u.get("lang", "ru"))}


@admin.get("/config")
async def admin_config():
    cfg = await get_config()
    return {**cfg, "methods": await methods(), "cryptopay_webhook_path": f"/api/webhooks/cryptopay/{cryptopay_secret()}"}


@admin.put("/config")
async def admin_config_put(body: ConfigIn):
    fields = body.model_dump(exclude_none=True)
    w = fields.get("trc20_wallet")
    if w and not re.fullmatch(r"T[1-9A-HJ-NP-Za-km-z]{33}", w):
        raise HTTPException(400, "Неверный адрес TRC20 (должен начинаться с T и содержать 34 символа)")
    await db.app_config.update_one({"_id": "main"}, {"$set": fields}, upsert=True)
    return await admin_config()


@admin.get("/users")
async def admin_users():
    users = await db.users.find({}, {"_id": 0, "password_hash": 0}).sort("created_at", -1).to_list(2000)
    paid = {d["_id"]: d["sum"] async for d in db.orders.aggregate(
        [{"$match": {"status": "paid"}}, {"$group": {"_id": "$user_id", "sum": {"$sum": "$amount"}}}])}
    return [{**public_user(x), "created_at": x.get("created_at"), "paid_total": paid.get(x["user_id"], 0)} for x in users]


@admin.post("/users/{user_id}/extend")
async def admin_extend(user_id: str, body: ExtendIn):
    x = await db.users.find_one({"user_id": user_id}, {"_id": 0})
    if not x:
        raise HTTPException(404, "Пользователь не найден")
    base = max(_parse_dt(x.get("sub_until")) or now(), now())
    until = base + timedelta(days=body.days)
    fields = {"sub_until": iso(until) if until > now() else None}
    if body.days < 0 and until <= now():
        fields["trial_until"] = iso()
    await db.users.update_one({"user_id": user_id}, {"$set": fields})
    return public_user(await db.users.find_one({"user_id": user_id}, {"_id": 0}))


@admin.get("/orders")
async def admin_orders():
    return await db.orders.find({}, {"_id": 0}).sort("created_at", -1).limit(300).to_list(300)


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    # Pydantic's raw `input` may be an SSID, password or token; never echo it back.
    return JSONResponse(status_code=422, content={"detail": [{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in exc.errors()]})


@app.exception_handler(Exception)
async def unhandled(request, exc):
    logger.exception("Unhandled error on %s", request.url.path)
    origin = request.headers.get("origin")
    headers = {"Access-Control-Allow-Origin": origin, "Access-Control-Allow-Credentials": "true", "Vary": "Origin"} if origin in ALLOWED_ORIGINS else {}
    return JSONResponse(status_code=500, content={"detail": "Внутренняя ошибка сервера, попробуйте ещё раз"}, headers=headers)


app.include_router(auth_router)
app.include_router(billing_router)
app.include_router(api)


@app.get("/health")
async def health():
    return {"ok": True}

app.include_router(admin)
app.include_router(extras_router)
app.include_router(optimizer_router)
app.include_router(journal_router)
app.include_router(volatility_router)
app.include_router(special_router)
app.include_router(elog.router)
import assistant  # noqa: E402
app.include_router(assistant.router)
import chmodel  # noqa: E402
app.include_router(chmodel.router)
import ownsig  # noqa: E402
app.include_router(ownsig.router)
import poaccounts  # noqa: E402
app.include_router(poaccounts.router)
import tester  # noqa: E402
app.include_router(tester.router)
import ytext  # noqa: E402
app.include_router(ytext.router)
import recon  # noqa: E402
app.include_router(recon.router)
import sessrep  # noqa: E402
import resmon  # noqa: E402
import candlecheck  # noqa: E402
import focus  # noqa: E402
app.include_router(focus.router)
app.include_router(candlecheck.router)
app.include_router(resmon.router)
app.include_router(sessrep.router)
import owncorr  # noqa: E402
app.include_router(owncorr.router)
import snap  # noqa: E402
app.include_router(snap.router)
import recovery
app.include_router(recovery.router)
import open_wallet
app.include_router(open_wallet.router)
import aianalytics
app.include_router(aianalytics.router)
app.middleware("http")(cluster.proxy_middleware)
app.add_middleware(CORSMiddleware, allow_credentials=True,
                   allow_origins=ALLOWED_ORIGINS,
                   allow_methods=["*"], allow_headers=["*"])


async def ensure_indexes():
    for coll, models in INDEXES.items():
        for m in models:
            try:
                await db[coll].create_indexes([m])
            except Exception as exc:
                logger.error("index %s.%s: %s", coll, m.document["name"], exc)


async def migrate_legacy(admin_uid: str):
    old = await db.settings.find_one({"_id": "main"})
    if old:
        old.pop("_id")
        if not await db.settings.find_one({"_id": admin_uid}):
            await db.settings.insert_one({"_id": admin_uid, **old})
        await db.settings.delete_one({"_id": "main"})
    for coll in ("signals", "trades"):
        await db[coll].update_many({"user_id": {"$exists": False}}, {"$set": {"user_id": admin_uid}})
    await db.virtual_accounts.delete_many({"user_id": {"$exists": False}})
    with suppress(Exception):
        await db.virtual_accounts.drop_index("strategy")


async def autostart():
    async for s in db.settings.find({}):
        uid = s["_id"]
        tg_for(uid).channels = {c["id"] for c in s.get("tg_channels", [])}
        if s.get("tg_session") and s.get("tg_api_id"):
            try:
                m = tg_for(uid)
                await m.guarded(lambda: m.start(s["tg_session"], s["tg_api_id"], s["tg_api_hash"]))
            except Exception as e:
                logger.error("Telegram autostart %s: %s", uid, e)
                await elog.event(uid, "telegram", "error", "Telegram не запустился при старте сервера", str(e))
        if s.get("po_autoconnect"):
            ssid = s.get("po_ssid_demo") if s.get("po_account") == "demo" else s.get("po_ssid_real")
            if ssid:
                with suppress(Exception):
                    await po_for(uid).connect(ssid, s["po_account"])
        if s.get("po_dual") and s.get("po_ssid_real"):
            import recon
            await recon.real_feed(uid, force=True)


@app.on_event("startup")
async def startup():
    with suppress(Exception):
        await db.virtual_accounts.drop_index("strategy")
    await db.virtual_accounts.delete_many({"user_id": {"$exists": False}})
    admin_uid = await seed_admin()
    await migrate_legacy(admin_uid)
    await ensure_ref_codes()
    async for x in db.users.find({}, {"user_id": 1}):
        await ensure_virtual_accounts(x["user_id"])
    app.state.leader_tasks = []

    async def lead():
        await engine.cleanup_interrupted()
        app.state.leader_tasks = [asyncio.create_task(autostart()), asyncio.create_task(poller()),
                                  asyncio.create_task(yt_monitor.sync(yt_monitor.fan_out)), asyncio.create_task(report_loop()),
                                  asyncio.create_task(zone_loop()), asyncio.create_task(elog.doctor_loop()),
                                  asyncio.create_task(optimizer_autotune_loop()), asyncio.create_task(__import__("watch").watch_loop()), asyncio.create_task(ownsig.scan_loop()), asyncio.create_task(poaccounts.keep_loop()), asyncio.create_task(candlecheck.loop()), asyncio.create_task(sample_loop())]
        import tg_backup
        app.state.leader_tasks.append(asyncio.create_task(tg_backup.loop()))

    async def follow():
        for t in app.state.leader_tasks:
            t.cancel()
        await stop_managers()

    app.state.tasks = [asyncio.create_task(ensure_indexes()), asyncio.create_task(elog.writer()), asyncio.create_task(resmon.loop()),
                       asyncio.create_task(cluster.lease_loop(lead, follow))]


@app.on_event("shutdown")
async def shutdown():
    for t in app.state.tasks + app.state.leader_tasks:
        t.cancel()
    await stop_managers()
    import ownsig
    if ownsig._POOL:
        for p in list(getattr(ownsig._POOL, "_processes", {}).values()):
            p.kill()
        ownsig._POOL.shutdown(wait=False, cancel_futures=True)
    if cluster.state["leader"]:
        with suppress(Exception):
            await db.cluster.delete_one({"_id": "leader", "holder": cluster.INSTANCE})
    client.close()


async def stop_managers():
    tgs, pos = all_managers()
    for m in tgs:
        with suppress(Exception):
            await m.stop()
    for m in pos:
        with suppress(Exception):
            await m.disconnect()
