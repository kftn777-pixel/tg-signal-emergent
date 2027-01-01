"""Цифровой двойник ALEXGOODTRADE — виртуальный источник сигналов «ALEXGOODTRADE (двойник)» (канал twin_alex).

Двойник сам смотрит минутные свечи Pocket Option выбранных OTC-пар и входит по правилам из обучающих видео трейдера
(twin_levels: уровни, тени, коридор, «гора», W): решение за DECIDE (0.9 с) до закрытия свечи, вход за ENTRY_BEFORE_CLOSE_S
(0.6 с) — ровно «с новой минуты», экспирация 1 мин. Не выиграло (доджи тоже) — перекрытие в ту же сторону с началом следующей
свечи по общей логике серий (series_cap = plan_series_max_overlaps, множитель = mg_multiplier канала/настроек, сброс ставки
на базу после последнего перекрытия делает engine.run_virtual через series_end). Сессия = до N входов в окне времени,
стоп после N проигранных серий / дневного лимита убытка / лимита сделок.

БЕЗОПАСНОСТЬ: двойник только виртуальный. Каждый его сигнал помечен own_virtual_only=True (нет REAL-ставок, нет «Зеркала
виртуального», нет «Торговли по графику»), run_real для канала twin_alex перехватывается и не вызывает брокера, а
place_any отказывает в заявке с пометкой twin, если счёт не DEMO. Отдельная настройка twin_po_demo (по умолчанию выкл.)
разрешает ставки только на PO DEMO основного счёта после подтверждения именно этого DEMO-счёта; REAL — никогда, счёт не
переключается. Без живых котировок Pocket Option (нет свечей/тиков ≤3 с) двойник не торгует и пишет почему; Yahoo для
решений не используется.

Подключается из focus.py (install + router + фоновый цикл по startup), engine.py и server.py не меняются."""
import asyncio
import logging
import re
import time
import uuid
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

import twin_learn
import twin_levels as tl
from auth import get_current_user
from db import db, get_settings, iso, now, update_settings

log = logging.getLogger("twin_alex")
router = APIRouter(prefix="/api/twin-alex")
TWIN_ID = "twin_alex"
TITLE = "ALEXGOODTRADE (двойник)"
SOURCE = "twin"
DEFAULT_PAIRS = ["CHFNOK_otc"]
AUTO_PAIRS = 3
PREFETCH_S = 12.0
CLOSE_READ_S = 2.5
TICK_MAX_AGE_S = 3.0
REPORT_DELAY_S = 90
VIRTUAL_ONLY = "Двойник ALEXGOODTRADE: только виртуально — ставки Pocket Option для двойника выключены"
REAL_BLOCK = "Двойник ALEXGOODTRADE: активен счёт REAL — ставки двойника на REAL запрещены, только виртуально"
DIR_RU = {"call": "покупка", "put": "продажа"}
RES_RU = {"win": "✅ плюс", "loss": "❌ минус", "draw": "➖ ничья"}
_bet: ContextVar = ContextVar("twin_po_demo_bet", default=None)
_tasks: set = set()
_bt_jobs: dict = {}
_loop: dict = {"task": None}


