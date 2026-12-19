"""Explicit, audited user action: reconcile first, enable channels second; preserve account selection."""
import asyncio
import uuid
import logging
from datetime import timedelta
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from pydantic import BaseModel
from pymongo.errors import DuplicateKeyError
from auth import get_current_user, access_info
from db import db, get_settings, update_settings, iso, now
from trade_reconcile import reconcile, overdue

router = APIRouter(prefix="/api/bot")
CHANNEL_KEYS = ("tg_channels", "yt_channels", "own_channels")


class Confirm(BaseModel):
    confirmation: Literal["ENABLE_ALL_CHANNELS"]


class RecoveryJob(BaseModel):
    id: str
    state: str
    stage: str = ""
    started_at: str
    completed_at: str | None = None
    counts: dict = {}
    warnings: list[str] = []


async def accounts(uid, s):
    from hub import po_for
    from poaccounts import mgr
    from special import po_of
    out = [{"name": "Основной", "account": s["po_account"], "manager": po_for(uid), "ssid": s.get(f"po_ssid_{s['po_account']}")}]
    for a in s.get("po_accounts", []):
        if a.get("channels"):
            out.append({"name": a["name"], "account": a["account"], "manager": mgr(uid, a["id"]), "ssid": a.get("ssid")})
    async for p in db.projects.find({"user_id": uid}, {"_id": 0}):
        account = p.get("account", "demo")
        out.append({"name": f"Спецпроект: {p['name']}", "account": account, "manager": po_of(p["id"]),
                    "ssid": p.get(f"ssid_{account}") or s.get(f"po_ssid_{account}")})
    return out


