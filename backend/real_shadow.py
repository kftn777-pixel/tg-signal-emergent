"""REAL-виртуальная сверка: ставка считается по стратегии DEMO (по умолчанию) или по выбранной стратегии.

Раньше REAL-сверка всегда играла фиксированной суммой, поэтому при DEMO на проценте или мартингейле результаты
расходились. Теперь у неё свой виртуальный счёт (баланс и шаг мартингейла), а ставка считается тем же calc_amount,
что и у DEMO. Подключается из focus.py: engine.py и server.py не меняются."""
import asyncio
import logging
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

import result_guard
from auth import get_current_user
from db import db, get_settings, update_settings, iso, STRATEGIES

log = logging.getLogger("real_shadow")
router = APIRouter(prefix="/api/real-shadow")
CHOICES = ["demo"] + STRATEGIES
MAX_CORR_S = 300          # коррекция точки входа: от -300 до +300 секунд
MAX_BALANCE = 1_000_000_000.0


def is_martingale(st: str) -> bool:
    return st.endswith("_martingale") or st == "martingale"


def effective_strategy(s: dict) -> str:
    """Стратегия REAL-сверки: «demo» = та же, что торгует DEMO-счёт (settings.strategy)."""
    c = s.get("real_shadow_strategy") or "demo"
    return c if c in STRATEGIES else s.get("strategy") if s.get("strategy") in STRATEGIES else "fixed"


async def get_account(uid: str, s: dict) -> dict:
    """Виртуальный REAL-счёт; сбрасывается вместе с кнопкой «Сброс» демо-счетов."""
    reset = s.get("virtual_reset_at")
    doc = await db.real_shadow_accounts.find_one({"user_id": uid}, {"_id": 0})
    if not doc or doc.get("reset_at") != reset:
        doc = {"user_id": uid, "balance": float(s.get("real_shadow_start_balance") or s["virtual_start_balance"]), "mg_step": 0, "reset_at": reset}
        await db.real_shadow_accounts.replace_one({"user_id": uid}, doc, upsert=True)
    return doc


async def stake(uid: str, ctx: dict, p: dict, s: dict, acc: dict, engine) -> float:
    if p.get("manual_amount"):
        return round(min(p["manual_amount"], acc["balance"]), 2)
    if p.get("overlap"):
        base = round(min(engine.calc_amount(effective_strategy(s), s, acc["balance"], 0) * ctx["mult"], acc["balance"]), 2)
        return await engine.overlap_amount(uid, p, "virtual", engine.REAL_SHADOW_STRATEGY, acc["balance"], base, s.get("draw_policy")) or 0
    st = effective_strategy(s)
    # Goodtrade/twin series leg: the series chain is the stake source — a new trade always at the base stake (step 0)
    step = 0 if p.get("session") else acc["mg_step"]
    return round(min(engine.calc_amount(st, s, acc["balance"], step) * ctx["mult"], acc["balance"]), 2)


def clamp_correction(v) -> float:
    try:
        return max(-float(MAX_CORR_S), min(float(MAX_CORR_S), round(float(v), 1)))
    except (TypeError, ValueError):
        return 0.0


def candle_open_at(cs: dict, ts: float):
    """Цена открытия минутной свечи, в которую попадает момент ts. История PO даёт только минутные свечи,
    поэтому точка входа в прошлом определяется с точностью до минуты."""
    m = int(ts) - int(ts) % 60
    c = cs.get(m)
    return (c[0], m) if c else (None, m)


def tick_price_at(ticks, ts: float, tol: float = 5.0):
    """Цена тика, ближайшего к моменту ts (в пределах tol секунд). ticks: [(время, цена), ...], время в сек или мс."""
    best = None
    for t, p in ticks or []:
        sec = t / 1000 if t > 1e11 else float(t)
        d = abs(sec - ts)
        if d <= tol and (best is None or d < best[0]):
            best = (d, float(p))
    return best[1] if best else None


