"""Virtual trades whose recorded result contradicts their own recorded prices: live guard + one-off admin repair with rollback.

GET  /api/admin/result-repair[?full=1]       — dry run: what would change (counts by user/strategy/channel/date/source, samples,
     per-account balance before → predicted after); full=1 adds every row that would change.
POST /api/admin/result-repair {"apply": true} — rewrites result/profit of those VIRTUAL rows from their prices, moves the
     virtual account balance (and balance_after of that account's later rows) by the profit difference and, for a row the old
     broker sync had rewritten, the account's martingale step. Without "apply": true the POST is a dry run as well.
     Before the first write every document the apply changes is saved in `result_repair_snapshots` under a new
     `repair_run_id`: changed trade rows and account documents whole, later rows whose balance_after moves with their id,
     result, profit, mg_step and balance_after; the run itself with the per-account
     summary before/after is kept in `result_repair_runs`. A failure half-way rolls the run back before the error is returned.
POST /api/admin/result-repair/rollback {"repair_run_id": "…"} — puts every changed field back to its snapshot value; repeating
     it changes nothing. A field moved since the apply by someone else: balances are moved back by the repair's difference,
     anything else is left and reported.
GET  /api/admin/result-repair/runs[/{id}]    — repair runs (status, counts, per-account before/after).
Pocket Option deal rows (kind=pocket, DEMO/REAL) are never written. CLI: python -m result_repair [--user ID] [--apply] [--full]
[--rollback RUN_ID].
"""
import asyncio
import logging
import uuid
from collections import Counter, defaultdict
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from pymongo import ReturnDocument

import account_branch
import result_guard
from auth import require_admin
from db import db, get_settings, iso

log = logging.getLogger("result_repair")
router = APIRouter(prefix="/api/admin/result-repair", dependencies=[Depends(require_admin)])
SHADOW = "real_shadow"
FIELDS = {"_id": 0, "id": 1, "user_id": 1, "kind": 1, "status": 1, "strategy": 1, "shadow": 1, "channel": 1, "channel_id": 1, "asset": 1,
          "direction": 1, "amount": 1, "payout": 1, "open_price": 1, "close_price": 1, "result": 1, "profit": 1, "opened_at": 1,
          "closed_at": 1, "price_source": 1, "close_price_source": 1, "open_price_source": 1, "broker_synced": 1, "result_source": 1,
          "overlap": 1, "mg_step": 1, "series_leg": 1, "signal_id": 1, "balance_after": 1, "branch": 1,
          "branch_migrated": 1}


def _is_shadow(t: dict) -> bool:
    return bool(t.get("shadow")) or t.get("strategy") == SHADOW


def _account(t: dict):
    b = account_branch.account_of(t)
    if _is_shadow(t):
        return db[account_branch.coll_name("real_shadow_accounts", b)], {"user_id": t["user_id"]}
    return db[account_branch.coll_name("virtual_accounts", b)], {"user_id": t["user_id"], "strategy": t["strategy"]}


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
            "broker_synced": bool(t.get("broker_synced")), "overlap": bool(t.get("overlap")), "mg_step": t.get("mg_step"),
            "account_ns": account_branch.account_of(t)}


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


def report(changes: list, scanned_users: Optional[str] = None, samples: int = 50, full: bool = False) -> dict:
    by = lambda f: dict(Counter(f(c) for c in changes).most_common())  # noqa: E731
    acc = defaultdict(float)
    for c in changes:
        acc[_key(c)] += c["balance_delta"]
    return {"affected": len(changes), "user": scanned_users, "first_opened_at": changes[0]["opened_at"] if changes else None,
            "last_opened_at": changes[-1]["opened_at"] if changes else None,
            "by_user": by(lambda c: c["user_id"]), "by_strategy": by(lambda c: c["strategy"]), "by_channel": by(lambda c: c["channel"]),
            "by_date": by(lambda c: (c["opened_at"] or "")[:10]), "by_source": by(lambda c: c["source"]),
            "by_change": by(lambda c: f"{c['was']}→{c['result']}"), "broker_synced": sum(1 for c in changes if c["broker_synced"]),
            "balance_delta": {k: round(v, 2) for k, v in acc.items()}, "samples": changes[:samples], **({"rows": changes} if full else {})}


