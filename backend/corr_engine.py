"""Самоанализ проигрышей и автокоррекция правил своего сигнала. Чистые вычисления (запускаются в отдельном процессе)."""
import copy
import random
import time

import candle_rules as cr

PAY, MIN_N, TRAIN = 0.8, 12, 0.7
DAY_H = [(0, 3), (3, 6), (6, 9), (9, 12), (12, 15), (15, 18), (18, 21), (21, 24)]


class S:
    """One pair+timeframe history with precomputed arrays."""

    def __init__(self, asset: str, tf: int, c: list, stoch: tuple):
        self.asset, self.tf, self.c = asset, tf, c
        self.hi = [x["high"] for x in c]
        self.lo = [x["low"] for x in c]
        self.col = [cr.color(x) for x in c]
        self._kd = {}
        self.base = tuple(int(x) for x in stoch)

    def kd(self, p: tuple):
        if p not in self._kd:
            if len(self._kd) > 48:
                self._kd = {self.base: self._kd[self.base]} if self.base in self._kd else {}
            self._kd[p] = cr.stoch_kd(self.c, *p)
        return self._kd[p]


def _sdouble(s: S, i: int, k: dict) -> tuple:
    kk = s.kd((int(k.get("period", 14)), int(k.get("smooth", 3)), int(k.get("d", 3))))[0]
    top = k.get("side", "top") == "top"
    lv = float(k.get("level", 80 if top else 20))
    n = int(k.get("lookback", 30))
    lo = max(1, i - n + 1)
    v = (lambda j: kk[j]) if top else (lambda j: 100 - kk[j])
    lv = lv if top else 100 - lv
    pk = [j for j in range(lo, i) if v(j) >= v(j - 1) and v(j) > v(j + 1) and v(j) > lv]
    if len(pk) < 2 or pk[-1] < i - 3 or not v(i) < v(pk[-1]):
        return False, 0
    a, b = pk[-2], pk[-1]
    dip = min(min(v(j) for j in range(a, b + 1)), 1e9)
    d = min(v(a), v(b)) - dip
    return d >= float(k.get("min_dip", 5)), d


def _pdouble(s: S, i: int, k: dict) -> bool:
    top, n, tol = k.get("side", "top") == "top", int(k.get("lookback", 40)), float(k.get("tol_pct", 0.15)) / 100
    v = s.hi if top else [-x for x in s.lo]
    lo = max(1, i - n + 1)
    pk = [j for j in range(lo, i) if v[j] >= v[j - 1] and v[j] > v[j + 1]]
    if len(pk) < 2 or pk[-1] < i - 4:
        return False
    b = pk[-1]
    a = max((j for j in pk[:-1] if b - j >= 4), key=lambda j: v[j], default=None)
    if a is None or abs(v[a] - v[b]) > abs(v[a]) * tol:
        return False
    dip = min(v[a:b + 1])
    return min(v[a], v[b]) - dip >= abs(v[a]) * tol and v[i] < v[b]


def cond(s: S, i: int, k: dict) -> bool:
    t = k.get("t")
    if t == "stoch":
        kk, dd = s.kd((int(k.get("period", 14)), int(k.get("smooth", 3)), int(k.get("d", 3))))
        return cr._cmp((dd if k.get("line") == "d" else kk)[i], k.get("op", "<"), float(k.get("v", 20)))
    if t == "stoch_double":
        return _sdouble(s, i, k)[0]
    if t == "double":
        return _pdouble(s, i, k)
    if t == "colors":
        seq = k.get("seq") or []
        return i + 1 >= len(seq) and all(q in ("any", s.col[i - len(seq) + 1 + j]) for j, q in enumerate(seq))
    return cr.cond_ok(s.c[max(0, i - cr.WINDOW + 1):i + 1], k)


def hour_of(s: S, i: int):
    t = s.c[i].get("time")
    return None if t is None else int(t) // 3600 % 24


