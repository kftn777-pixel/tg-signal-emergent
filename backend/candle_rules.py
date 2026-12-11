"""Candle-rule DSL: indicators + evaluation of AI-extracted pattern rules on closed candles (oldest first)."""


def _closes(c):
    return [x["close"] for x in c]


def ema(v: list, n: int) -> list:
    k, out = 2 / (n + 1), []
    for i, x in enumerate(v):
        out.append(x if i == 0 else x * k + out[-1] * (1 - k))
    return out


def rsi(v: list, n: int = 14):
    if len(v) <= n:
        return None
    g = l_ = 0.0
    for i in range(1, n + 1):
        d = v[i] - v[i - 1]
        g, l_ = g + max(d, 0), l_ + max(-d, 0)
    g, l_ = g / n, l_ / n
    for i in range(n + 1, len(v)):
        d = v[i] - v[i - 1]
        g, l_ = (g * (n - 1) + max(d, 0)) / n, (l_ * (n - 1) + max(-d, 0)) / n
    return 100.0 if l_ == 0 else 100 - 100 / (1 + g / l_)


def stoch(c: list, n: int = 14):
    if len(c) < n:
        return None
    w = c[-n:]
    hi, lo = max(x["high"] for x in w), min(x["low"] for x in w)
    return 50.0 if hi == lo else (c[-1]["close"] - lo) / (hi - lo) * 100


def _sma(v: list, n: int) -> list:
    return [sum(v[max(0, i - n + 1):i + 1]) / len(v[max(0, i - n + 1):i + 1]) for i in range(len(v))]


def stoch_kd(c: list, n: int = 14, smooth: int = 3, d: int = 3) -> tuple:
    """Slow stochastic like Pocket Option «Stochastic Oscillator 14 3 3»: raw %K over n, smoothed %K, %D."""
    raw = []
    for i in range(len(c)):
        w = c[max(0, i - n + 1):i + 1]
        hi, lo = max(x["high"] for x in w), min(x["low"] for x in w)
        raw.append(50.0 if hi == lo else (c[i]["close"] - lo) / (hi - lo) * 100)
    k = _sma(raw, smooth)
    return k, _sma(k, d)


def _peaks(v: list, lo: int, hi: int, top: bool = True) -> list:
    r = range(max(lo, 1), min(hi, len(v) - 1))
    return [i for i in r if v[i] >= v[i - 1] and v[i] > v[i + 1]] if top else [i for i in r if v[i] <= v[i - 1] and v[i] < v[i + 1]]


def vortex(c: list, n: int = 14) -> tuple:
    if len(c) <= n:
        return None, None, None, None
    plus, minus, tr = [], [], []
    for i in range(1, len(c)):
        prev = c[i - 1]
        x = c[i]
        tr.append(max(x["high"] - x["low"], abs(x["high"] - prev["close"]), abs(x["low"] - prev["close"])))
        plus.append(abs(x["high"] - prev["low"]))
        minus.append(abs(x["low"] - prev["high"]))
    vp, vm = [], []
    for i in range(n - 1, len(tr)):
        total = sum(tr[i - n + 1:i + 1])
        vp.append(sum(plus[i - n + 1:i + 1]) / total if total else 0.0)
        vm.append(sum(minus[i - n + 1:i + 1]) / total if total else 0.0)
    return vp[-1], vm[-1], vp, vm


def vortex_cross(c: list, k: dict) -> bool:
    n = int(k.get("period", 14))
    within = int(k.get("within", 1))
    vp, vm, plus, minus = vortex(c, n)
    if vp is None:
        return False
    up = k.get("dir", "up") == "up"
    start = max(1, len(plus) - within)
    for i in range(start, len(plus)):
        crossed = plus[i] > minus[i] and plus[i - 1] <= minus[i - 1] if up else plus[i] < minus[i] and plus[i - 1] >= minus[i - 1]
        if crossed:
            return True
    return False


