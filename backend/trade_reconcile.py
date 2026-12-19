"""Read-only broker reconciliation. Never resubmit, cancel, or infer a missing trade's result."""
import asyncio
import math
from datetime import datetime, timezone
from db import db, iso, now


def overdue(t, grace=120):
    try:
        opened = datetime.fromisoformat(t["opened_at"])
        if opened.tzinfo is None:
            opened = opened.replace(tzinfo=timezone.utc)
        return (now() - opened).total_seconds() > float(t.get("expiry") or t.get("expiry_seconds") or 60) + grace
    except (KeyError, ValueError, TypeError):
        return False


def manager_for(uid, t):
    if t.get("project_id"):
        from special import po_of
        return po_of(t["project_id"])
    if t.get("po_acc"):
        from poaccounts import mgr
        return mgr(uid, t["po_acc"])
    from hub import po_for
    return po_for(uid)


def demo_prices(deal, t):
    """Only exact broker deal prices for the matching DEMO Pocket trade."""
    if t.get("kind") != "pocket" or t.get("account") != "demo" or str(deal.get("id")) != str(t.get("po_trade_id")):
        return {}
    if deal.get("asset") and deal["asset"] != t.get("asset"):
        return {}
    try:
        if deal.get("amount") is not None:
            amount, expected = float(deal["amount"]), float(t["amount"])
            if not math.isfinite(amount) or not math.isfinite(expected) or expected <= 0 or abs(amount - expected) > 0.01:
                return {}
        prices = {}
        for field, keys in (("open_price", ("openPrice", "open_price")), ("close_price", ("closePrice", "close_price"))):
            raw = next((deal[key] for key in keys if deal.get(key) is not None), None)
            if raw is not None:
                value = float(raw)
                if math.isfinite(value) and value > 0:
                    prices[field] = value
        if prices:
            prices["price_source"] = "pocket-demo"
        return prices
    except (KeyError, TypeError, ValueError, OverflowError):
        return {}


async def closed_demo_prices(po, t):
    if t.get("kind") != "pocket" or t.get("account") != "demo" or po.account != "demo" or po.is_demo is not True:
        return {}
    if t.get("po_identity") and t["po_identity"] != getattr(po, "identity", None):
        return {}
    deals = await asyncio.wait_for(po.client.closed_deals(), 6)
    if not isinstance(deals, list):
        return {}
    hits = [deal for deal in deals if isinstance(deal, dict) and str(deal.get("id")) == str(t.get("po_trade_id"))]
    return demo_prices(hits[0], t) if len(hits) == 1 else {}


def settlement(deal, t):
    """A missing, inconsistent, nonfinite or incomplete result is not a draw."""
    if str(deal.get("id")) != str(t.get("po_trade_id")):
        return None
    if deal.get("asset") and deal["asset"] != t.get("asset"):
        return None
    try:
        expected_amount = float(t["amount"])
        if not math.isfinite(expected_amount) or expected_amount <= 0:
            return None
        if deal.get("amount") is not None:
            broker_amount = float(deal["amount"])
            if not math.isfinite(broker_amount) or abs(broker_amount - expected_amount) > 0.01:
                return None
        profit = float(deal["profit"])
        result = deal.get("result")
        if not math.isfinite(profit) or result not in ("win", "loss", "draw"):
            return None
        if (result == "win" and profit <= 0) or (result == "loss" and profit >= 0) or (result == "draw" and profit != 0):
            return None
        return {"status": "closed", "result": result, "profit": round(profit, 2), **demo_prices(deal, t)}
    except (KeyError, TypeError, ValueError):
        return None


async def reconcile(uid, t, snapshots=None):
    backfill = t.get("status") == "closed" and t.get("kind") == "pocket" and t.get("account") == "demo" and (
        t.get("open_price") is None or t.get("close_price") is None)
    if t.get("status") == "closed" and not backfill:
        return "already_closed"
    if t.get("status") == "open" and not overdue(t):
        return "active"
    po = manager_for(uid, t)
    state, reason = "pending", "Нет подтверждённого результата брокера"
    changes = {}
    if not t.get("po_trade_id"):
        reason = "Нет ID брокера; повторная отправка запрещена"
    elif not po.connected or t.get("account") not in ("demo", "real") or po.account != t["account"] or po.is_demo != (t["account"] == "demo"):
        reason = "Нужен исходный подключённый счёт сделки"
    elif t.get("po_identity") and t["po_identity"] != getattr(po, "identity", None):
        reason = "Сменился брокерский аккаунт сделки"
    else:
        try:
            cache_key = id(po.client)
            snapshots = snapshots if snapshots is not None else {}
            if cache_key not in snapshots:
                try:
                    snapshots[cache_key] = await asyncio.wait_for(asyncio.gather(po.client.opened_deals(), po.client.closed_deals()), 12)
                except Exception as e:
                    snapshots[cache_key] = e
            snapshot = snapshots[cache_key]
            if isinstance(snapshot, Exception):
                raise snapshot
            opened, closed = snapshot
            if not isinstance(opened, list) or not isinstance(closed, list):
                raise ValueError("Unsupported deal schema")
            oid = str(t["po_trade_id"])
            hits = [(kind, d) for kind, rows in (("open", opened), ("closed", closed)) for d in rows if str(d.get("id")) == oid]
            if len(hits) == 1:
                kind, deal = hits[0]
                if backfill:
                    if kind == "closed":
                        changes = {k: v for k, v in demo_prices(deal, t).items() if k == "price_source" or t.get(k) is None}
                elif kind == "open":
                    state, reason = "broker_open", "Брокер подтверждает открытую сделку — сохранена"
                else:
                    raw_prices = demo_prices(deal, t)
                    if deal.get("result") is None and deal.get("profit") is not None:
                        # The high-level installed SDK classifies raw closed deals through check_win.
                        deal = dict(await asyncio.wait_for(po.check_win(oid, 5), 6))
                    changes = settlement(deal, t) or {}
                    if changes:
                        changes.update({k: v for k, v in raw_prices.items() if k not in changes})
                        state, reason = "settled", "Результат подтверждён брокером"
            elif len(hits) > 1:
                reason = "Противоречивые записи брокера — оставлено на сверке"
        except Exception as e:
            reason = f"Брокер не подтвердил результат ({type(e).__name__})"
    if backfill:
        if changes:
            await db.trades.update_one({"id": t["id"], "user_id": uid, "status": "closed"}, {"$set": changes})
            return "prices_backfilled"
        return "already_closed"
    recovery = {"state": state, "reason": reason, "at": iso()}
    if changes:
        changes.update(closed_at=iso(), error=None)
    elif state == "pending":
        changes["status"] = "reconciling"
    elif state == "broker_open":
        changes["status"] = "open"
    await db.trades.update_one({"id": t["id"], "user_id": uid, "status": {"$ne": "closed"}}, {"$set": {**changes, "recovery": recovery}})
    return state


async def pending_channel(uid, cid):
    return bool(await db.trades.find_one({"user_id": uid, "channel_id": cid, "kind": "pocket",
        "status": "reconciling", "recovery.state": "pending"}, {"_id": 0, "id": 1}))
