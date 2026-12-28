"""Chrome helper extension: uploads YouTube cookies (on install, on new channel, every 6 h) and catches the Pocket Option
42["auth",...] message from the PO site websocket, refreshing SSIDs of the main and extra accounts (opens PO in a
background tab when the bot needs a fresh one)."""
import hashlib
import io
import json
import os
import secrets
import zipfile

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel

from auth import get_current_user
from db import db, get_settings, iso, now, update_settings

router = APIRouter(prefix="/api/youtube/ext")
MAX_AGE_H = 6

PO_SITES = ["https://pocketoption.com/*", "https://*.pocketoption.com/*", "https://po.trade/*", "https://*.po.trade/*", "https://pocket-option.com/*"]
PO_URL = {"demo": "https://pocketoption.com/en/cabinet/demo-quick-high-low/", "real": "https://pocketoption.com/en/cabinet/quick-high-low/"}

PO_HOOK = r"""(() => {
  const send = WebSocket.prototype.send;
  WebSocket.prototype.send = function (data) {
    try { if (typeof data === "string" && data.startsWith('42["auth"') && data.indexOf('"session"') > 0) window.postMessage({ __shSsid: data }, "*"); } catch (e) {}
    return send.apply(this, arguments);
  };
})();
"""

PO_RELAY = r"""window.addEventListener("message", (e) => {
  if (e.source === window && e.data && typeof e.data.__shSsid === "string") chrome.runtime.sendMessage({ ssid: e.data.__shSsid });
});
"""

MANIFEST = {
    "manifest_version": 3, "name": "Signal Hub · помощник бота", "version": "2.3",
    "description": "Передаёт в торгового бота cookies YouTube и свежий SSID Pocket Option.",
    "permissions": ["cookies", "alarms", "storage", "tabs"], "background": {"service_worker": "background.js"},
    "action": {"default_title": "Отправить cookies YouTube и проверить SSID Pocket Option"},
    "content_scripts": [
        {"matches": PO_SITES, "js": ["po_hook.js"], "run_at": "document_start", "world": "MAIN", "all_frames": False},
        {"matches": PO_SITES, "js": ["po_relay.js"], "run_at": "document_start"},
    ],
}

BACKGROUND = r"""importScripts("config.js");
const API_BASE = typeof API === "string" ? API : APP;
const DOMAINS = ["youtube.com", "google.com"];
async function collect() {
  const all = [];
  for (const d of DOMAINS) all.push(...(await chrome.cookies.getAll({ domain: d })));
  return all.map((c) => ({ domain: c.domain, hostOnly: c.hostOnly, path: c.path, secure: c.secure, expirationDate: c.expirationDate || 0, name: c.name, value: c.value }));
}
async function badge(text, color) { try { await chrome.action.setBadgeText({ text }); await chrome.action.setBadgeBackgroundColor({ color }); } catch (e) {} }
async function push(force) {
  try {
    const h = { "X-Ext-Token": TOKEN, "Content-Type": "application/json" };
    if (!force) {
      const r = await fetch(API_BASE + "/api/youtube/ext/need", { headers: h });
      if (!r.ok) return badge("!", "#FF3B30");
      if (!(await r.json()).need) return;
    }
    const cookies = await collect();
    if (!cookies.some((c) => c.domain.includes("youtube.com"))) return badge("вход", "#F5A623");
    const r = await fetch(API_BASE + "/api/youtube/ext/push", { method: "POST", headers: h, body: JSON.stringify({ cookies }) });
    await badge(r.ok ? "ok" : "!", r.ok ? "#00C853" : "#FF3B30");
  } catch (e) { badge("!", "#FF3B30"); }
}
const H = () => ({ "X-Ext-Token": TOKEN, "Content-Type": "application/json" });
const bgTabs = {};
chrome.runtime.onMessage.addListener((m, sender) => {
  if (!m || typeof m.ssid !== "string") return;
  if (!isPocketUrl(sender.url)) return;
  cacheOpenWallet(sender, m.ssid);
  fetch(API_BASE + "/api/youtube/ext/po-ssid", { method: "POST", headers: H(), body: JSON.stringify({ ssid: m.ssid }) })
    .then((r) => badge(r.ok ? "PO" : "!", r.ok ? "#00C853" : "#FF3B30")).catch(() => badge("!", "#FF3B30"));
  const id = sender.tab && sender.tab.id;
  if (id && bgTabs[id]) { delete bgTabs[id]; setTimeout(() => chrome.tabs.remove(id).catch(() => {}), 3000); }
});
async function poCheck(force) {
  try {
    const r = await fetch(API_BASE + "/api/youtube/ext/po-need" + (force ? "?force=1" : ""), { headers: H() });
    if (!r.ok) return;
    for (const url of (await r.json()).open || []) {
      const t = await chrome.tabs.create({ url, active: false });
      bgTabs[t.id] = true;
      setTimeout(() => { if (bgTabs[t.id]) { delete bgTabs[t.id]; chrome.tabs.remove(t.id).catch(() => {}); } }, 90000);
    }
  } catch (e) {}
}
function tick(force) { push(force); poCheck(force); }
chrome.runtime.onInstalled.addListener(() => { chrome.alarms.create("yt", { periodInMinutes: 15 }); tick(true); });
chrome.runtime.onStartup.addListener(() => { chrome.alarms.create("yt", { periodInMinutes: 15 }); tick(false); });
chrome.alarms.onAlarm.addListener(() => tick(false));
chrome.action.onClicked.addListener(() => tick(true));
"""


