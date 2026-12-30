"""Цифровой двойник ALEXGOODTRADE: правила стратегии из обучающих видео трейдера как данные + детекторы на минутных свечах.

Всё здесь — чистые функции над списком свечей M1 {t, o, h, l, c} (без сети и базы): уровни поддержки/сопротивления
(кластеры экстремумов и длинных теней, число касаний, сила), структура импульс/коррекция (зигзаг, замедление импульса),
коррекционный коридор (поддержка + сопротивление, ширина в «уровнях»), «гора», W-повтор у сопротивления, вход от уровня
по длинной тени. Пороги — в RULES (JSON в базе, правится из приложения), новые видео добавляют правила, не код.
Бэктест (simulate/stats) — те же детекторы на истории свечей + серия перекрытий по мартингейлу."""
import copy
import math
from statistics import median

# Каждое правило ссылается на видео трейдера (канал @goodtradealex, посты 15/17/18 от 23.03.2026, пара CHF/NOK OTC, M1, экспирация 1 мин).
DEFAULT_RULES = {
    "version": 1,
    "lookback": 60,
    "min_candles": 30,
    "atr_n": 14,
    "levels": {"pivot_k": 2, "cluster_tol_atr": 0.35, "min_touches": 2, "touch_tol_atr": 0.3, "long_wick_ratio": 0.45,
               "max_levels": 10, "step_atr": 1.0},
    "structure": {"zigzag_atr": 1.2, "slow_ratio": 0.7},
    "corridor": {"window": 20, "min_width_levels": 2.0, "max_width_levels": 6.0, "inside_share": 0.8, "min_touches_each": 2},
    "entry": {"wick_min": 0.4, "min_range_atr": 0.5, "min_score": 2.0, "close_inside": True},
    "series": {"overlap_direction": "same", "max_overlaps": None, "multiplier": None, "doji_is_loss": True},
    "session": {"mode": "toggle", "max_entries": 6, "window_min": 30, "pause_min": 20, "pair_cooldown_min": 3,
                "schedule": [], "stop_series_losses": None},
    "rules": [
        {"id": "corridor_narrow_sell", "name": "Сужение коридора: большая свеча без теней → продажа от сопротивления",
         "kind": "corridor_narrow", "side": "put", "enabled": True, "priority": 80,
         "params": {"body_ratio": 0.8, "range_atr": 1.2, "lookback": 8, "wick_min": 0.15},
         "video": "6359", "quote": "хорошая тень снизу трогает поддержку, хорошая тень сверху трогает сопротивление и большая свечка фактически без теней — коридор начинает сужаться; продав от сопротивления, ждём движение до поддержки"},
        {"id": "mountain_buy", "name": "«Гора»: импульс вверх на 4 уровня и возврат к началу → покупка от поддержки",
         "kind": "mountain", "side": "call", "enabled": True, "priority": 75,
         "params": {"min_levels": 4.0, "max_up": 10, "max_down": 10, "return_tol_levels": 0.7, "wick_min": 0.0},
         "video": "6358", "quote": "импульс прошёл 1 2 3 4 ценовых уровня, упёрся в сопротивление и ушёл туда же, откуда начался — в 2 из 3 случаев будет движение до середины горы; дотронулась до поддержки — забрали плюс"},
        {"id": "w_retest_sell", "name": "W у сопротивления: повторная тень от того же уровня → продажа",
         "kind": "w_retest", "side": "put", "enabled": True, "priority": 70,
         "params": {"window": 15, "lows_tol_levels": 1.0},
         "video": "6355", "quote": "сформировалась история как W … снова дошла до сопротивления и не в состоянии его пробить — большая тень; открываем продажу от этого уровня ровно с новой минуты"},
        {"id": "corridor_bounds", "name": "Коррекционный коридор: покупка от поддержки, продажа от сопротивления",
         "kind": "corridor_bound", "side": "both", "enabled": True, "priority": 60, "params": {},
         "video": "6355, 6356", "quote": "в коррекционном коридоре будем забирать на покупку от поддержки и на продажу от уровня сопротивления"},
        {"id": "resistance_rejection_sell", "name": "Продажа от сильного сопротивления (длинная верхняя тень)",
         "kind": "rejection", "side": "put", "enabled": True, "priority": 50, "params": {"min_strength": 2.0},
         "video": "6354", "quote": "уровень сопротивления дал очень хорошую большую тень — либо импульс вниз, либо новый коррекционный коридор чуть ниже; продажа от сопротивления"},
        {"id": "support_rejection_buy", "name": "Покупка от сильной поддержки (длинная нижняя тень)",
         "kind": "rejection", "side": "call", "enabled": True, "priority": 50, "params": {"min_strength": 2.0},
         "video": "6356", "quote": "покупаем от уровня поддержки; если не зайдёт — перекрытие на той же отметке по системе мартингейла"},
    ],
}
KINDS = ("rejection", "corridor_bound", "corridor_narrow", "mountain", "w_retest")
SIDES = ("call", "put", "both")
DIR_RU = {"call": "покупка", "put": "продажа"}


