"""Имитация сессий трейдера в СОБСТВЕННОМ тестовом канале пользователя: настоящие посты Telegram по расписанию.

Тексты, скриншоты и таблица «Торговый сигнал» готовятся заранее (scripts/tg_sim) и передаются в POST /api/tg-sim/start;
сервер публикует их в нужные секунды, ведёт журнал (GET /api/tg-sim/status) и останавливается по POST /api/tg-sim/stop.
Публикация разрешена только если:
- канал есть в настройках пользователя и у него включено «только виртуально» (virtual_channel.FLAG) — проверяется перед
  стартом и перед КАЖДЫМ постом (флаг сняли → имитация остановлена);
- владелец канала (creator) — сам пользователь (его аккаунт Telegram в приложении), а постящий аккаунт имеет право постить.
Способы: запасной бот приложения (Bot API, бот — админ канала с правом публикации) — пост приходит в сессию пользователя
как обычное сообщение канала; иначе — аккаунт пользователя (Telethon): Telegram не присылает клиенту его же сообщения,
поэтому отправленное сообщение сразу передаётся в тот же обработчик входящих (tg_client._handler), что и пост трейдера.
Токен бота и сессия никогда не возвращаются в ответах и не пишутся в журнал."""
import asyncio
import base64
import io
import json
import logging
import time
import types
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from typing import List, Optional

from auth import get_current_user
from db import db, iso

import virtual_channel

log = logging.getLogger("tg_sim")
router = APIRouter(prefix="/api/tg-sim")
API = "https://api.telegram.org"
MAX_MESSAGES = 200
MAX_AHEAD_S = 3 * 3600
LATE_SKIP_S = 20  # a message more than this late (e.g. after a server restart) is not posted: timing would be wrong
_tasks: dict = {}


class SimMessage(BaseModel):
    at: float  # unix time the trader posts it
    kind: str = Field("text", pattern="^(text|photo)$")
    text: str = Field("", max_length=4000)  # text, or caption of a photo
    image_b64: str = ""
    reply_to: Optional[int] = None  # index of an earlier message of this run
    session: int = 0
    label: str = Field("", max_length=200)


class StartIn(BaseModel):
    channel_id: str
    method: str = Field("auto", pattern="^(auto|bot|user)$")
    name: str = Field("", max_length=200)
    messages: List[SimMessage]
    ledger: list = []


class StopIn(BaseModel):
    run_id: str


class NotifyIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


def _token(s: dict) -> str:
    return s.get("tg_bot_token") or ""


async def _bot(token: str, method: str, data: dict = None, files: dict = None) -> dict:
    async with httpx.AsyncClient(timeout=40) as c:
        r = await c.post(f"{API}/bot{token}/{method}", data=data, files=files)
    out = r.json()
    if not out.get("ok"):
        raise RuntimeError(out.get("description") or method)
    return out["result"]


def _tg(uid: str):
    import hub
    return hub.tg_for(uid)


