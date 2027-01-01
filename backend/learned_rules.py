"""Обучение пониманию по пометкам пользователя (✅/❌ на карточках «Что я понял»).

Детерминированно и проверяемо: каждая пометка — голос за интерпретацию одного поля (тип, ветка «зайдёт», ветка «не зайдёт»,
направление, время) для формулировки. Формулировки группируются ПО СМЫСЛУ: ключевые маркеры (условие, ветка, направление,
перекрытие, «ещё раз», стоп…) должны совпасть точно, остальные слова (после нормализации и стемминга) — по сходству Жаккара
не ниже порога (learned_similarity). В группе побеждает версия большинства; при равенстве — более свежая пометка, правило «спорное».
Правила меняют только то, как понят текст; ставки, счета, лимиты и вкл/выкл торговли они не трогают.
"""
import hashlib
import logging
import re
import time

import db as dbmod

log = logging.getLogger("learned_rules")

FIELDS = ("kind", "pair", "direction", "time", "win", "loss")
APPLY_FIELDS = ("kind", "direction", "time", "win", "loss")  # pair corrections are recorded, never auto-applied
KIND_APPLY = ("not_signal", "stop", "end")
DEFAULT_SIMILARITY = 0.5
MIN_VOTES = 1  # hidden: no confirmation threshold — the first mark already makes a rule, the majority decides later

T_RX = re.compile(r"\b\d{1,2}[ :.]\d{2}\b")
PAIR_RX = re.compile(r"\b[a-z]{3}\s*/\s*[a-z]{3}\b(?:\s*(?:otc|отс))?", re.I)
COND = r"(?:если|в\s+случае,?\s+(?:если|когда))\s+(?:(?!не\b)[а-яa-z-]+\s+)?"
GOOD = r"(?:зайд\w*|заход\w*|войд\w*|вход(?:ит|ят)\b)"
# order matters: a matched marker is cut out of the text before the next one is looked for
MARKERS = [
    ("COND_LOSS", COND + r"не\s+" + GOOD + r"|в\s+случае\s+(?:минуса|проигрыша|неудачи|не\s*захода)|(?:^|[,;.—–-]\s*)не\s+" + GOOD),
    ("COND_WIN", COND + GOOD + r"|в\s+случае\s+(?:захода|плюса|выигрыша|успеха)"),
    ("END", r"закончим|заканчиваем|на\s+сегодня\s+вс[её]|конец\s+сессии|сессия\s+окончена"),
    ("STOP", r"зафиксир\w*|фиксир\w*|стоп\b|останавл\w*|не\s+пойд\w*|отказа\w*|понаблюда\w*"),
    ("START", r"проведем|проведём|продолжим|начинаем|начн[её]м"),
    ("FIRST", r"с\s*первого\s*раза|сразу\s+зашл\w*"),
    ("OVERLAP", r"перекры\w*|догон\w*"),
    ("OPENED", r"открыл\w*|купил\w*|продал\w*"),
    ("AGAIN", r"ещ[её]\s+раз|снова|повтор\w*"),
    ("BUY", r"\bкуп\w*|\bпокуп\w*|вверх|выше|\bcall\b"),
    ("SELL", r"\bпрода\w*|вниз|ниже|\bput\b"),
    ("DECEIVE", r"обман\w*"),
    ("MAYBE", r"может|возмож\w*|вероятн\w*|рекоменд\w*"),
    ("LOSS_WORD", r"минус|убыт\w*"),
]
MARK_RX = [(k, re.compile(v, re.I)) for k, v in MARKERS]
STOPWORDS = {"если", "сделка", "сделку", "в", "во", "на", "то", "и", "а", "мы", "я", "будем", "буду", "открывать", "раз", "у", "нас",
             "с", "по", "к", "это", "тут", "здесь", "сейчас", "м1", "m1", "мск", "otc", "отс", "так", "же", "уже", "вот", "ну", "ли",
             "за", "из", "от", "до", "при", "для", "о", "об", "что", "как", "<t>", "<pair>", "<n>"}
