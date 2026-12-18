"""Telegram session comparison. Inputs are stored signals and Pocket Option records."""
from datetime import datetime
from collections import defaultdict
import re


def stamp(value):
    return datetime.fromisoformat(value).timestamp()


def sessions(messages, current, gap=2400):
    from session_parser import END
    groups, batch = [], []
    for m in messages:
        ts = stamp(m["received_at"])
        if batch and ts - stamp(batch[-1]["received_at"]) > gap:
            groups.append((batch, True))
            batch = []
        batch.append(m)
        if END.search(m.get("text") or ""):
            groups.append((batch, current - ts >= 180))
            batch = []
    if batch:
        groups.append((batch, current - stamp(batch[-1]["received_at"]) >= gap))
    return groups


def reconstruct(messages, tz):
    from session_parser import parse_session, parse_report
    from session_context import IF, NEXT
    from signal_parser import quick_parse
    from recon import _at
    trades, stages, pair = [], {}, None
    for m in messages:
        text = m.get("text") or ""
        if text.startswith("[план "):
            continue
        dt = datetime.fromisoformat(m["received_at"]).astimezone(tz)
        p = m.get("parsed") or {}
        head = IF.split(text, 1)[0].strip()
        if not head or NEXT.search(head) and not re.search(r"открыл",head,re.I):
            continue
        sp = parse_session(head) or {}
        if sp.get("type") == "pair":
            pair = (sp["asset"], sp.get("otc"))
        if not p.get("is_signal"):
            p = quick_parse(head) or {}
        if not p.get("is_signal") and sp.get("type") != "open":
            report = parse_report(text)
            if report:
                candidates = [t for t in trades if not t.get("reported")
                              and -5 <= dt.timestamp() - t["ts"] - t["expiry"] <= 55
                              and report.get("stage") in (None, t["stage"])]
                if len(candidates) == 1:
                    candidates[0]["reported"] = report["result"]
            continue
        direction = p.get("direction") or sp.get("direction")
        if direction not in ("call", "put"):
            continue
        if p.get("asset"):
            pair = (p["asset"], p.get("otc"))
        asset, otc = pair or ("?", False)
        symbol = p.get("po_asset") or asset + ("_otc" if otc else "")
        labelled_time = re.search(r"\b(?:время(?: входа)?|вход)\s*[:|—-]?\s*([01]?\d|2[0-3]):([0-5]\d)", text, re.I)
        hm = sp.get("time") or (":".join(labelled_time.groups()) if labelled_time else p.get("entry_time"))
        try:
            ts = _at(dt, hm, dt).timestamp() if hm else dt.timestamp()
        except (ValueError, TypeError):
            ts, hm = dt.timestamp(), None
        ov = p.get("overlap") or {}
        depth = ov.get("depth") if isinstance(ov, dict) else None
        stage = (depth or stages.get(symbol, 0) + 1) if ov or sp.get("overlap") else 0
        stages[symbol] = stage
        trades.append(dict(id=m["id"], ts=ts, estimated=not hm, asset=symbol, direction=direction,
                           stage=stage, expiry=int(sp.get("expiry") or p.get("expiry_seconds") or 60),
                           why=m.get("note") or "причина не записана"))
    return trades


def compare(trades, orders, depths):
    by_id = {t["id"]: t for t in trades}
    rows, used = [], set()
    for o in orders:
        t = by_id.get(o.get("signal_id"))
        if o.get("status") in ("error", "skipped") and not o.get("po_trade_id"):
            if t:
                t["why"] = o.get("error") or t["why"]
            continue
        if not o.get("po_trade_id") and o.get("status") != "closed":
            if t:
                t["why"] = "нет подтверждения брокера"
            continue
        o["ts"] = o.get("broker_entry") or stamp(o["opened_at"])
        o["exit"] = o.get("broker_exit") or (stamp(o["closed_at"]) if o.get("closed_at") and o["status"] == "closed" else None)
        o["stage"] = (depths.get(o.get("signal_id")) or "?") if o.get("overlap") else 0
        if t:
            used.add(t["id"])
        rows.append((t, o, False))
    for i, (t, o, _) in enumerate(rows):
        if t:
            continue
        matches = [x for x in trades if x["id"] not in used and x["asset"] == o["asset"] and not x["estimated"]
                   and -3 <= o["ts"] - x["ts"] <= 45]
        if len(matches) == 1:
            used.add(matches[0]["id"])
            rows[i] = (matches[0], o, True)
    rows.extend((t, None, False) for t in trades if t["id"] not in used)
    return sorted(rows, key=lambda row: (row[0] or row[1])["ts"])


