"""Validate candle conditions used by the own-signals scanner."""
import math
from fastapi import HTTPException

TYPES = {"colors", "rsi", "stoch", "stoch_cross", "stoch_double", "vortex", "vortex_align", "double", "ema_cross", "price_vs_ema", "bb", "body", "wick", "breakout", "level", "trend"}


def validate_conditions(conds):
    def invalid(message):
        raise HTTPException(422, f"Не удалось составить исполнимые правила: {message}")
    if not isinstance(conds, list) or not 1 <= len(conds) <= 6:
        invalid("нужны 1–6 поддерживаемых условий")
    for c in conds:
        if not isinstance(c, dict) or c.get("t") not in TYPES:
            invalid("неподдерживаемое условие стратегии")
        t = c["t"]
        for key in ("period", "smooth", "d", "fast", "slow", "fast_period", "slow_period", "within", "lookback"):
            if key in c and (not isinstance(c[key], int) or isinstance(c[key], bool) or not 1 <= c[key] <= 200):
                invalid(f"{key}: целое число от 1 до 200")
        for key in ("v", "tol_pct", "min_pct", "min_dip", "level", "k"):
            if key in c and (not isinstance(c[key], (float, int)) or not math.isfinite(c[key])):
                invalid(f"{key}: нужно конечное число")
        if "op" in c and c["op"] not in ("<", ">"):
            invalid("поддерживаются только сравнения > и <")
        if "i" in c and (not isinstance(c["i"], int) or not -20 <= c["i"] <= -1):
            invalid("номер закрытой свечи от -20 до -1")
        if t == "colors" and (not isinstance(c.get("seq"), list) or not 1 <= len(c["seq"]) <= 20 or any(x not in ("red", "green", "doji", "any") for x in c["seq"])):
            invalid("неверная последовательность свечей")
        sides = {"wick": ("upper", "lower"), "double": ("top", "bottom"), "stoch_double": ("top", "bottom"),
                 "price_vs_ema": ("above", "below"), "bb": ("upper", "lower"), "breakout": ("high", "low"), "level": ("support", "resistance")}
        if t in sides and "side" in c and c["side"] not in sides[t]:
            invalid("неверная сторона условия")
        if "dir" in c and c["dir"] not in ("up", "down"):
            invalid("направление условия должно быть up/down")
        if t in ("vortex", "vortex_align", "stoch_cross") and "dir" not in c:
            invalid("для индикаторного пересечения укажите направление")
        if t in ("body", "wick") and not 0 <= c.get("v", 0.5) <= 1:
            invalid("доля тела/тени должна быть от 0 до 1")
        if t == "stoch_cross" and not 0 <= c.get("zone", 50) <= 100:
            invalid("зона пересечения Stochastic должна быть от 0 до 100")
    return conds