ENDINGS = sorted(["ами", "ями", "ого", "его", "ому", "ему", "ыми", "ими", "ешь", "ете", "ите", "ает", "яет", "ует", "ают", "яют", "уют",
                  "ться", "тся", "ая", "яя", "ое", "ее", "ые", "ие", "ой", "ей", "ий", "ый", "ом", "ем", "ам", "ям", "ах", "ях", "ую", "юю",
                  "ть", "ет", "ит", "ут", "ют", "ат", "ят", "им", "ым", "ов", "ев", "а", "я", "о", "е", "и", "ы", "у", "ю", "ь"],
                 key=len, reverse=True)


def stem(w: str) -> str:
    for e in ENDINGS:
        if w.endswith(e) and len(w) - len(e) >= 3:
            return w[: -len(e)]
    return w


def norm(text: str) -> str:
    t = (text or "").lower().replace("ё", "е")
    t = PAIR_RX.sub(" <pair> ", t)
    t = T_RX.sub(" <t> ", t)
    t = re.sub(r"\d+", " <n> ", t)
    t = re.sub(r"[^\w<>\s-]", " ", t)
    return " ".join(t.split())


def features(text: str) -> dict:
    """Clause → {"keys": sorted marker tuple, "filler": sorted stemmed rest words}. Times/pairs/numbers never matter."""
    t = (text or "").lower().replace("ё", "е")
    keys = {"PAIR"} if PAIR_RX.search(t) else set()
    t = PAIR_RX.sub(" ", t)
    t = T_RX.sub(" ", t)
    for k, rx in MARK_RX:
        if rx.search(t):
            keys.add(k)
            t = rx.sub(" ", t)
    words = [w.strip("-") for w in re.sub(r"[^\w\s-]", " ", re.sub(r"\d+", " ", t)).split()]
    filler = sorted({stem(w) for w in words if w and w not in STOPWORDS and len(w) > 1})
    return {"keys": sorted(keys), "filler": filler}


# a branch starts at «если / в случае», or at a bare «…, не зайдёт — …» without «если»
BRANCH_RX = re.compile(r"\b(?:в\s+случае,?\s+(?:если|когда)|если|в\s+случае)\b|(?:(?<=,\s)|(?<=—\s)|(?<=–\s)|(?<=;\s)|(?<=\.\s))не\s+" + GOOD, re.I)


def clauses(text: str) -> dict:
    """Split a trader message into head (before the first condition), win branch and loss branch."""
    t = " ".join((text or "").split())
    starts = []
    for m in BRANCH_RX.finditer(t):
        if starts and m.start() - starts[-1] < 12 and t[starts[-1]:m.start()].lower().startswith("в случае"):
            continue  # «в случае если» is one condition
        starts.append(m.start())
    head = t[: starts[0]] if starts else t
    out = {"head": head.strip(" ,.;—–-"), "win": None, "loss": None, "all": t}
    for i, s in enumerate(starts):
        seg = t[s: starts[i + 1] if i + 1 < len(starts) else len(t)].strip(" ,.;—–-")
        keys = features(seg)["keys"]
        if "COND_LOSS" in keys and out["loss"] is None:
            out["loss"] = seg
        elif "COND_WIN" in keys and out["win"] is None:
            out["win"] = seg
    return out


def signature(field: str, text: str) -> dict | None:
    """The clause of `text` that `field` is read from, as features + a sample. None = nothing specific to learn from."""
    c = clauses(text)
    if field in ("kind", "pair"):
        f = features(c["all"])
        sample = c["all"]
    elif field in ("win", "loss"):
        seg = c[field]
        if seg:
            f, sample = features(seg), seg
        else:
            # no such branch: learn only from extra wording in the head («здесь обманет по-любому»), never from emptiness
            f = features(c["head"])
            extra = [k for k in f["keys"] if k in ("DECEIVE", "MAYBE", "STOP", "AGAIN")]
            if not extra and not f["filler"]:
                return None
            f = {"keys": sorted({"NO_" + field.upper(), *extra}), "filler": f["filler"]}
            sample = c["head"]
    else:
        seg = c["head"] or c["all"]
        f, sample = features(seg), seg
    if not f["keys"] and not f["filler"]:
        return None
    return {**f, "sample": sample[:300]}


