"""PNG-картинки имитации (Pillow): таблица «Торговый сигнал» и скриншот терминала Pocket Option (M1, UTC+3).
Живёт в backend, чтобы сервер (корень сервиса /backend) рисовал их сам для tg_sim_loop; scripts/tg_sim/render.py — реэкспорт."""
import io
import os
import random
from datetime import datetime
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont

MSK = ZoneInfo("Europe/Moscow")
FONTS = ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans.ttf",
         "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf")
BOLD = ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf")


def _mpl(name: str) -> tuple:
    try:
        import matplotlib
        return (os.path.join(matplotlib.get_data_path(), "fonts", "ttf", name),)
    except Exception:  # noqa: BLE001 — matplotlib is only a font source here
        return ()


def font(size: int, bold: bool = False):
    # the server image has no system fonts; matplotlib ships DejaVu (with Cyrillic)
    for path in (BOLD + _mpl("DejaVuSans-Bold.ttf") if bold else ()) + FONTS + _mpl("DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    raise RuntimeError("Нужен TTF-шрифт с кириллицей (DejaVu/Liberation)")


def png(im: Image.Image) -> bytes:
    b = io.BytesIO()
    im.save(b, "PNG", optimize=True)
    return b.getvalue()


def card(pair: str, time_hm: str, direction: str, footer: str) -> bytes:
    """Same layout as the trader's «Торговый сигнал»: title, 5 label/value rows, the overlap rule below."""
    W, H = 900, 760
    im = Image.new("RGB", (W, H), "#17212b")
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((30, 30, W - 30, H - 30), 24, fill="#1f2c3a", outline="#2f4256", width=3)
    d.text((W // 2, 85), "Торговый сигнал", font=font(46, True), fill="#ffffff", anchor="mm")
    rows = [("Валютная пара", pair), ("Время", f"{time_hm} мск"), ("Направление", direction), ("Экспирация", "1 минута"), ("Перекрытия", "до 3х")]
    y = 140
    for i, (k, v) in enumerate(rows):
        d.rectangle((60, y, W - 60, y + 72), fill="#24364a" if i % 2 == 0 else "#1c2b3b")
        d.text((90, y + 36), k, font=font(32), fill="#9fb3c8", anchor="lm")
        color = "#2ecc71" if v == "покупка" else "#ff5c5c" if v == "продажа" else "#ffffff"
        d.text((W - 90, y + 36), v, font=font(34, True), fill=color, anchor="rm")
        y += 78
    words, line, lines = footer.split(), "", []
    f = font(26)
    for w in words:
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


def terminal(pair: str, clock_ts: float, seed: int = 0, trade: dict = None) -> bytes:
    """Pocket Option-like M1 chart. trade = {direction, stake, profit, closed, note} draws the open/closed deal and the red note."""
    rnd = random.Random(seed or int(clock_ts))
    W, H = 1280, 720
    im = Image.new("RGB", (W, H), "#1b1f2e")
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, W, 56), fill="#232838")
    d.text((24, 28), pair, font=font(28, True), fill="#ffffff", anchor="lm")
    d.text((260, 28), "+92%", font=font(26, True), fill="#2ecc71", anchor="lm")
    clock = datetime.fromtimestamp(clock_ts, MSK).strftime("%H:%M:%S")
    d.text((W - 330, 28), f"{clock} UTC+3", font=font(24), fill="#c8d0e0", anchor="lm")
    d.text((370, 28), "M1", font=font(24, True), fill="#f0b90b", anchor="lm")
    cx0, cx1, cy0, cy1 = 20, 980, 80, 690
    for gx in range(cx0, cx1, 80):
        d.line((gx, cy0, gx, cy1), fill="#262b3d")
    for gy in range(cy0, cy1, 60):
        d.line((cx0, gy, cx1, gy), fill="#262b3d")
    p, pts = 0.0, []
    for _ in range(46):
        o = p
        p += rnd.gauss(0, 1.0)
        pts.append((o, p, max(o, p) + abs(rnd.gauss(0, .5)), min(o, p) - abs(rnd.gauss(0, .5))))
    lo, hi = min(x[3] for x in pts), max(x[2] for x in pts)
    sy = lambda v: cy1 - 30 - (v - lo) / (hi - lo + 1e-9) * (cy1 - cy0 - 80)  # noqa: E731
    for i, (o, c, h, low) in enumerate(pts):
        x = cx0 + 20 + i * 20
        col = "#2ecc71" if c >= o else "#ff5c5c"
        d.line((x, sy(h), x, sy(low)), fill=col, width=2)
        d.rectangle((x - 6, min(sy(o), sy(c)), x + 6, max(sy(o), sy(c)) + 1), fill=col)
    last_y = sy(pts[-1][1])
    d.line((cx0, last_y, cx1, last_y), fill="#5b8def", width=1)
    px0 = 1000
    d.rectangle((px0, 56, W, H), fill="#20263a")
    d.text((px0 + 20, 90), "Время", font=font(22), fill="#8a93a8")
    d.text((px0 + 20, 120), "00:01:00", font=font(30, True), fill="#ffffff")
    stake = (trade or {}).get("stake") or 5000
    d.text((px0 + 20, 180), "Сумма", font=font(22), fill="#8a93a8")
    d.text((px0 + 20, 210), f"{stake:,.0f}".replace(",", ","), font=font(30, True), fill="#ffffff")
    d.text((px0 + 20, 270), "Выплата", font=font(22), fill="#8a93a8")
    d.text((px0 + 20, 300), f"{stake * 1.92:,.0f} ₽", font=font(28, True), fill="#2ecc71")
    d.rounded_rectangle((px0 + 20, 370, W - 20, 440), 10, fill="#2ebd59")
    d.text(((px0 + W) // 2, 405), "КУПИТЬ", font=font(28, True), fill="#ffffff", anchor="mm")
    d.rounded_rectangle((px0 + 20, 460, W - 20, 530), 10, fill="#e5484d")
    d.text(((px0 + W) // 2, 495), "ПРОДАТЬ", font=font(28, True), fill="#ffffff", anchor="mm")
    if trade:
        up = trade["direction"] == "call"
        arrow = "▲" if up else "▼"
        col = "#2ecc71" if up else "#ff5c5c"
        mx = cx1 - 60
        d.rounded_rectangle((mx - 150, last_y - 26, mx + 40, last_y + 26), 8, fill=col)
        d.text((mx - 55, last_y), f"{arrow} {stake:,.0f} ₽", font=font(24, True), fill="#ffffff", anchor="mm")
        if trade.get("profit"):
            d.text((px0 + 20, 570), "Прибыль", font=font(22), fill="#8a93a8")
            d.text((px0 + 20, 600), f"+{trade['profit']:,.0f} ₽", font=font(30, True), fill="#2ecc71")
        if trade.get("note"):
            d.text((60, 110), trade["note"], font=font(44, True), fill="#ff2d2d")
            d.line((60, 165, 60 + d.textlength(trade["note"], font=font(44, True)), 168), fill="#ff2d2d", width=4)
    return png(im)


def image_for(spec: dict, footer: str, seed: int) -> bytes:
    if spec["type"] == "card":
        return card(spec["pair"], spec["time"], spec["direction"], footer)
    trade = {k: spec[k] for k in ("direction", "stake", "profit", "closed", "note") if k in spec} if spec["type"] == "trade" else None
    return terminal(spec["pair"], spec["clock"], seed, trade)