# ── apply with a full snapshot, rollback ─────────────────────────────────────────────────────────────────────────

RUNS = "result_repair_runs"
SNAPS = "result_repair_snapshots"
ACTIVE = ("snapshot", "applying", "rolling_back", "rollback_incomplete")
ROLLED = ("rolled_back", "failed_rolled_back")
BALANCES = ("balance", "balance_after")
PAR = 50  # concurrent single-document writes
# a later row only gets its balance_after moved: its snapshot keeps that and what identifies the row (changed rows are kept whole)
LATER_FIELDS = {"_id": 1, "id": 1, "user_id": 1, "kind": 1, "strategy": 1, "shadow": 1, "signal_id": 1, "opened_at": 1, "closed_at": 1,
                "result": 1, "profit": 1, "mg_step": 1, "balance_after": 1}


class RepairConflict(Exception):
    pass


def _branch(c: dict) -> str:
    return c.get("account_ns") or account_branch.GOODTRADE


def _key(c: dict) -> str:
    b = _branch(c)
    return f"{c['user_id']}:{'' if b == account_branch.GOODTRADE else b + ':'}{SHADOW if c['shadow'] else c['strategy']}"


def _acc_where(c: dict):
    b = _branch(c)
    if c["shadow"]:
        return account_branch.coll_name("real_shadow_accounts", b), {"user_id": c["user_id"]}
    return account_branch.coll_name("virtual_accounts", b), {"user_id": c["user_id"], "strategy": c["strategy"]}


def _later_query(c: dict, after: str) -> dict:
    q = {"user_id": c["user_id"], "kind": "virtual", "status": "closed", "closed_at": {"$gt": after}, "balance_after": {"$ne": None},
         **account_branch.account_q(_branch(c))}
    q.update({"shadow": True} if c["shadow"] else {"strategy": c["strategy"], "shadow": {"$ne": True}})
    return q


def _match(doc: dict, fields) -> dict:
    return {f: doc[f] if f in doc else {"$exists": False} for f in fields}


def _restore(before: dict, fields) -> dict:
    upd = {}
    if s := {f: before[f] for f in fields if f in before}:
        upd["$set"] = s
    if u := {f: "" for f in fields if f not in before}:
        upd["$unset"] = u
    return upd


def _same(doc: dict, ref: dict, fields) -> bool:
    return all((f in doc) == (f in ref) and doc.get(f) == ref.get(f) for f in fields)


def _num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _plain(doc: Optional[dict]) -> Optional[dict]:
    return None if doc is None else {k: v for k, v in doc.items() if k != "_id"}


async def _each(items: list, fn) -> list:
    sem = asyncio.Semaphore(PAR)

    async def one(x):
        async with sem:
            return await fn(x)
    return await asyncio.gather(*(one(x) for x in items), return_exceptions=True)


async def _mg_plan(cs: list) -> Optional[int]:
    """The old broker sync moved the account's martingale step from the wrong result: redo it when the repaired row is still the
    account's latest non-overlap row."""
    cands = [c for c in cs if not (c["shadow"] or c["overlap"] or not c["broker_synced"] or c.get("mg_step") is None)]
    if not cands:
        return None
    c0 = cands[0]
    last = await db.trades.find_one({"user_id": c0["user_id"], "kind": "virtual", "strategy": c0["strategy"], "status": "closed",
                                     "overlap": {"$ne": True}, **account_branch.account_q(_branch(c0))}, {"_id": 0, "id": 1}, sort=[("opened_at", -1)])
    hit = next((c for c in cands if last and c["id"] == last["id"]), None)
    if not hit:
        return None
    import engine
    s = await get_settings(hit["user_id"])
    return engine.next_mg_step(int(hit["mg_step"]), hit["result"], s["mg_max_steps"])


def _grouped(changes: list) -> dict:
    out = defaultdict(list)
    for c in changes:
        out[_key(c)].append(c)
    return out


def _seq_sum(cs: list) -> float:
    total = 0.0
    for c in cs:
        total += c["balance_delta"]
    return total