def expiry(s: S, i: int, rules: dict) -> int:
    base = max(1, int(rules.get("expiry_candles", 1)))
    if rules.get("expiry_mode") != "stoch_halfwave":
        return base
    p = tuple(int(x) for x in (rules.get("stoch") or [14, 3, 3]))
    kk = s.kd(p)[0][max(0, i - cr.WINDOW + 1):i + 1]
    runs, start, side = [], None, None
    for j, x in enumerate(kk):
        z = "hi" if x >= 80 else "lo" if x <= 20 else None
        if z and z != side:
            if side is not None:
                runs.append(j - start)
            start, side = j, z
    hw = round(sum(runs) / len(runs) * float(rules.get("expiry_mult", 1))) if runs else None
    return max(1, min(12, hw)) if hw else base


def trades(series: list, rules: dict, feats: bool = False) -> list:
    conds = [k for k in rules.get("conditions") or [] if not k.get("off")]
    if not conds:
        return []
    call, skip = rules.get("direction") == "call", set(rules.get("skip_hours_utc") or [])
    out = []
    for s in series:
        n, i = len(s.c), 30
        while i < n - 1:
            if (not skip or hour_of(s, i) not in skip) and all(cond(s, i, k) for k in conds):
                exp = expiry(s, i, rules)
                if i + exp >= n:
                    break
                d = s.c[i + exp]["close"] - s.c[i]["close"]
                if d != 0:
                    t = {"asset": s.asset, "tf": s.tf, "time": s.c[i].get("time"), "win": (d > 0) == call, "exp": exp, "train": i < n * TRAIN}
                    if feats:
                        t["f"] = features(s, i, rules)
                    out.append(t)
                i += exp
            i += 1
    return out


def features(s: S, i: int, rules: dict) -> dict:
    kk = s.kd(s.base)[0]
    x = s.c[i]
    rng = x["high"] - x["low"]
    atr = sum(s.hi[j] - s.lo[j] for j in range(max(0, i - 13), i + 1)) / min(14, i + 1) / x["close"] * 100
    tr = (x["close"] - s.c[max(0, i - 10)]["close"]) / s.c[max(0, i - 10)]["close"] * 100
    sd = next((k for k in rules.get("conditions") or [] if k.get("t") == "stoch_double"), None)
    return {"k": round(kk[i], 1), "dip": round(_sdouble(s, i, {**sd, "min_dip": 0})[1], 1) if sd else None,
            "body": round(abs(x["close"] - x["open"]) / rng, 2) if rng > 0 else 0, "atr": round(atr, 4), "trend": round(tr, 3), "h": hour_of(s, i)}


def score(ts: list) -> dict:
    def part(xs):
        w = sum(t["win"] for t in xs)
        return {"n": len(xs), "wins": w, "wr": round(w / len(xs) * 100, 1) if xs else None, "profit": round(w * PAY - (len(xs) - w), 2)}
    tr, te = [t for t in ts if t["train"]], [t for t in ts if not t["train"]]
    a, b, c = part(ts), part(tr), part(te)
    return {**a, "train": b, "test": c, "fit": b["profit"] * min(1.0, b["n"] / MIN_N) if b["n"] else -99}


def build(raw: list, rules: dict) -> list:
    st = tuple(int(x) for x in (rules.get("stoch") or [14, 3, 3]))
    return [S(r["asset"], r["tf"], r["candles"], st) for r in raw if len(r["candles"]) > 60]


def _bk(v, cuts, names):
    return next((n for c, n in zip(cuts, names) if v < c), names[-1])


