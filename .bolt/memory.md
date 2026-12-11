# Project memory

## Product intent & audience

- Signal-listening bot that reads Telegram channels (e.g. "Good trade signal") and parses trading signals (currency pair, OTC flag, direction, expiry, entry time) for automated trading consumption.
- Frontend dashboard polls parsed signals every 3 seconds; user wants perceptible feedback when a valid signal arrives.
- A dedicated signal-history view exposes the full signal archive beyond the compact feed on the main screen.
- Additional product surface: «Спецпроект» (SpecialPage) that copies trades from a trader's live stream, with a «Слушать эфир» flow and a journal/log.
- Additional surface: «Свои сигналы» — user uploads own signal images + strategy text; AI composes per-strategy parsing rules, and a 24/7 scan cycle issues signals based on those rules.
- Deployed on Railway (frontend + backend); user verifies live deployment of updates there.
- Supports session-mode conditional entry plans: trader gives a plan for the next candle with two outcome branches; engine enters the corresponding direction after evaluating the candle result.
- Manual control surface on the dashboard: force/cancel of a planned entry before the 1-second decision window, and manual launch of the session's first trade per channel.
- Per-channel custom rules: each channel can have its own parsing rules written in plain words, stored with channel memory and prioritized during signal parsing.
- Trading execution targets Pocket Option; broker-side messages may be confused with app-generated errors.

## Brand personality & voice

- Internal/tooling project; dashboard UI uses Russian labels throughout (e.g. «ВКЛ. ОПОВЕЩЕНИЯ», «История сигналов», «Составить правила стратегии», «Отправлять сигналы 24/7»).

## Visual design & UX direction

- Dashboard has a signal feed list plus a separate paged history page («История сигналов», 50 per page, newest first, «Назад / Ещё» pagination).
- History page features: status filter (распознаю, ждёт вход, в работе, готово, не сигнал, пропущен, ошибка), text/channel search, refresh button.
- History entry layout: date/time, channel, parsed asset, direction (▲ покупка / ▼ продажа), expiry, entry time, original message.
- Navigation pattern: feed panel header link («ИСТОРИЯ СИГНАЛОВ →») plus a top-nav button; new views get their own route (e.g. `/history`).
- Notification UX: alerts fire only for new valid signals after load; one sound per signal, no duplicates across polls; image-load failures surface the exact error text in a popup.
- Special project page: «АВТОСТАРТ» next to «Начать копирование»; autostart state persists; lifecycle events go to the journal.
- Inline AI-correction UX: per-signal link «✎ ИИ понял неверно? Исправить» on each row in feed and history (shared component); after saving, row shows «Исправлено: …». Hidden for manually injected test signals (no channel).
- Manual override UX in the feed: for planned if/else entries, each row shows Форс (direction choice) and Отмена buttons; buttons disappear once the 1-second decision window begins.
- Telegram channel panel rows include a green «1-я сделка» button opening a dialog with pair (free text), entry time, direction (покупка/продажа); «Запустить сделку» enabled only once direction is chosen.
- Channel rules UI: in the per-channel «ИИ» dialog, a «Правила канала» block at the top (plain-text textarea, «Сохранить правила», confirmation), above the «Памятка» section.
- Telegram panel: new block «Резервный бот (дублирование прослушивания)» for bot token setup (token verified and stored server-side, never displayed); per-channel toggle «дубль ботом» acts as the individual duplication trigger per channel.
- Strategy rules screen shows which strategy conditions are not verifiable from candles as warnings, without blocking.

## Decisions, constraints & rationale

- Telegram ingestion uses Telethon (user session), not Bot API, as the primary path.
- Backup relay bot (Bot API, long polling) is implemented: it relays messages only from channels where the per-channel «дубль ботом» toggle is enabled. Bot token is stored in server settings (verified on save, not exposed in UI or memory); bot must be added to channels as admin for Telegram to show messages.
- Dedupe: both Telethon and the backup bot claim messages in `tg_deliveries` keyed by `uid:chat_id:msg_id`; first source to claim processes the message, the duplicate copy is dropped — no double trade. Non-enabled channels ignored by relay; photo media follows same pipeline (downloaded and read by the same vision model); media errors are caught, not fatal.
- Channel ID normalization: string vs numeric Telegram IDs matched type-insensitively.
- Good Trade card format parsed deterministically (Russian: покупка/продажа, "Время", "Перекрытие до 3x"):
  - "Перекрытие до 3x" is an overlap limit, NOT a separate overlap command; "Время" is the scheduled entry time (stored as written, no timezone conversion).
  - Deterministic card result takes precedence over trained channel memory.
  - Pair matching tolerates OCR lowercase.
- Lateness rules: delay measured only from Telegram publication to start of processing (own AI time excluded); image messages limit raised to 3 minutes; AI vision retries run in parallel; reading time stored in signal (`image_ai_seconds` etc.).
- Image+caption handling: every image sent to vision model with its caption in a single request (original Telegram photo, not screenshot); caption taken from both Telethon fields; ambiguous vision results not discarded (image direction as fallback); weak answers trigger retries with intensified instruction; per-signal trace info logged.
- Stake sizing strategy modes: standalone «Мартингейл»; combined modes «% от баланса + Мартингейл» and «Фикс. + Мартингейл» (base stake multiplied on loss, reset after win; real and virtual trades; combined keys whitelisted server-side; labels in stats and history). Martingale step persistence fixed so the next entry after a loss uses the increased stake.
- Session-mode conditional plans: parser accepts «свеча», «позиция», bare «если зайдёт / не зайдёт», directions «вверх/вниз/выше/ниже»; time optional — entry at close of trader's next candle; «Перекрытие» set only when explicitly said; direction token may land in 3rd or 4th capture group.
  - Timing: candle result evaluated 1 s before close, trade placed instantly on next candle; price queries capped at 0.4 s; stake unblocked before status DB writes.
- Manual overrides: backend endpoints for force (explicit direction) and cancel; force unblocks stake first; both only until the 1-second window opens.
- «1-я сделка» flow: empty pair → session's announced pair; unknown pair switches session (with hint); empty time → immediate trade; direction mandatory; duplicate-guard per minute.
- Channel memory (chmodel) with corrections via «ИИ» button; per-signal corrections feed the same memory.
- Per-channel rules: stored with channel memory, top priority in AI parsing (above memo and defaults), applied immediately on save, no restart.
- Alert helper is a standalone module; reused for special-project notifications.
- Special-project autostart: backend "is live stream on" check per project link; frontend polls every 30 s; Chrome requires user gesture for screen capture; fallback is sound + desktop notification + journal message.
- Backend signals endpoint supports paging, status filtering, text search.
- «Свои сигналы» image storage: fallback to own MongoDB when external Emergent storage fails; reads try external first, then DB; deletion cleans both; training tolerates unreadable images.
- Scan cycle issues signals only for signals that have rules; training runs even if some images are unreadable.
- Own-signals rule validation: unsupported conditions surface as warnings in the rules UI, not blocking. Vortex indicator added as a genuinely candle-computed condition.
- Environment constraints: `python3` only; no test runner — esbuild JSX check + compile checks + isolated parser …