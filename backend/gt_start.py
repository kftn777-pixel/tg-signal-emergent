"""Goodtrade session start card «Торговый сигнал» (3rd message of every session: table image, usually without a caption):
Валютная пара · Время (entry minute, ~1 min ahead) · Направление · Экспирация · Перекрытия «до 3х» + «сумма умножается на 2.5».
It is the trader's FIRST ENTRY announced in advance: it becomes the session's first-entry plan (engine `first_plan`), armed at the
minute boundary 0.6 s before the close like plan entries, or repeated from PO price history when it arrives after the minute opened.
The card may also come in the MIDDLE of the stream: after a fixed loss / stop / «Закончим» the trader starts a new session with the same
card. A card for a later minute than the running series closes the stale series state («Новая сессия по карточке») and is armed like
the first one; only the same card (same message id, or same pair + minute + direction) is deduped.
Stake sizes and the strategy are never changed here: the card's overlap rules are only compared with the settings and reported."""
import re

TITLE = re.compile(r"торгов\w*\s*сигнал|trading\s*signal", re.I)
PAIR = re.compile(r"\b([A-Z]{3})\s*/\s*([A-Z]{3})\s*(OTC|ОТС)?", re.I)
TIME = re.compile(r"(?:врем\w*|вход\w*|time)\W{0,6}(\d{1,2})[:.](\d{2})", re.I)
ANY_TIME = re.compile(r"(?<![\d:.])(\d{1,2}):(\d{2})(?![:\d])")
DIRW = re.compile(r"направлени\w*\W{0,6}([A-Za-zА-Яа-яЁё]+)", re.I)
DIR_ANY = re.compile(r"\b(покупк\w*|продаж\w*|вверх|вниз|call|put|buy|sell)\b", re.I)
EXP = re.compile(r"экспираци\w*\W{0,6}(\d{1,3})\s*(мин|m|сек|s|час|h)?", re.I)
OVERLAPS = re.compile(r"перекрыти\w*\W{0,6}(?:до\s*)?([0-9ЗзOО]{1,2})\s*(?:х|x|раз)", re.I)
MULT = re.compile(r"(?:умножа\w*\s*(?:на)?\s*|(?<![A-Za-zА-Яа-яЁё])[x×]\s?)(\d(?:[.,]\d{1,2})?)", re.I)
CALL = ("покуп", "вверх", "call", "buy", "куп")


def _digit(s: str) -> int | None:
    s = s.replace("З", "3").replace("з", "3").replace("O", "0").replace("О", "0")
    return int(s) if s.isdigit() else None


def parse(text: str, sig: dict | None = None) -> dict | None:
    """The card's fields, or None when the text is not a «Торговый сигнал» card with pair + time + direction."""
    sig = sig or {}
    t = " ".join((text or "").split())
    if not t or not (TITLE.search(t) or sig.get("goodtrade_card")):
        return None
    if re.search(r"\bесли\b|открыл", t, re.I):
        return None  # a plan / report that quotes the card is not the card
    p = PAIR.search(t)
    tm = TIME.search(t) or ANY_TIME.search(t)
    dm = DIRW.search(t)
    word = dm.group(1).lower() if dm and DIR_ANY.match(dm.group(1)) else None
    if not word:
        d_any = DIR_ANY.search(t)
        word = d_any.group(1).lower() if d_any else None
    if not (p and tm and word):
        return None
    hh, mm = int(tm.group(1)), int(tm.group(2))
    if hh > 23 or mm > 59:
        return None
    out = {"asset": (p.group(1) + p.group(2)).upper(), "otc": bool(p.group(3)) or bool(re.search(r"\bOTC\b|ОТС", t, re.I)),
           "direction": "call" if word.startswith(CALL) else "put", "time": f"{hh:02d}:{mm:02d}"}
    e = EXP.search(t)
    if e:
        n, unit = int(e.group(1)), (e.group(2) or "мин").lower()
        out["expiry"] = n if unit.startswith(("сек", "s")) else n * 3600 if unit.startswith(("час", "h")) else n * 60
    o = OVERLAPS.search(t)
    if o and _digit(o.group(1)) is not None:
        out["overlaps"] = _digit(o.group(1))
    m = MULT.search(t)
    if m:
        out["multiplier"] = float(m.group(1).replace(",", "."))
    return out


def first_plan(card: dict) -> dict:
    return {"type": "first_plan", "direction": card["direction"], "time": card["time"], "asset": card["asset"], "otc": card["otc"],
            "start_card": True, **({"expiry": card["expiry"]} if card.get("expiry") else {})}


def rules_note(card: dict, s: dict) -> str:
    """Card rules vs the settings: only reported, the stake sizes / strategy are not touched."""
    import engine
    diffs = []
    if card.get("multiplier") and abs(float(s.get("mg_multiplier") or 0) - card["multiplier"]) > 1e-6:
        diffs.append(f"множитель перекрытия в карточке ×{card['multiplier']:g}, в настройках ×{float(s.get('mg_multiplier') or 0):g}")
    if card.get("overlaps"):
        cap = engine.series_cap(s)
        if cap != card["overlaps"]:
            diffs.append(f"перекрытий в карточке до {card['overlaps']}, у бота до {cap}")
    if card.get("expiry") and card["expiry"] != 60:
        diffs.append(f"экспирация в карточке {card['expiry']} с")
    return ("правила карточки: " + "; ".join(diffs) + " (настройки не меняли)") if diffs else ""


async def handle(uid: str, sig: dict, card: dict, s: dict, ch) -> dict:
    import engine
    mids = sig.get("tg_message_ids") or []
    dup = await engine.db.signals.find_one({"user_id": uid, "channel_id": sig.get("channel_id"), "tg_message_ids": {"$in": mids},
                                            "start_card": {"$exists": True}, "id": {"$ne": sig["id"]}}, {"_id": 0, "id": 1}) if mids else None
    if dup:
        # the same card message delivered again (catch-up, reconnect): one entry per card, never a second one
        note = f"Повтор той же карточки «Торговый сигнал» (сообщение id {mids[0]}) — уже учтена, второй вход не делаем"
        await engine.set_signal(sig["id"], status="ignored", parsed={"is_signal": False, "session": first_plan(card)}, note=note,
                                role="first_plan", duplicate_of=dup["id"])
        return {**sig, "status": "ignored", "note": note}
    note = rules_note(card, s)
    await engine.set_signal(sig["id"], start_card={**card, **({"rules_note": note} if note else {})})
    r = await engine.handle_session(uid, sig, first_plan(card), s, ch)
    head = (f"Стартовая карточка «Торговый сигнал»: {card['asset']}{' OTC' if card['otc'] else ''} "
            f"{'покупка' if card['direction'] == 'call' else 'продажа'} в {card['time']}")
    full = head + " · " + (r.get("note") or "") + (f" · {note}" if note else "")
    await engine.set_signal(sig["id"], note=full)
    return {**r, "note": full}
