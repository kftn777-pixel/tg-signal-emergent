"""One martingale rule for every stake chain — virtual accounts, REAL-сверка, Pocket Option bets, Goodtrade/twin overlaps and the
test session: after a LOSS the next stake is multiplied (step + 1, stake × multiplier), after a WIN it returns to the base (step 0),
a DRAW follows draw_policy («refund_same_step»: the step and the stake stay; «count_as_loss»: as a loss).

The step is read only from the result of the row itself (`result`), never from `broker_result` or a broker deal kept beside it:
before PR #43 the next stake followed the broker's result while PR #48 later restored the rows' own results, so those rows now
read «WIN → ×2.5, LOSS → base» (02.01.2027 complaint). See docs/MARTINGALE.md."""
RESULTS = ("win", "loss", "draw")


def row_result(trade) -> str | None:
    """The result of the row itself — the only input of the step (broker_result is ignored on purpose)."""
    res = (trade or {}).get("result")
    return res if res in RESULTS else None


def as_result(result, draw_policy=None) -> str | None:
    """The result as the chain counts it: a draw is a loss only under draw_policy «count_as_loss»."""
    if result == "draw" and draw_policy == "count_as_loss":
        return "loss"
    return result if result in RESULTS else None


def next_step(step, result, max_steps, draw_policy=None) -> int:
    """LOSS → step + 1 (past max_steps the chain is over → 0), WIN → 0, DRAW/unknown → the same step."""
    step = int(step or 0)
    res = as_result(result, draw_policy)
    if res == "win":
        return 0
    if res == "loss":
        return 0 if step + 1 > int(max_steps) else step + 1
    return step


def chain_stake(prev_amount, prev_result, multiplier, base, draw_policy=None) -> float:
    """Stake of the next leg of a chain (an overlap) from the previous leg's own row: LOSS → previous × multiplier, WIN → the base
    stake (never a multiplier after a win), DRAW → the same stake (refund_same_step) or × multiplier (count_as_loss). A previous leg
    still open (the series branch decided it at the candle boundary, before the leg settled) keeps the branch's × multiplier."""
    res = as_result(prev_result, draw_policy)
    if res == "win":
        return float(base)
    if res == "draw":
        return float(prev_amount)
    return float(prev_amount) * float(multiplier)
