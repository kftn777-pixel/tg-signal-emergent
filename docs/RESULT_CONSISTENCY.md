# Virtual trade result = its own prices

A closed virtual row (the five DEMO strategies and «REAL · виртуальная сверка») is always read from the prices it shows:
`result = outcome(direction, open_price, close_price)` (`backend/result_guard.py`). CALL wins when the close is above the
open, PUT when it is below; equal prices (to 1e-10) are `draw`: profit 0, stake returned.

- A Pocket Option deal (DEMO/REAL) on the same signal has its own entry price and instant. Its result never rewrites a virtual
  row; when it differs it is stored beside it as `broker_result` and shown in the trades table («брокер PO·РЕАЛ: минус (своя цена сделки)»).
- The one documented exception: a session leg mirroring a PO deal that has no close price of its own and no series decision price
  is settled by the broker and marked `result_source: "broker"` (no close price is displayed, so nothing contradicts it).
- Before a closed virtual row is written (`run_virtual`, `run_real_shadow`) and on the broker reconcile path
  (`sync_virtual_to_broker`) a result that disagrees with the prices is recomputed from them with a `result guard` warning.
- Historical rows: `GET /api/admin/result-repair` (admin, dry run) reports rows whose result contradicts their prices;
  `POST /api/admin/result-repair {"apply": true}` rewrites only those VIRTUAL rows (result, profit, account balance and later
  `balance_after`, and the martingale step the old broker sync had moved). PO deal rows are never written.
