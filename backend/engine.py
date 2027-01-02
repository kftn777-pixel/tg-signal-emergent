import re
import asyncio
import time
import uuid
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pymongo import ReturnDocument
from prices import CRYPTO
from db import db, get_settings, update_settings, now, iso, STRATEGIES, DEFAULT_SETTINGS
from signal_parser import parse_signal, quick_parse, STRUCTURED_SIGNAL_RX, PAIR_RX, OTC_RX, DIR_WORD, ENTRY_RX, SKIP_RX, expiry_from_text
from session_parser import parse_session, parse_report, parse_shot_caption, CAP_PAIR
from hub import po_for, tg_for
from auth import access_info
import mg_rule
import plan_branch
import prices
import result_guard
import volatility

log = logging.getLogger("engine")
REAL_SHADOW_STRATEGY = "real_shadow"

BYPASS_KEYS = ("focus", "channel_pause", "schedule", "loss_streak", "daily_limits", "volatility", "red_zone", "snapshot")


def bypass(s: dict, key: str) -> bool:
    return bool((s.get("trade_bypass") or {}).get(key))


def all_bypasses(s: dict) -> bool:
    return all(bypass(s, key) for key in BYPASS_KEYS)


def calc_amount(strategy: str, s: dict, balance: float, mg_step: int) -> float:
    if strategy in ("fixed", "fixed_martingale"):
        base = s["fixed_amount"]
    elif strategy in ("percent", "percent_martingale"):
        base = balance * s["percent"] / 100
    else:
        base = balance * s["mg_base_pct"] / 100 if s.get("mg_base_pct") else s["mg_base"]
    a = base * (s["mg_multiplier"] ** mg_step) if strategy.endswith("_martingale") or strategy == "martingale" else base
    return round(min(max(1.0, a), balance), 2)


def next_mg_step(step: int, result: str, max_steps: int, draw_policy=None) -> int:
    """Martingale step after a settled row: LOSS → +1, WIN → 0, DRAW by draw_policy (mg_rule — the one rule for every chain)."""
    return mg_rule.next_step(step, result, max_steps, draw_policy)


def entry_is_pending(entry_time: str | None, tz: str) -> bool:
    if not entry_time:
        return False
    try:
        hh, mm = [int(x) for x in str(entry_time).split(":")[:2]]
    except ValueError:
        return False
    local_now = datetime.now(ZoneInfo(tz))
    target = local_now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return (target - local_now).total_seconds() > 0


def candle_color(open_p: float, close_p: float) -> str:
    return "green" if close_p > open_p else "red" if close_p < open_p else "doji"


def entry_won(direction: str, color: str) -> bool:
    """Result of an entry read from its candle colour: a BUY (call) wins on green, a SELL (put) wins on red; a doji is not a win."""
    return (color == "green" and direction == "call") or (color == "red" and direction == "put")


def draw_refunds(s: dict) -> bool:
    """A tie (entry price = close price) on Pocket Option returns the stake: with draw_policy «refund_same_step» (default) the series
    does not advance — no overlap is opened by a draw, the next entry repeats the drawn leg (same direction, same stake step);
    «count_as_loss» keeps the older rule (a doji is «не зашла» → the plan's loss branch, overlap). See docs/DRAW_POLICY.md."""
    return (s.get("draw_policy") or DEFAULT_SETTINGS.get("draw_policy") or "refund_same_step") != "count_as_loss"


def series_cap(s: dict) -> int:
    """Overlaps in a row allowed in ONE Goodtrade/twin series (the trader's rule: up to 3, setting plan_series_max_overlaps).
    A series = the first entry + up to N overlaps, each only after a loss; a win ends it; after the N-th overlap also lost the series
    is fully lost and the next new trade goes at the base stake. Independent of «Макс. N серий подряд» (max_overlaps), which for these
    series counts fully lost SERIES in a row before the stop (series_streak.py)."""
    v = s.get("plan_series_max_overlaps")
    return int(DEFAULT_SETTINGS["plan_series_max_overlaps"] if v is None else v)


def series_multiplier(s: dict, ch) -> float:
    """Overlap multiplier of a channel's series: the channel's own martingale (×mg_mult) when switched on, else its preset/the bot's."""
    if ch and ch.get("mg_own") and ch.get("mg_mult"):
        return float(ch["mg_mult"])
    return float(effective(s, ch).get("mg_multiplier") or 2.0)


def po_family(source) -> bool:
    """A Pocket Option quote (DEMO/REAL ticks, deal price or PO candles), as opposed to Yahoo/Coinbase market data."""
    src = str(source or "").lower()
    return any(k in src for k in ("pocket", "свечи po", "свечей po", "first_entry_history"))


def is_otc(asset) -> bool:
    return str(asset or "").lower().endswith("_otc")


def non_po_ok(s: dict, po_asset) -> bool:
    """Yahoo/other market quotes may price or decide only non-OTC pairs, unless allow_non_po_quotes_for_otc is switched on."""
    return not is_otc(po_asset) or bool(s.get("allow_non_po_quotes_for_otc"))


NO_PO_OTC = "нет котировок Pocket Option для OTC: обновите SSID"


async def no_po_quote_alert(uid: str, po_asset: str, where: str) -> None:
    """One Telegram alert per 6 h (watch.diag_alert throttle) when an OTC leg is skipped for lack of a PO quote."""
    try:
        import watch
        await watch.diag_alert(uid, {"key": "otc_po_quote", "title": "Котировки Pocket Option для OTC",
                                     "detail": f"{NO_PO_OTC} ({po_asset}, {where})",
                                     "hint": "обновите SSID DEMO/REAL на панели Pocket Option (или помощником SSID)"},
                               "Вход пропущен: Yahoo для OTC-пар не используется (настройка allow_non_po_quotes_for_otc выключена).")
    except Exception as e:  # noqa: BLE001 — the alert must never break a trade path
        log.info("no PO quote alert: %s", type(e).__name__)


# Result of a series leg as the next-branch decision read it (0.9 s before the close): the leg is settled with the same price,
# so a recorded WIN can never be followed by an overlap and a recorded LOSS never by a base-stake trade.
LEG_DECISIONS: dict = {}
LEG_DECISION_WAIT_S = 1.5


def register_decision(leg_sig_id, price, source, open_p, direction, won: bool, color: str, by: str) -> dict:
    d = {"decision_price": price, "decision_source": source, "decision_open": open_p, "decision_direction": direction,
         "decision_result": "win" if won else ("doji" if color == "doji" else "loss"), "decision_won": bool(won), "decision_by": by,
         "decision_at": iso()}
    if leg_sig_id:
        LEG_DECISIONS[leg_sig_id] = d
        try:
            asyncio.get_running_loop().call_later(600, LEG_DECISIONS.pop, leg_sig_id, None)
        except RuntimeError:
            pass
    return d


async def leg_decision(sig_id) -> dict | None:
    """The decided result of this series leg, waiting briefly: the decision falls 0.3 s before the virtual expiry."""
    for _ in range(int(LEG_DECISION_WAIT_S / 0.25)):
        d = LEG_DECISIONS.get(sig_id)
        if d:
            return d
        await asyncio.sleep(0.25)
    return LEG_DECISIONS.get(sig_id)


def decided_settlement(dec: dict | None, open_p, src):
    """(open, close, result) of a series leg from its decision, when both prices are PO quotes; None otherwise."""
    if not dec or dec.get("decision_price") is None or not po_family(dec.get("decision_source")) or not po_family(src):
        return None
    op = dec.get("decision_open") if dec.get("decision_open") is not None else open_p
    res = "win" if dec["decision_won"] else ("draw" if dec["decision_result"] == "doji" else "loss")
    return op, dec["decision_price"], res


def series_fields(p: dict, sig_id=None) -> dict:
    """Audit fields of a Goodtrade/twin series leg on its trade rows (series_id = the signal of the series' first entry)."""
    if not p.get("session"):
        return {}
    ov = p.get("overlap") or {}
    sid = p.get("series_id") or (ov.get("prev_signal_id") if ov else sig_id)
    return {"series_id": sid, "series_leg": int(ov.get("depth") or 0),
            "stake_step": int(ov.get("depth") or 0), **({"series_multiplier": ov.get("multiplier")} if ov else {})}


def series_end(p: dict, s: dict) -> bool:
    """This trade is the last overlap a plan series allows: if it does not win, the series is over."""
    return bool(p.get("session")) and int((p.get("overlap") or {}).get("depth") or 0) >= series_cap(s)


def outcome(direction: str, open_p: float, close_p: float) -> str:
    """CALL wins above the open, PUT below; equal prices = draw (stake returned). One rule for every virtual row: result_guard."""
    return result_guard.outcome(direction, open_p, close_p)


async def set_signal(sig_id: str, **fields) -> None:
    await db.signals.update_one({"id": sig_id}, {"$set": fields})


async def wait_entry(entry_time, tz: str):
    """Returns None when ready, or a skip reason."""
    if not entry_time:
        return None
    try:
        hh, mm = [int(x) for x in str(entry_time).split(":")[:2]]
    except ValueError:
        return None
    local_now = datetime.now(ZoneInfo(tz))
    target = local_now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    delta = (target - local_now).total_seconds()
    if delta < -60:
        target += timedelta(days=1)
        delta = (target - local_now).total_seconds()
    if delta > 3600:
        return f"время входа {entry_time} слишком далеко или уже прошло"
    if delta > 0:
        await asyncio.sleep(delta)
    return None


def effective(s: dict, ch) -> dict:
    if ch and ch.get("preset_enabled") and ch.get("preset"):
        return {**s, **ch["preset"]}
    return s


def manual(s: dict, ch) -> bool:
    return ((ch or {}).get("priority") or s.get("priority") or "signal") == "manual"


def channel_meta(s: dict, chat_id):
    for c in s["tg_channels"] + s.get("yt_channels", []) + s.get("own_channels", []):
        if c["id"] == chat_id:
            return c
    return None


async def sequential_wait(uid: str, ch) -> float:
    """«Последовательный приём»: пока не закрылась последняя сделка (глобально или по каналу),
    сигнал не исполняется — ждёт конца экспирации предыдущей. Returns seconds to hold (0 = сразу)."""
    s = await get_settings(uid)
    if not (bool(s.get("sequential")) or bool((ch or {}).get("sequential"))):
        return 0.0
    q = {"user_id": uid, "status": "open"}
    if ch:
        q["channel_id"] = ch["id"]
    last = await db.trades.find_one(q, {"_id": 0, "opened_at": 1, "expiry": 1}, sort=[("opened_at", -1)])
    if not last:
        return 0.0
    try:
        end_at = datetime.fromisoformat(last["opened_at"]) + timedelta(seconds=int(last.get("expiry") or 60))
    except (ValueError, TypeError):
        return 0.0
    return max(0.0, (end_at - now()).total_seconds())


MAX_DELAY = 20
MAX_DELAY_VOICE = 45
# Vision read of an image can legitimately take 30–90 s; that processing time must
# not count toward the lateness guard (only Telegram's own posting delay does).
MAX_DELAY_IMAGE = 180
FX = {"EUR", "USD", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD", "CNH", "SGD", "HKD", "NOK", "SEK", "TRY", "ZAR", "MXN", "PLN",
      "RUB", "INR", "BRL", "AED", "SAR", "QAR", "KES", "EGP", "MAD", "NGN", "UAH", "THB", "IDR", "MYR", "PHP", "VND", "LBP",
      "JOD", "OMR", "BHD", "TND", "DZD", "CLP", "COP", "ARS", "HUF", "CZK", "DKK", "BDT", "PKR", "YER", "XAU", "XAG"}
COMMOD = {"XAUUSD", "XAGUSD", "UKBRENT", "USCRUDE", "XNGUSD", "XPTUSD", "XPDUSD"}


ALIASES = {"GOLD": "XAUUSD", "XAU": "XAUUSD", "ЗОЛОТО": "XAUUSD", "SILVER": "XAGUSD", "XAG": "XAGUSD", "СЕРЕБРО": "XAGUSD",
           "OIL": "USCRUDE", "WTI": "USCRUDE", "CRUDE": "USCRUDE", "НЕФТЬ": "USCRUDE", "BRENT": "UKBRENT", "GAS": "XNGUSD",
           "BITCOIN": "BTCUSD", "BTC": "BTCUSD", "БИТКОИН": "BTCUSD", "ETH": "ETHUSD", "ETHEREUM": "ETHUSD", "LTC": "LTCUSD",
           "SOL": "SOLUSD", "XRP": "XRPUSD", "DOGE": "DOGEUSD", "BNB": "BNBUSD", "ADA": "ADAUSD"}


def alias_asset(a):
    base = re.sub(r"[_\s]*(OTC|ОТС)$", "", str(a).upper().replace("/", "").replace("-", "").strip())
    return ALIASES.get(base.lstrip("#"), base if base.lstrip("#").isalnum() else a)


def known_asset(a) -> bool:
    a = str(a or "").upper().replace("/", "").replace("_OTC", "").replace(" OTC", "").lstrip("#")
    return (len(a) == 6 and a[:3] in FX and a[3:] in FX) or a in COMMOD or any(a == c + q for c in CRYPTO for q in ("USD", "USDT", ""))


PARTIAL_TTL = 15 * 60
_PARTIAL: dict = {}


def _partial_key(uid: str, chat_id, ch) -> tuple:
    return uid, str((ch or {}).get("merge_with") or chat_id)


def _partial_fields(text: str) -> dict:
    if SKIP_RX.search(text or ""):
        return {}
    fields = {}
    m = PAIR_RX.search(text or "")
    if m:
        fields["asset"] = alias_asset(m.group(1) + m.group(2))
        fields["otc"] = bool(OTC_RX.search(text))
    d = DIR_WORD.search(text or "")
    if d:
        word = d.group(1).lower()
        fields["direction"] = "call" if word.startswith(("вверх", "выше", "call", "up", "buy", "покуп")) or word in ("🔼", "⬆", "📈") else "put"
    expiry = expiry_from_text(text or "")
    if expiry and 5 <= expiry <= 14400:
        fields["expiry_seconds"] = expiry
    entry = ENTRY_RX.search(text or "")
    if entry:
        fields["entry_time"] = f"{int(entry.group(1)):02d}:{entry.group(2)}"
    return fields


async def _merge_partial(uid: str, sig: dict, ch, text: str, fields: dict = None, mark: bool = True, allow_complete: bool = False):
    if sig.get("channel_id") is None:
        return None
    key = _partial_key(uid, sig["channel_id"], ch)
    old = _PARTIAL.get(key)
    if old and old["expires_at"] <= time.time():
        _PARTIAL.pop(key, None)
        old = None
    part = fields if fields is not None else _partial_fields(text)
    if not part:
        return None
    if part.get("asset") and old:
        merged = {**{k: v for k, v in old.items() if k not in ("otc",)}, **part} if not old.get("asset") else {**(old or {}), **part}
    elif part.get("asset"):
        merged = dict(part)
    else:
        merged = {**(old or {}), **part}
    merged.pop("expires_at", None)
    if merged.get("asset") and merged.get("direction") and (old or allow_complete):
        _PARTIAL.pop(key, None)
        return {"parsed": {"is_signal": True, "asset": merged["asset"], "otc": bool(merged.get("otc")),
                            "direction": merged["direction"], "expiry_seconds": merged.get("expiry_seconds"),
                            "entry_time": merged.get("entry_time")}}
    if merged.get("asset") and merged.get("direction") and not allow_complete:
        return None
    merged["expires_at"] = time.time() + PARTIAL_TTL
    _PARTIAL[key] = merged
    if not mark:
        return None
    labels = []
    if merged.get("asset"):
        labels.append(f"пара {merged['asset']}{' OTC' if merged.get('otc') else ''}")
    if merged.get("direction"):
        labels.append("направление принято")
    if merged.get("expiry_seconds"):
        labels.append(f"экспирация {merged['expiry_seconds']} сек")
    if merged.get("entry_time"):
        labels.append(f"вход {merged['entry_time']}")
    note = "Часть сигнала принята: " + ", ".join(labels) + ". Жду недостающую пару или направление."
    partial = {"is_signal": False, "partial": {k: v for k, v in merged.items() if k != "expires_at"}}
    await set_signal(sig["id"], status="ignored", parsed=partial, note=note)
    return {"result": {**sig, "status": "ignored", "parsed": partial, "note": note}}


def _clear_partial(uid: str, sig: dict, ch) -> None:
    if sig.get("channel_id") is not None:
        _PARTIAL.pop(_partial_key(uid, sig["channel_id"], ch), None)


def linked_ids(s: dict, chat_id) -> list:
    ids = {chat_id}
    for c in s["tg_channels"] + s.get("yt_channels", []):
        if c["id"] == chat_id and c.get("merge_with"):
            ids.add(c["merge_with"])
        if c.get("merge_with") == chat_id:
            ids.add(c["id"])
    return list(ids)


async def attach_report(uid: str, sig: dict, rep: dict, s: dict):
    prev = await db.signals.find_one(
        {"user_id": uid, "channel_id": {"$in": linked_ids(s, sig["channel_id"])}, "parsed.is_signal": True,
         "status": {"$in": ["executing", "done"]}, "trader_result": {"$exists": False},
         "received_at": {"$gte": iso(now() - timedelta(minutes=15))}}, {"_id": 0}, sort=[("received_at", -1)])
    if prev:
        await set_signal(prev["id"], trader_result={**rep, "text": sig["text"][:100], "at": iso()})
    return prev