async def check(uid: str, channel_id) -> dict:
    """Who can post into the channel and whether it is the user's own channel. Read-only."""
    s = await virtual_channel._engine().get_settings(uid)
    ch = virtual_channel.channel_of(s, channel_id)
    out = {"channel_id": str(channel_id), "in_settings": bool(ch), "title": (ch or {}).get("title"),
           "virtual_only": virtual_channel.flagged(ch), "user": {}, "bot": {}, "method": None, "owner_ok": False, "reasons": []}
    tg = _tg(uid)
    me_id = getattr(getattr(tg, "me", None), "id", None)
    if tg.authorized:
        try:
            ent = await tg.client.get_entity(int(channel_id))
            perm = await tg.client.get_permissions(ent, "me")
            out["user"] = {"authorized": True, "title": getattr(ent, "title", None), "creator": bool(getattr(perm, "is_creator", False)),
                           "admin": bool(getattr(perm, "is_admin", False)),
                           "can_post": bool(getattr(perm, "is_creator", False) or getattr(perm, "post_messages", False)),
                           "broadcast": bool(getattr(ent, "broadcast", False))}
        except Exception as e:  # noqa: BLE001
            out["user"] = {"authorized": True, "error": type(e).__name__ + ": " + str(e)[:200]}
    else:
        out["user"] = {"authorized": False}
    token = _token(s)
    if token:
        try:
            bme = await _bot(token, "getMe")
            chat = await _bot(token, "getChat", {"chat_id": str(channel_id)})
            admins = await _bot(token, "getChatAdministrators", {"chat_id": str(channel_id)})
            mine = next((a for a in admins if (a.get("user") or {}).get("id") == bme.get("id")), None) or {}
            creator = next((a for a in admins if a.get("status") == "creator"), None) or {}
            out["bot"] = {"configured": True, "username": bme.get("username"), "title": chat.get("title"), "type": chat.get("type"),
                          "admin": bool(mine), "can_post": bool(mine.get("can_post_messages")) or mine.get("status") == "creator",
                          "creator_is_user": bool(me_id or s.get("tg_owner_id")) and (creator.get("user") or {}).get("id") in {me_id, s.get("tg_owner_id")}}
        except Exception as e:  # noqa: BLE001
            out["bot"] = {"configured": True, "error": str(e)[:200]}
    else:
        out["bot"] = {"configured": False}
    out["owner_ok"] = bool(out["user"].get("creator") or out["bot"].get("creator_is_user"))
    eng = virtual_channel._engine()
    hooks = {name: bool(getattr(getattr(eng, name, None), "virtual_channel", False)) for name in ("process_signal", "run_real", "place_any")}
    probe = await virtual_channel.ctx_blocked({"uid": uid, "channel_id": (ch or {}).get("id"), "ch": None, "sig_id": None}) if ch else False
    out["guard"] = {**hooks, "run_real_refuses_channel": probe}
    if not (all(hooks.values()) and probe):
        out["reasons"].append("защита «только виртуально» не активна в движке")
    if not ch:
        out["reasons"].append("канала нет в настройках")
    if not out["virtual_only"]:
        out["reasons"].append("у канала не включено «только виртуально»")
    if not out["owner_ok"]:
        out["reasons"].append("канал не принадлежит пользователю (создатель — другой аккаунт или проверить не удалось)")
    if out["bot"].get("can_post") and out["bot"].get("type") == "channel":
        out["method"] = "bot"
    elif out["user"].get("can_post"):
        out["method"] = "user"
    else:
        out["reasons"].append("ни бот, ни аккаунт пользователя не могут публиковать в канал")
    out["ok"] = not out["reasons"]
    return out


async def post(uid: str, method: str, channel_id, m: dict, reply_mid) -> int:
    """Publishes one message; returns its Telegram message id."""
    cid = int(channel_id)
    img = base64.b64decode(m["image_b64"]) if m.get("kind") == "photo" else None
    if method == "bot":
        token = _token(await virtual_channel._engine().get_settings(uid))
        data = {"chat_id": str(cid)}
        if reply_mid:
            data["reply_parameters"] = json.dumps({"message_id": reply_mid, "allow_sending_without_reply": True})
        if img is not None:
            if m.get("text"):
                data["caption"] = m["text"]
            r = await _bot(token, "sendPhoto", data, files={"photo": ("screen.png", img, "image/png")})
        else:
            r = await _bot(token, "sendMessage", {**data, "text": m["text"]})
        return r["message_id"]
    tg = _tg(uid)
    if not tg.authorized:
        raise RuntimeError("Telegram пользователя не подключён")
    if img is not None:
        f = io.BytesIO(img)
        f.name = "screen.png"
        msg = await tg.client.send_file(cid, f, caption=m.get("text") or None, reply_to=reply_mid, force_document=False)
    else:
        msg = await tg.client.send_message(cid, m["text"], reply_to=reply_mid)
    # Telegram never echoes a client's own message back as an update: hand it to the same incoming handler
    asyncio.create_task(tg._handler(types.SimpleNamespace(chat_id=msg.chat_id, message=msg)))
    return msg.id


