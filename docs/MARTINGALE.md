# Martingale rule (one place: `backend/mg_rule.py`)

- LOSS → next stake × multiplier (step + 1; past `mg_max_steps` the chain is over → step 0).
- WIN → base stake (step 0). Never a multiplier after a win.
- DRAW → `draw_policy`: `refund_same_step` (default) — same step / same stake; `count_as_loss` — as a loss.
- The step is read from the row's own `result` only (`mg_rule.row_result`), never from `broker_result`.

Used by `engine.next_mg_step` (virtual accounts, first entry, Pocket Option, channel martingale, REAL-сверка) and by
`engine.overlap_amount` / `mg_rule.chain_stake` (Goodtrade/twin overlaps, trader's «перекрытие», REAL-сверка, Pocket Option,
test session): the overlap stake is the previous leg × multiplier only if that leg lost or is still open (the series branch decided it
at the candle boundary); after its win — the base stake; after its draw — the same stake.

## 02.01.2027 («при выигрыше умножает, при проигрыше нет»)
- Test session (`test_session.py`) scripted «перекрытие» after «С первого раза» and multiplied every leg: 20/20 transitions after a
  win in production were ×2.5. Fixed: overlap only after «Минус», stake via `chain_stake`.
- `overlap_amount` multiplied the previous stake regardless of its result. Fixed.
- History: rows repaired by PR #48 show the row's own result while the next stake had followed the broker's result (pre-#43
  `sync_virtual_to_broker` set `mg_step` from the broker). Those chains read «WIN → ×2.5 / LOSS → base». Not rewritten — a
  recalculation with snapshot/rollback needs the owner's consent.
