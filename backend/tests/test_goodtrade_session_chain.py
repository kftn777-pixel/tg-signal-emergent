"""Goodtrade session chain, replayed offline on a virtual clock: every trader entry must be traded.

Real engine.process_signal / handle_session / session_trade / run_plan_candle / execute / run_virtual / run_real
run against mongomock; Pocket Option, prices, volatility and Telegram are stubbed. Time (time.time, datetime.now,
asyncio.sleep) is virtual, so a 6-minute session replays in well under a second.
"""
import asyncio
import heapq
import itertools
import os
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from mongomock_motor import AsyncMongoMockClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "goodtrade_chain_test")

if "BinaryOptionsToolsV2" not in sys.modules:
    try:
        import BinaryOptionsToolsV2  # noqa: F401
    except ImportError:
        pkg = types.ModuleType("BinaryOptionsToolsV2")
        sub = types.ModuleType("BinaryOptionsToolsV2.pocketoption")
        sub.PocketOptionAsync = object
        pkg.pocketoption = sub
        sys.modules["BinaryOptionsToolsV2"] = pkg
        sys.modules["BinaryOptionsToolsV2.pocketoption"] = sub
try:
    import hub  # noqa: F401
except ImportError:
    stub = types.ModuleType("hub")
    stub.po_for = lambda uid: None
    stub.tg_for = lambda uid: None
    sys.modules["hub"] = stub

import chart_trade  # noqa: E402
import db as dbmod  # noqa: E402
import elog  # noqa: E402
import engine  # noqa: E402
import focus  # noqa: E402
import journal  # noqa: E402
import mirror_virtual  # noqa: E402
import prices  # noqa: E402
import sessrep  # noqa: E402
import trade_reconcile  # noqa: E402
import volatility  # noqa: E402

UID = "user-gt"
CH_ID = -1003659359280
MSK = ZoneInfo("Europe/Moscow")
REAL_SLEEP = asyncio.sleep


