"""Read-only inspection of public Telegram channel posts via the signed-in user's session."""
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pymongo import ReturnDocument
from telethon.helpers import add_surrogate, del_surrogate
from telethon.tl.functions.channels import GetFullChannelRequest
from telethon.tl.types import (
    Channel, DocumentAttributeAnimated, DocumentAttributeAudio, DocumentAttributeFilename, DocumentAttributeVideo,
    MessageEntityTextUrl, MessageEntityUrl, MessageMediaDocument, MessageMediaPhoto,
    MessageMediaPoll, MessageMediaWebPage,
)

from auth import get_current_user
from db import db
from hub import tg_for

router = APIRouter(prefix="/api/tg")
_indexed = False
USERNAME = re.compile(r"^@?[A-Za-z][A-Za-z0-9_]{4,31}$")
ID_LIST = re.compile(r"^[1-9][0-9]*(?:,[1-9][0-9]*){0,19}$")


def _date(value):
    return value.isoformat() if value else None


def _message(msg):
    doc = getattr(msg, "document", None)
    media = getattr(msg, "media", None)
    attributes = getattr(doc, "attributes", None) or []
    video = next((a for a in attributes if isinstance(a, DocumentAttributeVideo)), None)
    audio = next((a for a in attributes if isinstance(a, DocumentAttributeAudio)), None)
    filename = next((a.file_name for a in attributes if isinstance(a, DocumentAttributeFilename)), None)
    if isinstance(media, MessageMediaWebPage):
        kind = "webpage"
    elif isinstance(media, MessageMediaPoll):
        kind = "poll"
    elif isinstance(media, MessageMediaPhoto):
        kind = "photo"
    elif isinstance(media, MessageMediaDocument):
        if video and video.round_message:
            kind = "video_note"
        elif any(isinstance(a, DocumentAttributeAnimated) for a in attributes):
            kind = "animation"
        elif video or (getattr(doc, "mime_type", "") or "").startswith("video/"):
            kind = "video"
        elif audio:
            kind = "voice" if audio.voice else "audio"
        else:
            kind = "document"
    else:
        kind = None
    photo = getattr(msg, "photo", None)
    sizes = getattr(photo, "sizes", None) or []
    dimensions = max(sizes, key=lambda x: getattr(x, "w", 0) * getattr(x, "h", 0), default=None)
    page = getattr(media, "webpage", None)
    fwd = getattr(msg, "fwd_from", None)
    text = getattr(msg, "raw_text", None) or getattr(msg, "message", None) or ""
    text_utf16 = add_surrogate(text)
    links = []
    for entity in getattr(msg, "entities", None) or []:
        if isinstance(entity, (MessageEntityUrl, MessageEntityTextUrl)):
            links.append({"type": "text_url" if isinstance(entity, MessageEntityTextUrl) else "url",
                          "text": del_surrogate(text_utf16[entity.offset:entity.offset + entity.length]),
                          "url": entity.url if isinstance(entity, MessageEntityTextUrl) else del_surrogate(text_utf16[entity.offset:entity.offset + entity.length])})
    return {
        "id": msg.id, "date": _date(getattr(msg, "date", None)), "edit_date": _date(getattr(msg, "edit_date", None)),
        "text": text, "media_type": kind, "duration": getattr(video, "duration", None) or getattr(audio, "duration", None),
        "width": getattr(video, "w", None) or getattr(dimensions, "w", None),
        "height": getattr(video, "h", None) or getattr(dimensions, "h", None),
        "file_size": getattr(doc, "size", None) or getattr(dimensions, "size", None) or
                     max(getattr(dimensions, "sizes", None) or [None]),
        "mime": getattr(doc, "mime_type", None), "file_name": filename,
        "grouped_id": str(msg.grouped_id) if getattr(msg, "grouped_id", None) else None,
        "album_siblings": [], "views": getattr(msg, "views", None), "forwards": getattr(msg, "forwards", None),
        "forward_from": ({"from_name": getattr(fwd, "from_name", None), "channel_id": getattr(fwd, "channel_id", None),
                          "channel_post": getattr(fwd, "channel_post", None), "date": _date(getattr(fwd, "date", None))} if fwd else None),
        "reply_to": getattr(getattr(msg, "reply_to", None), "reply_to_msg_id", None),
        "webpage": ({"url": getattr(page, "url", None), "title": getattr(page, "title", None),
                     "description": getattr(page, "description", None), "site_name": getattr(page, "site_name", None),
                     "author": getattr(page, "author", None)} if page else None),
        "poll": ({"question": getattr(media.poll, "question", None),
                  "answers": [a.text for a in getattr(media.poll, "answers", [])]}
                 if isinstance(media, MessageMediaPoll) and getattr(media, "poll", None) else None),
        "entities": links,
    }


