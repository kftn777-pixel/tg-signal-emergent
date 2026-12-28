"""Журнал событий/ошибок (админ), технический лог, самодиагностика и автовосстановление подключений."""
import asyncio
import logging
import re
import traceback
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from auth import require_admin
from db import db

router = APIRouter(prefix="/api/logs")
log = logging.getLogger("elog")
_queue: Optional[asyncio.Queue] = None

HINTS = [
    (r"AuthKeyDuplicated|another IP|использовалась одновременно|session terminated|завершил сессию",
     "Одна и та же сессия Telegram открыта в двух местах (например, тестовая версия и опубликованный сайт, или два сервера). "
     "Войдите по QR-коду заново только на одном сайте и не входите тем же аккаунтом в другой копии приложения."),
    (r"Cannot send requests while disconnected|Server closed the connection|ConnectionError|Connection reset|timed out",
     "Связь с сервером оборвалась. Бот переподключается сам; если повторяется часто — проверьте, что сессия не открыта в другой копии приложения."),
    (r"FloodWait|Слишком много попыток", "Telegram временно ограничил запросы — бот подождёт и продолжит сам."),
    (r"SSID|не авторизована|balance|Баланс Pocket Option недоступен",
     "SSID Pocket Option устарел. Откройте Pocket Option в браузере, скопируйте новый SSID (F12 → WebSocket → 42[\"auth\"…]) и вставьте на панели Pocket Option."),
    (r"market is closed|not active|рынок закрыт", "Рынок пары закрыт — сигнал пропущен, действий не требуется."),
    (r"not found|пары нет", "Такой пары нет в Pocket Option — проверьте название пары в сигнале или синонимы."),
    (r"budget|balance.*exceed|insufficient|402", "Закончился баланс Universal Key: Профиль → Universal Key → пополнить."),
    (r"\b403\b|Forbidden|cookies", "YouTube блокирует серверный доступ — используйте вкладку «Слушать эфир»."),
]


def hint_for(text: str) -> Optional[str]:
    return next((h for rx, h in HINTS if re.search(rx, text or "", re.I)), None)


def _now():
    return datetime.now(timezone.utc)


async def event(uid: Optional[str], source: str, level: str, message: str, detail: str = "") -> None:
    try:
        await db.events.insert_one({"id": str(uuid.uuid4()), "user_id": uid, "source": source, "level": level,
                                    "message": message[:500], "detail": (detail or "")[:2000],
                                    "hint": hint_for(f"{message} {detail}") if level in ("warn", "error") else None, "at": _now()})
    except Exception as e:
        log.debug("event write failed: %s", e)


class DbHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        if _queue is None or record.name.startswith(("elog", "pymongo", "motor")):
            return
        msg = record.getMessage()
        if record.exc_info:
            msg += "\n" + "".join(traceback.format_exception(*record.exc_info))[-1500:]
        try:
            _queue.put_nowait({"at": _now(), "level": record.levelname, "logger": record.name, "message": msg[:3000]})
        except Exception:
            pass


async def writer() -> None:
    global _queue
    _queue = asyncio.Queue(maxsize=5000)
    await db.events.create_index("at", expireAfterSeconds=14 * 86400)
    await db.syslog.create_index("at", expireAfterSeconds=7 * 86400)
    h = DbHandler(level=logging.WARNING)
    logging.getLogger().addHandler(h)
    for name in ("telegram", "pocket", "telethon", "engine", "server", "yt", "voice", "video", "special", "volatility"):
        logging.getLogger(name).setLevel(min(logging.getLogger(name).level or logging.INFO, logging.INFO))
    while True:
        doc = await _queue.get()
        try:
            await db.syslog.insert_one(doc)
        except Exception:
            pass


# ---------- self-diagnosis & auto-heal ----------

async def _tg_check(uid: str, s: dict) -> dict:
    from hub import tg_for
    m = tg_for(uid)
    if not s.get("tg_session"):
        bad = bool(s.get("tg_session_error"))
        return {"key": "telegram", "ok": not bad, "title": "Telegram", "detail": s.get("tg_session_error") or "не подключён (не настроен)",
                "hint": hint_for(s.get("tg_session_error") or "") if bad else None, "fix": None}
    if m.authorized and m.client.is_connected():
        return {"key": "telegram", "ok": True, "title": "Telegram", "detail": f"подключён · {m.me.first_name if m.me else ''}", "fix": None}
    return {"key": "telegram", "ok": False, "title": "Telegram", "detail": m.error or "сессия есть, но соединение не активно",
            "hint": "Нажмите «Исправить» — бот переподключится с сохранённой сессией.", "fix": "tg_reconnect"}


