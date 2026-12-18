"""Learn bounded lexical hints from explicit channel text, never from our orders or P/L."""
import re
from collections import Counter, defaultdict

WORDS = re.compile(r"[а-яёa-z]{3,24}", re.I)
ANCHORS = {
    "call": {"вверх", "покупка", "покупку", "купить", "call", "buy", "⬆", "↑"},
    "put": {"вниз", "продажа", "продажу", "продать", "put", "sell", "⬇", "↓"},
    "overlap": {"перекрытие", "перекрытия", "перекрываю", "догон"},
}
IGNORE = set("сейчас время вход входа заходим входить сигнал открыли открыл открыла мин минута минут экспирация валютная пара направление otc отс мск если серия шаг торговый".split()).union(*ANCHORS.values())


def study(batch, trades):
    linked = {t["id"]: t for t in trades}
    counts = defaultdict(Counter)
    unparsed = Counter()
    for msg in batch:
        text = (msg.get("text") or "").lower()
        if len(text) > 240 or text.startswith("[план") or re.search(r"https?://|@|если|итог|отч[её]т|результат|\bне\b", text):
            continue
        tokens = set(WORDS.findall(text)) | set(text).intersection("↑↓⬆⬇")
        labels = {key for key, words in ANCHORS.items() if tokens & words}
        extra = {w for w in tokens - IGNORE if len(w) >= 3 and not re.fullmatch("[a-z]{3,6}", w)}
        t = linked.get(msg["id"])
        if not t:
            if len(tokens) <= 6 and msg.get("status") in ("ignored", "skipped"):
                unparsed.update(extra)
            continue
        if t["direction"] not in labels or {"call","put"} <= labels or len(extra) > 3:
            continue
        label = "overlap" if "overlap" in labels and t["stage"] else t["direction"]
        if "overlap" in labels and not t["stage"]:
            continue
        for word in extra:
            counts[word][label] += 1
    return {"terms": {w: dict(c) for w,c in list(counts.items())[:100]},
            "unparsed": dict(unparsed.most_common(20))}


def vocabulary(samples):
    evidence, seen = defaultdict(Counter), Counter()
    for sample in samples:
        for word, counts in sample["terms"].items():
            evidence[word].update(counts)
            seen[word] += 1
    hints = {}
    for word, counts in evidence.items():
        label, n = counts.most_common(1)[0]
        if len(counts) == 1 and n >= 3 and seen[word] >= 2:
            hints[word] = label
    return dict(list(hints.items())[:40])


async def update(db, uid, cid, batch, trades, rows):
    key = {"user_id": uid, "channel_id": str(cid)}
    sample = study(batch, trades)
    sample.update(start=batch[0]["id"], at=batch[-1]["received_at"],
                  missed=sum(o is None for t,o,_ in rows),
                  trades=len(trades), linked=sum(bool(o and t) for t,o,_ in rows))
    doc = await db.ch_memory.find_one(key, {"session_samples": 1, "session_terms": 1}) or {}
    history = [v for v in doc.get("session_samples", []) if v["start"] != sample["start"]]
    history = sorted(history+[sample], key=lambda v:v["at"])[-30:]
    hints = vocabulary(history)
    await db.ch_memory.update_one(key, {"$set": {"session_samples": history, "session_terms": hints}}, upsert=True)
    label = {"call":"вверх", "put":"вниз", "overlap":"перекрытие"}
    added = [f"{w} → {label[v]}" for w,v in hints.items() if doc.get("session_terms", {}).get(w) != v]
    lines = [f"Стиль канала · сессий в памяти {len(history)}, устойчивых подсказок {len(hints)}"]
    if added:
        lines.append("Новые связи слов · " + ", ".join(added[:5]))
    if sample["unparsed"]:
        lines.append("Для проверки из пропусков · " + ", ".join(list(sample["unparsed"])[:5]))
    return "\n".join(lines)
