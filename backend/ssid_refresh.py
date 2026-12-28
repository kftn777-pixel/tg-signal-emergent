"""Automatic Pocket Option SSID refresh, DEMO and REAL kept apart.

Pocket Option has no refresh token and its login form is behind QRATOR + reCAPTCHA v3, so the server cannot log in by itself.
A fresh SSID comes from the user's own browser (the Chrome helper or the userscript) while they are logged in to pocketoption.com.
It is checked on a separate connection before it replaces the stored one; on any failure the old SSID stays. Only the account
that already has this PO account number is refreshed: the active account is never switched and no bet is ever placed here.
The SSID is never logged, returned or sent to Telegram — outside this module it is only a short fingerprint."""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timedelta
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from auth import get_current_user
from db import db, get_settings, iso, now, update_settings

log = logging.getLogger("ssid_refresh")
router = APIRouter(prefix="/api/po/ssid")
ACCS = ("demo", "real")
NAMES = {"demo": "DEMO", "real": "REAL"}
VALIDATE_TIMEOUT = 150
NEW_PER_HOUR = 6
PUSH_PER_10MIN = 30
BAD_TOKEN_PER_10MIN = 20
HEALTH_EVERY_S = 300
PROBE_EVERY = timedelta(hours=6)
NOTIFY_EVERY = timedelta(hours=6)
STALE_NOTIFY_AFTER = timedelta(minutes=8)
AUTO_LOGIN = {"available": False,
              "why": "Вход Pocket Option по e-mail/паролю защищён QRATOR и reCAPTCHA v3 (с запасной reCAPTCHA v2 и 2FA): без браузера "
                     "или платного решателя капчи сервер войти не может, а обходить защиту мы не будем. SSID берётся из вашего браузера."}

_busy: set = set()
_tasks: dict = {}
_bad_tokens: dict = {}
_last_health: dict = {}


# ---------- SSID parsing / masking ----------

def parse(raw: str) -> tuple:
    """-> (ssid, account, broker_uid). ValueError with a safe message (never echoes the input)."""
    from po_client import fix_ssid
    try:
        ssid = fix_ssid((raw or "")[:5000])
        auth = json.loads(ssid[2:])[1]
    except (ValueError, TypeError, IndexError):
        raise ValueError("Нужен торговый SSID: сообщение 42[\"auth\",{\"session\":…,\"isDemo\":…,\"uid\":…}]") from None
    session, uid, demo = auth.get("session"), auth.get("uid"), auth.get("isDemo")
    if not isinstance(session, str) or not 10 <= len(session) <= 4000:
        raise ValueError("В SSID нет поля session нужной длины")
    if isinstance(uid, bool) or not re.fullmatch(r"\d{1,12}", str(uid)) or int(uid) <= 0:
        raise ValueError("В SSID нет номера аккаунта Pocket Option (uid)")
    if demo not in (0, 1) or isinstance(demo, float):
        raise ValueError("В SSID не указан тип счёта (isDemo)")
    return ssid, "demo" if demo == 1 else "real", str(int(uid))


def fingerprint(ssid: Optional[str]) -> Optional[str]:
    return hashlib.sha256(ssid.encode()).hexdigest()[:10] if ssid else None


def scrub(text, ssid: Optional[str] = None) -> str:
    """Error text safe for logs/UI/Telegram: the SSID and its session value are cut out."""
    out = str(text or "")
    if ssid:
        try:
            session = json.loads(ssid[2:])[1].get("session")
        except (ValueError, TypeError, IndexError, AttributeError):
            session = None
        for v in (ssid, session):
            if v:
                out = out.replace(v, "***")
    return re.sub(r'42\["auth".*', "42[\"auth\",***]", out)[:200]


def bound_uid(s: dict, acc: str) -> str:
    from ytext import auth_uid
    return str(s.get(f"po_uid_{acc}") or auth_uid(s.get(f"po_ssid_{acc}") or "") or "")


def acc_uid(a: dict) -> str:
    from ytext import auth_uid
    return str(a.get("po_uid") or auth_uid(a.get("ssid") or "") or "")


# ---------- rate limits ----------