async def _log(run_id: str, line: str) -> None:
    await db.tg_sim_runs.update_one({"_id": run_id}, {"$push": {"log": f"{iso()[11:19]} {line}"}})


async def runner(run_id: str) -> None:
    run = await db.tg_sim_runs.find_one({"_id": run_id})
    if not run:
        return
    uid, cid = run["user_id"], run["channel_id"]
    try:
        msgs = sorted(run["messages"], key=lambda m: m["at"])
        for m in msgs:
            if m.get("status") in ("sent", "error", "missed"):
                continue
            while True:
                cur = await db.tg_sim_runs.find_one({"_id": run_id}, {"_id": 0, "status": 1})
                if (cur or {}).get("status") != "running":
                    return
                wait = m["at"] - time.time()
                if wait <= 0:
                    break
                await asyncio.sleep(min(wait, 2.0))
            if not await virtual_channel.is_virtual(uid, cid):
                await db.tg_sim_runs.update_one({"_id": run_id}, {"$set": {"status": "stopped", "stop_reason": "у канала сняли «только виртуально»",
                                                                           "ended_at": iso()}})
                await _log(run_id, "СТОП: у канала сняли «только виртуально» — дальше не публикую")
                return
            late = time.time() - m["at"]
            i = m["i"]
            if late > LATE_SKIP_S:
                await db.tg_sim_runs.update_one({"_id": run_id}, {"$set": {f"messages.{i}.status": "missed", f"messages.{i}.late_s": round(late, 1)}})
                await _log(run_id, f"#{i} пропущено: опоздание {late:.0f} с (перезапуск сервера?) — {m.get('label')}")
                continue
            reply_mid = None
            if m.get("reply_to") is not None:
                fresh = await db.tg_sim_runs.find_one({"_id": run_id}, {"_id": 0, f"messages": 1})
                reply_mid = (fresh["messages"][m["reply_to"]] or {}).get("tg_message_id")
            t0 = time.time()
            try:
                mid = await post(uid, run["method"], cid, m, reply_mid)
                upd = {f"messages.{i}.status": "sent", f"messages.{i}.tg_message_id": mid, f"messages.{i}.sent_at": iso(),
                       f"messages.{i}.late_s": round(t0 - m["at"], 2), f"messages.{i}.post_s": round(time.time() - t0, 2)}
                await db.tg_sim_runs.update_one({"_id": run_id}, {"$set": upd, "$inc": {"sent": 1}})
                await _log(run_id, f"#{i} опубликовано (id {mid}, +{t0 - m['at']:.1f} с): {m.get('label')}")
            except Exception as e:  # noqa: BLE001
                await db.tg_sim_runs.update_one({"_id": run_id}, {"$set": {f"messages.{i}.status": "error", f"messages.{i}.error": str(e)[:300]}})
                await _log(run_id, f"#{i} ОШИБКА публикации: {type(e).__name__}: {str(e)[:200]}")
        await db.tg_sim_runs.update_one({"_id": run_id, "status": "running"}, {"$set": {"status": "done", "ended_at": iso()}})
        await _log(run_id, "Имитация завершена")
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        log.exception("tg_sim runner")
        await db.tg_sim_runs.update_one({"_id": run_id}, {"$set": {"status": "error", "error": str(e)[:300], "ended_at": iso()}})
    finally:
        _tasks.pop(run_id, None)


def _spawn(run_id: str) -> None:
    t = _tasks.get(run_id)
    if t is None or t.done():
        _tasks[run_id] = asyncio.create_task(runner(run_id))


def _view(run: dict) -> dict:
    run = dict(run)
    run["run_id"] = run.pop("_id")
    run["messages"] = [{k: v for k, v in m.items() if k != "image_b64"} for m in run.get("messages", [])]
    run["local_task"] = run["run_id"] in _tasks
    return run


@router.get("/check")
async def check_ep(channel_id: str, u: dict = Depends(get_current_user)):
    return await check(u["user_id"], channel_id)


