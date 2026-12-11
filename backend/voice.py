from llm_cfg import llm_key, model_for
import asyncio
import json
import os
import re
import time
import uuid
import logging
from db import db, iso

log = logging.getLogger("voice")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}

PAIR_TOKEN = re.compile(r"^[A-Z]{3}/[A-Z]{3}$")
EXP_TOKEN = re.compile(r"^(\d{1,3}) (мин|сек)$")
FIXED = {"вверх", "вниз", "вход", "перекрытие", "пара", "стоп", "OTC"}

BUILTIN = [
    ("евро доллар", "EUR/USD"), ("евродоллар", "EUR/USD"), ("евро бакс", "EUR/USD"), ("фунт доллар", "GBP/USD"),
    ("доллар иена", "USD/JPY"), ("доллар йена", "USD/JPY"), ("евро иена", "EUR/JPY"), ("евро йена", "EUR/JPY"),
    ("фунт иена", "GBP/JPY"), ("фунт йена", "GBP/JPY"), ("евро фунт", "EUR/GBP"), ("доллар франк", "USD/CHF"),
    ("доллар канадец", "USD/CAD"), ("доллар кад", "USD/CAD"), ("австралиец", "AUD/USD"), ("австралийский доллар", "AUD/USD"),
    ("ауди доллар", "AUD/USD"), ("новозеландец", "NZD/USD"), ("киви", "NZD/USD"), ("биткоин", "BTC/USD"), ("биток", "BTC/USD"),
    ("эфириум", "ETH/USD"), ("золото", "XAU/USD"), ("голд", "XAU/USD"), ("отс", "OTC"), ("otc", "OTC"), ("о т с", "OTC"),
    ("вверх", "вверх"), ("наверх", "вверх"), ("на повышение", "вверх"), ("выше", "вверх"), ("колл", "вверх"), ("call", "вверх"),
    ("покупку", "вверх"), ("покупка", "вверх"), ("вниз", "вниз"), ("на понижение", "вниз"), ("ниже", "вниз"), ("пут", "вниз"),
    ("put", "вниз"), ("продажу", "вниз"), ("продажа", "вниз"),
    ("открываю", "вход"), ("открыл", "вход"), ("открыла", "вход"), ("открываем", "вход"), ("заходим", "вход"), ("захожу", "вход"),
    ("входим", "вход"), ("вхожу", "вход"), ("ставлю", "вход"), ("ставим", "вход"), ("жмем", "вход"), ("жму", "вход"), ("берем", "вход"),
    ("покупаю", "вход вверх"), ("покупаем", "вход вверх"), ("купил", "вход вверх"), ("купила", "вход вверх"), ("купим", "вход вверх"),
    ("продаю", "вход вниз"), ("продаем", "вход вниз"), ("продал", "вход вниз"), ("продала", "вход вниз"), ("продадим", "вход вниз"),
    ("перекрытие", "перекрытие"), ("перекрываем", "перекрытие"), ("перекрываю", "перекрытие"), ("перекрываемся", "перекрытие"),
    ("перекрытием", "перекрытие"), ("догоняем", "перекрытие"), ("догон", "перекрытие"),
    ("работаем по", "пара"), ("торгуем", "пара"), ("переходим на", "пара"), ("валютная пара", "пара"), ("пара", "пара"),
    ("одну минуту", "1 мин"), ("одна минута", "1 мин"), ("на минуту", "1 мин"), ("две минуты", "2 мин"), ("три минуты", "3 мин"),
    ("пять минут", "5 мин"), ("тридцать секунд", "30 сек"), ("полминуты", "30 сек"),
    ("закончим", "стоп"), ("заканчиваем", "стоп"), ("фиксирую убыток", "стоп"),
    ("euro dollar", "EUR/USD"), ("euro usd", "EUR/USD"), ("pound dollar", "GBP/USD"), ("cable", "GBP/USD"), ("dollar yen", "USD/JPY"),
    ("euro yen", "EUR/JPY"), ("pound yen", "GBP/JPY"), ("euro pound", "EUR/GBP"), ("aussie", "AUD/USD"), ("aussie dollar", "AUD/USD"),
    ("kiwi", "NZD/USD"), ("dollar cad", "USD/CAD"), ("dollar swissy", "USD/CHF"), ("bitcoin", "BTC/USD"), ("ethereum", "ETH/USD"), ("gold", "XAU/USD"),
    ("up", "вверх"), ("higher", "вверх"), ("upside", "вверх"), ("down", "вниз"), ("lower", "вниз"), ("downside", "вниз"),
    ("buy", "вход вверх"), ("buying", "вход вверх"), ("bought", "вход вверх"), ("sell", "вход вниз"), ("selling", "вход вниз"), ("sold", "вход вниз"),
    ("enter", "вход"), ("entering", "вход"), ("entry", "вход"), ("opening a trade", "вход"), ("open a trade", "вход"), ("placing a trade", "вход"),
    ("martingale", "перекрытие"), ("double up", "перекрытие"), ("recovery", "перекрытие"), ("overlap", "перекрытие"),
    ("trading on", "пара"), ("pair", "пара"), ("we trade", "пара"), ("switching to", "пара"), ("one minute", "1 мин"), ("1 minute", "1 мин"),
    ("two minutes", "2 мин"), ("three minutes", "3 мин"), ("five minutes", "5 мин"), ("thirty seconds", "30 сек"), ("call", "вверх"),
]
NUM_EXP = [(re.compile(r"(?<!\w)(\d{1,3}) ?(?:минут\w*|мин|minutes?|mins?)(?!\w)"), "мин"),
           (re.compile(r"(?<!\w)(\d{1,3}) ?(?:секунд\w*|сек|seconds?|secs?)(?!\w)"), "сек")]
