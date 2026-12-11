# Project memory

## Product intent & audience

- Signal-listening bot that reads Telegram channels (e.g. "Good trade signal") and parses trading signals (currency pair, OTC flag, direction, expiry, entry time) for automated trading consumption.
- Frontend dashboard polls parsed signals every 3 seconds; user wants perceptible feedback when a valid signal arrives.
- A dedicated signal-history view exposes the full signal archive beyond the compact feed on the main screen.
- Additional product surface: «Спецпроект» (SpecialPage) that copies trades from a trader's live stream, with a «Слушать эфир» flow and a journal/log.
- Deployed on Railway (frontend + backend); user verifies live deployment of updates there.
- Supports session-mode conditional entry plans: trader gives a plan for the next candle with two outcome branches; engine enters the corresponding direction after evaluating the candle result.
- Manual control surface on the dashboard: force/cancel of a planned entry before the 1-second decision window, and manual launch of the session's first trade per channel.
- Per-channel custom rules: each channel can have its own parsing rules written in plain words, stored with channel memory and prioritized during signal parsing.

## Brand personality & voice

- Internal/tooling project; dashboard UI uses Russian labels throughout (e.g. «ВКЛ. ОПОВЕЩЕНИЯ», «История сигналов», «Назад / Ещё», «АВТОСТАРТ», «1-я сделка», «Правила канала»).

## Visual design & UX direction

- Dashboard has a signal feed list plus a separate paged history page («История сигналов», 50 per page, newest first, «Назад / Ещё» pagination).
- History page features: status filter (распознаю, ждёт вход, в работе, готово, не сигнал, пропущен, ошибка), text/channel search, refresh button.
- History entry layout: date/time, channel, parsed asset, direction (▲ покупка / ▼ продажа), expiry, entry time, original message.
- Navigation pattern: feed panel header link («ИСТОРИЯ СИГНАЛОВ →») plus a top-nav button; new views get their own route (e.g. `/history`).
- Notification UX: alerts fire only for new valid signals after load; one sound per signal, no duplicates across polls.
- Desktop notifications require one-time permission via a single-click button; alert/notify APIs guarded against failure/unavailability (safe no-op fallbacks).
- Special project page: «АВТОСТАРТ» next to «Начать копирование»; autostart state persists; lifecycle events go to the journal.
- Inline AI-correction UX: per-signal link «✎ ИИ понял неверно? Исправить» on each row in feed and history (shared component); after saving, row shows «Исправлено: …». Hidden for manually injected test signals (no channel).
- Manual override UX in the feed: for planned if/else entries, each row shows Форс (direction choice) and Отмена buttons; buttons disappear once the 1-second decision window begins.
- Telegram channel panel rows include a green «1-я сделка» button opening a dialog with pair (free text), entry time, direction (покупка/продажа); «Запустить сделку» enabled only once direction is chosen.
- Channel rules UI: in the per-channel «ИИ» dialog, a «Правила канала» block at the top (plain-text textarea, «Сохранить правила», confirmation), above the «Памятка» section.

## Decisions, constraints & rationale

- Telegram ingestion uses Telethon (user session), not Bot API.
- Channel ID normalization: string vs numeric Telegram IDs matched type-insensitively.
- Good Trade card format parsed deterministically (Russian: покупка/продажа, "Время", "Перекрытие до 3x"):
  - "Перекрытие до 3x" is an overlap limit, NOT a separate overlap command; "Время" is the scheduled entry time (stored as written, no timezone conversion).
  - Deterministic card result takes precedence over trained channel memory.
  - Pair matching tolerates OCR lowercase (e.g. `chfnok otc` → `CHFNOK OTC`).
- Lateness rules (updated after "не проходит" report on image+caption messages):
  - Lateness measured only from message publication in Telegram to start of processing — own AI-processing time is excluded from the delay calculation.
  - Image messages: lateness limit raised to 3 minutes (was 20 s, which AI vision reading of 30–90 s almost always exceeded).
  - Retry AI vision requests run in parallel, not sequentially.
  - AI reading time measured and stored in signal (`image_ai_seconds` etc.).
- Image+caption handling:
  - Every Telegram image is sent to the vision model together with its text caption in a single request (original Telegram photo at best quality — NOT a browser screenshot).
  - Caption is taken from both Telethon message fields for reliability; caption no longer mis-flagged as a report before vision parsing.
  - Ambiguous vision results are not discarded; image-derived direction used as fallback.
  - Weak/ambiguous vision answers trigger per-image retries with intensified "read the text" instruction.
  - Trace info logged per signal: image sent to AI y/n, caption present y/n, retry done, reading duration.
- Session-mode conditional plans: parser accepts «свеча», «позиция», bare «если зайдёт / не зайдёт», directions «вверх/вниз/выше/ниже»; time optional — entry at close of trader's next candle; «Перекрытие» set only when explicitly said; direction token may land in 3rd or 4th capture group.
  - Timing: candle result evaluated 1 s before close, trade placed instantly on next candle; price queries capped at 0.4 s; stake unblocked before status DB writes.
- Manual overrides: backend endpoints for force (explicit direction) and cancel; force unblocks stake first; both only until the 1-second window opens.
- «1-я сделка» flow: empty pair → session's announced pair; unknown pair switches session (with hint); empty time → immediate trade; direction mandatory; duplicate-guard per minute.
- Channel memory (chmodel) with corrections via «ИИ» button; per-signal corrections feed the same memory.
- Per-channel rules: stored with channel memory, top priority in AI parsing (above memo and defaults), applied immediately on save, no restart.
- Alert helper is a standalone module; reused for special-project notifications.
- Special-project autostart: backend "is live stream on" check per project link; frontend polls every 30 s; Chrome requires user gesture for screen capture; fallback is sound + desktop notification + journal message.
- Backend signals endpoint supports paging, status filtering, text search.
- Environment constraints: `python3` only; no test runner — esbuild JSX check + compile checks + isolated parser smoke tests; Pillow/`pymongo` imports isolated from tests; `date-fns` legacy peer resolution; full frontend builds may time out.
- Diagnostic workflow for missing signals: check journal for what the copier passed to the model BEFORE testing GPT/model behavior.

## Open questions & assumptions

- Whether all Good Trade card variants (other expiries, layouts, languages) are covered — only the one-minute sample format is verified.
- Whether vision transcription of image-only posts reliably extracts all table fields.
- New image+caption combined-parsing flow with updated lateness rules not yet verified live on real Telegram traffic; Railway deployment and a real test message with image+caption required, then check «История сигналов» trace info.
- Per-signal correction UI and per-channel rules feature not yet verified live (build/compile checks only).
- Updated «1-я сделка» dialog not yet verified live on a real channel.