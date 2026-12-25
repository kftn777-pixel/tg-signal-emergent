import asyncio
import logging
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.errors import (
    AuthKeyDuplicatedError, AuthKeyUnregisteredError, SessionRevokedError, UserDeactivatedError,
    SessionPasswordNeededError, PhoneCodeInvalidError, PhoneCodeExpiredError,
    PasswordHashInvalidError, FloodWaitError, PhoneNumberInvalidError, ApiIdInvalidError,
)

log = logging.getLogger("telegram")

CODE_TYPES = {
    "SentCodeTypeApp": "в приложение Telegram (чат «Telegram»)",
    "SentCodeTypeSms": "по SMS",
    "SentCodeTypeCall": "звонком",
    "SentCodeTypeFlashCall": "звонком",
    "SentCodeTypeFragmentSms": "через Fragment",
    "SentCodeTypeEmailCode": "на e-mail",
}


DEAD_SESSION = (AuthKeyDuplicatedError, AuthKeyUnregisteredError, SessionRevokedError, UserDeactivatedError)
DEAD_MSG = "Telegram завершил сессию (она использовалась одновременно с другого IP или была отозвана). Войдите заново — желательно по QR-коду."
HISTORY_REPLAY_LIMIT = 20


def friendly(e: Exception) -> str:
    if isinstance(e, DEAD_SESSION):
        return DEAD_MSG
    if isinstance(e, PhoneCodeInvalidError):
        return "Неверный код. Введите самый последний код из чата «Telegram» (не пересылайте его никому) или войдите по QR-коду."
    if isinstance(e, PhoneCodeExpiredError):
        return "Код истёк. Запросите новый код или войдите по QR-коду."
    if isinstance(e, PasswordHashInvalidError):
        return "Неверный пароль двухэтапной проверки."
    if isinstance(e, FloodWaitError):
        return f"Слишком много попыток. Подождите {e.seconds} сек."
    if isinstance(e, PhoneNumberInvalidError):
        return "Неверный номер телефона (формат +79991234567)."
    if isinstance(e, ApiIdInvalidError):
        return "Неверные API ID / API Hash."
    return str(e)