async def history_entry(uid: str, po_asset: str, ts: float):
    """(цена, источник) на момент ts. Сначала тики REAL-счёта Pocket Option (точность до секунды, окно ~2 минуты назад),
    затем минутные свечи (точность до минуты), затем сохранённые свечи PO. Чужие источники цен не используются."""
    import recon
    from engine import prices
    real = next((m for m in prices.po_all(uid) if getattr(m, "account", None) == "real"), None)
    m0 = int(ts) - int(ts) % 60
    cs = {}
    if real:
        try:
            ticks = await asyncio.wait_for(real.client.ticks(po_asset, 120), 8)
            p = tick_price_at(ticks, ts)
            if p is not None:
                return p, "тики pocket-real (до секунды)"
        except Exception as e:  # noqa: BLE001
            log.info("history_entry ticks %s: %s", po_asset, e)
        try:
            cs = await recon.candles(real, po_asset, m0, m0 + 60)
        except Exception as e:  # noqa: BLE001
            log.info("history_entry real candles %s: %s", po_asset, e)
    price, m = candle_open_at(cs, ts)
    if price is not None:
        return price, "свечи pocket-real (до минуты)"
    doc = await db.po_candles.find_one({"asset": po_asset, "ts": m}, {"_id": 0, "o": 1})
    return (doc["o"], "сохранённые свечи PO (до минуты)") if doc else (None, None)


async def auto_correction(uid: str, s: dict) -> float:
    """Авто: коррекция, при которой вход REAL-сверки ближе всего к входу DEMO.
    Берём средний лаг DEMO относительно сигнала по последним сделкам (delay.lag_s) и отрицаем его влияние:
    сверка стартует в той же секунде, что и DEMO, т.е. коррекция = +лаг DEMO. Если у DEMO лаг отрицателен — отрицательна и коррекция."""
    rows = await db.trades.find({"user_id": uid, "kind": "pocket", "account": "demo", "status": "closed", "delay.lag_s": {"$exists": True}},
                                {"_id": 0, "delay.lag_s": 1}).sort("closed_at", -1).limit(5).to_list(5)
    vals = [float(r["delay"]["lag_s"]) for r in rows if isinstance(r.get("delay", {}).get("lag_s"), (int, float))]
    return clamp_correction(sum(vals) / len(vals)) if vals else 0.0


async def effective_correction(uid: str, s: dict) -> float:
    if s.get("real_shadow_corr_auto"):
        return await auto_correction(uid, s)
    return clamp_correction(s.get("real_shadow_corr_s") or 0)


