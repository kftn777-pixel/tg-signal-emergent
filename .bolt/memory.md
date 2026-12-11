# Project memory

## Product intent & audience

- Signal-listening bot that reads Telegram channels (e.g. "Good trade signal") and parses trading signals (currency pair, OTC flag, direction, expiry, entry time) for automated trading consumption (Pocket Option).
- Frontend dashboard polls parsed signals every 3 seconds; perceptible feedback when a valid signal arrives; dedicated signal-history view exposes the full archive beyond the compact feed.
- «Спецпроект» (SpecialPage): copies trades from a trader's live stream, «Слушать эфир» flow, journal/log, autostart.
- «Свои сигналы»: user uploads own signal images + strategy text; AI composes per-strategy parsing rules; 24/7 scan cycle issues signals based on those rules.
- Session-mode conditional entry plans: trader gives a plan with two outcome branches; engine enters after evaluating the candle result.
- Manual control: force/cancel of a planned entry before the 1-second decision window; manual launch of the session's first trade per channel.
- Per-channel custom plain-word parsing rules stored with channel memory, prioritized during parsing.
- Bot panel master «Отключение блокировок сигналов» toggle: temporarily bypasses 8 pre-entry block checks without altering settings; per-check bypass via "i" mini-window; yellow indicator «Отключено блокировок: N из 8». Never bypassed: trade-off switch, subscription, Pocket Option connection, stuck-trade guard. Distinct from destructive «Снять ВСЕ блокировки».
- Global principle: AI history-profit-based recommendations appear next to every configurable interval throughout the project.

## Brand personality & voice

- Internal/tooling project; dashboard UI labels in Russian (e.g. «ВКЛ. ОПОВЕЩЕНИЯ», «История сигналов», «Отправлять сигналы 24/7»).

## Visual design & UX direction

- Dashboard feed + paged history («История сигналов», 50/page, newest first, «Назад / Ещё»; status filter, search, refresh). Entry layout: date/time, channel, asset, direction (▲ покупка / ▼ продажа), expiry, entry time, original message. Route-based views (e.g. `/history`), header link + top-nav button.
- Alerts only for new valid signals after load; one sound per signal; image-load errors surfaced exactly in a popup.
- Inline AI correction «✎ ИИ понял неверно? Исправить» per signal row (shared feed/history component); «Исправлено: …» on save; hidden for test signals.
- Partial-signal UX: message that is a signal fragment is marked, e.g. «Часть сигнала принята: пара EURUSD OTC. Жду недостающую пару или направление», instead of «Не сигнал».
- Manual override rows (Форс/Отмена) disappear when the 1-second decision window starts; «1-я сделка» dialog enables «Запустить сделку» only after direction chosen.
- Telegram panel: «Резервный бот (дублирование прослушивания)» block (token never displayed); per-channel «дубль ботом» toggle.
- Strategy screen shows unverifiable-from-candles conditions as non-blocking warnings.
- «Свои сигналы»: second-based timeframes (S5–S30), setup-check interval 0–3600 s (0 = постоянная проверка); WR filter «Обновление списка успешных, сек» default 3600 (0–86400).
- Auto-refresh of best pairs: toggle «Автоматически обновлять список лучших пар» in «Проверка на истории» block (moved out of «WR по истории» per user), manual interval 0–86400 s, yellow highlight of recommended value, «apply AI recommendation» button with rationale; off = keep current pairs; enabling with 0 substitutes recommended period.
- Per-signal diagnostics text on cards («Идёт проверка на истории — ожидайте 5–15 мин», «Pocket Option не подключён», «отсеяно по WR»).
- Schedule editor «Расписание»: modes «Всегда»/«Авто»/«Только выбранные интервалы», «Добавить интервал», «Количество» (default 5), green selected days, yellow AI-recommended days, footer with trading-now status, «Заполнить рекомендациями».
- Unified AI-recommendation pattern (yellow hints, shared component in kit.jsx): best-expiry hint next to «Экспирация по умолч.», best trading hours under notification clock, setup-check hint (30–60 s); hints hidden when insufficient history.

## Decisions, constraints & rationale

- Ingestion: Telethon (user session) primary; backup relay bot (Bot API long polling) for channels with «дубль ботом»; token stored server-side (never displayed), verified on save; bot must be admin.
- Dedupe via `tg_deliveries` keyed `uid:chat_id:msg_id`, first claim wins; photo media same pipeline; media errors non-fatal; channel IDs matched type-insensitively.
- Good Trade card format parsed deterministically (Russian tokens; «Перекрытие до 3x» = overlap limit); card result beats channel memory; OCR lowercase pair tolerance.
- **Partial-signal assembly**: channels may send a signal in parts (pair first, then direction/expiry/time). Parts buffered per «user + channel» key for 15 min, merged in any order; trade created only when pair + direction present (entry on last missing piece); missing expiry/time falls back to default expiry. Stale parts expire so old fragments don't glue to new signals. Service texts (reports like «С первого раза», «перекрытие x2») excluded from assembly. Single-message signals, session mode («пара → открыли покупку»), and photo-album stitching unaffected. Non-ASCII text previously broke AI parsing — fallback deterministic parse without AI added.
- Lateness: delay measured from publication to processing; image limit 3 min; vision retries parallel; ambiguous results kept (image direction fallback).
- Stake sizing: standalone «Мартингейл»; combined «% от баланса/Фикс. + Мартингейл» (multiplied on loss, reset on win; combined keys whitelisted server-side).
- Session plans: parser accepts «свеча», «позиция», bare «если зайдёт / не зайдёт», directions «вверх/вниз/выше/ниже»; time optional; candle evaluated 1 s before close; price queries capped 0.4 s; stake unblocked before status DB writes. Force unblocks stake first; overrides only until the 1-second window.
- «1-я сделка»: empty pair → session's pair; unknown pair switches session; empty time → immediate; direction mandatory; duplicate-guard per minute.
- Channel memory (chmodel) with corrections via «ИИ» button; per-channel rules top priority, applied immediately without restart.
- Alert helper is a standalone module, reused for special-project notifications.
- Special-project autostart: backend "is live" check per cycle; lifecycle events journaled; autostart persists.

## Open questions & assumptions

- Railway deploy handled by user; server-side changes only for partial-signal logic (no frontend changes made in that pass).
- Partial-assembly buffer (15 min) assumed sufficient for channels sending parts with gaps; behavior if a channel aborts a partial signal (never sends direction) is silent expiry by design.
- Broker-side Pocket Option messages can be confused with app-generated errors — UX distinction still imperfect.