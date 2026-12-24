"""Внутренний ИИ-справочник: знает устройство сайта и каждый раз заново изучает историю пользователя."""
from llm_cfg import llm_key, model_for
import os
import time
import uuid
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from emergentintegrations.llm.chat import LlmChat, UserMessage

from auth import access_info, get_current_user
from db import db, get_settings, iso, now

router = APIRouter(prefix="/api/assistant")

KB = """
САЙТ: бот читает сигналы из Telegram-каналов и YouTube-эфиров (голос, чат, видео) и ставит сделки в Pocket Option (Demo/Real).
РАЗДЕЛЫ:
- Панель: Telegram (вход по QR/коду, выбор каналов), YouTube (каналы, «видео», cookies), Pocket Option (SSID Demo/Real, подключение, баланс), Управление ботом, лента сигналов, сделки, демо-стратегии, волатильность, подбор настроек.
- Pocket Option: SSID берётся из F12 → Network → WS → сообщение 42["auth",...]; сохраняется один раз отдельно для Demo и Real. Если сессия PO закончилась — вставить новый SSID.
- Управление ботом: «Автоторговля» — главный выключатель реальных ставок. Круглая красная кнопка рядом мигает, когда сработала блокировка по серии проигрышей; показывает таймер; нажатие снимает блок со всех каналов и начинает счёт проигрышей заново; в списке под ней можно разблокировать каналы по одному.
  «Блок всех каналов после N LOSS подряд» (0 — выкл) и «Время блокировки, ч» — общие; для канала с включёнными автонастройками берутся его значения (подбираются по истории).
  «Тестовая ставка 100» — EURUSD OTC ▲ 1 мин на подключённый счёт, не влияет на статистику.
  Стратегии: Фикс. сумма, % от баланса, Мартингейл, Фикс. + Мартингейл, % от баланса + Мартингейл (база, множитель, шагов). Перекрытие — ставка-догон после проигрыша по сигналу «перекрытие», «Перекрытий подряд» ограничивает их число.
  Лимиты: сделок/день, убыток/день; автовыключение канала при WR ниже порога по последним N сигналам.
  Приоритет: «условия из сигнала» (экспирация/время/множитель из сигнала) или «ручные настройки» (свои значения; тогда «Стоп канала после N проигрышей»).
  Отчёт: ежедневно в «Избранное» Telegram в указанный час; отдельным сообщением — спецпроекты.
- Демо (виртуальные счета): каждый сигнал параллельно отыгрывается всеми стратегиями на виртуальных $50 000 — по ним видно, что работает.
- Волатильность: на каждой сделке пишется ширина Боллинджера (BBW) и ATR; бот ищет уровень, выше которого винрейт падает (красная зона). Переключатели: пропуск сигнала целиком при красной цифре; не ставить реально в зоне серий проигрышей. Шапка рынков: Forex/Акции/Крипто красный/зелёный.
- Подбор настроек по истории: оптимизатор перебирает % ставки, множитель, шаги, стоп-день, паузу после N LOSS и время блокировки, просадка ≤35%. Тумблер «вкл» у канала применяет найденные настройки к этому каналу.
- Расписание канала: часы, когда канал торгует.
- Сверка с трейдером: бот сравнивает свои итоги с отчётами трейдера (плюс/минус) в канале.
- Слушать эфир (/listen): вкладка браузера слушает звук/микрофон YouTube-эфира и распознаёт сигналы; канал должен быть добавлен и быть в эфире (LIVE).
- Спецпроекты: быстрое копирование сделок трейдера с экрана эфира 1:1 по доле депозита, свой счёт и учёт. Рамка — область экрана со сделками; в Chrome захват привязан к окну эфира. Разворот (копировать/наоборот/авто по задержке), «Пропуск по σ» — не копировать в красной зоне волатильности.
- Telegram: графики панели и спецпроектов присылаются картинками каждые N ч (настройка, кнопка «Графики в Telegram сейчас»); утренний совет ИИ в 7:00; тревога, если самодиагностика не смогла исправить проблему.
- SSID Pocket Option проверяется каждые 30 мин; на панели PO видно возраст, прогноз окончания по прошлым SSID и предупреждение.
- Спецпроекты: мин. выплата пары — авто по истории проекта или вручную; можно вставить SSID другого аккаунта PO для проекта; график P/L копии и разворота + волатильность.
- YouTube-каналы: сделка открывается ТОЛЬКО когда на экране трейдера появилась новая сделка (тумблер «видео»). «Голос»/чат и выученные фразы («фразы» у канала) лишь заранее готовят пару. Без «видео» по YouTube не торгуем. В учёте — задержка от входа трейдера и влияние задержки на результат (проиграно/выиграно из-за задержки, $).
- Спецпроекты: разбивка задержки (кадр→сервер, ИИ, фильтры, ставка) и советы по ускорению вплоть до VPS в Европе.
- «Сброс» демо-счетов сбрасывает только балансы; история сделок хранится для аналитики.
- Статистика: WR по каналам, парам, часам, сериям проигрышей. Рейтинг: каналы по всем пользователям. Подписка: оплата криптой. Поддержка: чат с админом.
"""

