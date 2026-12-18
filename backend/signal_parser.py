from llm_cfg import llm_key, model_for
import os
import json
import re
import uuid
import logging
from emergentintegrations.llm.chat import LlmChat, UserMessage

log = logging.getLogger("parser")

SYSTEM = """Ты — парсер торговых сигналов бинарных опционов для платформы Pocket Option.
На вход приходит текст сообщения из Telegram-канала. Верни ТОЛЬКО JSON без пояснений:
{"is_signal": true|false, "is_overlap": true|false, "multiplier": число или null, "asset": "EURUSD", "otc": true|false, "direction": "call"|"put", "expiry_seconds": 60, "entry_time": "HH:MM" или null}
Правила:
- asset: тикер без слэшей и пробелов, в верхнем регистре (EUR/USD -> EURUSD, BTC/USD -> BTCUSD). Акции с префиксом #, например #AAPL.
- otc: true если в тексте есть OTC/ОТС.
- direction: вверх/up/buy/call/higher/выше/покупка/🔼/⬆️/📈/🟢 -> "call"; вниз/down/sell/put/lower/ниже/продажа/🔽/⬇️/📉/🔴 -> "put".
- expiry_seconds: M1/1 мин/1 min -> 60, M5/5 мин -> 300, 30 сек/S30 -> 30, M15 -> 900, H1 -> 3600. Если не указана -> null.
- entry_time: время входа, если явно указано (например "вход в 14:05"), иначе null.
- is_overlap=true если сообщение — команда «перекрытие»/«перекрываем»/«догон»/«martingale»/«x2» (повторить прошлую ставку с увеличенной суммой). multiplier — множитель из текста (x2 -> 2, x2.2 -> 2.2), иначе null. Если в перекрытии указано время экспирации — верни его в expiry_seconds. Для перекрытия is_signal=false.
- is_signal=false для рекламы, отчётов, итогов (WIN/LOSS/плюс/минус), приветствий, и если нет пары ИЛИ направления."""


_NUM = r"(?<!\d[.,:])(?<![\w])(\d{1,3})"
_TOKEN = re.compile(r"(?<![\w])([SsСсMmМмHhНн])(\d{1,3})(?![\w:.,])")
_TOKEN_MULT = {"s": 1, "с": 1, "m": 60, "м": 60, "h": 3600, "н": 3600}
_LOOSE = [
    (re.compile(_NUM + r"\s*(?:час(?:а|ов)?|ч|hours?|h)(?![\w])", re.I), 3600),
    (re.compile(_NUM + r"\s*(?:минут[а-я]*|мин\.?|min(?:utes?)?|m|м)(?![\w])", re.I), 60),
    (re.compile(_NUM + r"\s*(?:секунд[а-я]*|сек\.?|sec(?:onds?)?|s|с)(?![\w])", re.I), 1),
]
_DELAY = re.compile(r"(через|вход|in|after|за)\s*$", re.I)


DIR_WORD = re.compile(r"(вверх|вниз|выше|ниже|\bcall\b|\bput\b|\bup\b|\bdown\b|\bbuy\b|\bsell\b|покупк|продаж|🔼|🔽|⬆|⬇|📈|📉)", re.I)


def expiry_from_text(text: str):
    m = _TOKEN.search(text)
    if m and int(m.group(2)) > 0:
        return int(m.group(2)) * _TOKEN_MULT[m.group(1).lower()]
    total = 0
    for rx, mult in _LOOSE:
        for mm in rx.finditer(text):
            if _DELAY.search(text[:mm.start()]):
                continue
            total += int(mm.group(1)) * mult
            break
    return total or None


PAIR_RX = re.compile(r"(?<![A-Za-z])([A-Z]{3})\s*/\s*([A-Z]{3})(?![A-Za-z])", re.I)
CODES = set("USD EUR GBP JPY CHF CAD AUD NZD RUB UAH TRY BRL MXN ZAR INR SEK NOK DKK PLN HUF CZK SGD HKD CNH CNY USDT USDC BTC ETH LTC XRP DOGE SOL ADA DOT BNB XMR TRX EOS XLM TON".split())
INDICES = {"US30", "US100", "US500", "DE30", "UK100", "JP225", "DAX30", "GER30"}
STOCK_RX = re.compile(r"#([A-Za-z]{1,6})(?![A-Za-z])", re.I)
ANYPAIR_RX = re.compile(r"(?<![A-Za-z0-9])([A-Z]{2,6})\s*/\s*([A-Z]{2,6})(?![A-Za-z])", re.I)
SLASHLESS_RX = re.compile(r"(?<![A-Za-z0-9])([A-Z]{3})\s*([A-Z]{3})(?![A-Za-z])", re.I)
INDEX_RX = re.compile(r"(?<![A-Za-z0-9])(US30|US100|US500|DE30|UK100|JP225|DAX30|GER30)(?![A-Za-z0-9])", re.I)