@router.post("/start")
async def start(body: StartIn, u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    if not body.messages or len(body.messages) > MAX_MESSAGES:
        raise HTTPException(400, f"Нужно 1…{MAX_MESSAGES} сообщений")
    if await db.tg_sim_runs.find_one({"user_id": uid, "status": "running"}, {"_id": 1}):
        raise HTTPException(409, "Имитация уже идёт — сначала остановите её")
    if await db.tg_sim_toggle.find_one({"_id": uid, "enabled": True}, {"_id": 1}):
        raise HTTPException(409, "Включена непрерывная «Симуляция торговли» — сначала выключите её")
    c = await check(uid, body.channel_id)
    if not c["ok"]:
        raise HTTPException(403, "Публиковать нельзя: " + "; ".join(c["reasons"]))
    method = c["method"] if body.method == "auto" else body.method
    if (method == "bot" and not c["bot"].get("can_post")) or (method == "user" and not c["user"].get("can_post")):
        raise HTTPException(403, f"Способ «{method}» недоступен для этого канала")
    nowt = time.time()
    msgs = []
    for i, m in enumerate(body.messages):
        if not (nowt - 5 <= m.at <= nowt + MAX_AHEAD_S):
            raise HTTPException(400, f"Сообщение #{i}: время вне окна (сейчас … +{MAX_AHEAD_S // 3600} ч)")
        if m.kind == "photo" and not m.image_b64:
            raise HTTPException(400, f"Сообщение #{i}: нет картинки")
        if m.kind == "text" and not m.text.strip():
            raise HTTPException(400, f"Сообщение #{i}: пустой текст")
        if m.reply_to is not None and not (0 <= m.reply_to < i):
            raise HTTPException(400, f"Сообщение #{i}: reply_to должен ссылаться на более раннее сообщение")
        msgs.append({**m.model_dump(), "i": i, "status": "pending"})
    run_id = str(uuid.uuid4())
    await db.tg_sim_runs.insert_one({"_id": run_id, "user_id": uid, "channel_id": int(body.channel_id), "channel": c["title"],
                                     "method": method, "name": body.name, "status": "running", "created_at": iso(), "sent": 0,
                                     "messages": msgs, "ledger": body.ledger, "check": {k: c[k] for k in ("user", "bot", "owner_ok")},
                                     "log": [f"{iso()[11:19]} Старт: {len(msgs)} сообщений, способ «{method}», канал «{c['title']}» (только виртуально)"]})
    _spawn(run_id)
    return {"run_id": run_id, "method": method, "messages": len(msgs), "first_at": min(m.at for m in body.messages),
            "last_at": max(m.at for m in body.messages)}


@router.get("/status")
async def status(run_id: str = "", u: dict = Depends(get_current_user)):
    q = {"user_id": u["user_id"], **({"_id": run_id} if run_id else {})}
    run = await db.tg_sim_runs.find_one(q, sort=[("created_at", -1)])
    if not run:
        raise HTTPException(404, "Имитация не найдена")
    if run["status"] == "running" and run["_id"] not in _tasks:
        _spawn(run["_id"])  # resumed on the current leader (e.g. after a restart); late messages are reported as missed
        await _log(run["_id"], "Продолжение после перезапуска сервера")
    return _view(run)


@router.post("/stop")
async def stop(body: StopIn, u: dict = Depends(get_current_user)):
    r = await db.tg_sim_runs.update_one({"_id": body.run_id, "user_id": u["user_id"], "status": "running"},
                                        {"$set": {"status": "stopped", "stop_reason": "остановлено пользователем", "ended_at": iso()}})
    t = _tasks.pop(body.run_id, None)
    if t:
        t.cancel()
    if r.modified_count:
        await _log(body.run_id, "СТОП по запросу")
    return {"stopped": bool(r.modified_count)}


@router.post("/notify")
async def notify(body: NotifyIn, u: dict = Depends(get_current_user)):
    """Report of the simulation to the user's own Telegram (engine.send_tg → «Избранное»)."""
    import engine
    await engine.send_tg(u["user_id"], body.text, translate=False)
    return {"ok": True}
