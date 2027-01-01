"""One rule for a closed virtual trade: its result is read from its own recorded prices and direction.

result = outcome(direction, open_price, close_price): CALL wins when the close is above the open, PUT when it is below;
equal prices (to 1e-10) are a draw — stake returned, profit 0. A broker deal (PO DEMO/REAL) has its own entry price and
result; it never rewrites a virtual row, it is kept beside it as `broker_result`. The only documented exception is a row
without a close price that mirrors a PO deal (`result_source: "broker"`), so a table row never shows prices that
contradict its result.
"""
import logging

log = logging.getLogger("result_guard")
TIE_EPS = 1e-10


def outcome(direction: str, open_p: float, close_p: float) -> str:
    diff = round(float(close_p) - float(open_p), 10)
    if abs(diff) <= TIE_EPS:
        return "draw"
    up = diff > 0
    return "win" if (up and direction == "call") or (not up and direction == "put") else "loss"


def profit_for(amount, payout, res: str) -> float:
    if res == "win":
        return round(float(amount) * float(payout if payout is not None else 80) / 100, 2)
    return -float(amount) if res == "loss" else 0.0


def priced(open_p, close_p) -> bool:
    return open_p is not None and close_p is not None


def checked(trade: dict, open_p, close_p, res: str, where: str) -> str:
    """Last check before a closed virtual trade is written: a result that disagrees with the prices is recomputed from them."""
    if res not in ("win", "loss", "draw") or not priced(open_p, close_p) or not trade.get("direction"):
        return res
    want = outcome(trade["direction"], open_p, close_p)
    if want != res:
        log.warning("result guard %s: trade %s signal %s user %s %s %s %s→%s recorded %s, prices say %s — recomputed from prices",
                    where, trade.get("id"), trade.get("signal_id"), trade.get("user_id"), trade.get("strategy"), trade.get("direction"),
                    open_p, close_p, res, want)
    return want


def mismatch(t: dict) -> str | None:
    """Price-derived result of a stored closed virtual row when it disagrees with the recorded one (None = consistent or not checkable)."""
    if t.get("kind") != "virtual" or t.get("status") != "closed" or t.get("result_source") == "broker":
        return None
    if t.get("result") not in ("win", "loss", "draw") or not priced(t.get("open_price"), t.get("close_price")) or not t.get("direction"):
        return None
    want = outcome(t["direction"], t["open_price"], t["close_price"])
    return want if want != t["result"] else None
