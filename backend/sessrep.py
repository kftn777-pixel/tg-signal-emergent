"""Разбор сессии Goodtrade-подобных каналов: после окончания сессии — каждая сделка подробно + итог в Telegram."""
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException

from auth import get_current_user
from db import db, get_settings, iso, now
from recon import _chan, _uid, compute
from session_parser import END

log = logging.getLogger("sessrep")
router = APIRouter(prefix="/api/recon/session")
GAP = 40 * 60
RES = {"win": "✅ плюс", "loss": "❌ минус", "draw": "➖ ничья"}
MATCH = {"ok": "вошли вовремя", "late": "вошли с опозданием", "against": "вошли ПРОТИВ трейдера", "missed": "не вошли", "our_only": "вошли без сигнала трейдера"}


def is_session_ch(ch: dict) -> bool:
    return "goodtrade" in (ch.get("title") or "").lower()


async def last_session(uid: str, cid: int, force: bool = False):
    since = iso(now() - timedelta(hours=14))
    sigs = await db.signals.find({"user_id": uid, "channel_id": cid, "received_at": {"$gte": since}},
                                 {"_id": 0, "received_at": 1, "text": 1}).sort("received_at", 1).to_list(5000)
    if not sigs:
        return None
    ts = [datetime.fromisoformat(x["received_at"]).timestamp() for x in sigs]
    i = len(ts) - 1
    while i > 0 and ts[i] - ts[i - 1] <= GAP:
        i -= 1
    start, end = ts[i], ts[-1]
    idle = now().timestamp() - end
    done = idle > GAP or (END.search(sigs[-1].get("text") or "") and idle > 180)
    if not force and (not done or idle > 8 * 3600):
        return None
    return start, end


def _pf(v):
    return "—" if v is None else f"{v:.5f}".rstrip("0").rstrip(".")


def trade_line(n: int, t: dict, tz) -> str:
    hm = datetime.fromtimestamp(t["ts"], tz).strftime("%H:%M:%S")
    dr = "⬆ вверх" if t["direction"] == "call" else "⬇ вниз"
    kind = f"перекрытие {t['stage']}" if t.get("overlap") else "вход"
    out = [f"#{n} {hm} {t.get('po_asset') or t.get('asset') or 'пара ?'} {dr} · {kind} · {t.get('expiry', 60)} с"]
    if t.get("trader", True):
        c = t.get("candle")
        mv = ""
        if t.get("open") is not None and t.get("close") is not None:
            mv = f" ({_pf(t['open'])} → {_pf(t['close'])}, {t['close'] - t['open']:+.5f})"
        out.append(f"  Свеча PO: {RES.get(c, 'нет данных')}{mv}")
        if t.get("reported"):
            agree = "свеча не проверена" if c not in ("win", "loss", "draw") else "совпал со свечой" if t["reported"] == c else "НЕ совпал со свечой"
            out.append(f"  Отчёт трейдера: {RES.get(t['reported'], t['reported'])} — {agree}")
        if t.get("late_s", 0) > 3:
            out.append(f"  Сообщение пришло через {t['late_s']} с после входа трейдера")
    o = t.get("our")
    if o:
        res = RES.get(o.get("result"), o.get("status") or "открыта")
        pl = f", {o['profit']:+.2f}" if o.get("profit") is not None else ""
        acc = f" [{str(o.get('account') or '').upper()}]" if o.get("account") else ""
        out.append(f"  Мы: {MATCH.get(t.get('match'), '')} ({o['offset_s']:+} с){acc} → {res}{pl}" + (f" — {o['error']}" if o.get("error") else ""))
        if t.get("trader", True) and t.get("candle") in ("win", "loss") and o.get("result") in ("win", "loss") and o["result"] != t["candle"]:
            out.append("  ⚠️ Наш результат отличается от свечи трейдера — вход по другой цене/времени")
    else:
        out.append(f"  Мы: не вошли — {(t.get('why') or 'причина неизвестна')[:160]}")
    return "\n".join(out)