def _h(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()


@router.get("/extension.zip")
async def extension(request: Request, app: str = Query(..., pattern=r"^https://[A-Za-z0-9.\-]+(:\d+)?$"),
                    api: str = Query(None, pattern=r"^https://[A-Za-z0-9.\-]+(:\d+)?$"), u: dict = Depends(get_current_user)):
    trusted = {origin.strip().rstrip("/") for origin in os.environ["CORS_ORIGINS"].split(",") if origin.strip() != "*"}
    if app not in trusted:
        raise HTTPException(400, "Адрес приложения не входит в доверенные CORS_ORIGINS — помощник не создан")
    # The helper must post to the backend itself: on Railway the app origin serves only the site (its /api/* answers index.html),
    # so a helper built with the app origin never delivered cookies or SSIDs.
    import ssid_refresh
    api = ssid_refresh.check_api(request, api) if api else app
    token = secrets.token_urlsafe(32)
    await update_settings(u["user_id"], {"yt_ext_token_hash": _h(token), "yt_ext_issued": iso()})
    buf = io.BytesIO()
    from open_wallet_extension import BRIDGE, WORKER
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("signal-hub-yt/manifest.json", json.dumps({**MANIFEST,
            "content_scripts": MANIFEST["content_scripts"] + [{"matches": [f"{app}/*"], "js": ["app_bridge.js"], "run_at": "document_start"}],
            "host_permissions": ["https://*.youtube.com/*", "https://*.google.com/*", *PO_SITES, *sorted({f"{app}/*", f"{api}/*"})]}, ensure_ascii=False, indent=1))
        z.writestr("signal-hub-yt/background.js", BACKGROUND + WORKER)
        z.writestr("signal-hub-yt/app_bridge.js", BRIDGE)
        z.writestr("signal-hub-yt/po_hook.js", PO_HOOK)
        z.writestr("signal-hub-yt/po_relay.js", PO_RELAY)
        z.writestr("signal-hub-yt/config.js", f"const APP = {json.dumps(app)};\nconst API = {json.dumps(api)};\nconst TOKEN = {json.dumps(token)};\n")
    return Response(buf.getvalue(), media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="signal-hub-yt.zip"'})


async def _uid(token: str) -> str:
    s = await db.settings.find_one({"yt_ext_token_hash": _h(token or "")}, {"_id": 1}) if token else None
    if not s:
        raise HTTPException(401, "Расширение не привязано — скачайте его заново в приложении")
    return s["_id"]


@router.get("/need")
async def need(x_ext_token: str = Header(None)):
    s = await get_settings(await _uid(x_ext_token))
    at = s.get("yt_cookies_at")
    old = not at or (now() - __import__("datetime").datetime.fromisoformat(at)).total_seconds() > MAX_AGE_H * 3600
    return {"need": bool(s.get("yt_channels")) and (not s.get("yt_cookies") or old or bool(s.get("yt_cookies_need")))}


class PushIn(BaseModel):
    cookies: list


def netscape(rows: list) -> str:
    out = ["# Netscape HTTP Cookie File"]
    for c in rows:
        d = str(c.get("domain", ""))
        if not d or "\t" in str(c.get("value", "")):
            continue
        sub = not c.get("hostOnly") and d.startswith(".")
        out.append("\t".join([d, "TRUE" if sub else "FALSE", c.get("path") or "/", "TRUE" if c.get("secure") else "FALSE",
                              str(int(float(c.get("expirationDate") or 0))), str(c.get("name", "")), str(c.get("value", ""))]))
    return "\n".join(out) + "\n"


@router.post("/push")
async def push(body: PushIn, x_ext_token: str = Header(None)):
    import yt_monitor
    uid = await _uid(x_ext_token)
    txt = netscape(body.cookies[:3000])
    if "youtube.com" not in txt:
        raise HTTPException(400, "В браузере нет входа в YouTube")
    await update_settings(uid, {"yt_cookies": txt, "yt_cookies_at": iso(), "yt_cookies_src": "extension", "yt_cookies_need": False})
    await yt_monitor.sync(yt_monitor.fan_out)
    return {"ok": True, "lines": txt.count("\n") - 1}


@router.get("/status")
async def status(u: dict = Depends(get_current_user)):
    s = await get_settings(u["user_id"])
    return {"linked": bool(s.get("yt_ext_token_hash")), "issued": s.get("yt_ext_issued"), "at": s.get("yt_cookies_at"),
            "src": s.get("yt_cookies_src"), "need": bool(s.get("yt_cookies_need")), "po_at": s.get("po_ext_ssid_at"), "po_info": s.get("po_ext_ssid_info")}


def auth_uid(msg: str) -> str:
    try:
        return parse_auth((msg or "").strip())["uid"]
    except Exception:
        return ""


def parse_auth(msg: str) -> dict:
    """42["auth",{"session":"...","isDemo":1,"uid":123,...}] -> {"demo": bool, "uid": str}."""
    if not msg.startswith('42["auth"'):
        raise HTTPException(400, "Это не сообщение авторизации Pocket Option")
    try:
        body = json.loads(msg[2:])[1]
    except Exception:
        raise HTTPException(400, "Не удалось разобрать сообщение авторизации")
    return {"demo": bool(int(body.get("isDemo", 1))), "uid": str(body.get("uid") or "")}


async def _po_need(uid: str, force: bool) -> list:
    import poaccounts
    import watch
    from hub import po_for
    s = await get_settings(uid)
    need = set()
    for acc, v in watch.ssid_view(s).items():
        if v["level"] in ("soon", "bad"):
            need.add(acc)
    po = po_for(uid)
    if s.get(f"po_ssid_{s['po_account']}") and not po.connected and po.error:
        need.add(s["po_account"])
    for a in s.get("po_accounts", []):
        m = poaccounts._mgr.get((uid, a["id"]))
        if a.get("channels") and (not a.get("ssid") or (m and not m.connected and m.error)):
            need.add(a["account"])
    if force:
        need.add(s["po_account"])
    return [PO_URL[k] for k in ("demo", "real") if k in need]


@router.get("/po-need")
async def po_need(force: int = 0, x_ext_token: str = Header(None)):
    uid = await _uid(x_ext_token)
    s = await get_settings(uid)
    last = s.get("po_ext_opened_at")
    if not force and last and (now() - __import__("datetime").datetime.fromisoformat(last)).total_seconds() < 3000:
        return {"open": []}
    urls = await _po_need(uid, bool(force))
    if urls:
        await update_settings(uid, {"po_ext_opened_at": iso()})
    return {"open": urls}


class SsidIn(BaseModel):
    ssid: str


@router.post("/po-ssid")
async def po_ssid(body: SsidIn, x_ext_token: str = Header(None)):
    """Fresh SSID from the PO site: refreshes the main account of that type and extra accounts with the same PO uid, only after
    the broker accepted it on a separate connection (ssid_refresh); the old SSID stays on failure, the active account never changes."""
    import ssid_refresh
    uid = await _uid(x_ext_token)
    out = await ssid_refresh.submit(uid, body.ssid[:5000], "extension")
    if out["status"] == "invalid" and not out.get("account"):
        return {"ok": False, "ignored": "not a trading-socket auth frame"}
    await update_settings(uid, {"po_ext_ssid_at": iso(), "po_ext_ssid_info": out["info"]})
    return {"ok": out["status"] in ("validating", "same"), "status": out["status"], "updated": out["updated"] if out["status"] in ("validating", "same") else [],
            "account": out.get("account"), "po_uid": out.get("po_uid")}