class Clock:
    def __init__(self, start: datetime):
        self.t = start.timestamp()
        self.waiters = []
        self.seq = itertools.count()

    def time(self):
        return self.t

    async def sleep(self, delay, result=None):
        if not delay or delay <= 0:
            await REAL_SLEEP(0)
            return result
        fut = asyncio.get_running_loop().create_future()
        heapq.heappush(self.waiters, (self.t + delay, next(self.seq), fut))
        await fut
        return result

    async def wait_for(self, aw, timeout=None):
        task = asyncio.ensure_future(aw)
        if timeout is None:
            return await task
        timer = asyncio.ensure_future(self.sleep(timeout))
        done, _ = await asyncio.wait({task, timer}, return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            timer.cancel()
            return task.result()
        task.cancel()
        raise asyncio.TimeoutError

    async def settle(self):
        for _ in range(60):
            await REAL_SLEEP(0)

    async def advance_to(self, t_end: float):
        while True:
            await self.settle()
            if self.waiters and self.waiters[0][0] <= t_end:
                t, _, fut = heapq.heappop(self.waiters)
                self.t = max(self.t, t)
                if not fut.done():
                    fut.set_result(None)
                continue
            self.t = max(self.t, t_end)
            await self.settle()
            return


class Market:
    """Each 1-minute candle closes up (+1) or down (-1) by 0.001."""

    def __init__(self, moves: dict):
        self.moves = moves
        self.base = 1.1

    def price(self, ts: float) -> float:
        m0 = int(ts // 60) * 60
        p = self.base
        for m in range(int(self.start // 60) * 60, m0, 60):
            p += 0.001 * self.moves.get(m, 1)
        return round(p + 0.001 * self.moves.get(m0, 1) * (ts - m0) / 60, 6)


class FakeClient:
    latency = 0.0  # seconds a PO tick request takes (production: often more than the old 0.4 s budget)

    def __init__(self, clock, market):
        self.clock, self.market = clock, market

    async def ticks(self, sym, n):
        if self.latency:
            await asyncio.sleep(self.latency)
        now_s = int(self.clock.t)
        return [(ts, self.market.price(ts)) for ts in range(now_s - n, now_s + 1)]


class FakePO:
    def __init__(self, clock, market):
        self.clock, self.market = clock, market
        self.client = FakeClient(clock, market)
        self.is_demo, self.account, self.identity, self.error = True, "demo", "acc-1:True", None
        self.placed = []

    @property
    def connected(self):
        return True

    async def balance(self):
        return 1000.0

    async def place(self, asset, direction, amount, expiry):
        self.placed.append({"asset": asset, "direction": direction, "amount": amount, "expiry": expiry,
                            "at": self.clock.t, "open": self.market.price(self.clock.t)})
        return f"po-{len(self.placed)}"

    async def check_win(self, trade_id, timeout):
        bet = self.placed[int(trade_id.split("-")[1]) - 1]
        await asyncio.sleep(bet["expiry"])
        res = engine.outcome(bet["direction"], bet["open"], self.market.price(self.clock.t))
        profit = round(bet["amount"] * 0.9, 2) if res == "win" else (-bet["amount"] if res == "loss" else 0.0)
        return {"id": trade_id, "asset": bet["asset"], "amount": bet["amount"], "profit": profit, "result": res}


@pytest.fixture
def sim(monkeypatch):
    start = datetime(2026, 12, 21, 10, 46, 0, tzinfo=MSK)
    clock = Clock(start)
    market = Market({})
    market.start = start.timestamp()
    po = FakePO(clock, market)
    mdb = AsyncMongoMockClient()["goodtrade"]
    engine._SEND_LAG.clear()
    for mod in (dbmod, engine, mirror_virtual, trade_reconcile, journal, volatility, focus, chart_trade, sessrep):
        if hasattr(mod, "db"):
            monkeypatch.setattr(mod, "db", mdb)

    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(clock.t, tz)

    fake_now = lambda: datetime.fromtimestamp(clock.t, timezone.utc)  # noqa: E731
    monkeypatch.setattr(dbmod, "now", fake_now)
    monkeypatch.setattr(engine, "now", fake_now)
    monkeypatch.setattr(engine, "datetime", FakeDT)
    monkeypatch.setattr(engine, "time", types.SimpleNamespace(time=clock.time, monotonic=clock.time))
    monkeypatch.setattr(asyncio, "sleep", clock.sleep)
    monkeypatch.setattr(asyncio, "wait_for", clock.wait_for)
    monkeypatch.setattr(engine, "po_for", lambda uid: po)
    monkeypatch.setitem(sys.modules, "hub", types.SimpleNamespace(po_for=lambda uid: po, tg_for=lambda uid: None))
    monkeypatch.setattr(engine, "access_info", lambda user: {"full_access": True})

    async def noop(*a, **kw):
        return None

    async def no_focus(uid, cid):
        return False

    async def empty(*a, **kw):
        return {}

    async def price_now(*a, **kw):
        if po.client.latency:
            await asyncio.sleep(po.client.latency)
        return market.price(clock.t), "pocket-demo"

    async def payout(*a, **kw):
        return 90, "test"

    async def hist(uid, po_asset, start_ts, expiry):
        return market.price(start_ts), market.price(start_ts + expiry), "история свечей PO"

    monkeypatch.setattr(focus, "blocks", no_focus)
    monkeypatch.setattr(elog, "event", noop)
    monkeypatch.setattr(engine, "send_tg", noop)
    monkeypatch.setattr(engine, "notify_pocket", noop)
    monkeypatch.setattr(engine, "notify_virtual", noop)
    monkeypatch.setattr(volatility, "indicators", empty)
    monkeypatch.setattr(volatility, "threshold", empty)
    monkeypatch.setattr(volatility, "zone", lambda th, vol: None)
    monkeypatch.setattr(volatility, "blocked_by", lambda th, vol: False)
    for name in ("get_price", "live_price", "real_live_price", "market_price"):
        monkeypatch.setattr(prices, name, price_now)
    monkeypatch.setattr(prices, "payout_now", payout)
    monkeypatch.setattr(prices, "history_close", hist)
    return types.SimpleNamespace(db=mdb, clock=clock, market=market, po=po, start=start)


def at(sim, start: datetime):
    sim.start = start
    sim.clock.t = start.timestamp()
    sim.market.start = start.timestamp()


async def seed(sim, candle_sync=None, mirror=False, chart=False, parse_mode="session", ch_over=None, **over):
    ch = {"id": CH_ID, "title": "GOODTRADE СИГНАЛЫ", "parse_mode": parse_mode, "real": True, **(ch_over or {})}
    if candle_sync is not None:
        ch["candle_sync"] = candle_sync
    s = {"_id": UID, **dbmod.DEFAULT_SETTINGS, "auto_trade": True, "notify_pocket": False, "strategy": "fixed",
         "fixed_amount": 3.0, "red_skip": False, "tg_channels": [ch], "mirror_virtual": mirror, **over}
    if chart:
        s["chart_trade"] = {"on": True, "accounts": {chart_trade.MAIN: "demo"}}
    await sim.db.settings.replace_one({"_id": UID}, s, upsert=True)
    await sim.db.users.insert_one({"user_id": UID})
    for st in dbmod.STRATEGIES:
        await sim.db.virtual_accounts.insert_one({"user_id": UID, "strategy": st, "balance": 1000.0, "mg_step": 0})


def hm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


TIMED = "В {t} открыли покупку, если сделка зайдёт, в {n} купим ещё раз, если сделка не зайдёт, в {n} перекрытие покупка"
WORDINGS = [
    TIMED,
    "В {t} открыли покупку, если сделка зайдет, в {n} купим ещё раз, если сделка не зайдет, в {n} перекрытие покупка",
    "В {t} открыл покупку, в случае если сделка зайдёт, в {n} покупка, в случае если сделка не зайдёт, в {n} перекрытие покупка",
    "{t} открыл покупку, если зайдёт — в {n} покупка, если не зайдёт — перекрытие в {n} покупка",
]


def goodtrade_session(start: datetime, n: int, latency: float, timed_plan: bool = True, template: str = TIMED):
    """Pair, then n consecutive 1-minute entries; each trader message is posted `latency` s after its candle opened."""
    first = start + timedelta(minutes=1)
    msgs = [(start + timedelta(seconds=5), "EUR/USD OTC")]
    for i in range(n):
        t = first + timedelta(minutes=i)
        nxt = hm(t + timedelta(minutes=1))
        if timed_plan:
            text = template.format(t=hm(t), n=nxt)
        else:
            text = f"В {hm(t)} открыл покупку, если зайдёт покупку, если не зайдёт, перекрытие покупку"
        msgs.append((t + timedelta(seconds=latency), text))
        if i:
            msgs.append((t + timedelta(seconds=max(1, latency - 3)), "С первого раза"))
    end = first + timedelta(minutes=n, seconds=30)
    msgs.append((end, "Закончим на сегодня"))
    entries = [hm(first + timedelta(minutes=i)) for i in range(n)]
    return sorted(msgs, key=lambda m: m[0]), entries


async def replay(sim, msgs):
    results = []
    for at, text in msgs:
        await sim.clock.advance_to(at.timestamp())
        r = await engine.process_signal(UID, text, CH_ID, captured_at=sim.clock.t, extra={"tg_message_ids": [len(results) + 1]})
        results.append((text, r))
    await sim.clock.advance_to(msgs[-1][0].timestamp() + 400)
    return results


async def traded_minutes(sim):
    rows = await sim.db.trades.find({"user_id": UID, "kind": "virtual", "strategy": "fixed", "shadow": {"$ne": True}}, {"_id": 0}).to_list(100)
    virt = sorted(datetime.fromisoformat(r["opened_at"]).astimezone(MSK).strftime("%H:%M") for r in rows)
    pocket = sorted(datetime.fromtimestamp(b["at"], MSK).strftime("%H:%M") for b in sim.po.placed)
    return virt, pocket


async def report(sim):
    sigs = await sim.db.signals.find({"user_id": UID}, {"_id": 0, "text": 1, "status": 1, "note": 1, "received_at": 1}).to_list(100)
    return [(datetime.fromisoformat(s["received_at"]).astimezone(MSK).strftime("%H:%M:%S"), s["status"], s["text"][:60], s.get("note", "")[:110]) for s in sigs]




async def restart(sim):
    """Server restart: every in-flight task dies, in-memory gates/partials are gone, DB state stays; startup cleanup runs."""
    me = asyncio.current_task()
    for t in asyncio.all_tasks():
        if t is not me:
            t.cancel()
    await sim.clock.settle()
    sim.clock.waiters.clear()
    engine._GATES.clear()
    engine._PARTIAL.clear()
    await engine.cleanup_interrupted()


def entry_minutes(sim_trades):
    """Candle a trade belongs to: plan entries fire PLAN_ENTRY_LEAD s before the candle opens."""
    return sorted({(datetime.fromtimestamp(ts + 0.5 + 0.5, MSK).strftime("%H:%M"), d) for ts, d in sim_trades})


async def virtual_entries(sim):
    rows = await sim.db.trades.find({"user_id": UID, "kind": "virtual", "strategy": "fixed", "shadow": {"$ne": True}}, {"_id": 0}).to_list(100)
    return entry_minutes((datetime.fromisoformat(r["opened_at"]).timestamp(), r["direction"]) for r in rows)


def pocket_entries(sim):
    return entry_minutes((b["at"], b["direction"]) for b in sim.po.placed)


# ── 1. Text-only Goodtrade chain, messages 15 s late, PO ticks slower than the old 0.4 s budget ──────────────────

@pytest.mark.parametrize("mirror,chart,template", [(False, False, TIMED), (True, False, TIMED), (False, True, TIMED)]
                         + [(False, False, w) for w in WORDINGS[1:]], ids=["base", "mirror", "chart", "zaidet", "v-sluchae", "dash"])
def test_late_text_chain_with_slow_po_ticks_trades_every_entry(sim, mirror, chart, template):
    sim.po.client.latency = 0.7

    async def go():
        await seed(sim, candle_sync=True, mirror=mirror, chart=chart)
        msgs, entries = goodtrade_session(sim.start, 4, 15, template=template)
        await replay(sim, msgs)
        return entries, await virtual_entries(sim), pocket_entries(sim), await report(sim)

    entries, virt, pocket, rows = asyncio.run(go())
    assert not [r for r in rows if "Нет цены свечи трейдера" in r[3]], rows
    # the first late entry is not entered on PO (no mid-candle entry) but repeated virtually from PO price history (first entry of
    # the session); every following candle is traded by the plan
    assert [m for m, _ in virt] == entries + ["10:51"], (virt, rows)
    assert [m for m, _ in pocket] == entries[1:] + ["10:51"], (pocket, rows)
    assert not [r for r in rows if r[1] == "skipped" and r[2].startswith("В ")], rows


def test_plan_without_trader_price_is_skipped_even_when_both_branches_agree(sim):
    """No price at the decision moment: the bot does not guess, even if both branches name the same direction."""
    sim.po.client.latency = 30  # PO never answers in time

    async def go():
        await seed(sim, candle_sync=True)
        msgs, entries = goodtrade_session(sim.start, 2, 15)
        await replay(sim, msgs)
        return await virtual_entries(sim), await report(sim)

    virt, rows = asyncio.run(go())
    plan = [r for r in rows if r[2].startswith("[план")]
    assert plan and all(r[1] == "skipped" and r[3].startswith("Нет цены в момент решения") for r in plan), rows
    assert ("10:48", "call") not in virt


# ── 2. The real Goodtrade session of 2026-12-20 (AUD/USD OTC M1), 19 messages as recorded in production ─────────

D = datetime(2026, 12, 20, 0, 0, tzinfo=MSK)


def t(hms: str) -> datetime:
    h, m, s = map(float, hms.split(":"))
    return D.replace(hour=int(h), minute=int(m)) + timedelta(seconds=s)


IMG = {"image_status": "read", "image_count": 1, "image_kinds": "photo:1", "image_expiry_seconds": 60, "image_context_only": False}
AUD = {"asset": "AUDUSD", "otc": True}
# 16 channel messages (production showed 19 rows: + 3 synthetic «[план …]»). (received MSK, posted MSK, text, extra) — texts, image fields and lateness exactly as stored in the signals of that session
SESSION_1220 = [
    ("14:38:23", "14:38:23", "👍Друзья! В этом 15:00 мск проведем торговую сессию. ‼️предупреждаю, оповещаю‼️ Торговля на OTC", {}),
    ("14:53:44", "14:53:21", "AUD/CHF OTC", {**IMG, "image_pair": {"asset": "AUDCHF", "otc": True}, "image_ai_seconds": 23.0}),
    ("14:55:39", "14:55:39", "Меняем валютную пару, упал %", {}),
    ("14:58:35", "14:58:23", "AUD/USD OTC", {**IMG, "image_pair": AUD, "image_ai_seconds": 11.7}),
    ("15:00:17", "15:00:17", "Если сделка зайдёт, 15:01 продадим, если сделка не зайдёт, в 15:01 перекрытие покупка", {}),
    ("15:01:36", "15:01:16", "С первого раза\nС первого раза\nAUD/USD OTC продажа M1",
     {**IMG, "image_pair": AUD, "image_direction": "put", "image_ai_seconds": 20.7, "image_caption": "С первого раза",
      "image_excerpt": "AUD/USD OTC; 15:01:02 UTC+3; Время 00:01:00; Сумма 5,000 ₽; Выплата 9,600 ₽; Прибыль +4,600 ₽; +92%"}),
    ("15:01:42", "15:01:42", "В 15:01 открыли продажу, если сделка зайдёт, в 15:02 купим, если сделка не зайдёт, в 15:02 перекрытие продажа", {}),
    ("15:02:26", "15:02:26", "В 15:02 открыли перекрытие продажи, если сделка зайдёт, в 15:03 ещё раз продадим, если сделка не зайдёт, в 15:03 перекрытие продажа", {}),
    ("15:03:26", "15:03:13", "Первое перекрытие\nПервое перекрытие\nAUD/USD OTC продажа M1",
     {**IMG, "image_pair": AUD, "image_direction": "put", "image_ai_seconds": 13.0, "image_caption": "Первое перекрытие",
      "image_excerpt": "AUD/USD OTC; 15:03:01 UTC+3; ▼ 5,000 ₽; Время 00:01:00; Сумма 5,000; Выплата 9,600 ₽; +92%; Прибыль +4,600 ₽"}),
    ("15:03:35", "15:03:35", "В 15:03 открыли продажу, если сделка зайдёт, в 15:04 будем покупать, если сделка не зайдёт, в 15:04 перекрытие продажа", {}),
    ("15:04:35", "15:04:19", "С первого раза",
     {**IMG, "image_direction": "put", "image_entry_time": "15:02", "image_ai_seconds": 16.1, "image_caption": "С первого раза",
      "image_excerpt": "Время открытия: 15:02:59.934; M1; Время закрытия: 15:03:59.169; Ваш прогноз: ПРОДАТЬ; Выплата: 9,600 ₽; Прибыль: +4,600 ₽."}),
    ("RESTART", None, None, None),
    ("15:05:39", "15:04:31", "В 15:04 открыли покупку, если сделка зайдёт, в 15:05 будем продавать, если сделка не зайдёт, в 15:05 перекрытия покупка", {}),
    ("15:05:54", "15:05:40", "С первого раза\nС первого раза\nAUD/USD OTC продажа M1",
     {**IMG, "image_pair": AUD, "image_direction": "put", "image_ai_seconds": 13.9, "image_caption": "С первого раза",
      "image_excerpt": "AUD/USD OTC; 15:05:01 UTC+3; ▼ 5,000 ₽; 00:59; Время 00:01:00; Прибыль: +4,600 ₽; +9,600 ₽"}),
    ("15:06:10", "15:05:21", "В 15:05 открыли продажу, если сделка не зайдёт, в 15:06 перекрытие покупка", {}),
    ("15:06:21", "15:06:12", "С первого раза\nС первого раза\nAUD/USD OTC продажа M1",
     {**IMG, "image_pair": AUD, "image_direction": "put", "image_ai_seconds": 9.0, "image_caption": "С первого раза",
      "image_excerpt": "AUD/USD OTC; Время 00:01:00; Сумма 5,000 ₽; Прибыль: +4,600 ₽; Выплата 9,600 ₽; +92%"}),
    ("15:06:29", "15:06:29", "На этом закончим, за торговую сессию забрали пять из пяти, четыре чистыми\n\nКто заработал ставим 👍🏻", {}),
]
# AI readings as observed in production: the «Чтение заранее» AI took screenshots 15:01 as an entry; «Первое перекрытие» and the
# post-restart screenshots went through the AI signal parser (overlap / plain signal); the pair-less «С первого раза» was «не сигнал».
AHEAD = {"С первого раза\nС первого раза\nAUD/USD OTC продажа M1@15:01": {"type": "open", "direction": "put", "time": "15:01", "overlap": False,
                                                                         "expiry": 60, "plan_win": None, "plan_loss": None, "ai": True}}
AI = {"Первое перекрытие": {"is_signal": False, "is_overlap": True, "multiplier": None},
      "С первого раза\nС первого раза\nAUD/USD OTC продажа M1": {"is_signal": True, "asset": "AUDUSD", "otc": True, "direction": "put",
                                                                  "expiry_seconds": 60, "entry_time": None}}
# Trader's candles (screenshots/texts): 15:00 down, 15:01 up (sell lost → overlap), 15:02 down, 15:03 down, 15:04 up, 15:05 down
MOVES = {"15:00": -1, "15:01": 1, "15:02": -1, "15:03": -1, "15:04": 1, "15:05": -1, "15:06": 1}
TRADER_ENTRIES = [("15:01", "put"), ("15:02", "put"), ("15:03", "put"), ("15:04", "call"), ("15:05", "put")]


def replay_1220(sim, monkeypatch):
    import ahead
    at(sim, t("14:38:00"))
    for hm_, mv in MOVES.items():
        sim.market.moves[int(t(hm_ + ":00").timestamp())] = mv
    sim.po.client.latency = 0.7

    async def fake_ahead(uid, chat_id, text, tz=None):
        return AHEAD.get(f"{text}@{datetime.fromtimestamp(sim.clock.t, MSK):%H:%M}")

    async def fake_parse(text, memory=None):
        for k, v in AI.items():
            if text.startswith(k):
                return dict(v)
        return {"is_signal": False}

    async def no_memory(*a, **kw):
        return None

    monkeypatch.setattr(ahead, "read", fake_ahead)
    monkeypatch.setattr(engine, "parse_signal", fake_parse)
    monkeypatch.setitem(sys.modules, "chmodel", types.SimpleNamespace(memory=no_memory))

    async def go():
        await seed(sim, parse_mode="auto", ch_over={"candle_sync": True, "exp_override": True, "exp_override_s": 60, "session_auto": True})
        ids = []
        for recv, posted, text, extra in SESSION_1220:
            if recv == "RESTART":
                await sim.clock.advance_to(t("15:04:50").timestamp())
                await restart(sim)
                # broker reconciliation after the restart (trade_reconcile) settles the interrupted 15:04 bet
                await sim.db.trades.update_many({"status": "reconciling"}, {"$set": {"status": "closed", "recovery.state": "done"}})
                continue
            await sim.clock.advance_to(t(recv).timestamp())
            r = await engine.process_signal(UID, text, CH_ID, captured_at=t(posted).timestamp(), extra={"tg_message_ids": [len(ids)], **extra})
            ids.append(r["id"])
        await sim.clock.advance_to(t("15:12:00").timestamp())
        docs = {d["id"]: d for d in await sim.db.signals.find({"user_id": UID}, {"_id": 0}).to_list(200)}
        log = await sim.db.session_log.find({"user_id": UID}, {"_id": 0}).to_list(20)
        return ids, docs, await virtual_entries(sim), pocket_entries(sim), log
    return asyncio.run(go())


def test_goodtrade_session_2026_12_20_replay(sim, monkeypatch):
    ids, docs, virt, pocket, log = replay_1220(sim, monkeypatch)
    msgs = [m for m in SESSION_1220 if m[0] != "RESTART"]
    # 16 channel messages + 3 synthetic «[план …]» rows = the 19 signal rows of 14:38–15:06 in production
    assert len(msgs) == 16
    rows = [(m[0], docs[i]["status"], m[2][:40], docs[i].get("note", "")[:100]) for m, i in zip(msgs, ids)]
    plan_rows = [(d["received_at"], d["status"], d["text"][:30], d.get("note", "")[:100]) for d in docs.values() if d["text"].startswith("[план")]
    dump = "\n".join(map(str, rows + plan_rows))
    print("\n" + dump, "\nvirtual:", virt, "\npocket:", pocket)
    by_text = {m[2]: docs[i] for m, i in zip(msgs, ids)}

    # no synthetic plan entry is lost for lack of the trader-candle price, nothing is left «прервано перезапуском»
    assert not [r for r in plan_rows if "Нет цены свечи трейдера" in r[3]], dump
    # plan/comment texts without a screenshot are not «skipped» rows
    texts = [m for m in msgs if m[2].startswith("В 15:")]
    assert all(docs[ids[msgs.index(m)]]["status"] == "ignored" for m in texts), dump
    # the pair-less «С первого раза» screenshot shows a CLOSED trade (close time 15:03:59) → report, not a bet
    closed = by_text["С первого раза"]
    assert closed["status"] == "ignored" and "закрытой сделки" in closed["note"], dump
    # «Первое перекрытие» 15:03 must not be gated shut by the cancelled synthetic plan (prod: stuck «executing» → error on restart)
    ov = by_text["Первое перекрытие\nПервое перекрытие\nAUD/USD OTC продажа M1"]
    assert "gate_id" not in (ov.get("parsed") or {}) and ov["status"] in ("done", "ignored"), dump
    # every candle the trader traded from 15:02 to 15:04 gets exactly one bot bet in the trader's direction, entered at the boundary.
    # 15:05: the chain broke on the restart and the plan for 15:05 arrived 68 s late — only a mid-candle entry was left, which the
    # rules forbid (skip rather than enter mid-minute)
    for minute, direction in TRADER_ENTRIES[1:4]:
        assert [d for m, d in pocket if m == minute] == [direction], (minute, pocket, dump)
        assert [d for m, d in virt if m == minute] == [direction], (minute, virt, dump)
    # after the restart the messages still belong to the session journal
    sess_id = docs[ids[3]]["session_id"]
    assert all(docs[i].get("session_id") == sess_id for i in ids[4:]), dump
    assert len([lg for lg in log if lg["asset"] == "AUDUSD"]) == 1, [(lg["asset"], lg["otc"], lg["started_at"][11:19], lg["end_reason"]) for lg in log]
    assert not [d for m, d in pocket if m in ("15:05", "15:06")], pocket
    # the screenshots of entries already under way are confirmations, never deferred to the next candle
    shot = by_text["С первого раза\nС первого раза\nAUD/USD OTC продажа M1"]
    assert shot["status"] == "ignored" and "не переносим" in shot["note"], dump


# ── 3. Focused cases ───────────────────────────────────────────────────────────────────────────────────────────

def test_closed_trade_screenshot_is_report_and_open_one_uses_session_pair(sim):
    s = {"signal_tz": "Europe/Moscow"}
    at(sim, t("15:04:35"))
    closed = {"image_excerpt": "Время открытия: 15:02:59.934; Время закрытия: 15:03:59.169", "image_entry_time": "15:02"}
    assert engine.closed_trade_shot(closed, s)
    assert engine.closed_trade_shot({"image_entry_time": "15:02", "image_expiry_seconds": 60}, s)
    assert not engine.closed_trade_shot({"image_excerpt": "AUD/USD OTC; 15:04:01 UTC+3; Время 00:01:00", "image_entry_time": "15:04"}, s)
    assert not engine.closed_trade_shot({"image_excerpt": "AUD/USD OTC; 15:05:01 UTC+3; ▼ 5,000 ₽; 00:59"}, s)

    async def go():
        await seed(sim, ch_over={"candle_sync": False})
        await engine.process_signal(UID, "AUD/USD OTC", CH_ID, captured_at=sim.clock.t)
        rep = await engine.process_signal(UID, "С первого раза", CH_ID, captured_at=sim.clock.t,
                                          extra={**IMG, "image_direction": "put", **closed})
        await sim.clock.advance_to(t("15:05:02").timestamp())
        ent = await engine.process_signal(UID, "Открыл продажу", CH_ID, captured_at=sim.clock.t,
                                          extra={**IMG, "image_direction": "put", "image_excerpt": "15:05:01 UTC+3; ▼ 5,000 ₽; 00:59"})
        await sim.clock.advance_to(t("15:07:00").timestamp())
        return rep, ent, await sim.db.signals.find_one({"id": ent["id"]}, {"_id": 0})

    rep, ent, ent_doc = asyncio.run(go())
    assert rep["status"] == "ignored" and "закрытой сделки" in rep["note"]
    assert ent_doc["image_pair"] == {"asset": "AUDUSD", "otc": True} and "пара сессии" in ent_doc["pair_note"]
    assert ent_doc["parsed"]["po_asset"] == "AUDUSD_otc" and ent_doc["parsed"]["direction"] == "put"
    assert ent_doc["status"] == "done"


def test_restart_rearms_future_entry_and_drops_past_one(sim):
    async def go():
        await seed(sim)
        base = {"user_id": UID, "channel": "GOODTRADE СИГНАЛЫ", "channel_id": CH_ID, "source": "telegram", "received_at": engine.iso(), "note": ""}
        p = {"is_signal": True, "asset": "EURUSD", "otc": True, "direction": "call", "expiry_seconds": 60, "entry_time": None,
             "po_asset": "EURUSD_otc", "session": True, "candle_entry": True}
        await sim.db.signals.insert_many([
            {**base, "id": "future", "status": "executing", "parsed": {**p, "fire_at": sim.clock.t + 20}},
            {**base, "id": "past", "status": "executing", "parsed": {**p, "fire_at": sim.clock.t - 5}},
            {**base, "id": "gated", "status": "executing", "parsed": {**p, "fire_at": sim.clock.t + 20, "gate_id": "g"}},
        ])
        await engine.cleanup_interrupted()
        await sim.clock.advance_to(sim.clock.t + 120)
        return {d["id"]: d for d in await sim.db.signals.find({}, {"_id": 0}).to_list(10)}

    docs = asyncio.run(go())
    assert docs["future"]["status"] == "done" and docs["future"].get("resumed_at")
    assert docs["past"]["status"] == "error" and "свеча входа уже прошла" in docs["past"]["note"]
    assert docs["gated"]["status"] == "error"
    assert [d for _, d in pocket_entries(sim)] == ["call"]


@pytest.mark.parametrize("candle_move,expected", [(1, "put"), (-1, "call")])
def test_branch_resolved_by_previous_bot_trade_without_trader_candle_price(sim, monkeypatch, candle_move, expected):
    """History ticks (trader-candle open) never arrive; the live tick does. «зайдёт» = the bot's 10:47 call won."""
    async def ticks(sym, n):
        await asyncio.sleep(30 if n > 10 else 0.2)
        now_s = int(sim.clock.t)
        return [(ts, sim.market.price(ts)) for ts in range(now_s - n, now_s + 1)]

    monkeypatch.setattr(sim.po.client, "ticks", ticks)
    sim.market.moves[int((sim.start + timedelta(minutes=1)).timestamp())] = candle_move

    async def go():
        await seed(sim, candle_sync=True)
        msgs = [(sim.start + timedelta(seconds=5), "EUR/USD OTC"),
                (sim.start + timedelta(minutes=1, seconds=-3),
                 "В 10:47 открыли покупку, если сделка зайдёт, в 10:48 продадим, если сделка не зайдёт, в 10:48 перекрытие покупка")]
        await replay(sim, msgs)
        plan = await sim.db.signals.find_one({"text": {"$regex": "^\\[план 10:48"}}, {"_id": 0})
        return plan, await virtual_entries(sim)

    plan, virt = asyncio.run(go())
    assert plan["status"] == "done" and plan["decide"]["basis"] in ("po_entry", "po_deal", "po_stream"), plan
    assert ("10:48", expected) in virt and ("10:47", "call") in virt
    assert bool(plan["parsed"].get("overlap")) is (expected == "call")


def test_slow_plan_message_still_enters_at_next_boundary(sim):
    """Plan text delivered 25 s after posting (> 20 s limit) but before its plan minute: the plan still enters at the boundary."""
    async def go():
        await seed(sim, candle_sync=True)
        await sim.clock.advance_to((sim.start + timedelta(seconds=5)).timestamp())
        await engine.process_signal(UID, "EUR/USD OTC", CH_ID, captured_at=sim.clock.t)
        await sim.clock.advance_to((sim.start + timedelta(minutes=1, seconds=40)).timestamp())
        r = await engine.process_signal(UID, TIMED.format(t="10:47", n="10:48"), CH_ID, captured_at=sim.clock.t - 25)
        await sim.clock.advance_to(sim.clock.t + 200)
        return r, await virtual_entries(sim)

    r, virt = asyncio.run(go())
    # 40 s into 10:47 and the session's first entry: repeated virtually from price history, the plan enters 10:48 at the boundary
    assert r["status"] == "executing" and r["note"].startswith("Первый вход трейдера 10:47")
    assert [m for m, _ in virt] == ["10:47", "10:48"]
