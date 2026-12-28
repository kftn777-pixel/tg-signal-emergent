import re
from signal_parser import expiry_from_text

DIR = {"покуп": "call", "куп": "call", "продаж": "put", "прода": "put"}
T = r"(\d{1,2})[ :.](\d{2})"

PAIR = re.compile(r"^\s*([A-Z]{3})\s*/\s*([A-Z]{3})\s*(OTC|ОТС)?\s*$", re.I)
OPEN = re.compile(r"(?:^|\b)(?:в?\s*" + T + r"\s*)?,?\s*открыл[аи]?\s+(перекрыти[еяй]\s+)?(покупк[уаи]|продаж[уаи])", re.I)
OPEN_BUY = re.compile(r"^\s*(?:в\s*)?" + T + r"\s*,?\s*(купил|продал)[аи]?\b", re.I)
OPEN_OV = re.compile(r"^\s*в?\s*" + T + r"\s*,?\s*(перекрыти[еяй])\s+(покупк[уаи]|продаж[уаи])", re.I)
# subject before «зайдёт»: «сделка», «кто-то», typos like «телка» — any single word except «не»
SUBJ = r"(?:(?!не\b)[а-яёa-z]+(?:-[а-яё]+)?\s+)?"
GOOD = r"(?:зайд[её]т|заходит|войд[её]т|входит)"
DIRW = r"(купим|куплю|покупать|покупк[уаи]|продадим|продам|продавать|продаж[уаи]|вверх|вниз|выше|ниже|call|put)"
# time written after the direction: «продадим ещё раз 09:34», «купим в 09:33»
TAIL = r"(?:\s*,?\s*(?:в\s*)?(?P<th>\d{1,2})[ :.](?P<tm>\d{2}))?"
PREP = r"(?:\b(?:в|на)\b\s*)?"
TIMEG = r"(?:(\d{1,2})[ :.](\d{2}))?"
SEP = r"[\s,.;:—–-]*(?:то\s+)?"
ENTRYW = r"(?:вход(?:им|ить)?\s+(?:в\s+|на\s+)?)?"
IF = r"(?:если|в\s+случае,?\s+если|в\s+случае,?\s+когда)\s+"
OVW = r"(?:перекрыти(?:ем|е|я|й)(?:\s+и)?|перекрываем|догон)"
WIN = re.compile(r"(?:" + IF + SUBJ + GOOD + r"|в\s+случае\s+(?:захода|плюса|выигрыша|успеха))" + SEP + PREP + TIMEG
                 + r"\s*(?:(?:ещ[её]\s+раз|снова)\s+)?(?:(?:будем|буду)\s+(?:открывать\s+)?|откро(?:ем|ю)\s+)?" + ENTRYW + DIRW + r"(?:\s+ещ[её]\s+раз)?" + TAIL, re.I)
# «если зайдёт — ещё раз / повторим» without a direction word = the same direction as the current entry
WIN_SAME = re.compile(r"(?:" + IF + SUBJ + GOOD + r"|в\s+случае\s+(?:захода|плюса|выигрыша|успеха))" + SEP + PREP + TIMEG
                      + r"\s*(?:ещ[её]\s+раз|повтор\w*)" + TAIL + r"(?![^,.;]*?" + DIRW + r")", re.I)
# «если не зайдёт, в 10:48 перекрытие покупка» and «если не зайдёт, перекрытие в 10:48 покупка»
LOSS = re.compile(r"(?:" + IF + SUBJ + r"не\s+" + GOOD + r"|в\s+случае\s+(?:минуса|проигрыша|неудачи|не\s*захода))" + SEP
                  + r"(?P<ov1>" + OVW + r"\s+)?" + PREP + TIMEG + r"\s*(?:(?:ещ[её]\s+раз|снова)\s+)?(?:(?:будем|буду)\s+(?:открывать\s+)?|откро(?:ем|ю)\s+)?" + ENTRYW + r"(?P<ov2>" + OVW + r"\s+)?" + DIRW + TAIL, re.I)