SPOKEN = [
    (r"australian dollar|aussie dollar|австралийск\w* доллар\w*", "aud"), (r"canadian dollar|канадск\w* доллар\w*", "cad"),
    (r"new zealand dollar|новозеландск\w* доллар\w*", "nzd"), (r"singapore dollar|сингапурск\w* доллар\w*", "sgd"),
    (r"hong kong dollar|гонконгск\w* доллар\w*", "hkd"), (r"indonesian rupiah|индонезийск\w* рупи\w*|rupiah\w*", "idr"),
    (r"brazilian real|бразильск\w* реал\w*", "brl"), (r"mexican peso|мексиканск\w* песо|peso\w*", "mxn"),
    (r"swiss franc|швейцарск\w* франк\w*|franc\w*|франк\w*|swissy", "chf"), (r"dollar\w*|доллар\w*|бакс\w*|buck\w*", "usd"),
    (r"euro\w*|евро", "eur"), (r"pound\w*|sterling|фунт\w*", "gbp"), (r"yen|иен\w*|йен\w*", "jpy"),
    (r"canadian|loonie|канадец|канадск\w*", "cad"), (r"aussie|australian|австрал\w*", "aud"), (r"kiwi|киви|новозел\w*", "nzd"),
    (r"yuan|юан\w*", "cnh"), (r"rupee\w*|рупи\w*", "inr"), (r"lira|lirah|лир[аыу]", "try"), (r"rand|рэнд\w*", "zar"),
    (r"rub(?:le|el)\w*|rouble\w*|рубл\w*", "rub"), (r"hryvnia|гривн\w*", "uah"), (r"bitcoin|биткоин\w*|биток", "btc"),
    (r"ethereum|эфириум\w*", "eth"),
]
_CODES = sorted({"eur", "usd", "gbp", "jpy", "aud", "cad", "chf", "nzd", "btc", "eth", "xau", "xag", "cnh", "sgd", "hkd", "nok",
                 "sek", "zar", "mxn", "pln", "rub", "inr", "brl", "aed", "sar", "qar", "kes", "egp", "ngn", "uah", "thb", "idr",
                 "myr", "php", "vnd", "lbp", "jod", "omr", "bhd", "tnd", "dzd", "clp", "ars", "huf", "czk", "dkk", "bdt", "pkr", "yer"})
