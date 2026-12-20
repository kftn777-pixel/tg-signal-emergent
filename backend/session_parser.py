import re
from signal_parser import expiry_from_text

DIR = {"покуп": "call", "куп": "call", "продаж": "put", "прода": "put"}
T = r"(\d{1,2})[ :.](\d{2})"

PAIR = re.compile(r"^\s*([A-Z]{3})\s*/\s*([A-Z]{3})\s*(OTC|ОТС)?\s*$", re.I)
OPEN = re.compile(r"(?:^|\b)(?:в?\s*" + T + r"\s*)?,?\s*открыл[аи]?\s+(перекрыти[еяй]\s+)?(покупк[уаи]|продаж[уаи])", re.I)
OPEN_OV = re.compile(r"^\s*в?\s*" + T + r"\s*,?\s*(перекрыти[еяй])\s+(покупк[уаи]|продаж[уаи])", re.I)
SUBJ = r"(?:(?:сделка|свеча|позиция|она)\s+)?"
GOOD = r"(?:зайд[её]т|заходит|войд[её]т|входит)"
DIRW = r"(купим|куплю|покупать|покупк[уаи]|продадим|продам|продавать|продаж[уаи]|вверх|вниз|выше|ниже|call|put)"
PREP = r"(?:\b(?:в|на)\b\s*)?"
TIMEG = r"(?:(\d{1,2})[ :.](\d{2}))?"
SEP = r"[\s,.;:—–-]*(?:то\s+)?"
ENTRYW = r"(?:вход(?:им|ить)?\s+(?:в\s+|на\s+)?)?"
IF = r"(?:если|в\s+случае,?\s+если|в\s+случае,?\s+когда)\s+"
OVW = r"(?:перекрыти[еяй]|перекрываем|догон)"
WIN = re.compile(r"(?:" + IF + SUBJ + GOOD + r"|в\s+случае\s+(?:захода|плюса|выигрыша|успеха))" + SEP + PREP + TIMEG
                 + r"\s*(?:ещ[её]\s+раз\s+)?(?:будем\s+)?" + ENTRYW + DIRW + r"(?:\s+ещ[её]\s+раз)?", re.I)
# «если не зайдёт, в 10:48 перекрытие покупка» and «если не зайдёт, перекрытие в 10:48 покупка»
LOSS = re.compile(r"(?:" + IF + SUBJ + r"не\s+" + GOOD + r"|в\s+случае\s+(?:минуса|проигрыша|неудачи|не\s*захода))" + SEP
                  + r"(?P<ov1>" + OVW + r"\s+)?" + PREP + TIMEG + r"\s*(?:ещ[её]\s+раз\s+)?" + ENTRYW + r"(?P<ov2>" + OVW + r"\s+)?" + DIRW, re.I)
LOSS_STOP = re.compile(r"(?:" + IF + SUBJ + r"не\s+" + GOOD + r"|в\s+случае\s+(?:минуса|проигрыша|неудачи|не\s*захода))[^.]*?(зафиксир|фиксир|понаблюда|стоп)", re.I)
END = re.compile(r"(закончим|заканчиваем|на сегодня вс[её]|конец сессии|сессия окончена|сессию заверш)", re.I)
REP_FIRST = re.compile(r"(с\s*первого\s*раза|сразу\s*зашл|без\s*перекрыти)", re.I)
REP_OV = re.compile(r"(со?\s*(?:перв\w*\s*|втор\w*\s*|трет\w*\s*)?перекрыти|перекрытие\s*зашло|с\s*догона)", re.I)
REP_LOSS = re.compile(r"(минус|не\s*зашл|зафиксир\w*\s+убыт|убыток|❌|\bloss\b|стоп\s*лосс)", re.I)
REP_WIN = re.compile(r"^\s*(?:\+|плюс|профит|✅|win\b|зашла|сделка\s+зашла|есть\s+плюс|в\s+плюс)", re.I)
STOP = re.compile(r"(зафиксир\w*\s+убыт|закончим|стоп\b|меняем\s+(валютную\s+)?пару|меняю\s+пару)", re.I)


def _dir(word: str) -> str:
    w = word.lower()
    return "call" if w.startswith(("куп", "покуп", "вверх", "выше", "call")) else "put"


def parse_session(text: str):
    """Deterministic parser for session-style channels (pair first, then 1-min directions + перекрытия)."""
    t = " ".join(text.split())
    m = PAIR.match(t)
    if m:
        return {"type": "pair", "asset": (m.group(1) + m.group(2)).upper(), "otc": bool(m.group(3))}
    out = {}
    o = OPEN.search(t) or OPEN_OV.search(t)
    if not o:
        t_open = re.sub(r"если[^.]*", "", t, flags=re.I)
        m_now = re.search(r"вход(?:им|\s+сейчас)?\s+(?:в\s+)?" + DIRW + r"\b|сейчас\s+" + DIRW, t_open, re.I)
        if m_now:
            out.update(type="open", direction=_dir(m_now.group(1)), time=None)
    if o:
        exp = expiry_from_text(t[o.end():])
        out.update(type="open", direction=_dir(o.group(4)), overlap=bool(o.group(3)),
                   time=f"{int(o.group(1)):02d}:{o.group(2)}" if o.group(1) else None,
                   expiry=exp if exp and 5 <= exp <= 3600 else None)
    w = WIN.search(t)
    if w:
        out["plan_win"] = {"time": f"{int(w.group(1)):02d}:{w.group(2)}" if w.group(1) else None, "direction": _dir(w.group(3))}
        if not o and "ещ" in t[w.start():w.end()].lower():
            out.update(type="open", direction=out["plan_win"]["direction"], overlap=False, time=None, implied=True)
    lo = LOSS.search(t)
    if lo:
        out["plan_loss"] = {"time": f"{int(lo.group(2)):02d}:{lo.group(3)}" if lo.group(2) else None,
                            "direction": _dir(lo.group(5)), "overlap": bool(lo.group("ov1") or lo.group("ov2"))}
    elif LOSS_STOP.search(t):
        out["plan_loss"] = {"stop": True}
    if out:
        out.setdefault("type", "plan")
        return out
    if STOP.search(t) and len(t) < 160:
        return {"type": "stop", "end": bool(END.search(t))}
    return None


def parse_report(text: str):
    """Trader's own result report: «С первого раза», «С перекрытия», «Минус»..."""
    t = " ".join(text.split())
    if len(t) > 120 or re.search(r"если|перекрыва|перекро", t, re.I) or OPEN.search(t) or OPEN_OV.search(t):
        return None
    if REP_FIRST.search(t):
        return {"result": "win", "stage": 0}
    if REP_OV.search(t):
        return {"result": "win", "stage": 2 if re.search(r"втор", t, re.I) else 3 if re.search(r"трет", t, re.I) else 1}
    if REP_LOSS.search(t):
        return {"result": "loss", "stage": None}
    if REP_WIN.search(t):
        return {"result": "win", "stage": None}
    return None
