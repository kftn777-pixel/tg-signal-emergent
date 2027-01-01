import asyncio
import time
import logging
from BinaryOptionsToolsV2.pocketoption import PocketOptionAsync
from plan_branch import note_result

log = logging.getLogger("pocket")


MIRRORS_DEMO = ["demo-api-eu.po.market"]
MIRRORS_REAL = ["api-eu.po.market", "api-msk.po.market", "api-spb.po.market", "api-us-south.po.market", "api-asia.po.market"]


def _ok(v: str) -> bool:
    import json
    try:
        a = json.loads(v[2:])
        return a[0] == "auth" and isinstance(a[1], dict) and a[1].get("session") and a[1].get("uid") is not None
    except Exception:
        return False


def fix_ssid(raw: str) -> str:
    """Repairs common copy damage of 42["auth",{...}]: spaces/quotes around, escaped quotes, single quotes, missing 42 prefix."""
    v = (raw or "").strip().strip("'`").strip()
    if v.startswith('"') and v.endswith('"'):
        v = v[1:-1]
    v = "".join(v.splitlines()).replace("{{", "{").replace("}}", "}")
    if "sessionToken" in v and '"session"' not in v:
        raise ValueError("Скопировано не то сообщение: 42[\"auth\",{\"sessionToken\"… ,\"currentUrl\"…}] — это сокет графика, он для торговли не подходит. "
                         "В F12 → Network → WS выберите соединение api-…po.market и скопируйте сообщение 42[\"auth\",{\"session\":…,\"isDemo\":…,\"uid\":…,\"platform\":2}]")
    cands = [v, v.replace('\\\\"', '\\"'), v.replace('\\"', '"'), v.replace("'", '"')]
    for c in list(cands):
        if c.startswith('["auth"'):
            cands.append("42" + c)
        elif c.startswith("{"):
            cands.append('42["auth",' + c + "]")
    for c in cands:
        if _ok(c):
            return c
    if '"session"' not in v and "'session'" not in v:
        raise ValueError("В SSID нет поля session — скопируйте целиком сообщение 42[\"auth\",{\"session\":…,\"uid\":…}] из F12 → Network → WS (кнопкой «Copy message»), а не cookie")
    raise ValueError("SSID повреждён при копировании (не разбирается как JSON) — скопируйте сообщение 42[\"auth\",…] заново целиком через «Copy message»")


_FAIL: dict = {}
FAIL_BACKOFF = 15 * 60
STALL_SILENCE_S = 90


