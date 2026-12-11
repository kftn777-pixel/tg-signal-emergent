"""Backup Bot API listener: relays channel posts into the signal pipeline when the
Telethon session misses them.  Dedupe happens in tg_deliveries — whichever source
claims {uid}:{chat_id}:{message_id} first processes the post, so a signal is never traded twice."""
import asyncio
import logging

import httpx

from db import db, iso, get_settings

log = logging.getLogger("tg_backup")
API = "https://api.telegram.org"
workers: dict = {}


async def call_tg(token: str, method: str, params: dict = None, client: httpx.AsyncClient = None) -> dict:
    url = f"{API}/bot{token}/{method}"
    if client is not None:
        r = await client.get(url, params=params or {})
    else:
        async with httpx.AsyncClient(timeout=40) as c:
            r = await c.get(url, params=params or {})
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("description") or method)
    return data["result"]


async def bot_info(token: str) -> dict | None:
    try:
        return await call_tg(token, "getMe")
    except Exception as e:
        log.warning("getMe failed: %s", e)
        return None


async def loop():
    """One long-poll worker per user with a saved bot token; started/stopped as tokens change."""
    while True:
        try:
            uids = {d["_id"] async for d in db.settings.find({"tg_bot_token": {"$nin": [None, ""]}}, {"_id": 1})}
            for uid in list(workers):
                if uid not in uids:
                    workers.pop(uid).cancel()
            for uid in uids:
                if uid not in workers or workers[uid].done():
                    workers[uid] = asyncio.create_task(poll_user(uid))
        except Exception as e:
            log.warning("backup loop: %s", e)
        await asyncio.sleep(15)


async def poll_user(uid: str) -> None:
    async with httpx.AsyncClient(timeout=40) as client:
        offset = 0
        while True:
            s = await get_settings(uid)
            token = s.get("tg_bot_token") or ""
            if not token:
                return
            listen = {str(c["id"]) for c in s.get("tg_channels", []) if c.get("bot_listen")}
            try:
                updates = await call_tg(token, "getUpdates",
                                        {"timeout": 25, "offset": offset, "allowed_updates": '["message","channel_post"]'},
                                        client)
            except Exception as e:
                log.warning("backup poll %s: %s", uid, type(e).__name__)
                await asyncio.sleep(30)
                continue
            for upd in updates:
                offset = upd.get("update_id", offset) + 1
                try:
                    await handle(uid, listen, upd, token, client)
                except Exception as e:
                    log.warning("backup handle %s: %s", uid, type(e).__name__)


async def handle(uid: str, listen: set, upd: dict, token: str, client: httpx.AsyncClient) -> None:
    msg = upd.get("channel_post") or upd.get("message")
    if not msg:
        return
    cid = (msg.get("chat") or {}).get("id")
    if cid is None or str(cid) not in listen:
        return
    claim = await db.tg_deliveries.update_one(
        {"_id": f"{uid}:{cid}:{msg.get('message_id')}"},
        {"$setOnInsert": {"user_id": uid, "at": iso()}}, upsert=True)
    if not claim.upserted_id:
        return
    import focus
    if await focus.blocks(uid, cid):
        return
    text = str(msg.get("text") or "").strip()
    caption = str(msg.get("caption") or "").strip()
    extra = {"backup_bot": True, "tg_message_ids": [msg.get("message_id")]}
    parts = [x for x in (text, caption) if x]
    if msg.get("photo"):
        try:
            body = await read_photo(token, client, msg, caption, extra)
            if body:
                parts.append(body)
        except Exception as e:
            log.warning("backup photo read %s: %s", uid, type(e).__name__)
            extra["image_status"] = "error"
            extra["image_error"] = f"Ошибка чтения медиа: {type(e).__name__}"
    body = "\n".join(parts).strip()
    if not body:
        return
    import engine
    await engine.process_signal(uid, body, cid, captured_at=msg.get("date"), extra=extra)


async def read_photo(token: str, client: httpx.AsyncClient, msg: dict, caption: str, extra: dict) -> str:
    """Download the largest photo via Bot API and read it with the same vision model as the main path."""
    from engine import alias_asset, known_asset
    from tg_media import read_images
    best = max(msg["photo"], key=lambda p: (p.get("width") or 0) * (p.get("height") or 0))
    info = await call_tg(token, "getFile", {"file_id": best["file_id"]}, client)
    path = info.get("file_path")
    if not path:
        raise ValueError("Telegram не вернул file_path")
    r = await client.get(f"{API}/file/bot{token}/{path}")
    if r.status_code != 200 or not r.content:
        raise ValueError("Telegram не отдал файл")
    out = await read_images([r.content], caption)
    asset = alias_asset(out.get("asset")) if out.get("asset") else None
    if asset and known_asset(asset):
        extra["image_pair"] = {"asset": asset, "otc": out.get("otc") is True}
    direction = str(out.get("direction") or "").strip().lower()
    if direction in ("call", "put"):
        extra["image_direction"] = direction
    extra.update(image_count=1, image_status="read", image_sent_to_ai=True, image_caption_present=bool(caption))
    signal_text = str(out.get("signal_text") or "").strip() or str(out.get("visible_text") or "").strip()
    if not signal_text and asset and direction in ("call", "put"):
        dir_str = "покупка" if direction == "call" else "продажа"
        otc = " OTC" if out.get("otc") else ""
        signal_text = f"{asset[:3]}/{asset[3:]}{otc} {dir_str}"
    return signal_text[:4000]