async def _po_check(uid: str, s: dict) -> dict:
    from hub import po_for
    po = po_for(uid)
    if not po.connected:
        has = s.get("po_ssid_demo") or s.get("po_ssid_real")
        return {"key": "pocket", "ok": not s.get("po_autoconnect") or not has, "title": "Pocket Option",
                "detail": po.error or ("не подключён" if has else "SSID не сохранён"),
                "hint": hint_for(po.error or "") or ("Нажмите «Исправить» — бот подключится с сохранённым SSID." if has else None),
                "fix": "po_reconnect" if has else None}
    try:
        bal = await asyncio.wait_for(po.client.balance(), 10)
        ok = bal is not None and bal >= 0
    except Exception as e:
        ok, bal = False, str(e)
    if ok and not po.responsive():
        # the balance is cached locally: it keeps answering on a dead socket, so it alone is not a health check
        ok, bal = False, po.stall_note() or "котировки и ставки зависают"
    return {"key": "pocket", "ok": ok, "title": "Pocket Option", "detail": f"{po.account} · баланс {bal}" if ok else f"соединение не отвечает: {bal}",
            "hint": None if ok else "Нажмите «Исправить» — бот переподключится. Если не поможет — обновите SSID.", "fix": None if ok else "po_reconnect"}


async def _real_quote_check(uid: str, s: dict) -> dict:
    """Quote-only REAL mirror is healthy only while frames arrive; cached balance is not evidence."""
    import recon
    pm = recon._real.get(uid)
    if not (s.get("po_dual") or s.get("mirror_virtual")) or not s.get("po_ssid_real"):
        return {"key": "real_quote", "ok": True, "title": "SSID REAL устарел", "detail": "зеркало не настроено", "fix": None}
    if not pm or not pm.connected:
        detail = pm.error if pm and pm.error else "нет соединения REAL для котировок"
    else:
        detail = pm.stall_note() if hasattr(pm, "stall_note") else None
        if not detail:
            return {"key": "real_quote", "ok": True, "title": "SSID REAL устарел", "detail": "котировки REAL поступают", "fix": None}
    log.warning("SSID REAL устарел: %s", detail)
    return {"key": "real_quote", "ok": False, "title": "SSID REAL устарел", "detail": detail,
            "hint": "Обновите SSID REAL на панели Pocket Option — котировки зеркала недоступны; ставки остаются на DEMO.", "fix": None}


async def diagnose(uid: str) -> dict:
    from db import get_settings
    s = await get_settings(uid)
    checks = [await _tg_check(uid, s), await _po_check(uid, s), await _real_quote_check(uid, s)]
    since = _now() - timedelta(hours=24)
    groups = {}
    async for e in db.events.find({"user_id": uid, "level": "error", "at": {"$gte": since}}, {"_id": 0}):
        k = (e["source"], e.get("hint") or e["message"][:80])
        g = groups.setdefault(k, {"source": e["source"], "message": e["message"], "hint": e.get("hint"), "count": 0, "last": e["at"]})
        g["count"] += 1
        g["last"] = max(g["last"], e["at"])
    tg_drops = await db.events.count_documents({"user_id": uid, "source": "telegram", "level": {"$in": ["warn", "error"]}, "at": {"$gte": since}})
    if tg_drops >= 5:
        checks.append({"key": "tg_stability", "ok": False, "title": "Стабильность Telegram",
                       "detail": f"{tg_drops} обрывов за 24 ч", "fix": None,
                       "hint": "Частые обрывы почти всегда значат, что та же сессия Telegram запущена ещё где-то (тестовая версия, второй сайт, другой компьютер со скриптом). Оставьте вход только на одном сайте."})
    top = sorted(groups.values(), key=lambda g: -g["count"])[:10]
    return {"checks": checks, "errors": [{**g, "last": g["last"].isoformat()} for g in top]}


