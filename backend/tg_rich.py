"""Telegram posts whose content is not a plain photo/document/text: polls with an image, stories, paid media, invoices,
checklists, games, widgets, unsupported types. The bot used to drop them as «без текста и медиа» (Goodtrade start card
«Торговый сигнал», 16.12–24.12: ids 11314 … 11531). Here every such post is turned into text + a downloadable image when
Telegram gives one, and described for the journal when it does not — it is never dropped silently."""
import logging

log = logging.getLogger("tg_rich")

TEXT_FIELDS = ("caption", "title", "description", "text", "message", "public_data", "chat_data")
MAX_DEPTH = 14  # rich message → table → row → cell → bold → plain text


def media_class(msg) -> str:
    if getattr(msg, "rich_message", None) is not None and getattr(msg, "media", None) is None:
        return "RichMessage"
    media = getattr(msg, "media", None)
    if media is not None:
        return type(media).__name__
    action = getattr(msg, "action", None)
    return type(action).__name__ if action is not None else ""


def _txt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    inner = getattr(v, "text", None)
    return inner if isinstance(inner, str) else ""


def _walk(obj, texts: list, targets: list, depth: int = 0, seen=None) -> None:
    """Texts and downloadable Photo/Document/WebDocument objects inside any Telethon TL object."""
    seen = seen if seen is not None else set()
    if obj is None or depth > MAX_DEPTH or id(obj) in seen or isinstance(obj, (int, float, bool, bytes)):
        return
    seen.add(id(obj))
    if isinstance(obj, str):
        return
    if isinstance(obj, (list, tuple)):
        for x in obj:
            _walk(x, texts, targets, depth + 1, seen)
        return
    name = type(obj).__name__
    if name in ("Photo", "Document", "WebDocument", "WebDocumentNoProxy"):
        targets.append(obj)
        return
    attrs = getattr(obj, "__dict__", None)
    if not isinstance(attrs, dict):
        return
    for k, v in attrs.items():
        if k.startswith("_") or k in ("peer", "from_id", "entities", "privacy", "views", "results", "hash", "option"):
            continue
        if k in TEXT_FIELDS or k in ("question",):
            t = _txt(v)
            if t.strip():
                texts.append(t.strip())
                continue
        _walk(v, texts, targets, depth + 1, seen)


def rich(msg) -> dict:
    """{"kind", "text", "targets", "note"} for a post without plain text/photo/document."""
    media = getattr(msg, "media", None)
    kind = media_class(msg)
    texts, targets, note = [], [], ""
    rm = getattr(msg, "rich_message", None)
    if rm is not None:
        # Telegram «rich message» (layer 2xx): text lives in page blocks — table «Торговый сигнал», quote, photos
        _walk(rm, texts, targets)
        if media is not None:
            _walk(media, texts, targets)
        return {"kind": "RichMessage", "text": "\n".join(dict.fromkeys(texts)), "targets": targets,
                "note": "" if texts or targets else "rich-сообщение без текста"}
    if media is None:
        return {"kind": kind or "empty", "text": "", "targets": [], "note": "сообщение без текста и без вложения"}
    if kind == "MessageMediaUnsupported":
        note = "Telegram прислал тип, который библиотека Telethon этой версии не знает — содержимое недоступно"
    elif kind == "MessageMediaPaidMedia":
        for em in getattr(media, "extended_media", None) or []:
            if type(em).__name__ == "MessageExtendedMediaPreview":
                note = "платный пост: медиа не куплено, Telegram отдаёт только размытое превью"
            else:
                _walk(getattr(em, "media", None), texts, targets)
    elif kind == "MessageMediaPoll":
        poll = getattr(media, "poll", None)
        q = _txt(getattr(poll, "question", None))
        if q.strip():
            texts.append(q.strip())
        for a in getattr(poll, "answers", None) or []:
            t = _txt(getattr(a, "text", None))
            if t.strip():
                texts.append(t.strip())
            _walk(getattr(a, "media", None), [], targets)
        _walk(getattr(media, "attached_media", None), texts, targets)
    elif kind == "MessageMediaStory" and getattr(media, "story", None) is None:
        note = "история (story) без вложенного содержимого — догружается отдельно"
    elif kind == "MessageMediaPhoto" and type(getattr(media, "photo", None)).__name__ != "Photo":
        note = "фото недоступно (Telegram не передал его: PhotoEmpty / ограничение)"
    else:
        _walk(media, texts, targets)
    seen_t, uniq = set(), []
    for t in texts:
        if t not in seen_t:
            seen_t.add(t)
            uniq.append(t)
    return {"kind": kind, "text": "\n".join(uniq), "targets": targets, "note": note}


