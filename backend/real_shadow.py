"""REAL-виртуальная сверка: ставка считается по стратегии DEMO (по умолчанию) или по выбранной стратегии.

Раньше REAL-сверка всегда играла фиксированной суммой, поэтому при DEMO на проценте или мартингейле результаты
расходились. Теперь у неё свой виртуальный счёт (баланс и шаг мартингейла), а ставка считается тем же calc_amount,
что и у DEMO. Подключается из focus.py: engine.py и server.py не меняются."""
import asyncio
import logging
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import get_current_user
from db import db, get_settings, update_settings, iso, STRATEGIES

log = logging.getLogger("real_shadow")
router = APIRouter(prefix="/api/real-shadow")
CHOICES = ["demo"] + STRATEGIES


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
        doc = {"user_id": uid, "balance": float(s["virtual_start_balance"]), "mg_step": 0, "reset_at": reset}
        await db.real_shadow_accounts.replace_one({"user_id": uid}, doc, upsert=True)
    return doc


async def stake(uid: str, ctx: dict, p: dict, s: dict, acc: dict, engine) -> float:
    if p.get("manual_amount"):
        return round(min(p["manual_amount"], acc["balance"]), 2)
    if p.get("overlap"):
        return await engine.overlap_amount(uid, p, "virtual", engine.REAL_SHADOW_STRATEGY, acc["balance"]) or 0
    st = effective_strategy(s)
    return round(min(engine.calc_amount(st, s, acc["balance"], acc["mg_step"]) * ctx["mult"], acc["balance"]), 2)


async def run_real_shadow(ctx: dict, p: dict, s: dict, delay_s: float):
    import engine
    prices, po_for = engine.prices, engine.po_for
    uid = ctx["uid"]
    if delay_s:
        await asyncio.sleep(delay_s)
    po = po_for(uid)
    if not (po.connected and po.is_demo is False):
        # «DEMO + REAL одновременно»: ставки идут на DEMO, REAL отслеживается виртуально через соединение только для котировок
        import recon
        if not s.get("po_dual") or not await recon.real_feed(uid):
            return None
    t_open = time.time()
    open_p, src = await prices.real_live_price(uid, p["po_asset"])
    if open_p is None:
        open_p, src = await prices.live_price(uid, p["po_asset"])
    if open_p is None:
        return None
    payout, pay_src = await prices.payout_now(uid, p["po_asset"])
    acc = await get_account(uid, s)
    amount = await stake(uid, ctx, p, s, acc, engine)
    if not amount or amount < 1:
        return None
    st = effective_strategy(s)
    t = {**engine.base_trade(ctx, p, "virtual", engine.REAL_SHADOW_STRATEGY, amount, acc["mg_step"] if is_martingale(st) else None),
         "shadow": True, "shadow_account": "real", "shadow_strategy": st, "shadow_delay_s": delay_s,
         "payout": payout, "payout_source": pay_src, "open_price": open_p,
         "close_price": None, "price_source": src, "balance_after": None}
    await db.trades.insert_one(dict(t))
    await asyncio.sleep(p["expiry_seconds"])
    close_p, close_src = await prices.real_live_price(uid, p["po_asset"])
    if close_p is None:
        close_p, close_src = await prices.live_price(uid, p["po_asset"])
    if close_p is None:
        _, close_p, close_src = await engine.virtual_close(uid, p, t_open, open_p, src)
    if close_p is None:
        await db.trades.update_one({"id": t["id"]}, {"$set": {"status": "error", "closed_at": iso(), "error": "нет цены закрытия REAL-счёта"}})
        return None
    res = engine.outcome(t["direction"], open_p, close_p)
    profit = round(t["amount"] * payout / 100, 2) if res == "win" else (-t["amount"] if res == "loss" else 0.0)
    upd = {"$inc": {"balance": profit}}
    if not t["overlap"]:
        cur = await db.real_shadow_accounts.find_one({"user_id": uid}, {"_id": 0}) or acc
        upd["$set"] = {"mg_step": engine.next_mg_step(cur["mg_step"], res, s["mg_max_steps"])}
    elif res == "win":
        upd["$set"] = {"mg_step": 0}
    after = await db.real_shadow_accounts.find_one_and_update({"user_id": uid}, upd, projection={"_id": 0}, return_document=True)
    await db.trades.update_one({"id": t["id"]}, {"$set": {
        "open_price": open_p, "close_price": close_p, "price_source": close_src or src,
        "status": "closed", "result": res, "profit": profit, "balance_after": round(after["balance"], 2) if after else None,
        "closed_at": iso()}})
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


@router.get("")
async def current(u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    s = await get_settings(uid)
    acc = await get_account(uid, s)
    return {"choice": s.get("real_shadow_strategy") or "demo", "effective": effective_strategy(s), "demo_strategy": s.get("strategy"),
            "choices": CHOICES, "balance": round(acc["balance"], 2), "mg_step": acc["mg_step"]}


@router.put("")
async def choose(body: ChoiceIn, u: dict = Depends(get_current_user)):
    if body.strategy not in CHOICES:
        raise HTTPException(400, "Неизвестная стратегия")
    uid = u["user_id"]
    await update_settings(uid, {"real_shadow_strategy": body.strategy})
    await db.real_shadow_accounts.update_one({"user_id": uid}, {"$set": {"mg_step": 0}})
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