def _summary(cs: list, before: Optional[dict], after: Optional[dict]) -> dict:
    before, after = before or {}, after or {}
    return {"rows": len(cs), "by_change": dict(Counter(f"{c['was']}→{c['result']}" for c in cs).most_common()),
            "results_before": dict(Counter(c["was"] for c in cs)), "results_after": dict(Counter(c["result"] for c in cs)),
            "profit_before": round(sum(float(c["was_profit"] or 0) for c in cs), 2), "profit_after": round(sum(c["profit"] for c in cs), 2),
            "balance_delta": round(_seq_sum(cs), 2), "balance_before": before.get("balance"), "balance_after": after.get("balance"),
            "mg_step_before": before.get("mg_step"), "mg_step_after": after.get("mg_step")}


def _by_user(accounts: dict) -> dict:
    out = {}
    for key, a in accounts.items():
        u = out.setdefault(key.split(":", 1)[0], {"rows": 0, "profit_before": 0.0, "profit_after": 0.0, "balance_delta": 0.0,
                                                  "balance_before": 0.0, "balance_after": 0.0})
        for f in u:
            v = a.get(f)
            u[f] = round(u[f] + (v if _num(v) else 0), 2) if f != "rows" else u[f] + a["rows"]
    return out


async def preview(changes: list) -> dict:
    """Dry run: each account's balance now and after the repair (predicted), its martingale step now and after."""
    accounts = {}
    for key, cs in _grouped(changes).items():
        coll, q = _acc_where(cs[0])
        cur = await db[coll].find_one(q, {"_id": 0, "balance": 1, "mg_step": 1})
        step = await _mg_plan(cs)
        after = None
        if cur is not None:
            after = dict(cur)
            if any(c["balance_delta"] for c in cs):
                after["balance"] = (cur.get("balance") or 0) + _seq_sum([c for c in cs if c["balance_delta"]])
            if step is not None:
                after["mg_step"] = step
        accounts[key] = _summary(cs, cur, after)
    return {"accounts": accounts, "by_user_summary": _by_user(accounts)}


async def _plan(changes: list, run_id: str, at: str):
    """Re-read the rows whole; the new field values of every trade document the apply writes and the account moves."""
    ids, rows = [c["id"] for c in changes], {}
    for i in range(0, len(ids), 1000):
        async for t in db.trades.find({"id": {"$in": ids[i:i + 1000]}, "kind": "virtual"}):
            rows[t["id"]] = t
    fresh = [ch for c in changes if c["id"] in rows and (ch := change_for(rows[c["id"]]))]
    entries = {}
    for c in fresh:
        t = rows[c["id"]]
        after = {"result": c["result"], "profit": c["profit"],
                 "result_repair": {"was": c["was"], "was_profit": c["was_profit"], "balance_delta": c["balance_delta"], "at": at,
                                   "repair_run_id": run_id}}
        if t.get("broker_synced"):
            after["broker_result"] = {"account": t["broker_synced"].get("account"), "result": c["was"]}
        entries[c["id"]] = {"role": "row", "account": _key(c), "before": t, "after": after}
    accounts = []
    for key, cs in _grouped(fresh).items():
        moving = [c for c in cs if c["balance_delta"]]
        if moving:
            lo = min(str(c["closed_at"] or "") for c in moving)
            async for t in db.trades.find(_later_query(cs[0], lo), LATER_FIELDS):
                entries.setdefault(t["id"], {"role": "later", "account": key, "before": t, "after": {}})
            for e in (e for e in entries.values() if e["account"] == key):
                v0 = e["before"].get("balance_after")
                if v0 is None:
                    continue
                v, closed = v0, str(e["before"].get("closed_at") or "")
                for c in moving:  # the same arithmetic as one $inc per repaired row in scan order
                    if c["id"] == e["before"]["id"]:
                        v = round(float(v) + c["balance_delta"], 2)
                    elif str(c["closed_at"] or "") < closed:
                        v += c["balance_delta"]
                if v != v0:
                    e["after"]["balance_after"] = v
        coll, q = _acc_where(cs[0])
        step = await _mg_plan(cs)
        if moving or step is not None:
            accounts.append({"key": key, "coll": coll, "q": q, "delta": _seq_sum(moving) if moving else None, "mg_step": step, "changes": cs})
    return fresh, [e for e in entries.values() if e["after"]], accounts


