"""Свои сигналы: самоанализ проигрышных сделок и автокоррекция правил (до 10 000 000 итераций на прибыль)."""
import asyncio
import logging
import random
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import candle_rules as cr
import corr_engine as ce
from auth import get_current_user
from db import db, get_settings, iso
from ownsig import _mine, _pool, _uid

log = logging.getLogger("owncorr")
router = APIRouter(prefix="/api/own")
ITERS, MAX_ITERS, LOG_MAX, CHUNK_SEC = 100, 10_000_000, 400, 3.0
_busy: set = set()


def _cfg(c: dict) -> dict:
    return {"iters": int(c.get("iters") or ITERS), "auto_iters": bool(c.get("auto_iters")), "step_pct": float(c.get("step_pct") or 0)}


def _patience(done: int) -> int:
    return max(500, done // 3)


def _thin(log: list) -> list:
    while len(log) > LOG_MAX:
        log = log[:-1][::2] + [log[-1]]
    return log


async def _raw(uid: str, d: dict) -> list:
    tfs = d.get("timeframes") or [60, 300, 900]
    return await db.own_candles.find({"user_id": uid, "tf": {"$in": tfs}}, {"_id": 0, "asset": 1, "tf": 1, "candles": 1}).to_list(500)


async def _run(fn, *a):
    return await asyncio.get_running_loop().run_in_executor(_pool(), fn, *a)


def _changes(old: dict, new: dict) -> list:
    out = []
    for a, b in zip(old.get("conditions") or [], new.get("conditions") or []):
        if bool(a.get("off")) != bool(b.get("off")):
            out.append(f"{cr.describe(a)} — {'выключено' if b.get('off') else 'включено'}")
        elif a != b:
            out.append(f"{cr.describe(a)} → {cr.describe(b)}")
    for b in (new.get("conditions") or [])[len(old.get("conditions") or []):]:
        if not b.get("off"):
            out.append(f"добавлен фильтр: {cr.describe(b)}")
    for k, name in (("expiry_mode", "режим экспирации"), ("expiry_candles", "экспирация, свечей"), ("expiry_mult", "множитель экспирации")):
        if old.get(k) != new.get(k):
            out.append(f"{name}: {old.get(k, '—')} → {new.get(k)}")
    if (old.get("skip_hours_utc") or []) != (new.get("skip_hours_utc") or []):
        out.append(f"не торговать в часы (UTC): {', '.join(f'{h:02d}' for h in new.get('skip_hours_utc') or []) or 'нет'}")
    return out


async def run_correction(uid: str, sid: str, claimed: bool = False) -> None:
    if not claimed:
        if (uid, sid) in _busy:
            return
        _busy.add((uid, sid))
    try:
        d = await db.own_signals.find_one({"user_id": uid, "id": sid}, {"_id": 0})
        raw = await _raw(uid, d)
        rules = d["rules"]
        cfg = _cfg(d.get("corr") or {})
        total = MAX_ITERS if cfg["auto_iters"] else min(MAX_ITERS, cfg["iters"])
        base = await _run(ce.baseline, raw, rules)
        state = {"best": rules, "best_score": base, "iter": 0, "seed": random.randint(1, 10 ** 6), "log": [], "hours_bad": None,
                 "step_pct": cfg["step_pct"], "last_gain": 0}
        await db.own_signals.update_one({"id": sid}, {"$set": {"corr.running": True, "corr.iter": 0, "corr.total": total, "corr.started": iso(),
                                                               "corr.before": base, "corr.error": None, "corr.log": [], "corr.stop": False, "corr.stopped_by": None}})
        log_all, chunk, stopped_by = [], 5, "limit"
        while state["iter"] < total:
            state = await _run(ce.optimize_chunk, raw, state, min(chunk, total - state["iter"]))
            chunk = max(1, min(50_000, int(CHUNK_SEC * 1000 / max(0.05, state["ms"]))))
            log_all = _thin(log_all + state["log"])
            left = (total - state["iter"]) * state["ms"] / 1000
            cur = await db.own_signals.find_one_and_update(
                {"id": sid}, {"$set": {"corr.iter": state["iter"], "corr.log": log_all, "corr.best": state["best_score"], "corr.step_now": round(state["scale"] * 100, 1),
                                      "corr.ms_per_iter": round(state["ms"], 2), "corr.eta_sec": int(left), "corr.last_gain": state["last_gain"]}},
                projection={"_id": 0, "corr.stop": 1})
            if ((cur or {}).get("corr") or {}).get("stop"):
                stopped_by = "user"
                break
            if cfg["auto_iters"] and state["iter"] - state["last_gain"] >= _patience(state["iter"]):
                stopped_by = "plateau"
                break
        best, bs = state["best"], state["best_score"]
        better = bs["train"]["profit"] > base["train"]["profit"] and bs["test"]["profit"] >= base["test"]["profit"] and bs["profit"] > base["profit"]
        res = {"running": False, "finished": iso(), "after": bs, "changes": _changes(rules, best), "applied": better, "stop": False,
               "stopped_by": stopped_by, "done_iters": state["iter"], "total": state["iter"] if stopped_by != "limit" else total,
               "reason": "правила улучшены и применены" if better else "лучший вариант не дал прироста на проверочной (последние 30% свечей) части — оставлены прежние правила"}
        upd = {f"corr.{k}": v for k, v in res.items()}
        if better:
            upd.update({"rules": best, "corr.rules_before": rules, "corr.applied_at": iso()})
        await db.own_signals.update_one({"id": sid}, {"$set": upd})
        log.info("own corr %s: %s → %s applied=%s", sid, base["profit"], bs["profit"], better)
    except Exception as e:
        log.exception("own corr")
        await db.own_signals.update_one({"id": sid}, {"$set": {"corr.running": False, "corr.error": str(e)[:200] or type(e).__name__}})
    finally:
        _busy.discard((uid, sid))


@router.get("/signals/{sid}/losses")
async def losses(sid: str, u: dict = Depends(get_current_user)):
    d = await _mine(_uid(u), sid)
    if not d.get("rules"):
        raise HTTPException(400, "Сначала обучите сигнал")
    raw = await _raw(_uid(u), d)
    if not raw:
        raise HTTPException(400, "Нет свечей истории — сначала запустите «Проверить на истории»")
    off = datetime.now(ZoneInfo((await get_settings(_uid(u)))["signal_tz"])).utcoffset().total_seconds() // 3600
    return await _run(ce.analyze, raw, d["rules"], int(off))


@router.get("/signals/{sid}/correction")
async def corr_view(sid: str, u: dict = Depends(get_current_user)):
    d = await _mine(_uid(u), sid)
    c = d.get("corr") or {}
    if c.get("running") and (_uid(u), sid) not in _busy:
        c = {**c, "running": False, "error": c.get("error") or "коррекция прервана (перезапуск сервера) — включите ещё раз"}
    return {**{k: v for k, v in c.items() if k != "rules_before"}, **_cfg(c), "max_iters": MAX_ITERS, "can_rollback": bool(c.get("rules_before")),
            "rules_text": [("[выкл] " if k.get("off") else "") + cr.describe(k) for k in (d.get("rules") or {}).get("conditions", [])]}


class CorrIn(BaseModel):
    on: bool


class CorrCfgIn(BaseModel):
    iters: int = Field(ITERS, ge=1, le=MAX_ITERS)
    auto_iters: bool = False
    step_pct: float = Field(0, ge=0, le=50)


@router.put("/signals/{sid}/correction/config")
async def corr_config(sid: str, body: CorrCfgIn, u: dict = Depends(get_current_user)):
    await _mine(_uid(u), sid)
    await db.own_signals.update_one({"user_id": _uid(u), "id": sid}, {"$set": {f"corr.{k}": v for k, v in body.model_dump().items()}})
    return body.model_dump()


@router.post("/signals/{sid}/correction/stop")
async def corr_stop(sid: str, u: dict = Depends(get_current_user)):
    await _mine(_uid(u), sid)
    if (_uid(u), sid) not in _busy:
        raise HTTPException(400, "Коррекция сейчас не идёт")
    await db.own_signals.update_one({"user_id": _uid(u), "id": sid}, {"$set": {"corr.stop": True}})
    return {"ok": True}


@router.post("/signals/{sid}/correction")
async def corr_set(sid: str, body: CorrIn, u: dict = Depends(get_current_user)):
    uid = _uid(u)
    d = await _mine(uid, sid)
    if body.on:
        if not d.get("rules"):
            raise HTTPException(400, "Сначала обучите сигнал")
        if not await db.own_candles.count_documents({"user_id": uid}):
            raise HTTPException(400, "Нет свечей истории — сначала запустите «Проверить на истории»")
    total = MAX_ITERS if _cfg(d.get("corr") or {})["auto_iters"] else min(MAX_ITERS, _cfg(d.get("corr") or {})["iters"])
    await db.own_signals.update_one({"id": sid}, {"$set": {"corr.on": body.on, **({} if body.on else {"corr.stop": True}), **({"corr.running": True, "corr.iter": 0, "corr.total": total, "corr.log": [], "corr.after": None,
                                                                                 "corr.best": None, "corr.reason": None, "corr.changes": [], "corr.error": None,
                                                                                 "corr.finished": None} if body.on and (uid, sid) not in _busy else {})}})
    if body.on and (uid, sid) not in _busy:
        _busy.add((uid, sid))
        asyncio.create_task(run_correction(uid, sid, claimed=True))
    return {"on": body.on, "running": body.on}


@router.post("/signals/{sid}/correction/rollback")
async def corr_rollback(sid: str, u: dict = Depends(get_current_user)):
    d = await _mine(_uid(u), sid)
    prev = (d.get("corr") or {}).get("rules_before")
    if not prev:
        raise HTTPException(400, "Нечего откатывать")
    await db.own_signals.update_one({"id": sid}, {"$set": {"rules": prev, "corr.rules_before": None, "corr.applied": False,
                                                           "corr.reason": "откат к правилам до коррекции", "corr.on": False}})
    return {"ok": True}