@router.get("/recovery")
async def preview(u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    s = await get_settings(uid)
    job = await db.recovery_jobs.find_one({"user_id": uid}, {"_id": 0}, sort=[("started_at", -1)])
    return {"channels": sum(len(s.get(k, [])) for k in CHANNEL_KEYS),
            "projects": await db.projects.count_documents({"user_id": uid}),
            "accounts": [{"name": a["name"], "account": a["account"], "connected": a["manager"].connected,
                          "configured": bool(a["ssid"])} for a in await accounts(uid, s)],
            "job": RecoveryJob(**job).model_dump() if job else None}


@router.post("/recover", response_model=RecoveryJob, status_code=202)
async def start(body: Confirm, tasks: BackgroundTasks, u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    if not access_info(u)["full_access"]:
        raise HTTPException(403, "Для торговли нужен действующий доступ")
    stamp, job_id = iso(), str(uuid.uuid4())
    try:
        lock = await db.recovery_locks.update_one({"_id": uid, "$or": [{"until": {"$lte": stamp}}, {"until": {"$exists": False}}]},
            {"$set": {"until": iso(now() + timedelta(minutes=20)), "job_id": job_id}}, upsert=True)
    except DuplicateKeyError:
        current = await db.recovery_locks.find_one({"_id": uid}, {"_id": 0})
        job = await db.recovery_jobs.find_one({"id": current["job_id"], "user_id": uid}, {"_id": 0})
        if job:
            return job
        raise HTTPException(409, "Восстановление уже запускается")
    if not lock.modified_count and not lock.upserted_id:
        raise HTTPException(409, "Восстановление уже выполняется")
    job = {"id": job_id, "user_id": uid, "state": "running", "stage": "Проверка подключений", "started_at": stamp}
    await db.recovery_jobs.insert_one(dict(job))
    tasks.add_task(run, uid, job_id)
    return job


@router.get("/recovery/{job_id}", response_model=RecoveryJob)
async def progress(job_id: str, u: dict = Depends(get_current_user)):
    job = await db.recovery_jobs.find_one({"id": job_id, "user_id": u["user_id"]}, {"_id": 0})
    if not job:
        raise HTTPException(404, "Проверка не найдена")
    return job


async def check_connection(a):
    po = a["manager"]
    try:
        if not po.connected:
            if not a["ssid"]:
                return f"{a['name']}: нет сохранённого подключения"
            from po_client import _FAIL
            _FAIL.pop(hash(a["ssid"]), None)
            await asyncio.wait_for(po.connect(a["ssid"], a["account"]), 75)
        if po.account != a["account"] or po.is_demo != (a["account"] == "demo"):
            return f"{a['name']}: выбранный счёт не совпадает с подключённым"
        await asyncio.wait_for(po.balance(), 10)
        po.error = None
    except Exception as e:
        return f"{a['name']}: подключение не восстановлено ({type(e).__name__})"
    return None


async def run(uid, job_id):
    q = {"user_id": uid, "id": job_id}
    counts, warnings = {}, []
    try:
        s = await get_settings(uid)
        # Hold new placements during reconciliation, without changing the auto-trade preference prematurely.
        from placement_gate import lock
        async with lock(uid):
            await update_settings(uid, {"recovery_running_until": iso(now() + timedelta(minutes=20))})
        sem = asyncio.Semaphore(2)
        async def check(a):
            async with sem:
                return await check_connection(a)
        results = await asyncio.gather(*(check(a) for a in await accounts(uid, s)))
        warnings.extend(x for x in results if x)
        await db.recovery_jobs.update_one(q, {"$set": {"stage": "Сверка незавершённых сделок с брокером"}})
        snapshots = {}
        async for t in db.trades.find({"user_id": uid, "kind": {"$in": ["pocket", "special", "test"]},
                                      "status": {"$in": ["open", "error", "reconciling"]}}, {"_id": 0}):
            state = await reconcile(uid, t, snapshots)
            counts[state] = counts.get(state, 0) + 1
        async for t in db.trades.find({"user_id": uid, "kind": "pocket", "account": "demo", "status": "closed",
                                      "$or": [{"open_price": None}, {"close_price": None}]}, {"_id": 0}):
            state = await reconcile(uid, t, snapshots)
            counts[state] = counts.get(state, 0) + 1
        # Only stale non-broker work can be reset without a broker result. Never remove its history or credit a balance.
        reset = 0
        async for t in db.trades.find({"user_id": uid, "kind": "virtual", "status": "open"}, {"_id": 0}):
            if overdue(t, grace=3600):
                result = await db.trades.update_one({"user_id": uid, "id": t["id"], "status": "open"},
                    {"$set": {"status": "error", "closed_at": iso(), "error": "Локальное ожидание сброшено; результат не установлен", "reset_at": iso()}})
                reset += result.modified_count
        counts["local_reset"] = reset
        stale = iso(now() - timedelta(hours=2))
        async for signal in db.signals.find({"user_id": uid, "status": {"$in": ["parsing", "waiting", "executing"]}, "received_at": {"$lt": stale}}, {"_id": 0, "id": 1}):
            active = await db.trades.find_one({"user_id": uid, "signal_id": signal["id"], "status": {"$in": ["open", "reconciling"]}}, {"_id": 0, "id": 1})
            if not active:
                await db.signals.update_one({"user_id": uid, "id": signal["id"]}, {"$set": {"status": "skipped", "note": "Зависшее локальное ожидание сброшено вручную; повторной ставки нет", "reset_at": iso()}})
        await enable(uid, counts)
        if counts.get("pending"):
            warnings.append("Неподтверждённые заявки сохранены на сверке. Новые ставки соответствующих каналов приостановлены.")
        await db.recovery_jobs.update_one(q, {"$set": {"state": "partial" if warnings else "completed", "stage": "Сверка завершена, каналы включены",
            "counts": counts, "warnings": warnings, "completed_at": iso()}})
        from elog import event
        await event(uid, "pocket", "warn", "Принудительное включение каналов пользователем", f"Сверка: {counts}. Выбор DEMO/REAL сохранён.")
    except Exception as e:
        import traceback
        logging.getLogger("recovery").error("Recovery %s failed (%s); frames=%s", job_id, type(e).__name__, traceback.extract_tb(e.__traceback__).format())
        await db.recovery_jobs.update_one(q, {"$set": {"state": "error", "stage": "Восстановление прервано", "warnings": warnings + [f"Ошибка: {type(e).__name__}"], "counts": counts, "completed_at": iso()}})
    finally:
        await update_settings(uid, {"recovery_running_until": None})
        await db.recovery_locks.update_one({"_id": uid, "job_id": job_id}, {"$set": {"until": iso()}})


async def enable(uid, counts):
    s, stamp = await get_settings(uid), iso()
    fields = {"auto_trade": True, "loss_block": None, "limits_reset_at": stamp, "force_enable_at": stamp, "focus": None, "real_mg_step": 0}
    since = dict(s.get("streak_since") or {})
    for key in CHANNEL_KEYS:
        channels = s.get(key, [])
        for c in channels:
            c["real"] = True
            c.pop("auto_disabled_at", None)
            since[str(c["id"])] = stamp
        fields[key] = channels
    fields["streak_since"] = since
    fields["po_accounts"] = [{**a, "mg_step": 0} for a in s.get("po_accounts", [])]
    await update_settings(uid, fields)
    await db.own_signals.update_many({"user_id": uid}, {"$set": {"real": True}})
    async for p in db.projects.find({"user_id": uid}, {"_id": 0}):
        st = dict(p.get("series_state") or {})
        # An interrupted series counter is reset only when no live or unresolved broker trade remains.
        active = await db.trades.count_documents({"user_id": uid, "project_id": p["id"], "status": {"$in": ["open", "reconciling"]}})
        st["paused_until"] = None
        if not active:
            st.update(open=0, n=0, pnl=0, today=0)
        await db.projects.update_one({"user_id": uid, "id": p["id"]}, {"$set": {"enabled": True, "limits_reset_at": stamp, "series_state": st}})
    counts["channels_enabled"] = sum(len(fields[k]) for k in CHANNEL_KEYS)
    counts["projects_enabled"] = await db.projects.count_documents({"user_id": uid})
    import focus
    focus._cache.pop(uid, None)
    await focus._apply_yt()
