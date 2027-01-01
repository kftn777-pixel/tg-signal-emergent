"""Which result of the previous series leg picks the Goodtrade plan branch («если зайдёт» / «если не зайдёт»): setting
plan_branch_source. «quote» (default): our PO quote at DECIDE s before the close (engine.run_plan_candle, unchanged).
«broker»: the broker's own result of the previous leg's Pocket Option deal (DEMO/REAL) — the trader's results agree with the
broker's deals, not with our quote stream (PR #45 audit). The result arrives about :59.7–:00.2; the entry waits for it at most
RESULT_TIMEOUT_S after that deal's close and never past DECIDE_LATEST_S after the candle close (the order leaves by ENTRY_LATEST_S);
without a result in time the branch falls back to the quote with a note. See docs/PLAN_BRANCH.md."""
import asyncio
import time
from datetime import datetime

SOURCES = ("quote", "broker")
DEFAULT = "quote"
RESULT_TIMEOUT_S = 1.0
DECIDE_LATEST_S = 0.3
ENTRY_LATEST_S = 0.5
POLL_S = 0.05
DB_EVERY = 5
_RESULTS: dict = {}
ACCOUNT_RU = {"demo": "DEMO", "real": "REAL"}
RESULT_RU = {"win": "выигрыш", "loss": "проигрыш", "draw": "ничья"}


def source(s: dict) -> str:
    v = (s or {}).get("plan_branch_source")
    return v if v in SOURCES else DEFAULT


def note_result(trade_id, deal) -> None:
    """The broker answered check_win for this deal: keep its raw result for the next branch decision (no DB round trip)."""
    if trade_id is None or not isinstance(deal, dict) or deal.get("result") not in ("win", "loss", "draw"):
        return
    _RESULTS[str(trade_id)] = dict(deal)
    if len(_RESULTS) > 200:
        for k in list(_RESULTS)[:-200]:
            _RESULTS.pop(k, None)


def _ts(v):
    try:
        return datetime.fromisoformat(v).timestamp() if v else None
    except (TypeError, ValueError):
        return None


def deal_close_at(trade: dict):
    """Expected broker close of a deal: the moment its order left + the expiry."""
    sent = _ts(trade.get("sent_at")) or _ts(trade.get("broker_placed_at")) or _ts(trade.get("opened_at"))
    if sent is None:
        return None
    return sent + float(trade.get("expiry") or trade.get("expiry_seconds") or 60)


def deadline(close_at: float, deal_close) -> float:
    latest = close_at + DECIDE_LATEST_S
    return latest if deal_close is None else min(latest, deal_close + RESULT_TIMEOUT_S)


def trader_result(trade: dict, result: str) -> str:
    """Our deal's result as the trader's leg result: a reversed channel trades the other side, so its win is the trader's loss."""
    sd = trade.get("signal_direction")
    if result == "draw" or not sd or sd == trade.get("direction"):
        return result
    return {"win": "loss", "loss": "win"}[result]


def _verified(trade: dict):
    from trade_reconcile import settlement
    if trade.get("status") == "closed" and trade.get("result") in ("win", "loss", "draw"):
        return trade["result"]
    raw = _RESULTS.get(str(trade.get("po_trade_id")))
    v = settlement(raw, trade) if raw else None
    return v["result"] if v else None


async def broker_deals(db, uid: str, sig_id) -> list:
    if not sig_id:
        return []
    return await db.trades.find({"user_id": uid, "signal_id": sig_id, "kind": "pocket", "po_trade_id": {"$ne": None},
                                 "status": {"$nin": ["error", "skipped"]}, "first_entry_late": {"$ne": True}},
                                {"_id": 0}).to_list(5)


async def wait_result(db, uid: str, sig_id, close_at: float, clock=time.time) -> dict:
    """Broker result of the previous leg. state: result | none (no broker deal) | late (the deal closes after the last decision
    moment) | timeout (no result by the deadline). `clock` is the caller's time source."""
    t0 = clock()
    deals = await broker_deals(db, uid, sig_id)
    if not deals:
        return {"state": "none", "waited_s": 0.0}
    closes = [c for c in (deal_close_at(t) for t in deals) if c is not None]
    until = deadline(close_at, min(closes) if closes else None)
    base = {"deals": [{"account": t.get("account"), "po_trade_id": t.get("po_trade_id")} for t in deals],
            "deadline_after_close_s": round(until - close_at, 3)}
    if closes and min(closes) > until - POLL_S:
        return {**base, "state": "late", "waited_s": 0.0, "deal_close_after_close_s": round(min(closes) - close_at, 3)}
    n = 0
    while True:
        for t in deals:
            res = _verified(t)
            if res:
                return {**base, "state": "result", "result": trader_result(t, res), "broker_result": res, "account": t.get("account"),
                        "po_trade_id": t.get("po_trade_id"), "waited_s": round(clock() - t0, 3),
                        "at_after_close_s": round(clock() - close_at, 3)}
        if clock() >= until:
            return {**base, "state": "timeout", "waited_s": round(clock() - t0, 3)}
        await asyncio.sleep(min(POLL_S, max(0.0, until - clock())) or POLL_S)
        n += 1
        if n % DB_EVERY == 0:
            ids = [t["id"] for t in deals if t.get("id")]
            fresh = await db.trades.find({"id": {"$in": ids}}, {"_id": 0}).to_list(5) if ids else []
            deals = fresh or deals


def fallback_note(got: dict) -> str:
    state = got.get("state")
    if state == "none":
        return "сделки брокера по прошлому входу нет — ветка по котировке"
    if state == "late":
        return (f"сделка брокера прошлого входа закрывается через {got.get('deal_close_after_close_s', 0):+.2f} с от закрытия свечи — "
                f"итог не успевает к входу, ветка по котировке")
    return f"итог брокера не пришёл за {got.get('waited_s', 0):.2f} с (до {got.get('deadline_after_close_s', 0):+.2f} с от закрытия свечи) — ветка по котировке"