SYS = ("Ты — встроенный помощник сайта автоторговли по сигналам. Отвечай на языке вопроса, коротко и по делу (до 150 слов, списки при необходимости). "
       "Опирайся на СПРАВОЧНИК и на АНАЛИТИКУ ИСТОРИИ пользователя ниже; цифры бери только из аналитики, не выдумывай. "
       "Когда даёшь рекомендации по стратегиям и настройкам — ссылайся на конкретные цифры истории и предупреждай, если выборка мала (<30 сделок). "
       "Не обещай прибыль. Если не знаешь — так и скажи.\n\nСПРАВОЧНИК:\n" + KB)


def _agg(rows: list) -> dict:
    d = [r for r in rows if r.get("result") in ("win", "loss")]
    w = sum(r["result"] == "win" for r in d)
    return {"n": len(d), "wr": round(w / len(d) * 100, 1) if d else None, "pl": round(sum(r.get("profit") or 0 for r in rows), 2)}


def _fmt(name: str, a: dict) -> str:
    return f"{name}: {a['n']} сд, WR {a['wr'] if a['wr'] is not None else '—'}%, P/L {a['pl']:+}"


async def interval_recommendations(uid: str) -> dict:
    since = iso(now() - timedelta(days=30))
    rows = await db.trades.find({"user_id": uid, "status": "closed", "opened_at": {"$gte": since},
                                 "kind": {"$in": ["virtual", "pocket", "special"]}, "result": {"$in": ["win", "loss"]}},
                                {"_id": 0, "opened_at": 1, "result": 1, "profit": 1, "expiry_seconds": 1}).to_list(30000)
    by_expiry = defaultdict(list)
    by_hour = defaultdict(list)
    for row in rows:
        if row.get("expiry_seconds"):
            by_expiry[int(row["expiry_seconds"])].append(row)
        by_hour[int(row["opened_at"][11:13])].append(row)
    def rank(items):
        return sorted(((sum(x.get("profit") or 0 for x in values), len(values), key) for key, values in items.items() if len(values) >= 5),
                      key=lambda x: (x[0], x[1]), reverse=True)
    expiries = rank(by_expiry)
    hours = rank(by_hour)
    expiry = expiries[0] if expiries else None
    return {"sample": len(rows),
            "expiry_seconds": expiry[2] if expiry else 60,
            "expiry_trades": expiry[1] if expiry else 0,
            "expiry_profit": round(expiry[0], 2) if expiry else None,
            "best_hours": [x[2] for x in hours[:3]],
            "best_hours_profit": [round(x[0], 2) for x in hours[:3]],
            **await _best_windows(uid, since)}


