"""How closely we repeat the Goodtrade trader: the user's metric (2026-12-25) — of the trader's WON series (a first entry plus
its overlaps «перекрытия»; «взяли 5 из 5» counts wins on overlaps too) the share that our accounts also won, plus per-leg
pair/direction/minute agreement. Pure functions over the stored signals/trades + GET /api/trader-match + a section of the
post-session Telegram report. Reports only read history — they never open bets."""
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query

from auth import get_current_user
from db import db, get_settings
from session_parser import CAP_OV, ORD, REP_LOSS, parse_report, parse_session, trader_claim

router = APIRouter(prefix="/api/trader-match")
TARGET = 95.0
MAX_OVERLAPS = 3
FIRST_RX = re.compile(r"с\s*первого\s*раза", re.I)
DRAW_RX = re.compile(r"^\s*возврат", re.I)
STOP_RX = re.compile(r"стоп\s*торгов|зафиксир\w*\s+убыт|фиксируем\s+убыт|впизду|минус", re.I)
ACCOUNTS = (("real_virtual", "REAL виртуально"), ("demo", "PO DEMO"), ("virtual", "виртуально (DEMO-стратегия)"))


def _local(iso_ts: str, tz) -> datetime:
    return datetime.fromisoformat(iso_ts).astimezone(tz)


def legs_of(sigs: list, tz) -> list:
    """The trader's entries of one session in minute order: {minute, direction|None, depth, source}."""
    legs, depth = {}, 0
    for x in sorted(sigs, key=lambda r: r["received_at"]):
        if str(x.get("text") or "").startswith("["):
            continue  # our own plan / entry rows
        card = x.get("start_card")
        if card and card.get("time"):
            legs.setdefault(card["time"], {"minute": card["time"], "direction": card.get("direction"), "depth": 0, "source": "карточка"})
            continue
        te = x.get("trader_entry")
        if te and te.get("minute"):
            cur = legs.get(te["minute"])
            if not cur or cur["source"] in ("скрин", "план без входа"):
                legs[te["minute"]] = {"minute": te["minute"], "direction": te.get("direction"), "depth": int(te.get("overlap") or 0),
                                      "source": te.get("source") or "текст"}
            depth = int(te.get("overlap") or 0)
            continue
        if x.get("image_count"):
            continue
        sp = parse_session(str(x.get("text") or ""))
        if not sp:
            continue
        if sp.get("type") == "open" and sp.get("time") and sp.get("direction") in ("call", "put"):
            depth = depth + 1 if sp.get("overlap") else 0
            legs.setdefault(sp["time"], {"minute": sp["time"], "direction": sp["direction"], "depth": depth, "source": "текст"})
        elif sp.get("type") == "plan" and not legs and (sp.get("plan_win") or sp.get("plan_loss")):
            # «Если сделка зайдёт, в 08:02 …» without the current entry: the first entry ran on this minute, direction unknown
            m = _local(x["received_at"], tz).strftime("%H:%M")
            legs[m] = {"minute": m, "direction": None, "depth": 0, "source": "план без входа"}
    return [legs[k] for k in sorted(legs)]


def markers_of(sigs: list, tz) -> list:
    """Trader's result signs in time order: (HH:MM:SS, 'win'|'loss'|'draw', depth|None, text)."""
    out = []
    for x in sorted(sigs, key=lambda r: r["received_at"]):
        t = " ".join(str(x.get("image_caption") or x.get("text") or "").split())
        if not t or t.startswith("["):
            continue
        at = _local(x["received_at"], tz).strftime("%H:%M:%S")
        if FIRST_RX.search(t):
            out.append((at, "win", 0, t[:40]))
        elif x.get("image_count") and CAP_OV.search(t) and not re.search(r"\bесли\b|открыл", t, re.I):
            word = (CAP_OV.search(t).group(1) or "").lower()
            out.append((at, "win", next((v for k, v in ORD.items() if word.startswith(k)), 1), t[:40]))
        elif DRAW_RX.search(t):
            out.append((at, "draw", None, t[:40]))
        elif STOP_RX.search(t) and len(t) < 160 and not re.search(r"\bесли\b|открыл", t, re.I):
            out.append((at, "loss", None, t[:40]))
        else:
            rp = parse_report(t) if len(t) < 120 else None
            if rp:
                out.append((at, rp["result"], rp.get("stage"), t[:40]))
    return out