class TelegramManager:
    def __init__(self):
        self.client = None
        self.pending = None
        self.me = None
        self.channels = set()
        self.on_message = None
        self.on_session = None
        self.error = None
        self._watch = None
        self.uid = None
        self.reconnects = 0
        self._message_locks = {}
        self._albums = {}

    @property
    def authorized(self) -> bool:
        return self.client is not None and self.me is not None

    def pending_info(self) -> dict:
        p = self.pending
        if not p:
            return {"awaiting_code": False, "need_password": False, "mode": None, "qr_url": None, "code_via": None, "error": None}
        return {"awaiting_code": True, "need_password": p["need_password"], "mode": p["mode"],
                "qr_url": p["qr"].url if p["mode"] == "qr" and not p["need_password"] else None,
                "code_via": p.get("code_via"), "error": p.get("error")}

    async def cancel(self) -> None:
        p, self.pending = self.pending, None
        if p:
            if p.get("task"):
                p["task"].cancel()
            await p["client"].disconnect()

    async def _new_client(self, api_id: str, api_hash: str):
        c = TelegramClient(StringSession(), int(api_id), api_hash)
        await c.connect()
        return c

    async def send_code(self, api_id: str, api_hash: str, phone: str) -> str:
        await self.cancel()
        c = await self._new_client(api_id, api_hash)
        try:
            r = await c.send_code_request(phone)
        except Exception as e:
            await c.disconnect()
            raise RuntimeError(friendly(e))
        via = CODE_TYPES.get(type(r.type).__name__, "в Telegram")
        self.pending = {"client": c, "mode": "code", "phone": phone, "hash": r.phone_code_hash,
                        "need_password": False, "code_via": via}
        return via

    async def resend_code(self) -> str:
        p = self.pending
        if not p or p["mode"] != "code":
            raise RuntimeError("Сначала запросите код")
        try:
            r = await p["client"].send_code_request(p["phone"], force_sms=False)
        except Exception as e:
            raise RuntimeError(friendly(e))
        p["hash"] = r.phone_code_hash
        p["code_via"] = CODE_TYPES.get(type(r.type).__name__, "в Telegram")
        return p["code_via"]

    async def qr_start(self, api_id: str, api_hash: str) -> None:
        await self.cancel()
        c = await self._new_client(api_id, api_hash)
        try:
            qr = await c.qr_login()
        except Exception as e:
            await c.disconnect()
            raise RuntimeError(friendly(e))
        p = {"client": c, "mode": "qr", "qr": qr, "need_password": False}
        self.pending = p
        p["task"] = asyncio.create_task(self._qr_wait(p))

    async def _qr_wait(self, p: dict) -> None:
        while self.pending is p:
            try:
                await p["qr"].wait(timeout=25)
                await self._complete(p)
                return
            except asyncio.TimeoutError:
                await p["qr"].recreate()
            except SessionPasswordNeededError:
                p["need_password"] = True
                return
            except asyncio.CancelledError:
                return
            except Exception as e:
                p["error"] = friendly(e)
                return

    async def _complete(self, p: dict) -> None:
        self.pending = None
        await self._attach(p["client"])
        if self.on_session:
            await self.on_session(p["client"].session.save())

    async def verify(self, code: str, password: str) -> bool:
        """True when logged in, False when a 2FA password is still needed."""
        p = self.pending
        if not p:
            raise RuntimeError("Сначала запросите код")
        c = p["client"]
        code = "".join(ch for ch in (code or "") if ch.isdigit())
        try:
            if not p["need_password"]:
                if p["mode"] != "code":
                    raise RuntimeError("Отсканируйте QR-код в приложении Telegram")
                try:
                    await c.sign_in(phone=p["phone"], code=code, phone_code_hash=p["hash"])
                except SessionPasswordNeededError:
                    p["need_password"] = True
            if p["need_password"]:
                if not password:
                    return False
                await c.sign_in(password=password)
        except RuntimeError:
            raise
        except Exception as e:
            raise RuntimeError(friendly(e))
        await self._complete(p)
        return True

    async def start(self, session: str, api_id: str, api_hash: str) -> bool:
        c = TelegramClient(StringSession(session), int(api_id), api_hash, connection_retries=None, retry_delay=3,
                           auto_reconnect=True, request_retries=5, flood_sleep_threshold=60, sequential_updates=False)
        try:
            await c.connect()
            if not await c.is_user_authorized():
                await c.disconnect()
                return False
            await self._attach(c)
        except Exception:
            await c.disconnect()
            raise
        return True

    async def _attach(self, c) -> None:
        if self.client and self.client is not c:
            await self.stop()
        self.client, self.error = c, None
        self.me = await c.get_me()
        await self._ev("info", f"Telegram подключён: {getattr(self.me, 'first_name', '')}")
        c.add_event_handler(self._handler, events.NewMessage())
        c.add_event_handler(self._edited, events.MessageEdited())
        await self._replay_recent(c)
        self._watch = asyncio.create_task(self._watchdog(c))

    async def _ev(self, level: str, msg: str, detail: str = "") -> None:
        from elog import event
        await event(self.uid, "telegram", level, msg, detail)

    async def _watchdog(self, c) -> None:
        """Every 30s: ping; if the socket silently dropped, reconnect and fetch missed messages."""
        fails, ticks = 0, 0
        while self.client is c:
            await asyncio.sleep(30)
            ticks += 1
            if ticks % 2 == 0:
                try:
                    import tg_guard
                    await tg_guard.catch_up(self)
                except asyncio.CancelledError:
                    return
                except Exception as e:
                    log.info("catch-up: %s", type(e).__name__)
            try:
                if not c.is_connected():
                    await self._ev("warn", "Telegram: соединение потеряно — переподключаюсь")
                    await asyncio.wait_for(c.connect(), 30)
                    self.reconnects += 1
                    await self._ev("info", "Telegram: переподключено")
                    try:
                        await c.catch_up()
                        await self._replay_recent(c)
                    except Exception as e:
                        log.info("catch_up/replay: %s", e)
                await asyncio.wait_for(c.get_me(), 20)
                fails = 0
            except DEAD_SESSION as e:
                await self._ev("error", "Telegram завершил сессию", repr(e))
                await self.invalidate(e)
                return
            except asyncio.CancelledError:
                return
            except Exception as e:
                fails += 1
                log.warning("tg watchdog: %s", e)
                if fails == 1 or fails % 10 == 0:
                    await self._ev("warn", f"Telegram не отвечает ({fails} раз подряд)", repr(e))
                if fails >= 3:
                    try:
                        await c.disconnect()
                    except Exception:
                        pass

    async def invalidate(self, e: Exception) -> None:
        log.warning("Telegram session dead: %s", e)
        c, self.client, self.me = self.client, None, None
        self.error = DEAD_MSG
        if c:
            try:
                await c.disconnect()
            except Exception:
                pass
        if self.on_session:
            await self.on_session("", DEAD_MSG)

    async def guarded(self, coro_fn):
        try:
            return await coro_fn()
        except DEAD_SESSION as e:
            await self.invalidate(e)
            raise RuntimeError(DEAD_MSG)

    async def _deliver_messages(self, messages: list, chat_id, edit: bool = False) -> None:
        from tg_media import deliver, has_media
        import tg_guard
        import tg_rich
        if not messages or not self.on_message:
            return
        if all(getattr(m, "action", None) is not None for m in messages):
            return  # service notices (pins, title changes) are not posts
        tg_guard.mark_delivered(self, chat_id, messages)
        if any(not tg_rich.plain(m) for m in messages):
            try:
                messages = await tg_rich.expand(self.client, messages)
            except Exception as e:
                log.warning("rich media read failed: %s", type(e).__name__)
        message = messages[0]
        message_text = getattr(message, "raw_text", None) or getattr(message, "message", None)
        if not message_text and not any(has_media(m) for m in messages):
            markup = bool(getattr(message, "reply_markup", None))
            kind = getattr(message, "rich_kind", "") or tg_rich.media_class(message)
            await self._ev("warn", "Пост канала без читаемого текста и медиа — записан в журнал с причиной (не пропущен)",
                           f"id={message.id} media={kind or '-'} buttons={markup} {getattr(message, 'rich_note', '')}".strip())
        group = getattr(message, "grouped_id", None)
        album_key = (chat_id, group)
        if group and album_key in self._albums:
            self._albums[album_key].extend(messages)
            return
        if group:
            self._albums[album_key] = list(messages)
        lock = self._message_locks.setdefault(chat_id, asyncio.Lock())
        async with lock:
            try:
                if group:
                    await asyncio.sleep(0.8)
                    messages = self._albums.pop(album_key)
                await deliver(self, messages, chat_id, edit=edit)
            except Exception as e:
                log.warning("Telegram image/message delivery failed: %s", type(e).__name__)
                await self._ev("error", "Не удалось обработать сообщение Telegram", type(e).__name__)
                await tg_guard.failed(self, chat_id, messages, type(e).__name__)

    async def replay_recent(self) -> None:
        if self.client:
            await self._replay_recent(self.client)

    async def _replay_recent(self, c) -> None:
        if not self.channels or not self.on_message:
            return
        for chat_id in list(self.channels):
            try:
                import tg_guard
                async for message in c.iter_messages(chat_id, limit=HISTORY_REPLAY_LIMIT):
                    tg_guard.seen(self, chat_id, message.id)
                    if getattr(message, "raw_text", None) or getattr(message, "message", None) or getattr(message, "media", None):
                        await self._deliver_messages([message], chat_id)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("Telegram history replay failed for %s: %s", chat_id, type(e).__name__)
                await self._ev("warn", "Не удалось дочитать последние сообщения канала", f"канал={chat_id} ошибка={type(e).__name__}")

    async def _handler(self, event) -> None:
        if not any(str(event.chat_id) == str(channel_id) for channel_id in self.channels):
            return
        import tg_guard
        tg_guard.stamp(self, event.chat_id, event.message.id)
        gap = tg_guard.seen(self, event.chat_id, event.message.id)
        if gap:
            asyncio.create_task(tg_guard.fill_gap(self, event.chat_id, gap))
        try:
            await tg_guard.ensure_reply(self, event.chat_id, event.message)
        except Exception as e:
            log.warning("reply source: %s", type(e).__name__)
        await self._deliver_messages([event.message], event.chat_id)

    async def _edited(self, event) -> None:
        if not any(str(event.chat_id) == str(channel_id) for channel_id in self.channels):
            return
        import tg_guard
        try:
            await tg_guard.on_edit(self, event.chat_id, event.message)
        except Exception as e:
            log.warning("edited message: %s", type(e).__name__)

    async def dialogs(self) -> list:
        out = []
        async for d in self.client.iter_dialogs(limit=500):
            if d.is_channel or d.is_group:
                out.append({"id": d.id, "title": d.name or str(d.id)})
        return out

    async def resolve(self, link: str) -> dict:
        from telethon.utils import get_peer_id
        from telethon.tl.functions.channels import JoinChannelRequest
        ref = link.strip().replace("https://", "").replace("http://", "").replace("t.me/", "").lstrip("@").split("?")[0]
        ent = await self.client.get_entity(ref)
        try:
            await self.client(JoinChannelRequest(ent))
        except Exception as e:
            log.info("join skipped: %s", e)
        return {"id": get_peer_id(ent), "title": getattr(ent, "title", None) or ref}

    async def stop(self) -> None:
        if self._watch:
            self._watch.cancel()
            self._watch = None
        if self.client:
            await self.client.disconnect()
        self.client, self.me = None, None

    async def logout(self) -> None:
        if self.client:
            try:
                await self.client.log_out()
            except Exception as e:
                log.warning("logout: %s", e)
        self.client, self.me = None, None


tg = TelegramManager()