def _spawn(coro):
    t = asyncio.ensure_future(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
    return t


# ── settings / channel / rules ───────────────────────────────────────────────────────────────────────────────────

def cfg(s: dict) -> dict:
    d = s.get("twin_alex") or {}
    return {"enabled": d.get("enabled") is True, "po_demo": d.get("po_demo") is True, "po_demo_ok": d.get("po_demo_ok"),
            # whitelist (twin_learn.PAIRS by default); an explicit [] is kept = the twin trades nothing
            "pairs": [p for p in d["pairs"] if isinstance(p, str)] if isinstance(d.get("pairs"), list) else list(twin_learn.PAIRS),
            "min_payout": d.get("min_payout", 90), "max_payout_skips": d.get("max_payout_skips", 3)}


async def pair_payout(uid: str, pair: str) -> dict:
    """Current PO payout; the shared helper's 10-minute fallback is too old for twin entries."""
    import prices
    try:
        value, source = await prices.payout_now(uid, pair)
        cached = prices._PAY.get(pair) if "мин назад" in str(source) else None
        age = time.time() - cached[1] if cached else None
        if "мин назад" in str(source) and age is None:
            match = re.search(r"(\d+) мин назад", source)
            age = int(match.group(1)) * 60 if match else 301
        if value is None or float(value) <= 0 or not source or "устарела" in source or (age is not None and age > 300):
            return {"payout": None, "source": source, "reason": "нет данных по выплате"}
        return {"payout": float(value), "source": source, "reason": None}
    except Exception:
        return {"payout": None, "source": None, "reason": "нет данных по выплате"}


def payout_reason(info: dict, threshold: float) -> str | None:
    if info["payout"] is None:
        return "нет данных по выплате"
    if info["payout"] < threshold:
        return f"выплата {info['payout']:g}% < {threshold:g}%"
    return None


def is_twin(ctx_or_cid) -> bool:
    cid = ctx_or_cid.get("channel_id") if isinstance(ctx_or_cid, dict) else ctx_or_cid
    return str(cid) == TWIN_ID


def channel_doc(old: dict | None = None) -> dict:
    return {**(old or {}), "id": TWIN_ID, "title": TITLE, "real": False, "parse_mode": "auto", "twin": True,
            "mult": float((old or {}).get("mult") or 1.0)}


async def ensure_channel(uid: str) -> dict:
    """The twin is a channel row in own_channels (so stats, focus and the signal feed treat it like any source); real stays False."""
    s = await get_settings(uid)
    chs = list(s.get("own_channels") or [])
    old = next((c for c in chs if str(c.get("id")) == TWIN_ID), None)
    doc = channel_doc(old)
    if old != doc:
        chs = [c for c in chs if str(c.get("id")) != TWIN_ID] + [doc]
        await update_settings(uid, {"own_channels": chs})
    return doc


async def load_rules(uid: str) -> dict:
    d = await db.twin_rules.find_one({"_id": uid}, {"_id": 0, "rules": 1})
    return tl.merged_rules((d or {}).get("rules"))


def goodtrade_channel(s: dict) -> dict | None:
    return next((c for c in s.get("tg_channels", []) if re.search(r"goodtrade|гудтрейд", str(c.get("title") or "").replace(" ", ""), re.I)), None)


def series_settings(s: dict, rules: dict) -> dict:
    """Overlap cap and multiplier: rules JSON override, else the Goodtrade channel's effective settings (its preset), else the bot's."""
    import engine
    gt = goodtrade_channel(s)
    base = engine.effective(s, gt) if gt else s
    ser = rules.get("series") or {}
    cap = ser.get("max_overlaps")
    mult = ser.get("multiplier")
    return {"max_overlaps": int(cap) if cap is not None else engine.series_cap(base),
            "multiplier": float(mult) if mult else engine.series_multiplier(s, gt),
            "from": "правила двойника" if (cap is not None or mult) else ("канал Goodtrade" if gt else "настройки бота")}


# ── Pocket Option quotes (never Yahoo for decisions) ─────────────────────────────────────────────────────────────

def _responsive(m) -> bool:
    return bool(m and m.connected and getattr(m, "responsive", lambda: True)())


def quote_po(uid: str):
    """Responsive PO connection for candles/ticks: the main account first (the twin's virtual entries price on it), then the
    quote-only REAL feed. None = no live Pocket Option data → the twin does not trade."""
    from hub import po_for
    main = po_for(uid)
    if _responsive(main):
        return main, ("pocket-real" if main.account == "real" else "pocket-demo")
    import recon
    real = recon._real.get(uid)
    if _responsive(real):
        return real, "pocket-real"
    return None, None


def health_note(uid: str) -> str:
    from hub import po_for
    main = po_for(uid)
    if main is None or not main.connected:
        return "Pocket Option не подключён — двойник не торгует (нужны живые свечи PO)"
    return f"Pocket Option {main.stall_note() if hasattr(main, 'stall_note') and main.stall_note() else 'не отвечает'} — двойник не торгует"


def _ts(v) -> float:
    v = float(v)
    return v / 1000 if v > 1e11 else v


async def closed_candles(po, po_asset: str, n: int) -> list:
    rows = await asyncio.wait_for(po.client.candles(po_asset, 60, n), 9)
    out = []
    for r in rows or []:
        t = r.get("time", r.get("timestamp"))
        if t is None or r.get("open") is None:
            continue
        out.append({"t": int(_ts(t)), "o": r["open"], "h": r.get("high"), "l": r.get("low"), "c": r["close"]})
    return tl.norm(out)


async def fresh_ticks(po, po_asset: str, until: float) -> list:
    """Ticks of the current minute, polled from CLOSE_READ_S before the decision; the newest answer obtained before `until`."""
    best = []
    while until - time.time() > 0.05:
        try:
            ticks = await asyncio.wait_for(po.client.ticks(po_asset, 62), max(0.05, until - time.time()))
        except Exception:
            break
        if ticks:
            best = [(_ts(t), float(p)) for t, p in ticks]
        await asyncio.sleep(min(0.25, max(0.0, until - time.time() - 0.05)))
    return best


def forming(closed: list, ticks: list, minute_t: int, at: float) -> tuple:
    """Candles with the forming candle of minute_t built from its ticks; (candles, None) or ([], reason) when data is stale."""
    if not closed:
        return [], "нет минутных свечей Pocket Option"
    if closed[-1]["t"] < minute_t - 120:
        return [], f"свечи PO устарели (последняя закрытая {datetime.fromtimestamp(closed[-1]['t'], timezone.utc):%H:%M} UTC)"
    if not ticks or at - ticks[-1][0] > TICK_MAX_AGE_S or ticks[-1][0] - at > 5:
        return [], f"нет свежего тика PO (≤{TICK_MAX_AGE_S:g} с) — котировки устарели"
    cur = [p for t, p in ticks if t >= minute_t]
    if not cur:
        return [], "нет тиков текущей свечи"
    prev_close = closed[-1]["c"] if closed[-1]["t"] == minute_t - 60 else cur[0]
    x = {"t": minute_t, "o": prev_close, "h": max([prev_close] + cur), "l": min([prev_close] + cur), "c": cur[-1]}
    return [c for c in closed if c["t"] < minute_t] + [x], None


async def remember_candles(asset: str, cs: list, src: str) -> None:
    """Closed OHLC candles kept for later backtests (separate from po_candles, which other code reads as open/close only)."""
    for c in cs[-3:]:
        await db.twin_candles.update_one({"asset": asset, "ts": c["t"]}, {"$set": {"o": c["o"], "h": c["h"], "l": c["l"], "c": c["c"], "src": src}}, upsert=True)


# ── safety: run_real / place_any wrappers ────────────────────────────────────────────────────────────────────────

async def po_demo_allowed(uid: str, s: dict):
    """True only if twin_po_demo is on, the twin is on, the main account is a connected DEMO the user confirmed, and the twin channel
    is not bound to an extra account. Otherwise the reason (the bet stays virtual)."""
    from hub import po_for
    import mirror_virtual
    import poaccounts
    fresh = await get_settings(uid)
    c = cfg(fresh)
    if not c["enabled"] or not c["po_demo"]:
        return VIRTUAL_ONLY
    po = po_for(uid)
    if po is None or not po.connected:
        return "Двойник ALEXGOODTRADE: PO DEMO не подключён — только виртуально"
    if po.is_demo is not True or po.account == "real":
        return REAL_BLOCK
    if c["po_demo_ok"] != mirror_virtual.account_key(po):
        return "Двойник ALEXGOODTRADE: счёт DEMO сменился — подтвердите ставки двойника на PO DEMO заново"
    if poaccounts.route({**s, **fresh}, TWIN_ID):
        return "Двойник ALEXGOODTRADE: канал привязан к доп. счёту Pocket Option — ставки двойника только на основной DEMO, не ставлю"
    return True


def wrap_run_real(original):
    async def run_real(ctx: dict, p: dict, s: dict):
        if not is_twin(ctx) and not p.get("twin"):
            return await original(ctx, p, s)
        ok = await po_demo_allowed(ctx["uid"], s)
        if ok is not True:
            return ok
        token = _bet.set({"uid": ctx["uid"], "sig_id": ctx["sig_id"]})
        try:
            # virtual_only stays True: «Зеркало виртуального» never applies; the normal run_real filters and limits all do
            return await original({**ctx, "real_enabled": True, "virtual_only": True}, p, s)
        finally:
            _bet.reset(token)
    run_real.twin_alex = True
    return run_real


def wrap_place_any(original):
    async def place_any(po, p: dict, amount: float, tid: str) -> str:
        if not p.get("twin"):
            return await original(po, p, amount, tid)
        from placement_gate import PlacementPaused
        bet = _bet.get()
        if not bet:
            raise PlacementPaused(VIRTUAL_ONLY)
        if getattr(po, "is_demo", None) is not True or getattr(po, "account", None) == "real":
            raise PlacementPaused(REAL_BLOCK)
        if (await po_demo_allowed(bet["uid"], {})) is not True:
            raise PlacementPaused(VIRTUAL_ONLY)
        return await original(po, p, amount, tid)
    place_any.twin_alex = True
    return place_any


def install() -> None:
    import engine
    if not getattr(engine.run_real, "twin_alex", False):
        engine.run_real = wrap_run_real(engine.run_real)
    if not getattr(engine.place_any, "twin_alex", False):
        engine.place_any = wrap_place_any(engine.place_any)


# ── state ────────────────────────────────────────────────────────────────────────────────────────────────────────

async def get_state(uid: str) -> dict:
    return await db.twin_state.find_one({"_id": uid}, {"_id": 0}) or {}


async def set_state(uid: str, **fields) -> None:
    await db.twin_state.update_one({"_id": uid}, {"$set": fields}, upsert=True)


def _local(ts: float, s: dict) -> datetime:
    return datetime.fromtimestamp(ts, ZoneInfo(s.get("signal_tz") or "Europe/Moscow"))


async def auto_pairs(uid: str) -> list:
    since = iso(now() - timedelta(days=7))
    rows = await db.trades.aggregate([
        {"$match": {"user_id": uid, "opened_at": {"$gte": since}, "asset": {"$regex": "_otc$"}, "shadow": {"$ne": True}, "channel_id": {"$ne": TWIN_ID}}},
        {"$group": {"_id": "$asset", "n": {"$sum": 1}}}, {"$sort": {"n": -1}}, {"$limit": AUTO_PAIRS}]).to_list(AUTO_PAIRS)
    out = list(DEFAULT_PAIRS)
    for r in rows:
        if r["_id"] and r["_id"] not in out:
            out.append(r["_id"])
    return out


def _asset(po_asset: str) -> tuple:
    return po_asset.replace("_otc", ""), po_asset.endswith("_otc")


async def day_stats(uid: str, s: dict) -> dict:
    start = iso(now().replace(hour=0, minute=0, second=0, microsecond=0))
    start = max(start, s.get("limits_reset_at") or start)
    q = {"user_id": uid, "channel_id": TWIN_ID, "kind": "virtual", "strategy": s.get("strategy") or "fixed", "shadow": {"$ne": True},
         "opened_at": {"$gte": start}}
    rows = await db.trades.find(q, {"_id": 0, "status": 1, "profit": 1}).to_list(5000)
    return {"legs": len(rows), "profit": round(sum(float(r.get("profit") or 0) for r in rows if r.get("status") == "closed"), 2)}


async def stop_reason(uid: str, s: dict, rules: dict, sess: dict) -> str | None:
    """Why no NEW series may start now (a running series always finishes its overlaps)."""
    import engine
    ses = rules["session"]
    if sess.get("entries", 0) >= int(ses.get("max_entries") or 6):
        return f"лимит входов сессии ({int(ses.get('max_entries') or 6)})"
    if time.time() >= sess.get("ends_at", 0):
        return f"окно сессии {int(ses.get('window_min') or 30)} мин закончилось"
    import series_streak
    n = ses.get("stop_series_losses")
    if n is None:
        # «Макс. N серий подряд» = fully lost series in a row before the stop (shared with Goodtrade); the stricter of it and max_loss_streak
        n = min([v for v in (series_streak.limit(s), int(s.get("max_loss_streak") or 0)) if v] or [0])
    n = int(n)
    if n and sess.get("lost_streak", 0) >= n:
        return f"стоп после {n} проигранных серий подряд (стоп: проиграно {sess.get('lost_streak', 0)} серий подряд, лимит «Макс. N серий подряд»)"
    d = await day_stats(uid, s)
    if s.get("max_daily_loss") and d["profit"] <= -float(s["max_daily_loss"]):
        return f"дневной лимит убытка {float(s['max_daily_loss']):g} $ (виртуально двойника {d['profit']:+.2f})"
    if s.get("max_trades_per_day") and d["legs"] >= int(s["max_trades_per_day"]):
        return f"дневной лимит сделок ({int(s['max_trades_per_day'])})"
    if engine.block_active(s) and not engine.bypass(s, "loss_streak"):
        return "блок после серии проигрышей активен (панель «Автоторговля»)"
    return None


def new_session(close_at: float, rules: dict, pairs: list, why: str) -> dict:
    ses = rules["session"]
    return {"id": uuid.uuid4().hex, "started_at": close_at, "ends_at": close_at + float(ses.get("window_min") or 30) * 60,
            "entries": 0, "series": 0, "won": 0, "lost": 0, "lost_streak": 0, "first_won": 0, "active": True, "pairs": pairs,
            "rules": {}, "why": why, "end_reason": None, "ended_at": None}


def may_start(st: dict, rules: dict, s: dict, close_at: float) -> str | None:
    ses = rules["session"]
    sess = st.get("session") or {}
    if (ses.get("mode") or "toggle") == "schedule":
        hm = _local(close_at, s).strftime("%H:%M")
        if hm in (ses.get("schedule") or []) and sess.get("started_hm") != _local(close_at, s).strftime("%Y%m%d") + hm:
            return f"по расписанию {hm}"
        return None
    if not sess:
        return "включён переключатель"
    if sess.get("ended_at") and close_at - sess["ended_at"] >= float(ses.get("pause_min") or 0) * 60:
        return f"пауза {float(ses.get('pause_min') or 0):g} мин после прошлой сессии"
    return None


# ── signal emission ──────────────────────────────────────────────────────────────────────────────────────────────

async def emit(uid: str, ch: dict, pair: str, direction: str, close_at: float, sess: dict, ser: dict, decision: dict | None,
               overlap: dict | None, quote: tuple = (None, None)) -> str:
    import engine
    asset, otc = _asset(pair)
    depth = (overlap or {}).get("depth", 0)
    # quote = the PO price this boundary was decided with: the entry price of this leg (the next decision reads the same feed)
    p = {"is_signal": True, "asset": asset, "otc": otc, "direction": direction, "expiry_seconds": 60, "fixed_expiry": True,
         "po_asset": pair, "session": True, "twin": True, "fire_at": close_at - engine.entry_lead(), "close_at": close_at,
         "candle_entry": True, "series_id": ser["id"], **({"overlap": overlap} if overlap else {}),
         **({"stream_open": quote[0], "stream_open_source": quote[1]} if quote[0] is not None else {})}
    hm = datetime.fromtimestamp(close_at, ZoneInfo("UTC")).strftime("%H:%M")
    if overlap:
        note = f"Двойник: перекрытие №{depth} {DIR_RU[direction]} на том же уровне — прошлый вход не выиграл (×{overlap['multiplier']:g})"
        what = ser.get("understood") or ""
    else:
        what = tl.understood(decision)
        note = f"Двойник: {what}"
    sig = {"id": str(uuid.uuid4()), "user_id": uid, "text": f"[двойник ALEXGOODTRADE] {pair} {DIR_RU[direction]}" + (f" · перекрытие {depth}" if depth else ""),
           "channel": TITLE, "channel_id": TWIN_ID, "source": SOURCE, "origin": SOURCE, "received_at": iso(), "status": "executing",
           "parsed": p, "note": note, "own_virtual_only": True,
           "twin": {"session_id": sess["id"], "series_id": ser["id"], "depth": depth, "rule_id": ser["rule_id"], "rule": ser["rule"],
                    "video": ser.get("video"), "evidence": (decision or {}).get("evidence") or ser.get("evidence"),
                    "structure": (decision or {}).get("structure"), "understood": what, "entry_utc": hm}}
    await db.signals.insert_one(dict(sig))
    _spawn(engine.execute(uid, sig["id"], p, ch))
    return sig["id"]


async def leg_open_price(uid: str, sig_id: str) -> tuple:
    t = await db.trades.find_one({"user_id": uid, "signal_id": sig_id, "kind": "virtual", "shadow": {"$ne": True}, "open_price": {"$ne": None}},
                                 {"_id": 0, "open_price": 1, "price_source": 1, "open_price_source": 1}, sort=[("strategy", 1)])
    return (t["open_price"], t.get("open_price_source") or t.get("price_source")) if t else (None, None)


async def finish_series(uid: str, sess: dict, ser: dict, result: str, why: str, close_at: float, rules: dict) -> dict:
    sess = dict(sess)
    sess["series"] = sess.get("series", 0) + 1
    if result == "win":
        sess["won"] = sess.get("won", 0) + 1
        sess["lost_streak"] = 0
        if ser.get("depth", 0) == 0:
            sess["first_won"] = sess.get("first_won", 0) + 1
    elif result == "loss":
        sess["lost"] = sess.get("lost", 0) + 1
        sess["lost_streak"] = sess.get("lost_streak", 0) + 1
    import series_streak
    if result == "win":
        await series_streak.won(uid, TWIN_ID, sess["id"], ser["id"])
    elif result == "loss":
        await series_streak.lost(uid, TWIN_ID, sess["id"], await get_settings(uid), ser["id"], TITLE)
    rid = ser.get("rule_id")
    sess.setdefault("rules", {})[rid] = sess["rules"].get(rid, 0) + 1
    await db.twin_series.insert_one({"user_id": uid, "session_id": sess["id"], "series_id": ser["id"], "pair": ser["pair"], "direction": ser["direction"],
                                     "rule_id": rid, "depth": ser.get("depth", 0), "result": result, "why": why, "at": iso(), "started_at": ser.get("started_at")})
    cd = float(rules["session"].get("pair_cooldown_min") or 0) * 60
    await db.twin_state.update_one({"_id": uid}, {"$set": {f"cooldown.{ser['pair']}": close_at + cd, "series": None, "session": sess}}, upsert=True)
    return sess


async def end_session(uid: str, sess: dict, reason: str, close_at: float) -> None:
    sess = {**sess, "active": False, "end_reason": reason, "ended_at": close_at}
    await set_state(uid, session=sess)
    from elog import event
    await event(uid, "twin", "info", "Двойник ALEXGOODTRADE: сессия завершена", reason)
    if sess.get("entries"):
        _spawn(report_later(uid, sess["id"]))


async def minute(uid: str, close_at: float) -> None:
    """One candle of the twin: called PREFETCH_S before the close of the candle that closes at close_at."""
    import engine
    import focus
    s = await get_settings(uid)
    c = cfg(s)
    if not c["enabled"]:
        return
    if twin_minute.settings(s)["every_minute"]:
        return await twin_minute.minute(uid, close_at, s, c)  # v2: every minute inside a session, nothing outside
    rules = await load_rules(uid)
    st = await get_state(uid)
    sess = st.get("session") or {}
    ser = st.get("series")
    if not sess.get("active"):
        why = may_start(st, rules, s, close_at)
        if not why:
            return
        if not c["pairs"]:
            return
        checks = dict(zip(c["pairs"], await asyncio.gather(*(pair_payout(uid, p) for p in c["pairs"]))))
        eligible = [p for p in c["pairs"] if not payout_reason(checks[p], c["min_payout"])]
        if not eligible:
            await set_state(uid, health={"ok": False, "note": f"нет пар с выплатой >= {c['min_payout']:g}%", "at": iso()})
            return
        sess = new_session(close_at, rules, eligible, why)
        if (rules["session"].get("mode") or "toggle") == "schedule":
            sess["started_hm"] = _local(close_at, s).strftime("%Y%m%d%H:%M")
        await set_state(uid, session=sess, series=None)
        ser = None
    if not bypass_focus(s) and await focus.blocks(uid, TWIN_ID):
        await set_state(uid, health={"ok": False, "note": "Фокус на другом канале — двойник ждёт", "at": iso()})
        return
    po, src = quote_po(uid)
    if po is None:
        await set_state(uid, health={"ok": False, "note": health_note(uid), "at": iso()})
        if ser:
            await finish_series(uid, sess, ser, "aborted", "нет живых котировок Pocket Option — результат входа не определить, перекрытие не открываю", close_at, rules)
        return
    minute_t = int(close_at) - 60
    if ser and ser.get("leg_t") != minute_t and not ser.get("pending_overlap"):
        sess = await finish_series(uid, sess, ser, "aborted", "серия прервана (пропущено решение, например перезапуск сервера)", close_at, rules)
        ser = None
    stop = None if ser else await stop_reason(uid, s, rules, sess)
    if stop:
        await end_session(uid, sess, stop, close_at)
        return
    cool = st.get("cooldown") or {}
    pairs = [ser["pair"]] if ser else [p for p in sess.get("pairs") or DEFAULT_PAIRS if cool.get(p, 0) <= close_at]
    if not pairs:
        return
    look = int(rules.get("lookback", 60))
    got = await asyncio.gather(*[closed_candles(po, p, look) for p in pairs], return_exceptions=True)
    closed = {p: (g if isinstance(g, list) else []) for p, g in zip(pairs, got)}
    for p, cs in closed.items():
        if cs:
            _spawn(remember_candles(p, cs, src))
    decide_at = close_at - engine.DECIDE
    await asyncio.sleep(max(0.0, decide_at - CLOSE_READ_S - time.time()))
    ticks = await asyncio.gather(*[fresh_ticks(po, p, decide_at) for p in pairs], return_exceptions=True)
    await asyncio.sleep(max(0.0, decide_at - time.time()))
    at = time.time()
    data, why_stale = {}, []
    for p, tk in zip(pairs, ticks):
        cs, why = forming(closed[p], tk if isinstance(tk, list) else [], minute_t, at)
        if why:
            why_stale.append(f"{p}: {why}")
        else:
            data[p] = cs
    await set_state(uid, health={"ok": bool(data), "note": "; ".join(why_stale) if why_stale else f"котировки PO живые ({src})", "at": iso(), "source": src})
    ch = await ensure_channel(uid)
    if ser:
        cs = data.get(ser["pair"])
        if not cs:
            await finish_series(uid, sess, ser, "aborted", "котировки PO устарели — результат входа не определить, перекрытие не открываю (двойник не торгует)", close_at, rules)
            return
        op, op_src = (None, None) if ser.get("pending_overlap") else await leg_open_price(uid, ser["last_signal_id"])
        if op is None and not ser.get("pending_overlap"):
            await finish_series(uid, sess, ser, "aborted", "нет цены входа виртуальной сделки — серия остановлена", close_at, rules)
            return
        if not ser.get("pending_overlap") and not engine.po_family(op_src):
            # 30.12 18:53: the leg went in at a Yahoo price and the PO close read it as lost → an overlap after a WIN
            await finish_series(uid, sess, ser, "aborted", f"цена входа из {op_src}, а не Pocket Option — результат не определить, перекрытие не открываю", close_at, rules)
            return
        res = "loss" if ser.get("pending_overlap") else engine.outcome(ser["direction"], op, cs[-1]["c"])
        if not ser.get("pending_overlap"):
            engine.register_decision(ser["last_signal_id"], cs[-1]["c"], src, op, ser["direction"], res == "win",
                                     "doji" if res == "draw" else "green", "twin")
        if res == "win":
            await finish_series(uid, sess, ser, "win", "выиграл" + (" с первого раза" if not ser.get("depth") else f" на перекрытии {ser['depth']}"), close_at, rules)
            return
        if res == "draw" and not (rules.get("series") or {}).get("doji_is_loss", True):
            await finish_series(uid, sess, ser, "draw", "ничья — серия закрыта", close_at, rules)
            return
        sset = series_settings(s, rules)
        if ser.get("depth", 0) >= sset["max_overlaps"]:
            await finish_series(uid, sess, ser, "loss", f"проиграно {sset['max_overlaps']} перекрытий — серия закрыта, ставка на базу", close_at, rules)
            return
        direction = ser["direction"]
        if (rules.get("series") or {}).get("overlap_direction") == "rule":
            d = tl.evaluate(cs, rules)
            direction = d["direction"] if d else direction
        depth = ser.get("depth", 0) + 1
        payout = await pair_payout(uid, ser["pair"])
        reason = payout_reason(payout, c["min_payout"])
        if reason:
            await set_state(uid, series={**ser, "pending_overlap": True}, health={"ok": False, "note": reason, "at": iso()},
                            last_eval={"at": iso(), "pairs": [ser["pair"]], "fired": None, "note": reason})
            return
        sig_id = await emit(uid, ch, ser["pair"], direction, close_at, sess, ser, None,
                            {"prev_signal_id": ser["last_signal_id"], "multiplier": sset["multiplier"], "depth": depth}, (cs[-1]["c"], src))
        sess = {**sess, "entries": sess.get("entries", 0) + 1}
        await set_state(uid, session=sess, series={**ser, "depth": depth, "pending_overlap": False, "direction": direction, "last_signal_id": sig_id, "leg_t": int(close_at)})
        return
    best = None
    checks = {p: await pair_payout(uid, p) for p in data}
    for p, cs in data.items():
        if payout_reason(checks[p], c["min_payout"]):
            continue
        d = tl.evaluate(cs, rules)
        if d and (best is None or (d["priority"], d["evidence"]["score"]) > (best[1]["priority"], best[1]["evidence"]["score"])):
            best = (p, d)
    if not best:
        reason = next((payout_reason(checks[p], c["min_payout"]) for p in data if payout_reason(checks[p], c["min_payout"])), None)
        await set_state(uid, last_eval={"at": iso(), "pairs": list(data), "fired": None, "note": reason})
        return
    p, d = best
    ser = {"id": uuid.uuid4().hex, "pair": p, "direction": d["direction"], "depth": 0, "rule_id": d["rule_id"], "rule": d["rule"],
           "video": d.get("video"), "evidence": d["evidence"], "understood": tl.understood(d), "started_at": iso()}
    sig_id = await emit(uid, ch, p, d["direction"], close_at, sess, ser, d, None, (data[p][-1]["c"], src))
    sess = {**sess, "entries": sess.get("entries", 0) + 1}
    await set_state(uid, session=sess, series={**ser, "last_signal_id": sig_id, "leg_t": int(close_at)},
                    last_eval={"at": iso(), "pairs": list(data), "fired": d["rule_id"]})


def bypass_focus(s: dict) -> bool:
    return bool((s.get("trade_bypass") or {}).get("focus"))


async def tick_all(close_at: float) -> None:
    async for d in db.settings.find({"twin_alex.enabled": True}, {"_id": 1}):
        _spawn(_minute_safe(d["_id"], close_at))


async def _minute_safe(uid: str, close_at: float) -> None:
    try:
        await minute(uid, close_at)
    except Exception as e:  # noqa: BLE001 — one bad minute must not stop the twin
        log.exception("twin minute %s", uid)
        try:
            await set_state(uid, health={"ok": False, "note": f"ошибка двойника: {type(e).__name__}: {e}"[:300], "at": iso()})
        except Exception:
            pass


async def loop() -> None:
    import cluster
    while True:
        nxt = (int(time.time()) // 60 + 1) * 60
        if nxt - time.time() < PREFETCH_S:
            nxt += 60
        await asyncio.sleep(max(0.0, nxt - PREFETCH_S - time.time()))
        if cluster.state.get("leader"):
            try:
                await tick_all(nxt)
            except Exception:
                log.exception("twin loop")
        await asyncio.sleep(max(0.0, nxt - time.time() + 0.1))


async def start_loop() -> None:
    if _loop["task"] is None or _loop["task"].done():
        _loop["task"] = asyncio.ensure_future(loop())


# ── report: twin session + «Двойник vs трейдер» ──────────────────────────────────────────────────────────────────

def _pair_key(a) -> str:
    return re.sub(r"[^A-Z]", "", str(a or "").upper().replace("_OTC", "").replace(" OTC", ""))


async def twin_legs(uid: str, q: dict) -> list:
    sigs = await db.signals.find({"user_id": uid, "channel_id": TWIN_ID, "twin_feed": {"$exists": False}, **q}, {"_id": 0}).sort("received_at", 1).to_list(2000)
    trades = await db.trades.find({"user_id": uid, "signal_id": {"$in": [x["id"] for x in sigs]}, "shadow": {"$ne": True}}, {"_id": 0}).to_list(10000)
    by = {}
    for t in trades:
        by.setdefault(t["signal_id"], []).append(t)
    out = []
    for x in sigs:
        p = x.get("parsed") or {}
        tw = x.get("twin") or {}
        ts = p.get("close_at") or datetime.fromisoformat(x["received_at"]).timestamp()
        out.append({"id": x["id"], "ts": ts, "pair": p.get("po_asset"), "direction": p.get("direction"), "depth": tw.get("depth", 0),
                    "rule_id": tw.get("rule_id"), "rule": tw.get("rule"), "understood": tw.get("understood"), "status": x.get("status"),
                    "note": x.get("note"), "trades": by.get(x["id"], []), "series_id": tw.get("series_id")})
    return out


async def trader_legs(uid: str, t0: float, t1: float, s: dict) -> list:
    """The real trader's (Goodtrade) entries whose minute falls inside [t0, t1]."""
    tz = ZoneInfo(s.get("signal_tz") or "Europe/Moscow")
    sigs = await db.signals.find({"user_id": uid, "trader_entry": {"$exists": True}, "channel_id": {"$ne": TWIN_ID},
                                  "received_at": {"$gte": iso(datetime.fromtimestamp(t0 - 600, timezone.utc)), "$lte": iso(datetime.fromtimestamp(t1 + 600, timezone.utc))}},
                                 {"_id": 0, "trader_entry": 1, "received_at": 1}).to_list(2000)
    out = {}
    for x in sigs:
        te = x["trader_entry"]
        if not te.get("minute"):
            continue
        rec = datetime.fromisoformat(x["received_at"]).astimezone(tz)
        hh, mm = map(int, te["minute"].split(":"))
        m = rec.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if (m - rec).total_seconds() > 12 * 3600:
            m -= timedelta(days=1)
        ts = m.timestamp()
        if t0 - 60 <= ts <= t1 + 60:
            out.setdefault(int(ts), {"ts": ts, "pair": te.get("asset"), "direction": te.get("direction")})
    return [out[k] for k in sorted(out)]


def compare(twin: list, trader: list) -> dict:
    """«Двойник vs трейдер»: legs in the same minute, then same pair, then same pair + direction."""
    tm = {int(x["ts"]) // 60: x for x in twin}
    rm = {int(x["ts"]) // 60: x for x in trader}
    both = sorted(set(tm) & set(rm))
    same_pair = [m for m in both if _pair_key(tm[m]["pair"]) == _pair_key(rm[m]["pair"])]
    same_dir = [m for m in same_pair if tm[m]["direction"] == rm[m]["direction"]]
    return {"twin_legs": len(twin), "trader_legs": len(trader), "same_minute": len(both), "same_pair": len(same_pair),
            "same_direction": len(same_dir),
            "agreement_pct": round(len(same_dir) / len(trader) * 100, 1) if trader else None}


def _pl(legs: list, strategy: str) -> float:
    return round(sum(float(t.get("profit") or 0) for x in legs for t in x["trades"] if t.get("kind") == "virtual" and t.get("strategy") == strategy and t.get("status") == "closed"), 2)


async def session_report(uid: str, session_id: str) -> list:
    import engine
    from sessrep import _chunks
    s = await get_settings(uid)
    legs = await twin_legs(uid, {"twin.session_id": session_id})
    if not legs:
        return []
    tz = ZoneInfo(s.get("signal_tz") or "Europe/Moscow")
    ser = await db.twin_series.find({"user_id": uid, "session_id": session_id}, {"_id": 0}).to_list(500)
    won = sum(1 for x in ser if x["result"] == "win")
    lost = sum(1 for x in ser if x["result"] == "loss")
    first = sum(1 for x in ser if x["result"] == "win" and not x.get("depth"))
    aborted = sum(1 for x in ser if x["result"] == "aborted")
    t0, t1 = legs[0]["ts"], legs[-1]["ts"] + 60
    a, b = datetime.fromtimestamp(t0, tz), datetime.fromtimestamp(t1, tz)
    rules = {}
    for x in legs:
        if not x["depth"]:
            rules[x["rule_id"]] = rules.get(x["rule_id"], 0) + 1
    lines = []
    for n, x in enumerate(legs, 1):
        v = next((t for t in x["trades"] if t.get("kind") == "virtual" and t.get("strategy") == "fixed"), None) or (x["trades"][0] if x["trades"] else None)
        res = RES_RU.get((v or {}).get("result"), (v or {}).get("status") or x.get("status") or "нет сделки")
        kind = f"перекрытие {x['depth']}" if x["depth"] else "вход"
        ln = f"#{n} {datetime.fromtimestamp(x['ts'], tz):%H:%M} {x['pair']} {'⬆ покупка' if x['direction'] == 'call' else '⬇ продажа'} · {kind} → {res}"
        if v and v.get("payout") is not None:
            ln += f" · выплата {v['payout']:g}% ({v.get('payout_source') or 'источник неизвестен'})"
        if v and v.get("open_price") is not None and v.get("close_price") is not None:
            ln += f" ({tl._pf(v['open_price'])} → {tl._pf(v['close_price'])})"
        if not x["depth"] and x.get("understood"):
            ln += f"\n  Что я понял: {x['understood']}"
        lines.append(ln)
    head = f"🤖 Двойник ALEXGOODTRADE · сессия {a:%d.%m %H:%M}–{b:%H:%M}"
    summ = [f"🤖 Итог двойника {a:%d.%m %H:%M}–{b:%H:%M}", f"Фильтр выплаты PO ≥{cfg(s)['min_payout']:g}% (проверка перед каждым входом).", "Только виртуально: ставки Pocket Option по двойнику не выставлялись." if not cfg(s)["po_demo"] else
            "Режим PO DEMO включён: ставки только на DEMO (REAL запрещён).",
            f"Входов {len(legs)} · серий {len(ser)}: ✅ {won} (с первого раза {first}) / ❌ {lost}" + (f" / прервано {aborted}" if aborted else ""),
            "Сработавшие правила: " + (", ".join(f"{k} ×{v}" for k, v in rules.items()) or "—")]
    strat = s.get("strategy") or "fixed"
    pl = [f"{engine.STRAT_RU.get(st, st)} {_pl(legs, st):+.2f}" for st in ("fixed", "percent", "martingale", "fixed_martingale", "percent_martingale")]
    summ.append(f"Виртуальный P/L двойника по стратегиям: {', '.join(pl)} (стратегия бота: {engine.STRAT_RU.get(strat, strat)})")
    others = await db.trades.aggregate([{"$match": {"user_id": uid, "kind": "virtual", "shadow": {"$ne": True}, "status": "closed", "strategy": strat,
                                                    "channel_id": {"$ne": TWIN_ID}, "opened_at": {"$gte": iso(datetime.fromtimestamp(t0 - 60, timezone.utc)), "$lte": iso(datetime.fromtimestamp(t1 + 60, timezone.utc))}}},
                                        {"$group": {"_id": "$channel", "p": {"$sum": "$profit"}, "n": {"$sum": 1}}}]).to_list(20)
    if others:
        summ.append("Другие источники за это время (виртуально, та же стратегия): " + ", ".join(f"{o['_id']} {o['p']:+.2f} ({o['n']})" for o in others))
    try:
        from sessrep import series_section
        summ += await series_section(uid, [x["id"] for x in legs], [session_id])
    except Exception as e:  # noqa: BLE001
        log.warning("twin series section: %s", type(e).__name__)
    tr = await trader_legs(uid, t0, t1, s)
    if tr:
        cmp_ = compare(legs, tr)
        summ.append(f"Двойник vs трейдер: входов трейдера {cmp_['trader_legs']}, у двойника {cmp_['twin_legs']}; та же минута {cmp_['same_minute']}, "
                    f"та же пара {cmp_['same_pair']}, пара+направление {cmp_['same_direction']} ({cmp_['agreement_pct']}% входов трейдера)")
    else:
        summ.append("Двойник vs трейдер: трейдер в это время не торговал — сравнивать не с чем.")
    return _chunks(head, lines) + ["\n".join(summ)]


async def report_later(uid: str, session_id: str, delay: float = REPORT_DELAY_S) -> None:
    import engine
    await asyncio.sleep(delay)
    key = {"user_id": uid, "log_id": session_id, "kind": "twin"}
    if await db.session_reports.find_one(key):
        return
    await db.session_reports.insert_one({**key, "sent_at": iso()})
    try:
        if (await get_settings(uid)).get("session_report") is not False:
            for part in await session_report(uid, session_id):
                await engine.send_tg(uid, part, translate=False)
    except Exception as e:  # noqa: BLE001
        log.warning("twin report %s: %s", session_id, e)
    try:
        import session_chart
        session_chart.spawn_after(uid, session_id, "twin")
    except Exception as e:  # noqa: BLE001 — the chart report never touches the twin session
        log.warning("twin session chart %s: %s", session_id, type(e).__name__)


# ── backtest data ────────────────────────────────────────────────────────────────────────────────────────────────

async def availability(uid: str, pairs: list) -> list:
    out = []
    for p in pairs:
        row = {"pair": p}
        for coll, key in ((db.twin_candles, "ohlc"), (db.po_candles, "open_close")):
            agg = await coll.aggregate([{"$match": {"asset": p}}, {"$group": {"_id": None, "n": {"$sum": 1}, "a": {"$min": "$ts"}, "b": {"$max": "$ts"}}}]).to_list(1)
            if agg and agg[0]["n"]:
                row[key] = {"candles": agg[0]["n"], "from": iso(datetime.fromtimestamp(agg[0]["a"], timezone.utc)),
                            "to": iso(datetime.fromtimestamp(agg[0]["b"], timezone.utc)), "days": round((agg[0]["b"] - agg[0]["a"]) / 86400, 2)}
            else:
                row[key] = {"candles": 0}
        out.append(row)
    return out


async def stored_candles(pair: str) -> list:
    ohlc = {d["ts"]: d async for d in db.twin_candles.find({"asset": pair}, {"_id": 0})}
    oc = {d["ts"]: d async for d in db.po_candles.find({"asset": pair}, {"_id": 0})}
    rows = [{"t": t, **{k: d.get(k) for k in ("o", "h", "l", "c")}} for t, d in {**oc, **ohlc}.items()]
    return tl.norm(rows)


async def po_history(po, pair: str, pages: int) -> list:
    """Closed OHLC M1 candles from Pocket Option, newest page first then older pages (as ownsig history does)."""
    rows = await asyncio.wait_for(po.client.candles(pair, 60, 300), 40)
    cs = tl.norm([{"t": _ts(r.get("time", r.get("timestamp"))), "o": r.get("open"), "h": r.get("high"), "l": r.get("low"), "c": r.get("close")}
                  for r in rows or [] if r.get("time", r.get("timestamp")) is not None])
    for _ in range(max(0, pages - 1)):
        if not cs:
            break
        try:
            older = await asyncio.wait_for(po.client.candles(pair, 60, 60 * 300, end_time=cs[0]["t"]), 40)
        except Exception as e:  # noqa: BLE001
            log.info("twin history page %s: %s", pair, e)
            break
        old = tl.norm([{"t": _ts(r.get("time", r.get("timestamp"))), "o": r.get("open"), "h": r.get("high"), "l": r.get("low"), "c": r.get("close")}
                       for r in older or [] if r.get("time", r.get("timestamp")) is not None])
        old = [x for x in old if x["t"] < cs[0]["t"]]
        if not old:
            break
        cs = old + cs
    return cs


async def run_backtest(uid: str, pairs: list, source: str, pages: int) -> dict:
    s = await get_settings(uid)
    rules = await load_rules(uid)
    sset = series_settings(s, rules)
    threshold = cfg(s)["min_payout"]
    checks = dict(zip(pairs, await asyncio.gather(*(pair_payout(uid, p) for p in pairs))))
    eligible = [p for p in pairs if not payout_reason(checks[p], threshold)]
    by_pair, info = {}, []
    po, src = quote_po(uid) if source == "po" else (None, None)
    if source == "po" and po is None:
        return {"error": health_note(uid)}
    for p in pairs:
        if p not in eligible:
            info.append({"pair": p, "payout": checks[p]["payout"], "payout_source": checks[p]["source"],
                         "error": payout_reason(checks[p], threshold)})
            continue
        if source == "po":
            try:
                cs = await po_history(po, p, pages)
            except Exception as e:  # noqa: BLE001
                info.append({"pair": p, "error": f"{type(e).__name__}: {e}"[:200]})
                continue
            for c in cs:
                await db.twin_candles.update_one({"asset": p, "ts": c["t"]}, {"$set": {"o": c["o"], "h": c["h"], "l": c["l"], "c": c["c"], "src": src}}, upsert=True)
        else:
            cs = await stored_candles(p)
        wick = tl.has_wicks(cs)
        info.append({"pair": p, "payout": checks[p]["payout"], "payout_source": checks[p]["source"], "candles": len(cs), "with_wicks": wick, "from": iso(datetime.fromtimestamp(cs[0]["t"], timezone.utc)) if cs else None,
                     "to": iso(datetime.fromtimestamp(cs[-1]["t"], timezone.utc)) if cs else None,
                     "hours": round((cs[-1]["t"] - cs[0]["t"]) / 3600, 1) if cs else 0})
        if cs:
            by_pair[p] = cs
    # Historical PO candles have no historical payout; use the minimum CURRENT eligible payout conservatively.
    modeled = min((checks[p]["payout"] for p in by_pair), default=None)
    if modeled is None:
        return {"error": f"нет пар с выплатой >= {threshold:g}%", "pairs": info, "min_payout": threshold,
                "note": "Исторические выплаты не сохранены; без текущей выплаты бэктест не рассчитывается."}
    res = await asyncio.to_thread(tl.backtest, by_pair, rules, modeled / 100, sset["multiplier"], sset["max_overlaps"])
    # v2: sessions «каждую минуту» vs «только по сигналу» on the same candles (twin_learn)
    res["sessions"] = await asyncio.to_thread(twin_learn.backtest_modes, by_pair, rules, modeled / 100, sset["multiplier"], sset["max_overlaps"])
    res.update(pairs=info, source=source, series_settings=sset, at=iso(), payout=modeled / 100, min_payout=threshold,
               note="Исторические выплаты не сохранены: фильтр применён к текущей выплате PO; модель использует минимальную из допущенных пар. " +
               ("Свечи без теней (только open/close) не проверяют правила по теням." if any(not x.get("with_wicks") for x in info if x.get("candles")) else ""))
    return res


# ── API ──────────────────────────────────────────────────────────────────────────────────────────────────────────

async def status(uid: str) -> dict:
    from hub import po_for
    import mirror_virtual
    s = await get_settings(uid)
    c = cfg(s)
    rules = await load_rules(uid)
    st = await get_state(uid)
    po = po_for(uid)
    label = mirror_virtual.account_label(mirror_virtual.account_key(po))
    qpo, src = quote_po(uid)
    return {"id": TWIN_ID, "title": TITLE, "enabled": c["enabled"], "po_demo": c["po_demo"],
            "po_demo_confirmed": bool(c["po_demo"] and c["po_demo_ok"] and c["po_demo_ok"] == mirror_virtual.account_key(po)),
            "account": label, "connected": bool(po and po.connected), "quotes_live": qpo is not None, "quote_source": src,
            "health": st.get("health") or ({"ok": qpo is not None, "note": "котировки PO доступны" if qpo else health_note(uid)}),
            "session": st.get("session"), "series": st.get("series"), "last_eval": st.get("last_eval"),
            "pairs": c["pairs"], "pair_payouts": dict(zip(c["pairs"], await asyncio.gather(*(pair_payout(uid, p) for p in c["pairs"])))) if qpo else
            {p: {"payout": None, "source": None, "reason": "нет данных по выплате"} for p in c["pairs"]},
            "min_payout": c["min_payout"], "max_payout_skips": c["max_payout_skips"],
            "pairs_auto": False, "series_settings": series_settings(s, rules),
            "minute": {**twin_minute.settings(s, rules), "rules": twin_learn.mcfg(rules)}, "learned": rules.get("learned") or [],
            "strategy": s.get("strategy"), "session_rules": rules["session"],
            "limits": {"max_daily_loss": s.get("max_daily_loss"), "max_loss_streak": s.get("max_loss_streak"), "max_trades_per_day": s.get("max_trades_per_day")},
            "day": await day_stats(uid, s), "virtual_only": not (c["po_demo"] and label == "DEMO")}


class TwinIn(BaseModel):
    enabled: Optional[bool] = None
    po_demo: Optional[bool] = None
    confirm_demo: bool = False
    account: Optional[str] = None
    pairs: Optional[list[str]] = Field(None, max_length=12)
    every_minute: Optional[bool] = None
    force_entry: Optional[bool] = None
    publish_feed: Optional[bool] = None
    schedule: Optional[list[str]] = Field(None, max_length=48)
    session_pair: Optional[str] = Field(None, max_length=20)
    min_payout: Optional[float] = Field(None, ge=50, le=100)
    max_payout_skips: Optional[int] = Field(None, ge=1, le=30)


async def set_twin(uid: str, body: TwinIn) -> dict:
    from hub import po_for
    import mirror_virtual
    s = await get_settings(uid)
    cur = dict(s.get("twin_alex") or {})
    for k in ("min_payout", "max_payout_skips"):
        if getattr(body, k) is not None:
            cur[k] = getattr(body, k)
    if body.pairs is not None:
        pairs = []
        for p in body.pairs:
            a = re.sub(r"[^A-Za-z]", "", str(p).replace("_otc", "").replace(" OTC", "")).upper()
            if len(a) >= 6:
                pairs.append(a + "_otc")
        cur["pairs"] = list(dict.fromkeys(pairs))
    for k in ("every_minute", "force_entry", "publish_feed"):
        if getattr(body, k) is not None:
            cur[k] = bool(getattr(body, k))
    if body.schedule is not None:
        bad = [x for x in body.schedule if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", x)]
        if bad:
            raise HTTPException(422, "Расписание: время в формате ЧЧ:ММ (МСК), например 09:00")
        cur["schedule"] = sorted(dict.fromkeys(body.schedule))
    if body.session_pair is not None:
        sp = re.sub(r"[^A-Za-z]", "", body.session_pair.replace("_otc", "")).upper()
        cur["session_pair"] = (sp + "_otc") if len(sp) >= 6 else None
    if body.po_demo is not None:
        if body.po_demo:
            po = po_for(uid)
            key = mirror_virtual.account_key(po)
            label = mirror_virtual.account_label(key)
            if label != "DEMO" or getattr(po, "is_demo", None) is not True:
                raise HTTPException(409, "Ставки двойника возможны только на PO DEMO: сейчас " + (f"активен {label}" if label else "Pocket Option не подключён") + " — включение запрещено")
            if not body.confirm_demo or (body.account or "").upper() != "DEMO":
                raise HTTPException(409, "Подтвердите в приложении, что двойник будет ставить на счёт PO DEMO")
            cur.update(po_demo=True, po_demo_ok=key)
        else:
            cur.update(po_demo=False, po_demo_ok=None)
    if body.enabled is not None:
        cur["enabled"] = bool(body.enabled)
        if not body.enabled:
            cur.update(po_demo=False, po_demo_ok=None)  # switching the twin off also drops the PO DEMO permission
    await update_settings(uid, {"twin_alex": cur})
    await ensure_channel(uid)
    if body.enabled is not None:
        st = await get_state(uid)
        sess = st.get("session") or {}
        if body.enabled and not sess.get("active"):
            await set_state(uid, session=None, series=None)
        if not body.enabled and sess.get("active"):
            await end_session(uid, sess, "двойник выключен переключателем", time.time())
            await set_state(uid, series=None)
        from elog import event
        await event(uid, "twin", "info", f"Двойник ALEXGOODTRADE {'включён' if body.enabled else 'выключен'}",
                    "только виртуально" if not cur.get("po_demo") else "ставки только на PO DEMO")
    return await status(uid)


@router.get("")
async def get_twin(u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    await ensure_channel(uid)
    return await status(uid)


@router.put("")
async def put_twin(body: TwinIn, u: dict = Depends(get_current_user)):
    return await set_twin(u["user_id"], body)


@router.get("/rules")
async def get_rules(u: dict = Depends(get_current_user)):
    return {"rules": await load_rules(u["user_id"]), "defaults": tl.DEFAULT_RULES, "kinds": list(tl.KINDS)}


class RulesIn(BaseModel):
    rules: dict


@router.put("/rules")
async def put_rules(body: RulesIn, u: dict = Depends(get_current_user)):
    merged = tl.merged_rules(body.rules)
    errs = tl.validate_rules(merged)
    if errs:
        raise HTTPException(400, "; ".join(errs[:8]))
    await db.twin_rules.update_one({"_id": u["user_id"]}, {"$set": {"rules": merged, "updated_at": iso()}}, upsert=True)
    return {"rules": merged}


@router.post("/rules/reset")
async def reset_rules(u: dict = Depends(get_current_user)):
    await db.twin_rules.delete_one({"_id": u["user_id"]})
    return {"rules": tl.merged_rules(None)}


@router.get("/signals")
async def get_signals(limit: int = Query(20, ge=1, le=100), u: dict = Depends(get_current_user)):
    legs = await twin_legs(u["user_id"], {})
    out = []
    for x in legs[-limit:][::-1]:
        v = next((t for t in x["trades"] if t.get("kind") == "virtual" and t.get("strategy") == "fixed"), None)
        out.append({k: x[k] for k in ("id", "ts", "pair", "direction", "depth", "rule_id", "rule", "understood", "status", "note")} |
                   {"result": (v or {}).get("result"), "profit": (v or {}).get("profit"), "open_price": (v or {}).get("open_price"),
                    "close_price": (v or {}).get("close_price")})
    return out


@router.get("/compare")
async def get_compare(hours: int = Query(24, ge=1, le=24 * 14), u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    s = await get_settings(uid)
    t1 = time.time()
    t0 = t1 - hours * 3600
    legs = await twin_legs(uid, {"received_at": {"$gte": iso(datetime.fromtimestamp(t0, timezone.utc))}})
    tr = await trader_legs(uid, t0, t1, s)
    return {"hours": hours, **compare(legs, tr)}


@router.get("/report")
async def get_report(u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    st = await get_state(uid)
    sid = (st.get("session") or {}).get("id")
    return {"session": st.get("session"), "parts": await session_report(uid, sid) if sid else []}


@router.get("/history")
async def get_history(u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    s = await get_settings(uid)
    pairs = cfg(s)["pairs"]
    return {"pairs": await availability(uid, pairs)}


@router.get("/backtest")
async def get_backtest(source: str = Query("stored", pattern="^(stored|po)$"), pairs: str = Query(""), pages: int = Query(3, ge=1, le=10),
                       u: dict = Depends(get_current_user)):
    """Backtest of the current rules (reads candles only, never trades). source=po pulls OHLC history from Pocket Option in the
    background: the first call starts the job, later calls return its result."""
    uid = u["user_id"]
    s = await get_settings(uid)
    plist = [p.strip() for p in pairs.split(",") if p.strip()] or cfg(s)["pairs"]
    if source == "stored":
        return await run_backtest(uid, plist, "stored", pages)
    key = (uid, ",".join(plist), pages, cfg(s)["min_payout"])
    job = _bt_jobs.get(key)
    if job and job.done():
        try:
            return {"running": False, **job.result()}
        except Exception as e:  # noqa: BLE001
            _bt_jobs.pop(key, None)
            return {"running": False, "error": f"{type(e).__name__}: {e}"[:300]}
    if not job:
        _bt_jobs[key] = _spawn(run_backtest(uid, plist, "po", pages))
    return {"running": True, "pairs": plist, "pages": pages, "min_payout": cfg(s)["min_payout"]}


import twin_minute  # noqa: E402 — v2 routes (session buttons, feed) on the same router

router.routes.extend(twin_minute.router.routes)