async def _best_windows(uid: str, since: str) -> dict:
    """Up to 5 time windows (signal tz) with max profit: real Pocket Option history, demo if real is too small."""
    tz = ZoneInfo((await get_settings(uid))["signal_tz"])
    base = {"user_id": uid, "status": "closed", "opened_at": {"$gte": since}, "result": {"$in": ["win", "loss"]}}
    fields = {"_id": 0, "opened_at": 1, "result": 1, "profit": 1}
    rows = await db.trades.find({**base, "kind": "pocket"}, fields).to_list(30000)
    source = "real"
    if len(rows) < 30:
        rows = await db.trades.find({**base, "kind": "virtual", "strategy": "fixed", "overlap": {"$ne": True}}, fields).to_list(30000)
        source = "demo"
    hours = defaultdict(lambda: {"n": 0, "w": 0, "pl": 0.0})
    for r in rows:
        h = hours[datetime.fromisoformat(r["opened_at"]).astimezone(tz).hour]
        h["n"] += 1
        h["w"] += r["result"] == "win"
        h["pl"] += r.get("profit") or 0
    good = [h for h in range(24) if hours[h]["n"] >= 3 and hours[h]["pl"] > 0]
    runs = []
    for h in good:
        if runs and runs[-1][-1] == h - 1:
            runs[-1].append(h)
        else:
            runs.append([h])
    if len(runs) > 1 and runs[0][0] == 0 and runs[-1][-1] == 23:
        runs[0] = runs.pop() + runs[0]
    windows = []
    for run in runs:
        n = sum(hours[h]["n"] for h in run)
        w = sum(hours[h]["w"] for h in run)
        windows.append({"start": f"{run[0]:02d}:00", "end": f"{(run[-1] + 1) % 24:02d}:00", "trades": n,
                        "wr": round(w / n * 100, 1), "profit": round(sum(hours[h]["pl"] for h in run), 2)})
    windows = sorted(sorted(windows, key=lambda x: -x["profit"])[:5], key=lambda x: x["start"])
    return {"best_windows": windows, "windows_source": source, "windows_sample": len(rows)}


async def snapshot(uid: str) -> str:
    s = await get_settings(uid)
    since = iso(now() - timedelta(days=30))
    rows = await db.trades.find({"user_id": uid, "status": "closed", "opened_at": {"$gte": since}, "kind": {"$in": ["virtual", "pocket", "special"]}},
                                {"_id": 0, "kind": 1, "strategy": 1, "channel_id": 1, "result": 1, "profit": 1, "expiry_seconds": 1, "overlap": 1,
                                 "vol_blocked": 1, "vol": 1, "opened_at": 1, "asset": 1, "project_id": 1}).to_list(30000)
    names = {str(c["id"]): c.get("title") for c in s["tg_channels"] + s.get("yt_channels", [])}
    vt = [r for r in rows if r["kind"] == "virtual"]
    po = [r for r in rows if r["kind"] == "pocket"]
    out = [f"Текущие настройки: стратегия {s['strategy']}, автоторговля {'вкл' if s['auto_trade'] else 'выкл'}, фикс ${s['fixed_amount']}, {s['percent']}% баланса, "
           f"мартин база {s['mg_base']} ×{s['mg_multiplier']} шагов {s['mg_max_steps']}, экспирация {s['default_expiry']}с, лимит сделок {s['max_trades_per_day']}, "
           f"лимит убытка ${s['max_daily_loss']}, блок после {s.get('max_loss_streak') or 0} LOSS на {s.get('loss_block_hours', 24)} ч, приоритет {s.get('priority')}, "
           f"фильтр волатильности {'вкл' if s.get('vol_filter') else 'выкл'}, заморозка по волатильности {'вкл' if s.get('red_skip') else 'выкл'}.",
           "ИСТОРИЯ ЗА 30 ДНЕЙ:", _fmt("Pocket Option реально", _agg(po))]
    by = defaultdict(list)
    for r in vt:
        by[r.get("strategy")].append(r)
    out.append("Демо по стратегиям (одни и те же сигналы): " + "; ".join(_fmt(k, _agg(v)) for k, v in by.items()))
    ch = defaultdict(list)
    for r in vt:
        if r.get("strategy") == "fixed" and not r.get("overlap"):
            ch[str(r.get("channel_id"))].append(r)
    top = sorted(ch.items(), key=lambda kv: -len(kv[1]))[:12]
    out.append("Каналы (демо, фикс., без перекрытий): " + "; ".join(_fmt(names.get(k, k), _agg(v)) for k, v in top))
    pch = defaultdict(list)
    for r in po:
        pch[str(r.get("channel_id"))].append(r)
    if pch:
        out.append("Каналы реально: " + "; ".join(_fmt(names.get(k, k), _agg(v)) for k, v in pch.items()))
    fx = [r for r in vt if r.get("strategy") == "fixed"]
    ov = [r for r in fx if r.get("overlap")]
    if ov:
        out.append("Влияние перекрытий: " + _fmt("сигналы-перекрытия", _agg(ov)) + "; " + _fmt("обычные", _agg([r for r in fx if not r.get("overlap")])))
    ex = defaultdict(list)
    for r in fx:
        e = r.get("expiry_seconds") or 0
        ex["≤60с" if e <= 60 else "≤180с" if e <= 180 else ">180с"].append(r)
    out.append("Влияние экспирации: " + "; ".join(_fmt(k, _agg(v)) for k, v in ex.items()))
    red = [r for r in fx if (r.get("vol") or {}).get("danger") is True or r.get("vol_blocked")]
    if red:
        out.append("Влияние волатильности: " + _fmt("красная зона", _agg(red)) + "; " + _fmt("остальные", _agg([r for r in fx if r not in red])))
    hrs = defaultdict(list)
    for r in fx:
        hrs[int(r["opened_at"][11:13])].append(r)
    good = sorted(((h, _agg(v)) for h, v in hrs.items() if len(v) >= 10), key=lambda x: x[1]["wr"] or 0)
    if good:
        out.append("Часы UTC — худшие: " + ", ".join(f"{h}ч WR {a['wr']}%" for h, a in good[:3]) + "; лучшие: " + ", ".join(f"{h}ч WR {a['wr']}%" for h, a in good[-3:]))
    days = defaultdict(list)
    for r in fx:
        days[datetime.fromisoformat(r["opened_at"]).astimezone(ZoneInfo(s["signal_tz"])).weekday()].append(r)
    day_names = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
    good_days = sorted(((d, _agg(v)) for d, v in days.items() if len(v) >= 10), key=lambda x: x[1]["wr"] or 0)
    if good_days:
        out.append("Дни недели по местному времени — худшие: " + ", ".join(f"{day_names[d]} WR {a['wr']}%" for d, a in good_days[:3]) + "; лучшие: " + ", ".join(f"{day_names[d]} WR {a['wr']}%" for d, a in good_days[-3:]))
    sp = [r for r in rows if r["kind"] == "special"]
    if sp:
        out.append(_fmt("Спецпроекты", _agg(sp)))
    try:
        from optimizer import recommendations
        recs = await recommendations({"user_id": uid})
        lines = []
        for r in recs:
            rec = r.get("recommendation")
            if rec:
                p, res = rec["params"], rec["result"]
                lines.append(f"{r['title']}: ист.{r['history']} WR {r['winrate']}% → {p['pct']}% ×{p['mult']} шагов {p['steps']} стоп {p['stop']}% пауза {p['streak']} LOSS блок {p.get('block_h', 24)}ч, "
                             f"прогноз {res['roi']:+}% просадка {res['max_dd']}%{' (настройки канала включены)' if r['preset_enabled'] else ''}")
        if lines:
            out.append("Оптимизатор по каналам: " + "; ".join(lines))
    except Exception:
        pass
    b = s.get("loss_block") or {}
    if b.get("until") and b["until"] > iso():
        out.append(f"СЕЙЧАС торговля заблокирована до {b['until'][:16]} UTC: {b['n']} LOSS подряд в «{b['title']}».")
    fb = await db.assistant_msgs.find({"user_id": uid, "good": False}, {"_id": 0, "q": 1}).sort("ts", -1).to_list(5)
    if fb:
        out.append("Пользователь отметил как бесполезные ответы на вопросы: " + " | ".join(f["q"][:80] for f in fb) + " — отвечай на такие точнее.")
    return "\n".join(out)