def render(title, rows, tz, start, end):
    if not rows:
        return []
    def clock(x):
        return datetime.fromtimestamp(x, tz).strftime("%H:%M:%S")
    def side(x):
        if not x:
            return "—"
        kind = "П" + str(x["stage"]) if x["stage"] else "В"
        return ("~" if x.get("estimated") or ("opened_at" in x and not x.get("broker_entry")) else "") + clock(x["ts"]) + ("↑" if x["direction"] == "call" else "↓") + kind
    def symbol(x):
        if not x:
            return "—"
        a = x["asset"].upper().replace("_OTC", " OTC")
        return re.sub(r"^([A-Z]{3})([A-Z]{3})(?= |$)", r"\1/\2", a)
    def result(v):
        return {"win": "плюс", "loss": "минус", "draw": "ничья", "open": "открыта",
                "reconciling": "сверка", "error": "ошибка"}.get(v, "нет данных")
    def clean(s):
        return " ".join(str(s).replace("`", "'").split())[:160]
    start = min([start] + [x["ts"] for t,o,_ in rows for x in (t,o) if x])
    end = max([end] + [t["ts"]+t["expiry"] for t,o,_ in rows if t] + [o.get("exit") or o["ts"] for t,o,_ in rows if o])
    header = (f"📊 {clean(title)} · {datetime.fromtimestamp(start, tz):%d.%m.%Y %H:%M}–"
              f"{datetime.fromtimestamp(end, tz):%H:%M} · {tz}\n"
              "В — вход, П1/П2 — перекрытия. Под выходом — пара и сумма ставки. ~ у трейдера — время получения.\n"
              "Вторая строка — выход. У трейдера расчёт по экспирации, у нас ~ журнал вместо PO. Δ в секундах, + позже.\n")
    cols = " №  Трейдер       Мы               Δ с"
    parts, page, details = [], [], []
    accounts = defaultdict(list)
    def flush():
        parts.append(header + "```\n" + cols + "\n" + "\n".join(page) + "\n```\n" + "\n".join(details))
        page.clear()
        details.clear()
    for i, (t, o, approx) in enumerate(rows, 1):
        diff = f"{o['ts'] - t['ts']:+.1f}" if t and o else "—"
        line = f"{i:3} {side(t):13} {side(o):13} {diff:>6}"
        planned = t["ts"] + t["expiry"] if t else None
        actual = o.get("exit") if o else None
        close_diff = f"{actual-planned:+.1f}" if planned and actual else "—"
        left = ("~" if t and t["estimated"] else "") + clock(planned) if planned else "—"
        right = ("" if o.get("broker_exit") else "~") + clock(actual) if actual else "—"
        line += f"\nвых {left:13} {right:13} {close_diff:>6}"
        ours = f"{o['amount']:.2f}" if o and o.get("amount") is not None else "—"
        theirs = (t or {}).get("stake") or "—"
        line += f"\n    {symbol(t):13} {symbol(o):13}\nсум {theirs:13} {ours:13}"
        info = [f"#{i} {symbol(t or o)} · {(t or o).get('expiry') or '?'} с"]
        if t:
            info.append("трейдер " + result(t.get("reported")))
            if t.get("candle"):
                info.append("свеча " + result(t["candle"]))
        else:
            info.append("без пары в сигналах")
        if o:
            acc = str(o.get("account") or "PO").upper()
            accounts[acc].append(o)
            pl = f" {o['profit']:+.2f}" if o.get("profit") is not None else ""
            info.append(f"{acc} {result(o.get('result') or o.get('status'))}{pl}")
            if t and t["direction"] != o["direction"]:
                info.append("против сигнала")
            if t and t["stage"] != o["stage"]:
                info.append("этапы различаются")
            if t and t["asset"] != o["asset"]:
                info.append("наш актив " + o["asset"])
            if o.get("expiry") and t and o["expiry"] != t["expiry"]:
                info.append(f"у нас {o['expiry']} с")
            if approx:
                info.append("связано по паре и времени")
        else:
            info.append("нет входа · " + clean(t["why"]))
        detail = " · ".join(info)
        if page and (len(page) >= 8 or sum(map(len, details + page)) + len(detail) + len(line) > 2600):
            flush()
        page.append(line)
        details.append(detail)
    flush()
    trader = {t["id"]: t for t, _, _ in rows if t}
    paired = {t["id"] for t, o, _ in rows if t and o}
    delta = [o["ts"] - t["ts"] for t, o, _ in rows if t and o and not t["estimated"]]
    checked = [t for t in trader.values() if t.get("candle") in ("win", "loss")]
    reports = [t for t in trader.values() if t.get("reported") in ("win", "loss")]
    summary = [f"Итог · {clean(title)}", f"Сигналов {len(trader)}, из них перекрытий {sum(bool(t['stage']) for t in trader.values())}",
               f"Совпало по входам {len(paired)}, пропущено {len(trader)-len(paired)}, без сигнала {sum(not t for t, _, _ in rows)}"]
    if checked:
        summary.append(f"По свечам PO выиграно {sum(t['candle']=='win' for t in checked)}/{len(checked)}")
    if reports:
        summary.append(f"По отчётам трейдера выиграно {sum(t['reported']=='win' for t in reports)}/{len(reports)}")
    if delta:
        summary.append(f"В пределах ±3 с {sum(abs(x)<=3 for x in delta)}, раньше {sum(x < -3 for x in delta)}, позже {sum(x>3 for x in delta)}")
        summary.append(f"Средний сдвиг {sum(delta)/len(delta):+.1f} с по {len(delta)} входам с указанным временем")
    matched = [(t, o) for t, o, _ in rows if t and o]
    closes = [o["exit"] - t["ts"] - t["expiry"] for t,o in matched if o.get("exit") and not t["estimated"]]
    if closes:
        summary.append(f"Средний сдвиг выхода {sum(closes)/len(closes):+.1f} с, измерений {len(closes)}")
    if matched:
        exact = sum(not t["estimated"] and not approx and bool(o.get("broker_entry") and o.get("broker_exit"))
                    and abs(t["ts"] - o["ts"]) < 0.5 and abs(t["ts"] + t["expiry"] - o["exit"]) < 0.5
                    and all(t[k] == o.get(k) and t[k] != "?" for k in ("asset", "direction", "stage", "expiry"))
                    for t,o,approx in rows if t and o)
        eligible = sum(not t["estimated"] and not approx and bool(o.get("broker_entry") and o.get("broker_exit"))
                       and all(t[k] != "?" and o.get(k) not in (None,"?") for k in ("asset","direction","stage","expiry"))
                       for t,o,approx in rows if t and o)
        summary.append(f"Все поля совпали с планом (±0,5 с) · {exact}/{eligible}, недостаточно данных {len(matched)-eligible}" if eligible else "Для полной сверки нет точных меток или полей")
        for label, key in (("Пара", "asset"), ("Направление", "direction"), ("Этап", "stage"), ("Экспирация", "expiry")):
            known = [(t,o) for t,o in matched if t.get(key) not in ("?", None) and o.get(key) not in ("?", None)]
            n = sum(t[key] == o[key] for t,o in known)
            summary.append(f"{label} · совпало {n}/{len(known)}" if known else f"{label} · нет данных")
    for acc, orders in accounts.items():
        total = sum(o.get("profit") or 0 for o in orders)
        summary.append(f"{acc} · входов {len(orders)}, перекрытий {sum(bool(o['stage']) for o in orders)}, "
                       f"плюсов {sum(o.get('result')=='win' for o in orders)}, минусов {sum(o.get('result')=='loss' for o in orders)}, P/L {total:+.2f}")
    return parts + ["\n".join(summary)]