def similarity(a: list, b: list) -> float:
    sa, sb = set(a or []), set(b or [])
    if not sa and not sb:
        return 1.0
    return len(sa & sb) / len(sa | sb)


def same_meaning(a: dict, b: dict, thr: float) -> bool:
    return list(a["keys"]) == list(b["keys"]) and similarity(a["filler"], b["filler"]) >= thr


def rule_id(channel_id, field: str, sig: dict) -> str:
    h = hashlib.sha1(f"{channel_id}|{field}|{','.join(sig['keys'])}|{','.join(sig['filler'])}".encode()).hexdigest()
    return "LR-" + h[:6]


def group_votes(votes: list, thr: float) -> list:
    """votes: [{field, sig, value, at, fb_id, base}] (any order) → groups by field + meaning, oldest seed first."""
    groups = []
    for v in sorted(votes, key=lambda x: x["at"]):
        g = next((g for g in groups if g["field"] == v["field"] and same_meaning(g["seed"], v["sig"], thr)), None)
        if g is None:
            g = {"field": v["field"], "seed": v["sig"], "votes": []}
            groups.append(g)
        g["votes"].append(v)
    return groups


def decide(group: dict) -> dict:
    """Simple majority; a tie goes to the freshest mark and the rule is «спорное»."""
    counts, last = {}, {}
    for v in group["votes"]:
        counts[v["value"]] = counts.get(v["value"], 0) + 1
        last[v["value"]] = max(last.get(v["value"], ""), v["at"])
    top = max(counts.values())
    tied = [k for k, n in counts.items() if n == top]
    winner = max(tied, key=lambda k: last[k])
    bases = [v.get("base") for v in group["votes"] if v.get("base")]
    base = max(set(bases), key=bases.count) if bases else None
    return {"value": winner, "votes": counts, "votes_for": counts[winner], "votes_against": sum(counts.values()) - counts[winner],
            "disputed": len(tied) > 1, "base": base, "changes": winner != base}


def _db(d=None):
    return d if d is not None else dbmod.db


async def settings(uid: str, d=None) -> dict:
    s = await _db(d).settings.find_one({"_id": uid}, {"_id": 0, "learned_rules_on": 1, "understanding_tg_on": 1, "learned_similarity": 1}) or {}
    return {"learned_rules_on": s.get("learned_rules_on") is not False, "understanding_tg_on": s.get("understanding_tg_on") is not False,
            "learned_similarity": float(s.get("learned_similarity") or DEFAULT_SIMILARITY)}


