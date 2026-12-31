"""Двойник ALEXGOODTRADE v2: правила из постов 15/17/18/19/4649 и реальных сессий GOODTRADE — чистые функции без сети и БД.

- minute_decision: направление входа на КАЖДОЙ минуте сессии: сигнал правил v1 (twin_levels.evaluate) → отбой от ближайшего
  сильного уровня (уровни по ~150 свечам, 7 линий, касания — пост 15) → против последнего импульса (коррекция, пост 15 07:30).
  Без сигнала v1 вход помечен «принудительный вход».
- overlap_direction: перекрытие в ту же сторону (пост 17), в обратную — только если свеча-минус пробила уровень телом (OV-FLIP-BREAKOUT).
- pick_pair: одна пара на сессию по рейтингу (EURHUF 83.1, CADCHF 82.7, EURCHF 77.1, CADJPY 73.0) или по настройке.
- schedule_slots / next_slot: старт сессий в начале часа (HH:00 МСК) в рабочие часы трейдера.
- simulate_sessions / session_stats: бэктест «каждую минуту в сессии» и «только по сигналу правил» на свечах PO."""
import math
import random

import twin_levels as tl

PAIRS = ("EURHUF_otc", "CADCHF_otc", "EURCHF_otc", "CADJPY_otc")
FORCED = "принудительный вход"


def mcfg(rules: dict) -> dict:
    return {**tl.DEFAULT_RULES["minute"], **((rules or {}).get("minute") or {})}


def level_set(cs: list, rules: dict) -> tuple:
    """Levels the trader would draw: closed history of minute.level_lookback candles, at most max_levels lines (post 15)."""
    m = mcfg(rules)
    hist = cs[:-1][-int(m["level_lookback"]):]
    a = tl.atr(hist, int(rules.get("atr_n", 14)))
    lv = tl.levels(hist, a, {**rules["levels"], "max_levels": int(m["max_levels"])})
    return hist, a, lv


def minute_decision(rows, rules: dict | None = None, force: bool = True) -> dict | None:
    """Direction for the entry opening at the end of the forming candle rows[-1] (decided ~0.9 s before its close)."""
    rules = tl.merged_rules(rules)
    m = mcfg(rules)
    cs = tl.norm(rows)
    d = tl.evaluate(cs[-int(rules.get("lookback", 60)):], rules)
    if d:
        return {**d, "forced": False, "basis": d["rule_id"], "why": f"сигнал правила «{d['rule']}»"}
    if not force or len(cs) < int(rules.get("min_candles", 30)):
        return None
    hist, a, lv = level_set(cs, rules)
    x = cs[-1]
    if a <= 0:
        return None
    price = x["c"]
    near = float(m["near_level_atr"]) * a
    above = [v for v in lv if v["price"] >= price]
    below = [v for v in lv if v["price"] < price]
    best = None
    for side, pool in (("put", above), ("call", below)):
        if not pool:
            continue
        v = min(pool, key=lambda q: abs(q["price"] - price))
        dist = abs(v["price"] - price)
        if dist > near:
            continue
        touched = (x["h"] >= v["price"] - 0.3 * a) if side == "put" else (x["l"] <= v["price"] + 0.3 * a)
        score = v["strength"] / (1.0 + dist / a) + (1.0 if touched else 0.0) + (0.5 if v["touches"] >= int(m["strong_touches"]) else 0.0)
        if best is None or score > best["score"]:
            best = {"side": side, "level": v, "dist_atr": round(dist / a, 2), "touched": touched, "score": round(score, 2)}
    if best:
        lvl = best["level"]
        kind = "сопротивления" if best["side"] == "put" else "поддержки"
        return {"rule_id": "EN-SELL-RES-BUY-SUP", "rule": f"{FORCED} каждую минуту: отбой от уровня {kind}", "video": "пост 15, 06:59",
                "direction": best["side"], "priority": 0, "forced": True, "basis": "level",
                "why": f"направление по отбою от уровня {kind}",
                "evidence": {"level": lvl["price"], "touches": lvl["touches"], "wicks": lvl["wicks"], "strength": lvl["strength"],
                             "dist_atr": best["dist_atr"], "touched": best["touched"], "score": best["score"], "atr": a,
                             "wick_ratio": round(tl.wick_ratio(x, best["side"]), 2)},
                "structure": None, "candle_t": x["t"]}
    legs = tl.zigzag(hist + [x], float(m["impulse_atr"]) * a)
    if legs:
        last = legs[-1]
        side = "put" if last["dir"] == "up" else "call"
        why = f"против последнего импульса {'вверх' if last['dir'] == 'up' else 'вниз'} ({last['n']} свеч.) — коррекция"
    else:
        side = "call" if x["c"] < x["o"] else "put"
        why = "против последней свечи — коррекция (импульса нет)"
    return {"rule_id": "EN-CORRECTION", "rule": f"{FORCED} каждую минуту: {why}", "video": "пост 15, 07:30", "direction": side,
            "priority": 0, "forced": True, "basis": "impulse", "why": f"направление по последнему импульсу: {why}",
            "evidence": {"score": 0.0, "atr": a, "level": None}, "structure": None, "candle_t": x["t"]}