def series_of(legs: list, markers: list) -> list:
    """Legs grouped into series (a depth-0 entry starts one, overlaps continue it) with the trader's outcome."""
    series = []
    for leg in legs:
        if leg["depth"] == 0 or not series:
            series.append({"legs": [leg], "outcome": None, "how": None})
        else:
            series[-1]["legs"].append(leg)
    def candle(at: str) -> str:
        # a result is posted after its candle closed: a sign at 08:04:14 is about the 08:03 candle
        h, m = int(at[:2]), int(at[3:5])
        h, m = (h, m - 1) if m else ((h - 1) % 24, 59)
        return f"{h:02d}:{m:02d}"
    for i, sr in enumerate(series):
        start = sr["legs"][0]["minute"]
        end = series[i + 1]["legs"][0]["minute"] if i + 1 < len(series) else "99:99"
        own = [m for m in markers if start <= candle(m[0]) < end]
        hit = next((m for m in own if m[1] in ("win", "draw")), None) or next((m for m in own if m[1] == "loss"), None)
        if hit:
            sr["outcome"], sr["how"] = hit[1], f"«{hit[3]}»"
        elif i + 1 < len(series):
            # the trader starts a fresh entry only after the series closed: won, unless all overlaps were used
            last = sr["legs"][-1]["depth"]
            sr["outcome"], sr["how"] = ("loss", "все перекрытия использованы") if last >= MAX_OVERLAPS else ("win", "следующий вход новый")
    return series


def _minute_of(t: dict, tz) -> str:
    if t.get("s_before_close") is not None and t.get("sent_at"):
        ts = datetime.fromisoformat(t["sent_at"]).timestamp() + float(t["s_before_close"]) + 0.5
    else:
        ts = datetime.fromisoformat(t["opened_at"]).timestamp() + 1.5
    return datetime.fromtimestamp(ts, tz).strftime("%H:%M")


def account_of(t: dict, strategy: str) -> str | None:
    if t.get("kind") == "pocket" and t.get("po_trade_id") and (t.get("account") or "demo") == "demo":
        return "demo"
    if t.get("kind") == "virtual" and t.get("shadow") and t.get("strategy") == "real_shadow":
        return "real_virtual"
    if t.get("kind") == "virtual" and not t.get("shadow") and t.get("strategy") == strategy:
        return "virtual"
    return None


def compute(sigs: list, trades: list, tz, strategy: str = "fixed") -> dict:
    legs = legs_of(sigs, tz)
    series = series_of(legs, markers_of(sigs, tz))
    ours = {}
    for t in trades:
        acc = account_of(t, strategy)
        if acc and t.get("status") in ("closed", "open", None):
            ours.setdefault(acc, {}).setdefault(_minute_of(t, tz), []).append(t)
    claim = next((trader_claim(str(x.get("text") or "")) for x in sigs if trader_claim(str(x.get("text") or ""))), None)
    won = [s for s in series if s["outcome"] == "win"]
    res = {"legs": len(legs), "series": len(series), "trader_won": len(won), "trader_claim": claim, "accounts": {}, "rows": []}
    for acc, _ in ACCOUNTS:
        book = ours.get(acc, {})
        same = sum(1 for lg in legs if lg["direction"] and any(t["direction"] == lg["direction"] for t in book.get(lg["minute"], [])))
        known = sum(1 for lg in legs if lg["direction"])
        hit = 0
        for sr in won:
            mine = [t for lg in sr["legs"] for t in book.get(lg["minute"], [])]
            hit += any(t.get("result") == "win" for t in mine)
        res["accounts"][acc] = {"won_series_matched": hit, "won_series": len(won), "pct": round(hit / len(won) * 100, 1) if won else None,
                                "legs_same": same, "legs_known": known, "legs_pct": round(same / known * 100, 1) if known else None,
                                "trades": sum(len(v) for v in book.values())}
    for sr in series:
        row = {"legs": [f"{lg['minute']}{' ?' if not lg['direction'] else ' ↑' if lg['direction'] == 'call' else ' ↓'}"
                        + (f"·п{lg['depth']}" if lg["depth"] else "") for lg in sr["legs"]], "trader": sr["outcome"], "how": sr["how"]}
        for acc, _ in ACCOUNTS:
            mine = [t for lg in sr["legs"] for t in ours.get(acc, {}).get(lg["minute"], [])]
            row[acc] = "win" if any(t.get("result") == "win" for t in mine) else ("loss" if mine else "—")
        res["rows"].append(row)
    return res