def vortex_align(c: list, k: dict) -> bool:
    fast = vortex(c, int(k.get("fast_period", 2)))
    slow = vortex(c, int(k.get("slow_period", 14)))
    if fast[0] is None or slow[0] is None:
        return False
    up = k.get("dir", "up") == "up"
    fp, fm, plus, minus = fast
    if (fp > fm) != up or (slow[0] > slow[1]) != up:
        return False
    within = int(k.get("within", 2))
    start = max(1, len(plus) - within)
    return any((plus[i] > minus[i] and plus[i - 1] <= minus[i - 1]) if up else (plus[i] < minus[i] and plus[i - 1] >= minus[i - 1]) for i in range(start, len(plus)))


def stoch_cross(c: list, k: dict) -> bool:
    kk, dd = stoch_kd(c, int(k.get("period", 14)), int(k.get("smooth", 3)), int(k.get("d", 3)))
    up = k.get("dir", "up") == "up"
    zone = float(k.get("zone", 50))
    within = int(k.get("within", 2))
    start = max(1, len(kk) - within)
    for i in range(start, len(kk)):
        crossed = kk[i] > dd[i] and kk[i - 1] <= dd[i - 1] if up else kk[i] < dd[i] and kk[i - 1] >= dd[i - 1]
        in_zone = kk[i] <= zone if up else kk[i] >= 100 - zone
        if crossed and in_zone:
            return True
    return False


def stoch_double(c: list, k: dict) -> bool:
    """Second hump of %K in the extreme zone (top: both peaks > level, dip between, now turning away)."""
    kk, _ = stoch_kd(c, int(k.get("period", 14)), int(k.get("smooth", 3)), int(k.get("d", 3)))
    top, lv, n = k.get("side", "top") == "top", float(k.get("level", 80 if k.get("side", "top") == "top" else 20)), int(k.get("lookback", 30))
    v = kk if top else [100 - x for x in kk]
    lv = lv if top else 100 - lv
    pk = [i for i in _peaks(v, len(v) - n, len(v) - 1, True) if v[i] > lv]
    if len(pk) < 2 or pk[-1] < len(v) - 4 or not v[-1] < v[pk[-1]]:
        return False
    a, b = pk[-2], pk[-1]
    dip = min(v[a:b + 1])
    return min(v[a], v[b]) - dip >= float(k.get("min_dip", 5))


def price_double(c: list, k: dict) -> bool:
    """Double top/bottom on price: two swing extremes within tol_pct, a pullback between, the last candle turning away."""
    top, n, tol = k.get("side", "top") == "top", int(k.get("lookback", 40)), float(k.get("tol_pct", 0.15)) / 100
    v = [x["high"] for x in c] if top else [-x["low"] for x in c]
    pk = _peaks(v, len(v) - n, len(v) - 1, True)
    if len(pk) < 2 or pk[-1] < len(v) - 5:
        return False
    b = pk[-1]
    a = max((i for i in pk[:-1] if b - i >= 4), key=lambda i: v[i], default=None)
    if a is None or abs(v[a] - v[b]) > abs(v[a]) * tol:
        return False
    dip = min(v[a:b + 1])
    return min(v[a], v[b]) - dip >= abs(v[a]) * tol and v[-1] < v[b]


def halfwave(c: list, period: int = 14, smooth: int = 3, d: int = 3, hi: float = 80, lo: float = 20):
    """Average number of candles %K takes to travel from the upper zone to the lower one (and back)."""
    kk, _ = stoch_kd(c, period, smooth, d)
    runs, start, side = [], None, None
    for i, x in enumerate(kk):
        z = "hi" if x >= hi else "lo" if x <= lo else None
        if z and z != side:
            if side is not None:
                runs.append(i - start)
            start, side = i, z
    return round(sum(runs) / len(runs)) if runs else None


def expiry_for(c: list, rules: dict) -> int:
    base = max(1, int(rules.get("expiry_candles", 1)))
    if rules.get("expiry_mode") == "stoch_halfwave":
        hw = halfwave(c, *[int(x) for x in (rules.get("stoch") or [14, 3, 3])])
        hw = round(hw * float(rules.get("expiry_mult", 1))) if hw else None
        return max(1, min(12, hw)) if hw else base
    return base


