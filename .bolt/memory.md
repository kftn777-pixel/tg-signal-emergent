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
- Telegram panel: «Резервный бот (дублирование прослушивания)» block for bot token setup (token verified and stored server-side, never displayed); per-channel toggle «дубль ботом».
- Strategy rules screen shows which strategy conditions are not verifiable from candles as warnings, without blocking.
- «Свои сигналы» settings include timeframe selectors incl. second-based ones (S5/S10/S15/S30) and a setup-check interval field in seconds (0–3600, 0 = постоянная проверка).
- «Свои сигналы» cards surface per-signal status text, e.g. «Идёт проверка на истории — ожидайте 5–15 мин», «Pocket Option не подключён», «отсеяно по WR» — used as diagnostic surface when scanning stalls.

## Decisions, constraints & rationale

- Telegram ingestion uses Telethon (user session) as primary path; backup relay bot (Bot API, long polling) relays only from channels with «дубль ботом» enabled; bot token stored in server settings (verified on save, not exposed). Bot must be added to channels as admin.
- Dedupe: both sources claim messages in `tg_deliveries` keyed by `uid:chat_id:msg_id`; first claim processes, duplicate dropped. Photo media follows same pipeline (downloaded, read by same vision model); media errors caught, not fatal.
- Channel ID normalization: string vs numeric Telegram IDs matched type-insensitively.
- Good Trade card format parsed deterministically (Russian: покупка/продажа, "Время", "Перекрытие до 3x"); "Перекрытие до 3x" is an overlap limit, not a command; "Время" stored as written (no TZ conversion); deterministic card result beats trained channel memory; pair matching tolerates OCR lowercase.
- Lateness rules: delay measured from Telegram publication to processing start (own AI time excluded); image messages limit 3 min; AI vision retries run in parallel; reading time stored per signal (`image_ai_seconds` etc.).
- Image+caption: sent to vision model together (original Telegram photo); ambiguous results kept (image direction as fallback); weak answers trigger retries with intensified instruction; per-signal trace logged.
- Stake sizing: standalone «Мартингейл»; combined «% от баланса + Мартингейл» and «Фикс. + Мартингейл» (multiplied on loss, reset on win; real and virtual; combined keys whitelisted server-side). Martingale step persistence fixed so post-loss entry uses increased stake.
- Session-mode conditional plans: parser accepts «свеча», «позиция», bare «если зайдёт / не зайдёт», directions «вверх/вниз/выше/ниже»; time optional — entry at close of trader's next candle; «Перекрытие» only when explicit; direction token may land in 3rd/4th capture group. Candle result evaluated 1 s before close; price queries capped at 0.4 s; stake unblocked before status DB writes.
- Manual overrides: backend force (explicit direction) and cancel endpoints; force unblocks stake first; both only until the 1-second window opens.
- «1-я сделка» flow: empty pair → session's announced pair; unknown pair switches session (with hint); empty time → immediate trade; direction mandatory; duplicate-guard per minute.
- Channel memory (chmodel) with corrections via «ИИ» button; per-signal corrections feed same memory. Per-channel rules: stored with memory, top priority in parsing, applied immediately, no restart.
- Alert helper is a standalone module, reused for special-project notifications.
- Special-project autostart: backend "is live stream on" check per link; frontend polls every 30 s; Chrome requires user gesture for screen capture; fallback = sound + desktop notification + journal message.
- Backend signals endpoint supports paging, status filtering, text search.
- «Свои сигналы» image storage: fallback to own MongoDB when external Emergent storage fails; reads try external first, then DB; deletion cleans both; training tolerates unreadable images. Scan issues signals only for rules-having strategies; rule validation warnings non-blocking; Vortex indicator added as candle-computed condition.
- Second-based timeframes: Pocket Option-style S5/S10/S15/S30 added alongside M1/M5/M15 for «Свои сигналы». Setup-check interval is seconds, 0–3600, where 0 = continuous check (no longer minute-cycled, previous 60 s cap removed). Signal text/labels/error messages updated across the path; old tests updated accordingly. Isolated test verified real issuance: S30 parsed, passed to main signal engine, candle snapshot sent to Telegram, backup-bot duplication intact. Live Pocket Option trade not executable in this environment; path verified by isolated test.
- «Свои сигналы» scanner stall fixes (after user reported sig…