async def _apply_account(a: dict) -> None:
    upd = {}
    if a["delta"] is not None:
        upd["$inc"] = {"balance": a["delta"]}
    if a["mg_step"] is not None:
        upd["$set"] = {"mg_step": a["mg_step"]}
    await db[SNAPS].update_one({"_id": a["snap_id"]}, {"$set": {"state": "applying"}})
    before = await db[a["coll"]].find_one_and_update({"_id": a["before"]["_id"]}, upd, return_document=ReturnDocument.BEFORE)
    if before is None:
        raise RepairConflict(f"account {a['key']} disappeared")
    after = {}
    if a["delta"] is not None:
        after["balance"] = (before.get("balance") or 0) + a["delta"]
    if a["mg_step"] is not None:
        after["mg_step"] = a["mg_step"]
    a["before"], a["after"] = before, after
    await db[SNAPS].update_one({"_id": a["snap_id"]}, {"$set": {"state": "applied", "before": before, "after": after, "fields": list(after)}})


async def _apply_trades(snaps: list) -> None:
    async def one(s):
        r = await db.trades.update_one({"_id": s["doc_id"], "kind": "virtual", **_match(s["before"], s["fields"])}, {"$set": s["after"]})
        if r.matched_count != 1:
            raise RepairConflict(f"trade {s['trade_id']} changed after its snapshot")
        return s["_id"]
    res = await _each(snaps, one)
    ok = [r for r in res if not isinstance(r, BaseException)]
    for i in range(0, len(ok), 1000):
        await db[SNAPS].update_many({"_id": {"$in": ok[i:i + 1000]}}, {"$set": {"state": "applied"}})
    errs = [r for r in res if isinstance(r, BaseException)]
    if errs:
        raise errs[0]


async def apply(changes: list, user: Optional[str] = None, ids: Optional[list] = None) -> dict:
    if await db[RUNS].find_one({"status": {"$in": list(ACTIVE)}}, {"_id": 0, "id": 1}):
        raise HTTPException(409, "another result repair run is in progress or was left unfinished; roll it back first")
    run_id, at = str(uuid.uuid4()), iso()
    await db[RUNS].insert_one({"id": run_id, "status": "snapshot", "created_at": at, "user": user, "ids": ids})
    try:
        fresh, entries, accounts = await _plan(changes, run_id, at)
        snaps, n = [], 0
        for a in accounts:
            a["before"] = await db[a["coll"]].find_one(a["q"])
            if a["before"] is None:
                continue
            n += 1
            a["snap_id"] = f"{run_id}:{n}"
            snaps.append({"_id": a["snap_id"], "run_id": run_id, "n": n, "coll": a["coll"], "doc_id": a["before"]["_id"], "role": "account",
                          "account": a["key"], "before": a["before"], "fields": [], "after": {}, "state": "pending"})
        accounts = [a for a in accounts if a["before"] is not None]
        tsnaps = []
        for e in entries:
            n += 1
            tsnaps.append({"_id": f"{run_id}:{n}", "run_id": run_id, "n": n, "coll": "trades", "doc_id": e["before"]["_id"], "role": e["role"],
                           "account": e["account"], "trade_id": e["before"]["id"], "user_id": e["before"].get("user_id"), "before": e["before"],
                           "fields": list(e["after"]), "after": e["after"], "state": "pending"})
        snaps += tsnaps
        for i in range(0, len(snaps), 500):
            await db[SNAPS].insert_many(snaps[i:i + 500])
        summary_before = {a["key"]: {"balance": a["before"].get("balance"), "mg_step": a["before"].get("mg_step")} for a in accounts}
        await db[RUNS].update_one({"id": run_id}, {"$set": {"status": "applying", "accounts_before": summary_before, "counts": {
            "rows": len(fresh), "later_rows": sum(1 for e in entries if e["role"] == "later"), "accounts": len(accounts), "snapshots": len(snaps)}}})
    except Exception as e:
        log.exception("result repair %s: snapshot failed, nothing applied", run_id)
        await db[RUNS].update_one({"id": run_id}, {"$set": {"status": "failed", "error": f"snapshot: {e}"}})
        raise HTTPException(500, {"repair_run_id": run_id, "error": f"snapshot failed, nothing applied: {e}"})
    try:
        for a in accounts:
            await _apply_account(a)
        await _apply_trades(tsnaps)
    except Exception as e:
        log.exception("result repair %s: apply failed, rolling back", run_id)
        rb = await rollback(run_id, failed=str(e))
        raise HTTPException(500, {"repair_run_id": run_id, "error": str(e), "rolled_back": rb})
    by_acc = _grouped(fresh)
    summ = {}
    for key, cs in by_acc.items():
        a = next((a for a in accounts if a["key"] == key), None)
        if a:
            summ[key] = _summary(cs, _plain(a["before"]), {**_plain(a["before"]), **a["after"]})
        else:  # nothing to move on this account (REAL-сверка rows the old sync rewrote without touching its balance)
            coll, q = _acc_where(cs[0])
            cur = await db[coll].find_one(q, {"_id": 0, "balance": 1, "mg_step": 1})
            summ[key] = _summary(cs, cur, cur)
    steps = [{"user_id": a["changes"][0]["user_id"], "strategy": a["changes"][0]["strategy"], "mg_step": a["mg_step"]}
             for a in accounts if a["mg_step"] is not None]
    done = {"status": "applied", "applied_at": iso(), "applied": len(fresh), "accounts": summ, "by_user_summary": _by_user(summ),
            "mg_steps_set": steps}
    await db[RUNS].update_one({"id": run_id}, {"$set": done})
    log.warning("result repair %s applied: %d rows, %d snapshots", run_id, len(fresh), len(snaps))
    return {"repair_run_id": run_id, **done, "rollback": {"method": "POST", "path": "/api/admin/result-repair/rollback",
                                                          "body": {"repair_run_id": run_id}}}


