"""Сценарий имитации сессий Goodtrade (тексты, скриншоты, тайминги, журнал трейдера) — без сети и без БД.

Формат и тайминги взяты из реальных сессий GOODTRADE СИГНАЛЫ (signals 20.12–28.12): анонс «Друзья! В этом HH:MM мск
проведем торговую сессию…», скрин терминала с подписью пары (~1 мин до старта), таблица «Торговый сигнал» (38–46 с до входа),
ответ-план «Если сделка зайдёт… если сделка не зайдёт, в HH:MM перекрытие…» (10–45 с после открытия свечи), скрины-итоги серий
(«С первого раза», «Первое/Второе/Третье перекрытие» + «PAIR OTC продажа M1»), «Минус», финал «Закончим на сегодня, взяли N из M».
Ставка серии: база × 2.5 на каждое перекрытие, не больше 3 перекрытий."""
import random
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

MSK = ZoneInfo("Europe/Moscow")
BASE_STAKE = 5000
MULT = 2.5
MAX_OVERLAPS = 3
STAGE_LABEL = {0: "С первого раза", 1: "Первое перекрытие", 2: "Второе перекрытие", 3: "Третье перекрытие"}
ANNOUNCE = ("👍Друзья! В этом {hm} мск проведем торговую сессию. ‼️предупреждаю, оповещаю‼️ Торговля на финансовых рынках сопряжена с "
            "рисками как частичной так и полной потери депозита, торгуя на рынке каждый трейдер берет на себя персональную "
            "ответственность за прибыль или убыток. ⚠️Волшебства тут не существует, так же как не существует безубыточных стратегий, "
            "роботов, индикаторов или чего бы то ни было. Помните об этом. Ну, а мы начинаем.📈🚀💰💸")
CARD_FOOTER = ("Перекрытие всегда открывается с открытием новой минутной свечи, только в случае отрицательного результата "
               "первоначальной сделки, сумма первоначальной сделки умножается на 2.5")
NOUN = {"call": "покупка", "put": "продажа"}
ACC = {"call": "покупку", "put": "продажу"}

# Three sessions of the request: different pairs and outcomes. Each series = directions of its trades; the last trade of a
# series wins, unless the series is marked lost (all 3 overlaps lost).
SCENARIOS = [
    {"pair": "EUR/CHF OTC", "title": "все серии с первого раза",
     "series": [(["put"], True), (["put"], True), (["call"], True), (["call"], True), (["put"], True)]},
    {"pair": "GBP/USD OTC", "title": "плюс со второго перекрытия",
     "series": [(["call", "call", "put"], True), (["put"], True), (["call"], True)]},
    {"pair": "AUD/CAD OTC", "title": "минус: проиграны все 3 перекрытия",
     "series": [(["put"], True), (["put", "put", "call", "call"], False)]},
]


def hm(dt: datetime) -> str:
    return dt.astimezone(MSK).strftime("%H:%M")


def trades_of(sc: dict) -> list:
    """Flat trader ledger: one row per 1-minute trade (stage 0 = entry, 1…3 = overlaps)."""
    out = []
    for si, (dirs, won) in enumerate(sc["series"]):
        for st, d in enumerate(dirs):
            last = st == len(dirs) - 1
            out.append({"series": si, "stage": st, "direction": d, "stake": round(BASE_STAKE * MULT ** st, 2),
                        "result": "win" if (last and won) else "loss"})
    return out


def win_phrase(nxt: str, cur: str, n: str, rnd: random.Random) -> str:
    if nxt == cur:
        return rnd.choice([f"в {n} купим ещё раз", f"ещё раз купим в {n}"] if nxt == "call" else [f"ещё раз продадим в {n}", f"в {n} ещё раз продадим"])
    return f"в {n} будем покупать" if nxt == "call" else f"в {n} будем продавать"


def plan_text(t: dict, nxt_win, nxt_loss, minute: datetime, first: bool, rnd: random.Random) -> str:
    n = hm(minute + timedelta(minutes=1))
    win = "на этом закончим" if nxt_win is None else win_phrase(nxt_win, t["direction"], n, rnd)
    loss = "фиксируем убыток и останавливаем торговлю" if nxt_loss is None else f"в {n} перекрытие {NOUN[nxt_loss]}"
    tail = f"если сделка зайдёт, {win}, если сделка не зайдёт, {loss}"
    if first:
        return "Если" + tail[4:]
    head = f"В {hm(minute)} открыл{'и' if rnd.random() < 0.6 else ''} " + (f"перекрытие {NOUN[t['direction']]}" if t["stage"] else ACC[t["direction"]])
    return f"{head}, {tail}"