async def process_signal(uid: str, text: str, chat_id=None, captured_at=None, extra: dict = None) -> dict:
    s = await get_settings(uid)
    if not bypass(s, "focus") and await __import__("focus").blocks(uid, chat_id):
        return {"status": "ignored", "channel_id": chat_id, "note": "Фокус на другом канале — сигнал не принимается"}
    ch = channel_meta(s, chat_id)
    s = effective(s, ch)
    title = ch["title"] if ch else ("Ручной тест" if chat_id is None else str(chat_id))
    sig = {"id": str(uuid.uuid4()), "user_id": uid, "text": text, "channel": title, "channel_id": chat_id,
           "source": "manual" if chat_id is None else ("youtube" if str(chat_id).startswith("yt:") else "telegram"),
           "received_at": iso(), "status": "parsing", "parsed": None, "note": "", **(extra or {})}
    live = await active_session(uid, chat_id, ch)
    if live and live.get("log_id"):
        # Every message of a running session belongs to its journal, whatever path handles it (incl. after a restart)
        sig["session_id"] = live["log_id"]
    await db.signals.insert_one(dict(sig))
    if sig.get("image_status") == "error":
        if not text or text in ("[Изображение]", "[Медиа]"):
            # No usable text at all — nothing to parse
            await set_signal(sig["id"], status="error", note=sig.get("image_error", "Ошибка чтения изображения"))
            return {**sig, "status": "error", "note": sig.get("image_error", "")}
        # Image failed but we have caption text — log error but proceed with text parsing
        await set_signal(sig["id"], image_note=sig.get("image_error", "Ошибка чтения изображения"))
    import gt_start
    start_card = gt_start.parse(text, sig) if chat_id is not None and sig["source"] == "telegram" else None
    if start_card:
        # Goodtrade «Торговый сигнал» card: the session's first entry announced ~1 min ahead (pair, minute, direction)
        return await gt_start.handle(uid, sig, start_card, s, ch)
    pair = sig.get("image_pair")
    cap = parse_shot_caption(text) if chat_id is not None else {}
    if cap.get("asset") and sig.get("image_status") == "read":
        # The caption/text names the pair: it beats the image reading and the running chain (CAD/JPY caption in a CADCHF session)
        pair = {"asset": alias_asset(cap["asset"]), "otc": bool(cap.get("otc")) or bool((pair or {}).get("otc"))}
        if pair != sig.get("image_pair"):
            sig["image_pair"] = pair
            await set_signal(sig["id"], image_pair=pair, pair_note=f"пара из подписи: {pair['asset']}{' OTC' if pair['otc'] else ''}")
    if sig.get("image_status") == "read" and sig.get("image_direction") in ("call", "put") and closed_trade_shot(sig, s):
        rp = parse_report(text) if chat_id is not None else None
        prev = await attach_report(uid, sig, rp, s) if rp else None
        note = "Скрин закрытой сделки трейдера (отчёт о результате) — новый вход не открываем" + (
            f" → {prev['parsed']['asset']} {prev['received_at'][11:16]}" if prev else "")
        await set_signal(sig["id"], status="ignored", parsed={"is_signal": False, "report": rp or {"closed_shot": True}}, note=note)
        return {**sig, "status": "ignored", "note": note}
    if not pair and live and live.get("asset") and sig.get("image_status") == "read" and sig.get("image_direction") in ("call", "put"):
        pair = {"asset": live["asset"], "otc": bool(live.get("otc"))}
        sig["image_pair"] = pair
        await set_signal(sig["id"], image_pair=pair, pair_note=f"пары нет на скрине/в тексте — взята пара сессии {pair['asset']}{' OTC' if pair['otc'] else ''}")
    if pair:
        await ensure_pair(uid, sig, ch, pair["asset"], pair["otc"])
    if sig.get("image_context_only"):
        # Image with pair but no direction → context only (session pair set)
        # Image with pair AND direction → already has signal_text, won't be image_context_only
        note = f"Изображение прочитано: пара {pair['asset']}{' OTC' if pair['otc'] else ''}" if pair else "Изображение прочитано: команды входа нет"
        await set_signal(sig["id"], status="ignored", note=note)
        return {**sig, "status": "ignored", "note": note}
    mode = (ch or {}).get("parse_mode", "auto")
    viewer = sig["source"] == "youtube" and sig.get("staff") is False
    has_visual = sig.get("image_status") == "read"
    rp = parse_report(text) if chat_id is not None and not viewer and not has_visual else None
    prev = await attach_report(uid, sig, rp, s) if rp else None
    card = quick_parse(text) if STRUCTURED_SIGNAL_RX.search(text) else None
    sp = None if card else (parse_session(text) if mode != "ai" or sig.get("origin") == "voice" else None)
    partial = None
    if sp and sp["type"] == "pair":
        # A bare pair announcement («CAD/CHF OTC») is never a bet: it must not complete a stale buffered direction (Goodtrade 09:29, 2026-12-21)
        _clear_partial(uid, sig, ch)
        await _merge_partial(uid, sig, ch, text, {"asset": alias_asset(sp["asset"]), "otc": bool(sp["otc"])}, mark=False)
        return await handle_session(uid, sig, sp, s, ch)
    elif sp:
        _clear_partial(uid, sig, ch)
    max_delay = MAX_DELAY_VOICE if sig.get("origin") == "voice" else (MAX_DELAY_IMAGE if sig.get("image_status") == "read" else MAX_DELAY)
    if sp and sp["type"] == "open" and captured_at and now().timestamp() - captured_at > max_delay and not entry_is_pending(sp.get("time"), s["signal_tz"]) \
            and not plan_ahead(sp, s):
        late_plan = bool(sp.get("plan_win") or sp.get("plan_loss")) and not has_visual
        note = (f"План трейдера пришёл через {int(now().timestamp() - captured_at)} сек (> {max_delay}) — по нему не входим" if late_plan
                else f"Опоздание {int(now().timestamp() - captured_at)} сек (> {max_delay}) — пропущено")
        st = "ignored" if late_plan else "skipped"
        await set_signal(sig["id"], status=st, parsed={"is_signal": False, "session": sp}, note=note)
        return {**sig, "status": st, "note": note}
    if rp and (not sp or sp["type"] == "stop"):
        tr = "плюс" if rp["result"] == "win" else "минус"
        note = f"Отчёт трейдера: {tr}" + (f" → {prev['parsed']['asset']} {prev['received_at'][11:16]}" if prev else " (нет сделки за 15 мин)")
        if not sp:
            await set_signal(sig["id"], status="ignored", parsed={"is_signal": False, "report": rp}, note=note)
            return {**sig, "status": "ignored", "note": note}
    if sp:
        return await handle_session(uid, sig, sp, s, ch)
    import recon
    shot_dir = cap.get("direction") or sig.get("image_direction")
    if live and live.get("asset") and recon.candle_sync(ch) and sig.get("image_status") == "read" and shot_dir in ("call", "put") and sig["source"] == "telegram":
        # Trader's deal screenshot inside a running candle-synced session: pair/direction from its caption, handled by the session
        # (a past entry is a confirmation; the next candle is entered by the plan at the boundary)
        if cap.get("direction") and sig.get("image_direction") in ("call", "put") and cap["direction"] != sig["image_direction"]:
            await set_signal(sig["id"], divergence={"caption": cap["direction"], "image": sig["image_direction"]})
        return await handle_session(uid, sig, {"type": "open", "direction": shot_dir, "overlap": bool(cap.get("overlap")), "depth": cap.get("overlap"),
                                               "time": shot_minute(sig, cap), "shot": True}, s, ch)
    if not partial:
        partial = await _merge_partial(uid, sig, ch, text)
    if partial:
        if partial.get("parsed"):
            parsed = partial["parsed"]
        else:
            return partial["result"]
    if recon.candle_sync(ch) and (sig["source"] == "telegram" or (sig["source"] == "youtube" and sig.get("origin") not in ("voice", "video"))):
        import ahead
        try:
            asp = await ahead.read(uid, chat_id, text, s["signal_tz"])
        except Exception as e:
            log.warning("ahead read: %s", e)
            asp = None
        if asp and asp["type"] == "open" and not (asp.get("time") and -1800 < _late_s(s, asp["time"]) < 120):
            asp = None
        if asp:
            if asp.get("asset"):
                await ensure_pair(uid, sig, ch, alias_asset(asp["asset"]), asp["otc"])
            await set_signal(sig["id"], ahead=True)
            return await handle_session(uid, sig, asp, s, ch)
    if mode == "session" and not card and not partial:
        image_direction = sig.get("image_direction")
        if pair and image_direction in ("call", "put"):
            # Goodtrade card image: pair + direction read by vision — treat as session entry command
            sp = {"type": "open", "direction": image_direction, "time": sig.get("image_entry_time"),
                  "expiry": sig.get("image_expiry_seconds")}
            return await handle_session(uid, sig, sp, s, ch)
        await set_signal(sig["id"], status="ignored", note="Сессионный режим: сообщение не распознано")
        return {**sig, "status": "ignored"}
    try:
        if partial:
            pass
        else:
            import chmodel
            parsed = await parse_signal(text, await chmodel.memory(uid, chat_id, db) if chat_id is not None else None)
        if parsed.get("asset"):
            if re.search(r"OTC|ОТС", str(parsed["asset"]), re.I):
                parsed["otc"] = True
            parsed["asset"] = alias_asset(parsed["asset"])
    except Exception as e:
        fallback = await _merge_partial(uid, sig, ch, text, allow_complete=True)
        if fallback:
            if fallback.get("parsed"):
                parsed = fallback["parsed"]
            else:
                return fallback["result"]
        else:
            log.exception("parse failed")
            note = f"Ошибка распознавания: {e}"
            await set_signal(sig["id"], status="error", note=note)
            return {**sig, "status": "error", "note": note}

    if captured_at and (parsed.get("is_overlap") or parsed.get("is_signal")):
        delay = now().timestamp() - captured_at - (sig.get("image_ai_seconds") or 0)
        if delay > max_delay and not entry_is_pending(parsed.get("entry_time"), s["signal_tz"]):
            note = f"Опоздание {int(delay)} сек (> {max_delay}) — пропущено"
            await set_signal(sig["id"], status="skipped", parsed=parsed, note=note)
            return {**sig, "status": "skipped", "note": note}
    if live and live.get("asset") and recon.candle_sync(ch) and sig["source"] == "telegram" and (parsed.get("is_overlap") or parsed.get("is_signal")):
        # Inside a running candle-synced session every entry goes through the session (boundary entries only, never mid-candle)
        d = cap.get("direction") or parsed.get("direction")
        if d not in ("call", "put"):
            note = "Сессия: перекрытие без направления в сообщении — направление не придумываем, следующую свечу решает план"
            await set_signal(sig["id"], status="ignored", parsed={**parsed, "is_signal": False}, note=note)
            return {**sig, "status": "ignored", "note": note}
        named = alias_asset(cap["asset"]) if cap.get("asset") else alias_asset(parsed["asset"]) if parsed.get("asset") else None
        if named and named != live["asset"] and known_asset(named):
            # the pair the message names beats the running session pair
            await ensure_pair(uid, sig, ch, named, bool(cap.get("otc") if cap.get("asset") else parsed.get("otc")))
        return await handle_session(uid, sig, {"type": "open", "direction": d, "overlap": bool(parsed.get("is_overlap") or cap.get("overlap")),
                                               "depth": cap.get("overlap"), "time": shot_minute(sig, cap) or parsed.get("entry_time"), "shot": True}, s, ch)
    if sig["source"] == "youtube" and parsed.get("is_signal") and not known_asset(parsed.get("asset")):
        note = f"Неизвестный актив «{parsed.get('asset')}» — не сигнал"
        await set_signal(sig["id"], status="ignored", parsed={**parsed, "is_signal": False}, note=note)
        return {**sig, "status": "ignored", "note": note}
    if sig["source"] == "youtube" and parsed.get("is_signal"):
        dup = await db.signals.find_one({"user_id": uid, "channel_id": chat_id, "id": {"$ne": sig["id"]},
                                         "parsed.asset": parsed["asset"], "parsed.direction": parsed["direction"],
                                         "status": {"$in": ["executing", "waiting", "done"]},
                                         "received_at": {"$gte": iso(now() - timedelta(seconds=60))}})
        if dup:
            await set_signal(sig["id"], status="ignored", parsed=parsed, note="Повтор сигнала за 60 сек")
            return {**sig, "status": "ignored"}
    stated = stated_entry(sig, text) if parsed.get("is_overlap") else {}
    prev = None
    if parsed.get("is_overlap"):
        since = iso(now() - timedelta(minutes=30))
        # The pair the caption/screenshot names picks the chain: an older trade of another pair (previous session) is not its source
        prev = await db.signals.find_one(
            {"user_id": uid, "channel_id": chat_id, "parsed.is_signal": True, "received_at": {"$gte": since}, "id": {"$ne": sig["id"]},
             "status": {"$in": ["waiting", "executing", "done"]}, **({"parsed.asset": stated["asset"]} if stated.get("asset") else {})},
            {"_id": 0}, sort=[("received_at", -1)])
        if not prev and stated.get("asset") and stated.get("direction"):
            # «Третье перекрытие CAD/JPY OTC продажа M1» without a CADJPY trade of ours: an entry by the caption, no martingale step
            parsed = {**parsed, "is_overlap": False, "is_signal": True, "asset": stated["asset"], "otc": stated["otc"], "direction": stated["direction"],
                      "expiry_seconds": parsed.get("expiry_seconds") or sig.get("image_expiry_seconds") or s["default_expiry"],
                      "entry_time": sig.get("image_entry_time") or parsed.get("entry_time"), "stated_from": stated["src"]}
            await set_signal(sig["id"], stated_note=f"перекрытие без нашей сделки по {stated['asset']} за 30 мин — вход по {stated['src']} без шага перекрытия")
        elif not prev:
            await set_signal(sig["id"], status="ignored", parsed=parsed, note="Перекрытие: нет исходного сигнала за 30 мин")
            return {**sig, "status": "ignored", "parsed": parsed}
    if prev:
        mult = s["mg_multiplier"] if manual(s, ch) else parsed.get("multiplier") or s["mg_multiplier"]
        if prev["parsed"].get("session") and not manual(s, ch):
            mult = series_multiplier(s, ch)  # Goodtrade series: the channel's multiplier, not a factor from the text
        depth = ((prev["parsed"].get("overlap") or {}).get("depth") or 0) + 1
        gt = prev["parsed"].get("session") or "goodtrade" in str((ch or {}).get("title") or "").lower().replace(" ", "")
        cap = series_cap(s) if gt else s["max_overlaps"]
        if depth > cap:
            note = (f"лимит перекрытий {cap} в серии (правило трейдера) — перекрытие №{depth} пропущено" if gt
                    else f"Лимит перекрытий подряд ({cap}) — пропущено (поле «Макс. N серий подряд»: для каналов без серий Goodtrade — длина цепочки)")
            await set_signal(sig["id"], status="skipped", parsed={**parsed, "depth": depth}, note=note)
            return {**sig, "status": "skipped", "note": note}
        # A synthetic plan entry's gate/fire time belong to that candle only: inheriting them gated this overlap shut (Goodtrade 15:03, 2026-12-20)
        base = {k: v for k, v in prev["parsed"].items() if k not in PLAN_ONLY_KEYS}
        p = {**base, "entry_time": None, "overlap": {"prev_signal_id": prev["id"], "multiplier": mult, "depth": depth}}
        if stated.get("direction") and stated["direction"] != (base.get("signal_direction") or base.get("direction")):
            p.pop("signal_direction", None)
        if stated.get("asset"):
            p.update(asset=stated["asset"], otc=stated["otc"], po_asset=stated["asset"] + ("_otc" if stated["otc"] else ""))
        if stated.get("direction"):
            p["direction"] = stated["direction"]
        if stated:
            p["stated_from"] = stated["src"]
        if manual(s, ch):
            p["expiry_seconds"] = s["default_expiry"]
        elif parsed.get("expiry_seconds"):
            p["expiry_seconds"] = parsed["expiry_seconds"]
        if done_in_candle(live, s, p["direction"]):
            await set_signal(sig["id"], status="ignored", parsed=p, note="Сессия: уже исполнено по плану (вход в эту свечу уже открыт)")
            return {**sig, "status": "ignored", "parsed": p}
        await set_signal(sig["id"], status="executing", parsed=p)
        asyncio.create_task(execute(uid, sig["id"], p, ch))
        return {**sig, "status": "executing", "parsed": p}

    image_direction = sig.get("image_direction")
    if not parsed.get("is_signal") and pair and image_direction in ("call", "put"):
        parsed = {**parsed, "is_signal": True, "asset": pair["asset"], "otc": bool(pair.get("otc")), "direction": image_direction,
                  "expiry_seconds": sig.get("image_expiry_seconds") or parsed.get("expiry_seconds") or s["default_expiry"],
                  "entry_time": sig.get("image_entry_time") or parsed.get("entry_time")}
    if not parsed["is_signal"]:
        await set_signal(sig["id"], status="ignored", parsed=parsed, note="Не сигнал")
        return {**sig, "status": "ignored", "parsed": parsed}
    if manual(s, ch):
        parsed.update(expiry_seconds=s["default_expiry"], entry_time=None, manual=True)
    parsed["expiry_seconds"] = parsed["expiry_seconds"] or s["default_expiry"]
    parsed["po_asset"] = parsed["asset"] + ("_otc" if parsed["otc"] else "")
    if live and live.get("asset") == parsed["asset"] and done_in_candle(live, s, parsed["direction"], parsed.get("entry_time")):
        await set_signal(sig["id"], status="ignored", parsed=parsed, note="Сессия: уже исполнено по плану (вход в эту свечу уже открыт)")
        return {**sig, "status": "ignored", "parsed": parsed}
    st = "waiting" if parsed.get("entry_time") else "executing"
    await set_signal(sig["id"], status=st, parsed=parsed)
    asyncio.create_task(execute(uid, sig["id"], parsed, ch))
    return {**sig, "status": st, "parsed": parsed}


def stated_entry(sig: dict, text: str) -> dict:
    """Pair/direction the message itself states: its text/caption first, then the trader's screenshot (OCR) — before any chain."""
    shot = sig.get("image_status") == "read"
    cap = str((sig.get("image_caption") if shot else text) or "")
    out = {}
    m = PAIR_RX.search(cap)
    if m and known_asset(m.group(1) + m.group(2)):
        out.update(asset=alias_asset(m.group(1) + m.group(2)), otc=bool(OTC_RX.search(cap)), src="подписи")
    elif shot and (sig.get("image_pair") or {}).get("asset"):
        out.update(asset=sig["image_pair"]["asset"], otc=bool(sig["image_pair"].get("otc")), src="скрину")
    d = DIR_WORD.search(cap)
    if d:
        w = d.group(1).lower()
        out["direction"] = "call" if w.startswith(("вверх", "выше", "call", "up", "buy", "покуп")) or w in ("🔼", "⬆", "📈") else "put"
        out.setdefault("src", "подписи")
    elif shot and sig.get("image_direction") in ("call", "put"):
        out["direction"] = sig["image_direction"]
        out.setdefault("src", "скрину")
    return out


def msk_now(s: dict) -> datetime:
    return datetime.now(ZoneInfo(s["signal_tz"]))


PLAN_ONLY_KEYS = ("gate_id", "fire_at", "candle_entry", "resolved", "manual_force")
CLOSED_SHOT_RX = re.compile(r"время\s+закрыти|сделка\s+закрыт|закрыта\b|close\s+time|closed\b", re.I)


def plan_ahead(sp: dict, s: dict) -> bool:
    """A plan whose next candle has not opened yet: the entry goes at that boundary, so a slow message still counts."""
    t = (sp.get("plan_win") or {}).get("time") or (sp.get("plan_loss") or {}).get("time")
    return bool(t) and -1800 < _late_s(s, t) < -2


async def active_session(uid: str, chat_id, ch) -> dict | None:
    if chat_id is None:
        return None
    return await db.channel_sessions.find_one({"user_id": uid, "channel_key": str((ch or {}).get("merge_with") or chat_id), "asset": {"$nin": [None, ""]}},
                                              {"_id": 0, "log_id": 1, "asset": 1, "otc": 1, "executed": 1})


def done_in_candle(live: dict | None, s: dict, direction: str, minute: str | None = None) -> bool:
    """The session already entered this candle in this direction (plan entry at the candle open) — a later screenshot is not a 2nd bet."""
    if not live:
        return False
    return (live.get("executed") or {}).get(msk_now(s).strftime("%Y%m%d") + (minute or msk_now(s).strftime("%H:%M")).replace(":", "")) == direction


def closed_trade_shot(sig: dict, s: dict) -> bool:
    """Screenshot of a trade that has already closed (close time shown, or its entry minute + expiry are over) = result report."""
    if CLOSED_SHOT_RX.search(str(sig.get("image_excerpt") or "")):
        return True
    t = sig.get("image_entry_time")
    if not t or not re.fullmatch(r"\d{1,2}:\d{2}", str(t)):
        return False
    late = _late_s(s, str(t))
    return int(sig.get("image_expiry_seconds") or 60) + 5 < late < 3600


# deal open time on the screenshot: «Время открытия: 15:02:59.934» or «15:05:01 UTC+3» (not the «Время 00:01:00» duration)
SHOT_TIME_RX = re.compile(r"открыти\w*:?\s*(\d{1,2}):(\d{2}):(\d{2})|\b(\d{1,2}):(\d{2}):(\d{2})(?:\.\d+)?\s*(?:UTC|МСК|MSK)", re.I)


def shot_minute(sig: dict, cap: dict) -> str | None:
    """Candle of the trader's deal on a screenshot: caption «вход HH:MM», the read entry time, or the deal time on the image."""
    if cap.get("time"):
        return cap["time"]
    if sig.get("image_entry_time") and re.fullmatch(r"\d{1,2}:\d{2}", str(sig["image_entry_time"])):
        h, m = map(int, str(sig["image_entry_time"]).split(":"))
        return f"{h:02d}:{m:02d}"
    m = SHOT_TIME_RX.search(str(sig.get("image_excerpt") or ""))
    if not m:
        return None
    h, mi, sec = (int(x) for x in (m.groups()[:3] if m.group(1) else m.groups()[3:]))
    t = datetime(2000, 1, 1, h, mi) + timedelta(minutes=1 if sec >= 58 else 0)
    return t.strftime("%H:%M")


async def close_series(uid: str, key: dict, ch, reason: str) -> None:
    """The session's pair changed or it ended: armed plan entries of the old series are cancelled, its stake chain closes."""
    for gid, k in list(_GATE_KEY.items()):
        fut = _GATES.get(gid)
        if k == key["channel_key"] and fut and not fut.done():
            fut.set_result(None)
            await set_signal(gid, status="skipped", note=f"Вход по плану отменён: {reason}")
    cur = await db.channel_sessions.find_one(key, {"_id": 0, "step": 1, "last_signal_id": 1})
    if cur and (cur.get("step") or cur.get("last_signal_id")):
        await reset_series_stake(uid, ch)


