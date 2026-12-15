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
- Analytics layer: main demo-account graph plus per-channel and special-project graphs share a unified time scale.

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
- Graphs (main, per-channel, special-project): time axis and day/hour labels in the open terminal's timezone, not UTC; UTC labels shown alongside where ambiguity possible.
- Background zones for major trading sessions (Sydney, Tokyo, London, New York) with open/close times in both UTC and terminal time.
- Main graph background: two volatility lines for Pocket Option overall market — OTC and non-OTC — built from saved trade measurements, plotted on a separate right-side scale alongside balance lines on the left scale (Recharts).

## Decisions, constraints & rationale

- Ingestion: Telethon primary; backup relay bot (Bot API long polling); token stored server-side (never displayed); bot must be admin. Dedupe via `tg_deliveries` keyed `uid:chat_id:msg_id`; media errors non-fatal.
- Good Trade card format parsed deterministically; card result beats channel memory; OCR lowercase pair tolerance. Non-ASCII text broke AI parsing — deterministic fallback parse without AI added.
- Partial-signal assembly: parts buffered per «user + channel» 15 min, merged in any order; trade only when pair + direction present; missing expiry/time → default; stale parts expire; service texts (reports) excluded. Single-message signals and photo-album stitching unaffected.
- Lateness: image limit 3 min; vision retries parallel; ambiguous results kept.
- Stake sizing: standalone «Мартингейл»; combined «% от баланса/Фикс. + Мартингейл» (whitelisted server-side keys).
- Session plans: parser accepts «свеча/позиция/если зайдёт/не зайдёт», directions вверх/вниз/выше/ниже; candle evaluated 1 s before close; price queries capped 0.4 s; force unblocks stake first; overrides only until the 1-second window.
- Channel memory (chmodel) with corrections via «ИИ» button; per-channel rules top priority, applied without restart.
- User-signal rule engine: indicator conditions incl. Vortex; confirmation conditions — (1) Vortex 2 & 14 согласованы (fast VI reversal in signal direction within last 2 candles, slow Vortex 14 confirms), (2) Stochastic 14/3/3 cross in correct half of range. AI prompt requires both confirmations when a screenshot shows all three indicators. Validated not to affect existing strategies.
- «Коррекция по истории» autotunes filter params (zone, reversal depth, Vortex periods) via 100 iterations over trade history. Rules are per-strategy in DB — code changes require user to «Пересоставить правила» and re-enable the signal.
- Alert helper is a standalone module; special-project autostart: backend "is live" check per cycle, journaled, persists.
- Graph data: `/stats` endpoint serves time series points and `vol_link`; volatility previously shown as separate bars, now two background lines on the main graph — OTC/non-OTC volatility sourced from already-saved trade measurements, no new collection needed.
- Market-session/time markup implemented as shared functions reused across main, channel, and special-project graphs so all views use one time scale.
- Build: root `npm run build` builds the whole web project and copies the site to the publish folder; warnings about outdated `uuid` and dependency install scripts are expected. `craco` had to be installed in the interface env before frontend build succeeded.

## Open questions & assumptions

- Railway deploy handled by user; server-side changes only for partial-signal logic pass.
- Partial-assembly buffer (15 min) assumed sufficient; aborted partial signals expire silently by design.
- Broker-side Pocket Option messages can be confused with app-generated errors — UX distinction still imperfect.
- Whether user has re-composed «Калашников» rules with the new confirmation filters is unconfirmed; fewer entries but higher win rate expected.
- OTC/non-OTC volatility lines depend on available measurement history; coverage may be sparse until more trades accumulate.