async def build(uid: str, cid: int, start: float, end: float, s: dict) -> list:
    tz = ZoneInfo(s["signal_tz"])
    ch = _chan(s, cid) or {}
    trades, _ = await compute(uid, cid, datetime.fromtimestamp(start - 120, timezone.utc).isoformat(), s)
    trades = [t for t in trades if start - 120 <= t["ts"] <= end + 300]
    if not trades:
        return []
    from recon import summarize
    m = summarize([t for t in trades if t.get("trader", True)], tz)
    a, b = datetime.fromtimestamp(start, tz), datetime.fromtimestamp(end, tz)
    head = f"📊 Разбор сессии {ch.get('title') or cid} · {a:%d.%m %H:%M}–{b:%H:%M}"
    lines = [trade_line(i + 1, t, tz) for i, t in enumerate(trades)]
    wr = lambda v: "—" if v is None else f"{v}%"  # noqa: E731
    ours = [t["our"] for t in trades if t.get("our")]
    wins = sum(o.get("result") == "win" for o in ours)
    losses = sum(o.get("result") == "loss" for o in ours)
    cnt = {}
    for t in trades:
        k = t.get("po_asset") or t.get("asset") or "?"
        cnt[k] = cnt.get(k, 0) + 1
    pairs = ", ".join(f"{k} {v}" for k, v in sorted(cnt.items(), key=lambda x: -x[1])[:5])
    our_wr = round(wins / (wins + losses) * 100, 1) if wins + losses else None
    our_pl = round(sum(o.get("profit") or 0 for o in ours), 2)
    summ = [f"🧾 Итог сессии {ch.get('title') or cid} · {a:%H:%M}–{b:%H:%M} ({int((end - start) // 60)} мин)",
            f"Трейдер: сделок {m['trades']}, WR по свечам {wr(m['trader_wr'])} (с 1-го раза {wr(m['first_wr'])}, серии {wr(m['series_wr'])}, перекрытий {m['overlaps']})",
            f"Отчёты трейдера совпали со свечами: {wr(m['report_agree'])} из {m['reports']}" if m["reports"] else "Отчётов трейдера не было",
            f"Мы: вошли {m['our_n']}/{m['trades']} ({wr(m['coverage'])}) — вовремя {m['exact']}, поздно {m['late']}, против {m['against']}, пропущено {m['missed']}",
            f"Наш результат: {wins} плюс / {losses} минус, WR {wr(our_wr)}, P/L {our_pl:+.2f}" + (f", сдвиг входа {m['offset_avg']} с" if m["offset_avg"] is not None else ""),
            f"Пары: {pairs}"]
    extra = sum(t.get("match") == "our_only" for t in trades)
    if extra:
        summ.append(f"Входы без сигнала трейдера: {extra}")
    if m["checked"] < m["trades"]:
        summ.append(f"⚠️ Свечи Pocket Option проверены для {m['checked']} из {m['trades']} сделок трейдера")
    if m["missed"]:
        summ.append("Главная потеря — пропущенные входы: проверьте причины выше")
    elif m["late"] > m["exact"]:
        summ.append("Главная потеря — опоздание входа: проверьте пинг и задержку сообщений")
    return _chunks(head, lines) + ["\n".join(summ)]


def _chunks(head: str, lines: list, size: int = 3500) -> list:
    out, cur = [], head
    for ln in lines:
        if len(cur) + len(ln) + 2 > size:
            out.append(cur)
            cur = head + " (продолжение)"
        cur += "\n\n" + ln
    out.append(cur)
    return out


async def send(uid: str, cid: int, parts: list) -> None:
    from reports import send_tg
    for p in parts:
        await send_tg(uid, p)


async def tick() -> None:
    from hub import tg_for
    async for s in db.settings.find({"session_report": {"$ne": False}, "tg_session": {"$nin": ["", None]}, "focus": {"$exists": False}}, {"_id": 1}):
        uid = s["_id"]
        if not tg_for(uid).authorized:
            continue
        s = await get_settings(uid)
        for ch in s["tg_channels"]:
            if not is_session_ch(ch) or ch.get("enabled") is False:
                continue
            try:
                ses = await last_session(uid, ch["id"])
                if not ses:
                    continue
                key = {"user_id": uid, "channel_id": ch["id"], "start": int(ses[0])}
                if await db.session_reports.find_one(key):
                    continue
                await db.session_reports.insert_one({**key, "end": int(ses[1]), "sent_at": iso()})
                parts = await build(uid, ch["id"], *ses, s)
                if parts:
                    await send(uid, ch["id"], parts)
            except Exception as e:
                log.warning("session report %s %s: %s", uid, ch.get("id"), e)


