"""Отдельные виртуальные счета веток: GOODTRADE (основная), Двойник ALEXGOODTRADE, Симуляция тестового канала.

Ветка сделки определяется её каналом: twin_alex → «twin», тестовый канал «Му 1st Signal Channel» (-1005623699565, tg_sim) →
«sim», любой другой канал (GOODTRADE -1003659359280 и остальные) → «goodtrade». У каждой ветки свой набор счетов стратегий
(balance, mg_step) и свой счёт REAL-сверки:
- goodtrade — прежние коллекции virtual_accounts / real_shadow_accounts без изменений (значения и история не пересчитываются);
- twin / sim — коллекции virtual_accounts_<ветка> / real_shadow_accounts_<ветка> той же схемы; счета создаются при первой
  сделке ветки с тем же начальным балансом (virtual_start_balance), что у стратегий по умолчанию, шаг 0.
Движок не меняется: engine.db и real_shadow.db заворачиваются в BranchDB, которая отдаёт коллекцию счетов текущей ветки
(ContextVar ставится обёртками execute / run_virtual / run_first_entry / reset_series_stake по каналу). Дневной лимит сделок и
убытка PO (engine.daily_guard, mirror_virtual.daily_loss_stop) считается по сделкам своей ветки; серии (series_streak) и
channel_sessions уже ключуются каналом. Новые строки сделок получают поле branch (engine.base_trade); при старте старые строки
без поля помечаются (twin_alex → twin, тестовый канал → sim, остальные → goodtrade), балансы при этом не трогаются.

GET /api/account-branches[?branch=…] — счета веток (баланс, шаг, сводка сделок ветки); GET /api/account-branches/estimate —
только чтение: насколько изменились бы счета GOODTRADE, если убрать из них сделки двойника/симуляции до изоляции."""
import functools
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

import db as dbmod
from auth import get_current_user
from db import DEFAULT_SETTINGS, STRATEGIES, iso

log = logging.getLogger("account_branch")
router = APIRouter(prefix="/api/account-branches")

GOODTRADE, TWIN, SIM = "goodtrade", "twin", "sim"
BRANCHES = (GOODTRADE, TWIN, SIM)
TITLES = {GOODTRADE: "GOODTRADE", TWIN: "Двойник", SIM: "Симуляция"}
TWIN_CHANNEL = "twin_alex"
SIM_CHANNELS = ("-1005623699565",)
ISOLATED = ("virtual_accounts", "real_shadow_accounts")
SHADOW = "real_shadow"
META = "account_branch_meta"
_branch: ContextVar = ContextVar("account_branch", default=GOODTRADE)
_mod: dict = {}


def branch_of(channel_id) -> str:
    c = str(channel_id) if channel_id is not None else ""
    if c == TWIN_CHANNEL:
        return TWIN
    if c in SIM_CHANNELS:
        return SIM
    return GOODTRADE


def account_of(t: dict) -> str:
    """The accounts a trade row settled on: rows from before the isolation (no branch, or marked by the migration) settled on the
    shared = GOODTRADE accounts whatever their channel; a new row on the accounts of its own branch."""
    b = t.get("branch")
    return b if b in BRANCHES and not t.get("branch_migrated") else GOODTRADE


def account_q(account: str) -> dict:
    """Trade rows that settled on the accounts of `account` (see account_of)."""
    if account == GOODTRADE:
        return {"$nor": [{"branch": {"$in": [TWIN, SIM]}, "branch_migrated": {"$ne": True}}]}
    return {"branch": account, "branch_migrated": {"$ne": True}}


def current() -> str:
    return _branch.get()


@contextmanager
def use(branch: str):
    token = _branch.set(branch if branch in BRANCHES else GOODTRADE)
    try:
        yield
    finally:
        _branch.reset(token)


def coll_name(base: str, branch: Optional[str] = None) -> str:
    b = current() if branch is None else branch
    return base if b == GOODTRADE or base not in ISOLATED else f"{base}_{b}"


def _ids(branch: str) -> list:
    """Channel ids of a branch as stored on trade rows (Telegram ids appear both as int and as str)."""
    if branch == TWIN:
        return [TWIN_CHANNEL]
    out = []
    for c in SIM_CHANNELS:
        out += [c, int(c)]
    return out