async def rebuild(uid: str, channel_id, d=None) -> list:
    """Recompute every rule of the channel from its marks at once (a new mark updates its group without waiting)."""
    d = _db(d)
    cid = str(channel_id)
    thr = (await settings(uid, d))["learned_similarity"]
    votes = []
    async for fb in d.understanding_feedback.find({"user_id": uid, "channel_key": cid, "ignored": {"$ne": True}}, {"_id": 0}):
        for f, row in (fb.get("fields") or {}).items():
            if f in FIELDS and row.get("sig") and row.get("value") and not row.get("ignored"):
                votes.append({"field": f, "sig": row["sig"], "value": row["value"], "base": row.get("base"), "at": fb.get("at") or "",
                              "fb_id": fb["id"], "label": row.get("value_label") or row["value"]})
    old = {r["id"]: r async for r in d.learned_rules.find({"user_id": uid, "channel_key": cid}, {"_id": 0})}
    out = []
    for g in group_votes(votes, thr):
        dec = decide(g)
        if dec["votes_for"] < MIN_VOTES:
            continue
        rid = rule_id(cid, g["field"], g["seed"])
        latest = max(g["votes"], key=lambda v: v["at"])
        label = next((v["label"] for v in sorted(g["votes"], key=lambda v: v["at"], reverse=True) if v["value"] == dec["value"]), dec["value"])
        prev = old.get(rid) or {}
        doc = {"id": rid, "user_id": uid, "channel_key": cid, "field": g["field"], "keys": g["seed"]["keys"], "filler": g["seed"]["filler"],
               "sample": latest["sig"].get("sample") or g["seed"].get("sample"), "value": dec["value"], "value_label": label,
               "votes": dec["votes"], "votes_for": dec["votes_for"], "votes_against": dec["votes_against"], "disputed": dec["disputed"],
               "base": dec["base"], "changes": dec["changes"], "applies": g["field"] in APPLY_FIELDS and (g["field"] != "kind" or dec["value"] in KIND_APPLY),
               "members": sorted({v["fb_id"] for v in g["votes"]}), "enabled": prev.get("enabled", True),
               "fired_count": prev.get("fired_count", 0), "last_fired_at": prev.get("last_fired_at"),
               "created_at": prev.get("created_at") or dbmod.iso(), "updated_at": dbmod.iso()}
        await d.learned_rules.replace_one({"user_id": uid, "id": rid}, doc, upsert=True)
        out.append(doc)
    keep = {r["id"] for r in out}
    for rid in old:
        if rid not in keep:
            await d.learned_rules.delete_one({"user_id": uid, "id": rid})
    invalidate(uid, cid)
    return out


_cache: dict = {}
TTL = 15.0


def invalidate(uid: str = None, cid: str = None) -> None:
    for k in list(_cache):
        if uid is None or (k[1] == uid and (cid is None or k[2] == str(cid))):
            _cache.pop(k, None)


async def active(uid: str, channel_id, d=None) -> tuple:
    """(rules that apply, similarity) for parsing; cached briefly so a trader message is never slowed down. [] when the kill switch is off."""
    d = _db(d)
    key = (id(d), uid, str(channel_id))
    c = _cache.get(key)
    if c and time.monotonic() - c[0] < TTL:
        return c[1], c[2]
    st = await settings(uid, d)
    rules = []
    if st["learned_rules_on"]:
        rules = await d.learned_rules.find({"user_id": uid, "channel_key": str(channel_id), "enabled": {"$ne": False}, "applies": True},
                                           {"_id": 0}).to_list(500)
    _cache[key] = (time.monotonic(), rules, st["learned_similarity"])
    return rules, st["learned_similarity"]


def match(rules: list, field: str, text: str, thr: float) -> dict | None:
    sig = signature(field, text)
    if not sig:
        return None
    best = None
    for r in rules:
        if r["field"] != field or list(r["keys"]) != list(sig["keys"]):
            continue
        sim = similarity(r["filler"], sig["filler"])
        if sim >= thr and (best is None or sim > best[0]):
            best = (sim, r)
    return best[1] if best else None


# ── values: one key per interpretation, the same keys on cards, Telegram buttons and rules ────────────────────────────

DIR_RU = {"call": "покупка", "put": "продажа"}
ENTRY_TYPES = ("open", "first_plan")  # first_plan: the trader's advance warning of the session's first entry


def branch_key(b: dict | None, gap: bool = False) -> str:
    if not b:
        return "gap" if gap else "none"
    if b.get("stop"):
        return "stop"
    if b.get("direction") not in ("call", "put"):
        return "gap"
    if b.get("same"):
        return "same"
    return ("ov:" if b.get("overlap") else "dir:") + b["direction"]


