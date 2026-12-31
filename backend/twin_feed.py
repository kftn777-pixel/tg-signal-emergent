"""Лента двойника ALEXGOODTRADE: сообщения сессии в стиле GOODTRADE СИГНАЛЫ (только отображение, симуляция).

Типы и порядок как у трейдера (docs/alex_twin/goodtrade_stats.md, tg_sim_plan): анонс «В этом HH:MM мск проведем торговую
сессию…» → подпись пары + скрин терминала (~65 с до входа) → таблица «Торговый сигнал» (38–46 с до входа) → план «Если
сделка зайдёт… если сделка не зайдёт, в HH:MM перекрытие…» (≈20–35 с после открытия свечи, ответом на прошлое сообщение) →
скрины «С первого раза» / «Первое перекрытие»… (10–15 с после закрытия) / «Минус» → «Закончим на сегодня, взяли N из M».

Запись в db.signals: channel_id twin_alex, source twin, status ignored, ignore_for_ingest True, own_virtual_only True,
simulation True — ни парсер Goodtrade, ни движок её не исполняют (сделки двойника создаёт только twin_minute). Telegram
не используется. Решения двойника не зависят от задержек ленты: публикация идёт отдельными задачами."""
import asyncio
import io
import logging
import random
import time
import uuid
from datetime import datetime, timedelta

from bson import Binary
from PIL import Image, ImageDraw, ImageFont

from db import db, iso

log = logging.getLogger("twin_feed")
TWIN_ID = "twin_alex"
TITLE = "ALEXGOODTRADE (двойник)"
NOUN = {"call": "покупка", "put": "продажа"}
ACC = {"call": "покупку", "put": "продажу"}
STAGE = {0: "С первого раза", 1: "Первое перекрытие", 2: "Второе перекрытие", 3: "Третье перекрытие"}
GEN = {1: "одной", 2: "двух", 3: "трёх", 4: "четырёх", 5: "пяти", 6: "шести", 7: "семи", 8: "восьми", 9: "девяти", 10: "десяти"}
NUM = {1: "одну", 2: "две", 3: "три", 4: "четыре", 5: "пять", 6: "шесть", 7: "семь", 8: "восемь", 9: "девять", 10: "десять"}
FONTS = ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans.ttf",
         "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf")
BOLD = ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf")
_tasks: set = set()