def report_lines(m: dict) -> list:
    lines = [f"🎯 Совпадение с трейдером по выигранным сериям (цель {TARGET:g}%): у трейдера {m['trader_won']} из {m['series']} серий выиграно"
             + (f", он сам пишет «{m['trader_claim']['won']} из {m['trader_claim']['total']}»" if m.get("trader_claim") else "")]
    for acc, name in ACCOUNTS:
        a = m["accounts"][acc]
        if not a["trades"] and acc == "virtual":
            continue
        pct = "—" if a["pct"] is None else f"{a['pct']:g}%"
        lines.append(f"  {name}: {a['won_series_matched']} из {a['won_series']} ({pct}); входы в ту же минуту и направление: "
                     f"{a['legs_same']} из {a['legs_known']}")
    return lines


async def session_match(uid: str, log_ids: list, tz_name: str = "Europe/Moscow") -> dict:
    s = await get_settings(uid)
    sigs = await db.signals.find({"user_id": uid, "session_id": {"$in": log_ids}}, {"_id": 0}).to_list(3000)
    trades = await db.trades.find({"user_id": uid, "signal_id": {"$in": [x["id"] for x in sigs]}}, {"_id": 0}).to_list(3000)
    return compute(sigs, trades, ZoneInfo(tz_name), s.get("strategy") or "fixed")


@router.get("")
async def recent(channel_id: int = Query(-1003659359280), sessions: int = Query(10, ge=1, le=40), u: dict = Depends(get_current_user)):
    """The metric over the channel's last sessions (newest first) and in total."""
    uid = u.get("user_id")
    s = await get_settings(uid)
    tz = s.get("signal_tz") or "Europe/Moscow"
    logs = await db.session_log.find({"user_id": uid, "channel_id": channel_id}, {"_id": 0}).sort("started_at", -1).to_list(400)
    groups, seen = [], set()
    for lg in logs:
        if lg["id"] in seen:
            continue
        chain, cur = [], lg
        while cur and cur["id"] not in seen:
            seen.add(cur["id"])
            chain.insert(0, cur["id"])
            prev = cur.get("prev_log_id")
            cur = next((x for x in logs if x["id"] == prev), None) if prev and cur.get("end_reason") != "трейдер завершил сессию" else None
        groups.append((lg, chain))
        if len(groups) >= sessions:
            break
    out, tot = [], {acc: [0, 0, 0, 0] for acc, _ in ACCOUNTS}
    for lg, chain in groups:
        m = await session_match(uid, chain, tz)
        if not m["legs"]:
            continue
        import exactness
        out.append({"started_at": lg.get("started_at"), "asset": lg.get("asset"), **m,
                    "exactness": lg.get("exactness") or await exactness.session_score(uid, chain, tz, store=False)})
        for acc, _ in ACCOUNTS:
            a = m["accounts"][acc]
            tot[acc][0] += a["won_series_matched"]
            tot[acc][1] += a["won_series"]
            tot[acc][2] += a["legs_same"]
            tot[acc][3] += a["legs_known"]
    total = {acc: {"won_series_matched": v[0], "won_series": v[1], "pct": round(v[0] / v[1] * 100, 1) if v[1] else None,
                   "legs_same": v[2], "legs_known": v[3]} for acc, v in tot.items()}
    import local_ocr
    import tg_media
    return {"target_pct": TARGET, "sessions": out, "total": total, "local_ocr": local_ocr.status(),
            "vision_no_credits": bool(tg_media.VISION_DOWN),
            "note": "Отчёт только читает историю: ставки по нему не открываются. Совпадение считается по сериям трейдера (вход + перекрытия)."}