_snap: dict = {}


async def cached_snapshot(uid: str) -> str:
    t, txt = _snap.get(uid, (0, ""))
    if time.time() - t > 120:
        txt = await snapshot(uid)
        _snap[uid] = (time.time(), txt)
    return txt


async def diagnosis(uid: str) -> dict:
    """Read-only check of the real-trade guard chain (engine.run_real) — no side effects."""
    import engine
    import watch
    from hub import po_for
    s = await get_settings(uid)
    po = po_for(uid)
    blockers: list = []

    def add(code, text, fix=None):
        blockers.append({"code": code, "text": text, "fix": fix})

    if not s["auto_trade"]:
        add("auto_trade", "Автоторговля выключена — главный тумблер в «Управлении ботом».")
    b = engine.block_active(s)
    if b:
        add("loss_block", f"Торговля на паузе до {b['until'][:16]} UTC: {b['n']} проигрышей подряд в «{b.get('title')}». Красная кнопка на панели управления снимает блок.")
    try:
        guard = await engine.daily_guard(uid, s)
    except Exception:
        guard = None
    if guard:
        add("daily_limits", f"Достигнут дневной лимит: {guard}")
    if (s.get("recovery_running_until") or "") > iso():
        add("recovery", "Идёт сверка зависших сделок — новые входы на паузе.")
    u = await db.users.find_one({"user_id": uid}, {"_id": 0})
    if not access_info(u)["full_access"]:
        add("subscription", "Полный доступ неактивен (подписка/пробный закончились) — реальные ставки заблокированы, демо работает.")
    has_ssid = bool(s.get("po_ssid_real") or s.get("po_ssid_demo"))
    pocket = {"connected": po.connected, "account": po.account or s.get("po_account"), "error": po.error, "ssid_saved": has_ssid}
    if has_ssid and not po.connected:
        add("pocket", f"Pocket Option не подключен — {po.error}. Нажмите «Подключить» на панели PO." if po.error else "Pocket Option не подключен. Нажмите «Подключить» на панели PO.", fix="reconnect_pocket")
    elif not has_ssid:
        add("pocket_ssid", "SSID Pocket Option не сохранён — добавьте его на панели PO (F12 → Network → WS → 42[\"auth\",…]).")
    chs = [c for c in s["tg_channels"] + s.get("yt_channels", []) + s.get("own_channels", []) if c.get("real")]
    if s["auto_trade"] and not chs:
        add("no_real_channels", "Реальные ставки выключены для всех каналов (тумблер «реал» у канала).")
    try:
        ssid_health = watch.ssid_view(s)
    except Exception:
        ssid_health = None
    since = iso(now() - timedelta(hours=24))
    rows = await db.signals.find({"user_id": uid, "received_at": {"$gte": since}},
                                 {"_id": 0, "status": 1, "note": 1, "parsed.is_signal": 1}).sort("received_at", -1).limit(500).to_list(500)
    notes = defaultdict(int)
    statuses = defaultdict(int)
    parsed_n = 0
    for r in rows:
        statuses[r.get("status") or "—"] += 1
        if (r.get("parsed") or {}).get("is_signal"):
            parsed_n += 1
        n = (r.get("note") or "").strip()
        if n:
            notes[n[:120]] += 1
    signals_24h = {"total": len(rows), "parsed": parsed_n, "statuses": dict(statuses),
                   "top_notes": [{"text": k, "n": v} for k, v in sorted(notes.items(), key=lambda x: -x[1])[:6]]}
    return {"ok": not blockers, "ts": iso(), "auto_trade": s["auto_trade"], "pocket": pocket,
            "blockers": blockers, "signals_24h": signals_24h, "ssid_health": ssid_health}