_W = "|".join([p for p, _ in SPOKEN] + _CODES)
CUR = re.compile(rf"(?<!\w)({_W}) ?/? ?(?:(?:to|против|к) )?({_W})(?!\w)")


def code(w: str) -> str:
    return w if w in _CODES else next(c for p, c in SPOKEN if re.fullmatch(p, w))
HINT = re.compile(r"(вверх|вниз|покуп|прода|перекр|открыва|открыл|заход|вход|ставл|минут|доллар|евро|фунт|колл|пут|отс|buy|sell|call|put|minute|dollar|euro|pound|entry|enter|martingale)", re.I)


def valid_meaning(m: str) -> bool:
    return bool(PAIR_TOKEN.match(m)) or bool(EXP_TOKEN.match(m)) or (bool(m) and all(x in FIXED for x in m.split()))


def norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w/ ]+", " ", text.lower().replace("ё", "е")).split())


def canon(text: str, rules: list) -> str:
    t = f" {norm(text)} "
    for rx, unit in NUM_EXP:
        t = rx.sub(lambda m: f" ⟦{m.group(1)} {unit}⟧ ", t)
    t = CUR.sub(lambda m: f" ⟦{code(m.group(1)).upper()}/{code(m.group(2)).upper()}⟧ " if code(m.group(1)) != code(m.group(2)) else m.group(0), t)
    for phrase, meaning in sorted(rules + BUILTIN, key=lambda r: -len(r[0])):
        p = norm(phrase)
        if p:
            t = re.sub(r"(?<![\w⟦])" + re.escape(p) + r"(?![\w⟧])", f" ⟦{meaning}⟧ ", t)
    return " ".join(t.split())


def tokens(c: str) -> list:
    out = []
    for x in re.findall(r"⟦([^⟧]+)⟧", c):
        out += [x] if PAIR_TOKEN.match(x) or EXP_TOKEN.match(x) else x.split()
    return out


def detect(tk: list):
    pair = next((x for x in tk if PAIR_TOKEN.match(x)), None)
    dirs = [x for x in tk if x in ("вверх", "вниз")]
    exp = next((x for x in tk if EXP_TOKEN.match(x)), None)
    seconds = None
    if exp:
        n, unit = EXP_TOKEN.match(exp).groups()
        seconds = int(n) * (60 if unit == "мин" else 1)
    base = {"asset": pair.replace("/", "") if pair else None, "otc": "OTC" in tk}
    if dirs and ("вход" in tk or "перекрытие" in tk):
        return {**base, "kind": "open", "direction": "call" if dirs[-1] == "вверх" else "put",
                "overlap": "перекрытие" in tk, "expiry": seconds if seconds and 5 <= seconds <= 3600 else None}
    if pair and "пара" in tk:
        return {**base, "kind": "pair"}
    return None


COOLDOWN = 8
_rules_cache: dict = {}


async def get_rules(cid: str, uid: str) -> list:
    hit = _rules_cache.get((cid, uid))
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    rows = await db.dialects.find({"channel_id": cid, "user_id": uid}, {"_id": 0, "phrase": 1, "meaning": 1}).to_list(1000)
    rules = [(r["phrase"], r["meaning"]) for r in rows]
    _rules_cache[(cid, uid)] = (time.time(), rules)
    return rules


async def add_rule(cid: str, uid: str, phrase: str, meaning: str, source: str) -> dict:
    phrase = norm(phrase)
    r = {"id": str(uuid.uuid4()), "channel_id": cid, "user_id": uid, "phrase": phrase, "meaning": meaning, "source": source,
         "hits": 1, "created_at": iso()}
    old = await db.dialects.find_one({"channel_id": cid, "user_id": uid, "phrase": phrase}, {"_id": 0})
    if old:
        await db.dialects.update_one({"id": old["id"]}, {"$set": {"meaning": meaning, "source": source}, "$inc": {"hits": 1}})
        r = {**old, "meaning": meaning, "source": source}
    else:
        await db.dialects.insert_one(dict(r))
    _rules_cache.pop((cid, uid), None)
    return r