class RichMessage:
    """Stand-in for a Telethon message: text from the rich content, the first image as photo/document, the same id/date/grouping."""

    def __init__(self, msg, text: str, target=None, kind: str = "", note: str = ""):
        self.orig = msg
        self.id = msg.id
        self.date = getattr(msg, "date", None)
        self.grouped_id = getattr(msg, "grouped_id", None)
        self.edit_date = getattr(msg, "edit_date", None)
        self.raw_text = text
        self.message = text
        self.media = None
        self.download_target = target
        self.rich_kind = kind
        self.rich_note = note
        tname = type(target).__name__ if target is not None else ""
        self.photo = target if tname == "Photo" else None
        self.document = target if tname in ("Document", "WebDocument", "WebDocumentNoProxy") else None
        self.file = None
        self.reply_markup = None
        self.sticker = self.gif = self.video = self.video_note = self.voice = self.audio = self.sizes = None


async def _story(client, msg):
    media = msg.media
    try:
        from telethon.tl.functions.stories import GetStoriesByIDRequest
        res = await client(GetStoriesByIDRequest(peer=media.peer, id=[media.id]))
        return (getattr(res, "stories", None) or [None])[0]
    except Exception as e:  # noqa: BLE001 — a story we cannot load is reported, not fatal
        log.info("story %s: %s", getattr(media, "id", "?"), type(e).__name__)
        return None


def plain(msg) -> bool:
    from tg_media import has_media
    return bool(getattr(msg, "raw_text", None) or getattr(msg, "message", None) or has_media(msg))


async def expand(client, messages: list) -> list:
    """Every post the regular reader cannot see becomes a RichMessage (with whatever text/image Telegram gives)."""
    out = []
    for m in messages:
        if plain(m):
            out.append(m)
            continue
        info = rich(m)
        if info["kind"] == "MessageMediaStory" and client is not None:
            story = await _story(client, m)
            if story is not None:
                texts, targets = [], []
                cap = getattr(story, "caption", None)
                if cap:
                    texts.append(cap)
                _walk(getattr(story, "media", None), texts, targets)
                info = {"kind": info["kind"], "text": "\n".join(texts), "targets": targets, "note": ""}
        target = info["targets"][0] if info["targets"] else None
        log.info("rich post %s: %s text=%d targets=%d %s", m.id, info["kind"], len(info["text"]), len(info["targets"]), info["note"])
        out.append(RichMessage(m, info["text"], target, info["kind"], info["note"]))
    return out


SKIP_RAW = {"_", "id", "date", "peer_id", "out", "mentioned", "media_unread", "silent", "post", "from_scheduled", "legacy", "edit_hide",
            "pinned", "noforwards", "views", "forwards", "edit_date", "message", "flags", "flags2"}


def raw_fields(msg) -> dict:
    """Every non-empty field of the raw Telegram message (names + short values): shows where the content of a post lives
    when it has neither text nor a known attachment (Goodtrade card 11531, 24.12)."""
    fn = getattr(msg, "to_dict", None)
    if not callable(fn):
        return {}
    try:
        d = fn()
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for k, v in d.items():
        if k in SKIP_RAW or v in (None, False, [], "", {}, 0):
            continue
        if isinstance(v, dict):
            out[k] = str(v.get("_") or "") + " " + ",".join(x for x, y in v.items() if x != "_" and y not in (None, False, [], "", {}))
        elif isinstance(v, list):
            out[k] = f"[{len(v)}] " + ",".join(str(x.get("_")) if isinstance(x, dict) else type(x).__name__ for x in v[:5])
        else:
            out[k] = str(v)[:120]
        if len(out) >= 20:
            break
    return out


def describe(msg) -> dict:
    """Diagnostics of one post: media class, album, edit, forward, what the rich reader finds (no download)."""
    info = rich(msg) if not plain(msg) else {"kind": media_class(msg), "text": "", "targets": [], "note": ""}
    fwd = getattr(msg, "fwd_from", None)
    ed = getattr(msg, "edit_date", None)
    return {"media_class": media_class(msg), "msg_class": type(getattr(msg, "orig", msg)).__name__, "raw_fields": raw_fields(msg),
            "grouped_id": getattr(msg, "grouped_id", None),
            "edit_date": ed.isoformat() if hasattr(ed, "isoformat") else None, "forwarded": fwd is not None,
            "rich_text": info["text"][:300], "rich_images": len(info["targets"]), "rich_note": info["note"]}