# Branch announced without a direction («если не зайдёт — перекрытие»): the bot must not invent one
LOSS_NODIR = re.compile(r"(?:" + IF + SUBJ + r"не\s+" + GOOD + r"|в\s+случае\s+(?:минуса|проигрыша|неудачи|не\s*захода))" + SEP
                        + r"(?:" + PREP + TIMEG + r"\s*)?" + OVW, re.I)
WIN_COND = re.compile(r"(?:" + IF + SUBJ + GOOD + r"|в\s+случае\s+(?:захода|плюса|выигрыша|успеха))", re.I)
WIN_STOP = re.compile(r"(?:" + IF + SUBJ + GOOD + r"|в\s+случае\s+(?:захода|плюса|выигрыша|успеха))[^.]*?(зафиксир|фиксир|понаблюда|стоп|закончим|заканчиваем)", re.I)
LOSS_STOP = re.compile(r"(?:" + IF + SUBJ + r"не\s+" + GOOD + r"|в\s+случае\s+(?:минуса|проигрыша|неудачи|не\s*захода))[^.]*?(зафиксир|фиксир|понаблюда|стоп|не\s+пойд|отказат)", re.I)
END = re.compile(r"(закончим|заканчиваем|на сегодня вс[её]|конец сессии|сессия окончена|сессию заверш)", re.I)
NUMW = {"один": 1, "одну": 1, "одна": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8,
        "девять": 9, "десять": 10, "одного": 1, "двух": 2, "трёх": 3, "трех": 3, "четырёх": 4, "четырех": 4, "пяти": 5, "шести": 6,
        "семи": 7, "восьми": 8, "девяти": 9, "десяти": 10}
NUM = r"(\d{1,2}|" + "|".join(sorted(NUMW, key=len, reverse=True)) + r")"
CLAIM = re.compile(NUM + r"\s+из\s+" + NUM, re.I)
CAP_PAIR = re.compile(r"\b([A-Z]{3})\s*/\s*([A-Z]{3})\s*(OTC|ОТС)?", re.I)
CAP_DIR = re.compile(r"\b(покупк[аиу]|продаж[аиу]|купить|продать|вверх|вниз)\b", re.I)
CAP_OV = re.compile(r"(перв\w*|втор\w*|трет\w*|четв\w*)?\s*перекрыти", re.I)
CAP_TIME = re.compile(r"вход\s*(?:в\s*)?(\d{1,2})[ :.](\d{2})", re.I)
ORD = {"перв": 1, "втор": 2, "трет": 3, "четв": 4}
REP_FIRST = re.compile(r"(с\s*первого\s*раза|сразу\s*зашл|без\s*перекрыти)", re.I)
REP_OV = re.compile(r"(со?\s*(?:перв\w*\s*|втор\w*\s*|трет\w*\s*)?перекрыти|перекрытие\s*зашло|с\s*догона)", re.I)
REP_LOSS = re.compile(r"(минус|не\s*зашл|зафиксир\w*\s+убыт|убыток|❌|\bloss\b|стоп\s*лосс)", re.I)
REP_WIN = re.compile(r"^\s*(?:\+|плюс|профит|✅|win\b|зашла|сделка\s+зашла|есть\s+плюс|в\s+плюс)", re.I)
STOP = re.compile(r"(зафиксир\w*\s+убыт|закончим|стоп\b|меняем\s+(валютную\s+)?пару|меняю\s+пару)", re.I)
# Session start: «В этом 09:30 мск проведем торговую сессию», «В 16:00 МСК продолжим работу», «Торговая сессия в 17:00»
HM = r"(\d{1,2})[:.](\d{2})"
ANNOUNCE = re.compile(r"(?:^|[^\d:.])" + HM + r"(?![:.]\d)\s*(?:\(?\s*(?:по\s+)?(?:мск|msk)\s*\)?)?[^.!?\n]{0,30}?\b(?:провед[её]м|проводим|продолжим|продолжаем"
                      r"|начн[её]м|начинаем|стартуем|старт)\b[^.!?\n]{0,30}?(?:сесси|работ|торгов)"
                      r"|(?:сесси\w*|торговл\w*)\s+(?:начн[её]тся\s+|начинается\s+|стартует\s+|будет\s+|продолжится\s+)?(?:в|с)\s+" + HM, re.I)
