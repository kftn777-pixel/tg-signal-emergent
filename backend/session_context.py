"""Read-only, chronological analysis. Never submit inferred plans as orders."""
import re
from datetime import datetime

IF = re.compile(r"\bесли\b|\bпри\s+(?=плюсе|минусе|убытке|прибыли)", re.I)
LOSS = re.compile(r"не\s+за[й]?д[её]т|не\s+заходит|минус|убыт|проигр|не\s+заш|❌|^\s*[-−](?:\s|$)")
WIN = re.compile(r"зайд[её]т|заходит|плюс|прибыл|выигр|зашл|✅|^\s*\+")
STOP = re.compile(r"стоп|отмен|без входа|пропуск|не входим|не заходим|не торгуем|не перекрываем|не открываем|наблюдаем")
UP = re.compile(r"\b(?:вверх|выше|покуп\w*|купим|куплю|buy|call)\b|↑|⬆")
DOWN = re.compile(r"\b(?:вниз|ниже|продаж\w*|прода[ём]\w*|продать|sell|put)\b|↓|⬇")
OV = re.compile(r"перекры|догон")
TIME = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
NEXT = re.compile(r"следующ\w*\s+(?:свеч|минут)|на след\.?\s*свеч")
CHANGE = re.compile(r"исправ|поправ|вместо|точнее|меняю направление")
MONEY = re.compile(r"\b(?:ставк[аиу]|сумм[ау]|лот|захожу на|вхожу на)\s*[:=]?\s*([$€₽]?)\s*(\d+(?:[.,]\d{1,2})?)(?![\d.,]\d|\d|\s*[:%хx×]|\s*(?:мин|сек|час))\s*(usd|eur|rub|руб|[$€₽])?", re.I)


def stake(text):
    matches = MONEY.findall(IF.split(text, 1)[0])
    if len(matches) != 1:
        return None
    before, value, after = matches[0]
    if before and after or float(value.replace(",", ".")) <= 0:
        return None
    return value.replace(",", ".") + (after or before).upper()


def analyse(messages, trades, tz):
    from session_parser import parse_session, END
    by_id = {t["id"]: t for t in trades}
    current = pending = None
    plans = []
    for i, m in enumerate(messages, 1):
        text = (m.get("text") or "").strip().lower()
        if text.startswith("[план "):
            continue
        at = datetime.fromisoformat(m["received_at"]).timestamp()
        source = str((m.get("tg_message_ids") or [i])[0])
        sp = parse_session(text) or {}
        if current and at >= current["target"]:
            current = pending = None
        if sp.get("type") == "pair" or END.search(text) or re.search(r"меня[ею]м?\s+(?:валютную\s+)?пару", text):
            if current:
                current["cancel"] = source
            current = pending = None
        clauses = IF.split(text)
        if current and STOP.search(clauses[0]):
            current["cancel"] = source
            current = pending = None
        if m["id"] in by_id:
            t = by_id[m["id"]]
            t["stake"] = stake(text)
            target = int(t["ts"]//60+1)*60
            current = dict(origin=t, target=target, branches={}, source=source) if at < target else None
            pending = None
            if current:
                plans.append(current)
        if not current:
            continue
        if len(clauses) == 1 and pending and not TIME.search(text) and not re.search(
                r"перекры|догон|вверх|вниз|покуп|продаж|стрел|следующ|ту же|обратн|↑|↓|⬆|⬇|стоп|отмен|исправ|пропуск", text):
            continue
        for clause in (clauses[1:] if len(clauses)>1 else [text]):
            clause = clause.strip()
            if len(clauses)>1:
                pending = "loss" if LOSS.search(clause) else "win" if WIN.search(clause) else None
                if not pending:
                    current["unclear"] = source
                    continue
            elif not pending:
                if not NEXT.search(text) or not (UP.search(text) or DOWN.search(text) or OV.search(text)):
                    continue
                pending = "next"
            branches = current["branches"]
            if CHANGE.search(clause):
                branches.pop(pending, None)
            rule = branches.setdefault(pending, {"ids": [], "overlap": False})
            rule["ids"].append(source)
            if STOP.search(clause):
                rule["stop"] = True
                pending = None
                continue
            hm = TIME.search(clause)
            if hm and (int(hm[1]), int(hm[2])) != tuple(map(int,datetime.fromtimestamp(current["target"],tz).strftime("%H:%M").split(":"))):
                rule["conflict"] = True
            up, down = bool(UP.search(clause)), bool(DOWN.search(clause))
            direct = "call" if up else "put" if down else None
            if "ту же" in clause or "так же" in clause:
                direct = current["origin"]["direction"]
            elif "обратн" in clause:
                direct = "call" if current["origin"]["direction"] == "put" else "put"
            if up and down or direct and rule.get("dir") not in (None,direct):
                rule["conflict"] = True
            if direct:
                rule["dir"] = direct
            rule["overlap"] |= bool(OV.search(clause))
    return [p for p in plans if p["branches"] or p.get("unclear")]


def explain(plans, trades, tz):
    notes = []
    for p in plans:
        origin = p["origin"]
        target = datetime.fromtimestamp(p["target"],tz).strftime("%H:%M")
        decision = origin.get("reported")
        if not decision and origin["expiry"] == 60 and not origin["estimated"]:
            decision = origin.get("candle")
        choices = []
        for label,rule in p["branches"].items():
            title = {"win":"плюс","loss":"минус","next":"следующая"}[label]
            action = "неясно" if rule.get("conflict") else "стоп" if rule.get("stop") else {"call":"↑","put":"↓"}.get(rule.get("dir"),"?")
            if rule["overlap"] and not rule.get("stop"):
                action += " перекрытие"
            choices.append(f"{title} → {action} (№{','.join(rule['ids'][:8])})")
        branch = p["branches"].get(decision) or p["branches"].get("next")
        if p.get("cancel"):
            conclusion = "отмена №"+p["cancel"]
        elif p.get("unclear") or not branch or branch.get("conflict"):
            conclusion = "нет однозначного условия или результата"
        else:
            actual = [t for t in trades if t["asset"] == origin["asset"] and int(t["ts"]//60)*60 == p["target"]]
            if branch.get("stop"):
                conclusion = "по плану стоп" + (", есть вход" if actual else "")
            elif not branch.get("dir") or len(actual)>1:
                conclusion = "нужна проверка"
            elif not actual:
                conclusion = "отдельная команда входа не найдена"
            else:
                t = actual[0]
                conclusion = "совпало" if t["direction"]==branch["dir"] and bool(t["stage"])==branch["overlap"] else "расхождение с входом"
        notes.append(f"{origin['asset']} · №{p['source']} → {target} · " + " / ".join(choices) + " · " + conclusion)
    return notes
