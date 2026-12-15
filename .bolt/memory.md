# Project memory

## Product intent & audience

- Signal-listening bot that reads Telegram channels (e.g. "Good trade signal") and parses trading signals (currency pair, OTC flag, direction, expiry, entry time) for automated trading consumption (Pocket Option).
- Frontend dashboard polls parsed signals every 3 seconds; perceptible feedback when a valid signal arrives; dedicated signal-history view exposes the full archive beyond the compact feed.
- «Спецпроект» (SpecialPage): copies trades from a trader's live stream, «Слушать эфир» flow, journal/log, autostart.
- «Свои сигналы»: user uploads own signal images + strategy text; AI composes per-strategy parsing/entry rules from screenshots (indicator-based, e.g. Vortex, Stochastic); 24/7 scan cycle issues signals based on those rules. Rules stored in DB and re-created via «Пересоставить правила»; enabling a strategy = «Отправлять сигналы 24/7» toggle.
- Session-mode conditional entry plans: trader gives a plan with two outcome branches; engine enters after evaluating the candle result.
- Manual control: force/cancel of a planned entry before the 1-second decision window; manual launch of the session's first trade per channel.
- Per-channel custom plain-word parsing rules stored with channel memory, prioritized during parsing.
- Bot panel master «Отключение блокировок сигналов» toggle: temporarily bypasses 8 pre-entry block checks; per-check bypass via "i" mini-window; yellow indicator «Отключено блокировок: N из 8». Never bypassed: trade-off switch, subscription, Pocket Option connection, stuck-trade guard. Distinct from destructive «Снять ВСЕ блокировки».
- Global principle: AI history-profit-based recommendations appear next to every configurable interval throughout the project.
- **ИИ аналитика**: settings-change journal (`settings_log` collection) tracking system/channel toggles; influence assessment table; vertical marks on profit charts.

## Brand personality & voice

- Internal/tooling project; dashboard UI labels in Russian (e.g. «ВКЛ. ОПОВЕЩЕНИЯ», «История сигналов», «Отправлять сигналы 24/7»).

## Visual design & UX direction

- Dashboard feed + paged history («История сигналов», 50/page, newest first; status filter, search, refresh). Entry layout: date/time, channel, asset, direction (▲ покупка / ▼ продажа), expiry, entry time, original message. Route-based views (e.g. `/history`).
- Alerts only for new valid signals after load; one sound per signal; image-load errors surfaced exactly in a popup.
- Inline AI correction «✎ ИИ понял неверно? Исправить» per signal row (shared feed/history component); hidden for test signals.
- Partial-signal UX: fragments marked «Часть сигнала принята: …» instead of «Не сигнал».
- Manual override rows (Форс/Отмена) disappear when the 1-second decision window starts; «1-я сделка» dialog enables «Запустить сделку» only after direction chosen.
- Telegram panel: «Резервный бот» block (token never displayed); per-channel «дубль ботом» toggle.
- Strategy screen shows unverifiable-from-candles conditions as non-blocking warnings.
- «Свои сигналы»: second-based timeframes (S5–S30), setup-check interval 0–3600 s; WR filter refresh interval default 3600 s.
- Auto-refresh of best pairs: toggle in «Проверка на истории», manual interval 0–86400 s, yellow highlight of recommended value, «apply AI recommendation» button with rationale.
- Per-signal diagnostics text on cards («Идёт проверка на истории…», «Pocket Option не подключён», «отсеяно по WR»).
- Schedule editor «Расписание»: «Всегда/Авто/Только выбранные интервалы», green selected days, yellow AI-recommended days, «Заполнить рекомендациями».
- Unified AI-recommendation pattern (yellow hints, shared component in kit.jsx); hints hidden when insufficient history.
- **Новый раздел «История включений и выключений настроек»** в ИИ-аналитике: таблица изменений настроек системы/каналов (реальные ставки, множитель, задержка входа, фильтры, мартингейл, автоторговля и т.д.) со стрелками влияния ▲ (лучше) / ▼ (хуже) / → (без влияния); при малом числе сделок — «мало сделок», оценка не ставится.
- **Пометки на графике прибыли** (страница «Статистика»): жёлтые вертикальные пунктирные линии (ReferenceLine) со значком ⚙ в дни изменения настроек; под графиком — расшифровка последних изменений (что/какой канал). Данные приходят из `/stats` (`settings_marks`).

## Decisions, constraints & rationale

- Ingestion: Telethon primary; backup relay bot (Bot API long polling); token stored server-side (never displayed); bot must be admin. Dedupe via `tg_deliveries` keyed `uid:chat_id:msg_id`; media errors non-fatal.
- Good Trade card format parsed deterministically; card result beats channel memory; OCR lowercase pair tolerance. Non-ASCII text broke AI parsing — deterministic fallback parse without AI added.
- Partial-signal assembly: parts buffered per «user + channel» 15 min, merged in any order; trade only when pair + direction present; missing expiry/time → default; stale parts expire; service texts (reports) excluded. Single-message signals and photo-album stitching unaffected.
- Lateness: image limit 3 min; vision retries parallel; ambiguous results kept.
- Stake sizing: standalone «Мартингейл»; combined «% от баланса/Фикс. + Мартингейл» (whitelisted server-side keys).
- Session plans: parser accepts «свеча/позиция/если зайдёт/не зайдёт», directions вверх/вниз/выше/ниже; candle evaluated 1 s before close; price queries capped 0.4 s; force unblocks stake first; overrides only until the 1-second window.
- Channel memory (chmodel) with corrections via «ИИ» button; per-channel rules top priority, applied without restart.
- **User-signal rule engine**: indicator conditions incl. Vortex; confirmation conditions — (1) «Vortex 2 и 14 согласованы», (2) Stochastic 14/3/3 cross in correct half of range. AI prompt requires both confirmations when screenshot shows Vortex 2 + Vortex 14 + Stochastic 14/3/3. Validated to not affect existing strategies.
- «Коррекция по истории» autotunes filter params (zone, reversal depth, Vortex periods) via 100 iterations over trade history. Rules are per-strategy in DB — code changes require user to «Пересоставить правила» and re-enable the signal.
- Alert helper is a standalone module; special-project autostart: backend "is live" check per cycle, journaled, persists.
- **Settings-change journal**: every system/channel settings toggle logged in `settings_log` (what, where, old→new). Influence assessed by comparing trades 3 days before vs 3 days after (WR and profit «до → после»). Recording starts from this version — no retrospective backfill; older changes are not in the log.
- During implementation, a frontend file header (divLabel function area) was corrupted by edits and fully rewritten; final build «Compiled successfully».

## Open questions & assumptions

- Railway deploy handled by user; server-side changes only for partial-signal logic pass.
- Partial-assembly buffer (15 min) assumed sufficient; aborted partial signals expire silently by design.
- Broker-side Pocket Option messages can be confused with app-generated errors — UX distinction still imperfect.
- Whether user has re-composed «Калашников» rules with the new confirmation filters is unconfirmed; fewer entries but higher win rate expected.
- Settings-history table will be empty until enough post-version changes accumulate; 3-day before/after window assumed reasonable for influence assessment.