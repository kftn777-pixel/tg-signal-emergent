# Project memory

## Product intent & audience

- Signal-listening bot that reads Telegram channels (e.g. "Good trade signal") and parses trading signals (currency pair, OTC flag, direction, expiry, entry time) for automated trading consumption.
- Includes a frontend dashboard polling parsed signals every 3 seconds; user wants perceptible feedback when a valid signal arrives.

## Brand personality & voice

- Internal/tooling project; dashboard UI includes some Russian labels (e.g. «ВКЛ. ОПОВЕЩЕНИЯ» button).

## Visual design & UX direction

- No full design system; dashboard has a signal feed list.
- Notification UX pattern: alerts fire only for new valid signals after load (existing signals are baseline; one sound per signal, no duplicates across polls).
- Desktop notifications require a one-time permission grant via a single-click button in the signal feed; sound plays automatically where browser APIs allow.
- Browser alert/notify APIs must be guarded against failure/unavailability (safe no-op fallbacks).

## Decisions, constraints & rationale

- Good Trade card format (table-style, Russian: покупка/продажа, "Время", "Перекрытие до 3x") is parsed deterministically:
  - "Перекрытие до 3x" must NOT be treated as a separate overlap command.
  - "Время" label is recognized as scheduled entry time.
  - Deterministic card result takes precedence over trained channel memory.
  - Pair matching tolerates OCR lowercase output (e.g. `chfnok otc` → `CHFNOK OTC`).
- Alert helper is a standalone module isolated from the dashboard, enabling syntax-only validation.
- Dependency management: existing peer-version conflict between calendar package and `date-fns`; use package manager's legacy peer resolution without changing declared dependencies.
- Runs with `python3` only (no `python` alias); no test runner installed — verification uses syntax checks + direct parser smoke tests.
- An optional AI package may fail on import during smoke tests; the deterministic parser is isolated from optional deps so it can be tested standalone.
- Full frontend builds may be impossible in the environment (package installs can time out); communicate verification limitations clearly.

## Open questions & assumptions

- Whether all Good Trade card variants (other expiries, layouts, languages) are covered — only the one-minute sample format is verified.
- Whether other channels/formats are misclassified by the same overlap/expiry logic.
- Full frontend build with the new alert features has not been verified; runtime behavior of notifications unconfirmed.