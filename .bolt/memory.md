# Project memory

## Product intent & audience

- Signal-listening bot that reads Telegram channels (e.g. "Good trade signal") and parses trading signals (currency pair, OTC flag, direction, expiry, entry time) for automated trading consumption.

## Brand personality & voice

- Not user-facing; internal/tooling project.

## Visual design & UX direction

- N/A (no UI). Handles Telegram photo posts via OCR pipeline: image → OCR text → deterministic parser; secondary OCR text field must not be discarded when the model omits its dedicated signal field.

## Decisions, constraints & rationale

- Good Trade card format (table-style, Russian: покупка/продажа, "Время", "Перекрытие до 3x") is parsed deterministically:
  - "Перекрытие до 3x" must NOT be treated as a separate overlap command.
  - "Время" label is recognized as scheduled entry time.
  - Deterministic card result takes precedence over trained channel memory.
  - Pair matching tolerates OCR lowercase output (e.g. `chfnok otc` → `CHFNOK OTC`).
- Runs with `python3` only (no `python` alias); no test runner installed — verification uses syntax checks + direct parser smoke tests.
- An optional AI package may fail on import during smoke tests; the deterministic parser is isolated from optional deps so it can be tested standalone.

## Open questions & assumptions

- Whether all Good Trade card variants (other expiries, layouts, languages) are covered — only the one-minute sample format is verified.
- Whether other channels/formats are misclassified by the same overlap/expiry logic.