async def _drift(coll, s: dict, cur: dict) -> tuple:
    """A field moved since the apply: restore the ones still as the apply left them, move balances back by the repair's difference."""
    b, a = s["before"], s["after"]
    sets, unsets, inc, kept = {}, {}, {}, []
    for f in s["fields"]:
        if f in cur and cur[f] == a.get(f):
            if f in b:
                sets[f] = b[f]
            else:
                unsets[f] = ""
        elif f in BALANCES and _num(cur.get(f)) and _num(b.get(f)) and _num(a.get(f)):
            inc[f] = b[f] - a[f]
        else:
            kept.append(f)
    upd = {k: v for k, v in (("$set", sets), ("$unset", unsets), ("$inc", inc)) if v}
    if upd:
        await coll.update_one({"_id": s["doc_id"]}, upd)
    return ("conflict" if kept else "drift"), {"moved": sorted(inc), "kept": kept}


async def rollback(run_id: str, failed: Optional[str] = None) -> dict:
    r = await db[RUNS].find_one({"id": run_id}, {"_id": 0})
    if not r:
        raise HTTPException(404, f"repair run {run_id} not found")
    if r["status"] in ROLLED:
        return {"repair_run_id": run_id, "status": r["status"], "already": True, "restored": 0, "first_rollback": r.get("rollback")}
    await db[RUNS].update_one({"id": run_id}, {"$set": {"status": "rolling_back"}})

    async def one(s):
        coll = db[s["coll"]]
        if s["role"] == "account" and s["state"] != "applied":
            if s["state"] == "pending":
                return "untouched", None  # its atomic write never started
            cur = await coll.find_one({"_id": s["doc_id"]})
            if cur is not None and _same(cur, s["before"], ("balance", "mg_step")):
                return "untouched", None  # the interrupted write did not land
            state = "uncertain"  # interrupted around its atomic write and moved since: left as it is
            await db[SNAPS].update_one({"_id": s["_id"]}, {"$set": {"state": state, "rollback": {"at": iso(), "result": state}}})
            return state, {"id": s["account"], "coll": s["coll"]}
        detail = None
        if not s["fields"]:
            state = "restored"
        elif (await coll.update_one({"_id": s["doc_id"], **_match(s["after"], s["fields"])}, _restore(s["before"], s["fields"]))).matched_count:
            state = "restored"
        else:
            cur = await coll.find_one({"_id": s["doc_id"]})
            if cur is None:
                state = "missing"
            elif _same(cur, s["before"], s["fields"]):
                state = "restored"
            elif s["state"] != "applied":
                state = "uncertain"  # never confirmed as applied and now neither as before nor as after: left as it is
            else:
                state, detail = await _drift(coll, s, cur)
        await db[SNAPS].update_one({"_id": s["_id"]}, {"$set": {"state": "restored" if state == "untouched" else state,
                                                               "rollback": {"at": iso(), "result": state, **({"detail": detail} if detail else {})}}})
        return state, {"id": s.get("trade_id") or s["account"], "coll": s["coll"], **(detail or {})} if state not in ("restored", "untouched") else None

    snaps = await db[SNAPS].find({"run_id": run_id, "state": {"$nin": ["restored", "drift", "conflict", "missing", "uncertain"]}}).to_list(None)
    res = await _each(snaps, one)
    errs = [x for x in res if isinstance(x, BaseException)]
    states = Counter(x[0] for x in res if not isinstance(x, BaseException))
    issues = [x[1] for x in res if not isinstance(x, BaseException) and x[1]]
    out = {"restored": states["restored"], "untouched": states["untouched"], "drift": states["drift"], "conflict": states["conflict"],
           "missing": states["missing"], "uncertain": states["uncertain"], "issues": issues[:200], "errors": len(errs)}
    if errs:
        await db[RUNS].update_one({"id": run_id}, {"$set": {"status": "rollback_incomplete", "rollback": out}})
        log.error("result repair %s: rollback incomplete (%d errors), repeat it", run_id, len(errs))
        raise HTTPException(500, {"repair_run_id": run_id, "error": f"rollback incomplete: {errs[0]}", **out})
    status = "failed_rolled_back" if failed else "rolled_back"
    await db[RUNS].update_one({"id": run_id}, {"$set": {"status": status, "rolled_back_at": iso(), "rollback": out,
                                                       **({"error": failed} if failed else {})}})
    log.warning("result repair %s %s: %s", run_id, status, out)
    return {"repair_run_id": run_id, "status": status, "already": False, **out}