class PocketManager:
    def __init__(self):
        self.client = None
        self.account = None
        self.is_demo = None
        self.error = None
        self.connecting = False
        self.uid = None
        self.identity = None
        self.stalled = None
        self._connect_lock = asyncio.Lock()

    async def _ev(self, level: str, msg: str, detail: str = "") -> None:
        from elog import event
        await event(self.uid, "pocket", level, msg, detail)

    @property
    def connected(self) -> bool:
        return self.client is not None

    def responsive(self) -> bool:
        """Connected and actually answering. A half-dead socket keeps `connected` and the cached balance while every order and quote
        request hangs (seen 26–28.12: each bet «trade_with_id … after 60s», no ticks), so the self-heal never reconnected it."""
        return self.client is not None and self.stall_note() is None

    def stall_note(self) -> str | None:
        if self.client is None:
            return None
        if self.stalled:
            return f"ставка не подтверждена брокером: {self.stalled[1]}"
        try:
            silent = self.client.seconds_since_last_frame()
        except Exception:
            return None
        if isinstance(silent, (int, float)) and silent > STALL_SILENCE_S:
            return f"от брокера нет данных {int(silent)} с"
        return None

    async def connect(self, ssid: str, account: str) -> None:
        async with self._connect_lock:
            await self._connect(ssid, account)

    async def _connect(self, ssid: str, account: str) -> None:
        key = hash(ssid)
        f = _FAIL.get(key)
        if f and time.time() - f[0] < FAIL_BACKOFF:
            raise RuntimeError(f"{f[1]} (повтор с этим SSID через {int((FAIL_BACKOFF - time.time() + f[0]) // 60) + 1} мин — подключение Pocket Option подвешивает сервер на ~10 с)")
        await self.disconnect()
        self.connecting, self.error = True, None
        c = None
        try:
            v = fix_ssid(ssid)
            urls = [None] + [f"wss://{h}/socket.io/?EIO=4&transport=websocket" for h in (MIRRORS_DEMO if '"isDemo":1' in v.replace(" ", "") else MIRRORS_REAL)]
            for i, u in enumerate(urls):
                try:
                    c = await asyncio.to_thread(PocketOptionAsync, v, url=u) if u else await asyncio.to_thread(PocketOptionAsync, v)
                    await asyncio.wait_for(c.wait_for_assets(timeout=40 if i == 0 else 20), 45 if i == 0 else 25)
                    break
                except Exception as e:
                    if not isinstance(e, (asyncio.TimeoutError, TimeoutError)) and "Timeout" not in str(e):
                        raise
                    try:
                        await c.shutdown()
                    except Exception:
                        pass
                    c = None
                    if i == len(urls) - 1:
                        raise RuntimeError("Pocket Option не отвечает ни на одном сервере (основной и зеркала) — SSID, скорее всего, устарел: обновите его")
                    log.warning("PO %s: timeout on %s, trying mirror", account, u or "default")
            bal = await asyncio.wait_for(c.balance(), 15)
            if bal < 0:
                raise RuntimeError("Сессия не авторизована (баланс недоступен). Проверьте SSID.")
            self.client, self.account, self.is_demo, self.stalled = c, account, c.is_demo(), None
            import hashlib
            import json
            self.identity = hashlib.sha256(f"{json.loads(v[2:])[1]['uid']}:{self.is_demo}".encode()).hexdigest()
            _FAIL.pop(key, None)
            await self._ev("info", f"Pocket Option подключён ({account}, баланс {bal})")
        except asyncio.CancelledError:
            if c and c is not self.client:
                try:
                    await c.shutdown()
                except Exception:
                    pass
            raise
        except Exception as e:
            self.error = str(e) or type(e).__name__
            _FAIL[key] = (time.time(), self.error[:160])
            await self._ev("error", f"Pocket Option: не удалось подключиться ({account})", self.error)
            if c:
                try:
                    await c.shutdown()
                except Exception:
                    pass
            raise
        finally:
            self.connecting = False

    async def disconnect(self) -> None:
        if self.client:
            try:
                await self.client.shutdown()
            except Exception as e:
                log.warning("PO shutdown: %s", e)
        self.client, self.account, self.is_demo = None, None, None

    async def balance(self) -> float:
        return await asyncio.wait_for(self.client.balance(), 15)

    async def place(self, asset: str, direction: str, amount: float, expiry: int) -> str:
        fn = self.client.buy if direction == "call" else self.client.sell
        try:
            trade_id, deal = await fn(asset, amount, expiry)
        except Exception as e:
            if "timeout" in f"{type(e).__name__} {e}".lower():
                self.stalled = (time.time(), (str(e) or type(e).__name__)[:160])
            raise
        self.stalled = None
        try:
            # opening order as the broker confirmed it (openPrice = our entry price on PO); read once by the engine
            self.opened = {**(getattr(self, "opened", None) or {}), str(trade_id): dict(deal)}
            if len(self.opened) > 50:
                self.opened = dict(list(self.opened.items())[-50:])
        except (TypeError, ValueError):
            pass
        return str(trade_id)

    async def check_win(self, trade_id: str, timeout: int) -> dict:
        result = dict(await self.client.check_win(trade_id, timeout_seconds=timeout))
        note_result(trade_id, result)  # before the slower DEMO price read: the next plan branch may be waiting for it
        if self.account == "demo" and self.is_demo is True and self.uid:
            try:
                from db import db
                from trade_reconcile import settlement, closed_demo_prices
                query = {"user_id": self.uid, "kind": "pocket", "account": "demo", "po_trade_id": str(trade_id)}
                trade = await db.trades.find_one(query, {"_id": 0})
                if trade and (not trade.get("po_identity") or trade["po_identity"] == self.identity):
                    verified = settlement(result, trade)
                    if verified:
                        prices = {k: v for k, v in verified.items() if k in ("open_price", "close_price", "price_source")}
                        if "open_price" not in prices or "close_price" not in prices:
                            broker_prices = await closed_demo_prices(self, trade)
                            prices.update({k: v for k, v in broker_prices.items() if k not in prices})
                        if prices:
                            await db.trades.update_one({**query, "id": trade["id"]}, {"$set": prices})
            except Exception as e:
                log.warning("DEMO deal prices unavailable for %s: %s", trade_id, type(e).__name__)
        return result

    async def last_price(self, asset: str):
        ticks = await asyncio.wait_for(self.client.ticks(asset, 15), 10)
        return float(ticks[-1][1]) if ticks else None

    async def payout(self, asset: str):
        return await self.client.payout(asset, timeout=5)


po = PocketManager()
