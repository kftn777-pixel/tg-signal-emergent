"""Virtual trades whose recorded result contradicts their own recorded prices: live guard + one-off admin repair.

GET  /api/admin/result-repair            — dry run: what would change (counts by user/strategy/channel/date/source, samples).
POST /api/admin/result-repair {"apply": true} — rewrites result/profit of those VIRTUAL rows from their prices, moves the
     virtual account balance (and balance_after of that account's later rows) by the profit difference and, for a row the old
     broker sync had rewritten, the account's martingale step. Without "apply": true the POST is a dry run as well.
Pocket Option deal rows (kind=pocket, DEMO/REAL) are never written. CLI: python -m result_repair [--user ID] [--apply].
"""
import logging
from collections import Counter, defaultdict
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel

import result_guard
from auth import require_admin
from db import db, get_settings, iso

log = logging.getLogger("result_repair")
router = APIRouter(prefix="/api/admin/result-repair", dependencies=[Depends(require_admin)])
SHADOW = "real_shadow"
FIELDS = {"_id": 0, "id": 1, "user_id": 1, "kind": 1, "status": 1, "strategy": 1, "shadow": 1, "channel": 1, "channel_id": 1, "asset": 1,
          "direction": 1, "amount": 1, "payout": 1, "open_price": 1, "close_price": 1, "result": 1, "profit": 1, "opened_at": 1,
          "closed_at": 1, "price_source": 1, "close_price_source": 1, "open_price_source": 1, "broker_synced": 1, "result_source": 1,
          "overlap": 1, "mg_step": 1, "series_leg": 1, "signal_id": 1, "balance_after": 1}


def _is_shadow(t: dict) -> bool:
    return bool(t.get("shadow")) or t.get("strategy") == SHADOW


def _account(t: dict):
    if _is_shadow(t):
        return db.real_shadow_accounts, {"user_id": t["user_id"]}
    return db.virtual_accounts, {"user_id": t["user_id"], "strategy": t["strategy"]}


def balance_followed(t: dict) -> bool:
    """Did the account balance take the recorded (wrong) profit? The old broker sync rewrote REAL-сверка rows without touching
    the REAL-сверка balance, so there the balance already holds the price result."""
    return not (_is_shadow(t) and t.get("broker_synced"))


def change_for(t: dict) -> Optional[dict]:
    want = result_guard.mismatch(t)
    if not want:
        return None
    profit = result_guard.profit_for(t.get("amount") or 0, t.get("payout"), want)
    delta = round(profit - float(t.get("profit") or 0), 2) if balance_followed(t) else 0.0
    return {"id": t["id"], "user_id": t.get("user_id"), "strategy": t.get("strategy"), "shadow": _is_shadow(t), "channel": t.get("channel"),
            "asset": t.get("asset"), "direction": t.get("direction"), "opened_at": t.get("opened_at"), "closed_at": t.get("closed_at"),
            "open_price": t.get("open_price"), "close_price": t.get("close_price"), "was": t.get("result"), "was_profit": t.get("profit"),
            "result": want, "profit": profit, "balance_delta": delta, "source": t.get("close_price_source") or t.get("price_source"),
            "broker_synced": bool(t.get("broker_synced")), "overlap": bool(t.get("overlap")), "mg_step": t.get("mg_step")}


async def fix_row(t: dict, where: str, extra: Optional[dict] = None) -> Optional[dict]:
    """Defensive check on a reconcile/update path: a closed virtual row whose result disagrees with its prices is recomputed from
    them (balance moved by the difference); `extra` fields are written either way."""
    fields = dict(extra or {})
    ch = change_for(t)
    if ch:
        log.warning("result guard %s: trade %s signal %s user %s %s %s %s→%s recorded %s, prices say %s — recomputed from prices",
                    where, t.get("id"), t.get("signal_id"), t.get("user_id"), t.get("strategy"), t.get("direction"),
                    t.get("open_price"), t.get("close_price"), t.get("result"), ch["result"])
        fields.update(result=ch["result"], profit=ch["profit"],
                      result_guard={"was": ch["was"], "was_profit": ch["was_profit"], "where": where, "at": iso()})
        if ch["balance_delta"]:
            coll, q = _account(t)
            await coll.update_one(q, {"$inc": {"balance": ch["balance_delta"]}})
            if t.get("balance_after") is not None:
                fields["balance_after"] = round(float(t["balance_after"]) + ch["balance_delta"], 2)
    if fields:
        await db.trades.update_one({"id": t["id"], "kind": "virtual"}, {"$set": fields})
    return ch


async def scan(user: Optional[str] = None, limit: int = 50000) -> list:
    q = {"kind": "virtual", "status": "closed", "open_price": {"$ne": None}, "close_price": {"$ne": None}}
    if user:
        q["user_id"] = user
    out = []
    async for t in db.trades.find(q, FIELDS).sort("opened_at", 1).limit(limit):
        ch = change_for(t)
        if ch:
            out.append(ch)
    return out