def overlap_direction(rows, prev_dir: str, level: float | None, rules: dict | None = None) -> tuple:
    """(direction, why) of the next overlap after the candle rows[-1] went against prev_dir."""
    rules = tl.merged_rules(rules)
    m = mcfg(rules)
    mode = m.get("overlap_direction") or "learned"
    if mode == "same":
        return prev_dir, "перекрытие в ту же сторону (пост 17)"
    cs = tl.norm(rows)
    x = cs[-1]
    a = tl.atr(cs[:-1], int(rules.get("atr_n", 14)))
    if mode == "rule":
        d = minute_decision(cs, rules, force=False)
        return (d["direction"], "перекрытие по правилу " + d["rule_id"]) if d else (prev_dir, "перекрытие в ту же сторону (правило не сработало)")
    broke = a > 0 and tl.body_ratio(x) >= float(m["flip_body_ratio"]) and tl.rng(x) >= float(m["flip_range_atr"]) * a
    if broke and level is not None:
        broke = (x["c"] < level) if prev_dir == "call" else (x["c"] > level)
    if broke:
        nd = "put" if prev_dir == "call" else "call"
        return nd, "свеча пробила уровень телом без тени — перекрытие в сторону пробоя (OV-FLIP-BREAKOUT)"
    return prev_dir, "свеча оставила тень / не пробила уровень телом — перекрытие в ту же сторону (OV-SAME-DIR, пост 15 07:59)"


def pick_pair(allowed: list, rules: dict | None = None, fixed: str | None = None, live: set | None = None) -> tuple:
    """(pair, why): one pair for the whole session — the setting twin_session_pair, else the best rating among allowed pairs with live quotes."""
    m = mcfg(tl.merged_rules(rules))
    pool = [p for p in allowed if live is None or p in live]
    if fixed:
        if fixed in pool:
            return fixed, f"пара из настройки «пара сессии»: {fixed}"
        return None, f"пара из настройки {fixed} недоступна (нет в списке пар или нет котировок)"
    if not pool:
        return None, "нет разрешённых пар с живыми котировками PO"
    rating = m.get("pair_rating") or {}
    p = max(pool, key=lambda q: (float(rating.get(q, 0)), -pool.index(q)))
    return p, f"лучший рейтинг среди разрешённых пар: {p.replace('_otc', '')} {rating.get(p, '—')}"


def schedule_slots(rules: dict | None = None) -> list:
    m = mcfg(tl.merged_rules(rules))
    return [f"{h:02d}:00" for h in range(int(m["schedule_from_h"]), int(m["schedule_to_h"]) + 1)]


def slot_at(local_dt, slots: list) -> bool:
    return local_dt.strftime("%H:%M") in set(slots or [])


# ── backtest: sessions on stored PO candles ─────────────────────────────────────────────────────────────────────

def _res(direction: str, x: dict) -> str:
    return tl.leg_result(direction, x)


def run_session(cs: list, i0: int, rules: dict, max_overlaps: int, mode: str, entries_cap: int, window: int) -> dict:
    """One session starting with the entry on candle i0 (decision on i0-1). mode: 'minute' (forced every minute) | 'signal'.
    A doji is a loss (series.doji_is_loss); win → new series next minute; last overlap lost → stop (OV-STOP-SESSION)."""
    m = mcfg(rules)
    series, cur, i, entries = [], None, i0, 0
    end_i = min(len(cs), i0 + window)
    while i < end_i:
        if cs[i]["t"] - cs[i - 1]["t"] != 60:
            break
        hist = cs[max(0, i - int(m["level_lookback"]) - 1):i]
        if cur is None:
            if entries >= entries_cap:
                break
            d = minute_decision(hist, rules, force=(mode == "minute"))
            if not d:
                i += 1
                continue
            cur = {"t": cs[i]["t"], "direction": d["direction"], "legs": [], "basis": d.get("basis"), "forced": d.get("forced"),
                   "level": (d.get("evidence") or {}).get("level")}
        r = _res(cur["direction"], cs[i])
        cur["legs"].append(r)
        entries += 1
        if r == "win":
            cur["won"] = True
            series.append(cur)
            cur = None
        elif len(cur["legs"]) > max_overlaps:
            cur["won"] = False
            series.append(cur)
            cur = None
            if m.get("stop_on_full_loss", True):
                i += 1
                break
        else:
            nd, _ = overlap_direction(cs[max(0, i - 60):i + 1], cur["direction"], cur.get("level"), rules)
            cur["direction"] = nd
        i += 1
    if cur is not None:
        cur["won"] = None
        series.append(cur)
    return {"t": cs[i0]["t"], "entries": entries, "minutes": i - i0, "series": series}