def analyze(text: str, rules: list) -> dict:
    c = canon(text, rules)
    tk = tokens(c)
    return {"canonical": c, "tokens": tk, "detection": detect(tk)}


LEARN_SYS = """Ты изучаешь речь конкретного трейдера бинарных опционов в прямом эфире. Дан фрагмент автоматических субтитров (ошибки распознавания, нет пунктуации).
Определи: 1) отдаёт ли трейдер ПРЯМО СЕЙЧАС команду открыть сделку; 2) какие слова и выражения этого трейдера означают пару, направление, вход, перекрытие или время экспирации.
Верни ТОЛЬКО JSON: {"signal": {"asset": "EUR/USD" или null, "otc": false, "direction": "call"|"put", "overlap": false, "expiry_seconds": 60 или null} или null, "rules": [{"phrase": "фраза дословно из текста", "meaning": "..."}]}
meaning — одно из: "вверх", "вниз", "вход", "вход вверх", "вход вниз", "перекрытие", "пара", "стоп", "OTC", пара вида "EUR/USD", экспирация вида "1 мин" или "30 сек".
phrase должна дословно встречаться в тексте (1-4 слова). Если трейдер рассуждает или делает прогноз без команды — signal = null. Не выдумывай правила."""


async def learn(cid: str, uids: list, text: str):
    from emergentintegrations.llm.chat import LlmChat, UserMessage
    chat = LlmChat(api_key=llm_key(), session_id=f"voice-{uuid.uuid4()}", system_message=LEARN_SYS).with_model(*model_for("openai", "gpt-5.4-mini"))
    raw = await chat.send_message(UserMessage(text=text[-1500:]))
    data = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
    low = norm(text)
    for r in data.get("rules") or []:
        p, m = norm(str(r.get("phrase", ""))), str(r.get("meaning", "")).strip()
        if 2 <= len(p) <= 40 and p in low and valid_meaning(m) and not any(norm(b[0]) == p for b in BUILTIN):
            for uid in uids:
                await add_rule(cid, uid, p, m, "ai")
    sg = data.get("signal")
    if not sg or sg.get("direction") not in ("call", "put"):
        return None
    a = str(sg.get("asset") or "").upper()
    exp = sg.get("expiry_seconds")
    return {"kind": "open", "asset": a.replace("/", "") if PAIR_TOKEN.match(a) else None, "otc": bool(sg.get("otc")),
            "direction": sg["direction"], "overlap": bool(sg.get("overlap")), "ai": True,
            "expiry": int(exp) if isinstance(exp, (int, float)) and 5 <= exp <= 3600 else None}


def new_words(tail: list, text: str) -> list:
    w = text.split()
    for k in range(min(len(tail), len(w)), 0, -1):
        if tail[-k:] == w[:k]:
            return w[k:]
    return w