def analyze(raw: list, rules: dict, tz_off_h: int = 0) -> dict:
    series = build(raw, rules)
    ts = trades(series, rules, feats=True)
    sc = score(ts)
    base = sc["wr"] or 0
    groups = {}

    def add(name, val, t):
        g = groups.setdefault((name, val), [0, 0])
        g[0 if t["win"] else 1] += 1
    for t in ts:
        f = t["f"]
        if f["h"] is not None:
            h = (f["h"] + tz_off_h) % 24
            add("часы", next(f"{a:02d}–{b:02d}" for a, b in DAY_H if a <= h < b), t)
        add("таймфрейм", f"M{t['tf'] // 60}", t)
        add("пара", t["asset"].replace("_otc", " OTC"), t)
        add("стохастик %K на входе", _bk(f["k"], [85, 90, 95], ["<85", "85–90", "90–95", "≥95"]), t)
        if f["dip"] is not None:
            add("глубина провала между горбами", _bk(f["dip"], [10, 20], ["<10", "10–20", "≥20"]), t)
        add("тело свечи входа", _bk(f["body"], [0.3, 0.6], ["маленькое", "среднее", "большое"]), t)
        add("тренд 10 свечей", "вверх" if f["trend"] > 0.02 else "вниз" if f["trend"] < -0.02 else "боковик", t)
        add("экспирация (свечей)", _bk(t["exp"], [4, 7], ["1–3", "4–6", "7–12"]), t)
    rows = [{"f": k[0], "v": k[1], "n": w + l, "losses": l, "wr": round(w / (w + l) * 100, 1)} for k, (w, l) in groups.items() if w + l >= 3]
    bad = sorted([r for r in rows if r["wr"] < base - 8 and r["losses"] >= 2], key=lambda r: (r["wr"] - base) * r["n"])[:10]
    good = sorted([r for r in rows if r["wr"] > base + 8 and r["n"] >= 3], key=lambda r: -(r["wr"] - base) * r["n"])[:6]
    losers = [{"asset": t["asset"], "tf": t["tf"], "time": t["time"], "exp": t["exp"], **t["f"]} for t in ts if not t["win"]][-30:]
    return {"score": sc, "bad": bad, "good": good, "losers": list(reversed(losers)), "series": len(series)}


STK = {"period": (5, 30, 1), "smooth": (1, 6, 1), "d": (1, 6, 1)}
SPACE = {"stoch_double": {"level": (65, 92, 1), "lookback": (12, 60, 1), "min_dip": (1, 25, 1), **STK},
         "stoch_cross": {"within": (1, 5, 1), "zone": (35, 65, 1), **STK},
         "stoch": {"v": (5, 95, 1), **STK},
         "vortex": {"period": (2, 30, 1), "within": (1, 5, 1)},
         "vortex_align": {"within": (1, 5, 1), "fast_period": (2, 7, 1), "slow_period": (8, 40, 1)},
         "double": {"lookback": (15, 80, 1), "tol_pct": (0.03, 0.5, 0.01)},
         "rsi": {"v": (10, 90, 1), "period": (3, 30, 1)}, "bb": {"k": (1.0, 3.5, 0.1), "period": (10, 40, 1)},
         "trend": {"lookback": (3, 40, 1), "min_pct": (0.0, 0.5, 0.01)},
         "breakout": {"lookback": (5, 60, 1)}, "level": {"lookback": (10, 80, 1), "tol_pct": (0.005, 0.1, 0.005)},
         "ema_cross": {"within": (1, 5, 1), "fast": (3, 20, 1), "slow": (15, 60, 1)}, "price_vs_ema": {"period": (10, 200, 1)},
         "body": {"v": (0.05, 0.95, 0.05), "i": (-3, -1, 1)}, "wick": {"v": (0.05, 0.95, 0.05), "i": (-3, -1, 1)}}
CHOICES = {"stoch": {"op": ["<", ">"], "line": ["k", "d"]}, "rsi": {"op": ["<", ">"]}, "body": {"op": ["<", ">"]},
           "wick": {"op": ["<", ">"], "side": ["upper", "lower"]}, "bb": {"side": ["upper", "lower"]},
           "breakout": {"side": ["high", "low"]}, "level": {"side": ["support", "resistance"]},
           "double": {"side": ["top", "bottom"]}, "stoch_double": {"side": ["top", "bottom"]}, "price_vs_ema": {"side": ["above", "below"]}}
COLORS = ["green", "red", "doji", "any"]