# First-entry warning: «в 17:04 откроем покупку», «будем заходить на продажу», «первую сделку откроем на покупку», «начнём с продажи»
FUT = (r"(?:откро\w*|открываем|буд(?:ем|у)\s+(?:заходить|входить|открывать|брать|работать)|зайд[её]м|войд[её]м|начн[её]м|начинаем"
       r"|стартуем|перв\w+\s+(?:сделк\w*|вход\w*)|готовимся|планиру\w*{now})")
FDIR = r"(покупк\w*|продаж\w*|покупать|продавать|купим|продадим|вверх|вниз|call|put|buy|sell)\b"


def _warn_rx(now: str):
    f = FUT.format(now=now)
    return re.compile(f + r"[^.!?\n]{0,40}?" + FDIR + r"|" + FDIR + r"[^.!?\n]{0,25}?" + f + r"|буд(?:ем|у)\s+(покупать|продавать)\b", re.I)


WARN = _warn_rx("")
WARN_TIMED = _warn_rx("|заходим|входим")  # «входим в покупку» alone is an entry now; with a time it is a warning
WARN_SHORT = re.compile(r"^\s*(?:в\s*)?(\d{1,2})[ :.](\d{2})\s*[,—–-]?\s*(?:на\s+)?(покупк[ауи]|продаж[ауи]|вверх|вниз|купим|продадим)\s*[.!]?\s*$", re.I)
WARN_TIME = re.compile(r"(?:^|[^\d:.])(?:в\s*)?(\d{1,2})[ :.](\d{2})(?![:.]?\d)")
PAST = re.compile(r"открыл|открыли|купил|продал|зашл|зашёл|зашел|зафиксир|фиксир", re.I)


def _dir(word: str) -> str:
    w = word.lower()
    return "call" if w.startswith(("куп", "покуп", "вверх", "выше", "call")) else "put"


def announce_time(text: str) -> str | None:
    """Start time of a trading session the trader announces in advance («В этом 09:30 мск проведем торговую сессию»)."""
    t = " ".join((text or "").split())
    if re.search(r"если|открыл", t, re.I):
        return None
    m = ANNOUNCE.search(t)
    if not m:
        return None
    hh, mm = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
    return f"{int(hh):02d}:{mm}" if int(hh) < 24 and int(mm) < 60 else None


def first_warning(text: str) -> dict | None:
    """The trader warns in advance how the session's first entry goes: direction, maybe its time and pair (no «если», no past tense)."""
    t = " ".join((text or "").split())
    if re.search(r"\bесли\b|в\s+случае", t, re.I) or PAST.search(t) or len(t) > 220:
        return None
    m = WARN_SHORT.match(t)
    if m:
        out = {"type": "first_plan", "direction": _dir(m.group(3)), "time": f"{int(m.group(1)):02d}:{m.group(2)}"}
    else:
        tm = WARN_TIME.search(t)
        tm = tm if tm and int(tm.group(1)) < 24 and int(tm.group(2)) < 60 else None
        w = (WARN_TIMED if tm else WARN).search(t)
        if not w:
            return None
        word = (w.group(1) or w.group(2) or w.group(3)).lower()
        d = "call" if word in ("buy", "call") or word.startswith(("покуп", "куп", "вверх")) else "put"
        out = {"type": "first_plan", "direction": d, "time": f"{int(tm.group(1)):02d}:{tm.group(2)}" if tm else None}
    p = CAP_PAIR.search(t)
    if p:
        out.update(asset=(p.group(1) + p.group(2)).upper(), otc=bool(p.group(3)))
    return out


