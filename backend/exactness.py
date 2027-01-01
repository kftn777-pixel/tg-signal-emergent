"""Exactness score of a Goodtrade session: how exactly the bot repeated the trader (user's top priority, 01.01.2027).

Per session: series-level match % (the trader's won series our account also won — the /api/trader-match metric), leg-level match %
(same minute, direction AND result as the trader's leg), mean entry offset (s, our entry vs the trader's candle boundary), missed and
extra entries, and every disagreement with its cause class:
  1 поток цен (our quote read another candle than the trader's), 2 сдвиг минуты, 3 пропуск входа, 4 направление/пара, 5 разбор
  сообщения, 6 ставка против сигнала, 7 ничья, 8 другое.
Stored on the session document (`exactness`), shown in the post-session report (2–3 lines) and in GET /api/trader-match.
Pure functions + thin DB helpers; reports only read history.
"""
import logging
import re
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

import calibration
import trader_match as tm
from db import db

log = logging.getLogger("exactness")
TARGET = 95.0
CAUSES = {"1": "поток цен (наша котировка прочитала свечу иначе, чем у трейдера)", "2": "сдвиг на минуту", "3": "пропуск входа",
          "4": "другое направление/пара", "5": "ошибка разбора сообщения", "6": "ставка против сигнала", "7": "ничья", "8": "другое"}
MISS_WHY = [("нет котировки PO", r"Нет цены|нет котиров|свежую котиров|нет цены Pocket"),
            ("опоздание сообщения", r"Опоздание|поздно|через \d+ с после|пришёл через"),
            ("лимит серий/перекрытий (настройка)", r"[Лл]имит|серий подряд"),
            ("перезапуск сервера", r"перезапуск"),
            ("окно входа", r"не успели в окно"),
            ("ветка плана по нашей котировке", r"прошлый вход в (плюс|минус)|по плану вход не нужен|нет направления")]
PLAN = re.compile(r"^\[план (\d\d:\d\d)")


def _boundary(day: str, minute: str, tz) -> float:
    return datetime.strptime(f"{day} {minute}", "%Y-%m-%d %H:%M").replace(tzinfo=tz).timestamp()


def _entry_ts(t: dict):
    if t.get("sent_at"):
        return datetime.fromisoformat(t["sent_at"]).timestamp()
    return datetime.fromisoformat(t["opened_at"]).timestamp() if t.get("opened_at") else None


def _sig_minute(x: dict, tz) -> str:
    m = PLAN.match(x.get("text") or "")
    if m:
        return m.group(1)
    p = x.get("parsed") or {}
    if p.get("fire_at"):
        return datetime.fromtimestamp(p["fire_at"] + 1.5, tz).strftime("%H:%M")
    return p.get("entry_time") or tm._local(x["received_at"], tz).strftime("%H:%M")


def miss_reason(notes: list) -> str:
    t = " ".join(n for n in notes if n)
    for name, rx in MISS_WHY:
        if re.search(rx, t):
            return name
    return "причина не записана" if not t else t[:80]


def leg_results(series: list) -> list:
    """(leg, trader result) in order: inside a series every leg but the last lost (an overlap follows only a loss)."""
    out = []
    for sr in series:
        n = len(sr["legs"])
        for i, lg in enumerate(sr["legs"]):
            out.append((lg, "loss" if i < n - 1 else sr["outcome"]))
    return out


def pick_trades(trades: list, strategy: str) -> list:
    """The bot's copy: PO deals when the session had any, else the virtual account of the user's strategy."""
    po = [t for t in trades if t.get("kind") == "pocket" and t.get("po_trade_id")]
    return po or [t for t in trades if tm.account_of(t, strategy) == "virtual"]