def report(changes: list, scanned_users: Optional[str] = None, samples: int = 50) -> dict:
    by = lambda f: dict(Counter(f(c) for c in changes).most_common())  # noqa: E731
    acc = defaultdict(float)
    for c in changes:
        acc[f"{c['user_id']}:{SHADOW if c['shadow'] else c['strategy']}"] += c["balance_delta"]
    return {"affected": len(changes), "user": scanned_users, "first_opened_at": changes[0]["opened_at"] if changes else None,
            "last_opened_at": changes[-1]["opened_at"] if changes else None,
            "by_user": by(lambda c: c["user_id"]), "by_strategy": by(lambda c: c["strategy"]), "by_channel": by(lambda c: c["channel"]),
            "by_date": by(lambda c: (c["opened_at"] or "")[:10]), "by_source": by(lambda c: c["source"]),
            "by_change": by(lambda c: f"{c['was']}→{c['result']}"), "broker_synced": sum(1 for c in changes if c["broker_synced"]),
            "balance_delta": {k: round(v, 2) for k, v in acc.items()}, "samples": changes[:samples]}


async def _later_balances(c: dict) -> None:
    q = {"user_id": c["user_id"], "kind": "virtual", "status": "closed", "closed_at": {"$gt": c["closed_at"] or ""},
         "balance_after": {"$ne": None}}
    q.update({"shadow": True} if c["shadow"] else {"strategy": c["strategy"], "shadow": {"$ne": True}})
    await db.trades.update_many(q, {"$inc": {"balance_after": c["balance_delta"]}})


async def _mg_step(c: dict) -> Optional[int]:
    """The old broker sync moved the account's martingale step from the wrong result: redo it when this row is still the latest."""
    if c["shadow"] or c["overlap"] or not c["broker_synced"] or c.get("mg_step") is None:
        return None
    last = await db.trades.find_one({"user_id": c["user_id"], "kind": "virtual", "strategy": c["strategy"], "status": "closed",
                                     "overlap": {"$ne": True}}, {"_id": 0, "id": 1}, sort=[("opened_at", -1)])
    if not last or last["id"] != c["id"]:
        return None
    import engine
    s = await get_settings(c["user_id"])
    step = engine.next_mg_step(int(c["mg_step"]), c["result"], s["mg_max_steps"])
    await db.virtual_accounts.update_one({"user_id": c["user_id"], "strategy": c["strategy"]}, {"$set": {"mg_step": step}})
    return step


async def apply(changes: list) -> list:
    done = []
    for c in changes:
        cur = await db.trades.find_one({"id": c["id"], "kind": "virtual"}, {"_id": 0, "result": 1, "balance_after": 1, "broker_synced": 1})
        if not cur or cur.get("result") != c["was"]:
            continue  # changed meanwhile
        fields = {"result": c["result"], "profit": c["profit"],
                  "result_repair": {"was": c["was"], "was_profit": c["was_profit"], "balance_delta": c["balance_delta"], "at": iso()}}
        if cur.get("broker_synced"):
            fields["broker_result"] = {"account": cur["broker_synced"].get("account"), "result": c["was"]}
        if c["balance_delta"]:
            if cur.get("balance_after") is not None:
                fields["balance_after"] = round(float(cur["balance_after"]) + c["balance_delta"], 2)
            coll, q = _account({"user_id": c["user_id"], "strategy": c["strategy"], "shadow": c["shadow"]})
            await coll.update_one(q, {"$inc": {"balance": c["balance_delta"]}})
            await _later_balances(c)
        await db.trades.update_one({"id": c["id"], "kind": "virtual"}, {"$set": fields})
        step = await _mg_step(c)
        done.append({**c, **({"mg_step_set": step} if step is not None else {})})
    return done


async def run(user: Optional[str] = None, do_apply: bool = False, ids: Optional[list] = None) -> dict:
    changes = await scan(user)
    if ids:
        changes = [c for c in changes if c["id"] in set(ids)]
    out = {"dry_run": not do_apply, **report(changes, user)}
    if do_apply:
        done = await apply(changes)
        out["applied"] = len(done)
        out["mg_steps_set"] = [{"user_id": c["user_id"], "strategy": c["strategy"], "mg_step": c["mg_step_set"]} for c in done if "mg_step_set" in c]
    return out


class RepairIn(BaseModel):
    apply: bool = False
    user: Optional[str] = None
    ids: Optional[list[str]] = None


@router.get("")
async def dry_run(user: Optional[str] = None):
    return await run(user)


@router.post("")
async def repair(body: RepairIn):
    return await run(body.user, bool(body.apply), body.ids)


if __name__ == "__main__":
    import argparse
    import asyncio
    import json
    ap = argparse.ArgumentParser(description="Recompute result/profit of VIRTUAL trades that contradict their own prices (dry run by default)")
    ap.add_argument("--user")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    print(json.dumps(asyncio.run(run(a.user, a.apply)), ensure_ascii=False, indent=1, default=str))
