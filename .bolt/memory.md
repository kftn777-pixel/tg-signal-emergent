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
- Manual override UX in the feed: for planned if/else entries (status «В работе», candle not yet closed), each row shows Форс (direction choice, immediate execution) and Отмена buttons; buttons disappear once the 1-second decision window begins.
- Telegram channel panel rows include a green «1-я сделка» button: it now opens a dialog with three fields — pair (free text, e.g. «EURUSD» / «EUR/USD OTC»), entry time (e.g. «14:05»), direction (покупка/продажа). «Запустить сделку» enabled only once direction is chosen.
- Channel rules UI: in the per-channel «ИИ» dialog, a «Правила канала» block at the top with a plain-text textarea, a «Сохранить правила» button, and «Сохранённые правила» confirmation shown after save. It sits above the «Памятка» (AI-learned memory) section.

## Decisions, constraints & rationale

- Telegram ingestion uses Telethon (user session), not Bot API.
- Message-type coverage: photos, video, video notes, voice, audio, stickers, GIFs, documents, web previews, albums, mixed messages. Video checked for voice; text files parsed; web-preview cards not discarded.
- Channel ID normalization: string vs numeric Telegram IDs matched type-insensitively.
- Signal reception has three fallback layers: direct text parsing of Good Trade cards; vision-model transcription of image-only posts; empty posts logged as skipped with reason.
- Good Trade card format parsed deterministically (Russian: покупка/продажа, "Время", "Перекрытие до 3x"):
  - "Перекрытие до 3x" is an overlap limit, NOT a separate overlap command.
  - "Время" is the scheduled entry time; publication timestamp is separate.
  - Deterministic card result takes precedence over trained channel memory.
  - Pair matching tolerates OCR lowercase (e.g. `chfnok otc` → `CHFNOK OTC`).
- Lateness rule: a signal with a future entry time is NOT discarded as late even if OCR/vision took >20 s; it waits until its scheduled entry time.
- Signal stores entry time as written in the card; no timezone conversion.
- Session-mode conditional plans (next-candle if/else entries):
  - Parsing accepts «свеча», «позиция», bare «если зайдёт / не зайдёт», directions «вверх/вниз/выше/ниже», «входим в покупку/продажу»; time optional — entry at close of trader's next candle, branch picked by candle result.
  - «Перекрытие» set only when trader explicitly says it; loss branch no longer auto-tagged as overlap.
  - Direction token may land in 3rd or 4th capture group; parser takes whichever is filled.
  - Candle-sync fallback path for voice/video time-less plans; explicit-time phrasings keep working.
  - Timing rule: candle result evaluated 1 s before close, trade placed instantly on next candle; price queries capped at 0.4 s; stake unblocked before status DB writes; order assigned to new candle's open.
- Manual overrides: backend endpoints for force (explicit direction) and cancel; force reuses plan's known directions, unblocks stake first; both only until the 1-second window opens.
- «1-я сделка» flow: dialog accepts pair, entry time, direction. Empty pair → session's already-announced pair; entering an unknown/other pair switches the session to it (with a hint if unrecognized). Empty time → trade placed immediately; specified time is awaited precisely. Direction is mandatory. Duplicate-guard kept: entry for that minute already executed → informed.
- Channel memory (chmodel) with corrections, accessible via Telegram section → «ИИ» button per channel; per-signal corrections feed the same memory.
- Per-channel custom rules: stored with channel memory, written in simple words, saved via dedicated backend endpoint; top priority in AI parsing (above learned memo and system defaults), applied to every message of that channel, effective immediately on save (no restart).
- Alert helper is a standalone module isolated from the dashboard; reused for special-project notifications.
- Special-project autostart: backend "is live stream on" check per project link; frontend polls every 30 s; disabled copying → journal warning. Chrome requires user gesture for screen capture; fallback is sound + desktop notification + journal message.
- Backend signals endpoint supports paging, status filtering, text search.
- Deploy-verification: Railway Deployments tab; new UI element in incognito; live API probe.
- Environment constraints: `python3` only; no test runner — esbuild JSX check + compile checks + isolated parser smoke tests; Pillow and `pymongo` imports must be isolated from tests; `date-fns` peer conflict via legacy peer resolution; full frontend builds may time out.
- Diagnostic workflow for missing signals: check journal for what the copier passed to the model BEFORE testing GPT/model behavior.

## Open questions & assumptions

- Whether all Good Trade card variants (other expiries, layouts, languages) are covered — only the one-minute sample format is verified.
- Whether vision transcription of image-only posts reliably extracts all table fields.
- New media-type handling and channel ID normalization not yet verified against real Telegram traffic.
- Per-signal correction UI not yet verified live.
- Per-channel rules feature not yet verified live (backend + frontend build checked only).
- Updated «1-я сделка» dialog (pair/time/direction) not yet verified live on a real channel; Railway deployment to …