async def offline_answer(uid: str, q: str) -> str:
    """Answer without the LLM when the model is unreachable: local diagnostics + history digest."""
    d = await diagnosis(uid)
    lines = ["[Модель ИИ временно недоступна — отвечаю по локальной диагностике]"]
    low = q.lower()
    if any(w in low for w in ("сделк", "торг", "почему", "стоя", "блок", "не идут", "сигнал")):
        lines.append("Торговый путь в порядке." if d["ok"] else "Почему сделки могут не идти сейчас:")
        lines += [f"• {b['text']}" for b in d["blockers"]] or ["• Блокировок не найдено: автоторговля включена, счёт подключён, лимиты не исчерпаны."]
        s24 = d["signals_24h"]
        lines.append(f"Сигналы за 24 часа: получено {s24['total']}, распознано {s24['parsed']}.")
        if s24["top_notes"]:
            lines.append("Частые сервисные пометки: " + "; ".join(f"«{x['text']}» (×{x['n']})" for x in s24["top_notes"][:3]))
    else:
        lines.append("Кратко о ваших настройках и истории:\n" + (await cached_snapshot(uid))[:1200])
    lines.append("Полный ответ ИИ появится, когда модель снова станет доступна.")
    return "\n".join(lines)


async def ask(uid: str, session_id: str, text: str, page: str = "") -> str:
    hist = await db.assistant_msgs.find({"user_id": uid, "session_id": session_id}, {"_id": 0, "q": 1, "a": 1}).sort("ts", -1).to_list(6)
    prev = "\n".join(f"Пользователь: {h['q']}\nПомощник: {h['a']}" for h in reversed(hist))
    chat = LlmChat(api_key=llm_key(), session_id=f"help-{session_id}",
                   system_message=SYS + "\n\nАНАЛИТИКА ИСТОРИИ ПОЛЬЗОВАТЕЛЯ (обновляется постоянно):\n" + await cached_snapshot(uid)).with_model(*model_for("openai", "gpt-5.4-mini"))
    msg = (f"Предыдущий диалог:\n{prev}\n\n" if prev else "") + (f"[Пользователь на странице {page}]\n" if page else "") + text
    return (await chat.send_message(UserMessage(text=msg))).strip()