def simulate_sessions(by_pair: dict, rules: dict | None = None, max_overlaps: int = 3, mode: str = "minute", seed: int = 1231,
                      every_min: int = 60) -> list:
    """Sessions on history: one session per `every_min` minutes per pair, starting at the hour (:00) when the data allows,
    window/entries from rules.minute (trader: ~9 entries in ~9 minutes)."""
    rules = tl.merged_rules(rules)
    m = mcfg(rules)
    out = []
    rnd = random.Random(seed)
    look = int(m["level_lookback"])
    for pair, rows in by_pair.items():
        cs = tl.norm(rows)
        idx = {c["t"]: k for k, c in enumerate(cs)}
        if not cs:
            continue
        t = (cs[0]["t"] // 3600 + 1) * 3600
        while t <= cs[-1]["t"]:
            k = idx.get(t)
            if k is not None and k > look:
                window = int(m["window_min"]) if mode == "minute" else int(m["window_min"]) * 3
                s = run_session(cs, k, rules, max_overlaps, mode, int(m["max_entries"]), window + (rnd.randint(-2, 2) if mode == "minute" else 0))
                s["pair"] = pair
                out.append(s)
            t += every_min * 60
    return sorted(out, key=lambda s: s["t"])


def session_stats(sessions: list, payout: float = 0.92, mult: float = 2.5, max_overlaps: int = 3) -> dict:
    ser = [x for s in sessions for x in s["series"] if x.get("won") is not None]
    n = len(ser)
    first = sum(1 for x in ser if x["legs"][0] == "win")
    won = sum(1 for x in ser if x["won"])
    stage = [0] * (max_overlaps + 2)
    for x in ser:
        stage[len(x["legs"]) - 1 if x["won"] else max_overlaps + 1] += 1
    pnl = [tl.series_pnl(x["legs"], payout, mult) for x in ser]
    eq = peak = dd = 0.0
    for v in pnl:
        eq += v
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    mean = sum(pnl) / n if n else None
    sd = math.sqrt(sum((v - mean) ** 2 for v in pnl) / (n - 1)) if n > 1 else None
    ents = [s["entries"] for s in sessions]
    return {"sessions": len(sessions), "sessions_with_entries": sum(1 for e in ents if e), "entries": sum(ents),
            "entries_per_session": round(sum(ents) / len(ents), 2) if ents else None,
            "minutes_per_session": round(sum(s["minutes"] for s in sessions) / len(sessions), 2) if sessions else None,
            "series": n, "first_wr": round(first / n * 100, 1) if n else None, "first_ci": tl.wilson(first, n),
            "series_wr": round(won / n * 100, 1) if n else None, "series_ci": tl.wilson(won, n),
            "won_at": {"entry": stage[0], **{f"overlap_{k}": stage[k] for k in range(1, max_overlaps + 1)}}, "full_loss": stage[max_overlaps + 1],
            "ev_per_series": round(mean, 3) if mean is not None else None,
            "ev_ci": (round(mean - 1.96 * sd / math.sqrt(n), 3), round(mean + 1.96 * sd / math.sqrt(n), 3)) if sd else (None, None),
            "total_units": round(sum(pnl), 2), "max_drawdown_units": round(dd, 2),
            "forced_share": round(sum(1 for x in ser if x.get("forced")) / n * 100, 1) if n else None,
            "break_even": tl.break_even(payout, mult, max_overlaps)}


def backtest_modes(by_pair: dict, rules: dict | None = None, payout: float = 0.92, mult: float = 2.5, max_overlaps: int = 3) -> dict:
    """Both modes on the same candles, per pair and total, with an out-of-sample split by time (first/second half of sessions)."""
    out = {"payout": payout, "multiplier": mult, "max_overlaps": max_overlaps, "modes": {}}
    for mode in ("minute", "signal"):
        ses = simulate_sessions(by_pair, rules, max_overlaps, mode)
        res = {"all": session_stats(ses, payout, mult, max_overlaps),
               "pairs": {p: session_stats([s for s in ses if s["pair"] == p], payout, mult, max_overlaps) for p in by_pair}}
        if len(ses) > 1:
            cut = ses[len(ses) // 2]["t"]
            res["first_half"] = session_stats([s for s in ses if s["t"] < cut], payout, mult, max_overlaps)
            res["second_half"] = session_stats([s for s in ses if s["t"] >= cut], payout, mult, max_overlaps)
            res["split_at"] = cut
        out["modes"][mode] = res
    return out