async def heal(uid: str, action: str) -> str:
    from db import get_settings
    from hub import po_for, tg_for
    s = await get_settings(uid)
    if action == "tg_reconnect":
        if not s.get("tg_session"):
            raise RuntimeError("Сессии Telegram нет — войдите по QR-коду")
        m = tg_for(uid)
        await m.stop()
        await m.guarded(lambda: m.start(s["tg_session"], s["tg_api_id"], s["tg_api_hash"]))
        await event(uid, "telegram", "info", "Telegram переподключён (самовосстановление)")
        return "Telegram переподключён"
    if action == "po_reconnect":
        acc = s.get("po_account") or "demo"
        ssid = s.get("po_ssid_demo") if acc == "demo" else s.get("po_ssid_real")
        if not ssid:
            raise RuntimeError("SSID не сохранён")
        await po_for(uid).connect(ssid, acc)
        await event(uid, "pocket", "info", f"Pocket Option переподключён ({acc}, самовосстановление)")
        return "Pocket Option переподключён"
    raise RuntimeError("Неизвестное действие")


async def _warm_real_quotes(uid: str, s: dict) -> None:
    """Connect the independent quote-only mirror even when dual betting mode is off."""
    if not s.get("po_ssid_real") or not (s.get("po_dual") or s.get("mirror_virtual")):
        return
    import recon
    pm = recon._real.get(uid)
    if pm and (pm.connected or pm.connecting):
        return
    try:
        await recon.real_feed(uid)
    except Exception as e:
        log.warning("REAL quote feed %s: %s", uid, type(e).__name__)


async def doctor_loop() -> None:
    """Every 2 min: reconnect what silently dropped (Telegram with a live session, Pocket Option with auto-trade)."""
    await asyncio.sleep(90)
    while True:
        try:
            async for s in db.settings.find({}):
                uid = s["_id"]
                import watch
                if s.get("mirror_virtual") and not s.get("po_dual"):
                    asyncio.create_task(_warm_real_quotes(uid, s))
                for chk in (await _tg_check(uid, s), await _po_check(uid, s), await _real_quote_check(uid, s)):
                    if chk["ok"]:
                        if chk["key"] != "real_quote":
                            await watch.diag_ok(uid, chk["key"], s)
                        continue
                    if chk.get("fix") and (chk["key"] == "telegram" or s.get("po_autoconnect")):
                        try:
                            await heal(uid, chk["fix"])
                        except Exception as e:
                            await event(uid, chk["key"], "error", f"Самовосстановление не удалось: {chk['title']}", str(e))
                            await watch.diag_alert(uid, chk, f"Исправить автоматически не получилось: {str(e)[:150]}.")
                    elif chk["key"] == "real_quote" or (chk["key"] == "pocket" and (s.get("po_autoconnect") or s.get("auto_trade"))):
                        await watch.diag_alert(uid, chk, "Бот не может исправить это сам.")
        except Exception as e:
            log.warning("doctor: %s", e)
        await asyncio.sleep(120)


# ---------- admin API ----------

def _ser(d: dict) -> dict:
    d.pop("_id", None)
    d["at"] = d["at"].isoformat() if isinstance(d.get("at"), datetime) else d.get("at")
    return d


@router.get("/events")
async def list_events(user: Optional[str] = None, source: Optional[str] = None, level: Optional[str] = None, limit: int = 300,
                      _: dict = Depends(require_admin)):
    q = {k: v for k, v in (("user_id", user), ("source", source), ("level", level)) if v}
    rows = await db.events.find(q).sort("at", -1).limit(min(limit, 1000)).to_list(1000)
    emails = {u["user_id"]: u["email"] async for u in db.users.find({}, {"user_id": 1, "email": 1})}
    return [{**_ser(r), "email": emails.get(r.get("user_id"))} for r in rows]


@router.get("/system")
async def list_system(level: Optional[str] = None, q: Optional[str] = None, limit: int = 300, _: dict = Depends(require_admin)):
    f = {**({"level": level} if level else {}), **({"message": {"$regex": re.escape(q), "$options": "i"}} if q else {})}
    return [_ser(r) for r in await db.syslog.find(f).sort("at", -1).limit(min(limit, 1000)).to_list(1000)]


@router.get("/diagnose")
async def get_diagnose(user: Optional[str] = None, a: dict = Depends(require_admin)):
    return await diagnose(user or a["user_id"])


@router.get("/cluster")
async def cluster_info(_: dict = Depends(require_admin)):
    import cluster
    lead = await db.cluster.find_one({"_id": "leader"}) or {}
    return {**cluster.info(), "lease": {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in lead.items()}}


class FixIn(BaseModel):
    action: str = Field(pattern="^(tg_reconnect|po_reconnect)$")
    user: Optional[str] = None


@router.post("/fix")
async def fix(body: FixIn, a: dict = Depends(require_admin)):
    try:
        return {"ok": True, "message": await heal(body.user or a["user_id"], body.action)}
    except Exception as e:
        raise HTTPException(400, str(e))