class VoiceListener:
    def __init__(self, cid: str, on_detect):
        self.cid, self.on_detect = cid, on_detect
        self.buf, self.tail, self.cool, self.cut, self.last_ai = [], [], {}, {}, 0.0
        self.users, self.peeked = [], {}
        self.state = {"status": "выкл", "error": None, "lang": None, "last_text": "", "detections": 0, "learned": 0}

    async def feed(self, ts: float, text: str, dedupe: bool = True) -> None:
        words = new_words(self.tail, text) if dedupe else text.split()
        if not words:
            return
        self.tail = (self.tail + words)[-40:]
        chunk = " ".join(words)
        self.state["last_text"] = (self.state["last_text"] + " " + chunk)[-300:]
        self.buf = [b for b in self.buf if ts - b[0] <= 15] + [(ts, chunk)]
        pending = []
        for uid, learn_on in self.users:
            win = " ".join(c for t, c in self.buf if t > self.cut.get(uid, 0))
            det = analyze(win, await get_rules(self.cid, uid))["detection"] if win else None
            pk = self.peeked.pop(uid, None)
            if det and det["kind"] == "open" and pk and ts - pk[0] < 30 and pk[1] == det["direction"]:
                self.cut[uid] = ts
            elif det:
                self.cut[uid] = ts
                await self.fire(uid, det, ts, win)
            elif learn_on and win:
                pending.append(uid)
        joined = " ".join(c for _, c in self.buf)
        if pending and HINT.search(joined) and len(joined.split()) >= 6 and time.time() - self.last_ai > 30:
            self.last_ai = time.time()
            asyncio.create_task(self._learn(pending, joined, ts))

    async def peek(self, ts: float, text: str) -> None:
        """Interim (not yet final) browser text: fire early without committing words."""
        for uid, _ in self.users:
            win = " ".join([c for t, c in self.buf if t > self.cut.get(uid, 0) and ts - t <= 15] + [text])
            det = analyze(win, await get_rules(self.cid, uid))["detection"]
            if det and det["kind"] == "open":
                self.cut[uid] = ts
                self.peeked[uid] = (ts, det["direction"])
                await self.fire(uid, det, ts, win)

    async def fire(self, uid: str, det: dict, ts: float, text: str) -> None:
        k = (uid, det["kind"], det.get("asset"), det.get("direction"), det.get("overlap"))
        if time.time() - self.cool.get(k, 0) < COOLDOWN:
            return
        self.cool[k] = time.time()
        self.state["detections"] += 1
        await self.on_detect(uid, self.cid, det, ts, text)

    async def _learn(self, uids: list, text: str, ts: float) -> None:
        try:
            before = await db.dialects.count_documents({"channel_id": self.cid, "user_id": uids[0]})
            det = await learn(self.cid, uids, text)
            self.state["learned"] += await db.dialects.count_documents({"channel_id": self.cid, "user_id": uids[0]}) - before
            if det:
                for uid in uids:
                    if self.cut.get(uid, 0) < ts:
                        self.cut[uid] = ts
                        await self.fire(uid, det, ts, text)
        except Exception as e:
            log.warning("learn %s: %s", self.cid, e)


BROWSER: dict = {}


async def _browser_detect(uid: str, cid: str, det: dict, ts: float, text: str) -> None:
    from engine import process_voice
    asyncio.create_task(process_voice(uid, cid, det, ts, text))


async def _caption_detect(uid: str, cid: str, det: dict, ts: float, text: str) -> None:
    from engine import process_voice
    asyncio.create_task(process_voice(uid, cid, det, ts, text, more={"caption": True}))


async def ingest(uid: str, cid: str, text: str, learn_on: bool, interim: bool = False, caption: bool = False) -> dict:
    k = (uid, cid, "cap") if caption else (uid, cid)
    lst = BROWSER.get(k)
    if not lst:
        lst = BROWSER[k] = VoiceListener(cid, _caption_detect if caption else _browser_detect)
    lst.users = [(uid, learn_on)]
    lst.state.update(status="слушаю (вкладка браузера)", error=None, lang="ru", updated=time.time())
    if interim:
        await lst.peek(time.time(), text)
    else:
        await lst.feed(time.time(), text, dedupe=False)
    return lst.state


def browser_state(uid: str, cid: str):
    lst = BROWSER.get((uid, cid)) or BROWSER.get((uid, cid, "cap"))
    if lst and time.time() - lst.state.get("updated", 0) < 120:
        return lst.state
    return {"status": "ждёт вкладку «Слушать эфир»", "error": None, "detections": lst.state["detections"] if lst else 0,
            "learned": lst.state["learned"] if lst else 0, "last_text": lst.state["last_text"] if lst else ""}
