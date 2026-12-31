"""Статистика реальных сессий GOODTRADE СИГНАЛЫ по выгрузке GET /api/signals?q=GOODTRADE (JSON-список, только чтение).

python scripts/alex_twin/gt_stats.py gt_signals.json > docs/alex_twin/goodtrade_stats.md
Считает: время старта сессий (минута часа / час МСК), длину сессий и число входов (trader_entry), задержки сообщений
относительно открытия свечи, типы фраз (шаблоны) и их частоты, долю перекрытий и направление перекрытий."""
import collections
import json
import re
import statistics
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

MSK = ZoneInfo("Europe/Moscow")
GT = "-1003659359280"
KINDS = [
    ("анонс сессии", r"В этом \d{1,2}[:.]\d{2} мск"),
    ("план «Если сделка зайдёт…»", r"^Если сделка зайд"),
    ("«В HH:MM открыли…, если…»", r"^(В )?\d{1,2}:\d{2} открыл"),
    ("скрин «С первого раза»", r"^С первого раза"),
    ("скрин «Первое/Второе/Третье перекрытие»", r"^(Первое|Второе|Третье) перекрытие"),
    ("«Минус» / стоп", r"^Минус|фиксируем убыток|останавливаем торговлю"),
    ("финал «Закончим…»", r"^Закончим"),
    ("подпись пары «XXX/YYY OTC»", r"^[A-Z]{3}/[A-Z]{3}( OTC)?$"),
]


def kind(t: str) -> str:
    t = (t or "").strip()
    for name, rx in KINDS:
        if re.search(rx, t, re.I | re.M):
            return name
    return "прочее" if t else "без текста (картинка)"


def ts(s):
    return datetime.fromisoformat(s["received_at"]).timestamp()


def main(path):
    rows = [s for s in json.load(open(path)) if str(s.get("channel_id")) == GT]
    rows.sort(key=ts)
    # dedupe edits/duplicate records: same text within 15 s
    uniq, last = [], {}
    for s in rows:
        k = (s.get("text") or "")[:80]
        if k and k in last and ts(s) - last[k] < 15:
            continue
        last[k] = ts(s)
        uniq.append(s)
    out = [f"# Реальные сессии GOODTRADE СИГНАЛЫ: статистика ({len(uniq)} сообщений, {datetime.fromtimestamp(ts(uniq[0]), MSK):%d.%m}–{datetime.fromtimestamp(ts(uniq[-1]), MSK):%d.%m.%Y})", ""]
    ann = []
    for s in uniq:
        m = re.search(r"В этом (\d{1,2})[:.](\d{2}) мск", s.get("text") or "")
        if m:
            rec = datetime.fromtimestamp(ts(s), MSK)
            st = rec.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
            if st < rec - timedelta(hours=2):
                st += timedelta(days=1)
            ann.append({"rec": rec, "start": st, "lead_min": round((st - rec).total_seconds() / 60, 1)})
    out += ["## Старт сессий (анонс «В этом HH:MM мск»)", "", "| дата | анонс (МСК) | старт | за сколько минут |", "|---|---|---|---|"]
    out += [f"| {a['rec']:%d.%m} | {a['rec']:%H:%M} | {a['start']:%H:%M} | {a['lead_min']} |" for a in ann]
    mins = collections.Counter(a["start"].minute for a in ann)
    hours = collections.Counter(a["start"].hour for a in ann)
    top = sum(v for k, v in mins.items() if k <= 5)
    out += ["", f"Старт в начале часа (:00–:05): **{top} из {len(ann)}** ({top / len(ann) * 100:.0f}%); минуты старта: " +
            ", ".join(f":{k:02d}×{v}" for k, v in sorted(mins.items())),
            "Часы старта МСК: " + ", ".join(f"{k}:00×{v}" for k, v in sorted(hours.items())),
            f"Анонс за (мин): медиана {statistics.median([a['lead_min'] for a in ann])}, мин {min(a['lead_min'] for a in ann)}, макс {max(a['lead_min'] for a in ann)}", ""]
    # trader entries per session (signals carry session_id + trader_entry)
    ses = collections.defaultdict(dict)
    for s in uniq:
        te = s.get("trader_entry")
        if s.get("session_id") and te and te.get("minute"):
            ses[s["session_id"]][(te.get("day"), te["minute"])] = te
    lens, nents, ovl, mo = [], [], collections.Counter(), collections.Counter()
    same = diff = 0
    for sid, ents in ses.items():
        e = [ents[k] for k in sorted(ents)]
        nents.append(len(e))
        mm = sorted(int(x["minute"][:2]) * 60 + int(x["minute"][3:]) for x in e)
        lens.append(mm[-1] - mm[0] + 1)
        for x in e:
            ovl[int(x.get("overlap") or 0)] += 1
            mo[int(x["minute"][3:])] += 1
        for a, b in zip(e, e[1:]):
            if int(b.get("overlap") or 0) > 0:
                same += a.get("direction") == b.get("direction")
                diff += a.get("direction") != b.get("direction")
    if nents:
        out += ["## Входы трейдера по сессиям (trader_entry)", "",
                f"Сессий с входами: {len(nents)}; входов в сессии: медиана {statistics.median(nents)}, мин {min(nents)}, макс {max(nents)}; "
                f"длина сессии (мин от первого до последнего входа): медиана {statistics.median(lens)}, мин {min(lens)}, макс {max(lens)}",
                "Входы по номеру перекрытия: " + ", ".join(f"{'вход' if k == 0 else 'перекрытие ' + str(k)}×{v}" for k, v in sorted(ovl.items())),
                f"Направление перекрытия относительно прошлого входа: то же {same}, обратное {diff}",
                "Минута часа входов (первые 10 минут часа vs остальное): " +
                f"{sum(v for k, v in mo.items() if k < 10)} / {sum(v for k, v in mo.items() if k >= 10)}", ""]
    # message kinds + delays after the candle open
    kc = collections.Counter(kind(s.get("text")) for s in uniq)
    out += ["## Типы сообщений (по тексту) и частоты", "", "| тип | n | доля |", "|---|---|---|"]
    out += [f"| {k} | {v} | {v / len(uniq) * 100:.1f}% |" for k, v in kc.most_common()]
    delay = collections.defaultdict(list)
    for s in uniq:
        k = kind(s.get("text"))
        sec = datetime.fromtimestamp(ts(s), MSK).second
        delay[k].append(sec)
    out += ["", "## Секунда минуты, в которую приходит сообщение (медиана, IQR)", "", "| тип | медиана, с | p25–p75 |", "|---|---|---|"]
    for k, v in delay.items():
        if len(v) >= 4:
            q = statistics.quantiles(v, n=4)
            out.append(f"| {k} | {statistics.median(v):.0f} | {q[0]:.0f}–{q[2]:.0f} |")
    print("\n".join(out))


if __name__ == "__main__":
    main(sys.argv[1])