class ChatIn(BaseModel):
    session_id: str = Field(min_length=1, max_length=80)
    message: str = Field(min_length=1, max_length=2000)
    page: Optional[str] = Field(None, max_length=100)


@router.get("/diagnosis")
async def diagnosis_ep(u: dict = Depends(get_current_user)):
    try:
        return await diagnosis(u["user_id"])
    except Exception as e:
        raise HTTPException(503, f"Диагностика недоступна: {str(e)[:120]}")


SAFE_ACTIONS = {"reconnect_pocket"}


@router.post("/fix")
async def fix(body: dict, u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    if body.get("action") not in SAFE_ACTIONS:
        raise HTTPException(400, "Действие недоступно")
    s = await get_settings(uid)
    ssid = s.get("po_ssid_demo") if s.get("po_account", "demo") == "demo" else s.get("po_ssid_real")
    if not ssid:
        ssid = s.get("po_ssid_demo") or s.get("po_ssid_real")
    if not ssid:
        raise HTTPException(400, "SSID не сохранён — подключение возможно только после ввода нового SSID")
    from hub import po_for
    from db import update_settings
    po = po_for(uid)
    try:
        await po.connect(ssid, s.get("po_account") or "demo")
    except Exception as e:
        raise HTTPException(400, f"Не удалось подключиться: {po.error or e}")
    await update_settings(uid, {"po_autoconnect": True})
    await db.assistant_msgs.insert_one({"id": str(uuid.uuid4()), "user_id": uid, "session_id": "system", "q": "[автоисправление] переподключение Pocket Option",
                                        "a": f"Подключено: счёт {po.account}, баланс {await po.balance()}", "good": None, "ts": iso()})
    return {"ok": True, "connected": po.connected, "account": po.account, "balance": await po.balance()}


@router.post("/chat")
async def chat(body: ChatIn, u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    try:
        a = await ask(uid, body.session_id, body.message, body.page or "")
    except Exception as e:
        detail = "ключ ИИ не настроен" if isinstance(e, (KeyError, LookupError)) else str(e)[:120]
        try:
            a = await offline_answer(uid, body.message)
            m = {"id": str(uuid.uuid4()), "user_id": uid, "session_id": body.session_id, "q": body.message, "a": a, "page": body.page,
                 "good": None, "ts": iso(), "offline": True, "err": detail}
            await db.assistant_msgs.insert_one(dict(m))
            m.pop("user_id")
            return m
        except Exception:
            raise HTTPException(503, f"ИИ временно недоступен: {detail}")
    m = {"id": str(uuid.uuid4()), "user_id": uid, "session_id": body.session_id, "q": body.message, "a": a, "page": body.page, "good": None, "ts": iso()}
    await db.assistant_msgs.insert_one(dict(m))
    m.pop("user_id")
    return m


@router.get("/history")
async def history(session_id: str, u: dict = Depends(get_current_user)):
    return await db.assistant_msgs.find({"user_id": u["user_id"], "session_id": session_id}, {"_id": 0, "user_id": 0}).sort("ts", 1).to_list(100)


class FeedbackIn(BaseModel):
    id: str
    good: bool


@router.post("/feedback")
async def feedback(body: FeedbackIn, u: dict = Depends(get_current_user)):
    r = await db.assistant_msgs.update_one({"id": body.id, "user_id": u["user_id"]}, {"$set": {"good": body.good}})
    if not r.matched_count:
        raise HTTPException(404, "Сообщение не найдено")
    return {"ok": True}


_ins: dict = {}


@router.get("/insights")
async def insights(refresh: bool = False, u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    if not refresh and uid in _ins and time.time() - _ins[uid]["t"] < 3600:
        return _ins[uid]
    _snap.pop(uid, None)
    q = ("Разбери мою историю: 1) что работает, 2) что не работает, 3) рекомендации по каждой стратегии, 4) как влияет каждая настройка "
         "(перекрытия, экспирация, волатильность, часы, блок после серии) — с цифрами. Формат: короткие разделы с заголовками и пунктами.")
    try:
        d = {"text": await ask(uid, f"insights-{uuid.uuid4()}", q), "t": time.time(), "at": iso()}
    except Exception as e:
        raise HTTPException(503, f"ИИ временно недоступен: {str(e)[:120]}")
    _ins[uid] = d
    return d