def trade_q(branch: str) -> dict:
    """Trade rows of one branch, by channel: works for old rows (no branch field) and new ones alike."""
    if branch == GOODTRADE:
        return {"channel_id": {"$nin": _ids(TWIN) + _ids(SIM)}}
    return {"channel_id": {"$in": _ids(branch)}}


class BranchDB:
    """A database handle whose account collections follow the current branch; every other collection is the real one."""

    def __init__(self, real):
        object.__setattr__(self, "_real", real)

    def __getattr__(self, name):
        if name in ISOLATED:
            return self._real[coll_name(name)]
        return getattr(self._real, name)

    def __getitem__(self, name):
        if name in ISOLATED:
            return self._real[coll_name(name)]
        return self._real[name]


def raw(d):
    return d._real if isinstance(d, BranchDB) else d


def _engine():
    if "engine" not in _mod:
        import engine
        _mod["engine"] = engine
    return _mod["engine"]


async def ensure(uid: str, branch: str, d=None) -> None:
    """The branch's strategy accounts exist (created once with the default start balance, step 0); GOODTRADE is left alone."""
    if branch == GOODTRADE:
        return
    d = raw(d if d is not None else _engine().db)
    coll = d[coll_name("virtual_accounts", branch)]
    if await coll.count_documents({"user_id": uid}) >= len(STRATEGIES):
        return
    s = await _engine().get_settings(uid)
    for st in STRATEGIES:
        await coll.update_one({"user_id": uid, "strategy": st},
                              {"$setOnInsert": {"user_id": uid, "strategy": st, "branch": branch, "balance": float(s.get("virtual_start_balance") or DEFAULT_SETTINGS["virtual_start_balance"]),
                                                "mg_step": 0, "created_at": iso()}}, upsert=True)


def _cid(ch):
    return (ch or {}).get("id") if isinstance(ch, dict) else None


def wrap_execute(original):
    @functools.wraps(original)
    async def execute(uid: str, sig_id: str, p: dict, ch) -> None:
        b = branch_of(_cid(ch))
        await ensure(uid, b)
        with use(b):
            return await original(uid, sig_id, p, ch)
    execute.account_branch = True
    return execute


def wrap_run_virtual(original):
    @functools.wraps(original)
    async def run_virtual(ctx: dict, p: dict, s: dict):
        b = branch_of(ctx.get("channel_id"))
        await ensure(ctx["uid"], b)
        with use(b):
            return await original(ctx, p, s)
    run_virtual.account_branch = True
    return run_virtual


def wrap_run_first_entry(original):
    @functools.wraps(original)
    async def run_first_entry(uid: str, sig_id: str, p: dict, s: dict, ch, ts: float, late: float) -> None:
        b = branch_of(_cid(ch))
        await ensure(uid, b)
        with use(b):
            return await original(uid, sig_id, p, s, ch, ts, late)
    run_first_entry.account_branch = True
    return run_first_entry


def wrap_reset_series_stake(original):
    @functools.wraps(original)
    async def reset_series_stake(uid: str, ch) -> None:
        with use(branch_of(_cid(ch))):
            return await original(uid, ch)
    reset_series_stake.account_branch = True
    return reset_series_stake


def wrap_base_trade(original):
    @functools.wraps(original)
    def base_trade(ctx: dict, p: dict, kind: str, strategy: str, amount: float, mg_step) -> dict:
        t = original(ctx, p, kind, strategy, amount, mg_step)
        t.setdefault("branch", branch_of(ctx.get("channel_id")))
        return t
    base_trade.account_branch = True
    return base_trade


def _day_start(s: dict, now) -> str:
    start = iso(now().replace(hour=0, minute=0, second=0, microsecond=0))
    return max(start, s.get("limits_reset_at") or start)


