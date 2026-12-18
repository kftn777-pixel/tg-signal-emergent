"""Read labelled GOODTRADE tables before session or partial-message parsing."""
import re

SEP = r"[\s|:：\-–—*]*"
OTC = r"[OО][TТ][CС]"
LABEL = r"(?:валютная\s+)?пара"
DIR = r"направление"
EXP = r"экспирация"
TIME = r"время(?:\s+входа)?"
WORDS = {"вверх": "call", "покупка": "call", "купить": "call", "call": "call",
         "buy": "call", "up": "call", "вниз": "put", "продажа": "put",
         "продать": "put", "put": "put", "sell": "put", "down": "put"}
ARROWS = {a: "call" for a in "↑⬆🔼📈"} | {a: "put" for a in "↓⬇🔽📉"}


def parse_table(title, text, sig, expiry_from_text):
    excerpt = sig.get("image_excerpt") or ""
    if excerpt and excerpt not in text and re.search(r"валютная\s+пара", excerpt, re.I):
        text = f"{text}\n{excerpt}"
    if not re.search(r"good[\s_-]*trade", f"{title}\n{text}", re.I):
        return None
    t = " ".join(text.replace("️", "").split())
    if not re.search(r"валютная\s+пара|торговый\s+сигнал(?=.*направление)", t, re.I):
        return None
    if sig.get("image_status") == "error":
        raise ValueError("изображение не прочитано")
    if sig.get("image_ambiguous") or re.search(r"итог|результат|отч[её]т|отмена|заверш[её]н|\b(?:win|loss|плюс|минус)\b", t, re.I):
        raise ValueError("отчёт или неоднозначная карточка")

    def fields(label, value):
        labels = re.findall(r"\b" + label + r"\b", t, re.I)
        matches = re.findall(r"\b" + label + r"\b" + SEP + value, t, re.I)
        if not matches or len(matches) != len(labels):
            raise ValueError("не удалось прочитать поле " + names[label])
        return matches

    names = {LABEL: "пары", DIR: "направления", TIME: "времени", EXP: "экспирации"}
    pairs = {(a.upper() + b.upper(), bool(o)) for a, b, o in
             fields(LABEL, r"([a-z]{3})\s*/?\s*([a-z]{3})(?:\s*(" + OTC + r"))?(?![а-яa-z0-9])")}
    directions = set()
    for chunk in fields(DIR, r"([^|;,]{1,48})"):
        chunk = re.split(r"\b(?:экспирация|время|перекрытие|пара)\b", chunk, flags=re.I)[0].lower()
        found = {WORDS[w] for w in re.findall(r"\w+", chunk) if w in WORDS}
        found.update(ARROWS[a] for a in chunk if a in ARROWS)
        if not found or re.search(r"\bне\b", chunk):
            raise ValueError("направление неясно")
        directions.update(found)
    times = {f"{int(h):02d}:{m}" for h, m in fields(TIME, r"([01]?\d|2[0-3])[:：]([0-5]\d)(?![\d:])")}
    expiries = {expiry_from_text(v.strip()) for v in fields(EXP, r"((?:[mмsсhн]\d{1,3}|\d+\s*(?:минут[а-я]*|мин|м|m|секунд[а-я]*|сек|с|s|ч|h))\b)")}
    if any(len(x) != 1 for x in (pairs, directions, times, expiries)):
        raise ValueError("поля карточки противоречат друг другу")
    asset, otc = pairs.pop()
    direction, entry, exp = directions.pop(), times.pop(), expiries.pop()
    if not exp or not 5 <= exp <= 14400:
        raise ValueError("экспирация неясна")
    pair = sig.get("image_pair")
    if ((pair and (pair.get("asset") != asset or (pair.get("otc") and not otc)))
            or sig.get("image_direction") not in (None, direction)
            or sig.get("image_expiry_seconds") not in (None, exp)
            or sig.get("image_entry_time") not in (None, entry, entry[1:] if entry.startswith("0") else entry)):
        raise ValueError("текст и изображение расходятся")
    return dict(is_signal=True, asset=asset, otc=otc, direction=direction,
                entry_time=entry, expiry_seconds=exp)