async def _allow(uid: str, key: str, limit: int, window: timedelta) -> bool:
    since = now() - window
    if await db.ssid_events.count_documents({"user_id": uid, "key": key, "at": {"$gt": since}}) >= limit:
        return False
    await db.ssid_events.insert_one({"user_id": uid, "key": key, "at": now()})
    await db.ssid_events.delete_many({"user_id": uid, "at": {"$lt": now() - timedelta(days=1)}})
    return True


def _bad_token(ip: str) -> bool:
    """True when this address already failed the token too often (brute force guard, process-local)."""
    t = time.time()
    hits = [x for x in _bad_tokens.get(ip, []) if t - x < 600]
    _bad_tokens[ip] = hits
    return len(hits) >= BAD_TOKEN_PER_10MIN


# ---------- submit / validate / apply ----------

async def _push_state(uid: str, acc: str, **kw) -> None:
    s = await get_settings(uid)
    push = dict(s.get("po_ssid_push") or {})
    push[acc] = {**kw, "at": iso()}
    await update_settings(uid, {"po_ssid_push": push})


async def submit(uid: str, raw: str, source: str, expect: Optional[str] = None) -> dict:
    """Entry point for every fresh SSID (helper, userscript, app). Returns {status, account, po_uid, info, updated}."""
    try:
        ssid, acc, broker = parse(raw)
    except ValueError as e:
        return {"status": "invalid", "info": str(e), "updated": []}
    base = {"account": acc, "po_uid": broker, "updated": []}
    if expect and expect != acc:
        return {**base, "status": "invalid", "info": f"Это SSID счёта {NAMES[acc]}, а не {NAMES[expect]}"}
    s = await get_settings(uid)
    main = bound_uid(s, acc)
    extra = [a for a in s.get("po_accounts", []) if a.get("account") == acc and acc_uid(a) == broker]
    if not main and not extra:
        return {**base, "status": "unbound", "info": f"{NAMES[acc]} · PO uid {broker} → не подошёл ни один счёт (сначала подключите счёт обычным способом)"}
    if main != broker and not extra:
        return {**base, "status": "other_account", "info": f"{NAMES[acc]} · PO uid {broker} — другой аккаунт Pocket Option; сохранённый счёт не меняется"}
    targets = ([f"основной {NAMES[acc]}"] if main == broker else []) + [a["name"] for a in extra]
    if (main != broker or s.get(f"po_ssid_{acc}") == ssid) and all(a.get("ssid") == ssid for a in extra):
        await _push_state(uid, acc, state="same", source=source, fp=fingerprint(ssid))
        return {**base, "status": "same", "updated": targets,
                "info": f"{NAMES[acc]} · PO uid {broker} → тот же SSID, что уже сохранён (браузер использует ту же сессию)"}
    if not await _allow(uid, f"push:{acc}", PUSH_PER_10MIN, timedelta(minutes=10)) or not await _allow(uid, f"new:{acc}", NEW_PER_HOUR, timedelta(hours=1)):
        return {**base, "status": "rate_limited", "info": "Слишком много новых SSID за час — следующий будет принят позже"}
    if (uid, acc) in _busy:
        return {**base, "status": "busy", "info": f"Новый SSID {NAMES[acc]} уже проверяется"}
    _busy.add((uid, acc))
    await _push_state(uid, acc, state="validating", source=source, fp=fingerprint(ssid))
    _tasks[(uid, acc)] = asyncio.ensure_future(apply(uid, ssid, acc, broker, source))
    return {**base, "status": "validating", "updated": targets,
            "info": f"{NAMES[acc]} · PO uid {broker} → проверяю новый SSID ({', '.join(targets)})"}


async def validate(uid: str, ssid: str, acc: str) -> tuple:
    """Separate throw-away connection: the broker must accept the session and report the same account type."""
    from po_client import PocketManager
    tmp = PocketManager()
    tmp.uid = uid
    try:
        await asyncio.wait_for(tmp.connect(ssid, acc), VALIDATE_TIMEOUT)
        if tmp.is_demo is not (acc == "demo"):
            return False, "брокер вернул другой тип счёта"
        return True, None
    except Exception as e:
        return False, scrub(tmp.error or str(e) or type(e).__name__, ssid)
    finally:
        try:
            await tmp.disconnect()
        except Exception:
            pass


def _responsive(m) -> bool:
    if not m or not getattr(m, "connected", False):
        return False
    fn = getattr(m, "responsive", None)
    return bool(fn()) if callable(fn) else True