async def _limit(uid):
    global _indexed
    if not _indexed:
        await db.tg_inspect_limits.create_index("expires_at", expireAfterSeconds=0)
        _indexed = True
    now = datetime.now(timezone.utc)
    bucket = int(now.timestamp() // 60)
    row = await db.tg_inspect_limits.find_one_and_update(
        {"_id": f"{uid}:{bucket}"},
        {"$inc": {"count": 1}, "$setOnInsert": {"expires_at": now + timedelta(minutes=2)}},
        upsert=True, return_document=ReturnDocument.AFTER,
    )
    if row["count"] > 3:
        raise HTTPException(429, "Не более 3 проверок в минуту")


@router.get("/inspect")
async def inspect(chat: str = Query(..., max_length=33), ids: str = Query(..., max_length=220),
                  u: dict = Depends(get_current_user)):
    if not USERNAME.fullmatch(chat):
        raise HTTPException(422, "Укажите публичный username канала")
    if not ID_LIST.fullmatch(ids):
        raise HTTPException(422, "Укажите от 1 до 20 положительных id через запятую")
    requested = list(dict.fromkeys(int(i) for i in ids.split(",")))
    if len(requested) > 20 or max(requested) > 2_147_483_647:
        raise HTTPException(422, "Некорректные id сообщений")
    await _limit(u["user_id"])
    tg = tg_for(u["user_id"])
    if not tg.authorized:
        raise HTTPException(400, "Telegram не подключен")

    async def read():
        entity = await tg.client.get_entity("@" + chat.lstrip("@"))
        if not isinstance(entity, Channel) or not entity.broadcast or not entity.username:
            raise HTTPException(400, "Нужен публичный канал Telegram (не личный чат или группа)")
        full = await tg.client(GetFullChannelRequest(entity))
        info = full.full_chat
        ids_to_read = sorted({i for mid in requested for i in range(max(1, mid - 9), mid + 10)})
        found = await tg.client.get_messages(entity, ids=ids_to_read)
        messages = {m.id: m for m in found if m is not None and getattr(m, "action", None) is None}
        grouped = {}
        for m in messages.values():
            if getattr(m, "grouped_id", None):
                grouped.setdefault(m.grouped_id, []).append(m.id)
        formatted = {}
        for mid, m in messages.items():
            item = _message(m)
            if getattr(m, "grouped_id", None):
                item["album_siblings"] = sorted(i for i in grouped[m.grouped_id] if i != mid)
            formatted[mid] = item
        pinned = formatted.get(info.pinned_msg_id)
        if info.pinned_msg_id and pinned is None:
            p = await tg.client.get_messages(entity, ids=info.pinned_msg_id)
            pinned = _message(p) if p else None
        return {"channel": {"id": entity.id, "username": entity.username, "title": entity.title,
                            "participants_count": getattr(info, "participants_count", None),
                            "description": getattr(info, "about", None), "pinned_message": pinned},
                "messages": [{"id": mid, "missing": True} if mid not in formatted else formatted[mid] for mid in requested],
                "context": {str(mid): [formatted[i] for i in range(max(1, mid - 5), mid + 6)
                                       if i != mid and i in formatted] for mid in requested}}

    try:
        return await tg.guarded(read)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"Не удалось прочитать публичный канал: {type(e).__name__}") from e