async def run_real_shadow(ctx: dict, p: dict, s: dict, delay_s: float):
    """delay_s — прежняя средняя задержка DEMO из engine (используется, пока коррекция не включена)."""
    import engine
    prices, po_for = engine.prices, engine.po_for
    uid = ctx["uid"]
    leg = ctx.get("leg_open") if p.get("session") else None
    corr = 0.0 if leg else await engine.virtual_correction_s(uid, ctx.get("ch"))
    wait = max(0.0, corr)
    if wait > 0:
        await asyncio.sleep(wait)
    po = po_for(uid)
    if not (po.connected and po.is_demo is False):
        # «DEMO + REAL одновременно»: ставки идут на DEMO, REAL отслеживается виртуально через соединение только для котировок
        import recon
        if not s.get("po_dual") or not await recon.real_feed(uid):
            return None
    t_open = time.time()
    entry_shift = 0.0
    open_p = src = None
    if corr < 0:
        # отрицательная коррекция: виртуально стартуем раньше — берём цену из истории свечей на момент (сейчас + коррекция)
        entry_ts = t_open + corr
        open_p, src = await history_entry(uid, p["po_asset"], entry_ts)
        if open_p is not None:
            entry_shift = corr
        else:
            log.info("нет исторической цены %s на %s — вход по текущей цене", p["po_asset"], int(entry_ts))
    applied = corr if corr >= 0 or entry_shift else 0.0
    if leg and leg.get("open_p") is not None:
        # series leg: the same instant and entry price as the virtual accounts (it used to start ~1 s later, at :00)
        t_open, open_p, src = leg["t_open"], leg["open_p"], leg["src"]
    if open_p is None:
        open_p, src = await prices.real_live_price(uid, p["po_asset"])
        if open_p is None:
            open_p, src = await prices.live_price(uid, p["po_asset"])
    if open_p is not None and not engine.po_family(src) and not engine.non_po_ok(s, p["po_asset"]):
        open_p = None  # an OTC pair is never priced by Yahoo
    if open_p is None:
        return None
    payout, pay_src = await prices.payout_now(uid, p["po_asset"])
    acc = await get_account(uid, s)
    amount = await stake(uid, ctx, p, s, acc, engine)
    if not amount or amount < 1:
        return None
    st = effective_strategy(s)
    mg = (int((p.get("overlap") or {}).get("depth") or 0) if p.get("session") else acc["mg_step"]) if is_martingale(st) else None
    t = {**engine.base_trade(ctx, p, "virtual", engine.REAL_SHADOW_STRATEGY, amount, mg),
         "shadow": True, "shadow_account": "real", "shadow_strategy": st, "shadow_delay_s": wait, "entry_correction_s": corr, "entry_correction_applied": applied, "entry_shift_s": entry_shift,
         "payout": payout, "payout_source": pay_src, "open_price": open_p,
         "close_price": None, "price_source": src, "open_price_source": src, "balance_after": None}
    if leg:
        from datetime import datetime, timezone
        t["opened_at"] = datetime.fromtimestamp(t_open, timezone.utc).isoformat()
    await db.trades.insert_one(dict(t))
    if leg:
        await asyncio.sleep(max(0.0, t_open + p["expiry_seconds"] - time.time()))
    else:
        await asyncio.sleep(max(0.0, p["expiry_seconds"] + entry_shift))  # стартовали раньше на |shift| — и закрываемся раньше
    dec = await engine.leg_decision(ctx["sig_id"]) if leg else None
    decided = engine.decided_settlement(dec, open_p, src)
    close_p = close_src = None
    if decided:
        # the result the series decided with (same PO price): a WIN here is never followed by an overlap
        open_p, close_p, _ = decided
        close_src = f"{dec['decision_source']} · решение серии"
    if close_p is None:
        close_p, close_src = await prices.real_live_price(uid, p["po_asset"])
    if close_p is None:
        close_p, close_src = await prices.live_price(uid, p["po_asset"])
    if close_p is None:
        _, close_p, close_src = await engine.virtual_close(uid, p, t_open, open_p, src)
    if close_p is not None and not decided and not engine.po_family(close_src) and not engine.non_po_ok(s, p["po_asset"]):
        close_p = None
    if close_p is None:
        await db.trades.update_one({"id": t["id"]}, {"$set": {"status": "error", "closed_at": iso(), "error": "нет цены закрытия REAL-счёта"}})
        return None
    res = decided[2] if decided and t["direction"] == dec.get("decision_direction") else engine.outcome(t["direction"], open_p, close_p)
    res = result_guard.checked(t, open_p, close_p, res, "run_real_shadow")
    profit = result_guard.profit_for(t["amount"], payout, res)
    upd = {"$inc": {"balance": profit}}
    if p.get("session"):
        pass  # series legs: the stake comes from the series chain, the account's martingale step is not touched
    elif not t["overlap"]:
        cur = await db.real_shadow_accounts.find_one({"user_id": uid}, {"_id": 0}) or acc
        upd["$set"] = {"mg_step": engine.next_mg_step(cur["mg_step"], res, s["mg_max_steps"], s.get("draw_policy"))}
    elif res == "win":
        upd["$set"] = {"mg_step": 0}
    after = await db.real_shadow_accounts.find_one_and_update({"user_id": uid}, upd, projection={"_id": 0}, return_document=True)
    await db.trades.update_one({"id": t["id"]}, {"$set": {
        "open_price": open_p, "close_price": close_p, "price_source": (f"вход: {src}; выход: {close_src}" if (entry_shift and close_src and close_src != src) else (close_src or src)),
        "open_price_source": src, "close_price_source": close_src or src,
        "status": "closed", "result": res, "profit": profit, "balance_after": round(after["balance"], 2) if after else None,
        "closed_at": iso(), **({k: v for k, v in dec.items() if k.startswith("decision_")} if decided else {})}})
    return None


def install() -> None:
    import engine
    engine.run_real_shadow = run_real_shadow  # run_virtual берёт её из глобалов engine при каждом вызове