async def apply(uid: str, ssid: str, acc: str, broker: str, source: str) -> None:
    from elog import event
    try:
        ok, reason = await validate(uid, ssid, acc)
        if not ok:
            await _push_state(uid, acc, state="rejected", source=source, fp=fingerprint(ssid), reason=reason)
            await event(uid, "pocket", "warn", f"Новый SSID {NAMES[acc]} не прошёл проверку — оставлен прежний", reason or "")
            return
        s = await get_settings(uid)
        fields, updated = {}, []
        if bound_uid(s, acc) == broker:
            import watch
            fields = {f"po_ssid_{acc}": ssid, f"po_uid_{acc}": broker}
            fields.update(watch.on_ssid_saved(s, fields))
            updated.append(f"основной {NAMES[acc]}")
        accs, extra = s.get("po_accounts", []), []
        for a in accs:
            if a.get("account") == acc and acc_uid(a) == broker and a.get("ssid") != ssid:
                a.update({"ssid": ssid, "po_uid": broker, "ssid_at": iso()})
                extra.append(a)
                updated.append(a["name"])
        if extra:
            fields["po_accounts"] = accs
        live = dict(s.get("po_ssid_live") or {})
        live[acc] = {**(live.get(acc) or {}), "state": "alive", "ok_at": iso(), "checked_at": iso(), "stale_since": None, "reason": None}
        fields["po_ssid_live"] = live
        await update_settings(uid, fields)
        await _push_state(uid, acc, state="applied", source=source, fp=fingerprint(ssid), updated=updated)
        await event(uid, "pocket", "info", f"SSID {NAMES[acc]} обновлён автоматически ({source})", ", ".join(updated))
        await reload(uid, acc, ssid, s, extra)
    except Exception as e:
        log.warning("ssid apply %s %s: %s", uid, acc, type(e).__name__)
        await _push_state(uid, acc, state="rejected", source=source, fp=fingerprint(ssid), reason="внутренняя ошибка проверки")
    finally:
        _busy.discard((uid, acc))


async def reload(uid: str, acc: str, ssid: str, s: dict, extra: list) -> None:
    """Hot reload without redeploy: only connections of this account type that are down or half-dead reconnect with the new
    SSID (a working socket keeps running — the next reconnect picks the new SSID up). po_account / auto_trade are untouched."""
    from elog import event
    from hub import po_for
    from po_client import _FAIL
    _FAIL.pop(hash(ssid), None)
    main = po_for(uid)
    cur = await get_settings(uid)
    mine = getattr(main, "account", None) == acc or (not getattr(main, "connected", False) and s.get("po_account") == acc and s.get("po_autoconnect"))
    if mine and not _responsive(main) and cur.get(f"po_ssid_{acc}") == ssid:
        try:
            main.error = None
            await asyncio.wait_for(main.connect(ssid, acc), VALIDATE_TIMEOUT)
            await event(uid, "pocket", "info", f"Pocket Option переподключён с новым SSID ({acc})")
        except Exception as e:
            await event(uid, "pocket", "error", f"Переподключение с новым SSID не удалось ({acc})", scrub(e, ssid))
    if acc == "real" and cur.get("po_ssid_real") == ssid:
        import recon
        pm = recon._real.get(uid)
        if pm and not _responsive(pm):
            try:
                await pm.disconnect()
                pm.error = None
                await recon.real_feed(uid, force=True)
            except Exception as e:
                await event(uid, "pocket", "error", "REAL-котировки: переподключение с новым SSID не удалось", scrub(e, ssid))
    if extra:
        import poaccounts
        for a in extra:
            m = poaccounts._mgr.get((uid, a["id"]))
            if m is None or not _responsive(m):
                try:
                    if m is not None:
                        await m.disconnect()
                    await poaccounts.connected(uid, a)
                except Exception as e:
                    await event(uid, "pocket", "error", f"Счёт «{a['name']}»: переподключение с новым SSID не удалось", scrub(e, ssid))


# ---------- health ----------