@router.get("/{cid}")
async def preview(cid: int, u: dict = Depends(get_current_user)):
    uid = _uid(u)
    s = await get_settings(uid)
    if not _chan(s, cid):
        raise HTTPException(404, "Канал не найден")
    ses = await last_session(uid, cid, force=True)
    parts = await build(uid, cid, *ses, s) if ses else []
    return {"parts": parts, "enabled": s.get("session_report") is not False,
            "channels": [{"id": c["id"], "title": c.get("title")} for c in s["tg_channels"] if is_session_ch(c)]}


@router.post("/{cid}/send")
async def send_now(cid: int, u: dict = Depends(get_current_user)):
    from hub import tg_for
    uid = _uid(u)
    if not tg_for(uid).authorized:
        raise HTTPException(400, "Telegram не подключен — отправить разбор некуда")
    s = await get_settings(uid)
    if not _chan(s, cid):
        raise HTTPException(404, "Канал не найден")
    ses = await last_session(uid, cid, force=True)
    parts = await build(uid, cid, *ses, s) if ses else []
    if not parts:
        raise HTTPException(400, "За последние 14 часов сессии с сделками не найдено")
    await send(uid, cid, parts)
    return {"sent": len(parts)}


# ── Goodtrade plan session: trader's entries vs ours, sent once the trader ends the session ──────────────────────────
REPORT_DELAY_S = 150
DIR_RU = {"call": "вверх", "put": "вниз"}


def _minute_of(t: dict, tz) -> str:
    """Candle an entry belongs to: a boundary entry (sent just before the close) belongs to the next candle."""
    if t.get("s_before_close") is not None and t.get("sent_at"):
        ts = datetime.fromisoformat(t["sent_at"]).timestamp() + float(t["s_before_close"]) + 0.5
    else:
        ts = datetime.fromisoformat(t["opened_at"]).timestamp() + 1.5
    return datetime.fromtimestamp(ts, tz).strftime("%H:%M")


async def session_logs(uid: str, log_id: str) -> list:
    """This session's journal entries: the current pair and the pairs it switched from (one trading session)."""
    out, cur = [], await db.session_log.find_one({"id": log_id, "user_id": uid}, {"_id": 0})
    while cur and len(out) < 6:
        out.insert(0, cur)
        prev = cur.get("prev_log_id")
        cur = await db.session_log.find_one({"id": prev, "user_id": uid}, {"_id": 0}) if prev else None
        if cur and cur.get("end_reason") != "новая пара":
            break
    return out


async def series_section(uid: str, sig_ids: list, scopes: list) -> list:
    """«Серии перекрытий: …» from the session's actual trades (virtual, REAL-сверка and PO separately) + the stop, if it fired."""
    import engine
    import series_stats
    import series_streak
    s = await get_settings(uid)
    rows = await db.trades.find({"user_id": uid, "signal_id": {"$in": sig_ids}}, {"_id": 0}).to_list(5000)
    out = series_stats.lines(rows, series_streak.limit(s), engine.series_cap(s))
    stop = await db.series_streaks.find_one({"user_id": uid, "scope": {"$in": scopes}, "stopped": True}, {"_id": 0})
    if stop:
        out.append(f"⛔ {series_streak.stop_text(int(stop.get('lost') or 0), int(stop.get('limit') or 0))}")
    return out