def wide_pair(text: str):
    """Pair for non-standard card styles: no slash, index names, #STOCK tickers."""
    m = STOCK_RX.search(text)
    if m and DIR_WORD.search(text):
        return m.group(1).upper()
    for mm in ANYPAIR_RX.finditer(text):
        a, b = mm.group(1).upper(), mm.group(2).upper()
        if (a in CODES or a in INDICES) and (b in CODES or b in INDICES):
            return a + b
    for mm in SLASHLESS_RX.finditer(text):
        a, b = mm.group(1).upper(), mm.group(2).upper()
        if a in CODES and b in CODES:
            return a + b
    m = INDEX_RX.search(text)
    return m.group(1).upper() if m else None
OTC_RX = re.compile(r"OTC|ОТС", re.I)
SKIP_RX = re.compile(r"перекр|догон|martingale|\bx\d|итог|результат|\bwin\b|\bloss\b|плюс|минус|отч[её]т", re.I)
ENTRY_RX = re.compile(r"(?:время|вход|в|at|entry)\s*(\d{1,2}):(\d{2})", re.I)
CALL_WORDS = ("вверх", "выше", "call", "up", "buy", "покуп", "🔼", "⬆", "📈")
# Cyrillic «х» and «×» are used interchangeably with Latin «x» in the cards.
GOODTRADE_LIMIT_RX = re.compile(r"перекрыти[еяй][\s|:\-–—]+до\s*\d+(?:[.,]\d+)?\s*[xх×]", re.I)
STRUCTURED_SIGNAL_RX = re.compile(r"(?:валютн\w*\s+пар|направлени\w*|экспираци\w*)", re.I)


def quick_parse(text: str):
    """Deterministic fast path for plain and table-style signal cards."""
    if (len(text) > 200 and not STRUCTURED_SIGNAL_RX.search(text)) or (SKIP_RX.search(text) and not GOODTRADE_LIMIT_RX.search(text)):
        return None
    d = DIR_WORD.search(text)
    if not d:
        return None
    m = PAIR_RX.search(text)
    pair = (m.group(1) + m.group(2)).upper() if m else wide_pair(text)
    if not pair:
        return None
    w = d.group(1).lower()
    e = ENTRY_RX.search(text)
    return {"is_signal": True, "asset": pair, "otc": bool(OTC_RX.search(text)),
            "direction": "call" if w.startswith(CALL_WORDS) else "put", "expiry_seconds": expiry_from_text(text),
            "entry_time": f"{int(e.group(1)):02d}:{e.group(2)}" if e else None}


def _extract_json(text: str) -> dict:
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start:end + 1])


async def parse_signal(text: str, mem: dict = None) -> dict:
    """mem: per-channel AI memory (chmodel); when present the AI with that memory decides instead of the fast path."""
    q = quick_parse(text)
    if q and (not mem or not any(mem.get(k) for k in ("style", "rules", "examples")) or STRUCTURED_SIGNAL_RX.search(text)):
        return q
    import chmodel
    chat = LlmChat(
        api_key=llm_key(),
        session_id=f"parse-{uuid.uuid4()}",
        system_message=SYSTEM + chmodel.prompt_addon(mem),
    ).with_model(*model_for("openai", "gpt-5.4-mini"))
    raw = await chat.send_message(UserMessage(text=text[:3000]))
    data = _extract_json(raw)
    if data.get("is_overlap"):
        m = data.get("multiplier")
        return {"is_signal": False, "is_overlap": True, "multiplier": float(m) if m else None,
                "expiry_seconds": expiry_from_text(text)}
    has_core = data.get("asset") and data.get("direction") in ("call", "put")
    if not has_core or not (data.get("is_signal") or (not mem and (expiry_from_text(text) or DIR_WORD.search(text)))):
        return {"is_signal": False}
    asset = str(data["asset"]).upper().replace("/", "").replace(" ", "").replace("_OTC", "")
    return {
        "is_signal": True,
        "asset": asset,
        "otc": bool(data.get("otc")),
        "direction": data["direction"],
        "expiry_seconds": expiry_from_text(text) or (int(data["expiry_seconds"]) if data.get("expiry_seconds") else None),
        "entry_time": data.get("entry_time"),
    }