def live_state(uid: str, s: dict, acc: str) -> tuple:
    """(alive | stale | idle, reason) from the live connections of this account type — same dead-socket rule as the doctor (PR #24)."""
    from hub import po_for
    main = po_for(uid)
    feeds = [main] if getattr(main, "account", None) == acc else []
    if acc == "real":
        import recon
        pm = recon._real.get(uid)
        if pm is not None:
            feeds.append(pm)
    for m in feeds:
        if getattr(m, "connected", False):
            if _responsive(m):
                return "alive", None
            note = getattr(m, "stall_note", None)
            return "stale", scrub(note() if callable(note) else "соединение не отвечает", s.get(f"po_ssid_{acc}"))
    for m in ([main] if s.get("po_account") == acc and s.get("po_autoconnect") else []) + feeds[1:]:
        if not getattr(m, "connected", False) and getattr(m, "error", None):
            return "stale", scrub(m.error, s.get(f"po_ssid_{acc}"))
    return "idle", None


def app_url() -> str:
    for o in os.environ.get("CORS_ORIGINS", "").split(","):
        o = o.strip().rstrip("/")
        if o.startswith("https://"):
            return o
    return ""


async def health(uid: str, force: bool = False) -> dict:
    t = time.time()
    if not force and t - _last_health.get(uid, 0) < HEALTH_EVERY_S:
        return {}
    _last_health[uid] = t
    s = await get_settings(uid)
    live = dict(s.get("po_ssid_live") or {})
    msgs = []
    for acc in ACCS:
        if not s.get(f"po_ssid_{acc}"):
            continue
        h = dict(live.get(acc) or {})
        state, reason = live_state(uid, s, acc)
        if state == "idle":
            last = h.get("probed_at")
            if not last or now() - datetime.fromisoformat(last) >= PROBE_EVERY:
                import watch
                ok, err = await watch._probe(uid, s, acc)
                h["probed_at"] = iso()
                state, reason = ("alive", None) if ok else ("stale", scrub(err, s.get(f"po_ssid_{acc}")))
            else:
                state, reason = h.get("state") or "idle", h.get("reason")
        h.update(state=state, reason=reason, checked_at=iso())
        if state == "alive":
            h.update(ok_at=iso(), stale_since=None)
        elif state == "stale":
            h["stale_since"] = h.get("stale_since") or iso()
            due = not h.get("notified_at") or now() - datetime.fromisoformat(h["notified_at"]) >= NOTIFY_EVERY
            if due and now() - datetime.fromisoformat(h["stale_since"]) >= STALE_NOTIFY_AFTER:
                h["notified_at"] = iso()
                msgs.append(alert_text(acc, h, s))
        live[acc] = h
    await update_settings(uid, {"po_ssid_live": live})
    if msgs:
        from engine import send_tg
        for m in msgs:
            await send_tg(uid, m)
    return live


def alert_text(acc: str, h: dict, s: dict) -> str:
    ok = h.get("ok_at")
    ago = f"последний ответ брокера {int((now() - datetime.fromisoformat(ok)).total_seconds() // 3600)} ч назад" if ok else "успешного ответа брокера ещё не было"
    url = app_url()
    return (f"🔑 Pocket Option {NAMES[acc]}: SSID устарел или соединение не отвечает ({h.get('reason') or 'нет ответа'}; {ago}). "
            f"Помощник в вашем браузере сам откроет Pocket Option и пришлёт свежий SSID; если помощник не установлен — "
            f"{'откройте ' + url + ' → ' if url else ''}панель Pocket Option → «Обновить SSID». Бот не меняет счёт и не ставит сделки сам.")


async def health_all() -> None:
    async for raw in db.settings.find({"$or": [{"po_ssid_demo": {"$nin": ["", None]}}, {"po_ssid_real": {"$nin": ["", None]}}]}, {"_id": 1}):
        try:
            await health(raw["_id"])
        except Exception as e:
            log.warning("ssid health %s: %s", raw["_id"], type(e).__name__)