def _add_opts(call: bool) -> list:
    up, hi = ("up", "upper") if call else ("down", "lower")
    return [{"t": "body", "i": -1, "op": ">", "v": 0.4}, {"t": "rsi", "period": 14, "op": "<" if call else ">", "v": 50},
            {"t": "trend", "dir": up, "lookback": 10, "min_pct": 0.05}, {"t": "bb", "side": "upper", "period": 20, "k": 2.0},
            {"t": "wick", "i": -1, "side": "lower" if call else "upper", "op": ">", "v": 0.3},
            {"t": "ema_cross", "dir": up, "fast": 9, "slow": 21, "within": 2}, {"t": "price_vs_ema", "side": "above" if call else "below", "period": 50},
            {"t": "stoch_cross", "dir": up, "zone": 50, "within": 2, "period": 14, "smooth": 3, "d": 3},
            {"t": "vortex", "dir": up, "period": 14, "within": 2}, {"t": "vortex_align", "dir": up, "fast_period": 2, "slow_period": 14, "within": 2},
            {"t": "breakout", "side": "high" if call else "low", "lookback": 20}, {"t": "level", "side": "support" if call else "resistance", "lookback": 30, "tol_pct": 0.02},
            {"t": "stoch", "line": "k", "op": "<" if call else ">", "v": 50, "period": 14, "smooth": 3, "d": 3}, {"t": "colors", "seq": ["green" if call else "red"]}]


def _step(lo, hi, st, cur, rnd, scale=None):
    span = (hi - lo) * (scale * rnd.uniform(0.3, 1.0) if scale else rnd.choice([0.05, 0.1, 0.25]))
    v = min(hi, max(lo, float(cur) + rnd.uniform(-span, span)))
    v = round(round(v / st) * st, 4)
    return int(v) if isinstance(st, int) else v


def _tweak(k: dict, rnd: random.Random, scale) -> str:
    """Change one setting of a condition: a number within its range, a choice, or one candle of a colour sequence."""
    t = k.get("t")
    if t == "colors":
        seq = list(k.get("seq") or [])
        x = rnd.random()
        if seq and x < 0.6:
            j = rnd.randrange(len(seq))
            seq[j] = rnd.choice([c for c in COLORS if c != seq[j]])
        elif x < 0.8 and len(seq) < 6:
            seq.insert(0, rnd.choice(COLORS))
        elif len(seq) > 1:
            seq.pop(0)
        k["seq"] = seq
        return "свечи=" + "/".join(seq)
    sp, ch = SPACE.get(t) or {}, CHOICES.get(t) or {}
    keys = list(sp) + list(ch)
    if not keys:
        return ""
    p = rnd.choice(keys)
    if p in ch:
        k[p] = rnd.choice([v for v in ch[p] if v != k.get(p)] or ch[p])
    else:
        lo, hi, st = sp[p]
        k[p] = _step(lo, hi, st, k.get(p, (lo + hi) / 2), rnd, scale)
        if t == "ema_cross" and int(k.get("fast", 9)) >= int(k.get("slow", 21)):
            k["fast"], k["slow"] = min(int(k.get("slow", 21)) - 1, 20), max(int(k.get("fast", 9)) + 1, 15)
        if t == "vortex_align" and int(k.get("fast_period", 2)) >= int(k.get("slow_period", 14)):
            k["slow_period"] = int(k["fast_period"]) + 6
    return f"{t}.{p}={k[p]}"