def session(sc: dict, idx: int, first_entry: datetime, rnd: random.Random) -> tuple:
    """Messages (at, kind, text, image spec, reply_to key, label) and the ledger of one session."""
    pair = sc["pair"]
    trades = trades_of(sc)
    for k, t in enumerate(trades):
        t.update(session=idx, pair=pair, minute=hm(first_entry + timedelta(minutes=k)), at=(first_entry + timedelta(minutes=k)).timestamp())
    E = first_entry
    msgs = []

    def add(at: datetime, kind: str, text: str, image=None, reply=None, label=""):
        msgs.append({"at": at.timestamp(), "kind": kind, "text": text, "image": image, "reply": reply, "label": label, "session": idx})
        return len(msgs) - 1

    add(E - timedelta(seconds=rnd.uniform(200, 215)), "text", ANNOUNCE.format(hm=hm(E)), label="анонс сессии")
    pair_at = E - timedelta(seconds=rnd.uniform(62, 75))
    add(pair_at, "photo", pair, {"type": "terminal", "pair": pair, "clock": pair_at.timestamp() - rnd.uniform(15, 25)}, label="пара + скрин")
    first = trades[0]
    card = add(E - timedelta(seconds=rnd.uniform(38, 46)), "photo", "",
               {"type": "card", "pair": pair, "time": hm(E), "direction": NOUN[first["direction"]]}, label="таблица «Торговый сигнал»")
    prev = card
    for k, t in enumerate(trades):
        minute = E + timedelta(minutes=k)
        nxt = trades[k + 1] if k + 1 < len(trades) else None
        # the plan names both branches: the branch that really happens is the next ledger row, the other one is plausible
        if t["result"] == "win":
            nxt_win = nxt["direction"] if nxt else None
            nxt_loss = t["direction"] if t["stage"] < MAX_OVERLAPS else None
        else:
            nxt_loss = nxt["direction"] if nxt else None
            nxt_win = t["direction"]
        if k and t["stage"] == 0:
            done = trades[k - 1]
            shot_at = minute + timedelta(seconds=rnd.uniform(10, 15))
            prev = add(shot_at, "photo", STAGE_LABEL[done["stage"]],
                       {"type": "trade", "pair": pair, "direction": t["direction"], "clock": minute.timestamp() + rnd.uniform(1, 3),
                        "stake": BASE_STAKE, "profit": round(done["stake"] * 0.92), "note": f"{pair} {NOUN[t['direction']]} M1"},
                       reply=prev, label=f"скрин: {STAGE_LABEL[done['stage']]} → новый вход {NOUN[t['direction']]}")
            at = minute + timedelta(seconds=rnd.uniform(20, 32))
        else:
            at = minute + timedelta(seconds=rnd.uniform(18, 25) if k == 0 else rnd.uniform(20, 42))
        prev = add(at, "text", plan_text(t, nxt_win, nxt_loss, minute, k == 0, rnd), reply=prev,
                   label=f"план {t['minute']}: {'перекрытие ' + str(t['stage']) if t['stage'] else 'вход'} {NOUN[t['direction']]}")
    end = E + timedelta(minutes=len(trades))
    last = trades[-1]
    series_won = sum(1 for _, won in sc["series"] if won)
    if last["result"] == "win":
        prev = add(end + timedelta(seconds=rnd.uniform(10, 15)), "photo", STAGE_LABEL[last["stage"]],
                   {"type": "trade", "pair": pair, "direction": last["direction"], "clock": end.timestamp() - 1, "stake": last["stake"],
                    "profit": round(last["stake"] * 0.92), "closed": True, "note": f"{pair} {NOUN[last['direction']]} M1"},
                   reply=prev, label=f"скрин итога: {STAGE_LABEL[last['stage']]}")
    else:
        prev = add(end + timedelta(seconds=rnd.uniform(12, 18)), "text", "Минус. Зафиксировали убыток, стоп торговля", reply=prev, label="минус")
    add(end + timedelta(seconds=rnd.uniform(30, 40)), "text",
        f"Закончим на сегодня, взяли {series_won} из {len(sc['series'])}\n\nКто заработал ставим 👍🏻", label="финал")
    return msgs, trades


def build(launch: datetime, seed: int = 1228, lead_min: float = 3.5, gap_min: int = 11, scenarios=None) -> dict:
    """Three sessions: the first entry ~lead_min after launch (on a minute boundary), next sessions gap_min apart."""
    rnd = random.Random(seed)
    first = (launch + timedelta(minutes=lead_min)).replace(second=0, microsecond=0) + timedelta(minutes=1)
    msgs, ledger, sessions = [], [], []
    for idx, sc in enumerate(scenarios or SCENARIOS):
        E = first + timedelta(minutes=gap_min * idx)
        m, t = session(sc, idx, E, rnd)
        base = len(msgs)
        for x in m:
            x["reply"] = None if x["reply"] is None else x["reply"] + base
        msgs += m
        ledger += t
        sessions.append({"session": idx, "pair": sc["pair"], "title": sc["title"], "first_entry": hm(E), "entries": len(t),
                         "series": [{"stages": len(d), "won": w} for d, w in sc["series"]],
                         "start_at": m[0]["at"], "end_at": m[-1]["at"]})
    order = sorted(range(len(msgs)), key=lambda i: msgs[i]["at"])
    pos = {old: new for new, old in enumerate(order)}
    out = []
    for old in order:
        x = dict(msgs[old])
        x["reply"] = None if x["reply"] is None else pos[x["reply"]]
        out.append(x)
    return {"messages": out, "ledger": ledger, "sessions": sessions}