def view(s: dict) -> dict:
    """Merged into watch.ssid_view: live state, hours since saved and since the last good broker answer (no SSID inside)."""
    out, t = {}, now()
    for acc in ACCS:
        if not s.get(f"po_ssid_{acc}"):
            continue
        h = (s.get("po_ssid_live") or {}).get(acc) or {}
        saved = ((s.get("po_ssid_meta") or {}).get(acc) or {}).get("saved_at")
        out[acc] = {"state": h.get("state") or "idle", "reason": h.get("reason"), "ok_at": h.get("ok_at"), "stale_since": h.get("stale_since"),
                    "live_checked_at": h.get("checked_at"), "updated_h": round((t - datetime.fromisoformat(saved)).total_seconds() / 3600, 1) if saved else None,
                    "ok_ago_h": round((t - datetime.fromisoformat(h["ok_at"])).total_seconds() / 3600, 1) if h.get("ok_at") else None,
                    "fp": fingerprint(s.get(f"po_ssid_{acc}")), "po_uid": bound_uid(s, acc) or None}
    return out


# ---------- push token + userscript ----------

def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def token_uid(token: str) -> Optional[str]:
    if not token or len(token) < 30 or len(token) > 200:
        return None
    h = _h(token)
    doc = await db.po_push_tokens.find_one({"hash": h}, {"_id": 1, "hash": 1})
    return doc["_id"] if doc and hmac.compare_digest(doc["hash"], h) else None


def trusted_api(request: Request) -> set:
    """Public https origins of this backend (the helper posts here); the app origins too, for setups that proxy /api."""
    out = {o.strip().rstrip("/") for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip().startswith("https://")}
    for v in (os.environ.get("BACKEND_PUBLIC_URL", ""), f"https://{os.environ['RAILWAY_PUBLIC_DOMAIN']}" if os.environ.get("RAILWAY_PUBLIC_DOMAIN") else ""):
        if v.startswith("https://"):
            out.add(v.rstrip("/"))
    for hdr in ("x-forwarded-host", "host"):
        host = (request.headers.get(hdr) or "").split(",")[0].strip()
        if re.fullmatch(r"[A-Za-z0-9.\-]+(:\d+)?", host) and host.split(":")[0] not in ("localhost", "127.0.0.1") and "." in host:
            out.add(f"https://{host}")
    return out


def check_api(request: Request, api: str) -> str:
    api = (api or "").strip().rstrip("/")
    if not re.fullmatch(r"https://[A-Za-z0-9.\-]+(:\d+)?", api):
        raise HTTPException(400, "Адрес API должен быть https://…")
    if api not in trusted_api(request):
        raise HTTPException(400, "Адрес API не совпадает с адресом этого сервера — помощник не создан")
    return api


USERSCRIPT = r"""// ==UserScript==
// @name         Signal Hub · свежий SSID Pocket Option
// @namespace    signal-hub-po-ssid
// @version      1.0
// @description  Когда вы вошли в Pocket Option в этом браузере, передаёт свежий SSID (сообщение 42["auth",…]) вашему боту по HTTPS. Ничего не покупает и не меняет счёт.
// @match        https://pocketoption.com/*
// @match        https://*.pocketoption.com/*
// @match        https://po.trade/*
// @match        https://*.po.trade/*
// @match        https://pocket-option.com/*
// @run-at       document-start
// @noframes
// @grant        GM_xmlhttpRequest
// @grant        unsafeWindow
// @connect      __HOST__
// ==/UserScript==
(function () {
  "use strict";
  const API = __API__;
  const TOKEN = __TOKEN__;
  const sent = new Set();
  function push(frame) {
    if (typeof frame !== "string" || !frame.startsWith('42["auth"') || frame.indexOf('"session"') < 0 || sent.has(frame)) return;
    sent.add(frame);
    GM_xmlhttpRequest({ method: "POST", url: API + "/api/po/ssid", timeout: 30000,
      headers: { "Content-Type": "application/json", "X-PO-Push-Token": TOKEN },
      data: JSON.stringify({ ssid: frame, source: "userscript" }) });
  }
  window.addEventListener("message", function (e) {
    // Tampermonkey's sandboxed `window` is not the page's WindowProxy, so the sender is checked by origin (the page itself; @noframes)
    if (e.origin === location.origin && e.data && typeof e.data.__shSsid === "string") push(e.data.__shSsid);
  });
  function hook(win, post) {
    const proto = win.WebSocket && win.WebSocket.prototype;
    if (!proto || proto.__shHooked) return;
    const send = proto.send;
    proto.send = function (d) {
      try { if (typeof d === "string" && d.startsWith('42["auth"') && d.indexOf('"session"') > 0) post(d); } catch (e) {}
      return send.apply(this, arguments);
    };
    proto.__shHooked = true;
  }
  try {
    const s = document.createElement("script");
    s.textContent = "(" + hook.toString() + ")(window, function (d) { window.postMessage({ __shSsid: d }, location.origin); });";
    (document.head || document.documentElement).appendChild(s);
    s.remove();
  } catch (e) {}
  try { if (typeof unsafeWindow !== "undefined") hook(unsafeWindow, push); } catch (e) {}
})();
"""


