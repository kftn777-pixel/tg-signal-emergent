"""Extra Pocket Option accounts: each bound to chosen signal channels; SSID stored once on the server and kept connected 24/7."""
import asyncio
import logging
import uuid
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from auth import get_current_user
from db import get_settings, iso, update_settings
from po_client import PocketManager

log = logging.getLogger("poacc")
router = APIRouter(prefix="/api/po-accounts")
OVERRIDES = ("fixed_amount", "percent", "max_daily_loss", "max_trades_per_day")
_mgr: dict = {}
_locks: dict = {}


def mgr(uid: str, aid: str) -> PocketManager:
    m = _mgr.get((uid, aid))
    if m is None:
        m = _mgr[(uid, aid)] = PocketManager()
        m.uid = uid
    return m


def connected_managers(uid: str) -> list[PocketManager]:
    return [m for (owner, _), m in _mgr.items() if owner == uid and m.connected]


def route(s: dict, channel_id) -> Optional[dict]:
    cid = str(channel_id)
    return next((a for a in s.get("po_accounts", []) if a.get("ssid") and cid in a.get("channels", [])), None)


def apply(s: dict, a: dict) -> dict:
    return {**s, **{k: a[k] for k in OVERRIDES if a.get(k) is not None}}


async def connected(uid: str, a: dict) -> PocketManager:
    """Manager of this account, connecting on demand (one attempt at a time)."""
    m = mgr(uid, a["id"])
    if m.connected and m.account == a["account"]:
        return m
    lock = _locks.setdefault((uid, a["id"]), asyncio.Lock())
    async with lock:
        if not (m.connected and m.account == a["account"]):
            try:
                await m.connect(a["ssid"], a["account"])
            except Exception as e:
                log.info("po acc %s connect: %s", a["id"], e)
    return m


async def set_step(uid: str, aid: str, step: int) -> None:
    from db import db
    await db.settings.update_one({"_id": uid, "po_accounts.id": aid}, {"$set": {"po_accounts.$.mg_step": step}})


def _view(uid: str, a: dict) -> dict:
    m = _mgr.get((uid, a["id"]))
    return {**{k: v for k, v in a.items() if k != "ssid"}, "has_ssid": bool(a.get("ssid")),
            "connected": bool(m and m.connected), "connecting": bool(m and m.connecting), "error": m.error if m else None}


async def _save(uid: str, accs: list) -> None:
    await update_settings(uid, {"po_accounts": accs})


@router.get("")
async def list_accounts(u: dict = Depends(get_current_user)):
    s = await get_settings(u["user_id"])
    out = []
    for a in s.get("po_accounts", []):
        v = _view(u["user_id"], a)
        m = _mgr.get((u["user_id"], a["id"]))
        if m and m.connected:
            try:
                v["balance"] = round(await m.balance(), 2)
            except Exception:
                v["balance"] = None
        out.append(v)
    return out


class AccIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    account: str = Field("demo", pattern="^(demo|real)$")
    ssid: Optional[str] = Field(None, max_length=5000)
    channels: List[str] = []
    fixed_amount: Optional[float] = Field(None, ge=1)
    percent: Optional[float] = Field(None, gt=0, le=100)
    max_daily_loss: Optional[float] = Field(None, ge=0)
    max_trades_per_day: Optional[int] = Field(None, ge=1)


def _taken(accs: list, aid: str, channels: list) -> list:
    """A channel trades on one extra account only: newly chosen channels leave other accounts."""
    for a in accs:
        if a["id"] != aid:
            a["channels"] = [c for c in a.get("channels", []) if c not in channels]
    return accs


@router.post("")
async def create(body: AccIn, u: dict = Depends(get_current_user)):
    s = await get_settings(u["user_id"])
    a = {"id": str(uuid.uuid4())[:8], **body.model_dump(), "ssid": _fix((body.ssid or "").strip()), "created_at": iso()}
    accs = _taken(s.get("po_accounts", []), a["id"], a["channels"]) + [a]
    await _save(u["user_id"], accs)
    if a["ssid"]:
        asyncio.create_task(connected(u["user_id"], a))
    return _view(u["user_id"], a)