def value_label(field: str, v: str) -> str:
    if v is None:
        return "—"
    if field in ("win", "loss"):
        pre = "зайдёт → " if field == "win" else "не зайдёт → "
        return pre + {"stop": "стоп, не входим", "none": "ветки нет", "gap": "направление не понял", "same": "ещё раз в ту же сторону",
                      "opposite": "в обратную сторону"}.get(v) if not v.startswith(("dir:", "ov:")) else \
            pre + ("перекрытие " if v.startswith("ov:") else "") + DIR_RU[v.split(":")[1]]
    if field == "direction":
        return {"call": "▲ покупка", "put": "▼ продажа", "none": "входа нет"}.get(v, v)
    if field == "time":
        return {"shift:0": "время верно", "shift:-1": "на минуту раньше", "shift:+1": "на минуту позже", "none": "без времени (сейчас)"}.get(v, v)
    if field == "kind":
        return KIND_RU.get(v, v)
    if field == "pair":
        return v.replace("_otc", " OTC") if v != "none" else "пары нет"
    return v


KIND_RU = {"start": "объявление сессии", "pair": "объявление пары", "first_entry": "план без «открыли» (первый вход серии)",
           "plan": "вход + план «зайдёт / не зайдёт»", "first_warning": "предупреждение о первом входе", "open": "вход трейдера", "shot": "скрин сделки трейдера",
           "overlap": "перекрытие", "stop": "стоп / фиксируем убыток", "end": "конец сессии", "report": "отчёт о результате",
           "signal": "сигнал", "not_signal": "не сигнал"}


def _shift(hhmm: str, n: int) -> str:
    h, m = map(int, hhmm.split(":"))
    x = (h * 60 + m + n) % 1440
    return f"{x // 60:02d}:{x % 60:02d}"


def set_value(sp: dict, field: str, v: str, text: str) -> bool:
    """Apply one learned interpretation to the session parse in place. False = not applicable to this message."""
    if field in ("win", "loss"):
        key = "plan_win" if field == "win" else "plan_loss"
        old = sp.get(key) or {}
        seg = clauses(text)[field] or ""
        tm = T_RX.search(seg)
        t = old.get("time") or (f"{int(re.split('[ :.]', tm.group(0))[0]):02d}:{re.split('[ :.]', tm.group(0))[1]}" if tm else None)
        if v == "stop":
            sp[key] = {"stop": True}
        elif v == "none":
            sp.pop(key, None)
        elif v.startswith(("dir:", "ov:")):
            sp[key] = {"time": t, "direction": v.split(":")[1], **({"overlap": v.startswith("ov:")} if field == "loss" else {})}
        elif v in ("same", "opposite"):
            d = sp.get("direction")
            if d not in ("call", "put"):
                return False
            d = d if v == "same" else ("put" if d == "call" else "call")
            sp[key] = {"time": t, "direction": d, **({"overlap": True} if field == "loss" else {"same": True} if v == "same" else {})}
        else:
            return False
        gap = dict(sp.get("branch_gap") or {})
        gap.pop(field, None)
        if gap:
            sp["branch_gap"] = gap
        else:
            sp.pop("branch_gap", None)
        sp.setdefault("type", "plan")
        return True
    if field == "direction" and v in ("call", "put") and sp.get("type") in ENTRY_TYPES:
        sp["direction"] = v
        return True
    if field == "time" and sp.get("type") in ENTRY_TYPES:
        if v == "none":
            sp["time"] = None
            return True
        if v in ("shift:-1", "shift:+1") and sp.get("time"):
            sp["time"] = _shift(sp["time"], -1 if v == "shift:-1" else 1)
            return True
        return False
    if field == "kind" and v in ("stop", "end"):
        claim = sp.get("claim")
        sp.clear()
        sp.update({"type": "stop", "end": v == "end", **({"claim": claim} if claim else {})})
        return True
    return False


def current_value(sp: dict | None, field: str) -> str | None:
    sp = sp or {}
    if field == "win":
        return branch_key(sp.get("plan_win"), bool((sp.get("branch_gap") or {}).get("win")))
    if field == "loss":
        return branch_key(sp.get("plan_loss"), bool((sp.get("branch_gap") or {}).get("loss")))
    if field == "direction":
        return sp.get("direction") if sp.get("type") in ENTRY_TYPES and sp.get("direction") in ("call", "put") else None
    if field == "time":
        return "shift:0" if sp.get("type") in ENTRY_TYPES and sp.get("time") else None
    if field == "kind":
        if not sp:
            return None
        if sp.get("type") == "stop":
            return "end" if sp.get("end") else "stop"
        return sp.get("type")
    return None