async def run(user: Optional[str] = None, do_apply: bool = False, ids: Optional[list] = None, full: bool = False) -> dict:
    changes = await scan(user)
    if ids:
        changes = [c for c in changes if c["id"] in set(ids)]
    out = {"dry_run": not do_apply, **report(changes, user, full=full)}
    if do_apply:
        out.update(await apply(changes, user, ids))
    else:
        out.update(await preview(changes))
    return out


class RepairIn(BaseModel):
    apply: bool = False
    user: Optional[str] = None
    ids: Optional[list[str]] = None
    full: bool = False


class RollbackIn(BaseModel):
    repair_run_id: str


@router.get("")
async def dry_run(user: Optional[str] = None, full: bool = False):
    return await run(user, full=full)


@router.post("")
async def repair(body: RepairIn):
    return await run(body.user, bool(body.apply), body.ids, body.full)


@router.post("/rollback")
async def rollback_run(body: RollbackIn):
    return await rollback(body.repair_run_id)


@router.get("/runs")
async def runs(limit: int = 20):
    return await db[RUNS].find({}, {"_id": 0}).sort("created_at", -1).limit(max(1, min(limit, 100))).to_list(None)


@router.get("/runs/{run_id}")
async def run_detail(run_id: str, rows: bool = False):
    r = await db[RUNS].find_one({"id": run_id}, {"_id": 0})
    if not r:
        raise HTTPException(404, f"repair run {run_id} not found")
    if rows:
        snaps = await db[SNAPS].find({"run_id": run_id, "role": {"$in": ["row", "account"]}}, {"_id": 0}).sort("n", 1).to_list(None)
        r["snapshot"] = [{**{k: v for k, v in s.items() if k != "doc_id"}, "before": _plain(s["before"])} for s in snaps]
    return r


if __name__ == "__main__":
    import argparse
    import json
    ap = argparse.ArgumentParser(description="Recompute result/profit of VIRTUAL trades that contradict their own prices (dry run by default)")
    ap.add_argument("--user")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--rollback", metavar="REPAIR_RUN_ID")
    a = ap.parse_args()
    job = rollback(a.rollback) if a.rollback else run(a.user, a.apply, full=a.full)
    print(json.dumps(asyncio.run(job), ensure_ascii=False, indent=1, default=str))