def mutate(rules: dict, rnd: random.Random, hours_bad: list, scale: float = None) -> tuple:
    r = copy.deepcopy(rules)
    conds = r.setdefault("conditions", [])
    what = []
    for _ in range(rnd.choice([1, 1, 2, 3])):
        x = rnd.random()
        if x < 0.55 and conds:
            w = _tweak(rnd.choice(conds), rnd, scale)
            if w:
                what.append(w)
        elif 0.67 <= x < 0.75 and len(conds) < 8:
            have = {k.get("t") for k in conds}
            opts = [k for k in _add_opts(r.get("direction") == "call") if k["t"] not in have]
            if opts:
                k = rnd.choice(opts)
                conds.append(k)
                what.append(f"+ фильтр {k['t']}")
        elif x < 0.67 and len(conds) > 1:
            k = rnd.choice(conds)
            on = [c for c in conds if not c.get("off")]
            if k.get("off") or len(on) > 1:
                k["off"] = not k.get("off")
                what.append(f"{k['t']} {'выкл' if k['off'] else 'вкл'}")
        elif x < 0.85:
            y = rnd.random()
            if y < 0.3:
                r["expiry_mode"] = "stoch_halfwave" if r.get("expiry_mode") != "stoch_halfwave" else "fixed"
                what.append(f"экспирация={r['expiry_mode']}")
            elif r.get("expiry_mode") == "stoch_halfwave" and y < 0.65:
                r["expiry_mult"] = _step(0.3, 2.0, 0.05, r.get("expiry_mult", 1), rnd, scale)
                what.append(f"множитель экспирации={r['expiry_mult']}")
            elif r.get("expiry_mode") == "stoch_halfwave":
                st = list(r.get("stoch") or [14, 3, 3])[:3]
                j = rnd.randrange(3)
                lo, hi, s_ = list(STK.values())[j]
                st[j] = _step(lo, hi, s_, st[j], rnd, scale)
                r["stoch"] = st
                what.append(f"стохастик экспирации={'/'.join(map(str, st))}")
            else:
                r["expiry_candles"] = _step(1, 6, 1, r.get("expiry_candles", 1), rnd, scale or 0.3) if rnd.random() < 0.7 else rnd.randint(1, 6)
                what.append(f"экспирация={r['expiry_candles']} св.")
        else:
            sk = set(r.get("skip_hours_utc") or [])
            h = rnd.choice(hours_bad if hours_bad and rnd.random() < 0.7 else list(range(24)))
            sk ^= {h}
            if len(sk) < 24:
                r["skip_hours_utc"] = sorted(sk)
                what.append(f"{'не торговать' if h in sk else 'торговать'} в {h:02d}ч UTC")
    return r, what


SCALE_MIN, SCALE_MAX = 0.01, 0.5


def optimize_chunk(raw: list, state: dict, iters: int) -> dict:
    """Hill-climbing on train profit; state carries best rules / rng / step between chunks.
    Auto step (state["step_pct"] == 0) follows the 1/5 success rule: widen after a win, narrow after a run of misses."""
    series = build(raw, state["best"])
    rnd = random.Random(state["seed"] + state["iter"])
    auto = not state.get("step_pct")
    if not auto:
        state["scale"] = float(state["step_pct"]) / 100
    state.setdefault("scale", 0.25)
    state.setdefault("miss", 0)
    state["log"] = []
    if state.get("hours_bad") is None:
        ts = trades(series, state["best"])
        hrs = {}
        for t in ts:
            if t["time"] is not None:
                h = int(t["time"]) // 3600 % 24
                hrs.setdefault(h, []).append(t["win"])
        state["hours_bad"] = [h for h, v in hrs.items() if len(v) >= 2 and sum(v) / len(v) < 0.5]
    t_chunk = time.time()
    for n in range(iters):
        cand, what = mutate(state["best"], rnd, state["hours_bad"], state["scale"])
        sc = score(trades(series, cand))
        state["iter"] += 1
        ok = sc["fit"] > state["best_score"]["fit"]
        if ok:
            state["best"], state["best_score"], state["last_gain"] = cand, sc, state["iter"]
            state["miss"] = 0
            if auto:
                state["scale"] = min(SCALE_MAX, state["scale"] * 1.5)
        else:
            state["miss"] += 1
            if auto and state["miss"] % 20 == 0:
                state["scale"] = max(SCALE_MIN, state["scale"] * 0.7)
                if state["scale"] == SCALE_MIN and state["miss"] % 200 == 0:
                    state["scale"] = 0.25
        if ok or n == iters - 1:
            state["log"].append({"i": state["iter"], "fit": round(sc["fit"], 2), "profit": sc["profit"], "n": sc["n"], "wr": sc["wr"],
                                 "best": round(state["best_score"]["fit"], 2), "ok": ok, "what": ", ".join(what)[:120],
                                 "step": round(state["scale"] * 100, 1)})
    state["ms"] = (time.time() - t_chunk) * 1000 / max(1, iters)
    return state


def baseline(raw: list, rules: dict) -> dict:
    return score(trades(build(raw, rules), rules))