def summarize(rows: list) -> dict:
    closed = [r for r in rows if r.get("status") == "closed"]
    wins = sum(1 for r in closed if r.get("result") == "win")
    losses = sum(1 for r in closed if r.get("result") == "loss")
    decided = wins + losses
    return {"trades": len(closed), "wins": wins, "losses": losses,
            "winrate": round(wins / decided * 100, 1) if decided else 0.0,
            "profit": round(sum(r.get("profit") or 0 for r in closed), 2)}


class ChoiceIn(BaseModel):
    strategy: str


class ConfigIn(BaseModel):
    strategy: str | None = None
    balance: float | None = None            # начальный баланс виртуального REAL-счёта
    corr_on: bool | None = None             # коррекция точки виртуального входа
    corr_s: float | None = None             # секунды: <0 — стартуем раньше (историческая цена), >0 — позже
    corr_auto: bool | None = None           # авто: стремиться к точке входа DEMO


def _payload(s: dict, acc: dict) -> dict:
    return {"choice": s.get("real_shadow_strategy") or "demo", "effective": effective_strategy(s), "demo_strategy": s.get("strategy"),
            "choices": CHOICES, "balance": round(acc["balance"], 2), "mg_step": acc["mg_step"],
            "start_balance": float(s.get("real_shadow_start_balance") or s["virtual_start_balance"]),
            "corr_on": bool(s.get("real_shadow_corr_on")), "corr_s": clamp_correction(s.get("real_shadow_corr_s") or 0),
            "corr_auto": bool(s.get("real_shadow_corr_auto")), "corr_limit": MAX_CORR_S}


@router.get("")
async def current(u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    s = await get_settings(uid)
    return _payload(s, await get_account(uid, s))


@router.put("")
async def configure(body: ConfigIn, u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    upd = {}
    if body.strategy is not None:
        if body.strategy not in CHOICES:
            raise HTTPException(400, "Неизвестная стратегия")
        upd["real_shadow_strategy"] = body.strategy
    if body.balance is not None:
        if not (1 <= body.balance <= MAX_BALANCE):
            raise HTTPException(400, "Баланс должен быть от 1 до 1 000 000 000")
        upd["real_shadow_start_balance"] = round(float(body.balance), 2)
    if body.corr_on is not None:
        upd["real_shadow_corr_on"] = bool(body.corr_on)
    if body.corr_s is not None:
        upd["real_shadow_corr_s"] = clamp_correction(body.corr_s)
    if body.corr_auto is not None:
        upd["real_shadow_corr_auto"] = bool(body.corr_auto)
    if upd:
        await update_settings(uid, upd)
    if "real_shadow_strategy" in upd:
        await db.real_shadow_accounts.update_one({"user_id": uid}, {"$set": {"mg_step": 0}})
    if "real_shadow_start_balance" in upd:      # новый стартовый баланс: счёт начинается заново с него
        await db.real_shadow_accounts.update_one({"user_id": uid}, {"$set": {"balance": upd["real_shadow_start_balance"], "mg_step": 0}}, upsert=True)
    return await current(u)


@router.get("/channels")
async def by_channel(u: dict = Depends(get_current_user)):
    """По каналам: DEMO-счёт Pocket Option, REAL виртуальный (сверка) и REAL (живые деньги)."""
    from engine import REAL_SHADOW_STRATEGY
    uid = u["user_id"]
    rows = await db.trades.find({"user_id": uid, "$or": [{"kind": "pocket"}, {"kind": "virtual", "strategy": REAL_SHADOW_STRATEGY}]},
                                {"_id": 0, "channel_id": 1, "kind": 1, "account": 1, "status": 1, "result": 1, "profit": 1}).to_list(20000)
    out = {}
    for r in rows:
        k = r.get("channel_id")
        o = out.setdefault(k, {"shadow": [], "demo": [], "real": []})
        if r["kind"] == "virtual":
            o["shadow"].append(r)
        elif r.get("account") == "real":
            o["real"].append(r)
        else:
            o["demo"].append(r)
    return [{"channel_id": k, **{n: summarize(v) for n, v in o.items()}} for k, o in out.items()]
