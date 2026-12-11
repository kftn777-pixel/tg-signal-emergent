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
- Special project page: «АВТОСТАРТ» next to «Начать копирование»; autostart state persists; lifecycle events (эфир начался/закончился) go to the journal.
- Browser constraint: Chrome requires user gesture for screen capture; when autostart can't capture, fall back to sound + desktop notification + journal message prompting manual start.
- Inline AI-correction UX: per-signal link «✎ ИИ понял неверно? Исправить» on each row in feed and history (shared component); free-text correction + «Запомнить» button; after saving, row shows «Исправлено: …» with the AI's new understanding. Hidden for manually injected test signals (no channel).

## Decisions, constraints & rationale

- Telegram ingestion uses Telethon (user session), not Bot API — Bot API concepts (`rich_message.blocks`/table cells) don't apply; table posts arrive as plain message text and are parsed.
- Signal reception has three fallback layers: direct text parsing of Good Trade cards; vision-model transcription of image-only posts (image text is never discarded); empty posts (no text/media) are logged as skipped with reason instead of being silently dropped.
- Good Trade card format parsed deterministically (Russian: покупка/продажа, "Время", "Перекрытие до 3x"):
  - "Перекрытие до 3x" is an overlap limit, NOT a separate overlap command.
  - "Время" label is the scheduled entry time; the post's publication timestamp (corner) is separate and not used as entry time.
  - Deterministic card result takes precedence over trained channel memory (so corrections don't affect well-formed Good Trade cards).
  - Pair matching tolerates OCR lowercase (e.g. `chfnok otc` → `CHFNOK OTC`).
  - Verified example: «CAD/CHF OTC · Время 08:13 МСК · продажа · экспирация 1 минута · Перекрытие до 3x» → CADCHF, put, entry 08:13, 60s expiry.
- Signal stores entry time as written in the card; no timezone conversion (user hasn't requested local-time display).
- Channel memory (chmodel) with corrections exists in backend; accessible via Telegram section → «ИИ» button per channel (view/delete edits + memo). New: per-signal correction flow feeds the same channel memory — AI re-reads the corrected message immediately and applies learned corrections to future messages from that channel.
- Alert helper is a standalone module isolated from the dashboard; reused for special-project notifications.
- Special-project autostart: backend "is live stream on" check per project link; frontend polls every 30 s; if project copying is disabled in settings, autostart warns in journal instead of enabling.
- Backend signals endpoint supports paging, status filtering, text search; history built from stored signals (no schema changes).
- Deploy-verification technique: Railway Deployments tab (Success + commit id); new UI element in incognito; live API probe (filtered vs unfiltered `/api/signals` response).
- JSX validated via esbuild standalone transform (no node_modules needed); backend via compile check; `python3` only (no `python` alias); no test runner — syntax checks + parser smoke tests.
- Optional AI package may fail on import during smoke tests; deterministic parser isolated so it tests standalone.
- Calendar package / `date-fns` peer conflict: use legacy peer resolution without changing declared dependencies.
- Full frontend builds may time out in environment; communicate verification limitations clearly.
- Diagnostic workflow for missing signals: check journal for what the copier actually passed to the model BEFORE testing GPT/model behavior (user's stated debugging order).

## Open questions & assumptions

- Whether all Good Trade card variants (other expiries, layouts, languages) are covered — only the one-minute sample format is verified.
- Whether image-only posts' vision transcription reliably extracts all table fields.
- New per-signal correction UI (feed + history) not yet verified live; needs Railway deploy and manual test: submit a correction and confirm «Исправлено: …» appears and channel memory updates.
- Actual Railway deployment of recent updates not yet confirmed by user; live URL unknown.
- Whether pre-granted capture permission persists across sessions for full autostart.
- Whether user wants local (Samara) time shown in Signals journal in addition to card time — offered, awaiting answer.
- Screenshot-based format claims about the source post are unconfirmable; exact card layout known only from verified samples.