def compute(sigs: list, trades: list, tz, strategy: str = "fixed") -> dict:
    legs = tm.legs_of(sigs, tz)
    series = tm.series_of(legs, tm.markers_of(sigs, tz))
    mine = pick_trades(trades, strategy)
    by_sig = {x["id"]: x for x in sigs}
    book: dict = {}
    for t in mine:
        if t.get("status") in ("error", "skipped"):
            continue
        book.setdefault(tm._minute_of(t, tz), []).append(t)
    notes: dict = {}
    for x in sigs:
        if x.get("note"):
            notes.setdefault(_sig_minute(x, tz), []).append(x["note"])
    day = tm._local(min((x["received_at"] for x in sigs), default=datetime.now(tz).isoformat()), tz).strftime("%Y-%m-%d")
    rows, causes, offsets = [], Counter(), []
    matched = known = missed = 0
    for lg, tres in leg_results(series):
        ours = book.get(lg["minute"], [])
        row = {"minute": lg["minute"], "trader": lg["direction"], "depth": lg["depth"], "trader_result": tres}
        if not ours:
            missed += 1
            row.update(cls="3", why=miss_reason(notes.get(lg["minute"], [])))
        else:
            t = ours[0]
            ts = _entry_ts(t)
            if ts is not None:
                offsets.append(round(ts - _boundary(day, lg["minute"], tz), 3))
            sig = by_sig.get(t.get("signal_id")) or {}
            signal_dir = t.get("signal_direction") or ((sig.get("parsed") or {}).get("direction"))
            row.update(ours=t.get("direction"), result=t.get("result"))
            if t.get("direction") and signal_dir and t["direction"] != signal_dir and not t.get("channel_reversed") and not sig.get("vol_reversed"):
                row.update(cls="6", why="направление ставки не совпало с сигналом")
            elif not lg["direction"]:
                row.update(cls="5", why="направление трейдера не прочитано")
            elif t.get("direction") != lg["direction"]:
                plan = (sig.get("text") or "").startswith("[план")
                row.update(cls="1" if plan else "4", why="ветка плана выбрана по нашей котировке" if plan else "вошли в другую сторону")
            elif tres not in ("win", "loss", "draw") or t.get("result") not in ("win", "loss", "draw"):
                row.update(cls=None, why="итог неизвестен")
            elif t["result"] == tres:
                row.update(cls="ok")
            elif "draw" in (t["result"], tres):
                row.update(cls="7", why="ничья")
            else:
                row.update(cls="1", why=f"наш итог {t['result']}, у трейдера {tres}")
        if row.get("cls") == "ok":
            matched += 1
        if row.get("cls") is not None:
            known += 1
        if row.get("cls") not in (None, "ok"):
            causes[row["cls"]] += 1
        rows.append(row)
    trader_minutes = {lg["minute"] for lg in legs}
    extra = sorted(m for m in book if m not in trader_minutes)
    won = [s for s in series if s["outcome"] == "win"]
    won_hit = sum(1 for s in won if any(t.get("result") == "win" for lg in s["legs"] for t in book.get(lg["minute"], [])))
    leg_pct = round(matched / known * 100, 1) if known else None
    series_pct = round(won_hit / len(won) * 100, 1) if won else None
    top = causes.most_common(1)[0][0] if causes else None
    why_missed = Counter(r["why"] for r in rows if r.get("cls") == "3")
    return {"legs": len(legs), "legs_known": known, "legs_matched": matched, "leg_pct": leg_pct,
            "won_series": len(won), "won_series_matched": won_hit, "series_pct": series_pct,
            "entry_offset_s": round(sum(offsets) / len(offsets), 3) if offsets else None, "entries_measured": len(offsets),
            "missed": missed, "missed_why": dict(why_missed.most_common()), "extra": len(extra), "extra_minutes": extra,
            "causes": {k: {"n": v, "name": CAUSES[k]} for k, v in causes.most_common()}, "top_cause": top,
            "alert": any(p is not None and p < TARGET for p in (leg_pct, series_pct)),
            "account": "PO" if mine and mine[0].get("kind") == "pocket" else "виртуально", "rows": rows,
            "calibration": calibration.suggest(trades)}


def report_lines(x: dict) -> list:
    if not x or not x.get("legs"):
        return []
    pct = lambda v: "—" if v is None else f"{v:g}%"  # noqa: E731
    off = "—" if x.get("entry_offset_s") is None else f"{x['entry_offset_s']:+.2f} с"
    lines = [f"🎯 Точность копирования ({x['account']}): серии {pct(x['series_pct'])} ({x['won_series_matched']}/{x['won_series']}), "
             f"входы {pct(x['leg_pct'])} ({x['legs_matched']}/{x['legs_known']}), сдвиг входа {off}, пропущено {x['missed']}, лишних {x['extra']}"
             + (f"; главная причина: {CAUSES[x['top_cause']]}" if x.get("top_cause") else "")]
    if x.get("alert"):
        parts = [f"{v['name']} ×{v['n']}" for v in x["causes"].values()]
        miss = ", ".join(f"{k} ×{v}" for k, v in list(x["missed_why"].items())[:3])
        lines.append(f"⚠️ Совпадение ниже {TARGET:g}%: " + ("; ".join(parts) or "нет данных") + (f" (пропуски: {miss})" if miss else ""))
    cal = x.get("calibration") or {}
    offs = [f"{a} {v['median']:+g}" for a, v in (cal.get("deal_minus_stream") or {}).items() if v.get("median") is not None]
    if offs:
        lines.append("Цена сделки PO минус наша котировка (медиана): " + ", ".join(offs[:3]) + " — справочно, не применяется")
    return lines


async def session_score(uid: str, log_ids: list, tz_name: str = "Europe/Moscow", store: bool = True) -> dict:
    from db import get_settings
    s = await get_settings(uid)
    sigs = await db.signals.find({"user_id": uid, "session_id": {"$in": log_ids}}, {"_id": 0}).to_list(3000)
    trades = await db.trades.find({"user_id": uid, "signal_id": {"$in": [x["id"] for x in sigs]}}, {"_id": 0}).to_list(3000)
    x = compute(sigs, trades, ZoneInfo(tz_name), s.get("strategy") or "fixed")
    if store and log_ids:
        await db.session_log.update_one({"id": log_ids[-1], "user_id": uid}, {"$set": {"exactness": {**x, "rows": x["rows"][:60]}}})
    return x


async def report_section(uid: str, log_ids: list, tz_name: str = "Europe/Moscow") -> list:
    try:
        return report_lines(await session_score(uid, log_ids, tz_name))
    except Exception as e:  # noqa: BLE001 — the exactness lines must never break the session report
        log.warning("exactness section: %s", type(e).__name__)
        return []