def explicit_direction(text: str, field: str) -> str | None:
    """The direction the trader wrote in words in the clause `field` is read from (head for the entry, the branch clause for
    «зайдёт»/«не зайдёт»): call/put when only buy- or only sell-words are there, else None (nothing explicit)."""
    c = clauses(text)
    seg = c[field] if field in ("win", "loss") else (c["head"] or c["all"])
    if not seg:
        return None
    keys = set(features(seg)["keys"])
    if "BUY" in keys and "SELL" not in keys:
        return "call"
    if "SELL" in keys and "BUY" not in keys:
        return "put"
    return None


def rule_direction(out: dict, field: str, v: str) -> str | None:
    """The direction a rule value would leave for `field` (None = the value sets no direction, e.g. stop/none/time/kind)."""
    if field == "direction":
        return v if v in ("call", "put") else None
    if field in ("win", "loss"):
        if v.startswith(("dir:", "ov:")):
            return v.split(":")[1]
        if v in ("same", "opposite") and out.get("direction") in ("call", "put"):
            d = out["direction"]
            return d if v == "same" else ("put" if d == "call" else "call")
    return None


def blocked_note(blocked: list) -> str:
    return "; ".join(f"правило {b['id']} не применено: {FIELD_RU[b['field']]} «{value_label(b['field'], b['to'])}» против направления, "
                     f"написанного в сообщении ({'покупка' if b['explicit'] == 'call' else 'продажа'})" for b in blocked)


def apply(text: str, sp: dict | None, rules: list, thr: float) -> tuple:
    """Learned rules → (new sp, fired list). Runs before the engine acts on the parse; only the reading of the text changes."""
    if not rules or not sp:
        return sp, []
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in sp.items()}
    fired = []
    for field in ("kind", "direction", "time", "win", "loss"):
        if field != "kind" and out.get("type") in ("pair", "stop", "announce"):
            break
        if field in ("win", "loss") and out.get("type") not in ("open", "plan"):
            continue
        r = match(rules, field, text, thr)
        if not r:
            continue
        cur = current_value(out, field)
        if cur == r["value"] or (field == "time" and r["value"] == "shift:0"):
            continue
        # Safety guard: a learned rule never flips a direction the trader wrote explicitly in this very message
        want, said = rule_direction(out, field, r["value"]), explicit_direction(text, field)
        if want and said and want != said:
            out.setdefault("learned_blocked", []).append({"id": r["id"], "field": field, "from": cur, "to": r["value"], "explicit": said})
            log.info("learned rule %s blocked: %s → %s contradicts the explicit %s in %r", r["id"], field, r["value"], said, (text or "")[:120])
            continue
        if set_value(out, field, r["value"], text):
            fired.append({"id": r["id"], "field": field, "from": cur, "to": r["value"], "votes_for": r["votes_for"],
                          "votes_against": r["votes_against"], "disputed": r.get("disputed", False),
                          "label": value_label(field, r["value"])})
    if fired:
        out["learned"] = [f["id"] for f in fired]
    return out, fired


FIELD_RU = {"kind": "тип", "pair": "пара", "direction": "направление", "time": "время входа", "win": "ветка «зайдёт»", "loss": "ветка «не зайдёт»"}


def audit_note(fired: list) -> str:
    return "; ".join(f"правило {f['id']}: {FIELD_RU[f['field']]} {value_label(f['field'], f['from']) if f['from'] else '—'} → {f['label']} "
                     f"(голоса {f['votes_for']} за / {f['votes_against']} против{', спорное' if f.get('disputed') else ''})" for f in fired)


async def record_fired(uid: str, fired: list, d=None) -> None:
    d = _db(d)
    for f in fired:
        await d.learned_rules.update_one({"user_id": uid, "id": f["id"]}, {"$inc": {"fired_count": 1}, "$set": {"last_fired_at": dbmod.iso()}})
