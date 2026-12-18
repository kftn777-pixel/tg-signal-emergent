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


def broker_times(deal, trade):
    """Only accept epoch timestamps close to the recorded order, never local wall times."""
    from datetime import datetime
    import math
    out = {}
    try:
        submitted = datetime.fromisoformat(trade["opened_at"]).timestamp()
        for field, names, expected in (
            ("broker_entry", ("openTimestamp", "open_timestamp", "openTime", "open_time"), submitted),
            ("broker_exit", ("closeTimestamp", "close_timestamp", "closeTime", "close_time"), submitted + int(trade["expiry"]))):
            for name in names:
                try:
                    value = float(deal.get(name))
                except (TypeError, ValueError, OverflowError):
                    continue
                if value > 1e12:
                    value /= 1000
                if math.isfinite(value) and abs(value - expected) <= 120:
                    out[field] = value
                    break
        if out.get("broker_exit", float("inf")) <= out.get("broker_entry", submitted):
            out.pop("broker_exit", None)
    except (ValueError, KeyError, TypeError, OverflowError, OSError):
        return {}
    return out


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
        return {"status": "closed", "result": result, "profit": round(profit, 2), **broker_times(deal, t)}
    except (KeyError, TypeError, ValueError):
        return None


async def reconcile(uid, t, snapshots=None):
    if t.get("status") == "closed":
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
                if kind == "open":
                    state, reason = "broker_open", "Брокер подтверждает открытую сделку — сохранена"
                else:
                    if deal.get("result") is None and deal.get("profit") is not None:
                        # The high-level installed SDK classifies raw closed deals through check_win.
                        deal = dict(await asyncio.wait_for(po.check_win(oid, 5), 6))
                    changes = settlement(deal, t) or {}
                    if changes:
                        state, reason = "settled", "Результат подтверждён брокером"
            elif len(hits) > 1:
                reason = "Противоречивые записи брокера — оставлено на сверке"
        except Exception as e:
            reason = f"Брокер не подтвердил результат ({type(e).__name__})"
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