async def plan_report(uid: str, log_id: str, tz_name: str = "Europe/Moscow") -> list:
    tz = ZoneInfo(tz_name)
    logs = await session_logs(uid, log_id)
    if not logs:
        return []
    ids = [lg["id"] for lg in logs]
    sigs = await db.signals.find({"user_id": uid, "session_id": {"$in": ids}}, {"_id": 0}).sort("received_at", 1).to_list(2000)
    trades = await db.trades.find({"user_id": uid, "signal_id": {"$in": [x["id"] for x in sigs]}, "shadow": {"$ne": True},
                                   "$or": [{"kind": "pocket"}, {"kind": "virtual", "strategy": "fixed"}]}, {"_id": 0}).to_list(2000)
    by_sig = {x["id"]: x for x in sigs}
    pocket = [t for t in trades if t["kind"] == "pocket" and t.get("po_trade_id")]
    virt = [t for t in trades if t["kind"] == "virtual"]
    ours_src = pocket or virt
    trader = {}
    for x in sigs:
        te = x.get("trader_entry")
        if not te:
            continue
        k = (te["asset"], te["minute"])
        if k not in trader:
            trader[k] = {**te, "sig": x, "first": x}
        elif trader[k]["source"] == "скрин" and te["source"] == "текст":
            trader[k] = {**te, "sig": x, "first": trader[k]["first"]}
    ours = {}
    for t in ours_src:
        k = (t["asset"].replace("_otc", ""), _minute_of(t, tz))
        ours.setdefault(k, []).append(t)
    # the trader's first entry the bot learnt about late: repeated virtually from PO price history (no PO bet by default)
    hist = {(t["asset"].replace("_otc", ""), _minute_of(t, tz)): t for t in virt if t.get("first_entry")}
    by_history = 0
    plan_rows = {x["text"][6:11]: x for x in sigs if x["text"].startswith("[план")}
    lines, matched, divergences = [], 0, []
    for n, (k, te) in enumerate(sorted(trader.items(), key=lambda kv: (kv[1]["day"], kv[1]["minute"])), 1):
        mine = ours.get(k, [])
        head = f"#{n} {te['minute']} {te['asset']}{' OTC' if te.get('otc') else ''} {DIR_RU[te['direction']]}" + (
            f" · перекрытие {te['overlap']}" if te.get("overlap") else " · вход") + f" ({te['source']})"
        if mine:
            t = mine[0]
            same = (t.get("signal_direction") or t["direction"]) == te["direction"]
            matched += same
            res = RES.get(t.get("result"), t.get("status") or "открыта")
            step = f", шаг {t['mg_step']}" if t.get("mg_step") is not None else ""
            ov = (by_sig.get(t["signal_id"], {}).get("parsed") or {}).get("overlap") or {}
            sb = f", за {t['s_before_close']:.2f} с до закрытия" if t.get("s_before_close") is not None else ""
            body = (f"  Мы: {'вошли' if same else 'вошли ПРОТИВ'} {DIR_RU.get(t['direction'], '?')} {t['amount']:g}{step}"
                    f"{' · перекрытие ' + str(ov.get('depth')) if ov.get('depth') else ''}{sb} → {res}"
                    + (f" {t['profit']:+.2f}" if t.get("profit") is not None else ""))
            if len(mine) > 1:
                body += f"\n  ⚠️ Дубль: {len(mine)} ставки на эту свечу"
            if t.get("first_entry_late"):
                body += f"\n  Первый вход трейдера: PO с экспирацией {t.get('expiry')} с (остаток его свечи), виртуально — по истории цен"
            if not same:
                divergences.append(f"{te['minute']} {te['asset']}: трейдер {DIR_RU[te['direction']]}, мы {DIR_RU.get(t['direction'], '?')}")
        elif k in hist:
            t = hist[k]
            same = t["direction"] == te["direction"]
            matched += same
            by_history += same
            po_note = by_sig.get(t["signal_id"], {}).get("first_entry_po") or "PO: не входили"
            body = (f"  Мы: первый вход трейдера повторён по истории цен (виртуально, вход {datetime.fromisoformat(t['opened_at']).astimezone(tz):%H:%M:%S}, "
                    f"сообщение через {t.get('message_lag_s', 0):g} с) {DIR_RU.get(t['direction'], '?')} {t['amount']:g} → "
                    f"{RES.get(t.get('result'), t.get('status') or 'открыта')}" + (f" {t['profit']:+.2f}" if t.get("profit") is not None else "")
                    + f"\n  {po_note}")
        else:
            other = [(a, v[0]) for (a, m), v in ours.items() if m == te["minute"] and a != te["asset"]]
            row = plan_rows.get(te["minute"])
            if other:
                why = (f"вошли в другой паре ({other[0][0]} {DIR_RU.get(other[0][1]['direction'], '?')}) — пара {te['asset']} стала известна "
                       f"только из сообщения {datetime.fromisoformat(te['first']['received_at']).astimezone(tz):%H:%M:%S}")
            else:
                why = (row or {}).get("note") or te["first"].get("note") or "причина не записана"
            body = f"  Мы: не вошли — {why[:200]}"
        lines.append(head + "\n" + body)
    extra = [(k, v) for k, v in ours.items() if k not in trader]
    for k, v in sorted(extra, key=lambda kv: kv[0][1]):
        t = v[0]
        lines.append(f"• {k[1]} {k[0]} {DIR_RU.get(t['direction'], '?')} — лишний вход (у трейдера нет входа на эту свечу в этой паре) → "
                     f"{RES.get(t.get('result'), t.get('status') or 'открыта')}")
    for x in sigs:
        d = x.get("divergence")
        if d and d.get("minute"):
            divergences.append(f"{d['minute']}: {d.get('source', 'сообщение')} трейдера {DIR_RU.get(d.get('trader'), '?')}, по плану {DIR_RU.get(d.get('bot'), '?')}")
        elif d and d.get("caption"):
            divergences.append(f"{x['received_at'][11:16]} UTC: подпись скрина {DIR_RU.get(d['caption'], '?')}, на картинке {DIR_RU.get(d['image'], '?')}")
    reads = [t.get("result_read") for t in pocket if (t.get("result_read") or {}).get("match") is not None]
    claim = next((lg.get("trader_claim") for lg in reversed(logs) if lg.get("trader_claim")), None)
    w = sum(t.get("result") == "win" for t in pocket)
    lo = sum(t.get("result") == "loss" for t in pocket)
    total = len(trader)
    a, b = datetime.fromisoformat(logs[0]["started_at"]).astimezone(tz), datetime.fromisoformat(logs[-1].get("ended_at") or iso()).astimezone(tz)
    pairs = " → ".join(lg["asset"] for lg in logs)
    summ = [f"🧾 Итог сессии {logs[-1].get('title') or ''} · {a:%d.%m %H:%M}–{b:%H:%M} · {pairs}",
            f"Точность: повторили {matched} из {total} входов трейдера (та же пара, направление и свеча) — {round(matched / total * 100) if total else 0}%"
            + (f"; из них по истории цен (без PO): {by_history}" if by_history else ""),
            "Трейдер: " + (f"«{claim['won']} из {claim['total']}»" if claim else "итог не назван") + f", входов {total}",
            f"Мы (PO): {w} W / {lo} L, прибыль {round(sum(t.get('profit') or 0 for t in pocket), 2):+.2f}; виртуально {round(sum(t.get('profit') or 0 for t in virt), 2):+.2f}",
            f"Лишних входов: {len(extra)}, дублей: {sum(len(v) > 1 for v in ours.values())}"]
    if reads:
        summ.append(f"Решения по плану совпали с итогом сделки PO: {sum(r['match'] for r in reads)} из {len(reads)}")
    try:
        summ += await series_section(uid, [x["id"] for x in sigs], ids)
    except Exception as e:  # noqa: BLE001 — the series section must not break the report
        log.warning("series section: %s", type(e).__name__)
    if divergences:
        summ.append("Расхождения:\n" + "\n".join(f"– {d}" for d in divergences[:20]))
    try:
        import trader_match
        summ += trader_match.report_lines(await trader_match.session_match(uid, ids, tz_name))
    except Exception as e:  # noqa: BLE001 — the match section must not break the report
        log.warning("trader match section: %s", type(e).__name__)
    import exactness
    summ += await exactness.report_section(uid, ids, tz_name)
    if any(x.get("vision_quota") for x in sigs):
        summ.append("⚠️ Распознавание картинок было недоступно: у ключа OpenAI закончились кредиты (ошибка 429 «no credits remaining»). "
                    "Пополните баланс OpenAI (platform.openai.com → Billing) или задайте другой провайдер; карточку «Торговый сигнал» бот читает "
                    "локальным OCR и без OpenAI.")
    head = f"📊 Сессия Goodtrade {a:%d.%m %H:%M}: входы трейдера и наши"
    return _chunks(head, lines) + ["\n".join(summ)]


async def plan_report_later(uid: str, log_id: str, delay: float = REPORT_DELAY_S) -> None:
    """After the trader ends the session: wait for the last trades to settle, then send the report once."""
    import asyncio
    await asyncio.sleep(delay)
    key = {"user_id": uid, "log_id": log_id, "kind": "plan"}
    if await db.session_reports.find_one(key):
        return
    await db.session_reports.insert_one({**key, "sent_at": iso()})
    try:
        s = await get_settings(uid)
        parts = await plan_report(uid, log_id, s.get("signal_tz") or "Europe/Moscow")
        import engine
        for part in parts:
            await engine.send_tg(uid, part, translate=False)
    except Exception as e:
        log.warning("plan session report %s: %s", log_id, e)
    try:
        import session_chart
        session_chart.spawn_after(uid, log_id)
    except Exception as e:  # noqa: BLE001 — the chart report never touches the session close
        log.warning("session chart %s: %s", log_id, type(e).__name__)


# График сессии и таблица сравнения (session_chart.py): эндпоинты /api/sessions/{id}/chart.png … на этом же router
try:
    import session_chart as _session_chart
    router.routes.extend(_session_chart.router.routes)
except Exception:  # noqa: BLE001
    log.exception("session_chart не подключён")
