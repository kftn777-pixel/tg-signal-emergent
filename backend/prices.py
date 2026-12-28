import asyncio
import logging
import time

import httpx

log = logging.getLogger("prices")

CRYPTO = {"BTC", "ETH", "LTC", "XRP", "SOL", "DOGE", "BNB", "ADA", "DOT", "TRX", "LINK", "AVAX", "MATIC", "TON", "BCH", "DASH"}


FUTURES = {"XAUUSD": "GC=F", "XAGUSD": "SI=F", "UKBRENT": "BZ=F", "USCRUDE": "CL=F", "XNGUSD": "NG=F", "XPTUSD": "PL=F", "XPDUSD": "PA=F"}


INDICES = {"SP500": "^GSPC", "NASUSD": "^NDX", "DJI30": "^DJI", "D30EUR": "^GDAXI", "100GBP": "^FTSE", "JPN225": "^N225",
           "AUS200": "^AXJO", "F40EUR": "^FCHI", "E50EUR": "^STOXX50E", "E35EUR": "^IBEX", "CAC40": "^FCHI"}
FX = {"EUR", "USD", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD", "CNH", "SGD", "HKD", "NOK", "SEK", "ZAR", "MXN", "PLN", "RUB", "INR",
      "BRL", "AED", "SAR", "QAR", "KES", "EGP", "NGN", "UAH", "THB", "IDR", "MYR", "PHP", "VND", "LBP", "JOD", "OMR", "BHD", "TND",
      "DZD", "CLP", "ARS", "HUF", "CZK", "DKK", "BDT", "PKR", "YER", "TRY", "MAD", "COP", "CNY"}


def category(asset: str) -> str:
    a = asset.replace("_otc", "").upper()
    if a in FUTURES:
        return "commodities"
    if a in INDICES:
        return "indices"
    if a.endswith("USD") and a[:-3] in CRYPTO:
        return "crypto"
    if len(a) == 6 and a[:3] in FX and a[3:] in FX:
        return "forex"
    return "stocks"


def yahoo_symbol(asset: str) -> str:
    if asset in FUTURES:
        return FUTURES[asset]
    if asset in INDICES:
        return INDICES[asset]
    if asset.startswith("#"):
        return asset[1:]
    base = asset[:-3]
    if asset.endswith("USD") and base in CRYPTO:
        return f"{base}-USD"
    if len(asset) == 6 and asset.isalpha():
        return f"{asset}=X"
    return asset


async def market_price(asset: str):
    base = asset[:-3]
    async with httpx.AsyncClient(timeout=10, headers={"User-Agent": "Mozilla/5.0"}) as c:
        if asset.endswith("USD") and base in CRYPTO:
            r = await c.get(f"https://api.coinbase.com/v2/prices/{base}-USD/spot")
            if r.status_code == 200:
                return float(r.json()["data"]["amount"]), "coinbase"
        r = await c.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol(asset)}?interval=1m&range=1d")
        r.raise_for_status()
        return float(r.json()["chart"]["result"][0]["meta"]["regularMarketPrice"]), "yahoo"


async def get_price(po, po_asset: str, plain_asset: str):
    """Returns (price, source)."""
    if po.connected and getattr(po, "responsive", lambda: True)():
        try:
            p = await po.last_price(po_asset)
            if p:
                return p, "pocket"
        except Exception as e:
            log.warning("PO price failed %s: %s", po_asset, e)
    try:
        return await market_price(plain_asset)
    except Exception as e:
        log.warning("market price failed %s: %s", plain_asset, e)
        return None, None


async def get_payout(po, po_asset: str, default: int) -> int:
    if po.connected:
        try:
            p = await po.payout(po_asset)
            if p:
                return int(p)
        except Exception:
            pass
    return default


STALE_PAYOUT = 70
PAY_TTL = 600
_PAY: dict = {}


def po_all(uid: str) -> list:
    """Every Pocket Option connection of the user that is up right now: main, REAL candle feed, bound accounts."""
    from hub import po_for
    import poaccounts
    import recon
    out = [po_for(uid), recon._real.get(uid)] + [m for (u, _), m in poaccounts._mgr.items() if u == uid]
    seen, res = set(), []
    for m in out:
        if m and m.connected and id(m) not in seen:
            seen.add(id(m))
            res.append(m)
    return sorted(res, key=lambda m: m.account != "real")