def wrap_daily_guard(original):
    """engine.daily_guard on the current branch's Pocket Option rows only (the same counting otherwise)."""
    @functools.wraps(original)
    async def daily_guard(uid: str, s: dict, acc_id: str = None):
        eng = _engine()
        d = eng.db
        q = {"user_id": uid, "kind": "pocket", "opened_at": {"$gte": _day_start(s, eng.now)}, "po_acc": acc_id if acc_id else {"$exists": False},
             **trade_q(current())}
        if await d.trades.count_documents({**q, "status": {"$ne": "skipped"}}) >= s["max_trades_per_day"]:
            return "достигнут дневной лимит сделок"
        agg = await d.trades.aggregate([{"$match": {**q, "status": "closed"}}, {"$group": {"_id": None, "p": {"$sum": "$profit"}}}]).to_list(1)
        if agg and agg[0]["p"] <= -s["max_daily_loss"]:
            return "достигнут дневной лимит убытка"
        return None
    daily_guard.account_branch = True
    return daily_guard


def wrap_daily_loss_stop(original, mirror_virtual):
    @functools.wraps(original)
    async def daily_loss_stop(uid: str, s: dict) -> Optional[str]:
        q = {"user_id": uid, "kind": "pocket", "opened_at": {"$gte": _day_start(s, mirror_virtual.now)}, "po_acc": {"$exists": False},
             "status": "closed",
             **trade_q(current())}
        agg = await mirror_virtual.db.trades.aggregate([{"$match": q}, {"$group": {"_id": None, "p": {"$sum": "$profit"}}}]).to_list(1)
        if agg and agg[0]["p"] <= -s["max_daily_loss"]:
            return "достигнут дневной лимит убытка"
        return None
    daily_loss_stop.account_branch = True
    return daily_loss_stop


def install() -> None:
    import engine
    import mirror_virtual
    import real_shadow
    install_into(engine, real_shadow, mirror_virtual)


def install_into(engine, real_shadow, mirror_virtual) -> None:
    _mod["engine"] = engine
    if not isinstance(engine.db, BranchDB):
        engine.db = BranchDB(engine.db)
    if not isinstance(real_shadow.db, BranchDB):
        real_shadow.db = BranchDB(real_shadow.db)
    for name, wrap in (("execute", wrap_execute), ("run_virtual", wrap_run_virtual), ("run_first_entry", wrap_run_first_entry),
                       ("reset_series_stake", wrap_reset_series_stake), ("base_trade", wrap_base_trade), ("daily_guard", wrap_daily_guard)):
        if not getattr(getattr(engine, name), "account_branch", False):
            setattr(engine, name, wrap(getattr(engine, name)))
    if not getattr(mirror_virtual.daily_loss_stop, "account_branch", False):
        mirror_virtual.daily_loss_stop = wrap_daily_loss_stop(mirror_virtual.daily_loss_stop, mirror_virtual)


async def migrate(d=None) -> dict:
    """Adds the branch field where it is missing; never changes a balance, a step or a result."""
    d = raw(d if d is not None else dbmod.db)
    await d[META].update_one({"_id": "isolation"}, {"$setOnInsert": {"at": iso()}}, upsert=True)
    out = {}
    for base in ISOLATED:
        r = await d[base].update_many({"branch": {"$exists": False}}, {"$set": {"branch": GOODTRADE}})
        out[base] = getattr(r, "modified_count", 0)
        for b in (TWIN, SIM):
            await d[coll_name(base, b)].create_index([("user_id", 1), ("strategy", 1)], name="user_strategy", unique=True)
    for b in (TWIN, SIM, GOODTRADE):
        r = await d.trades.update_many({"branch": {"$exists": False}, **trade_q(b)}, {"$set": {"branch": b, "branch_migrated": True}})
        out[f"trades_{b}"] = getattr(r, "modified_count", 0)
    return out


async def startup() -> None:
    try:
        log.info("account branches: %s", await migrate())
    except Exception:  # noqa: BLE001 — marking old rows is informational; the isolation itself does not depend on it
        log.exception("account branches: migration failed")


def summarize(rows: list) -> dict:
    closed = [r for r in rows if r.get("status") == "closed"]
    wins = sum(1 for r in closed if r.get("result") == "win")
    losses = sum(1 for r in closed if r.get("result") == "loss")
    decided = wins + losses
    return {"trades": len(closed), "wins": wins, "losses": losses, "draws": sum(1 for r in closed if r.get("result") == "draw"),
            "open": sum(1 for r in rows if r.get("status") == "open"), "winrate": round(wins / decided * 100, 1) if decided else 0.0,
            "profit": round(sum(r.get("profit") or 0 for r in closed), 2)}


