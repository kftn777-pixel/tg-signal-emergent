# Project memory

## Product intent & audience

- Signal-listening bot that reads Telegram channels (e.g. "Good trade signal") and parses trading signals (currency pair, OTC flag, direction, expiry, entry time) for automated trading consumption.
- Frontend dashboard polls parsed signals every 3 seconds; user wants perceptible feedback when a valid signal arrives.
- A dedicated signal-history view exposes the full signal archive beyond the compact feed on the main screen.
- Additional product surface: «Спецпроект» (SpecialPage) that copies trades from a trader's live stream, with a «Слушать эфир» flow and a journal/log.
- Additional surface: «Свои сигналы» — user uploads own signal images + strategy text; AI composes per-strategy parsing rules, and a 24/7 scan cycle issues signals based on those rules.
- Session-mode conditional entry plans: trader gives a plan for the next candle with two outcome branches; engine enters the corresponding direction after evaluating the candle result.
- Manual control surface on the dashboard: force/cancel of a planned entry before the 1-second decision window, and manual launch of the session's first trade per channel.
- Per-channel custom rules: each channel can have its own parsing rules written in plain words, stored with channel memory and prioritized during signal parsing.
- Trading execution targets Pocket Option; broker-side messages may be confused with app-generated errors.
- Bot management panel includes a master «Отключение блокировок сигналов» toggle: temporarily bypasses 8 pre-entry block checks (channel focus, channel pause, schedule, loss-streak pause, daily limits, volatility filter, red-zone skip, chart-snapshot check) without altering their settings; individual bypass per check via an "i" mini-window. Yellow indicator «Отключено блокировок: N из 8» when any active. Critical protections never bypassed: trade-off switch, subscription, Pocket Option connection, stuck-trade guard. Distinct from the destructive «Снять ВСЕ блокировки» button which resets settings permanently.
- Global product principle (user-mandated): AI history-profit-based recommendations should appear next to every configurable interval throughout the project, not just in one window.

## Brand personality & voice

- Internal/tooling project; dashboard UI uses Russian labels throughout (e.g. «ВКЛ. ОПОВЕЩЕНИЯ», «История сигналов», «Отправлять сигналы 24/7»).

## Visual design & UX direction

- Dashboard: signal feed list plus paged history page («История сигналов», 50 per page, newest first, «Назад / Ещё» pagination); status filter, text/channel search, refresh button.
- History entry layout: date/time, channel, parsed asset, direction (▲ покупка / ▼ продажа), expiry, entry time, original message.
- Navigation: feed panel header link («ИСТОРИЯ СИГНАЛОВ →») plus top-nav button; new views get their own route (e.g. `/history`).
- Notification UX: alerts fire only for new valid signals after load; one sound per signal; image-load failures surface the exact error text in a popup.
- Special project page: «АВТОСТАРТ» next to «Начать копирование»; autostart persists; lifecycle events go to journal.
- Inline AI-correction: per-signal link «✎ ИИ понял неверно? Исправить» on each row (shared feed/history component); after saving shows «Исправлено: …». Hidden for manually injected test signals.
- Manual override in feed: planned if/else rows show Форс (direction) and Отмена buttons; disappear when the 1-second decision window starts.
- «1-я сделка» button per channel row opens dialog with pair, entry time, direction; «Запустить сделку» enabled only after direction chosen.
- Channel rules UI: «Правила канала» block (plain-text textarea, save + confirmation) above «Памятка» in the per-channel «ИИ» dialog.
- Telegram panel: «Резервный бот (дублирование прослушивания)» block for token setup (token never displayed); per-channel toggle «дубль ботом».
- Strategy rules screen shows unverifiable-from-candles conditions as non-blocking warnings.
- «Свои сигналы» settings: timeframe selectors incl. second-based (S5/S10/S15/S30), setup-check interval in seconds (0–3600, 0 = постоянная проверка). WR filter block («WR по истории») has «Обновление списка успешных, сек» field with suggested default 3600 (range 0–86400, 0 = off).
- Auto-refresh of best pairs (24/7 scan): toggle «Автоматически обновлять список лучших пар» placed directly in the «Проверка на истории» block (originally hidden inside «WR по истории», user requested moving it out); manual interval field 0–86400 s; yellow highlight of recommended value; «apply AI recommendation» button plus explanation of why that period was chosen. Toggle off = current pair list kept, no new history checks; enabling with 0 interval substitutes the recommended period.
- Cards surface per-signal diagnostic text, e.g. «Идёт проверка на истории — ожидайте 5–15 мин», «Pocket Option не подключён», «отсеяно по WR».
- Bot-management panel: bypass toggle placed directly under the autotrading switch and quick-launch button; yellow highlight row signals active bypasses.
- Schedule editor window «Расписание»: modes «Всегда» / «Авто» / «Только выбранные интервалы»; multiple intervals via «Добавить интервал»; «Количество» field (default 5); selected weekdays green, AI-recommended days yellow; footer shows whether bot is trading now and why not; «Заполнить рекомендациями» applies suggestions in one click.
- Unified AI-recommendation pattern (yellow hints, shared component in kit.jsx):
  - Bot control panel: hint next to «Экспирация по умолч.» showing best expiry by profit (e.g. «1 мин — максимальная прибыль +85$ по 13 сделкам за 30 дней») with «Применить рекомендацию ИИ» button; list of best trading hours under notification clock.
  - «Свои сигналы» setup-check interval: hint recommending 30–60 s to avoid missed 24/7 entries.
  - Hints hidden (not misleading) when insufficient trade history exists.

## Decisions, constraints & rationale

- Telegram ingestion: Telethon (user session) primary; backup relay bot (Bot API long polling) relays only from channels with «дубль ботом»; token stored server-side, verified on save. Bot must be admin in channels.
- Dedupe: sources claim messages in `tg_deliveries` keyed by `uid:chat_id:msg_id`; first claim wins. Photo media follows same pipeline; media errors caught, not fatal.
- Channel ID normalization: string vs numeric Telegram IDs matched type-insensitively.
- Good Trade card format parsed deterministically (Russian tokens, «Перекрытие до 3x» = overlap limit; «Время» stored as written); deterministic card result beats channel memory; pair matching tolerates OCR lowercase.
- Lateness: delay measured from Telegram publication to processing start; image limit 3 min; vision retries parallel; per-signal trace logged. Image+caption sent together; ambiguous results kept (image direction fallback); weak answers trigger intensified retries.
- Stake sizing: standalone «Мартингейл»; combined «% от баланса + Мартингейл» / «Фикс. + Мартингейл» (multiplied on loss, reset on win; combined keys whitelisted server-side). Post-loss entry uses increased stake.
- Session plans: parser accepts «свеча», «позиция», bare «если зайдёт / не зайдёт», directions «вверх/вниз/выше/ниже»; time optional — entry at close of trader's next candle; candle evaluated 1 s before close; price queries capped 0.4 s; stake unblocked before status DB writes.
- Manual overrides: backend force/cancel endpoints; force unblocks stake first; allowed only until the 1-second window.
- «1-я сделка»: empty pair → session's announced pair; unknown pair switches session; empty time → immediate; direction mandatory; duplicate-guard per minute.
- Channel memory (chmodel) with corrections via «ИИ» button; per-signal corrections feed same memory; per-channel rules top priority, applied immediately without restart.
- Alert helper is a standalone module, reused for special-project notifications.
- Special-project autostart: backend "is live" check per …