def userscript(api: str, token: str) -> str:
    return (USERSCRIPT.replace("__HOST__", api.split("//", 1)[1].split(":")[0])
            .replace("__API__", json.dumps(api)).replace("__TOKEN__", json.dumps(token)))


# ---------- API ----------

class PushIn(BaseModel):
    ssid: str = Field(min_length=10, max_length=5000)
    account: Optional[Literal["demo", "real"]] = None
    source: str = Field("helper", max_length=20, pattern=r"^[a-z_\-]+$")


class HelperIn(BaseModel):
    api: str = Field(min_length=9, max_length=200)


CODES = {"validating": 202, "same": 200, "invalid": 400, "unbound": 409, "other_account": 409, "rate_limited": 429, "busy": 429}


def _https(request: Request) -> None:
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if proto == "http":
        raise HTTPException(400, "Только по HTTPS")


@router.post("")
async def push_ssid(body: PushIn, request: Request, x_po_push_token: str = Header(None)):
    """Fresh SSID from the user's browser helper (X-PO-Push-Token) or from the logged-in app. Never returns the SSID."""
    _https(request)
    ip = (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "") or "").split(",")[0].strip()
    if x_po_push_token is not None:
        if _bad_token(ip):
            raise HTTPException(429, "Слишком много неверных ключей — подождите 10 минут")
        uid = await token_uid(x_po_push_token)
        if not uid:
            _bad_tokens.setdefault(ip, []).append(time.time())
            raise HTTPException(401, "Ключ помощника недействителен — создайте скрипт заново в приложении")
        source = body.source if body.source in ("userscript", "extension", "helper") else "helper"
    else:
        uid = (await get_current_user(request))["user_id"]
        source = "app"
    out = await submit(uid, body.ssid, source, body.account)
    return JSONResponse({k: v for k, v in out.items() if k in ("status", "account", "po_uid", "info", "updated")}, status_code=CODES.get(out["status"], 200))


@router.get("/status")
async def status(u: dict = Depends(get_current_user)):
    import watch
    uid = u["user_id"]
    s = await get_settings(uid)
    tok = await db.po_push_tokens.find_one({"_id": uid}, {"_id": 0, "issued_at": 1})
    return {"accounts": watch.ssid_view(s), "push": s.get("po_ssid_push") or {},
            "helpers": {"extension_linked": bool(s.get("yt_ext_token_hash")), "extension_po_at": s.get("po_ext_ssid_at"),
                        "extension_po_info": s.get("po_ext_ssid_info"), "userscript_issued": (tok or {}).get("issued_at")},
            "auto_login": AUTO_LOGIN}


@router.post("/check")
async def check_now(u: dict = Depends(get_current_user)):
    if not await _allow(u["user_id"], "check", 6, timedelta(minutes=10)):
        raise HTTPException(429, "Проверка уже запускалась — подождите несколько минут")
    await health(u["user_id"], force=True)
    return await status(u)


@router.post("/helper")
async def helper(body: HelperIn, request: Request, u: dict = Depends(get_current_user)):
    """New personal push token (the previous one stops working) + ready userscript. The token is shown only in this answer."""
    _https(request)
    api = check_api(request, body.api)
    if not await _allow(u["user_id"], "helper", 10, timedelta(hours=1)):
        raise HTTPException(429, "Слишком много новых ключей за час")
    token = "po_" + secrets.token_urlsafe(32)
    await db.po_push_tokens.update_one({"_id": u["user_id"]}, {"$set": {"hash": _h(token), "issued_at": iso()}}, upsert=True)
    return {"userscript": userscript(api, token), "issued_at": iso(), "api": api}


@router.delete("/helper")
async def revoke(u: dict = Depends(get_current_user)):
    await db.po_push_tokens.delete_one({"_id": u["user_id"]})
    return {"ok": True}