async def handle_session(uid: str, sig: dict, sp: dict, s: dict, ch) -> dict:
    key = {"user_id": uid, "channel_key": str((ch or {}).get("merge_with") or sig["channel_id"])}
    note = None
    if sp["type"] in ("announce", "first_plan"):
        return await entry_warning(uid, sig, sp, s, ch, key)
    old = await db.channel_sessions.find_one(key, {"_id": 0, "log_id": 1, "asset": 1, "otc": 1})
    log_id = (old or {}).get("log_id")
    if sp["type"] == "pair":
        # Pair screenshot: ensure_pair already opened this pair's journal entry — one session, not an empty duplicate
        same = old and log_id and old.get("asset") == sp["asset"] and bool(old.get("otc")) == bool(sp["otc"]) and \
            await db.session_log.find_one({"id": log_id, "ended_at": None}, {"_id": 1})
        if not same:
            await close_series(uid, key, ch, f"смена пары на {sp['asset']}")
            if log_id:
                await close_session_log(log_id, "новая пара")
            prev_log = log_id
            log_id = str(uuid.uuid4())
            await db.session_log.insert_one({"id": log_id, "user_id": uid, "channel_key": key["channel_key"], "channel_id": sig["channel_id"],
                                             "title": sig["channel"], "asset": sp["asset"], "otc": sp["otc"], "started_at": iso(),
                                             "ended_at": None, "end_reason": None, **({"prev_log_id": prev_log} if prev_log else {})})
        if not same:
            await db.channel_sessions.update_one(key, {"$set": {**key, "asset": sp["asset"], "otc": sp["otc"], "step": 0, "log_id": log_id,
                                                                "last_signal_id": None, "executed": {}, "series_reset": False, "trader_step": 0, "trader_steps": {},
                                                                "updated_at": iso()}, "$inc": {"gen": 1}}, upsert=True)
        # The same pair again (its screenshot after the text, an OCR copy) keeps the running chain: a planned entry is not wiped
        note = f"Сессия: пара {sp['asset']}{' OTC' if sp['otc'] else ''}"
        if log_id:
            await set_signal(sig["id"], session_id=log_id)
        fe = await first_entry_shot(uid, sig, s, ch, key)
        if fe:
            return fe
        extra = await arm_warning(uid, sig, s, ch, key, quiet=True)
        if extra:
            note += " · " + extra
    elif sp["type"] == "stop":
        upd = {"$set": {"step": 0, "last_signal_id": None, "series_reset": False, "updated_at": iso()}, "$inc": {"gen": 1}}
        if sp.get("end"):
            upd["$set"]["asset"] = None
            await close_series(uid, key, ch, "трейдер завершил сессию")
            if log_id:
                await close_session_log(log_id, "трейдер завершил сессию")
                await db.session_log.update_one({"id": log_id}, {"$set": {"trader_claim": sp.get("claim")}})
                import sessrep
                asyncio.create_task(sessrep.plan_report_later(uid, log_id))
        # a stop cancels the trader's entry warning (it was said for the stopped series/pair); the session end clears it all
        wp_old = (await db.channel_sessions.find_one(key, {"_id": 0, "warn_plan": 1}) or {}).get("warn_plan")
        if sp.get("end"):
            upd["$set"]["warn_plan"] = None
        elif wp_old:
            upd["$set"]["warn_plan"] = {**wp_old, "direction": None, "token": None}
        await db.channel_sessions.update_one(key, upd)
        note = "Сессия завершена" if sp.get("end") else "Сессия: фиксация/стоп — серия сброшена"
    if log_id:
        await set_signal(sig["id"], session_id=log_id)
    if note:
        await set_signal(sig["id"], status="ignored", parsed={"is_signal": False, "session": sp}, note=note, role="session")
        return {**sig, "status": "ignored", "note": note}
    sess = await db.channel_sessions.find_one(key, {"_id": 0})
    if (not sess or not sess.get("asset")) and sp["type"] in ("open", "plan"):
        last = await db.session_log.find_one({"user_id": uid, "channel_key": key["channel_key"], "started_at": {"$gte": iso(now() - timedelta(hours=24))}},
                                             {"_id": 0}, sort=[("started_at", -1)])
        if last:
            await db.channel_sessions.update_one(key, {"$set": {**key, "asset": last["asset"], "otc": last["otc"], "pair_src": "last", "updated_at": iso()},
                                                       "$setOnInsert": {"step": 0, "executed": {}, "gen": 0, "last_signal_id": None, "log_id": last["id"]}}, upsert=True)
            sess = await db.channel_sessions.find_one(key, {"_id": 0})
            await set_signal(sig["id"], pair_note=f"пара не объявлена — взята прошлая: {last['asset']}{' OTC' if last['otc'] else ''}")
    if not sess or not sess.get("asset"):
        await set_signal(sig["id"], status="ignored", parsed={"is_signal": False, "session": sp}, note="Сессия: пара ещё не объявлена")
        return {**sig, "status": "ignored"}
    minute = sp.get("time") or msk_now(s).strftime("%H:%M")
    mkey = msk_now(s).strftime("%Y%m%d") + minute.replace(":", "")
    result = {**sig, "status": "ignored"}
    day0, wpc, cs = msk_now(s).strftime("%Y%m%d"), sess.get("warn_plan") or {}, sess.get("card_session") or {}
    if sp["type"] == "open" and sp.get("implied") and wpc.get("card") and wpc.get("day") == day0 and wpc.get("time") == minute \
            and wpc.get("direction") in ("call", "put") and sp.get("direction") != wpc["direction"]:
        # a reply to the card «Если сделка зайдёт…» names no direction of the running trade: the card's own direction is that trade
        await set_signal(sig["id"], card_direction=f"сделка {minute} — {DIR_TXT[wpc['direction']]} по карточке (разбор текста дал "
                                                   f"{DIR_TXT.get(sp.get('direction'), '?')})")
        sp = {**sp, "direction": wpc["direction"]}
    if sp["type"] == "open" and str(cs.get("from") or "").startswith(day0) and mkey < cs["from"] and \
            not (plan_time(sp) and day0 + plan_time(sp).replace(":", "") >= cs["from"]):
        note = f"Сообщение прошлой серии (свеча {minute}, до новой сессии по карточке {cs.get('time')}) — записано, на новую сессию не влияет"
        await set_signal(sig["id"], status="ignored", parsed={"is_signal": False, "session": sp}, note=note, role="confirm")
        return {**sig, "status": "ignored", "note": note}
    if sp["type"] == "open" and ch and sig["source"] == "youtube" and sig.get("origin") != "video" and not sig.get("caption"):
        return await yt_prepare(uid, sig, ch, sp.get("asset") or sess["asset"], sess["asset"] + ("_otc" if sess["otc"] else ""), sp["direction"], sp.get("expiry"), p_extra={"session": sp})
    if sp["type"] == "open" and sig["source"] == "telegram" and sp.get("direction") in ("call", "put"):
        # The trader's own entry as the message states it (the session report compares our entries with these)
        prev = (sess.get("trader_steps") or {}).get(minute)
        depth = sp.get("depth") if sp.get("depth") is not None else prev if prev is not None else (
            (sess.get("trader_step") or 0) + 1 if sp.get("overlap") else 0)
        await db.channel_sessions.update_one(key, {"$set": {"trader_step": int(depth or 0), f"trader_steps.{minute}": int(depth or 0)}})
        await set_signal(sig["id"], trader_entry={"asset": sess["asset"], "otc": bool(sess.get("otc")), "direction": sp["direction"], "minute": minute,
                                                  "day": msk_now(s).strftime("%Y%m%d"), "overlap": int(depth or 0), "source": "скрин" if sp.get("shot") else "текст"})
    if sp["type"] == "open":
        import recon
        sync = recon.candle_sync(ch) and sig["source"] == "telegram" and sig.get("origin") not in ("voice", "video")
        done_dir = (sess.get("executed") or {}).get(mkey)
        # executed.<minute> is also set for a trader entry we only recorded (late message, no price): that is not «исполнено»
        no_trade = bool((sess.get("noentry") or {}).get(mkey))
        if sig.get("origin") not in ("voice", "video") and done_dir == sp["direction"]:
            note = (f"Сессия: свеча {minute} уже учтена как вход трейдера, нашей сделки на ней нет (вход только на границе минуты) — "
                    f"подтверждение, следующую свечу решает план") if no_trade else "Сессия: уже исполнено по плану"
            await set_signal(sig["id"], status="ignored", parsed={"is_signal": False, "session": sp}, note=note, role="confirm")
        elif sync and done_dir and no_trade:
            await set_signal(sig["id"], status="ignored", parsed={"is_signal": False, "session": sp}, role="confirm",
                             note=f"Сессия: свеча {minute} уже учтена как вход трейдера без нашей сделки — подтверждение, следующую свечу решает план")
        elif sync and done_dir:
            # This candle is already the bot's position (plan branch): the trader's message only confirms it — log the divergence
            div = {"minute": minute, "trader": sp["direction"], "bot": done_dir, "source": "скрин" if sp.get("shot") else "текст"}
            note = (f"Расхождение: {div['source']} трейдера {minute} — {'покупка' if sp['direction'] == 'call' else 'продажа'}, бот по плану вошёл "
                    f"{'покупка' if done_dir == 'call' else 'продажа'}; " + ("факт трейдера — его скрин (записан), вход уже не переигрываем" if sp.get("shot")
                                                                             else "приоритет у текста плана, вход не меняем"))
            await set_signal(sig["id"], status="ignored", parsed={"is_signal": False, "session": sp}, note=note, divergence=div, role="confirm")
        else:
            late = _late_s(s, sp.get("time"))
            has_plan = bool(sp.get("plan_win") or sp.get("plan_loss"))
            fe = None
            if sync and fresh_session(sess, day0) and not sp.get("overlap") and 1 < late <= FIRST_ENTRY_MAX_LAG_S:
                # The session's first trader entry, known only once it is running: repeated from PO price history (virtual)
                shot = sess.get("first_shot") or {}
                own = shot_entry_ts(sig, s) if sp.get("shot") else None
                c_open = time.time() - late
                ts = own if own is not None and 0 <= own - c_open < 60 else (
                    shot["ts"] if shot.get("minute") == minute and shot.get("day") == msk_now(s).strftime("%Y%m%d") else c_open)
                fe = await first_entry_replay(uid, sig, sess, key, s, ch, sp["direction"], ts, late,
                                              "скрин трейдера" if shot.get("minute") == minute or sp.get("shot") else "сообщение трейдера")
            if fe:
                result = fe
            elif has_plan and late > 5 and sig["source"] == "telegram" and sig.get("origin") not in ("voice", "video"):
                # Late «если зайдёт/не зайдёт» message → skip this candle, the plan decides the next one at the close
                result = await session_trade(uid, sig, sess, key, sp["direction"], sp["overlap"], minute, s, ch, sp.get("expiry"), trade=False, late=late)
            elif sync and -1800 < late < -1:
                # Signal arrived BEFORE candle open → enter at that boundary, in the last part of the previous candle
                result = await session_trade(uid, sig, sess, key, sp["direction"], sp["overlap"], minute, s, ch, sp.get("expiry"), trade=True, late=late,
                                             close_at=time.time() - late)
            elif sync:
                # The trader's entry on this candle is already under way: never entered mid-candle and never moved to the next
                # boundary — the message is a confirmation, the next candle is entered by the plan branch
                what = "Скрин входа" if sp.get("shot") else "Вход"
                note = (f"{what} трейдера {minute} пришёл через {int(max(0, late))} с после начала свечи — в середине свечи не входим и на следующую "
                        f"не переносим: это подтверждение, следующую свечу решает план")
                result = await session_trade(uid, sig, sess, key, sp["direction"], sp["overlap"], minute, s, ch, sp.get("expiry"), trade=False, late=late,
                                             note=note)
            else:
                result = await session_trade(uid, sig, sess, key, sp["direction"], sp["overlap"], minute, s, ch, sp.get("expiry"), trade=True, late=late)
    else:
        why = ("Сессия: план без текущей сделки — первый вход трейдера: направление этой сделки в сообщении не названо, "
               "по истории не повторяем (направление не придумываем)") if not sess.get("executed") else "Сессия: план без текущей сделки"
        await set_signal(sig["id"], status="ignored", parsed={"is_signal": False, "session": sp}, note=why)
    if sp.get("plan_win") or sp.get("plan_loss"):
        sess = await db.channel_sessions.find_one_and_update(key, {"$inc": {"gen": 1}}, projection={"_id": 0}, return_document=ReturnDocument.AFTER)
        import recon
        no_t = not plan_time(sp)
        if (recon.candle_sync(ch) or result.get("status") == "skipped" or result.get("plan_only")) and sess.get("last_direction") and (sess.get("last_minute") == minute or no_t):
            asyncio.create_task(run_plan_candle(uid, key, sess["gen"], sp, s, ch, sig))
        elif sess.get("last_open_price") and sess.get("last_minute") == minute:
            asyncio.create_task(run_plan(uid, key, sess["gen"], sp, s, ch, sig))
    return result


async def ensure_pair(uid: str, sig: dict, ch, asset: str, otc: bool) -> None:
    """«Чтение заранее»: pair understood from the message/context becomes the channel session pair."""
    key = {"user_id": uid, "channel_key": str((ch or {}).get("merge_with") or sig["channel_id"])}
    cur = await db.channel_sessions.find_one(key, {"_id": 0, "asset": 1, "otc": 1, "log_id": 1})
    if cur and cur.get("asset") == asset and bool(cur.get("otc")) == bool(otc):
        return
    if cur:
        await close_series(uid, key, ch, f"смена пары на {asset}")
    if cur and cur.get("log_id"):
        await close_session_log(cur["log_id"], "новая пара")
    log_id = str(uuid.uuid4())
    await db.session_log.insert_one({"id": log_id, "user_id": uid, "channel_key": key["channel_key"], "channel_id": sig["channel_id"],
                                     "title": sig["channel"], "asset": asset, "otc": otc, "started_at": iso(), "ended_at": None, "end_reason": None,
                                     **({"prev_log_id": cur["log_id"]} if cur and cur.get("log_id") else {})})
    await db.channel_sessions.update_one(key, {"$set": {**key, "asset": asset, "otc": otc, "step": 0, "log_id": log_id, "last_signal_id": None,
                                                        "executed": {}, "series_reset": False, "trader_step": 0, "trader_steps": {}, "updated_at": iso()},
                                               "$inc": {"gen": 1}}, upsert=True)


async def close_session_log(log_id: str, reason: str) -> None:
    await db.session_log.update_one({"id": log_id, "ended_at": None}, {"$set": {"ended_at": iso(), "end_reason": reason}})


# ── Trader's entry warning («в 17:04 откроем покупку») and the session's first entry ────────────────────────────────────────
# The trader announces the session start, the pair and how he will enter; once pair + direction + minute are known the entry is
# armed like any plan entry: sent ENTRY_BEFORE_CLOSE_S before the previous candle closes. A first entry the bot only learns about
# while it is already running (late screenshot / plan text) is repeated virtually from Pocket Option price history.
FIRST_ENTRY_MAX_LAG_S = 45      # a running first entry is repeated only if we learn about it this soon after its candle opened
FIRST_SHOT_INTO_S = 10          # the trader's screenshot is his entry when it was taken this close to the candle open
FIRST_PO_MIN_EXPIRY_S = 5       # shortest expiry Pocket Option accepts (late first entry on PO, setting first_entry_late_po)
WARN_ARM_S = 12                 # the warned entry claims its candle this early, before a plan branch (decided at -10 s) can
WARN_AHEAD_MAX_S = 3 * 3600
FIRST_SRC = "first_entry_history"
SHOT_HMS_RX = re.compile(r"(?<![\d:.])(\d{1,2}):(\d{2}):(\d{2})(?![\d:])")
DIR_TXT = {"call": "покупка", "put": "продажа"}


def _hm_ts(s: dict, hhmm: str) -> float:
    """Timestamp of today's HH:MM in the trader's time zone (signal_tz)."""
    return time.time() - _late_s(s, hhmm)


def _pair_txt(asset, otc) -> str:
    return f"{asset}{' OTC' if otc else ''}" if asset else "пара ?"


def shot_entry_ts(sig: dict, s: dict) -> float | None:
    """The moment the trader's screenshot was taken (chart clock «16:04:02», trader's time zone), if it is a fresh one."""
    local = msk_now(s)
    for m in SHOT_HMS_RX.finditer(str(sig.get("image_excerpt") or "")):
        h, mi, sec = (int(x) for x in m.groups())
        if h > 23 or mi > 59 or sec > 59:
            continue
        ts = local.replace(hour=h, minute=mi, second=sec, microsecond=0).timestamp()
        if -5 <= time.time() - ts <= 120:
            return ts
    return None


def fresh_session(sess: dict, day: str) -> bool:
    """No entry of the current session yet: none at all, or none since the card that started a new session (card_session.from)."""
    done = sess.get("executed") or {}
    cs = sess.get("card_session") or {}
    if cs.get("from") and str(cs["from"]).startswith(day):
        return not any(str(k) >= cs["from"] for k in done)
    return not done


async def new_card_session(uid: str, sig: dict, sp: dict, s: dict, ch, key: dict, cur: dict) -> str | None:
    """A «Торговый сигнал» card for a LATER minute than everything of the running series / the earlier card: the trader starts a new
    session (after a fixed loss, a stop or a finished series he posts the card again). The old series state is closed (armed plan
    entries cancelled, stake chain back to base, counters 0) so the card is armed like the first one. Returns the note, or None
    when there is nothing stale (first card, the same card again, or the card's minute is already taken by the running series).
    The «Макс. N серий подряд» counter (fully lost series in a row) is kept: it is scoped to the session journal, not to the card."""
    day = msk_now(s).strftime("%Y%m%d")
    card_key = day + sp["time"].replace(":", "")
    now_key = msk_now(s).strftime("%Y%m%d%H%M")
    wp = cur.get("warn_plan") or {}
    wp = wp if wp.get("day") == day else {}
    if (wp.get("time"), wp.get("direction")) == (sp["time"], sp["direction"]) and (wp.get("used") or wp.get("token")):
        return None  # the same card again (same minute and direction): deduped by arm_warning
    today = [str(k) for k in (cur.get("executed") or {}) if str(k).startswith(day)]
    series = bool(cur.get("last_signal_id") or cur.get("step") or cur.get("series_reset") or cur.get("series_id"))
    earlier_card = bool(wp.get("used") or wp.get("armed"))
    if not (series or earlier_card or today):
        return None
    if any(k >= card_key or k > now_key for k in today):
        return None  # the running series already holds this (or a later) minute: not a later session
    prev = {"last_minute": cur.get("last_minute"), "step": cur.get("step") or 0, "series_reset": bool(cur.get("series_reset")),
            "card": wp.get("used") or wp.get("time"), "at": iso()}
    await close_series(uid, key, ch, f"новая сессия по карточке «Торговый сигнал» ({sp['time']})")
    await db.channel_sessions.update_one(key, {"$set": {"step": 0, "last_signal_id": None, "last_open_price": None, "series_reset": False,
                                                        "series_id": None, "trader_step": 0, "last_direction": None, "last_minute": None,
                                                        "warn_plan": None, "card_session": {"from": card_key, "time": sp["time"], "sig_id": sig["id"],
                                                                                            "prev": prev}, "updated_at": iso()},
                                               "$inc": {"gen": 1}})
    last = f"последний вход {prev['last_minute']}" if prev["last_minute"] else "входов не было"
    note = (f"Новая сессия по карточке: прошлая серия закрыта ({last}"
            + (f", прошлая карточка {prev['card']}" if prev["card"] else "") + "), счётчики серии с нуля")
    await set_signal(sig["id"], new_session=prev)
    try:
        from elog import event
        await event(uid, "session", "info", f"{sig.get('channel') or ''}: новая сессия по карточке {sp.get('asset') or ''} {sp['time']} — {note}")
    except Exception as e:  # noqa: BLE001 — the audit event must not stop the entry
        log.info("card session event: %s", type(e).__name__)
    return note


async def entry_warning(uid: str, sig: dict, sp: dict, s: dict, ch, key: dict) -> dict:
    """«В этом 09:30 мск проведем торговую сессию» (start time) or «в 17:04 откроем покупку» (direction, maybe time/pair)."""
    day = msk_now(s).strftime("%Y%m%d")
    cur = await db.channel_sessions.find_one(key, {"_id": 0}) or {}
    wp = dict(cur.get("warn_plan") or {}) if (cur.get("warn_plan") or {}).get("day") == day else {}
    if sp["type"] == "announce":
        wp = {"day": day, "time": sp["time"], "time_src": "старт сессии", "announce_id": sig["id"]}
        upd = {"warn_plan": wp, "updated_at": iso()}
        stale = cur.get("asset") and (cur.get("updated_at") or "") < iso(now() - timedelta(minutes=10))
        if stale:
            # a new session is announced: the previous session's pair must not take this one's first entry
            await close_series(uid, key, ch, "объявлена новая сессия")
            if cur.get("log_id"):
                await close_session_log(cur["log_id"], "объявлена новая сессия")
            upd.update(asset=None, step=0, last_signal_id=None, executed={}, series_reset=False)
        await db.channel_sessions.update_one(key, {"$set": {**key, **upd}}, upsert=True)
        head = f"Старт сессии трейдера в {sp['time']} МСК: время первого входа запомнено, окно сессии открыто"
    else:
        fresh = await new_card_session(uid, sig, sp, s, ch, key, cur) if sp.get("start_card") and sp.get("time") else None
        if fresh:
            wp = {}
        if sp.get("asset"):
            await ensure_pair(uid, sig, ch, alias_asset(sp["asset"]), bool(sp.get("otc")))
            wp.update(asset=alias_asset(sp["asset"]), otc=bool(sp.get("otc")))
        if sp.get("start_card") and sp.get("time") and (wp.get("time"), wp.get("direction")) != (sp["time"], sp["direction"]):
            # another card (new minute or direction): the earlier card's «used»/armed entry must not swallow this one
            for k in ("used", "token", "armed"):
                wp.pop(k, None)
        wp.update(day=day, direction=sp["direction"], warn_id=sig["id"], **({"card": True} if sp.get("start_card") else {}))
        if sp.get("time"):
            wp.update(time=sp["time"], time_src="карточка" if sp.get("start_card") else "предупреждение")
        await db.channel_sessions.update_one(key, {"$set": {**key, "warn_plan": wp, "updated_at": iso()}}, upsert=True)
        head = f"Предупреждение трейдера о входе: {DIR_TXT[sp['direction']]}" + (f" в {sp['time']}" if sp.get("time") else "")
        if fresh:
            head = fresh + " · " + head
    live = await db.channel_sessions.find_one(key, {"_id": 0, "log_id": 1})
    if (live or {}).get("log_id") and sp["type"] != "announce":
        await set_signal(sig["id"], session_id=live["log_id"])
    tail = await arm_warning(uid, sig, s, ch, key)
    note = head + (" · " + tail if tail else "")
    done = await db.signals.find_one({"id": sig["id"]}, {"_id": 0, "status": 1})
    if (done or {}).get("status") in ("executing", "done"):
        return {**sig, "status": done["status"], "note": note}
    await set_signal(sig["id"], status="ignored", parsed={"is_signal": False, "session": sp}, note=note,
                     role="session" if sp["type"] == "announce" else "first_plan")
    return {**sig, "status": "ignored", "note": note, "parsed": {"is_signal": False, "session": sp}}


async def arm_warning(uid: str, sig: dict, s: dict, ch, key: dict, quiet: bool = False) -> str | None:
    """Arm the warned entry once pair + direction + minute are known; otherwise say what is missing (nothing is invented)."""
    sess = await db.channel_sessions.find_one(key, {"_id": 0}) or {}
    wp = sess.get("warn_plan") or {}
    if wp.get("day") != msk_now(s).strftime("%Y%m%d"):
        return None
    asset, otc = (wp["asset"], wp.get("otc")) if wp.get("asset") else (sess.get("asset"), sess.get("otc"))
    if wp.get("used") and wp.get("used") == wp.get("time"):
        # this warning/card has been entered already; an earlier card's «used» never blocks a later card (Goodtrade 01.01 16:07)
        return None if quiet else (f"план входа: {_pair_txt(asset, otc)} {DIR_TXT.get(wp.get('direction'), '')} в {wp['used']} — "
                                   f"вход по этой карточке уже сделан (одна ставка)")
    if quiet and not wp.get("direction") and wp.get("time") and _late_s(s, wp["time"]) > 0:
        return None  # pair after the announced start: nothing planned, nothing to say
    missing = [n for n, v in (("пара", asset), ("направление", wp.get("direction")), ("время", wp.get("time"))) if not v]
    known = ", ".join(x for x in (_pair_txt(asset, otc) if asset else "", DIR_TXT.get(wp.get("direction"), ""),
                                  f"время {wp['time']} ({wp.get('time_src')})" if wp.get("time") else "") if x)
    if missing:
        return (f"план входа: {known or 'ничего'}; не хватает: {', '.join(missing)} — не придумываем, без этого не входим"
                + (" (если трейдер войдёт сам, его вход повторим по истории цен)" if wp.get("direction") and "время" in missing else ""))
    import recon
    if not recon.candle_sync(ch):
        return f"план входа: {known} — канал без входа на закрытии свечи, по предупреждению не входим"
    if asset and sess.get("asset") and asset != sess.get("asset"):
        return f"план входа: {known} — пара сессии уже {sess['asset']}, вход по предупреждению не делаем"
    minute = wp["time"]
    late = _late_s(s, minute)
    mkey = msk_now(s).strftime("%Y%m%d") + minute.replace(":", "")
    if (sess.get("executed") or {}).get(mkey):
        return f"план входа: {known} — на свечу {minute} вход уже есть (одна ставка)"
    if late > -1.5:
        if late <= FIRST_ENTRY_MAX_LAG_S and (wp.get("card") or fresh_session(sess, msk_now(s).strftime("%Y%m%d"))):
            fe = await first_entry_replay(uid, sig, {**sess, "asset": asset, "otc": otc}, key, s, ch, wp["direction"], time.time() - late, late,
                                          "предупреждение трейдера")
            if fe:
                await db.channel_sessions.update_one(key, {"$set": {"warn_plan.used": minute}})
                return f"свеча {minute} уже идёт ({int(late)} с) — на границе не успели, вход трейдера повторён по истории цен"
        return f"план входа: {known} — время {minute} уже прошло, по предупреждению не входим"
    if -late > WARN_AHEAD_MAX_S:
        return f"план входа: {known} — до {minute} больше 3 ч, не планируем"
    sig_key = (asset, bool(otc), wp["direction"], minute)
    if wp.get("token") and tuple(wp.get("armed") or ()) == sig_key:
        return f"план входа: {_pair_txt(asset, otc)} {DIR_TXT[wp['direction']]} в {minute} — уже запланирован"
    token = str(uuid.uuid4())
    await db.channel_sessions.update_one(key, {"$set": {"warn_plan.token": token, "warn_plan.armed": list(sig_key)}})
    asyncio.create_task(run_warned_entry(uid, key, token, s, ch, sig))
    out = (f"план входа: {_pair_txt(asset, otc)} {DIR_TXT[wp['direction']]} в {minute} — вход на границе минуты "
           f"(за {ENTRY_BEFORE_CLOSE_S:g} с до {minute}), Pocket Option и виртуально")
    import series_streak
    stop = await series_streak.stopped(uid, series_streak.key_for(sig.get("channel_id")), sess.get("log_id") or key.get("channel_key"), s)
    if stop:
        out += (f" · ⚠ сейчас действует {stop}: если стоп не сбросить до {minute}, вход будет пропущен. Варианты: сбросить стоп серий (POST /api/series-stats/reset-stop), "
                f"увеличить «Макс. N серий подряд» или 0 = без стопа (настройку бот не меняет)")
    return out


async def run_warned_entry(uid: str, key: dict, token: str, s: dict, ch, origin: dict) -> None:
    sess = await db.channel_sessions.find_one(key, {"_id": 0}) or {}
    wp = sess.get("warn_plan") or {}
    if wp.get("token") != token:
        return
    asset, otc, direction, minute = wp["armed"]
    t_ts = _hm_ts(s, minute)
    await asyncio.sleep(max(0.0, t_ts - WARN_ARM_S - time.time()))
    sess = await db.channel_sessions.find_one(key, {"_id": 0}) or {}
    wp = sess.get("warn_plan") or {}
    if wp.get("token") != token:
        return  # replaced, stopped or the pair changed
    why = None
    if sess.get("asset") and sess["asset"] != asset:
        why = f"пара сессии сменилась на {sess['asset']}"
    elif (sess.get("executed") or {}).get(msk_now(s).strftime("%Y%m%d") + minute.replace(":", "")):
        why = "на эту свечу вход уже есть"
    await db.channel_sessions.update_one(key, {"$set": {"warn_plan.token": None, "warn_plan.used": minute}})
    if why:
        await db.signals.update_one({"id": origin["id"]}, {"$set": {"note": f"{origin.get('note') or 'План входа'} · вход {minute} не сделан: {why}"}})
        return
    if not sess.get("asset"):
        await ensure_pair(uid, origin, ch, asset, otc)
        sess = await db.channel_sessions.find_one(key, {"_id": 0})
    sig = {"id": str(uuid.uuid4()), "user_id": uid, "text": f"[вход по предупреждению трейдера · {minute}] {_pair_txt(asset, otc)} {DIR_TXT[direction]}",
           "channel": origin["channel"], "channel_id": origin["channel_id"], "source": origin["source"], "received_at": iso(), "status": "parsing",
           "parsed": None, "note": "Трейдер заранее предупредил о входе — вход на границе минуты, как по плану", "session_id": sess.get("log_id"),
           "role": "first_entry", "warned_by": wp.get("warn_id")}
    await db.signals.insert_one(dict(sig))
    await session_trade(uid, sig, {**sess, "asset": asset, "otc": otc}, key, direction, False, minute, s, ch, close_at=t_ts, late=_late_s(s, minute))


