# Project memory

## Product intent & audience

- Signal-listening bot that reads Telegram channels (e.g. "Good trade signal") and parses trading signals (currency pair, OTC flag, direction, expiry, entry time) for automated trading consumption.
- Frontend dashboard polls parsed signals every 3 seconds; user wants perceptible feedback when a valid signal arrives.
- A dedicated signal-history view exposes the full signal archive beyond the compact feed on the main screen.
- Additional product surface: «Спецпроект» (SpecialPage) that copies trades from a trader's live stream, with a «Слушать эфир» flow and a journal/log.
- Deployed on Railway (frontend + backend); user verifies live deployment of updates there.

## Brand personality & voice

- Internal/tooling project; dashboard UI uses Russian labels throughout (e.g. «ВКЛ. ОПОВЕЩЕНИЯ», «История сигналов», «Назад / Ещё», «АВТОСТАРТ»).

## Visual design & UX direction

- Dashboard has a signal feed list plus a separate paged history page («История сигналов», 50 per page, newest first, «Назад / Ещё» pagination).
- History page features: status filter (распознаю, ждёт вход, в работе, готово, не сигнал, пропущен, ошибка), text/channel search, refresh button.
- History entry layout: date/time, channel, parsed asset, direction (▲ покупка / ▼ продажа), expiry, entry time, original message.
- Navigation pattern: feed panel header link («ИСТОРИЯ СИГНАЛОВ →») plus a top-nav button; new views get their own route (e.g. `/history`).
- Notification UX pattern: alerts fire only for new valid signals after load; one sound per signal, no duplicates across polls.
- Desktop notifications require one-time permission via a single-click button; sound plays automatically where browser APIs allow; alert/notify APIs must be guarded against failure/unavailability (safe no-op fallbacks).
- Special project page: «АВТОСТАРТ» button sits next to «Начать копирование»; autostart state persists across visits; lifecycle events (эфир начался/закончился) are written to the special-project journal.
- Browser constraint surfaced in UX: Chrome requires a user gesture for screen capture; when autostart can't capture, fall back to sound + desktop notification («Спецпроект: эфир начался») + journal message prompting manual start.

## Decisions, constraints & rationale

- Good Trade card format (table-style, Russian: покупка/продажа, "Время", "Перекрытие до 3x") is parsed deterministically:
  - "Перекрытие до 3x" must NOT be treated as a separate overlap command.
  - "Время" label is recognized as scheduled entry time.
  - Deterministic card result takes precedence over trained channel memory.
  - Pair matching tolerates OCR lowercase output (e.g. `chfnok otc` → `CHFNOK OTC`).
- Alert helper is a standalone module isolated from the dashboard, enabling syntax-only validation; reused for special-project notifications.
- Special-project autostart: backend exposes a "is live stream on" check per project link (reusing existing YouTube live-stream lookup); frontend polls every 30 s; copying auto-starts/stops with the stream; if project copying is disabled in settings, autostart warns in journal instead of enabling.
- Backend signals endpoint extended with paging, status filtering, and text search; underlying stored data unchanged.
- History built entirely from already-stored signals (no schema changes).
- Deploy-verification technique agreed with user: (1) Railway Deployments tab shows latest build with Success status and commit id; (2) new UI element / route in incognito (cache-bypass); (3) live API probe (e.g. `GET /api/signals?status=error&limit=5`) — filtered response proves new backend, unfiltered list means old version still running.
- JSX validation workflow: use esbuild standalone transform (works without installed node_modules) to validate frontend files; backend checked via compile check.
- Dependency management: existing peer-version conflict between calendar package and `date-fns`; use legacy peer resolution without changing declared dependencies.
- Runs with `python3` only (no `python` alias); no test runner installed — verification uses syntax checks + direct parser smoke tests.
- An optional AI package may fail on import during smoke tests; the deterministic parser is isolated from optional deps so it can be tested standalone.
- Full frontend builds may be impossible in the environment (package installs can time out); communicate verification limitations clearly.

## Open questions & assumptions

- Whether all Good Trade card variants (other expiries, layouts, languages) are covered — only the one-minute sample format is verified.
- Whether other channels/formats are misclassified by the same overlap/expiry logic.
- Full frontend build not verified; runtime behavior of notifications, history page (paging, filters, routing), and special-project autostart unconfirmed — needs manual click-through in preview.
- Actual Railway deployment of recent updates not yet confirmed by user; live URL unknown.
- Whether the pre-granted capture permission reliably persists across sessions for full autostart without manual confirmation.