def color(x: dict) -> str:
    rng = x["high"] - x["low"]
    if rng <= 0 or abs(x["close"] - x["open"]) < 0.1 * rng:
        return "doji"
    return "green" if x["close"] > x["open"] else "red"


def _cmp(a, op, b) -> bool:
    return a is not None and (a > b if op == ">" else a < b)


def _ratio(x: dict, part: str) -> float:
    rng = x["high"] - x["low"]
    if rng <= 0:
        return 0.0
    if part == "body":
        return abs(x["close"] - x["open"]) / rng
    top, bot = max(x["open"], x["close"]), min(x["open"], x["close"])
    return (x["high"] - top) / rng if part == "upper" else (bot - x["low"]) / rng


def cond_ok(c: list, k: dict) -> bool:
    t, cl = k.get("t"), _closes(c)
    if t == "colors":
        seq = k.get("seq") or []
        return len(c) >= len(seq) and all(s in ("any", color(x)) for s, x in zip(seq, c[-len(seq):]))
    if t == "rsi":
        return _cmp(rsi(cl, int(k.get("period", 14))), k.get("op", "<"), float(k.get("v", 30)))
    if t == "stoch":
        kk, dd = stoch_kd(c, int(k.get("period", 14)), int(k.get("smooth", 3)), int(k.get("d", 3)))
        return _cmp((dd if k.get("line") == "d" else kk)[-1], k.get("op", "<"), float(k.get("v", 20)))
    if t == "stoch_cross":
        return stoch_cross(c, k)
    if t == "vortex":
        return vortex_cross(c, k)
    if t == "vortex_align":
        return vortex_align(c, k)
    if t == "stoch_double":
        return stoch_double(c, k)
    if t == "double":
        return price_double(c, k)
    if t == "ema_cross":
        f, s, w = ema(cl, int(k.get("fast", 9))), ema(cl, int(k.get("slow", 21))), int(k.get("within", 1))
        up = k.get("dir", "up") == "up"
        return any((f[-i] > s[-i] and f[-i - 1] <= s[-i - 1]) if up else (f[-i] < s[-i] and f[-i - 1] >= s[-i - 1]) for i in range(1, min(w, len(cl) - 1) + 1))
    if t == "price_vs_ema":
        e = ema(cl, int(k.get("period", 50)))[-1]
        return cl[-1] > e if k.get("side", "above") == "above" else cl[-1] < e
    if t == "bb":
        n, m = int(k.get("period", 20)), float(k.get("k", 2))
        if len(cl) < n:
            return False
        w = cl[-n:]
        mu = sum(w) / n
        sd = (sum((x - mu) ** 2 for x in w) / n) ** 0.5
        return c[-1]["high"] >= mu + m * sd if k.get("side", "upper") == "upper" else c[-1]["low"] <= mu - m * sd
    if t in ("body", "wick"):
        x = c[int(k.get("i", -1))]
        return _cmp(_ratio(x, "body" if t == "body" else k.get("side", "lower")), k.get("op", ">"), float(k.get("v", 0.5)))
    if t == "breakout":
        n = int(k.get("lookback", 20))
        prev = c[-n - 1:-1]
        if len(prev) < n:
            return False
        return cl[-1] > max(x["high"] for x in prev) if k.get("side", "high") == "high" else cl[-1] < min(x["low"] for x in prev)
    if t == "level":
        n, tol = int(k.get("lookback", 30)), float(k.get("tol_pct", 0.02)) / 100
        prev = c[-n - 1:-1]
        if len(prev) < n:
            return False
        if k.get("side", "support") == "support":
            lv = min(x["low"] for x in prev)
            return abs(c[-1]["low"] - lv) <= lv * tol
        lv = max(x["high"] for x in prev)
        return abs(c[-1]["high"] - lv) <= lv * tol
    if t == "trend":
        n = int(k.get("lookback", 10))
        if len(cl) <= n:
            return False
        pct = (cl[-1] - cl[-n - 1]) / cl[-n - 1] * 100
        mn = float(k.get("min_pct", 0))
        return pct > mn if k.get("dir", "up") == "up" else pct < -mn
    return False