def merged_rules(stored: dict | None) -> dict:
    """Stored rules over the defaults: every section keeps the default keys the stored copy lacks (older saves stay valid)."""
    out = copy.deepcopy(DEFAULT_RULES)
    for k, v in (stored or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = {**out[k], **v}
        elif v is not None or k not in out:
            out[k] = copy.deepcopy(v)
    return out


def validate_rules(r: dict) -> list:
    """Problems that make a rules JSON unusable (empty list = ok)."""
    errs = []
    if not isinstance(r, dict):
        return ["правила должны быть JSON-объектом"]
    for sec in ("levels", "structure", "corridor", "entry", "series", "session"):
        if not isinstance(r.get(sec, {}), dict):
            errs.append(f"«{sec}» должен быть объектом")
    for sec in ("levels", "structure", "corridor", "entry"):
        for k, v in (r.get(sec) or {}).items():
            if isinstance(v, bool):
                continue
            if not isinstance(v, (int, float)) or v < 0:
                errs.append(f"{sec}.{k}: нужно неотрицательное число")
    for k in ("lookback", "min_candles", "atr_n"):
        v = r.get(k)
        if v is not None and (not isinstance(v, int) or isinstance(v, bool) or not 5 <= v <= 500):
            errs.append(f"{k}: целое 5…500")
    ids = set()
    rules = r.get("rules")
    if not isinstance(rules, list) or not rules:
        errs.append("«rules» — непустой список правил")
        rules = []
    for i, x in enumerate(rules):
        if not isinstance(x, dict):
            errs.append(f"rules[{i}]: должен быть объектом")
            continue
        if not x.get("id") or x["id"] in ids:
            errs.append(f"rules[{i}]: нужен уникальный id")
        ids.add(x.get("id"))
        if x.get("kind") not in KINDS:
            errs.append(f"rules[{i}] ({x.get('id')}): kind один из {', '.join(KINDS)}")
        if x.get("side", "both") not in SIDES:
            errs.append(f"rules[{i}] ({x.get('id')}): side — call, put или both")
        if not isinstance(x.get("params", {}), dict):
            errs.append(f"rules[{i}] ({x.get('id')}): params — объект")
    ses = r.get("session") or {}
    if ses.get("mode", "toggle") not in ("toggle", "schedule"):
        errs.append("session.mode — toggle или schedule")
    for k in ("max_entries", "window_min", "pause_min", "pair_cooldown_min"):
        v = ses.get(k)
        if v is not None and (not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0):
            errs.append(f"session.{k}: неотрицательное число")
    if (r.get("series") or {}).get("overlap_direction", "same") not in ("same", "rule"):
        errs.append("series.overlap_direction — same или rule")
    return errs


def norm(rows) -> list:
    """Candles as {t, o, h, l, c}; accepts snap/ownsig rows (open/high/low/close, t/time) and stored {ts, o, c} (no wicks)."""
    out = {}
    for r in rows or []:
        t = r.get("t", r.get("time", r.get("ts", r.get("timestamp"))))
        o = r.get("o", r.get("open"))
        c = r.get("c", r.get("close"))
        if t is None or o is None or c is None:
            continue
        o, c = float(o), float(c)
        h = r.get("h", r.get("high"))
        lo = r.get("l", r.get("low"))
        h = max(float(h), o, c) if h is not None else max(o, c)
        lo = min(float(lo), o, c) if lo is not None else min(o, c)
        out[int(float(t))] = {"t": int(float(t)), "o": o, "h": h, "l": lo, "c": c}
    return [out[k] for k in sorted(out)]


def has_wicks(cs: list) -> bool:
    return any(x["h"] > max(x["o"], x["c"]) or x["l"] < min(x["o"], x["c"]) for x in cs)


def rng(x):
    return x["h"] - x["l"]


def upper_wick(x):
    return x["h"] - max(x["o"], x["c"])


def lower_wick(x):
    return min(x["o"], x["c"]) - x["l"]


def wick_ratio(x, side: str) -> float:
    r = rng(x)
    if r <= 0:
        return 0.0
    return (upper_wick(x) if side == "put" else lower_wick(x)) / r


def body_ratio(x) -> float:
    r = rng(x)
    return abs(x["c"] - x["o"]) / r if r > 0 else 0.0


def atr(cs: list, n: int = 14) -> float:
    xs = [rng(x) for x in cs[-n:] if rng(x) > 0]
    if xs:
        return sum(xs) / len(xs)
    moves = [abs(cs[i]["c"] - cs[i - 1]["c"]) for i in range(1, len(cs))][-n:]
    return (sum(moves) / len(moves)) if moves and sum(moves) else 0.0


def pivots(cs: list, k: int) -> tuple:
    highs, lows = [], []
    for i in range(k, len(cs) - k):
        win = cs[i - k:i + k + 1]
        if cs[i]["h"] >= max(x["h"] for x in win) and any(cs[i]["h"] > x["h"] for x in win):
            highs.append(i)
        if cs[i]["l"] <= min(x["l"] for x in win) and any(cs[i]["l"] < x["l"] for x in win):
            lows.append(i)
    return highs, lows


def levels(cs: list, a: float, cfg: dict) -> list:
    """Horizontal levels from closed candles: swing highs/lows and long-wick extremes, clustered within cluster_tol_atr·ATR.
    touches = candles whose high or low came within touch_tol_atr·ATR of the level («цена ловила неопределённость»)."""
    if not cs or a <= 0:
        return []
    k = int(cfg.get("pivot_k", 2))
    highs, lows = pivots(cs, k)
    lw = float(cfg.get("long_wick_ratio", 0.45))
    pts = [(cs[i]["h"], i, False) for i in highs] + [(cs[i]["l"], i, False) for i in lows]
    for i, x in enumerate(cs):
        if wick_ratio(x, "put") >= lw and rng(x) >= 0.5 * a:
            pts.append((x["h"], i, True))
        if wick_ratio(x, "call") >= lw and rng(x) >= 0.5 * a:
            pts.append((x["l"], i, True))
    if not pts:
        return []
    tol = float(cfg.get("cluster_tol_atr", 0.35)) * a
    ttol = float(cfg.get("touch_tol_atr", 0.3)) * a
    clusters = []
    for p, i, w in sorted(pts):
        if clusters and p - clusters[-1]["mean"] <= tol:
            c = clusters[-1]
            c["pts"].append((p, i, w))
            c["mean"] = sum(q[0] for q in c["pts"]) / len(c["pts"])
        else:
            clusters.append({"mean": p, "pts": [(p, i, w)]})
    out = []
    n = len(cs)
    for c in clusters:
        lv = c["mean"]
        touch_idx = [i for i, x in enumerate(cs) if abs(x["h"] - lv) <= ttol or abs(x["l"] - lv) <= ttol]
        wicks = len({i for _, i, w in c["pts"] if w})
        last = max([i for _, i, _ in c["pts"]] + touch_idx)
        recent = 0.5 if last >= n - 15 else 0.0
        out.append({"price": lv, "touches": len(touch_idx), "wicks": wicks, "last_i": last,
                    "strength": round(len(touch_idx) + 0.5 * wicks + recent, 2)})
    keep = [x for x in out if x["touches"] >= int(cfg.get("min_touches", 2)) or x["wicks"] >= 1]
    keep.sort(key=lambda x: -x["strength"])
    keep = keep[:int(cfg.get("max_levels", 10))]
    return sorted(keep, key=lambda x: x["price"])


def level_step(lvls: list, a: float, cfg: dict) -> float:
    """One «ценовой уровень» as a distance: step_atr·ATR (on the trader's M1 charts one level ≈ one ordinary candle;
    «импульс прошёл 1 2 3 4 ценовых уровня» took about four candles)."""
    return float(cfg.get("step_atr", 1.0)) * a


def zigzag(cs: list, thr: float) -> list:
    """Impulse/correction legs: price swings of at least thr; each leg {dir, start_i, end_i, size, n}."""
    if len(cs) < 3 or thr <= 0:
        return []
    legs = []
    piv_i, piv_p, d = 0, cs[0]["c"], None
    ext_i, ext_p = 0, cs[0]["c"]
    for i, x in enumerate(cs[1:], 1):
        if d is None:
            if x["h"] - piv_p >= thr:
                d, ext_i, ext_p = "up", i, x["h"]
            elif piv_p - x["l"] >= thr:
                d, ext_i, ext_p = "down", i, x["l"]
            continue
        if d == "up":
            if x["h"] > ext_p:
                ext_i, ext_p = i, x["h"]
            elif ext_p - x["l"] >= thr:
                legs.append({"dir": "up", "start_i": piv_i, "end_i": ext_i, "size": ext_p - piv_p, "n": max(1, ext_i - piv_i)})
                piv_i, piv_p, d, ext_i, ext_p = ext_i, ext_p, "down", i, x["l"]
        else:
            if x["l"] < ext_p:
                ext_i, ext_p = i, x["l"]
            elif x["h"] - ext_p >= thr:
                legs.append({"dir": "down", "start_i": piv_i, "end_i": ext_i, "size": piv_p - ext_p, "n": max(1, ext_i - piv_i)})
                piv_i, piv_p, d, ext_i, ext_p = ext_i, ext_p, "up", i, x["h"]
    if d:
        legs.append({"dir": d, "start_i": piv_i, "end_i": ext_i, "size": abs(ext_p - piv_p), "n": max(1, ext_i - piv_i), "open": True})
    return legs


def structure(cs: list, a: float, step: float, cfg: dict) -> dict:
    """Market structure the trader narrates: last legs in «levels», and whether an impulse slowed (fewer/smaller candles than the
    previous impulse the same way) — then the next move the other way should be bigger (video 6354)."""
    legs = zigzag(cs, float(cfg.get("zigzag_atr", 1.2)) * a)
    out = {"legs": [{"dir": x["dir"], "levels": round(x["size"] / step, 1) if step else None, "candles": x["n"]} for x in legs[-4:]]}
    ratio = float(cfg.get("slow_ratio", 0.7))
    slowed = None
    for d in ("down", "up"):
        same = [x for x in legs if x["dir"] == d]
        if len(same) >= 2:
            a1, a2 = same[-2], same[-1]
            if a2["n"] <= a1["n"] * ratio or a2["size"] <= a1["size"] * ratio:
                if slowed is None or a2["end_i"] > slowed["end_i"]:
                    slowed = {"dir": d, "end_i": a2["end_i"], "prev_candles": a1["n"], "candles": a2["n"]}
    out["slowed"] = slowed
    if legs:
        last = legs[-1]
        out["last"] = {"dir": last["dir"], "levels": round(last["size"] / step, 1) if step else None, "candles": last["n"]}
    return out


def corridor(cs: list, lvls: list, a: float, step: float, ccfg: dict, lcfg: dict) -> dict | None:
    """Corrective corridor: the narrowest support/resistance pair holding ≥ inside_share of the last `window` closes,
    both touched ≥ min_touches_each times, width min…max «levels» (the trader: «шириной он может быть 4 ценовых уровня»)."""
    w = int(ccfg.get("window", 20))
    win = cs[-w:]
    if len(win) < max(6, w // 2) or len(lvls) < 2 or step <= 0:
        return None
    ttol = float(lcfg.get("touch_tol_atr", 0.3)) * a
    need = int(ccfg.get("min_touches_each", 2))
    best = None
    for i, s in enumerate(lvls):
        for r in lvls[i + 1:]:
            width = (r["price"] - s["price"]) / step
            if not float(ccfg.get("min_width_levels", 2)) <= width <= float(ccfg.get("max_width_levels", 6)):
                continue
            inside = sum(1 for x in win if s["price"] - ttol <= x["c"] <= r["price"] + ttol) / len(win)
            if inside < float(ccfg.get("inside_share", 0.8)):
                continue
            rt = sum(1 for x in win if abs(x["h"] - r["price"]) <= ttol)
            st = sum(1 for x in win if abs(x["l"] - s["price"]) <= ttol)
            if rt < need or st < need:
                continue
            cand = {"support": s["price"], "resistance": r["price"], "width_levels": round(width, 1), "touches_support": st,
                    "touches_resistance": rt, "inside": round(inside, 2)}
            if best is None or width < best["width_levels"]:
                best = cand
    return best


def _touch(x: dict, lv: float, side: str, ttol: float, close_inside: bool) -> bool:
    """The candle reached the level from inside and did not close through it (put: from below at a resistance)."""
    if side == "put":
        hit = x["h"] >= lv - ttol and x["h"] <= lv + 2 * ttol
        return hit and (not close_inside or max(x["o"], x["c"]) <= lv + ttol)
    hit = x["l"] <= lv + ttol and x["l"] >= lv - 2 * ttol
    return hit and (not close_inside or min(x["o"], x["c"]) >= lv - ttol)


def _rejection(x, lvls, side, a, cfg, min_strength):
    e = cfg["entry"]
    ttol = float(cfg["levels"].get("touch_tol_atr", 0.3)) * a
    if rng(x) < float(e.get("min_range_atr", 0.5)) * a or wick_ratio(x, side) < float(e.get("wick_min", 0.4)):
        return None
    ext = x["h"] if side == "put" else x["l"]
    cands = [lv for lv in lvls if lv["strength"] >= min_strength and _touch(x, lv["price"], side, ttol, e.get("close_inside", True))]
    if not cands:
        return None
    lv = min(cands, key=lambda v: abs(v["price"] - ext))
    return lv


def _ctx(cs: list, rules: dict) -> dict:
    hist = cs[:-1]
    a = atr(hist, int(rules.get("atr_n", 14)))
    lvls = levels(hist, a, rules["levels"])
    step = level_step(lvls, a, rules["levels"])
    return {"atr": a, "levels": lvls, "step": step, "structure": structure(hist, a, step, rules["structure"]),
            "corridor": corridor(hist, lvls, a, step, rules["corridor"], rules["levels"])}


def _ev_level(lv: dict) -> dict:
    return {"level": lv["price"], "touches": lv["touches"], "wicks": lv["wicks"], "strength": lv["strength"]}


def detect(kind: str, side: str, cs: list, cx: dict, rules: dict, params: dict) -> dict | None:
    """One rule kind on the forming candle cs[-1] (decided ~0.9 s before its close). Returns evidence + score or None."""
    x, a, lvls, step = cs[-1], cx["atr"], cx["levels"], cx["step"]
    if a <= 0:
        return None
    lc = rules["levels"]
    ttol = float(lc.get("touch_tol_atr", 0.3)) * a
    wr = round(wick_ratio(x, side), 2)
    if kind == "rejection":
        lv = _rejection(x, lvls, side, a, rules, float(params.get("min_strength", 2.0)))
        if not lv:
            return None
        score = lv["strength"]
        sl = cx["structure"].get("slowed")
        if sl and ((side == "put" and sl["dir"] == "down") or (side == "call" and sl["dir"] == "up")):
            score += 0.5  # the opposite impulse slowed: the move into this level was the bigger one (video 6354)
        return {**_ev_level(lv), "wick_ratio": wr, "score": round(score, 2)}
    if kind == "corridor_bound":
        cor = cx["corridor"]
        if not cor:
            return None
        lv_p = cor["resistance"] if side == "put" else cor["support"]
        if rng(x) < float(rules["entry"].get("min_range_atr", 0.5)) * a * 0.6 or wr < float(rules["entry"].get("wick_min", 0.4)) * 0.75:
            return None
        if not _touch(x, lv_p, side, ttol, rules["entry"].get("close_inside", True)):
            return None
        t = cor["touches_resistance"] if side == "put" else cor["touches_support"]
        return {"level": lv_p, "touches": t, "wick_ratio": wr, "corridor": cor, "score": round(2.0 + 0.25 * t, 2)}
    if kind == "corridor_narrow":
        cor = cx["corridor"]
        if not cor:
            return None
        lb = int(params.get("lookback", 8))
        recent = cs[-lb - 1:-1]
        lw = float(lc.get("long_wick_ratio", 0.45))
        low_touch = any(wick_ratio(y, "call") >= lw and abs(y["l"] - cor["support"]) <= ttol for y in recent)
        up_touch = any(wick_ratio(y, "put") >= lw and abs(y["h"] - cor["resistance"]) <= ttol for y in recent)
        big = [j for j, y in enumerate(recent) if body_ratio(y) >= float(params.get("body_ratio", 0.8)) and rng(y) >= float(params.get("range_atr", 1.2)) * a]
        if not (low_touch and up_touch and big):
            return None
        lv_p = cor["resistance"] if side == "put" else cor["support"]
        if not _touch(x, lv_p, side, ttol, True) or wr < float(params.get("wick_min", 0.15)):
            return None
        return {"level": lv_p, "wick_ratio": wr, "corridor": cor, "big_candle_ago": len(recent) - big[-1],
                "target": cor["support"] if side == "put" else cor["resistance"], "score": 3.0}
    if kind == "mountain":
        up, down = int(params.get("max_up", 10)), int(params.get("max_down", 10))
        hist = cs[:-1]
        n = len(hist)
        tolr = float(params.get("return_tol_levels", 0.7)) * step
        need = float(params.get("min_levels", 4.0)) * step
        best = None
        for p in range(max(1, n - down), n):
            for b in range(max(0, p - up), p):
                if side == "call":
                    base, peak = hist[b]["l"], hist[p]["h"]
                    height = peak - base
                    if height < need or peak < max(y["h"] for y in hist[b:n]):
                        continue
                    if min(y["l"] for y in hist[b:p + 1]) < base - 1e-12:
                        continue
                    ok = abs(x["l"] - base) <= tolr and x["l"] >= base - tolr and x["c"] > x["l"]
                else:
                    base, peak = hist[b]["h"], hist[p]["l"]
                    height = base - peak
                    if height < need or peak > min(y["l"] for y in hist[b:n]):
                        continue
                    if max(y["h"] for y in hist[b:p + 1]) > base + 1e-12:
                        continue
                    ok = abs(x["h"] - base) <= tolr and x["h"] <= base + tolr and x["c"] < x["h"]
                if ok and wr >= float(params.get("wick_min", 0.0)) and (best is None or height > best["height"]):
                    best = {"base": base, "peak": peak, "height": height, "b": b, "p": p}
        if not best:
            return None
        mid = (best["base"] + best["peak"]) / 2
        return {"level": best["base"], "peak": best["peak"], "target": mid, "mountain_levels": round(best["height"] / step, 1),
                "candles_up": best["p"] - best["b"], "candles_down": n - best["p"], "wick_ratio": wr, "score": 3.0}
    if kind == "w_retest":
        w = int(params.get("window", 15))
        hist = cs[:-1]
        n = len(hist)
        k = int(lc.get("pivot_k", 2))
        highs, lows = pivots(hist, max(1, k - 1))
        a_piv, b_piv = (lows, highs) if side == "put" else (highs, lows)
        a_piv = [i for i in a_piv if i >= n - w]
        tl = float(params.get("lows_tol_levels", 1.0)) * step
        key = "l" if side == "put" else "h"
        mid_key = "h" if side == "put" else "l"
        for j in range(len(a_piv) - 1, 0, -1):
            i2, i1 = a_piv[j], a_piv[j - 1]
            if abs(hist[i2][key] - hist[i1][key]) > tl:
                continue
            between = [i for i in b_piv if i1 < i < i2]
            if not between:
                continue
            m = max(between, key=lambda i: hist[i][mid_key]) if side == "put" else min(between, key=lambda i: hist[i][mid_key])
            lv_p = hist[m][mid_key]
            near = [lv for lv in lvls if abs(lv["price"] - lv_p) <= ttol * 2]
            if near:
                lv_p = near[0]["price"]
            if wr < float(rules["entry"].get("wick_min", 0.4)) or not _touch(x, lv_p, side, ttol, True):
                continue
            return {"level": lv_p, "wick_ratio": wr, "w_lows": [hist[i1][key], hist[i2][key]], "w_mid_i_ago": n - m,
                    "touches": (near[0]["touches"] if near else 1) + 1, "score": 3.0}
        return None
    return None


def evaluate(rows, rules: dict | None = None) -> dict | None:
    """Best rule firing on the forming candle (last row): {rule_id, rule, direction, evidence, structure, ...} or None."""
    rules = merged_rules(rules)
    cs = norm(rows)[-int(rules.get("lookback", 60)):]
    if len(cs) < int(rules.get("min_candles", 30)):
        return None
    cx = _ctx(cs, rules)
    best = None
    for r in sorted([r for r in rules["rules"] if r.get("enabled", True)], key=lambda r: -float(r.get("priority", 0))):
        sides = ("call", "put") if r.get("side", "both") == "both" else (r["side"],)
        for side in sides:
            ev = detect(r.get("kind"), side, cs, cx, rules, r.get("params") or {})
            if not ev or ev["score"] < float(rules["entry"].get("min_score", 2.0)):
                continue
            cand = {"rule_id": r["id"], "rule": r.get("name") or r["id"], "video": r.get("video"), "direction": side,
                    "priority": float(r.get("priority", 0)), "evidence": {**ev, "atr": cx["atr"], "level_step": cx["step"]},
                    "structure": cx["structure"], "corridor": cx["corridor"], "candle_t": cs[-1]["t"]}
            if best is None or (cand["priority"], ev["score"]) > (best["priority"], best["evidence"]["score"]):
                best = cand
        if best:
            break  # rules are tried by priority: the first priority group that fires wins
    return best


def _pf(v) -> str:
    return "—" if v is None else f"{v:.6f}".rstrip("0").rstrip(".")


def understood(d: dict) -> str:
    """«Что я понял» for one twin decision, in the trader's words."""
    ev = d.get("evidence") or {}
    dr = DIR_RU.get(d.get("direction"), d.get("direction"))
    parts = [f"{d.get('rule')}: {dr} от уровня {_pf(ev.get('level'))}"]
    if ev.get("touches") is not None:
        parts.append(f"касаний {ev['touches']}")
    if ev.get("wick_ratio") is not None:
        parts.append(f"тень {int(round(ev['wick_ratio'] * 100))}% свечи")
    if ev.get("strength") is not None:
        parts.append(f"сила уровня {ev['strength']}")
    cor = ev.get("corridor") or d.get("corridor")
    if cor:
        parts.append(f"коридор {_pf(cor['support'])}–{_pf(cor['resistance'])} (~{cor['width_levels']} ур.)")
    if ev.get("mountain_levels"):
        parts.append(f"гора {ev['mountain_levels']} ур., цель середина {_pf(ev.get('target'))}")
    st = d.get("structure") or {}
    if st.get("slowed"):
        parts.append(f"импульс {'вниз' if st['slowed']['dir'] == 'down' else 'вверх'} замедлился ({st['slowed']['prev_candles']}→{st['slowed']['candles']} свечей)")
    if d.get("video"):
        parts.append(f"видео {d['video']}")
    return "; ".join(parts)


# ── Backtest ───────────────────────────────────────────────────────────────────────────────────────────────────────

def leg_result(direction: str, x: dict) -> str:
    if x["c"] == x["o"]:
        return "draw"
    return "win" if (x["c"] > x["o"]) == (direction == "call") else "loss"


def simulate(by_pair: dict, rules: dict | None = None, max_overlaps: int = 3, cooldown_min: float | None = None) -> list:
    """Series the twin would have opened on stored candles: decision on candle i, first leg = candle i+1, overlaps on the
    next candles in the same direction until the first win (a doji is not a win), at most max_overlaps overlaps; one series
    per pair at a time; per-pair cooldown after a series."""
    rules = merged_rules(rules)
    look = int(rules.get("lookback", 60))
    cd = (float(rules["session"].get("pair_cooldown_min", 3)) if cooldown_min is None else cooldown_min) * 60
    out = []
    for pair, rows in by_pair.items():
        cs = norm(rows)
        i = int(rules.get("min_candles", 30))
        free_at = 0
        while i < len(cs) - 1:
            if cs[i]["t"] < free_at or cs[i + 1]["t"] - cs[i]["t"] != 60:
                i += 1
                continue
            d = evaluate(cs[max(0, i + 1 - look):i + 1], rules)
            if not d:
                i += 1
                continue
            legs = []
            j = i + 1
            while j < len(cs) and len(legs) <= max_overlaps and cs[j]["t"] - cs[j - 1]["t"] == 60:
                legs.append(leg_result(d["direction"], cs[j]))
                if legs[-1] == "win":
                    break
                j += 1
            if not legs:
                break
            out.append({"pair": pair, "t": cs[i + 1]["t"], "direction": d["direction"], "rule_id": d["rule_id"], "legs": legs,
                        "won": legs[-1] == "win", "complete": legs[-1] == "win" or len(legs) == max_overlaps + 1})
            free_at = cs[min(j, len(cs) - 1)]["t"] + cd
            i = j + 1
    return sorted(out, key=lambda s: s["t"])


def series_pnl(legs: list, payout: float, mult: float) -> float:
    """Stake units (first stake = 1): win +payout·stake, loss −stake, draw 0 (stake returned)."""
    pnl, stake = 0.0, 1.0
    for r in legs:
        pnl += payout * stake if r == "win" else (-stake if r == "loss" else 0.0)
        stake *= mult
    return pnl


def wilson(k: int, n: int, z: float = 1.96) -> tuple:
    if n == 0:
        return (None, None)
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (round(max(0.0, c - h) * 100, 1), round(min(1.0, c + h) * 100, 1))


def ev_series(p: float, payout: float, mult: float, k: int) -> float:
    """Expected stake-unit P/L of a series with independent legs won with probability p (no draws)."""
    ev, spent, stake = 0.0, 0.0, 1.0
    for j in range(k + 1):
        ev += (1 - p) ** j * p * (payout * stake - spent)
        spent += stake
        stake *= mult
    return ev - (1 - p) ** (k + 1) * spent


def break_even(payout: float, mult: float, k: int) -> dict:
    """Leg win rate where the series EV is 0 (the same as a single bet: 1/(1+payout) — martingale changes risk, not the sign)
    and the series win rate it implies."""
    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if ev_series(mid, payout, mult, k) < 0 else (lo, mid)
    p = (lo + hi) / 2
    return {"leg_wr": round(p * 100, 2), "series_wr": round((1 - (1 - p) ** (k + 1)) * 100, 2), "single_bet_wr": round(100 / (1 + payout), 2)}


def stats(series: list, payout: float = 0.92, mult: float = 2.5, max_overlaps: int = 3) -> dict:
    n = len(series)
    full = [s for s in series if s["complete"]]
    first_w = sum(1 for s in series if s["legs"][0] == "win")
    legs = [r for s in series for r in s["legs"]]
    leg_w = sum(1 for r in legs if r == "win")
    won = sum(1 for s in full if s["won"])
    ruin = sum(1 for s in full if not s["won"])
    pnls = [series_pnl(s["legs"], payout, mult) for s in full]
    eq = peak = dd = 0.0
    for v in pnls:
        eq += v
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    mean = sum(pnls) / len(pnls) if pnls else None
    sd = math.sqrt(sum((v - mean) ** 2 for v in pnls) / (len(pnls) - 1)) if len(pnls) > 1 else None
    ci = (round(mean - 1.96 * sd / math.sqrt(len(pnls)), 3), round(mean + 1.96 * sd / math.sqrt(len(pnls)), 3)) if sd is not None else (None, None)
    p_leg = leg_w / len(legs) if legs else None
    by_rule = {}
    for s in series:
        r = by_rule.setdefault(s["rule_id"], {"series": 0, "first_win": 0})
        r["series"] += 1
        r["first_win"] += s["legs"][0] == "win"
    return {
        "series": n, "complete_series": len(full), "legs": len(legs),
        "first_leg_wr": round(first_w / n * 100, 1) if n else None, "first_leg_ci": wilson(first_w, n),
        "leg_wr": round(p_leg * 100, 1) if p_leg is not None else None, "leg_ci": wilson(leg_w, len(legs)),
        "series_wr": round(won / len(full) * 100, 1) if full else None, "series_ci": wilson(won, len(full)),
        "ruin_series": ruin, "ruin_rate": round(ruin / len(full) * 100, 2) if full else None, "ruin_ci": wilson(ruin, len(full)),
        "ruin_theory": round((1 - p_leg) ** (max_overlaps + 1) * 100, 2) if p_leg is not None else None,
        "ev_per_series": round(mean, 3) if mean is not None else None, "ev_ci": ci,
        "total_units": round(sum(pnls), 2), "max_drawdown_units": round(dd, 2),
        "worst_series_units": round(-sum(mult ** j for j in range(max_overlaps + 1)), 2),
        "break_even": break_even(payout, mult, max_overlaps), "by_rule": by_rule,
    }


def backtest(by_pair: dict, rules: dict | None = None, payout: float = 0.92, mult: float = 2.5, max_overlaps: int = 3) -> dict:
    """Full table: all data + the two halves of time (out-of-sample check: the rules are fixed, not fitted on either half)."""
    ser = simulate(by_pair, rules, max_overlaps)
    out = {"all": stats(ser, payout, mult, max_overlaps), "payout": payout, "multiplier": mult, "max_overlaps": max_overlaps}
    if ser:
        cut = ser[len(ser) // 2]["t"] if len(ser) > 1 else ser[0]["t"] + 1
        out["first_half"] = stats([s for s in ser if s["t"] < cut], payout, mult, max_overlaps)
        out["second_half"] = stats([s for s in ser if s["t"] >= cut], payout, mult, max_overlaps)
        out["split_at"] = cut
    out["series_list"] = ser[-200:]
    return out