@router.put("/{aid}")
async def update(aid: str, body: AccIn, u: dict = Depends(get_current_user)):
    s = await get_settings(u["user_id"])
    accs = s.get("po_accounts", [])
    a = next((x for x in accs if x["id"] == aid), None)
    if not a:
        raise HTTPException(404, "Счёт не найден")
    old = (a.get("ssid"), a["account"])
    a.update({k: v for k, v in body.model_dump().items() if k != "ssid"})
    if body.ssid and body.ssid.strip():
        a["ssid"] = _fix(body.ssid.strip())
    await _save(u["user_id"], _taken(accs, aid, a["channels"]))
    if (a.get("ssid"), a["account"]) != old:
        await mgr(u["user_id"], aid).disconnect()
    if a.get("ssid"):
        asyncio.create_task(connected(u["user_id"], a))
    return _view(u["user_id"], a)


@router.delete("/{aid}")
async def delete(aid: str, u: dict = Depends(get_current_user)):
    s = await get_settings(u["user_id"])
    if not any(x["id"] == aid for x in s.get("po_accounts", [])):
        raise HTTPException(404, "Счёт не найден")
    await _save(u["user_id"], [x for x in s.get("po_accounts", []) if x["id"] != aid])
    m = _mgr.pop((u["user_id"], aid), None)
    if m:
        await m.disconnect()
    return {"ok": True}


@router.post("/{aid}/connect")
async def connect_now(aid: str, u: dict = Depends(get_current_user)):
    s = await get_settings(u["user_id"])
    a = next((x for x in s.get("po_accounts", []) if x["id"] == aid), None)
    if not a or not a.get("ssid"):
        raise HTTPException(400, "Введите SSID счёта")
    m = await connected(u["user_id"], a)
    if not m.connected:
        raise HTTPException(400, f"Не удалось подключиться: {m.error}")
    return {"ok": True, "balance": round(await m.balance(), 2), "is_demo": m.is_demo}


async def keep_loop() -> None:
    """Keep every bound account connected on the server, browser or not."""
    from db import db
    while True:
        await asyncio.sleep(300)
        try:
            async for s in db.settings.find({"po_accounts.0": {"$exists": True}}, {"_id": 1, "po_accounts": 1}):
                for a in s["po_accounts"]:
                    if a.get("ssid") and a.get("channels") and not mgr(s["_id"], a["id"]).connected:
                        await connected(s["_id"], a)
        except Exception as e:
            log.warning("po acc keep: %s", e)


@router.get("/{aid}/chart")
async def chart(aid: str, u: dict = Depends(get_current_user)):
    """Balance line (stored after each trade; older trades reconstructed back from the current balance) + cumulative P/L per channel."""
    from db import db
    uid = u["user_id"]
    s = await get_settings(uid)
    a = next((x for x in s.get("po_accounts", []) if x["id"] == aid), None)
    if not a:
        raise HTTPException(404, "Счёт не найден")
    rows = await db.trades.find({"user_id": uid, "kind": "pocket", "po_acc": aid, "status": "closed"},
                                {"_id": 0, "channel_id": 1, "channel": 1, "profit": 1, "closed_at": 1, "balance_after": 1}).sort("closed_at", 1).to_list(5000)
    m = _mgr.get((uid, aid))
    live = None
    if m and m.connected:
        try:
            live = round(await m.balance(), 2)
        except Exception:
            live = None
    bal = [r.get("balance_after") for r in rows]
    anchor = live if live is not None else next((b for b in reversed(bal) if b is not None), None)
    if anchor is not None:
        cur = anchor
        for i in range(len(rows) - 1, -1, -1):
            if bal[i] is None:
                bal[i] = round(cur, 2)
            cur = bal[i] - (rows[i].get("profit") or 0)
    titles = {str(c["id"]): c.get("title") for c in s["tg_channels"] + s.get("yt_channels", []) + s.get("own_channels", [])}
    cum, pts = {}, []
    start = round(bal[0] - (rows[0].get("profit") or 0), 2) if rows and bal[0] is not None else anchor
    if rows:
        pts.append({"n": 0, "balance": start})
    for i, r in enumerate(rows):
        k = str(r.get("channel_id"))
        cum[k] = round(cum.get(k, 0) + (r.get("profit") or 0), 2)
        pts.append({"n": i + 1, "time": r["closed_at"], "balance": bal[i], **{f"ch_{c}": v for c, v in cum.items()}})
    chs = [{"key": f"ch_{c}", "id": c, "title": titles.get(c) or c, "profit": v} for c, v in sorted(cum.items(), key=lambda x: -x[1])]
    return {"points": pts, "channels": chs, "start": start, "balance": anchor, "profit": round(sum(cum.values()), 2), "trades": len(rows)}


def _fix(v: str) -> str:
    from po_client import fix_ssid
    if not v:
        return v
    try:
        return fix_ssid(v)
    except ValueError as e:
        raise HTTPException(400, str(e))