def match(c: list, rules: dict) -> bool:
    conds = [k for k in rules.get("conditions") or [] if not k.get("off")]
    return bool(conds) and len(c) >= 30 and all(cond_ok(c, k) for k in conds)


WINDOW = 200


def backtest(c: list, rules: dict) -> dict:
    """Hypothetical results of the rules on a candle history: entry at close of the matching candle."""
    call = rules.get("direction") == "call"
    w = l_ = 0
    i = 30
    while i < len(c) - 1:
        win = c[max(0, i - WINDOW + 1):i + 1]
        exp = expiry_for(win, rules)
        if i + exp < len(c) and match(win, rules):
            d = c[i + exp]["close"] - c[i]["close"]
            if d != 0:
                w, l_ = (w + 1, l_) if (d > 0) == call else (w, l_ + 1)
            i += exp
        i += 1
    return {"wins": w, "losses": l_, "n": w + l_, "wr": round(w / (w + l_) * 100, 1) if w + l_ else None}


def describe(k: dict) -> str:
    t = k.get("t")
    m = {
        "colors": lambda: "свечи подряд: " + " ".join({"green": "🟩", "red": "🟥", "doji": "➕", "any": "·"}.get(s, s) for s in k.get("seq", [])),
        "rsi": lambda: f"RSI({k.get('period', 14)}) {k.get('op')} {k.get('v')}",
        "stoch": lambda: f"Stoch({k.get('period', 14)},{k.get('smooth', 3)},{k.get('d', 3)}) {'%D' if k.get('line') == 'd' else '%K'} {k.get('op')} {k.get('v')}",
        "vortex": lambda: f"пересечение Vortex {'вверх' if k.get('dir', 'up') == 'up' else 'вниз'} (период {k.get('period', 14)}, за {k.get('within', 1)} св.)",
        "vortex_align": lambda: f"Vortex {k.get('fast_period', 2)} и {k.get('slow_period', 14)} согласованы {'вверх' if k.get('dir', 'up') == 'up' else 'вниз'} (быстрый разворот за {k.get('within', 2)} св.)",
        "stoch_cross": lambda: f"пересечение Stochastic 14/3/3 {'вверх' if k.get('dir', 'up') == 'up' else 'вниз'} в зоне {k.get('zone', 50)}",
        "stoch_double": lambda: f"второй горб стохастика {'выше' if k.get('side', 'top') == 'top' else 'ниже'} {k.get('level', 80 if k.get('side', 'top') == 'top' else 20)} и разворот (за {k.get('lookback', 30)} св.)",
        "double": lambda: f"двойная {'вершина' if k.get('side', 'top') == 'top' else 'впадина'} цены (±{k.get('tol_pct', 0.15)}%, за {k.get('lookback', 40)} св.)",
        "ema_cross": lambda: f"EMA{k.get('fast')} пересекла EMA{k.get('slow')} {'вверх' if k.get('dir') == 'up' else 'вниз'} (за {k.get('within', 1)} св.)",
        "price_vs_ema": lambda: f"цена {'выше' if k.get('side') == 'above' else 'ниже'} EMA{k.get('period')}",
        "bb": lambda: f"касание {'верхней' if k.get('side') == 'upper' else 'нижней'} полосы Боллинджера ({k.get('period', 20)}, {k.get('k', 2)})",
        "body": lambda: f"тело свечи {k.get('i', -1)} {k.get('op')} {k.get('v')} от размаха",
        "wick": lambda: f"{'верхняя' if k.get('side') == 'upper' else 'нижняя'} тень свечи {k.get('i', -1)} {k.get('op')} {k.get('v')} от размаха",
        "breakout": lambda: f"пробой {'максимума' if k.get('side') == 'high' else 'минимума'} за {k.get('lookback')} св.",
        "level": lambda: f"касание {'поддержки' if k.get('side') == 'support' else 'сопротивления'} за {k.get('lookback')} св. (±{k.get('tol_pct', 0.02)}%)",
        "trend": lambda: f"тренд {'вверх' if k.get('dir') == 'up' else 'вниз'} за {k.get('lookback')} св.",
    }.get(t)
    return m() if m else str(k)