async def first_entry_shot(uid: str, sig: dict, s: dict, ch, key: dict) -> dict | None:
    """Pair announcement with the trader's screenshot taken at a candle open («EUR/GBP OTC» + chart 16:04:02): his first entry."""
    import recon
    if sig.get("image_status") != "read" or sig.get("source") != "telegram" or not recon.candle_sync(ch) or CLOSED_SHOT_RX.search(str(sig.get("image_excerpt") or "")):
        return None
    ts = shot_entry_ts(sig, s)
    if ts is None:
        return None
    c_open = ts - ts % 60
    late = time.time() - c_open
    if ts - c_open > FIRST_SHOT_INTO_S or late > FIRST_ENTRY_MAX_LAG_S:
        return None
    sess = await db.channel_sessions.find_one(key, {"_id": 0}) or {}
    if not sess.get("asset") or sess.get("executed"):
        return None
    wp = sess.get("warn_plan") or {}
    day = msk_now(s).strftime("%Y%m%d")
    start = wp.get("time") if wp.get("day") == day and wp.get("time_src") == "старт сессии" else None
    if start and ts < _hm_ts(s, start) - 60:
        return None  # a preview of the chart before the announced start, not an entry
    minute = datetime.fromtimestamp(ts, ZoneInfo(s["signal_tz"])).strftime("%H:%M")
    cap = parse_shot_caption(sig.get("text") or "")
    d = cap.get("direction") or sig.get("image_direction")
    src = "подпись/скрин"
    if d not in ("call", "put") and wp.get("day") == day and wp.get("direction") and wp.get("time") in (None, minute) \
            and (not wp.get("asset") or wp["asset"] == sess["asset"]):
        d, src = wp["direction"], "предупреждение трейдера"
    hms = datetime.fromtimestamp(ts, ZoneInfo(s["signal_tz"])).strftime("%H:%M:%S")
    if d not in ("call", "put"):
        await db.channel_sessions.update_one(key, {"$set": {"first_shot": {"sig_id": sig["id"], "ts": ts, "minute": minute, "day": day}}})
        note = (f"Сессия: пара {_pair_txt(sess['asset'], sess.get('otc'))} · скрин трейдера {hms} (начало свечи {minute}, сообщение через {int(late)} с): "
                f"направление на скрине не видно и заранее не объявлено — первый вход не повторяем, направление не придумываем")
        await set_signal(sig["id"], status="ignored", parsed={"is_signal": False, "session": {"type": "pair", "asset": sess["asset"], "otc": sess.get("otc")}},
                         note=note, role="session", first_shot={"ts": ts, "minute": minute, "late_s": round(late, 1)})
        return {**sig, "status": "ignored", "note": note}
    await set_signal(sig["id"], trader_entry={"asset": sess["asset"], "otc": bool(sess.get("otc")), "direction": d, "minute": minute, "day": day,
                                              "overlap": 0, "source": "скрин"})
    return await first_entry_replay(uid, sig, sess, key, s, ch, d, ts, late, f"скрин трейдера {hms} ({src})")


async def first_entry_replay(uid: str, sig: dict, sess: dict, key: dict, s: dict, ch, direction: str, ts: float, late: float, src: str) -> dict | None:
    """The trader's first entry we learnt about after its candle opened: one entry per (pair, direction, minute), repeated virtually
    at the trader's own entry moment from PO price history and closed at his expiry; it starts the plan chain like our own entry."""
    tz = ZoneInfo(s["signal_tz"])
    minute = datetime.fromtimestamp(ts, tz).strftime("%H:%M")
    day = datetime.fromtimestamp(ts, tz).strftime("%Y%m%d")
    mkey = day + minute.replace(":", "")
    claim = await db.channel_sessions.find_one_and_update(
        {**key, f"executed.{mkey}": None},  # one entry per candle: claimed only if no entry of ours/the trader's is recorded on it
        {"$set": {"step": 0, "last_signal_id": sig["id"], "last_open_price": None, "series_reset": False, "last_direction": direction,
                  "last_minute": minute, f"executed.{mkey}": direction, "updated_at": iso(),
                  "first_entry": {"sig_id": sig["id"], "ts": ts, "minute": minute, "direction": direction, "log_id": sess.get("log_id")}}},
        projection={"_id": 0, "log_id": 1}, return_document=ReturnDocument.BEFORE)
    if not claim:
        return None
    po_asset = sess["asset"] + ("_otc" if sess.get("otc") else "")
    p = {"is_signal": True, "asset": sess["asset"], "otc": bool(sess.get("otc")), "direction": direction, "expiry_seconds": 60, "entry_time": None,
         "po_asset": po_asset, "session": True, "first_entry": True, "trader_entry_ts": datetime.fromtimestamp(ts, timezone.utc).isoformat()}
    note = (f"Первый вход трейдера {minute} ({DIR_TXT[direction]}, {src}): учтён по истории цен (опоздание {int(late)} с); "
            f"следующий вход по плану")
    fe = {"trader_entry_ts": p["trader_entry_ts"], "message_lag_s": round(late, 1), "source": FIRST_SRC, "from": src}
    await set_signal(sig["id"], status="executing", parsed=p, note=note, role="first_entry", first_entry=fe)
    asyncio.create_task(run_first_entry(uid, sig["id"], p, s, ch, ts, late))
    return {**sig, "status": "executing", "parsed": p, "note": note}


FIRST_HISTORY_TIMEOUT_S = 12


async def _history(uid: str, po_asset: str, ts: float):
    """real_shadow.history_entry (REAL-account ticks → minute candles → stored PO candles), bounded so the chain never waits on it."""
    from real_shadow import history_entry
    try:
        return await asyncio.wait_for(history_entry(uid, po_asset, ts), FIRST_HISTORY_TIMEOUT_S)
    except Exception as e:  # noqa: BLE001
        log.info("first entry history %s at %s: %s", po_asset, int(ts), type(e).__name__)
        return None, None


async def _price_at(uid: str, po_asset: str, ts: float):
    """PO price at a moment: history (ticks of the REAL account, then minute candles, then stored PO candles) when it is in the past,
    the live PO price when it is now. Never another price source."""
    if time.time() - ts > 2:
        p, src = await _history(uid, po_asset, ts)
        if p is not None:
            return p, src
    p, src = await prices.real_live_price(uid, po_asset)
    if p is None:
        p, src = await prices.live_price(uid, po_asset)
    return (p, f"живая цена ({src})" if p is not None else None)


async def run_first_entry(uid: str, sig_id: str, p: dict, s: dict, ch, ts: float, late: float) -> None:
    open_p, src = await _history(uid, p["po_asset"], ts)
    if open_p is None:
        open_p, live_src = await prices.real_live_price(uid, p["po_asset"])
        if open_p is None:
            open_p, live_src = await prices.live_price(uid, p["po_asset"])
        src = f"истории цен PO нет — живая цена в момент сообщения ({live_src})" if open_p is not None else None
    if open_p is None:
        await set_signal(sig_id, status="skipped", note="Первый вход трейдера: нет цены Pocket Option (ни истории, ни живой) — не повторён")
        return
    payout, pay_src = await prices.payout_now(uid, p["po_asset"])
    ctx = {"uid": uid, "sig_id": sig_id, "channel_id": ch["id"] if ch else None, "channel": ch["title"] if ch else "Ручной тест",
           "vol": None, "mult": float(ch.get("mult", 1.0)) if ch else 1.0}
    opened = datetime.fromtimestamp(ts, timezone.utc).isoformat()
    trades = []
    for st in STRATEGIES:
        acc = await db.virtual_accounts.find_one({"user_id": uid, "strategy": st}, {"_id": 0})
        if not acc:
            continue
        amount = round(min(calc_amount(st, s, acc["balance"], acc["mg_step"]) * ctx["mult"], acc["balance"]), 2)
        if amount < 1:
            continue
        t = {**base_trade(ctx, p, "virtual", st, amount, acc["mg_step"] if st.endswith("_martingale") or st == "martingale" else None),
             "opened_at": opened, "payout": payout, "payout_source": pay_src, "open_price": open_p, "close_price": None, "price_source": src,
             "open_price_source": src, "balance_after": None, "first_entry": True, "trader_entry_ts": opened, "message_lag_s": round(late, 1),
             "source": FIRST_SRC, "virtual_reference_at": opened, "entry_correction_applied": 0.0}
        await db.trades.insert_one(dict(t))
        trades.append(t)
    await first_entry_po(uid, sig_id, p, s, ch, ts, late)
    close_ts = ts + p["expiry_seconds"]
    await asyncio.sleep(max(0.0, close_ts - time.time()))
    close_p, close_src = await _price_at(uid, p["po_asset"], close_ts)
    if close_p is None:
        close_p, close_src = await _history(uid, p["po_asset"], close_ts)
    for t in trades:
        if close_p is None:
            await db.trades.update_one({"id": t["id"]}, {"$set": {"status": "error", "closed_at": iso(), "error": "нет цены закрытия Pocket Option"}})
            continue
        res = outcome(t["direction"], open_p, close_p)
        profit = round(t["amount"] * payout / 100, 2) if res == "win" else (-t["amount"] if res == "loss" else 0.0)
        cur = await db.virtual_accounts.find_one({"user_id": uid, "strategy": t["strategy"]}, {"_id": 0})
        acc = await db.virtual_accounts.find_one_and_update(
            {"user_id": uid, "strategy": t["strategy"]}, {"$inc": {"balance": profit}, "$set": {"mg_step": next_mg_step(cur["mg_step"], res, s["mg_max_steps"], s.get("draw_policy"))}},
            projection={"_id": 0}, return_document=ReturnDocument.AFTER)
        await db.trades.update_one({"id": t["id"]}, {"$set": {
            "close_price": close_p, "close_price_source": close_src, "price_source": f"вход: {src}; выход: {close_src}", "status": "closed",
            "result": res, "profit": profit, "balance_after": round(acc["balance"], 2), "closed_at": datetime.fromtimestamp(close_ts, timezone.utc).isoformat()}})
    if close_p is None:
        await set_signal(sig_id, status="error", note="Первый вход трейдера: нет цены закрытия Pocket Option — результат неизвестен")
        return
    res = outcome(p["direction"], open_p, close_p)
    await set_signal(sig_id, status="done", first_entry_result={"open": open_p, "close": close_p, "result": res, "open_source": src, "close_source": close_src})


async def first_entry_po(uid: str, sig_id: str, p: dict, s: dict, ch, ts: float, late: float) -> str:
    """Pocket Option side of a late first entry: by default none (never mid-candle); with first_entry_late_po a bet on the ACTIVE account
    whose expiry ends with the trader's deal (BinaryOptionsToolsV2 buy/sell take the duration in whole seconds)."""
    on = (ch or {}).get("first_entry_late_po")
    on = s.get("first_entry_late_po") if on is None else on
    remaining = int(ts + p["expiry_seconds"] - time.time())
    if not on:
        note = "PO: не входили — в середине свечи не входим (настройка «first_entry_late_po» выключена)"
    elif late > FIRST_ENTRY_MAX_LAG_S or remaining < FIRST_PO_MIN_EXPIRY_S:
        note = f"PO: не входили — до конца сделки трейдера {remaining} с (< {FIRST_PO_MIN_EXPIRY_S} с) или опоздание {int(late)} с > {FIRST_ENTRY_MAX_LAG_S} с"
    else:
        note = None
    if note:
        await set_signal(sig_id, first_entry_po=note)
        return note
    note = f"PO: ставка на активный счёт с экспирацией {remaining} с (до конца сделки трейдера)"
    await set_signal(sig_id, first_entry_po=note)
    asyncio.create_task(execute(uid, sig_id, {**p, "po_only": True, "fixed_expiry": True, "first_entry_late": True, "expiry_seconds": remaining}, ch))
    return note


async def session_trade(uid, sig, sess, key, direction, overlap, minute, s, ch, expiry=None, trade=True, late=0, close_at=None, entry_time=None,
                        force_expiry=None, amount=None, note=None) -> dict:
    expiry = force_expiry or (s["default_expiry"] if manual(s, ch) else expiry or 60)
    if not trade:
        day = msk_now(s).strftime("%Y%m%d")
        # the trader's entry we did not take: its open = the price we read at that boundary (keeps the next branch decidable)
        bpx = (sess.get("bpx") or {}).get(day + minute.replace(":", ""))
        await db.channel_sessions.update_one(key, {"$set": {"step": sess.get("step", 0) + 1 if overlap else 0, "last_signal_id": None, "last_open_price": bpx,
                                                            "last_direction": direction, "last_minute": minute, "updated_at": iso(),
                                                            f"executed.{day}{minute.replace(':', '')}": direction,
                                                            f"noentry.{day}{minute.replace(':', '')}": True}})
        role = "confirm" if note else "plan"
        note = note or f"План трейдера: сообщение через {int(late)} с после открытия свечи — в эту свечу не входим, вход по плану на закрытии свечи"
        await set_signal(sig["id"], status="ignored", parsed={"is_signal": True, "asset": sess["asset"], "otc": sess["otc"], "direction": direction,
                                                              "po_asset": sess["asset"] + ("_otc" if sess["otc"] else ""), "expiry_seconds": expiry, "session": True},
                         note=note, role=role)
        return {**sig, "status": "ignored", "note": note, "plan_only": True}
    p = {"is_signal": True, "asset": sess["asset"], "otc": sess["otc"], "direction": direction, "expiry_seconds": expiry,
         "entry_time": entry_time, "po_asset": sess["asset"] + ("_otc" if sess["otc"] else ""), "session": True,
         **({"fire_at": close_at - entry_lead(), "close_at": close_at, "candle_entry": True} if close_at else {}), **({"manual_amount": float(amount)} if amount else {})}
    step = 0
    day = msk_now(s).strftime("%Y%m%d")
    import series_streak
    skey, scope = series_streak.key_for(sig.get("channel_id")), sess.get("log_id") or key.get("channel_key")
    if overlap and (sess.get("series_reset") or (sess.get("last_signal_id") and sess.get("step", 0) + 1 > series_cap(s))):
        note = series_over_note(series_cap(s), bool(sess.get("series_reset")))
        if not sess.get("series_reset"):
            asyncio.create_task(reset_series_stake(uid, ch))
            stop = await series_streak.lost(uid, skey, scope, s, sess.get("series_id") or sess.get("last_signal_id"), sig.get("channel") or "")
            if stop:
                note += f"; {stop}"
        await db.channel_sessions.update_one(key, {"$set": {"step": 0, "last_signal_id": None, "last_open_price": None, "series_reset": True,
                                                            "last_direction": direction, "last_minute": minute, "updated_at": iso(),
                                                            f"executed.{day}{minute.replace(':', '')}": direction}})
        await set_signal(sig["id"], status="skipped", parsed=p, note=note)
        return {**sig, "status": "skipped", "note": note}
    if not (overlap and sess.get("last_signal_id")):
        stop = await series_streak.stopped(uid, skey, scope, s)
        if stop:
            await db.channel_sessions.update_one(key, {"$set": {"step": 0, "last_signal_id": None, "last_open_price": None, "series_reset": True,
                                                                "last_direction": direction, "last_minute": minute, "updated_at": iso(),
                                                                f"executed.{day}{minute.replace(':', '')}": direction}})
            await set_signal(sig["id"], status="skipped", parsed=p, note=stop)
            return {**sig, "status": "skipped", "note": stop}
    if overlap and sess.get("last_signal_id"):
        step = sess.get("step", 0) + 1
        p["overlap"] = {"prev_signal_id": sess["last_signal_id"], "multiplier": series_multiplier(s, ch), "depth": step}
        p["series_id"] = sess.get("series_id") or sess["last_signal_id"]
    # Entry scheduled at a later candle open: that candle is the bot's position (plan dedupe + the next plan decide on it)
    entry_minute = datetime.fromtimestamp(close_at + 0.5, ZoneInfo(s["signal_tz"])).strftime("%H:%M") if close_at else minute
    if entry_minute == minute:
        asyncio.create_task(remember_open_price(uid, key, sig["id"], p))
    await db.channel_sessions.update_one(key, {"$set": {"step": step, "last_signal_id": sig["id"], "last_open_price": None, "series_reset": False,
                                                        "series_id": p["series_id"] if p.get("overlap") else sig["id"],
                                                        "last_direction": direction, "last_minute": entry_minute, "updated_at": iso(),
                                                        f"executed.{day}{minute.replace(':', '')}": direction,
                                                        f"executed.{day}{entry_minute.replace(':', '')}": direction}})
    if close_at and late > 5:
        wait_s = max(0, p["fire_at"] - time.time())
        note = f"Вход через {int(wait_s)} с на закрытии свечи (сообщение через {int(late)} с после открытия)"
        await set_signal(sig["id"], status="executing", parsed=p, note=note)
    else:
        await set_signal(sig["id"], status="executing", parsed=p)
    asyncio.create_task(execute(uid, sig["id"], p, ch))
    return {**sig, "status": "executing", "parsed": p}


async def remember_open_price(uid, key, sig_id, p) -> None:
    price, src = await prices.get_price(po_for(uid), p["po_asset"], p["asset"])
    if price is not None and not po_family(src) and not non_po_ok(await get_settings(uid), p["po_asset"]):
        price = None  # a Yahoo quote of an OTC pair cannot be compared with Pocket Option prices
    await db.channel_sessions.update_one({**key, "last_signal_id": sig_id}, {"$set": {"last_open_price": price}})


async def run_plan(uid, key, gen, sp, s, ch, origin) -> None:
    plan_t = plan_time(sp)
    local = msk_now(s)
    if not plan_t:
        # Timeless plan «на следующую свечу» → decide at the close of the trader's current candle
        sess0 = await db.channel_sessions.find_one(key, {"_id": 0})
        if not sess0 or sess0.get("gen") != gen or not sess0.get("last_minute"):
            return
        lh0, lm0 = map(int, sess0["last_minute"].split(":"))
        target = local.replace(hour=lh0, minute=lm0, second=0, microsecond=0) + timedelta(minutes=1)
        if (target - local).total_seconds() < -5:
            target += timedelta(minutes=1)
        plan_t = target.strftime("%H:%M")
    hh, mm = map(int, plan_t.split(":"))
    target = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    wait = (target - local).total_seconds()
    if wait < -20 or wait > 180:
        return
    await asyncio.sleep(max(0, wait) + 0.5)
    sess = await db.channel_sessions.find_one(key, {"_id": 0})
    if not sess or sess.get("gen") != gen or not sess.get("last_open_price"):
        return
    if (sess.get("executed") or {}).get(msk_now(s).strftime("%Y%m%d") + plan_t.replace(":", "")):
        return
    po_asset = sess["asset"] + ("_otc" if sess["otc"] else "")
    now_p, _ = await prices.get_price(po_for(uid), po_asset, sess["asset"])
    if now_p is None:
        return
    won = outcome(sess["last_direction"], sess["last_open_price"], now_p) == "win"
    plan = sp.get("plan_win") if won else sp.get("plan_loss")
    if not plan or plan.get("stop"):
        if not won:
            await db.channel_sessions.update_one(key, {"$set": {"step": 0}})
        return
    text = f"[план {plan_t}] {'вверх' if plan['direction'] == 'call' else 'вниз'}{' · перекрытие' if plan.get('overlap') else ''}"
    sig = {"id": str(uuid.uuid4()), "user_id": uid, "text": text, "channel": origin["channel"], "channel_id": origin["channel_id"],
           "source": origin["source"], "received_at": iso(), "status": "parsing", "parsed": None, "note": "Авто по плану канала",
           "session_id": sess.get("log_id")}
    await db.signals.insert_one(dict(sig))
    await session_trade(uid, sig, sess, key, plan["direction"], bool(plan.get("overlap")), plan_t, s, ch)


_GATES: dict = {}
_GATE_KEY: dict = {}
# Session/plan entries go in at the very end of the previous 1-min candle: the order leaves ENTRY_BEFORE_CLOSE_S before the close,
# always inside ENTRY_WINDOW_S (s before the close) — outside it the candle is skipped rather than entered mid-minute. At DECIDE s
# before the close the current entry's result is read (our PO entry price vs the fresh PO price) and the branch released at once.
ENTRY_BEFORE_CLOSE_S = 0.6
ENTRY_WINDOW_S = (0.5, 1.0)
DECIDE = 0.9
_SEND_LAG: list = []  # recent delays between the planned send moment and the actual send (s)