def _src(m) -> str:
    return "pocket-real" if m.account == "real" else "pocket-demo"


async def live_price(uid: str, po_asset: str):
    for m in po_all(uid):
        try:
            p = await m.last_price(po_asset)
            if p:
                return p, _src(m)
        except Exception as e:
            log.info("PO price %s: %s", po_asset, e)
    return None, None


async def demo_live_price(uid: str, po_asset: str, max_age_s: float = 3, at: float | None = None):
    """Fresh DEMO tick only; a connected REAL socket is never the primary plan quote."""
    return await _account_tick(uid, po_asset, "demo", max_age_s, at)


async def _account_tick(uid: str, po_asset: str, account: str, max_age_s: float, at: float | None):
    for m in po_all(uid):
        if m.account != account or not getattr(m, "responsive", lambda: True)():
            continue
        try:
            ticks = await m.client.ticks(po_asset, 15)
            if ticks and at is not None and 0 <= at - float(ticks[-1][0]) <= max_age_s:
                return float(ticks[-1][1]), _src(m)
            if ticks and at is None and 0 <= time.time() - float(ticks[-1][0]) <= max_age_s:
                return float(ticks[-1][1]), _src(m)
        except Exception as e:
            log.info("%s tick %s: %s", account, po_asset, e)
    return None, None


async def real_live_price(uid: str, po_asset: str, max_age_s: float | None = None, at: float | None = None):
    """Live quote strictly from REAL; decision/entry callers may require a recent tick."""
    if max_age_s is not None:
        return await _account_tick(uid, po_asset, "real", max_age_s, at)
    for m in po_all(uid):
        if m.account != "real":
            continue
        try:
            p = await m.last_price(po_asset)
            if p:
                return p, "pocket-real"
        except Exception as e:
            log.info("REAL PO price %s: %s", po_asset, e)
    return None, None


async def real_history_close(uid: str, po_asset: str, start: int, expiry: int):
    """Candle result fetched through REAL only; never falls back to DEMO or market data."""
    import recon
    real = next((m for m in po_all(uid) if m.account == "real"), None)
    if not real:
        return None, None, None
    try:
        cs = await recon.candles(real, po_asset, start, start + max(60, expiry))
        result, open_p, close_p = recon.candle_result(cs, "call", start, expiry)
        return open_p, close_p, "свечи pocket-real" if result else None
    except Exception as e:
        log.info("REAL candle close %s: %s", po_asset, e)
        return None, None, None


async def payout_now(uid: str, po_asset: str):
    """Live payout from any connected PO account; last known if ≤10 min old; otherwise stale → 70%."""
    for m in po_all(uid):
        try:
            p = await asyncio.wait_for(m.payout(po_asset), 6)
            if p:
                _PAY[po_asset] = (int(p), time.time(), _src(m))
                return int(p), _src(m)
        except Exception:
            pass
    c = _PAY.get(po_asset)
    if c and time.time() - c[1] <= PAY_TTL:
        return c[0], f"{c[2]} ({int((time.time() - c[1]) // 60)} мин назад)"
    return STALE_PAYOUT, "выплата устарела → 70%"


async def history_close(uid: str, po_asset: str, start: int, expiry: int):
    """Open/close of the trade window from PO candle history (live PO if any, else saved candles)."""
    import recon
    from db import db
    t1 = start + max(60, expiry) - 60
    pos = po_all(uid)
    if pos:
        try:
            cs = await recon.candles(pos[0], po_asset, start, t1)
            res = recon.candle_result(cs, "call", start, expiry)
            if res[1] is not None:
                return res[1], res[2], f"свечи {_src(pos[0])}"
        except Exception as e:
            log.info("history close %s: %s", po_asset, e)
    cs = {c["ts"]: (c["o"], c["c"]) async for c in db.po_candles.find({"asset": po_asset, "ts": {"$gte": start, "$lte": t1}}, {"_id": 0})}
    res = recon.candle_result(cs, "call", start, expiry)
    return (res[1], res[2], "сохранённые свечи PO") if res[1] is not None else (None, None, None)