def parse_session(text: str):
    """Deterministic parser for session-style channels (pair first, then 1-min directions + перекрытия)."""
    t = " ".join(text.split())
    m = PAIR.match(t)
    if m:
        return {"type": "pair", "asset": (m.group(1) + m.group(2)).upper(), "otc": bool(m.group(3))}
    at = announce_time(t)
    if at:
        return {"type": "announce", "time": at}
    fw = first_warning(t)
    if fw:
        return fw
    out = {}
    o = OPEN.search(t) or OPEN_OV.search(t)
    if not o and OPEN_BUY.search(t):
        b = OPEN_BUY.search(t)
        out.update(type="open", direction="call" if b.group(3).lower().startswith("куп") else "put", overlap=False,
                   time=f"{int(b.group(1)):02d}:{b.group(2)}", expiry=None)
    if not o and not out:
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
        out["plan_win"] = {"time": _hm(w.group(1), w.group(2)) or _hm(w.group("th"), w.group("tm")), "direction": _dir(w.group(3))}
    elif out.get("direction") and WIN_SAME.search(t):
        ws = WIN_SAME.search(t)
        out["plan_win"] = {"time": _hm(ws.group(1), ws.group(2)) or _hm(ws.group("th"), ws.group("tm")), "direction": out["direction"], "same": True}
        w = ws
    if w and not o and not out.get("type") and "ещ" in t[w.start():w.end()].lower():
        out.update(type="open", direction=out["plan_win"]["direction"], overlap=False, time=None, implied=True)
    lo = LOSS.search(t)
    if lo:
        out["plan_loss"] = {"time": _hm(lo.group(2), lo.group(3)) or _hm(lo.group("th"), lo.group("tm")),
                            "direction": _dir(lo.group(5)), "overlap": bool(lo.group("ov1") or lo.group("ov2"))}
    elif LOSS_STOP.search(t):
        out["plan_loss"] = {"stop": True}
    if out:
        gap = {}
        if not w and WIN_COND.search(t) and not WIN_STOP.search(t):
            gap["win"] = "в тексте нет направления"
        if not lo and "plan_loss" not in out and LOSS_NODIR.search(t):
            gap["loss"] = "перекрытие без направления"
        if gap:
            out["branch_gap"] = gap
        out.setdefault("type", "plan")
        return out
    if STOP.search(t) and len(t) < 160:
        return {"type": "stop", "end": bool(END.search(t)), **({"claim": trader_claim(t)} if trader_claim(t) else {})}
    if END.search(t) and not re.search(r"если|открыл", t, re.I):
        # «Закончим на этом, за сессию забрали пять из пяти…» — long closing message is still the end of the session
        return {"type": "stop", "end": True, **({"claim": trader_claim(t)} if trader_claim(t) else {})}
    return None


def _hm(h, m):
    return f"{int(h):02d}:{m}" if h else None


def trader_claim(text: str):
    """«забрали пять из пяти» → {"won": 5, "total": 5}."""
    m = CLAIM.search(text or "")
    if not m:
        return None
    val = lambda x: int(x) if x.isdigit() else NUMW.get(x.lower())  # noqa: E731
    won, total = val(m.group(1)), val(m.group(2))
    return {"won": won, "total": total} if won is not None and total and won <= total else None


def parse_shot_caption(text: str) -> dict:
    """Caption of the trader's deal screenshot: «Третье перекрытие / CAD/JPY OTC продажа M1», «С первого раза … вход 09:36»."""
    t = " ".join((text or "").split())
    out = {}
    m = CAP_PAIR.search(t)
    if m:
        out.update(asset=(m.group(1) + m.group(2)).upper(), otc=bool(m.group(3)))
    d = CAP_DIR.search(t)
    if d:
        out["direction"] = "call" if d.group(1).lower().startswith(("покуп", "куп", "вверх")) else "put"
    o = CAP_OV.search(t)
    if o:
        word = (o.group(1) or "").lower()
        out["overlap"] = next((v for k, v in ORD.items() if word.startswith(k)), 1)
    elif REP_FIRST.search(t):
        out["overlap"] = 0
    tm = CAP_TIME.search(t)
    if tm:
        out["time"] = f"{int(tm.group(1)):02d}:{tm.group(2)}"
    return out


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
