# Project memory

## Product intent & audience

- Signal-listening bot that reads Telegram channels (e.g. "Good trade signal") and parses trading signals (currency pair, OTC flag, direction, expiry, entry time) for automated trading consumption.
- Frontend dashboard polls parsed signals every 3 seconds; user wants perceptible feedback when a valid signal arrives.
- A dedicated signal-history view exposes the full signal archive beyond the compact feed on the main screen.
- Additional product surface: «Спецпроект» (SpecialPage) that copies trades from a trader's live stream, with a «Слушать эфир» flow and a journal/log.
- Deployed on Railway (frontend + backend); user verifies live deployment of updates there.
- Supports session-mode conditional entry plans: trader gives a plan for the next candle with two outcome branches («если свеча зайдёт — входим в одном направлении, если не зайдёт — в другом»); engine enters the corresponding direction after evaluating the candle result.
- Manual control surface on the dashboard: force/cancel of a planned entry before the 1-second decision window, and manual launch of the session's first trade per channel.

## Brand personality & voice

- Internal/tooling project; dashboard UI uses Russian labels throughout (e.g. «ВКЛ. ОПОВЕЩЕНИЯ», «История сигналов», «Назад / Ещё», «АВТОСТАРТ», «1-я сделка»).

## Visual design & UX direction

- Dashboard has a signal feed list plus a separate paged history page («История сигналов», 50 per page, newest first, «Назад / Ещё» pagination).
- History page features: status filter (распознаю, ждёт вход, в работе, готово, не сигнал, пропущен, ошибка), text/channel search, refresh button.
- History entry layout: date/time, channel, parsed asset, direction (▲ покупка / ▼ продажа), expiry, entry time, original message.
- Navigation pattern: feed panel header link («ИСТОРИЯ СИГНАЛОВ →») plus a top-nav button; new views get their own route (e.g. `/history`).
- Notification UX pattern: alerts fire only for new valid signals after load; one sound per signal, no duplicates across polls.
- Desktop notifications require one-time permission via a single-click button; alert/notify APIs must be guarded against failure/unavailability (safe no-op fallbacks).
- Special project page: «АВТОСТАРТ» next to «Начать копирование»; autostart state persists; lifecycle events go to the journal.
- Inline AI-correction UX: per-signal link «✎ ИИ понял неверно? Исправить» on each row in feed and history (shared component); after saving, row shows «Исправлено: …». Hidden for manually injected test signals (no channel).
- Manual override UX in the feed: for planned if/else entries (status «В работе», candle not yet closed), each signal row shows two buttons — Форс (pick направление покупка/продажа, executing immediately without waiting for candle close) and Отмена (cancel the entry entirely). Buttons disappear once the 1-second decision window begins.
- Telegram channel panel rows include a green «1-я сделка» button that manually launches the session's first trade with direction choice; guards against duplicates and shows a hint if the session pair is not yet known.

## Decisions, constraints & rationale

- Telegram ingestion uses Telethon (user session), not Bot API.
- Message-type coverage extended to all Telegram variants and combinations: photos, video, video notes, voice, audio, stickers, GIFs, documents, web previews (веб-карточки), albums, and mixed messages. Video is additionally checked for voice signals; text files are read and passed to parsing; web-preview cards are no longer discarded as "no media".
- Channel ID normalization: saved string IDs vs Telegram numeric IDs are matched type-insensitively — messages from selected channels were previously dropped before media checks if ID types differed.
- Signal reception has three fallback layers: direct text parsing of Good Trade cards; vision-model transcription of image-only posts; empty posts logged as skipped with reason.
- Good Trade card format parsed deterministically (Russian: покупка/продажа, "Время", "Перекрытие до 3x"):
  - "Перекрытие до 3x" is an overlap limit, NOT a separate overlap command.
  - "Время" label is the scheduled entry time; publication timestamp is separate.
  - Deterministic card result takes precedence over trained channel memory.
  - Pair matching tolerates OCR lowercase (e.g. `chfnok otc` → `CHFNOK OTC`).
  - Verified example: «CAD/CHF OTC · Время 08:13 МСК · продажа · экспирация 1 минута · Перекрытие до 3x» → CADCHF, put, entry 08:13, 60s expiry.
- Lateness rule fix: a signal with a future entry time is NOT discarded as late even if OCR/vision took >20 s; it waits until its scheduled entry time instead of being marked «пропущен».
- Signal stores entry time as written in the card; no timezone conversion.
- Session-mode conditional plans (next-candle if/else entries):
  - Parsing accepts «свеча», «позиция», bare «если зайдёт / не зайдёт», directions «вверх/вниз/выше/ниже», «входим в покупку/продажу»; time is optional — entry at the close of the trader's next candle automatically, with candle-result evaluation picking branch direction.
  - «Перекрытие» flag is set only when the trader explicitly says it; the loss branch is no longer auto-tagged as overlap.
  - Direction token may land in 3rd or 4th capture group of the branch pattern; parser takes whichever group is filled.
  - Engine has a candle-sync fallback path for voice/video plans so time-less plans still execute.
  - Old phrasings with explicit time («в 10:30 покупаем») keep working unchanged.
  - Timing rule (user-specified): candle result is evaluated 1 s before close, trade placed instantly on the next candle. Implementation: price queries capped at 0.4 s each (previously up to 6 s delays); stake unblocking happens before status DB writes; order assigned to the new candle's open.
- Manual overrides (new):
  - Backend endpoints for force (with explicit direction) and cancel of a planned entry; force reuses the plan's known directions rather than re-parsing.
  - Force unblocks the stake before executing; force/cancel only allowed until the 1-second decision window opens.
  - «1-я сделка» endpoint per channel: manual first-trade launch with direction; duplicate-guard rejects if an entry already executed on the current candle; requires session pair to be known.
- Channel memory (chmodel) with corrections; accessible via Telegram section → «ИИ» button per channel; per-signal correction flow feeds the same memory.
- Alert helper is a standalone module isolated from the dashboard; reused for special-project notifications.
- Special-project autostart: backend "is live stream on" check per project link; frontend polls every 30 s; disabled copying → journal warning. Chrome requires user gesture for screen capture; fallback is sound + desktop notification + journal message.
- Backend signals endpoint supports paging, status filtering, text search.
- Deploy-verification technique: Railway Deployments tab; new UI element in incognito; live API probe.
- Environment constraints: `python3` only; no test runner — esbuild JSX check + compile checks + isolated parser smoke tests; Pillow and `pymongo` absent from the verification env, so imports of those modules must be isolated from tests; `date-fns` peer conflict handled via legacy peer resolution; full frontend builds may time out.
- Diagnostic workflow for missing signals: check journal for what the copier actually passed to the model BEFORE testing GPT/model behavior.

## Open questions & assumptions

- Whether all Good Trade card variants (other expiries, layouts, languages) are covered — only the one-minute sample format is verified.
- Whether vision transcription of image-only posts reliably extracts all table fields.
- New media-type handling (video/voice/documents/web previews/albums) and channel ID normalization not yet verified against real Telegram traffic.
- Per-signal correction UI not yet verified live.
- Actual Railway de…