def _check(branch: str) -> str:
    if branch not in BRANCHES:
        raise HTTPException(400, f"ветка: {', '.join(BRANCHES)}")
    return branch


async def view(uid: str, branch: str, d=None) -> dict:
    d = raw(d if d is not None else dbmod.db)
    s = await dbmod.get_settings(uid)
    start = float(s["virtual_start_balance"])
    accs = {a["strategy"]: a for a in await d[coll_name("virtual_accounts", branch)].find({"user_id": uid}, {"_id": 0}).to_list(20)}
    if branch == GOODTRADE:
        since = s.get("virtual_reset_at")
    else:
        since = min((a.get("created_at") for a in accs.values() if a.get("created_at")), default=None)
    q = {"user_id": uid, "kind": "virtual", **account_q(branch), **({"$or": [{"opened_at": {"$gte": since}}, {"closed_at": {"$gte": since}}]} if since else {})}
    rows = await d.trades.find(q, {"_id": 0, "strategy": 1, "status": 1, "result": 1, "profit": 1, "shadow": 1}).to_list(50000) if (accs or branch == GOODTRADE) else []
    strategies = {}
    for st in STRATEGIES:
        acc = accs.get(st)
        strategies[st] = {**summarize([r for r in rows if r.get("strategy") == st and not r.get("shadow")]),
                          "balance": round(acc["balance"], 2) if acc else start, "mg_step": acc["mg_step"] if acc else 0, "exists": bool(acc)}
    sh = await d[coll_name("real_shadow_accounts", branch)].find_one({"user_id": uid}, {"_id": 0})
    return {"id": branch, "title": TITLES[branch], "channels": _ids(branch) if branch != GOODTRADE else None, "start_balance": start,
            "since": since, "strategies": strategies,
            "real_shadow": {**summarize([r for r in rows if r.get("shadow") or r.get("strategy") == SHADOW]),
                            "balance": round(sh["balance"], 2) if sh else None, "mg_step": sh.get("mg_step") if sh else None}}


@router.get("")
async def branches(branch: Optional[str] = Query(None), u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    if branch:
        return await view(uid, _check(branch))
    return {"default": GOODTRADE, "branches": [await view(uid, b) for b in BRANCHES]}


async def estimate(uid: str, d=None) -> dict:
    """Read-only: the GOODTRADE accounts minus the closed twin/simulation rows that settled on them (rows from before the
    isolation, since the last balance reset). Steps are not replayed."""
    d = raw(d if d is not None else dbmod.db)
    s = await dbmod.get_settings(uid)
    meta = await d[META].find_one({"_id": "isolation"}) or {}
    until = meta.get("at") or iso()
    reset = s.get("virtual_reset_at")
    accs = {a["strategy"]: a for a in await d.virtual_accounts.find({"user_id": uid}, {"_id": 0}).to_list(20)}
    q = {"user_id": uid, "kind": "virtual", "status": "closed", "channel_id": {"$in": _ids(TWIN) + _ids(SIM)},
         **({"closed_at": {"$gte": reset}} if reset else {})}
    rows = [r for r in await d.trades.find(q, {"_id": 0, "strategy": 1, "profit": 1, "channel_id": 1, "shadow": 1, "branch": 1,
                                              "branch_migrated": 1}).to_list(100000) if account_of(r) == GOODTRADE]
    out = {}
    for st in STRATEGIES:
        mine = [r for r in rows if r.get("strategy") == st and not r.get("shadow")]
        by = {b: round(sum(r.get("profit") or 0 for r in mine if branch_of(r.get("channel_id")) == b), 2) for b in (TWIN, SIM)}
        bal = round(accs[st]["balance"], 2) if st in accs else None
        out[st] = {"balance": bal, "twin_profit": by[TWIN], "sim_profit": by[SIM], "rows": len(mine),
                   "balance_without": round(bal - by[TWIN] - by[SIM], 2) if bal is not None else None}
    return {"since": reset, "until": until, "strategies": out, "note": "только чтение: балансы не меняются, шаги мартингейла не пересчитаны"}


@router.get("/estimate")
async def get_estimate(u: dict = Depends(get_current_user)):
    return await estimate(u["user_id"])