def _spawn(coro):
    t = asyncio.ensure_future(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
    return t


def pair_label(pair: str) -> str:
    a = pair.replace("_otc", "").upper()
    return f"{a[:3]}/{a[3:]} OTC"


# ── texts (phrases and their shares from the real corpus; tg_sim_plan keeps the same templates) ─────────────────────

def announce_text(hm: str) -> str:
    import tg_sim_plan
    return tg_sim_plan.ANNOUNCE.format(hm=hm)


def plan_text(direction: str, depth: int, minute_hm: str, next_hm: str, first: bool, can_overlap: bool, rnd: random.Random) -> str:
    win = rnd.choice([f"ещё раз продадим в {next_hm}", f"в {next_hm} ещё раз продадим"] if direction == "put" else
                     [f"в {next_hm} купим ещё раз", f"ещё раз купим в {next_hm}"])
    loss = f"в {next_hm} перекрытие {NOUN[direction]}" if can_overlap else "фиксируем убыток и останавливаем торговлю"
    tail = f"если сделка зайдёт, {win}, если сделка не зайдёт, {loss}"
    if first:
        return "Если" + tail[4:]
    head = f"{'В ' if rnd.random() < 0.55 else ''}{minute_hm} открыл{'и' if rnd.random() < 0.6 else ''} " + \
           (f"перекрытие {NOUN[direction]}" if depth else ACC[direction])
    return f"{head}, {tail}"


def final_text(won: int, total: int, first: int, lost: bool) -> str:
    if lost:
        return "Минус. Зафиксировали убыток, стоп торговля"
    n, m = NUM.get(won, str(won)), GEN.get(total, str(total))
    extra = f", {NUM.get(first, str(first))} забрали чистым" if 0 < first < won else ""
    return f"Закончим на сегодня, взяли {n} из {m}{extra}\n\nКто заработал ставим 👍🏻"


# ── images (Pillow, dark terminal theme; same layout as scripts/tg_sim/render.py) ───────────────────────────────────

def font(size: int, bold: bool = False):
    for p in (BOLD if bold else FONTS):
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    return ImageFont.load_default()


def png(im: Image.Image) -> bytes:
    b = io.BytesIO()
    im.save(b, "PNG", optimize=True)
    return b.getvalue()


def card(pair: str, time_hm: str, direction: str, mult: float, max_overlaps: int) -> bytes:
    W, H = 900, 760
    im = Image.new("RGB", (W, H), "#17212b")
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((30, 30, W - 30, H - 30), 24, fill="#1f2c3a", outline="#2f4256", width=3)
    d.text((W // 2, 85), "Торговый сигнал", font=font(46, True), fill="#ffffff", anchor="mm")
    rows = [("Валютная пара", pair_label(pair)), ("Время", f"{time_hm} мск"), ("Направление", NOUN[direction]),
            ("Экспирация", "1 минута"), ("Перекрытия", f"до {max_overlaps}х")]
    y = 140
    for i, (k, v) in enumerate(rows):
        d.rectangle((60, y, W - 60, y + 72), fill="#24364a" if i % 2 == 0 else "#1c2b3b")
        d.text((90, y + 36), k, font=font(32), fill="#9fb3c8", anchor="lm")
        color = "#2ecc71" if v == "покупка" else "#ff5c5c" if v == "продажа" else "#ffffff"
        d.text((W - 90, y + 36), v, font=font(34, True), fill=color, anchor="rm")
        y += 78
    footer = ("Перекрытие всегда открывается с открытием новой минутной свечи, только в случае отрицательного результата "
              f"первоначальной сделки, сумма первоначальной сделки умножается на {mult:g}")
    f = font(26)
    line, lines = "", []
    for w in footer.split():
        test = (line + " " + w).strip()
        if d.textlength(test, font=f) > W - 140:
            lines.append(line)
            line = w
        else:
            line = test
    lines.append(line)
    y += 20
    for ln in lines:
        d.text((70, y), ln, font=f, fill="#d0d8e0")
        y += 36
    return png(im)


def terminal(pair: str, candles: list, clock: str, levels: list | None = None, trade: dict | None = None) -> bytes:
    """Pocket Option-like screen from real PO candles: pair, M1, clock UTC+3, grid, the twin's levels, stake panel."""
    W, H = 1280, 720
    im = Image.new("RGB", (W, H), "#1b1f2e")
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, W, 56), fill="#232838")
    d.text((24, 28), pair_label(pair), font=font(28, True), fill="#ffffff", anchor="lm")
    d.text((260, 28), "+92%", font=font(26, True), fill="#2ecc71", anchor="lm")
    d.text((370, 28), "M1", font=font(24, True), fill="#f0b90b", anchor="lm")
    d.text((W - 330, 28), f"{clock} UTC+3", font=font(24), fill="#c8d0e0", anchor="lm")
    cx0, cx1, cy0, cy1 = 20, 980, 70, 700
    for gx in range(cx0, cx1, 80):
        d.line((gx, cy0, gx, cy1), fill="#262b3d")
    for gy in range(cy0, cy1, 70):
        d.line((cx0, gy, cx1, gy), fill="#262b3d")
    cs = candles[-60:]
    if cs:
        lo = min(c["l"] for c in cs)
        hi = max(c["h"] for c in cs)
        sy = lambda v: cy1 - 30 - (v - lo) / (hi - lo + 1e-12) * (cy1 - cy0 - 80)  # noqa: E731
        for lv in levels or []:
            if lo <= lv <= hi:
                d.line((cx0, sy(lv), cx1, sy(lv)), fill="#3fa34d", width=2)
        step = (cx1 - cx0 - 40) / max(1, len(cs))
        for k, c in enumerate(cs):
            x = cx0 + 20 + k * step + step / 2
            col = "#2ecc71" if c["c"] >= c["o"] else "#ff5c5c"
            d.line((x, sy(c["h"]), x, sy(c["l"])), fill=col, width=2)
            d.rectangle((x - max(2, step * 0.3), min(sy(c["o"]), sy(c["c"])), x + max(2, step * 0.3), max(sy(c["o"]), sy(c["c"])) + 1), fill=col)
        last_y = sy(cs[-1]["c"])
        d.line((cx0, last_y, cx1, last_y), fill="#5b8def", width=1)
    px0 = 1000
    d.rectangle((px0, 56, W, H), fill="#20263a")
    d.text((px0 + 20, 90), "Время", font=font(22), fill="#8a93a8")
    d.text((px0 + 20, 120), "00:01:00", font=font(30, True), fill="#ffffff")
    d.rounded_rectangle((px0 + 20, 370, W - 20, 440), 10, fill="#2ebd59")
    d.text(((px0 + W) // 2, 405), "КУПИТЬ", font=font(28, True), fill="#ffffff", anchor="mm")
    d.rounded_rectangle((px0 + 20, 460, W - 20, 530), 10, fill="#e5484d")
    d.text(((px0 + W) // 2, 495), "ПРОДАТЬ", font=font(28, True), fill="#ffffff", anchor="mm")
    if trade:
        d.text((60, 110), trade["note"], font=font(40, True), fill="#ff2d2d" if trade.get("lost") else "#2ecc71")
        d.text((px0 + 20, 570), "Ставка", font=font(22), fill="#8a93a8")
        d.text((px0 + 20, 600), f"×{trade.get('stake_x', 1):g} базы", font=font(30, True), fill="#ffffff")
    d.text((W - 20, H - 18), "симуляция двойника", font=font(18), fill="#59607a", anchor="rs")
    return png(im)


# ── publishing ───────────────────────────────────────────────────────────────────────────────────────────────────

async def publish(uid: str, kind: str, text: str, session_id: str, image: bytes | None = None, reply_to: str | None = None,
                  extra: dict | None = None) -> str:
    fid = str(uuid.uuid4())
    image_id = None
    if image:
        image_id = fid
        await db.twin_feed_images.insert_one({"_id": fid, "user_id": uid, "png": Binary(image), "at": iso()})
    await db.signals.insert_one({
        "id": fid, "user_id": uid, "text": text, "channel": TITLE, "channel_id": TWIN_ID, "source": "twin", "origin": "twin_feed",
        "received_at": iso(), "status": "ignored", "note": f"Двойник (симуляция): {kind} — только отображение, сделок по этой записи нет",
        "own_virtual_only": True, "ignore_for_ingest": True, "simulation": True, "reply_to_feed": reply_to,
        "image_url": f"/api/twin-alex/feed/image/{fid}" if image_id else None,
        "twin_feed": {"kind": kind, "session_id": session_id, "image_id": image_id, **(extra or {})}})
    return fid


async def later(at: float, coro_fn) -> None:
    """Run coro_fn() at unix time `at` (never blocks the twin's decisions)."""
    await asyncio.sleep(max(0.0, at - time.time()))
    try:
        await coro_fn()
    except Exception as e:  # noqa: BLE001 — the feed is display only
        log.warning("twin feed: %s", type(e).__name__)


def schedule(at: float, coro_fn):
    return _spawn(later(at, coro_fn))


def hm(ts: float, tz) -> str:
    return datetime.fromtimestamp(ts, tz).strftime("%H:%M")


def next_hm(ts: float, tz) -> str:
    return (datetime.fromtimestamp(ts, tz) + timedelta(minutes=1)).strftime("%H:%M")