def entry_lead() -> float:
    """Seconds before the close to start sending: target + the measured internal send delay (capped so the send stays in the window)."""
    lag = sorted(_SEND_LAG[-7:])
    est = lag[len(lag) // 2] if lag else 0.0
    return ENTRY_BEFORE_CLOSE_S + min(max(0.0, est), ENTRY_WINDOW_S[1] - ENTRY_BEFORE_CLOSE_S - 0.1)


def in_entry_window(close_at: float, at: float, late_s: float = 0.0) -> bool:
    """late_s > 0: a broker-decided plan entry (plan_branch_source «broker») may leave up to late_s after the close."""
    lo = -late_s if late_s else ENTRY_WINDOW_S[0]
    return lo - 1e-6 <= close_at - at <= ENTRY_WINDOW_S[1] + 1e-6


def plan_time(sp: dict) -> str | None:
    return (sp.get("plan_win") or {}).get("time") or (sp.get("plan_loss") or {}).get("time")
# PO tick requests often take longer than the 1-s decision window: the trader-candle open is read early (generous timeout)
# and the close price is polled from CLOSE_READ s before the decision, keeping the newest tick.
OPEN_READ, CLOSE_READ = 6.0, 2.5
LATE_ORIGIN = {"$or": [{"status": "skipped"}, {"status": "ignored", "note": {"$regex": "^План трейдера: сообщение через"}}]}


SCALE_TOL = 0.0005


async def bot_trade_for(uid: str, sig_id: str | None, quote_source: str | None = None) -> dict | None:
    """Our own entry on a signal and the price it went in at: the PO deal price, compared in the same quote scale as the fresh price.
    If the PO deal price and the PO quote stream disagree at the entry moment, the stream entry price (taken at the same instant) is used."""
    if not sig_id:
        return None
    if quote_source and quote_source != "pocket":
        matching = await db.trades.find_one({"user_id": uid, "signal_id": sig_id, "kind": "virtual", "shadow": {"$ne": True},
                                             "open_price_source": quote_source, "open_price": {"$ne": None}},
                                            {"_id": 0, "open_price": 1, "direction": 1, "signal_direction": 1})
        if matching:
            return {**matching, "basis": "bot_trade", "price_source": quote_source}
    po_t = await db.trades.find_one({"user_id": uid, "signal_id": sig_id, "kind": "pocket", "status": {"$nin": ["error", "skipped"]},
                                     "po_trade_id": {"$ne": None}, "first_entry_late": {"$ne": True}}, {"_id": 0})
    if po_t:
        deal, stream = po_t.get("po_open_price"), po_t.get("stream_open_price")
        d = po_t.get("signal_direction") or po_t["direction"]
        if deal and stream and abs(deal - stream) / stream > SCALE_TOL:
            return {"open_price": stream, "direction": d, "basis": "po_stream", "price_source": po_t.get("stream_open_source") or "pocket", "scale": {"deal": deal, "stream": stream}}
        if deal and not stream:
            return {"open_price": deal, "direction": d, "basis": "po_deal", "price_source": "pocket-deal"}
        if stream:
            return {"open_price": stream, "direction": d, "basis": "po_entry", "price_source": po_t.get("stream_open_source") or "pocket"}
    for kind in ("virtual", "pocket"):
        t = await db.trades.find_one({"user_id": uid, "signal_id": sig_id, "kind": kind, "shadow": {"$ne": True}, "open_price": {"$ne": None}},
                                     {"_id": 0, "open_price": 1, "direction": 1, "signal_direction": 1, "open_price_source": 1, "price_source": 1})
        if t:
            return {**t, "basis": "bot_trade", "price_source": t.get("open_price_source") or t.get("price_source")}
    return None


async def _prewarm(po, at: float) -> None:
    """Touch the broker connection shortly before a boundary entry so the order goes out without a cold start."""
    await asyncio.sleep(max(0.0, at - time.time()))
    try:
        if po.connected:
            await asyncio.wait_for(po.balance(), 1.5)
    except Exception:
        pass


BACKUP_GRACE = 0.25  # backup quotes cannot delay the entry beyond the closing window


def po_state(po) -> str:
    if not po.connected:
        return "не подключён"
    return "подключён" if getattr(po, "responsive", lambda: True)() else "подключён, но не отвечает (котировки и ставки зависают)"


async def _market_quote(asset: str):
    try:
        return await prices.market_price(asset)
    except Exception as e:
        log.info("backup quote %s: %s", asset, type(e).__name__)
        return None, None


async def _plan_backup(task, until: float):
    try:
        return await asyncio.wait_for(asyncio.shield(task), max(0.05, until + BACKUP_GRACE - time.time()))
    except Exception:
        return None, None


def quote_family(source: str | None) -> str | None:
    if source in ("pocket", "pocket-demo", "pocket-deal"):
        return "demo"
    return source


async def plan_entry_quote(uid: str, po_asset: str, asset: str, market: bool = True):
    """Virtual entry reference: fresh DEMO, then fresh REAL, then (market=True only) the market quote."""
    async def demo():
        return await prices.demo_live_price(uid, po_asset, at=time.time())

    async def real():
        return await prices.real_live_price(uid, po_asset, max_age_s=3, at=time.time())

    sources = {"pocket": demo, "pocket-real": real, **({"yahoo": lambda: _market_quote(asset)} if market else {})}
    for name in sources:
        try:
            quote, src = await asyncio.wait_for(sources[name](), 0.35)
            if quote is not None:
                return quote, src
        except Exception:
            pass
    return None, None


async def _price_until(po, po_asset: str, until: float):
    """Newest PO tick price obtained before `until` (None when PO gives nothing in time)."""
    last = None
    while po.connected and until - time.time() > 0.05:
        _, p, ts = await _candle_now(po, po_asset, int(time.time()) - 3, timeout=until - time.time(), fresh_at=time.time())
        if p is None:
            break
        last, last_ts = p, ts
        await asyncio.sleep(min(0.2, max(0.0, until - time.time() - 0.05)))
    return last if last is not None and -TICK_AHEAD_S <= until - last_ts <= 3 else None


async def pending_plan_signal(uid: str, chat_id) -> dict | None:
    """The upcoming plan entry for this channel: newest executing signal with an undecided gate."""
    key = {"user_id": uid, "channel_id": chat_id, "status": "executing", "parsed.candle_entry": True}
    rows = await db.signals.find(key, {"_id": 0}).sort("received_at", -1).limit(5).to_list(5)
    for r in rows:
        gid = (r.get("parsed") or {}).get("gate_id")
        if gid and gid in _GATES and not _GATES[gid].done():
            return r
    return None


async def plan_override(uid: str, chat_id, action: str, direction: str | None = None) -> dict:
    """Force or cancel the upcoming plan entry before the 1-s decision window."""
    sig = await pending_plan_signal(uid, chat_id)
    if not sig:
        return {"ok": False, "error": "Запланированного входа по плану нет"}
    gid = sig["parsed"]["gate_id"]
    fut = _GATES[gid]
    if action == "cancel":
        fut.set_result(None)
        await set_signal(sig["id"], status="skipped", note="Отменено вручную до окна входа")
        return {"ok": True, "action": "cancel", "signal_id": sig["id"]}
    if direction not in ("call", "put"):
        return {"ok": False, "error": "Укажите направление: call или put"}
    fut.set_result({"direction": direction})
    await set_signal(sig["id"], parsed={**sig["parsed"], "direction": direction, "resolved": True, "manual_force": True},
                     note=f"Направление задано вручную: {'покупка' if direction == 'call' else 'продажа'}")
    return {"ok": True, "action": "force", "signal_id": sig["id"], "direction": direction}


async def start_session_trade(uid: str, chat_id, direction: str, asset: str | None = None, entry_time: str | None = None,
                              expiry_seconds: int | None = None, amount: float | None = None, otc: bool | None = None) -> dict:
    """Manual launch of the session's first trade: the trader hasn't posted an entry yet."""
    s = await get_settings(uid)
    ch = channel_meta(s, chat_id)
    s = effective(s, ch)
    key = {"user_id": uid, "channel_key": str((ch or {}).get("merge_with") or chat_id)}
    sess = await db.channel_sessions.find_one(key, {"_id": 0})
    if not sess or not sess.get("asset"):
        return {"ok": False, "error": "Сессия не активна: пара ещё не объявлена этим каналом"}
    if asset:
        a = alias_asset(asset)
        if not known_asset(a):
            return {"ok": False, "error": f"Неизвестный актив «{a}»"}
        is_otc = otc if otc is not None else bool(re.search(r"OTC|ОТС", asset, re.I)) or bool(sess.get("otc"))
        if a != sess.get("asset") or is_otc != sess.get("otc"):
            await db.channel_sessions.update_one(key, {"$set": {"asset": a, "otc": is_otc, "updated_at": iso()}})
            sess = {**sess, "asset": a, "otc": is_otc}
    elif otc is not None and otc != bool(sess.get("otc")):
        await db.channel_sessions.update_one(key, {"$set": {"otc": otc, "updated_at": iso()}})
        sess = {**sess, "otc": otc}
    if entry_time:
        hh, mm = map(int, entry_time.split(":"))
        entry_time = f"{hh:02d}:{mm:02d}"
        minute = entry_time
    else:
        minute = msk_now(s).strftime("%H:%M")
    mkey = msk_now(s).strftime("%Y%m%d") + minute.replace(":", "")
    if (sess.get("executed") or {}).get(mkey):
        return {"ok": False, "error": "На эту свечу вход уже исполнен"}
    sig = {"id": str(uuid.uuid4()), "user_id": uid, "text": "[ручной запуск 1-й сделки сессии]", "channel": ch["title"] if ch else str(chat_id),
           "channel_id": chat_id, "source": "manual", "received_at": iso(), "status": "parsing", "parsed": None, "note": ""}
    await db.signals.insert_one(dict(sig))
    r = await session_trade(uid, sig, sess, key, direction, False, minute, s, ch, entry_time=entry_time,
                            force_expiry=expiry_seconds, amount=amount)
    return {"ok": True, "status": r.get("status"), "signal_id": sig["id"], "note": r.get("note", "")}


def _late_s(s: dict, hhmm) -> float:
    t = msk_now(s)
    if not hhmm:
        return t.second + t.microsecond / 1e6
    hh, mm = map(int, hhmm.split(":"))
    st = t.replace(hour=hh, minute=mm, second=0, microsecond=0)
    d = (t - st).total_seconds()
    return d + 86400 if d < -43200 else d


TICK_AHEAD_S = 2.0  # a tick may carry a time up to this much after the moment its request was sent (request latency)


async def _candle_now(po, po_asset: str, m_ts: int, timeout: float = 3.0, fresh_at: float | None = None):
    """(open of the 1-min candle starting at m_ts, latest price) from PO per-second ticks."""
    for sym in (po_asset,) + ((po_asset + "_otc",) if not po_asset.endswith("_otc") else ()):
        try:
            tk = await asyncio.wait_for(po.client.ticks(sym, int(time.time() - m_ts) + 5), timeout)
        except Exception:
            continue
        # fresh = at most 3 s older than the request; a tick that arrived while the request was in flight is newer, not stale
        if tk and fresh_at is not None and not -TICK_AHEAD_S <= fresh_at - float(tk[-1][0]) <= 3:
            continue
        if tk:
            op = next((float(p) for ts, p in tk if int(ts) >= m_ts), None)
            result = (op, float(tk[-1][1]))
            return (*result, float(tk[-1][0])) if fresh_at is not None else result
    return (None, None, None) if fresh_at is not None else (None, None)


def apply_channel_direction(p: dict) -> None:
    if p.get("channel_reversed"):
        original = p.setdefault("signal_direction", p["direction"])
        p["direction"] = {"call": "put", "put": "call"}[original]


async def gate_branch(p: dict) -> bool:
    """Candle-close plan entries: wait for the branch decided at the candle close; False = this branch is not traded."""
    fut = _GATES.get(p.get("gate_id"))
    if not fut:
        return True
    br = await asyncio.shield(fut)
    if br is None:
        return False
    if not p.get("resolved"):
        p.update(br, resolved=True)
        apply_channel_direction(p)
        if not br.get("overlap"):
            p.pop("overlap", None)
    return True


async def _vol_until(ctx: dict, p: dict):
    """Candle-close entries never wait for volatility past the entry moment."""
    if not p.get("fire_at"):
        return await ctx["vol_task"]
    try:
        return await asyncio.wait_for(asyncio.shield(ctx["vol_task"]), max(0.05, p["fire_at"] - time.time() - 2))
    except asyncio.TimeoutError:
        return None


async def snap_check(uid: str, ch: dict, p: dict):
    import snap
    if p.get("fire_at"):
        await asyncio.sleep(max(0.0, p["fire_at"] - 9 - time.time()))
    lim = (p["fire_at"] - time.time() - 1) if p.get("fire_at") else 12
    try:
        return await asyncio.wait_for(snap.gate(uid, ch, p), max(1.0, lim))
    except Exception as e:
        log.info("snap gate: %s", type(e).__name__)
        return None


async def fire_wait(p: dict) -> None:
    if p.get("fire_at"):
        await asyncio.sleep(max(0.0, p["fire_at"] - time.time()))


async def run_plan_candle(uid, key, gen, sp, s, ch, origin) -> None:
    """Plan «если зайдёт — X, если нет — перекрытие Y»: decide by the trader's candle and enter in the last part of the closing second."""
    pw, pl = sp.get("plan_win"), sp.get("plan_loss")
    plan_t = plan_time(sp)
    local = msk_now(s)
    if plan_t:
        hh, mm = map(int, plan_t.split(":"))
        target = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        wait = (target - local).total_seconds()
        if wait < 1.5 or wait > 1800:
            return
        await asyncio.sleep(max(0, wait - 10))
        sess = await db.channel_sessions.find_one(key, {"_id": 0})
        if not sess or sess.get("gen") != gen:
            return
    else:
        # Timeless plan «на следующую свечу»: enter at the close of the trader's current candle
        sess = await db.channel_sessions.find_one(key, {"_id": 0})
        if not sess or sess.get("gen") != gen or not sess.get("last_minute"):
            return
        lh0, lm0 = map(int, sess["last_minute"].split(":"))
        target = local.replace(hour=lh0, minute=lm0, second=0, microsecond=0) + timedelta(minutes=1)
        if (target - local).total_seconds() < -5:
            target += timedelta(minutes=1)  # candle just closed → aim at the next one
        wait = (target - local).total_seconds()
        if wait < 1.5 or wait > 1800:
            return
        await asyncio.sleep(max(0, wait - 10))
        sess = await db.channel_sessions.find_one(key, {"_id": 0})
        if not sess or sess.get("gen") != gen:
            return
        plan_t = target.strftime("%H:%M")
    day = msk_now(s).strftime("%Y%m%d")
    if (sess.get("executed") or {}).get(day + plan_t.replace(":", "")):
        return
    lh, lm = map(int, sess["last_minute"].split(":"))
    m_start = target.replace(hour=lh, minute=lm)
    if m_start > target:
        m_start -= timedelta(days=1)
    t_ts, m_ts = target.timestamp(), int(m_start.timestamp())
    po_asset = sess["asset"] + ("_otc" if sess["otc"] else "")
    pw, pl = sp.get("plan_win"), sp.get("plan_loss")
    dtxt = lambda x: "стоп" if x and x.get("stop") else "нет направления в тексте" if not x or x.get("direction") not in ("call", "put") else (  # noqa: E731
        ("перекрытие " if x.get("overlap") else "") + ("вверх" if x["direction"] == "call" else "вниз"))
    sig = {"id": str(uuid.uuid4()), "user_id": uid, "text": f"[план {plan_t} · на закрытии свечи] зайдёт → {dtxt(pw)}, не зайдёт → {dtxt(pl)}",
           "channel": origin["channel"], "channel_id": origin["channel_id"], "source": origin["source"], "received_at": iso(), "status": "parsing",
           "parsed": None, "note": "Авто по плану канала (вход на закрытии свечи)", "session_id": sess.get("log_id")}
    await db.signals.insert_one(dict(sig))
    expiry = s["default_expiry"] if manual(s, ch) else 60
    base = (pw if pw and not pw.get("stop") else pl) or {}
    p = {"is_signal": True, "asset": sess["asset"], "otc": sess["otc"], "direction": base.get("direction") or "call", "expiry_seconds": expiry,
         "entry_time": None, "po_asset": po_asset, "session": True, "candle_entry": True, "gate_id": sig["id"], "fire_at": t_ts - entry_lead(),
         "close_at": t_ts}
    fut = asyncio.get_running_loop().create_future()
    _GATES[sig["id"]] = fut
    _GATE_KEY[sig["id"]] = key["channel_key"]
    await set_signal(sig["id"], status="executing", parsed=p)
    asyncio.create_task(execute(uid, sig["id"], p, ch))
    po = po_for(uid)
    opening = asyncio.create_task(_candle_now(po, po_asset, m_ts, timeout=OPEN_READ)) if po.connected else None
    asyncio.create_task(_prewarm(po, t_ts - 2.5))
    br = None
    try:
        # The branch is decided DECIDE s before the close, the entry is sent ENTRY_BEFORE_CLOSE_S before it without waiting
        until = t_ts - DECIDE
        await asyncio.sleep(max(0, until - CLOSE_READ - time.time()))
        # Pre-fetch both fallbacks without spending the decision/entry window on a silent socket.
        real_backup = asyncio.ensure_future(prices.real_live_price(uid, po_asset, max_age_s=3, at=until))
        market_ok = non_po_ok(s, po_asset)  # OTC: only Pocket Option quotes decide a branch (Yahoo is another market)
        market_backup = asyncio.ensure_future(_market_quote(sess["asset"]) if market_ok else asyncio.sleep(0, result=(None, None)))
        cur = await _price_until(po, po_asset, until) if po.connected else None
        cur_src = ("pocket" if po.account == "demo" else "pocket-real") if cur is not None else None
        demo_why = None if cur is not None else f"{'DEMO' if po.account == 'demo' else 'основной счёт'} не дал свежую котировку (нет тика или тик старше 3 с)"
        op = None
        if opening:
            try:
                op, _ = await asyncio.wait_for(asyncio.shield(opening), max(0.05, until - time.time()))
            except Exception:
                op = None
        trader_dir, basis = sess["last_direction"], "trader_candle"
        ref_sid = (await db.channel_sessions.find_one(key, {"_id": 0, "last_signal_id": 1}) or {}).get("last_signal_id")
        if cur is None:
            cur, cur_src = await _plan_backup(real_backup, until)
            if cur_src != "pocket-real":
                cur, cur_src = None, None
        if cur is None:
            cur, cur_src = await _plan_backup(market_backup, until)
        for task in (real_backup, market_backup):
            if not task.done():
                task.cancel()
        ref = await bot_trade_for(uid, ref_sid, cur_src)
        scale = None
        ref_why = None
        if ref and cur is not None and po_family(ref.get("price_source")) != po_family(cur_src) and not market_ok:
            # the previous entry was priced by another quote family (e.g. Yahoo vs Pocket Option): its result cannot be read this way
            ref_why = f"цена входа прошлой сделки из источника {ref.get('price_source')}, котировка решения {cur_src} — сравнивать нельзя"
            ref, op = None, None
        if ref:
            # Compare the previous entry in the selected quote family when its virtual price was recorded there.
            op, trader_dir, basis = ref["open_price"], ref.get("signal_direction") or ref["direction"], ref["basis"]
            scale = ref.get("scale")
        if op is None and not ref_why:
            op = sess.get("last_open_price")
        if cur is not None:
            # the price at this boundary = the open of the trader's next entry: if we skip it, the next decision still has its entry price
            # (Motor returns a Future, not a coroutine: ensure_future, never create_task — create_task raised and killed every overlap)
            asyncio.ensure_future(db.channel_sessions.update_one(key, {"$set": {f"bpx.{day}{plan_t.replace(':', '')}": cur}}))
        if op is None or cur is None:
            why = (f"цена входа {'есть' if op is not None else 'нет'}, текущая цена {'есть' if cur is not None else 'нет'}, "
                   f"{demo_why}; REAL не дал свежую котировку; Pocket Option {po_state(po)}"
                   + (f"; {ref_why}" if ref_why else "") + (f"; {NO_PO_OTC} (Yahoo для OTC не используется)" if cur is None and not market_ok else ""))
            if cur is None and not market_ok:
                asyncio.ensure_future(no_po_quote_alert(uid, po_asset, f"решение по плану {plan_t}"))
            log.warning("plan entry %s skipped, no price at the decision: %s", sig["id"], why)
            await set_signal(sig["id"], status="skipped", decide={"open": op, "price": cur, "branch": None, "at": iso(), "why": why},
                             note=f"Нет цены в момент решения (за {DECIDE:g} с до закрытия свечи) — результат прошлого входа неизвестен, "
                                  f"направление не угадываем, вход пропущен ({why})")
            return
        color = candle_color(op, cur)
        won = entry_won(trader_dir, color)
        quote_note = f"котировка решения: {cur_src}" + (f"; {demo_why}" if demo_why else "") + (
            "; REAL не дал свежую котировку" if demo_why and cur_src != "pocket-real" else "")
        reference_source = ref.get("price_source") if ref else None
        if reference_source and quote_family(reference_source) != quote_family(cur_src):
            quote_note += f"; источник цены прошлого входа: {reference_source} (отличается)"
        dec = {"open": op, "price": cur, "trader_dir": trader_dir, "color": color, "branch": "win" if won else "loss", "basis": basis, "at": iso(),
               "price_source": cur_src, "quote_reason": quote_note, **({"scale_mismatch": scale} if scale else {}),
               "decision_price": cur, "decision_source": cur_src, "decision_result": "win" if won else ("doji" if color == "doji" else "loss"),
               "decided_leg": ref_sid}
        if ref_sid:
            # the leg this decision closes settles with exactly this price and result (virtual accounts and REAL-сверка)
            register_decision(ref_sid, cur, cur_src, op, trader_dir, won, color, sig["id"])
        if color == "doji":
            log.info("plan entry %s: doji (entry %s = price %s) — previous entry counted as not won", sig["id"], op, cur)
            dec["doji"] = True
        if ref:
            asyncio.create_task(record_result_read(uid, ref_sid, {"price": cur, "open": op, "direction": trader_dir, "color": color, "won": won, "at": iso(),
                                                                   "plan_signal_id": sig["id"]}))
        draw = color == "doji"
        res_txt = f"свеча {COLOR_RU[color]} → прошлый вход {'в плюс' if won else 'ничья (возврат ставки)' if draw and draw_refunds(s) else 'в минус'}"
        res_txt += f" (решение: {'зайдёт' if won else 'не зайдёт'} по {cur_src} {cur}; {quote_note})"
        if plan_branch.source(s) == "broker":
            won, draw, res_txt = await broker_branch(uid, ref_sid, t_ts, dec, won, draw, res_txt, s)
        cur_s = await db.channel_sessions.find_one(key, {"_id": 0})
        if fut.done():
            return  # cancelled by close_series (pair change / session end), the reason is already on the row
        if (cur_s or {}).get("gen") != gen:
            await set_signal(sig["id"], status="skipped", decide=dec, note=f"Вход по плану отменён: серия закрыта (смена пары/конец сессии/стоп); {quote_note}")
            return
        cap, depth = series_cap(s), int(cur_s.get("step") or 0)
        dec.update(series_cap=cap, series_leg_closed=depth)
        if draw and draw_refunds(s) and not cur_s.get("series_reset"):
            await _draw_repeat(uid, key, sig, fut, dec, cur_s, origin, day, plan_t, trader_dir, depth, res_txt, quote_note, s, ch)
            return
        over = not won and depth >= cap and not cur_s.get("series_reset")
        if won or over:
            # Series over (win, or the last allowed overlap lost): reset before the branch is released, the entry at this boundary
            # fires before the previous trade settles, and a new trade must already take the base stake
            await reset_series_stake(uid, ch)
        import series_streak
        skey, scope = series_streak.key_for(origin["channel_id"]), sess.get("log_id") or key.get("channel_key")
        stop_note = None
        if won and not cur_s.get("series_reset"):
            await series_streak.won(uid, skey, scope, cur_s.get("series_id") or cur_s.get("last_signal_id"))
        elif over:
            # «Макс. N серий подряд» (max_overlaps) counts fully lost series in a row (not the overlaps inside one series)
            stop_note = await series_streak.lost(uid, skey, scope, s, cur_s.get("series_id") or cur_s.get("last_signal_id"), origin.get("channel") or "")
        plan = pw if won else pl
        branch_ru = "если зайдёт" if won else "если не зайдёт"
        if plan and plan.get("stop"):
            if not won:
                await db.channel_sessions.update_one(key, {"$set": {"step": 0, "series_reset": False}})
            await set_signal(sig["id"], status="ignored", decide=dec, note=f"{res_txt.capitalize()} — по плану («{branch_ru}» — стоп) вход не нужен")
            await db.signals.update_one({"id": origin["id"], **LATE_ORIGIN}, {"$set": {"note": f"Эта свеча пропущена → в {plan_t} по плану вход не нужен ({res_txt})"}})
            return
        if not plan or plan.get("direction") not in ("call", "put"):
            gap = (sp.get("branch_gap") or {}).get("win" if won else "loss")
            if not won:
                await db.channel_sessions.update_one(key, {"$set": {"step": 0, "series_reset": False}})
            await set_signal(sig["id"], status="skipped", decide={**dec, "missing_branch": "win" if won else "loss"},
                             note=f"{res_txt.capitalize()} — в тексте плана нет направления для ветки «{branch_ru}»"
                                  f"{f' ({gap})' if gap else ''}: направление не придумываем, вход пропущен")
            await db.signals.update_one({"id": origin["id"], **LATE_ORIGIN}, {"$set": {"note": f"Эта свеча пропущена → в {plan_t} вход пропущен: в плане нет направления «{branch_ru}» ({res_txt})"}})
            return
        step = 0
        if plan.get("overlap"):
            if over or cur_s.get("series_reset") or depth + 1 > cap:
                # Series over (the last allowed overlap did not win): no further overlap of it; the next new trade starts from the base stake
                await db.channel_sessions.update_one(key, {"$set": {"step": 0, "last_signal_id": None, "last_open_price": None, "series_reset": True,
                                                                    "last_direction": plan["direction"], "last_minute": plan_t, "updated_at": iso(),
                                                                    f"executed.{day}{plan_t.replace(':', '')}": plan["direction"]}})
                await set_signal(sig["id"], status="skipped", decide={**dec, "series_over": True, **({"series_stop": stop_note} if stop_note else {})},
                                 note=f"{res_txt.capitalize()} — {series_over_note(cap, bool(cur_s.get('series_reset')) and not over)}"
                                      + (f"; {stop_note}" if stop_note else ""))
                return
            step = depth + 1 if cur_s.get("last_signal_id") else 0
        if not step:
            stop = stop_note or await series_streak.stopped(uid, skey, scope, s)
            if stop:
                # a new series may not start: N fully lost series in a row (the field «Макс. N серий подряд»)
                await db.channel_sessions.update_one(key, {"$set": {"step": 0, "last_signal_id": None, "last_open_price": None, "series_reset": True,
                                                                    "last_direction": plan["direction"], "last_minute": plan_t, "updated_at": iso(),
                                                                    f"executed.{day}{plan_t.replace(':', '')}": plan["direction"]}})
                await set_signal(sig["id"], status="skipped", decide={**dec, "series_stop": stop}, note=f"{res_txt.capitalize()} — {stop}")
                return
        mult = series_multiplier(s, ch)
        series_id = (cur_s.get("series_id") or cur_s["last_signal_id"]) if plan.get("overlap") and cur_s.get("last_signal_id") else sig["id"]
        dec.update(series_leg=step, stake_step=step, series_id=series_id, **({"multiplier": mult} if step else {}))
        leg_txt = f"перекрытие №{step} ×{mult:g}" if step else "новая сделка, базовая ставка"
        br = {"direction": plan["direction"], "stream_open": cur, "stream_open_source": cur_src, "series_id": series_id,
              "decision_quote_note": f"решение: {'зайдёт' if won else 'не зайдёт'} по {dec_by(dec, cur_src, cur)} → {leg_txt}; {quote_note}",
              **late_entry(dec), **({"overlap": {"prev_signal_id": cur_s["last_signal_id"], "multiplier": mult, "depth": step}}
                 if plan.get("overlap") and cur_s.get("last_signal_id") else {})}
        if not fut.done():
            fut.set_result(br)  # release the waiting trade FIRST — bookkeeping must not delay the entry
        await db.channel_sessions.update_one(key, {"$set": {"step": step, "last_signal_id": sig["id"], "last_open_price": None, "last_direction": plan["direction"],
                                                            "series_reset": False, "last_minute": plan_t, "updated_at": iso(), "series_id": series_id,
                                                            f"executed.{day}{plan_t.replace(':', '')}": plan["direction"]}})
        if origin.get("id"):
            await db.signals.update_one({"id": origin["id"], **LATE_ORIGIN}, {"$set": {"note": (
                f"Эта свеча пропущена (сообщение поздно) → вход по плану в {plan_t}: {'продажа' if plan['direction'] == 'put' else 'покупка'} ({res_txt})")}})
        await db.signals.update_one({"id": sig["id"]}, {"$set": {"decide": dec, "parsed.direction": plan["direction"],
                                                                 **({"parsed.overlap": br["overlap"]} if br.get("overlap") else {}),
                                                                 "note": f"Авто по плану канала: {res_txt}, ветка «{branch_ru}» → "
                                                                         f"{'перекрытие №' + str(step) + ' ' if br.get('overlap') else ''}{'вверх' if plan['direction'] == 'call' else 'вниз'}"}})
    finally:
        if not fut.done():
            fut.set_result(br)
        if opening and not opening.done():
            opening.cancel()
        asyncio.get_running_loop().call_later(180, _GATES.pop, sig["id"], None)
        asyncio.get_running_loop().call_later(180, _GATE_KEY.pop, sig["id"], None)


COLOR_RU = {"green": "зелёная", "red": "красная", "doji": "доджи (открытие = закрытие, не плюс)"}


async def broker_branch(uid, ref_sid, close_at, dec, won, draw, res_txt, s):
    """plan_branch_source «broker»: the branch follows the broker's result of the previous leg's PO deal (DEMO/REAL); without it
    in time (plan_branch.wait_result) the quote decision stays, with a note. The quote decision is kept on the row for comparison."""
    got = await plan_branch.wait_result(db, uid, ref_sid, close_at, time.time)
    dec["branch_broker"] = got
    if got.get("waited_s"):
        dec["entry_late_s"] = plan_branch.ENTRY_LATEST_S  # the entry waited past its usual moment: it may leave up to :00.5
    if got["state"] != "result":
        why = plan_branch.fallback_note(got)
        dec.update(branch_source="quote", branch_fallback=why)
        return won, draw, f"{res_txt}; {why}"
    quote_res = dec["decision_result"]
    res = got["result"]
    won, draw = res == "win", res == "draw"
    dec.update(branch_source="broker", branch="win" if won else "loss", broker_result=res, quote_result=quote_res,
               broker_vs_quote="совпадает" if ("draw" if quote_res == "doji" else quote_res) == res else "расходится")
    acc = plan_branch.ACCOUNT_RU.get(got.get("account"), got.get("account") or "PO")
    txt = (f"итог брокера PO {acc}: {plan_branch.RESULT_RU[res]} → прошлый вход "
           f"{'в плюс' if won else 'ничья (возврат ставки)' if draw and draw_refunds(s) else 'в минус'} "
           f"(ветка по итогу брокера, пришёл {got['at_after_close_s']:+.2f} с от закрытия свечи; котировка {dec.get('price_source')} "
           f"{dec.get('price')}: {dec.get('decision_result')} — {dec['broker_vs_quote']})")
    return won, draw, txt


def dec_by(dec: dict, cur_src, cur) -> str:
    """What picked the branch, for the signal's final note (plan_branch_source «broker»: the broker's result or the fallback reason)."""
    if dec.get("branch_source") == "broker":
        got = dec["branch_broker"]
        return (f"итогу брокера PO {plan_branch.ACCOUNT_RU.get(got.get('account'), 'PO')} ({plan_branch.RESULT_RU[dec['broker_result']]}, "
                f"{got['at_after_close_s']:+.2f} с от закрытия свечи; котировка {cur_src} {cur}: {dec['quote_result']} — {dec['broker_vs_quote']})")
    if dec.get("branch_fallback"):
        return f"{cur_src} {cur} ({dec['branch_fallback']})"
    return f"{cur_src} {cur}"


def late_entry(dec: dict) -> dict:
    return {"entry_late_s": dec["entry_late_s"]} if dec.get("entry_late_s") else {}


async def _draw_repeat(uid, key, sig, fut, dec, cur_s, origin, day, plan_t, trader_dir, depth, res_txt, quote_note, s, ch) -> None:
    """draw_policy «refund_same_step»: the drawn leg is refunded (profit 0) and repeated at this boundary — same direction, same
    stake step (an overlap leg keeps its depth with multiplier ×1 = the same stake), the series neither advances nor ends."""
    if trader_dir not in ("call", "put"):
        await set_signal(sig["id"], status="skipped", decide={**dec, "draw": True}, note=f"{res_txt.capitalize()} — ничья (возврат ставки), "
                         "направление прошлого входа неизвестно: вход не повторяем")
        return
    prev = cur_s.get("last_signal_id")
    series_id = cur_s.get("series_id") or prev or sig["id"]
    overlap = {"prev_signal_id": prev, "multiplier": 1.0, "depth": depth, "repeat_after_draw": True} if depth and prev else None
    dec.update(draw=True, draw_policy="refund_same_step", series_leg=depth, stake_step=depth, series_id=series_id)
    leg_txt = f"повтор перекрытия №{depth} той же ставкой" if overlap else "повтор входа базовой ставкой"
    br = {"direction": trader_dir, "stream_open": dec.get("price"), "stream_open_source": dec.get("price_source"), "series_id": series_id,
          "decision_quote_note": f"решение: ничья по {dec_by(dec, dec.get('price_source'), dec.get('price'))} → {leg_txt}; {quote_note}",
          **late_entry(dec), **({"overlap": overlap} if overlap else {})}
    if not fut.done():
        fut.set_result(br)
    await db.channel_sessions.update_one(key, {"$set": {"step": depth, "last_signal_id": sig["id"], "last_open_price": None, "last_direction": trader_dir,
                                                        "series_reset": False, "last_minute": plan_t, "updated_at": iso(), "series_id": series_id,
                                                        f"executed.{day}{plan_t.replace(':', '')}": trader_dir}})
    dir_ru = "вверх" if trader_dir == "call" else "вниз"
    if origin.get("id"):
        await db.signals.update_one({"id": origin["id"], **LATE_ORIGIN}, {"$set": {"note": (
            f"Эта свеча пропущена (сообщение поздно) → вход по плану в {plan_t}: ничья прошлого входа — {leg_txt} ({dir_ru})")}})
    await db.signals.update_one({"id": sig["id"]}, {"$set": {"decide": dec, "parsed.direction": trader_dir,
                                                             **({"parsed.overlap": overlap} if overlap else {}),
                                                             "note": f"Авто по плану канала: {res_txt}; ничья = возврат ставки (draw_policy refund_same_step) → "
                                                                     f"{leg_txt} {dir_ru}, серия не продвигается"}})


def series_over_note(cap: int, already: bool) -> str:
    if already:
        return f"лимит перекрытий {cap} в серии: серия уже сброшена — перекрытия этой серии не повторяем, ждём новую сделку (базовая ставка)"
    if cap <= 0:
        return "лимит перекрытий 0 в серии: перекрытия выключены — серия проиграна, следующая новая сделка — базовой ставкой"
    return (f"лимит перекрытий {cap} в серии: {cap}-е перекрытие подряд не зашло: серия сброшена (проиграна полностью), "
            f"следующая новая сделка — базовой ставкой без множителей")


async def reset_series_stake(uid: str, ch) -> None:
    """A plan series ended (a win, or its last allowed overlap did not win): the next new trade goes at the base stake (martingale step 0).
    Broker-side steps are reset only on DEMO accounts; real-money stakes keep their own rules."""
    await db.virtual_accounts.update_many({"user_id": uid, "mg_step": {"$ne": 0}}, {"$set": {"mg_step": 0}})
    import poaccounts
    cur = await get_settings(uid)
    acc = poaccounts.route(cur, ch["id"]) if ch else None
    demo = acc.get("account") == "demo" if acc else getattr(po_for(uid), "is_demo", None) is True
    if not demo:
        return
    upd = {}
    if acc:
        await poaccounts.set_step(uid, acc["id"], 0)
    elif cur.get("real_mg_step"):
        upd["real_mg_step"] = 0
    mg_key = f"{acc['id'] if acc else 'main'}:{ch['id']}" if ch else None
    if mg_key and (cur.get("ch_mg_steps") or {}).get(mg_key):
        upd["ch_mg_steps"] = {**cur["ch_mg_steps"], mg_key: 0}
    if upd:
        await update_settings(uid, upd)


async def record_result_read(uid: str, sig_id: str, read: dict) -> None:
    """Keep the price the plan decision read the previous entry's result with; once that entry settles, compare with its real result."""
    q = {"user_id": uid, "signal_id": sig_id, "shadow": {"$ne": True}}
    await db.trades.update_many(q, {"$set": {"result_price": read["price"], "result_read": read}})
    for _ in range(40):
        await asyncio.sleep(5)
        rows = await db.trades.find(q, {"_id": 0, "id": 1, "status": 1, "result": 1, "close_price": 1}).to_list(20)
        if rows and all(r.get("status") != "open" for r in rows):
            break
    for r in rows:
        if r.get("result") not in ("win", "loss", "draw"):
            continue
        match = (r["result"] == "win") == read["won"]
        if not match:
            log.warning("plan result read %s: read %s at %s, settled %s (close %s)", sig_id, "win" if read["won"] else "not win", read["price"], r["result"], r.get("close_price"))
        await db.trades.update_one({"id": r["id"]}, {"$set": {"result_read.settled": r["result"], "result_read.close_price": r.get("close_price"),
                                                              "result_read.match": match}})


_LAST_OPEN: dict = {}
CROSS_DEDUPE = 8


async def video_trade_in_work(uid: str, cid: str, asset: str, direction: str) -> bool:
    assets = [asset, f"{asset}_otc"]
    if await db.trades.find_one({"user_id": uid, "channel_id": cid, "status": "open", "direction": direction,
                                 "asset": {"$in": assets}}, {"_id": 1}):
        return True
    return bool(await db.signals.find_one({"user_id": uid, "channel_id": cid, "status": {"$in": ["waiting", "executing"]},
                                           "parsed.asset": {"$in": assets}, "parsed.direction": direction}, {"_id": 1}))


async def process_voice(uid: str, cid: str, det: dict, ts: float, transcript: str, force: bool = False, origin: str = "voice", more: dict = None) -> list:
    s = await get_settings(uid)
    if not bypass(s, "focus") and await __import__("focus").blocks(uid, cid):
        return []
    ch = channel_meta(s, cid)
    if not ch or not (ch.get(origin) or force):
        return []
    if det["kind"] == "open":
        k = (uid, cid, det["direction"])
        last = _LAST_OPEN.get(k)
        if last and last[1] != origin and ts - last[0] < CROSS_DEDUPE:
            return []
        _LAST_OPEN[k] = (ts, origin)
    key = {"user_id": uid, "channel_key": str(ch.get("merge_with") or cid)}
    extra = {"origin": origin, "transcript": transcript[-300:], **(more or {})}
    out = []
    if det.get("asset"):
        sess = await db.channel_sessions.find_one(key, {"_id": 0, "asset": 1, "otc": 1})
        if not sess or sess.get("asset") != det["asset"] or bool(sess.get("otc")) != bool(det.get("otc")):
            a = det["asset"]
            out.append(await process_signal(uid, f"{a[:3]}/{a[3:]}{' OTC' if det.get('otc') else ''}", cid, captured_at=ts, extra=extra))
    if det["kind"] == "open":
        e = det.get("expiry")
        text = (f"открыл {'перекрытие ' if det.get('overlap') else ''}{'покупку' if det['direction'] == 'call' else 'продажу'}"
                + (f" {e // 60} мин" if e and e % 60 == 0 else f" {e} сек" if e else ""))
        out.append(await process_signal(uid, text, cid, captured_at=ts, extra=extra))
    return out


async def tag_vol_late(uid: str, sig_id: str, ctx: dict, p: dict, s: dict) -> None:
    vol = await ctx["vol_task"]
    th = await volatility.threshold(uid, p["po_asset"], ctx["channel_id"], s["strategy"])
    await db.signals.update_one({"id": sig_id}, {"$set": {"vol": volatility.zone(th, vol), "vol_late": True}})


async def tag_vol(uid: str, sig_id: str, ctx: dict, p: dict, s: dict):
    """Store the pair's volatility zone on the signal; waits at most 3s so fast signals are not delayed."""
    try:
        vol = await asyncio.wait_for(asyncio.shield(ctx["vol_task"]), 4)
    except asyncio.TimeoutError:
        asyncio.create_task(tag_vol_late(uid, sig_id, ctx, p, s))
        return None
    th = await volatility.threshold(uid, p["po_asset"], ctx["channel_id"], s["strategy"])
    z = volatility.zone(th, vol)
    await db.signals.update_one({"id": sig_id}, {"$set": {"vol": z}})
    return z


async def yt_prepare(uid, sig, ch, asset, po_asset, direction, expiry, p_extra=None) -> dict:
    """YouTube voice/chat open: never trades by itself — prepares the pair and waits for the trade on the trader's screen."""
    import prep
    parsed = {"is_signal": False, "asset": asset, "direction": direction, **(p_extra or {})}
    if not ch.get("video"):
        note = "YouTube: без «видео» не торгуем — бот входит только когда трейдер открыл сделку на экране"
        await set_signal(sig["id"], status="ignored", parsed=parsed, note=note)
        return {**sig, "status": "ignored", "note": note}
    x = prep.prepare(uid, ch["id"], asset, po_asset, direction, expiry, sig.get("origin") or "chat")
    x["sig_id"] = sig["id"]
    note = f"Подготовка: {asset} {'↑' if direction == 'call' else '↓'} — жду подтверждения на экране (до 2 мин)"
    await set_signal(sig["id"], status="prepared", parsed=parsed, note=note)
    return {**sig, "status": "prepared", "note": note}


def expiry_override(ch):
    """Per-channel fixed expiry: when switched on it beats every other expiry source."""
    v = (ch or {}).get("exp_override_s")
    return int(v) if (ch or {}).get("exp_override") and v else None


async def otc_stop_block(uid: str, ctx: dict, p: dict, s: dict) -> str | None:
    """Global OTC-volatility stop: when the OTC line on the main chart crosses the level, all trading pauses."""
    stop = await volatility.otc_stop_reason(uid, s)
    if not stop:
        return None
    vol = stop["vol"] or {}
    ctx["otc_vol"] = vol
    asset = vol.get("asset", "OTC")
    return f"Стоп по волатильности OTC ({asset}): σ {stop['value']:.3f} ≥ порога {stop['level']:.3f} — сделка не открыта (ни демо, ни реал)"


async def execute(uid: str, sig_id: str, p: dict, ch) -> None:
    ov = expiry_override(ch)
    if ov and not p.get("fixed_expiry"):
        p["expiry_seconds"], p["expiry_override"] = ov, True
    s = effective(await get_settings(uid), ch)
    hold = await sequential_wait(uid, ch)
    if hold > 0:
        await set_signal(sig_id, status="waiting", note=f"Последовательный приём: жду закрытия предыдущей сделки (~{int(hold)} с)")
        await asyncio.sleep(hold)
        await set_signal(sig_id, note="")
    sg = await db.signals.find_one({"id": sig_id}, {"_id": 0, "origin": 1, "source": 1, "trader_ts": 1, "screen_open": 1, "own_virtual_only": 1, "caption": 1}) or {}
    confirmed = None
    if ch and sg.get("source") == "youtube":
        import prep
        if sg.get("origin") != "video" and not sg.get("caption"):
            await yt_prepare(uid, {"id": sig_id, "origin": sg.get("origin")}, ch, p["asset"], p["po_asset"], p["direction"], p.get("expiry_seconds"))
            return
        confirmed = prep.confirm(uid, ch["id"], p["direction"])
        if confirmed and confirmed.get("sig_id"):
            await set_signal(confirmed["sig_id"], note=f"Подготовка подтверждена экраном через {confirmed['lead_s']} с")
    skip = None if manual(s, ch) else await wait_entry(p.get("entry_time"), s["signal_tz"])
    if skip:
        await set_signal(sig_id, status="skipped", note=skip)
        return
    await set_signal(sig_id, status="executing")
    if confirmed:
        await db.signals.update_one({"id": sig_id}, {"$set": {"prep": confirmed}})
    ctx = {"uid": uid, "sig_id": sig_id, "channel_id": ch["id"] if ch else None, "ch": ch,
           "trader_ts": sg.get("trader_ts"), "screen_open": sg.get("screen_open"),
           "channel": ch["title"] if ch else "Ручной тест", "real_enabled": ((ch.get("real", True) if ch else True) or bypass(s, "channel_pause")) and not sg.get("own_virtual_only"),
           "virtual_only": bool(sg.get("own_virtual_only")),
           "mult": float(ch.get("mult", 1.0)) if ch else 1.0,
           "vol_task": asyncio.create_task(volatility.indicators(po_for(uid), p["po_asset"], p["asset"]))}
    asyncio.create_task(tag_vol(uid, sig_id, ctx, p, s))
    import vol_freeze  # «Заморозка по волатильности» (setting red_skip); never blocks Goodtrade session/plan/series entries
    if await vol_freeze.gate(uid, sig_id, ctx, p, s, ch):
        return
    # Keep parsed input and the trader's session direction unchanged.
    if ch and ch.get("reverse_signal"):
        p = {**p, "channel_reversed": True}
        if not p.get("gate_id") or p.get("resolved"):
            apply_channel_direction(p)
    elif s.get("vol_reverse") and not s.get("vol_stop_otc"):
        over = await volatility.otc_over_level(uid, s)
        if over:
            ov = over["vol"] or {}
            p["direction"] = "put" if p["direction"] == "call" else "call"
            p["vol_reversed"] = True
            await set_signal(sig_id, note=f"Волатильность OTC выше нормы ({ov.get('asset', 'OTC')} σ {over['value']:.3f} ≥ {over['level']:.3f}) — вхожу против сигнала")
    if s.get("vol_stop_otc"):
        stop = await otc_stop_block(uid, ctx, p, s)
        if stop:
            await set_signal(sig_id, status="skipped", vol_skip=True, note=stop)
            return
    if p.get("session"):
        ctx["po_evt"] = asyncio.Event()  # the virtual entry mirrors the PO entry of a session (same moment, same price)
    results = await asyncio.gather(run_virtual(ctx, p, s), _real_then_release(ctx, p, s), return_exceptions=True)
    if p.get("gate_id") and not p.get("resolved"):
        return
    if p.get("po_only"):
        # late first entry on PO: the signal row keeps the virtual (history) entry's status and note
        cur = (await db.signals.find_one({"id": sig_id}, {"_id": 0, "first_entry_po": 1}) or {}).get("first_entry_po") or "PO"
        res = "; ".join(str(r) for r in results if r)
        await set_signal(sig_id, first_entry_po=f"{cur} → {res or 'ставка отправлена'}")
        return
    await sync_virtual_to_broker(uid, sig_id, s)
    notes = [str(r) for r in results if r]
    if p.get("decision_quote_note"):
        notes.insert(0, p["decision_quote_note"])
        entry = await db.trades.find_one({"user_id": uid, "signal_id": sig_id, "kind": "virtual", "shadow": {"$ne": True}},
                                         {"_id": 0, "open_price_source": 1})
        entry_src = (entry or {}).get("open_price_source")
        if entry_src and quote_family(entry_src) != quote_family(p.get("stream_open_source")):
            notes.append(f"источник цены входа: {entry_src} (отличается от решения)")
    reversal = {"channel_reversed": True, "entry_direction": p["direction"]} if p.get("signal_direction") else {}
    await set_signal(sig_id, status="done", note="; ".join(notes), **reversal)
    if s["notify_virtual"]:
        await notify_virtual(uid, sig_id, p)
    es = effective(s, ch)
    if s.get("auto_disable_manual"):
        es = {**es, "auto_disable_wr": s["auto_disable_wr"], "auto_disable_min": s["auto_disable_min"]}
    if ch and es.get("auto_disable_wr"):
        await auto_disable(uid, ch, es)


async def _stream_sample(uid: str, tid: str, p: dict) -> None:
    """PO quote at the entry moment, in the scale the next plan decision reads (the deal feed can differ from the stream)."""
    try:
        price, _ = await asyncio.wait_for(prices.live_price(uid, p["po_asset"]), 3)
    except Exception:
        return
    if price:
        await db.trades.update_one({"id": tid, "stream_open_price": {"$exists": False}}, {"$set": {"stream_open_price": price}})


async def _real_then_release(ctx: dict, p: dict, s: dict):
    try:
        return await run_real(ctx, p, s)
    finally:
        if ctx.get("po_evt"):
            ctx["po_evt"].set()


async def place_any(po, p: dict, amount: float, tid: str) -> str:
    """Pairs that exist on PO only as OTC (e.g. USD/IDR) are placed on their OTC symbol."""
    try:
        return await po.place(p["po_asset"], p["direction"], amount, p["expiry_seconds"])
    except Exception as e:
        if "not found" not in str(e) or p["po_asset"].endswith("_otc"):
            raise
    otc = p["po_asset"] + "_otc"
    trade_id = await po.place(otc, p["direction"], amount, p["expiry_seconds"])
    await db.trades.update_one({"id": tid}, {"$set": {"asset": otc}})
    return trade_id


async def auto_disable(uid: str, ch: dict, s: dict) -> None:
    fresh = await get_settings(uid)
    n = s["auto_disable_min"]
    rows = await db.trades.find({"kind": "virtual", "strategy": "fixed", "channel_id": ch["id"], "user_id": uid, "status": "closed",
                                 "opened_at": {"$gt": fresh.get("force_enable_at") or ""},
                                 "overlap": {"$ne": True}, "result": {"$in": ["win", "loss"]}}, {"_id": 0, "result": 1}).sort("opened_at", -1).limit(n).to_list(n)
    if len(rows) < n:
        return
    wr = sum(1 for r in rows if r["result"] == "win") / n * 100
    if wr >= s["auto_disable_wr"]:
        return
    cur = await get_settings(uid)
    changed = False
    for key in ("tg_channels", "yt_channels", "own_channels"):
        for c in cur.get(key, []):
            if c["id"] == ch["id"] and c.get("real", True):
                c["real"], c["auto_disabled_at"], changed = False, iso(), True
    if changed:
        await update_settings(uid, {"tg_channels": cur["tg_channels"], "yt_channels": cur.get("yt_channels", []), "own_channels": cur.get("own_channels", [])})
        if str(ch["id"]).startswith("own:"):
            await db.own_signals.update_one({"user_id": uid, "id": str(ch["id"])[4:]}, {"$set": {"real": False}})
        await send_tg(uid, f"⛔ Реальные ставки для канала «{ch['title']}» выключены: WR за последние {n} сигналов {wr:.1f}% < {s['auto_disable_wr']}%")


def base_trade(ctx: dict, p: dict, kind: str, strategy: str, amount: float, mg_step) -> dict:
    return {"id": str(uuid.uuid4()), "user_id": ctx["uid"], "signal_id": ctx["sig_id"], "kind": kind,
            "channel_id": ctx["channel_id"], "channel": ctx["channel"], "strategy": strategy,
            **({"signal_direction": p["signal_direction"], "channel_reversed": True} if p.get("signal_direction") else {}),
            "asset": p["po_asset"], "direction": p["direction"], "expiry": p["expiry_seconds"],
            "amount": amount, "mg_step": mg_step, "overlap": bool(p.get("overlap")),
            "status": "open", "result": None, "profit": None, "opened_at": iso(), "closed_at": None, "vol": ctx.get("vol"),
            **({"first_entry": True} if p.get("first_entry") else {}), **({"first_entry_late": True} if p.get("first_entry_late") else {}),
            **series_fields(p, ctx.get("sig_id"))}


async def sync_virtual_to_broker(uid: str, sig_id: str, s: dict) -> None:
    """A settled Pocket trade on the same signal is kept beside the virtual rows (broker_result), never written over them:
    the PO deal went in at its own price and instant, a virtual row's result is read from its own recorded prices
    (01.01 BHDCNY: a REAL deal lost while the rows showed 18.29448 → 18.29583 for a CALL and were rewritten to LOSS)."""
    real = await db.trades.find_one({"user_id": uid, "signal_id": sig_id, "kind": "pocket", "status": "closed",
                                     "result": {"$in": ["win", "loss", "draw"]}}, {"_id": 0, "id": 1, "result": 1, "direction": 1, "account": 1},
                                    sort=[("closed_at", -1)])
    if not real:
        return
    rows = await db.trades.find({"user_id": uid, "signal_id": sig_id, "kind": "virtual", "status": "closed"}, {"_id": 0}).to_list(20)
    import result_repair
    for v in rows:
        differs = v.get("direction") == real["direction"] and v.get("result") != real["result"]
        note = {"broker_result": {"account": real.get("account"), "result": real["result"], "trade_id": real.get("id")}} if differs else {}
        await result_repair.fix_row(v, "sync_virtual_to_broker", note)


async def overlap_amount(uid: str, p: dict, kind: str, strategy, balance: float, base=None, draw_policy=None):
    """Overlap stake from the previous leg's own row (mg_rule.chain_stake): ×multiplier only after its LOSS (or while it is still
    open — the branch decided it); after its WIN the base stake; after a DRAW the same stake (refund_same_step)."""
    q = {"user_id": uid, "signal_id": p["overlap"]["prev_signal_id"], "kind": kind}
    if strategy:
        q["strategy"] = strategy
    prev = await db.trades.find_one(q, {"_id": 0})
    if not prev:
        return None
    res = mg_rule.row_result(prev) if prev.get("status") == "closed" else None
    if res == "win" and base is None:
        base = prev["amount"]
    amount = mg_rule.chain_stake(prev["amount"], res, p["overlap"]["multiplier"], base, draw_policy)
    if res in ("win", "draw"):
        log.info("overlap %s after %s of the previous leg %s: stake %.2f (not ×%s)", p["overlap"].get("prev_signal_id"), res, prev.get("id"),
                 amount, p["overlap"]["multiplier"])
    return round(min(amount, balance), 2)


async def wait_source_trades(uid: str, p: dict, kind: str) -> None:
    for _ in range(15):
        if await db.trades.find_one({"user_id": uid, "signal_id": p["overlap"]["prev_signal_id"], "kind": kind}):
            return
        await asyncio.sleep(1)


async def virtual_close(uid: str, p: dict, t_open: float, open_p, src):
    """Close by whatever is available now: live PO (demo/real) price if the trade opened on PO price,
    else the PO candle history of the trade window (live feed or saved candles), else the market price."""
    if src and src.startswith("pocket"):
        close_p, _ = await prices.live_price(uid, p["po_asset"])
        if close_p is not None:
            return open_p, close_p, src
    sec = t_open % 60
    start = int(t_open - sec) if sec <= 30 else int(t_open - sec + 60)
    end = start + max(60, p["expiry_seconds"])
    for wait in (max(0.0, end - time.time() + 3), 60, 240):
        await asyncio.sleep(wait)
        ho, hc, hsrc = await prices.history_close(uid, p["po_asset"], start, p["expiry_seconds"])
        if ho is not None:
            return ho, hc, hsrc
        if src and src != "история свечей PO" and not src.startswith("pocket"):
            try:
                close_p, _ = await prices.market_price(p["asset"])
                if close_p is not None and open_p is not None:
                    return open_p, close_p, src
            except Exception:
                pass
    return open_p, None, src


async def demo_delay_average(uid: str) -> float:
    rows = await db.trades.find(
        {"user_id": uid, "kind": "pocket", "account": "demo", "status": "closed", "delay.lag_s": {"$exists": True}},
        {"_id": 0, "delay.lag_s": 1},
    ).sort("closed_at", -1).limit(3).to_list(3)
    values = [max(0.0, float(r["delay"]["lag_s"])) for r in rows if isinstance(r.get("delay", {}).get("lag_s"), (int, float))]
    return round(sum(values) / len(values), 1) if values else 0.0


async def run_real_shadow(ctx: dict, p: dict, s: dict, delay_s: float):
    if delay_s:
        await asyncio.sleep(delay_s)
    po = po_for(ctx["uid"])
    if not (po.connected and po.is_demo is False):
        # «DEMO + REAL одновременно»: bets go to DEMO, REAL is tracked virtually through a quotes-only connection
        import recon
        if not s.get("po_dual") or not await recon.real_feed(ctx["uid"]):
            return None
    t_open = time.time()
    open_p, src = await prices.real_live_price(ctx["uid"], p["po_asset"])
    if open_p is None:
        open_p, src = await prices.live_price(ctx["uid"], p["po_asset"])
    if open_p is None:
        return None
    payout, pay_src = await prices.payout_now(ctx["uid"], p["po_asset"])
    amount = round(max(1.0, float(s["fixed_amount"])), 2)
    t = {**base_trade(ctx, p, "virtual", REAL_SHADOW_STRATEGY, amount, None),
         "shadow": True, "shadow_account": "real", "shadow_delay_s": delay_s,
         "payout": payout, "payout_source": pay_src, "open_price": open_p,
         "close_price": None, "price_source": src, "balance_after": None}
    await db.trades.insert_one(dict(t))
    await asyncio.sleep(p["expiry_seconds"])
    close_p, close_src = await prices.real_live_price(ctx["uid"], p["po_asset"])
    if close_p is None:
        close_p, close_src = await prices.live_price(ctx["uid"], p["po_asset"])
    if close_p is None:
        _, close_p, close_src = await virtual_close(ctx["uid"], p, t_open, open_p, src)
    if close_p is None:
        await db.trades.update_one({"id": t["id"]}, {"$set": {"status": "error", "closed_at": iso(), "error": "нет цены закрытия REAL-счёта"}})
        return None
    res = outcome(t["direction"], open_p, close_p)
    profit = round(t["amount"] * payout / 100, 2) if res == "win" else (-t["amount"] if res == "loss" else 0.0)
    await db.trades.update_one({"id": t["id"]}, {"$set": {
        "open_price": open_p, "close_price": close_p, "price_source": close_src or src,
        "status": "closed", "result": res, "profit": profit, "closed_at": iso()}})
    return None


async def run_virtual(ctx: dict, p: dict, s: dict):
    uid = ctx["uid"]
    mirror = None
    if p.get("po_only"):
        return None
    if ctx.get("po_evt"):
        # Session entry: no waiting for volatility (it delayed the virtual entry 10–18 s behind PO); tagged when ready
        vt = ctx["vol_task"]
        ctx["vol"] = vt.result() if vt.done() and not vt.cancelled() and not vt.exception() else None
    else:
        ctx["vol"] = await _vol_until(ctx, p)
    if not await gate_branch(p):
        return None
    if p.get("overlap"):
        await wait_source_trades(uid, p, "virtual")
    await fire_wait(p)
    ctx["non_po_ok"] = non_po_ok(s, p["po_asset"])
    if ctx.get("po_evt"):
        mirror = await po_mirror_entry(ctx, p)
        if mirror.get("skip"):
            return mirror["skip"]
    reference_ts = mirror["t_open"] if mirror else time.time()
    correction = 0.0 if mirror else await virtual_correction_s(uid, ctx.get("ch"))
    applied = correction
    t_open = reference_ts
    open_p, src = (mirror["open_p"], mirror["src"]) if mirror else (None, None)
    if correction > 0:
        await asyncio.sleep(correction)
        t_open = time.time()
    elif correction < 0:
        from real_shadow import history_entry
        open_p, src = await history_entry(uid, p["po_asset"], reference_ts + correction)
        if open_p is not None:
            t_open = reference_ts + correction
        else:
            applied = 0.0  # no historical PO quote: do not claim an earlier entry
    if open_p is None:
        open_p, src = await prices.real_live_price(uid, p["po_asset"]) if applied else (None, None)
        if open_p is None:
            open_p, src = await prices.live_price(uid, p["po_asset"])
        if open_p is None and ctx["non_po_ok"]:
            try:
                open_p, src = await prices.market_price(p["asset"])
            except Exception:
                open_p, src = None, "история свечей PO"
    if open_p is not None and not po_family(src) and not ctx["non_po_ok"]:
        open_p, src = None, None  # a Yahoo/market quote of an OTC pair is another market: never an entry price
    if open_p is None and not ctx["non_po_ok"]:
        asyncio.ensure_future(no_po_quote_alert(uid, p["po_asset"], "виртуальный вход"))
        return f"Виртуально: {NO_PO_OTC} — вход {p['po_asset']} пропущен (Yahoo для OTC не используется, цену не угадываем)"
    series = bool(p.get("session"))
    if series:
        # Goodtrade/twin series leg: the series chain is the only stake source — the first entry at the base stake, an overlap =
        # the previous leg's stake × the channel multiplier. The REAL-сверка starts at the same instant with the same entry.
        ctx["leg_open"] = {"t_open": t_open, "open_p": open_p, "src": src}
        shadow_task = asyncio.create_task(run_real_shadow(ctx, p, s, 0.0))
    payout, pay_src = await prices.payout_now(uid, p["po_asset"])
    trades = []
    for st in STRATEGIES:
        acc = await db.virtual_accounts.find_one({"user_id": uid, "strategy": st}, {"_id": 0})
        if p.get("manual_amount"):
            amount = round(min(p["manual_amount"], acc["balance"]), 2)
        elif p.get("overlap"):
            amount = await overlap_amount(uid, p, "virtual", st, acc["balance"], round(min(calc_amount(st, s, acc["balance"], 0) * ctx["mult"], acc["balance"]), 2),
                                          s.get("draw_policy"))
        else:
            amount = round(min(calc_amount(st, s, acc["balance"], 0 if series else acc["mg_step"]) * ctx["mult"], acc["balance"]), 2)
        if not amount or amount < 1:
            continue
        th = await volatility.threshold(uid, p["po_asset"], ctx["channel_id"], st)
        mg = (int((p.get("overlap") or {}).get("depth") or 0) if series else acc["mg_step"]) if st.endswith("_martingale") or st == "martingale" else None
        t = {**base_trade(ctx, p, "virtual", st, amount, mg),
             "vol_blocked": volatility.blocked_by(th, ctx.get("vol")), "payout": payout, "payout_source": pay_src, "open_price": open_p, "close_price": None, "price_source": src, "balance_after": None,
             "virtual_reference_at": datetime.fromtimestamp(reference_ts, timezone.utc).isoformat(),
             "entry_correction_applied": applied, "open_price_source": src}
        if applied < 0 or mirror:
            t["opened_at"] = datetime.fromtimestamp(t_open, timezone.utc).isoformat()
        if mirror:
            t["mirror_of"] = mirror.get("po_trade")
        await db.trades.insert_one(dict(t))
        trades.append(t)
    if mirror and ctx.get("vol") is None and trades:
        asyncio.create_task(_vol_tag_later(ctx, [t["id"] for t in trades]))
    if not series:
        shadow_task = asyncio.create_task(run_real_shadow(ctx, p, s, await demo_delay_average(uid)))
    if not trades:
        await shadow_task
        return "Виртуально: нет исходных ставок для перекрытия" if p.get("overlap") else None
    await asyncio.sleep(max(0.0, t_open + p["expiry_seconds"] - time.time()) if applied or mirror else p["expiry_seconds"])
    settled = await po_mirror_close(uid, mirror["po_trade"], p["expiry_seconds"]) if mirror and mirror.get("po_trade") else None
    dec = await leg_decision(ctx["sig_id"]) if series else None
    decided = decided_settlement(dec, open_p, src)
    result_source = None
    if settled and settled["close"] is not None:
        # Mirror of a PO deal with its own prices (DEMO deal): the row shows the deal and is read from these prices
        open_p, close_p, src = settled["open"] if settled["open"] is not None else open_p, settled["close"], "pocket-deal"
        decided = None
    elif decided:
        # settle with the very price/result the next-branch decision used (same PO feed, same moment); a REAL deal without
        # prices of its own no longer lends its result to these prices (01.01 BHDCNY CALL 18.29448 → 18.29583 was LOSS)
        open_p, close_p, _ = decided
        src = f"{dec['decision_source']} · решение серии"
    elif settled:
        # a deal without prices and no decision price: nothing to read the row from but the broker — marked on the row
        close_p, result_source = None, "broker"
    else:
        open_p, close_p, src = await (virtual_corrected_close(uid, p, t_open, open_p, src) if applied else virtual_close(uid, p, t_open, open_p, src))
        if close_p is not None and not po_family(src) and not ctx["non_po_ok"]:
            close_p = None  # never record an OTC close from Yahoo
    audit = {k: v for k, v in (dec or {}).items() if k.startswith("decision_")}
    for t in trades:
        broker_row = result_source == "broker" and t["direction"] == settled["direction"]
        if close_p is None and not broker_row:
            await db.trades.update_one({"id": t["id"]}, {"$set": {"status": "error", "closed_at": iso(), "error": "нет цены закрытия: Pocket Option не подключён и свечей в истории нет"}})
            continue
        if broker_row:
            res = settled["result"]
        else:
            res = decided[2] if decided and t["direction"] == dec.get("decision_direction") else outcome(t["direction"], open_p, close_p)
            res = result_guard.checked(t, open_p, close_p, res, "run_virtual")
        profit = result_guard.profit_for(t["amount"], payout, res)
        upd = {"$inc": {"balance": profit}}
        if series:
            pass  # the series chain sets the stake; a Goodtrade/twin leg never moves the account's martingale step
        elif not t["overlap"]:
            acc = await db.virtual_accounts.find_one({"user_id": uid, "strategy": t["strategy"]}, {"_id": 0})
            upd["$set"] = {"mg_step": next_mg_step(acc["mg_step"], res, s["mg_max_steps"], s.get("draw_policy"))}
        elif res == "win" or series_end(p, s):
            upd["$set"] = {"mg_step": 0}
        acc = await db.virtual_accounts.find_one_and_update(
            {"user_id": uid, "strategy": t["strategy"]}, upd, projection={"_id": 0}, return_document=ReturnDocument.AFTER)
        extra = {}
        if broker_row:
            extra["result_source"] = "broker"
        elif settled and settled["result"] != res:
            extra["broker_result"] = {"account": settled.get("account"), "result": settled["result"], "trade_id": settled.get("trade_id")}
        await db.trades.update_one({"id": t["id"]}, {"$set": {
            "open_price": open_p, "close_price": close_p, "price_source": src, "status": "closed", "result": res, "profit": profit,
            "balance_after": round(acc["balance"], 2), "close_price_source": src, "closed_at": iso(), **audit, **extra}})
    await shadow_task
    return None


async def po_mirror_entry(ctx: dict, p: dict) -> dict:
    """Virtual side of a session entry: the same moment and price as the PO order; on its own only if PO did not place."""
    t_fire = time.time()
    live = asyncio.create_task(plan_entry_quote(ctx["uid"], p["po_asset"], p["asset"], market=ctx.get("non_po_ok", True)))

    async def leg_open():
        # the PO price the branch was decided with at this very boundary = the open of this leg (same feed as the next decision)
        if p.get("stream_open") is not None and po_family(p.get("stream_open_source")):
            live.cancel()
            return p["stream_open"], ("pocket-demo" if p.get("stream_open_source") == "pocket" else p["stream_open_source"])
        return await live

    try:
        await asyncio.wait_for(ctx["po_evt"].wait(), 8)
    except asyncio.TimeoutError:
        pass
    e = ctx.get("po_entry")
    if e:
        if e.get("price"):
            live.cancel()
            return {"t_open": e["sent"], "open_p": e["price"], "src": "pocket-deal", "po_trade": e["trade_id"]}
        op, src = await leg_open()
        return {"t_open": e["sent"], "open_p": op, "src": src, "po_trade": e["trade_id"]}
    missed = await db.trades.find_one({"user_id": ctx["uid"], "signal_id": ctx["sig_id"], "kind": "pocket", "error": {"$regex": "не успели в окно"}}, {"_id": 1})
    if missed or (p.get("close_at") and not in_entry_window(p["close_at"], t_fire, p.get("entry_late_s") or 0.0)):
        live.cancel()
        window = (f"до +{p['entry_late_s']:g} с после закрытия свечи (ветка по итогу брокера)" if p.get("entry_late_s")
                  else f"{ENTRY_WINDOW_S[0]:g}–{ENTRY_WINDOW_S[1]:g} с до закрытия свечи")
        return {"skip": f"Виртуально: не успели в окно {window} — свеча пропущена"}
    op, src = await leg_open()
    return {"t_open": t_fire, "open_p": op, "src": src}


async def po_mirror_close(uid: str, trade_id: str, expiry: int) -> dict | None:
    """Settled PO deal the virtual entry mirrors: its open/close prices and the broker's result."""
    for _ in range(int(expiry) + 120):
        t = await db.trades.find_one({"id": trade_id}, {"_id": 0, "status": 1, "result": 1, "open_price": 1, "close_price": 1, "direction": 1, "account": 1})
        if not t or t.get("status") in ("error", "skipped"):
            return None
        if t.get("status") == "closed" and t.get("result") in ("win", "loss", "draw"):
            return {"open": t.get("open_price"), "close": t.get("close_price"), "result": t["result"], "direction": t["direction"],
                    "account": t.get("account"), "trade_id": trade_id}
        await asyncio.sleep(1)
    return None


async def _vol_tag_later(ctx: dict, ids: list) -> None:
    try:
        vol = await asyncio.wait_for(asyncio.shield(ctx["vol_task"]), 60)
    except Exception:
        return
    for st_id in ids:
        await db.trades.update_one({"id": st_id}, {"$set": {"vol": vol}})


async def daily_guard(uid: str, s: dict, acc_id: str = None):
    start = iso(now().replace(hour=0, minute=0, second=0, microsecond=0))
    start = max(start, s.get("limits_reset_at") or start)
    q = {"user_id": uid, "kind": "pocket", "opened_at": {"$gte": start}, "po_acc": acc_id if acc_id else {"$exists": False}}
    if await db.trades.count_documents({**q, "status": {"$ne": "skipped"}}) >= s["max_trades_per_day"]:
        return "достигнут дневной лимит сделок"
    agg = await db.trades.aggregate([{"$match": {**q, "status": "closed"}},
                                     {"$group": {"_id": None, "p": {"$sum": "$profit"}}}]).to_list(1)
    if agg and agg[0]["p"] <= -s["max_daily_loss"]:
        return "достигнут дневной лимит убытка"
    return None


def block_active(s: dict):
    b = s.get("loss_block") or {}
    return b if b.get("until") and b["until"] > iso() else None


async def check_streak(uid: str, ch, s: dict) -> None:
    """N losses in a row on one channel → all channels blocked for loss_block_hours (s = channel's effective settings)."""
    n = s.get("manual_stop_losses") if manual(s, ch) else s.get("max_loss_streak")
    if not ch or not n:
        return
    cur = await get_settings(uid)
    since = dict(cur.get("streak_since") or {})
    rows = await db.trades.find({"user_id": uid, "kind": "pocket", "channel_id": ch["id"], "status": "closed", "opened_at": {"$gt": since.get(str(ch["id"]), "")}},
                                {"_id": 0, "result": 1}).sort("opened_at", -1).to_list(n)
    if len(rows) < n or any(r["result"] != "loss" for r in rows):
        return
    hours = float(s.get("loss_block_hours") or 24)
    t = now()
    since[str(ch["id"])] = iso(t)
    block = {"at": iso(t), "until": iso(t + timedelta(hours=hours)), "hours": hours, "n": n, "channel_id": str(ch["id"]), "title": ch.get("title"), "unlocked": []}
    await update_settings(uid, {"loss_block": block, "streak_since": since})
    await send_tg(uid, f"⛔ Pocket Option: торговля по всем каналам заблокирована на {hours:g} ч — {n} проигрышей подряд в «{ch.get('title')}». Разблокировать — красной кнопкой на панели «Автоторговля».")


async def channel_guard(uid: str, chan_id, s: dict, balance: float, by_hand: bool = False):
    if chan_id is None or not s.get("daily_stop_pct"):
        return None
    start = now().replace(hour=0, minute=0, second=0, microsecond=0)
    rows = await db.trades.find({"user_id": uid, "kind": "pocket", "channel_id": chan_id, "status": "closed",
                                 "opened_at": {"$gte": max(iso(start), s.get("limits_reset_at") or "")}}, {"_id": 0, "result": 1, "profit": 1}).to_list(500)
    pct = s.get("daily_stop_pct")
    if pct and sum(r["profit"] or 0 for r in rows) <= -balance * pct / 100:
        return f"канал на паузе до завтра: убыток за день ≥ {pct}% депозита"
    return None


ENTRY_DELAY_MAX = 300


async def virtual_correction_s(uid: str, ch) -> float:
    """Signed per-channel virtual-entry shift; auto targets recent DEMO entry times."""
    if not ch or not ch.get("entry_delay"):
        return 0.0
    manual = max(-ENTRY_DELAY_MAX, min(float(ch.get("entry_delay_s") or 0), ENTRY_DELAY_MAX))
    if not ch.get("entry_delay_auto"):
        return manual
    rows = await db.trades.find(
        {"user_id": uid, "kind": "pocket", "account": "demo", "channel_id": ch["id"], "status": "closed", "opened_at": {"$exists": True}},
        {"_id": 0, "opened_at": 1, "broker_placed_at": 1, "signal_id": 1},
    ).sort("opened_at", -1).limit(3).to_list(3)
    vals = []
    for r in rows:
        if not r.get("signal_id"):
            continue
        v = await db.trades.find_one({"user_id": uid, "signal_id": r["signal_id"], "kind": "virtual", "shadow": {"$ne": True}},
                                     {"_id": 0, "opened_at": 1, "virtual_reference_at": 1})
        if not v:
            continue
        try:
            d = (datetime.fromisoformat(r.get("broker_placed_at") or r["opened_at"]) - datetime.fromisoformat(v.get("virtual_reference_at") or v["opened_at"])).total_seconds()
        except (ValueError, TypeError, KeyError):
            continue
        if -ENTRY_DELAY_MAX <= d <= ENTRY_DELAY_MAX:
            vals.append(d)
    return max(-ENTRY_DELAY_MAX, min(round(sum(vals) / len(vals), 1), ENTRY_DELAY_MAX)) if vals else manual


async def entry_delay_s(uid: str, ch) -> float:
    """Pocket Option can only wait; negative virtual corrections never backdate real orders."""
    return max(0.0, await virtual_correction_s(uid, ch))


async def virtual_corrected_close(uid: str, p: dict, t_open: float, open_p, src):
    """Corrected trades use REAL quotes at their shifted exit, then the normal PO fallback."""
    close_p, close_src = await prices.real_live_price(uid, p["po_asset"])
    if close_p is None:
        close_p, close_src = await prices.live_price(uid, p["po_asset"])
    if close_p is not None:
        return open_p, close_p, close_src
    _, close_p, close_src = await virtual_close(uid, p, t_open, open_p, src)
    return open_p, close_p, close_src


async def run_real(ctx: dict, p: dict, s: dict):
    uid = ctx["uid"]
    current = await get_settings(uid)
    if (current.get("recovery_running_until") or "") > iso():
        return "Pocket Option: идёт сверка зависших сделок"
    from trade_reconcile import pending_channel
    if await pending_channel(uid, ctx["channel_id"]):
        return "Pocket Option: есть неподтверждённая заявка канала — повторите сверку с брокером"
    import poaccounts
    import mirror_virtual
    po = po_for(uid)
    # «Зеркало виртуального»: same signals as the virtual account, on the main (currently switched-on) account only
    mirror = await mirror_virtual.applies(uid, current, po, ctx)
    acc = poaccounts.route(s, ctx["channel_id"]) if ctx["channel_id"] is not None and not mirror else None
    if acc:
        s = poaccounts.apply(s, acc)
    if not s["auto_trade"]:
        return "Pocket Option: автоторговля выключена"
    if not ctx["real_enabled"] and not mirror:
        return "Pocket Option: ставки для этого канала выключены"
    if not mirror and p["po_asset"] in ((ctx["ch"] or {}).get("blocked_assets") or []):
        return f"Pocket Option: пара {p['po_asset']} отключена для канала (ИИ аналитика)"
    if ctx["ch"] and not mirror and not bypass(s, "schedule"):
        from journal import schedule_block
        block = await schedule_block(uid, ctx["ch"], s)
        if block:
            return f"Pocket Option: {block}"
    if not mirror and s.get("trade_windows_on") and s.get("trade_windows") and not bypass(s, "schedule"):
        from journal import in_trade_windows
        if not in_trade_windows(s):
            return "Pocket Option: вне интервалов торговли бота"
    user = await db.users.find_one({"user_id": uid}, {"_id": 0})
    if not access_info(user)["full_access"]:
        return "Pocket Option: нужна подписка"
    if acc:
        po = await poaccounts.connected(uid, acc)
    if not po.connected:
        return f"Pocket Option: счёт «{acc['name']}» не подключен — {po.error or 'проверьте SSID'}" if acc else "Pocket Option: не подключен"
    await check_streak(uid, ctx["ch"], s)
    blk = block_active(await get_settings(uid))
    if blk and not bypass(s, "loss_streak") and str(ctx["channel_id"]) not in blk.get("unlocked", []):
        msg = f"Pocket Option: все каналы на паузе ({blk['n']} проигрышей подряд в «{blk['title']}») — разблокировка кнопкой или через {blk['hours']:g} ч"
        return await mirror_virtual.skip(ctx, p, s, po, msg) if mirror else msg
    if mirror:
        # Mirror keeps only the bot's daily-loss stop (no trades/day or per-channel limits)
        guard = None if bypass(s, "daily_limits") else await mirror_virtual.daily_loss_stop(uid, s)
    else:
        guard = None if bypass(s, "daily_limits") else await daily_guard(uid, s, acc["id"] if acc else None) or await channel_guard(uid, ctx["channel_id"], s, await po.balance(), manual(s, ctx["ch"]))
    if guard:
        return await mirror_virtual.skip(ctx, p, s, po, f"Pocket Option: {guard}") if mirror else f"Pocket Option: {guard}"
    vb = None
    if not mirror and s.get("vol_filter") and not bypass(s, "volatility"):
        ctx["vol"] = await _vol_until(ctx, p)
        vb = volatility.blocked_by(await volatility.threshold(uid, p["po_asset"], ctx["channel_id"], s["strategy"]), ctx["vol"])
    if vb:
        await set_signal(ctx["sig_id"], vol_skip=True)
        return f"Pocket Option: волатильность {p['asset']} выше порога серии проигрышей — пропуск"
    if p.get("overlap"):
        await wait_source_trades(uid, p, "pocket")
    delay = await entry_delay_s(uid, ctx["ch"])
    balance = await po.balance()
    if not await gate_branch(p):
        return "Pocket Option: ветка плана не сработала"
    if p.get("gate_id"):
        # Plan entry: the branch decision may have just reset the series stake (settings were read when the entry was armed)
        fresh = await get_settings(uid)
        s = {**s, "real_mg_step": fresh.get("real_mg_step", 0), "ch_mg_steps": fresh.get("ch_mg_steps") or {}}
        if acc:
            acc = next((a for a in fresh.get("po_accounts", []) if a.get("id") == acc["id"]), acc)
    ch = ctx.get("ch")
    if not mirror and ch and ch.get("snap_guard") and not bypass(s, "snapshot") and not p.get("gate_id"):
        g = await snap_check(uid, ch, p)
        if g:
            await set_signal(ctx["sig_id"], snap=g)
            thr = int(ch.get("snap_threshold") or 70)
            if g["p_loss"] > thr:
                return f"Снимок графика: вероятность проигрыша {g['p_loss']}% > {thr}% — реальная сделка не открыта ({g['why']})"
    chmg = not mirror and bool(ch and ch.get("mg_own")) and not p.get("overlap")
    mg_key = f"{acc['id'] if acc else 'main'}:{ctx['channel_id']}"
    step = int((s.get("ch_mg_steps") or {}).get(mg_key, 0)) if chmg else acc.get("mg_step", 0) if acc else s.get("real_mg_step", 0)
    series = bool(p.get("session")) and getattr(po, "is_demo", None) is True  # REAL money keeps its own stake rules
    if series and not p.get("overlap"):
        step = 0  # Goodtrade/twin series on DEMO: a new trade (not an overlap) always goes at the base stake — never a stale step
    if p.get("manual_amount"):
        amount = round(min(p["manual_amount"], balance), 2)
    elif chmg:
        amount = round(min(max(1.0, balance * float(ch.get("mg_pct") or 1) / 100 * float(ch.get("mg_mult") or 2) ** step) * ctx["mult"], balance), 2)
    elif p.get("overlap"):
        amount = await overlap_amount(uid, p, "pocket", None, balance, round(min(calc_amount(s["strategy"], s, balance, 0) * ctx["mult"], balance), 2),
                                      s.get("draw_policy"))
        if not amount and p.get("candle_entry"):
            amount = round(min(calc_amount(s["strategy"], s, balance, step) * ctx["mult"] * p["overlap"]["multiplier"] ** p["overlap"]["depth"], balance), 2)
        if not amount:
            return "Pocket Option: нет исходной ставки для перекрытия"
    else:
        amount = round(min(calc_amount(s["strategy"], s, balance, step) * ctx["mult"], balance), 2)
    if amount < 1:
        return "Pocket Option: недостаточно средств"
    if mirror and not await mirror_virtual.claim(uid, ctx["sig_id"]):
        return "Pocket Option: по этому сигналу ставка уже отправлена (зеркало виртуального)"
    t = {**base_trade(ctx, p, "pocket", "percent_martingale" if chmg else s["strategy"], amount, step if chmg or s["strategy"].endswith("_martingale") or s["strategy"] == "martingale" else None),
         "account": po.account, "po_identity": getattr(po, "identity", None), "po_trade_id": None, "error": None, "vol_blocked": vb, "entry_delay_applied": 0.0,
         **({"po_acc": acc["id"], "po_acc_name": acc["name"]} if acc else {}), **({"source": mirror_virtual.SOURCE} if mirror else {})}
    await db.trades.insert_one(dict(t))
    if delay > 0:
        vt = await db.trades.find_one({"user_id": uid, "signal_id": ctx["sig_id"], "kind": "virtual", "shadow": {"$ne": True}}, {"_id": 0, "opened_at": 1})
        if vt and vt.get("opened_at"):
            await db.trades.update_one({"id": t["id"]}, {"$set": {"virtual_opened_at": vt["opened_at"]}})
    await fire_wait(p)
    if delay > 0:
        await set_signal(ctx["sig_id"], note=f"Задержка входа {delay:g} с — жду открытия на Pocket Option")
        delay_start = time.monotonic()
        await asyncio.sleep(delay)
        applied_delay = round(time.monotonic() - delay_start, 3)
        await db.trades.update_one({"id": t["id"]}, {"$set": {"entry_delay_applied": applied_delay}})
        await set_signal(ctx["sig_id"], note="")
    from placement_gate import lock, PlacementPaused
    try:
        async with lock(uid):
            fresh = await get_settings(uid)
            if (fresh.get("recovery_running_until") or "") > iso() or not fresh.get("auto_trade"):
                raise PlacementPaused("Восстановление или пауза автоторговли — заявка не отправлена")
            if await pending_channel(uid, ctx["channel_id"]):
                raise PlacementPaused("Неподтверждённая заявка канала — новый вход приостановлен")
            sent = time.time()
            timing = {}
            if p.get("close_at"):
                if not p.get("entry_late_s"):  # a wait for the broker's result is not send lag
                    _SEND_LAG.append(round(max(0.0, sent - p["fire_at"]), 3))
                    del _SEND_LAG[:-20]
                timing = {"sent_at": datetime.fromtimestamp(sent, timezone.utc).isoformat(), "s_before_close": round(p["close_at"] - sent, 3)}
                if not in_entry_window(p["close_at"], sent, p.get("entry_late_s") or 0.0):
                    await db.trades.update_one({"id": t["id"]}, {"$set": timing})
                    window = (f"до +{p['entry_late_s']:g} с после закрытия свечи (ветка по итогу брокера)" if p.get("entry_late_s")
                                  else f"{ENTRY_WINDOW_S[0]:g}–{ENTRY_WINDOW_S[1]:g} с до закрытия свечи")
                    raise PlacementPaused(f"не успели в окно {window} "
                                          f"(осталось {p['close_at'] - sent:.2f} с) — свеча пропущена, в середине минуты не входим")
            trade_id = await place_any(po, p, amount, t["id"])
            placed_at = iso()
            deal = (getattr(po, "opened", None) or {}).pop(str(trade_id), None) or {}
            deal_open = next((float(deal[k]) for k in ("openPrice", "open_price") if isinstance(deal, dict) and deal.get(k)), None)
            if p.get("close_at"):
                timing.update(ack_s=round(time.time() - sent, 3), **({"po_open_price": deal_open} if deal_open else {}),
                              **({"stream_open_price": p["stream_open"], "stream_open_source": p.get("stream_open_source") or "pocket"} if p.get("stream_open") else {}))
            # Record broker identity before releasing the recovery/placement lock, not after slow analytics.
            await db.trades.update_one({"id": t["id"], "user_id": uid}, {"$set": {"po_trade_id": trade_id, "broker_placed_at": placed_at, "opened_at": placed_at,
                                                                        **({"candle_entry": True} if p.get("fire_at") else {}), **timing}})
            if ctx.get("po_evt"):
                ctx["po_entry"] = {"sent": sent, "price": deal_open, "trade_id": t["id"]}
                ctx["po_evt"].set()
            if p.get("close_at") and not p.get("stream_open"):
                asyncio.create_task(_stream_sample(uid, t["id"], p))
    except PlacementPaused as e:
        await db.trades.update_one({"id": t["id"], "user_id": uid}, {"$set": {"status": "skipped", "error": str(e), "closed_at": iso()}})
        return f"Pocket Option: {e}"
    except Exception as e:
        msg = str(e)
        if "market is closed" in msg or "not active" in msg or "not found" in msg:
            await db.trades.update_one({"id": t["id"]}, {"$set": {"status": "skipped", "error": msg, "closed_at": iso()}})
            why = "рынок закрыт" if "not found" not in msg else "пары нет в Pocket Option"
            return f"Pocket Option: {p['po_asset']} — {why}, сигнал пропущен"
        await db.trades.update_one({"id": t["id"]}, {"$set": {"status": "error", "error": msg, "closed_at": iso()}})
        from elog import event
        await event(uid, "pocket", "error", f"Ошибка ставки {p['po_asset']}", msg)
        return f"Pocket Option: ошибка ставки — {e}"
    upd = {"po_trade_id": trade_id}
    if ctx.get("trader_ts"):
        import delay
        asyncio.create_task(delay.track(po, t["id"], p["po_asset"], p["direction"], ctx["trader_ts"], time.time(), p["expiry_seconds"], ctx.get("screen_open")))
    if mirror or not s.get("vol_filter"):
        vol = await ctx["vol_task"]
        upd.update(vol=vol, vol_blocked=volatility.blocked_by(await volatility.threshold(uid, p["po_asset"], ctx["channel_id"], s["strategy"]), vol))
    await db.trades.update_one({"id": t["id"]}, {"$set": upd})
    try:
        r = await po.check_win(trade_id, p["expiry_seconds"] + 90)
        from plan_branch import note_result
        note_result(trade_id, r)  # the next plan branch (plan_branch_source «broker») may be waiting for this result
    except Exception as e:
        await db.trades.update_one({"id": t["id"]}, {"$set": {"status": "error", "error": str(e), "closed_at": iso()}})
        return f"Pocket Option: результат не получен — {e}"
    from trade_reconcile import settlement
    verified = settlement(r, {**t, "po_trade_id": trade_id})
    if not verified:
        await db.trades.update_one({"id": t["id"], "user_id": uid}, {"$set": {"status": "reconciling", "recovery": {
            "state": "pending", "at": iso(), "reason": "Неполный или противоречивый результат брокера"}}})
        return "Pocket Option: результат требует сверки с брокером"
    profit, res = verified["profit"], verified["result"]
    try:
        bal_after = round(await asyncio.wait_for(po.balance(), 5), 2)
    except Exception:
        bal_after = round(balance + profit, 2)
    await db.trades.update_one({"id": t["id"]}, {"$set": {"status": "closed", "result": res, "profit": profit, "closed_at": iso(), "balance_after": bal_after}})
    if res == "loss":
        await check_streak(uid, ctx["ch"], s)
    if s["notify_pocket"]:
        await notify_pocket(uid, {**t, "result": res, "profit": profit}, balance + profit)
    if series:
        pass  # the series chain sets the next stake (overlap only after a loss, base after a win or a fully lost series)
    elif chmg:
        steps = dict((await get_settings(uid)).get("ch_mg_steps") or {})
        steps[mg_key] = next_mg_step(step, res, int(ch.get("mg_steps") or 3), s.get("draw_policy"))
        await update_settings(uid, {"ch_mg_steps": steps})
    elif s["strategy"].endswith("_martingale") or s["strategy"] == "martingale":
        nxt = next_mg_step(step, res, s["mg_max_steps"], s.get("draw_policy")) if not p.get("overlap") else 0 if res == "win" or (series_end(p, s) and po.is_demo is True) else None
        if nxt is not None:
            await (poaccounts.set_step(uid, acc["id"], nxt) if acc else update_settings(uid, {"real_mg_step": nxt}))
    return None


RES_RU = {"win": "✅ ВЫИГРЫШ", "loss": "❌ ПРОИГРЫШ", "draw": "➖ НИЧЬЯ"}
STRAT_RU = {"fixed": "Фикс.", "percent": "% баланса", "martingale": "Мартингейл", "fixed_martingale": "Фикс. + Мартингейл", "percent_martingale": "% баланса + Мартингейл"}


async def send_tg(uid: str, text: str, translate: bool = True) -> None:
    tg = tg_for(uid)
    if not tg.authorized:
        return
    try:
        from i18n import tr
        u = await db.users.find_one({"user_id": uid}, {"lang": 1}) or {}
        await tg.client.send_message("me", tr(text, u.get("lang", "ru") if translate else "ru"))
    except Exception as e:
        log.warning("notify failed %s: %s", uid, e)


async def day_profit(uid: str, kind: str) -> float:
    start = now().replace(hour=0, minute=0, second=0, microsecond=0)
    agg = await db.trades.aggregate([{"$match": {"user_id": uid, "kind": kind, "status": "closed", "opened_at": {"$gte": iso(start)}}},
                                     {"$group": {"_id": None, "p": {"$sum": "$profit"}}}]).to_list(1)
    return round(agg[0]["p"], 2) if agg else 0.0


async def notify_pocket(uid: str, t: dict, balance: float) -> None:
    dp = await day_profit(uid, "pocket")
    dir_ru = "▲ ВВЕРХ" if t["direction"] == "call" else "▼ ВНИЗ"
    acc = "РЕАЛ" if t.get("account") == "real" else "ДЕМО"
    text = (f"{RES_RU.get(t['result'], t['result'])} · Pocket Option {acc}\n"
            f"{t['asset']} {dir_ru} · {t['expiry']}с{' · перекрытие' if t.get('overlap') else ''}\n"
            f"Ставка: ${t['amount']:.2f} → {t['profit']:+.2f}\n"
            f"Канал: {t.get('channel')}\n"
            f"За сегодня: {dp:+.2f} · Баланс: ${balance:.2f}")
    await send_tg(uid, text)


async def notify_virtual(uid: str, sig_id: str, p: dict) -> None:
    rows = await db.trades.find({"user_id": uid, "signal_id": sig_id, "kind": "virtual", "status": "closed"}, {"_id": 0}).to_list(10)
    if not rows:
        return
    dp = await day_profit(uid, "virtual")
    lines = [f"{STRAT_RU.get(r['strategy'], r['strategy'])}: {RES_RU.get(r['result'], r['result'])} {r['profit']:+.2f}" for r in rows]
    text = f"🧪 Демо · {p['po_asset']} {'▲' if p['direction'] == 'call' else '▼'} {p['expiry_seconds']}с\n" + "\n".join(lines) + f"\nЗа сегодня (все стратегии): {dp:+.2f}"
    await send_tg(uid, text)


async def cleanup_interrupted() -> None:
    await db.trades.update_many({"status": "open", "kind": "virtual"}, {"$set": {"status": "error", "error": "прервано перезапуском сервера", "closed_at": iso()}})
    await db.trades.update_many({"status": "open", "kind": {"$in": ["pocket", "special", "test"]}}, {"$set": {
        "status": "reconciling", "recovery": {"state": "pending", "at": iso(), "reason": "Перезапуск сервера: требуется сверка с брокером, заявка не повторяется"}}})
    rows = await db.signals.find({"status": {"$in": ["parsing", "waiting", "executing"]}}, {"_id": 0}).to_list(2000)
    for r in rows:
        p = r.get("parsed") or {}
        if await resume_interrupted(r, p):
            continue
        note = "прервано перезапуском сервера" + (" — свеча входа уже прошла, вход не повторяется" if p.get("fire_at") or p.get("entry_time") else "")
        await db.signals.update_one({"id": r["id"], "status": r["status"]}, {"$set": {"status": "error", "note": note}})


async def resume_interrupted(r: dict, p: dict) -> bool:
    """A delayed entry (candle open / entry time) still ahead and never placed is re-armed after a restart instead of being lost."""
    if not p.get("is_signal") or p.get("gate_id") or r.get("status") == "parsing":
        return False
    s = await get_settings(r["user_id"])
    ahead_s = (p["fire_at"] - time.time()) if p.get("fire_at") else None
    if ahead_s is None and not (p.get("entry_time") and entry_is_pending(p["entry_time"], s["signal_tz"])):
        return False
    if ahead_s is not None and ahead_s < 2:
        return False
    if await db.trades.find_one({"user_id": r["user_id"], "signal_id": r["id"]}, {"_id": 1}):
        return False
    ch = channel_meta(s, r.get("channel_id"))
    await db.signals.update_one({"id": r["id"]}, {"$set": {"note": "Восстановлено после перезапуска сервера — вход в свою свечу", "resumed_at": iso()}})
    asyncio.create_task(execute(r["user_id"], r["id"], p, ch))
    return True
