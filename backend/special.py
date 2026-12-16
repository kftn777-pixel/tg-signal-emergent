"""Спецпроекты: dedicated high-speed copiers (screen → Pocket Option) with their own PO connection and own ledger."""
from llm_cfg import stt_key
import asyncio
import logging
import os
import time
import uuid
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field, model_validator

import prices
import video
from auth import get_current_user
from db import db, get_settings, iso, now
from po_client import PocketManager

log = logging.getLogger("special")
router = APIRouter(prefix="/api/special")
_po: dict = {}
_trader_bal: dict = {}
_thr_cache: dict = {}
_last_asset: dict = {}


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    url: str = Field("", max_length=300)
    enabled: bool = True
    min_stake: float = Field(1, ge=1)
    max_stake: float = Field(50, ge=1)
    daily_stop: float = Field(0, ge=0)
    reverse_mode: str = Field("off", pattern="^(off|on|auto|series|ai)$")
    vol_skip: bool = True
    vol_skip_main: bool = True
    min_payout: float = Field(80, ge=0, le=100)
    payout_auto: bool = True
    zone_auto: bool = False
    zone_real: bool = False
    exp_auto: bool = True
    exp_min_s: int = Field(0, ge=0, le=3600)
    exp_min_vol: str = Field("any", pattern="^(any|low|mid|high)$")
    ahead: bool = False

    @model_validator(mode="after")
    def _range(self):
        if self.min_stake > self.max_stake:
            raise ValueError("Мин. ставка больше макс.")
        return self


def po_of(pid: str) -> PocketManager:
    return _po.setdefault(pid, PocketManager())


async def _mine(uid: str, pid: str) -> dict:
    p = await db.projects.find_one({"id": pid, "user_id": uid}, {"_id": 0})
    if not p:
        raise HTTPException(404, "Проект не найден")
    return p


def _view(p: dict) -> dict:
    po = po_of(p["id"])
    import series
    p = {k: v for k, v in p.items() if k not in ("ssid_demo", "ssid_real")} | {"has_ssid_demo": bool(p.get("ssid_demo")), "has_ssid_real": bool(p.get("ssid_real")), "series_view": series.view(p)}
    return {**p, "po": {"connected": po.connected, "connecting": po.connecting, "account": po.account, "error": po.error}}


@router.get("/projects")
async def list_projects(u: dict = Depends(get_current_user)):
    return [_view(p) for p in await db.projects.find({"user_id": u["user_id"]}, {"_id": 0}).sort("created_at", 1).to_list(50)]


@router.post("/projects")
async def create_project(body: ProjectIn, u: dict = Depends(get_current_user)):
    p = {"id": str(uuid.uuid4()), "user_id": u["user_id"], **body.model_dump(), "account": "demo", "created_at": iso()}
    await db.projects.insert_one(dict(p))
    return _view(p)


@router.put("/projects/{pid}")
async def update_project(pid: str, body: ProjectIn, u: dict = Depends(get_current_user)):
    await _mine(u["user_id"], pid)
    d = body.model_dump()
    if d["payout_auto"]:
        d.pop("min_payout")
    await db.projects.update_one({"id": pid}, {"$set": d})
    return _view(await _mine(u["user_id"], pid))


@router.delete("/projects/{pid}")
async def delete_project(pid: str, u: dict = Depends(get_current_user)):
    await _mine(u["user_id"], pid)
    await _po.pop(pid, PocketManager()).disconnect()
    _trader_bal.pop(pid, None)
    video.STATE.pop((u["user_id"], f"proj:{pid}"), None)
    await db.projects.delete_one({"id": pid})
    return {"ok": True}


_live_cache: dict = {}


@router.get("/projects/{pid}/live")
async def project_live(pid: str, u: dict = Depends(get_current_user)):
    """Is the project's broadcast on air now (for the auto-start button)."""
    p = await _mine(u["user_id"], pid)
    url = (p.get("url") or "").strip()
    if not url:
        return {"live": False, "video_id": None, "fixed": False}
    import re
    m = re.search(r"(?:v=|youtu\.be/|/live/|embed/)([\w-]{11})", url)
    if m:
        return {"live": True, "video_id": m.group(1), "fixed": True}
    import yt_monitor
    t, cached = _live_cache.get(pid, (0.0, None))
    if time.time() - t < 55:
        return {"live": bool(cached), "video_id": cached, "fixed": False}
    try:
        vid = await yt_monitor.find_live(yt_monitor.normalize_link(url))
    except Exception as e:
        log.warning("special live %s: %s", pid, e)
        vid = None
    _live_cache[pid] = (time.time(), vid)
    return {"live": bool(vid), "video_id": vid, "fixed": False}


async def _connect(uid: str, p: dict, account: str) -> None:
    s = await get_settings(uid)
    ssid = p.get(f"ssid_{account}") or (s.get("po_ssid_demo") if account == "demo" else s.get("po_ssid_real"))
    if not ssid:
        raise HTTPException(400, f"Нет сохранённого SSID для {'Demo' if account == 'demo' else 'Real'} — вставьте его один раз на панели Pocket Option")
    try:
        await po_of(p["id"]).connect(ssid, account)
    except Exception as e:
        raise HTTPException(400, f"Pocket Option не подключился: {e}")


class AccountIn(BaseModel):
    account: str = Field(pattern="^(demo|real)$")


class SsidIn(AccountIn):
    ssid: str = Field("", max_length=5000)


@router.post("/projects/{pid}/ssid")
async def set_ssid(pid: str, body: SsidIn, u: dict = Depends(get_current_user)):
    """Own Pocket Option account for this project; empty ssid = back to the main panel's SSID."""
    await _mine(u["user_id"], pid)
    v = body.ssid.strip()
    if v:
        from po_client import fix_ssid
        try:
            v = fix_ssid(v)
        except ValueError as e:
            raise HTTPException(400, str(e))
    await db.projects.update_one({"id": pid}, {"$set": {f"ssid_{body.account}": v}} if v else {"$unset": {f"ssid_{body.account}": ""}})
    po = po_of(pid)
    if po.account == body.account:
        await po.disconnect()
    return _view(await _mine(u["user_id"], pid))


@router.post("/projects/{pid}/account")
async def switch_account(pid: str, body: AccountIn, u: dict = Depends(get_current_user)):
    p = await _mine(u["user_id"], pid)
    await _connect(u["user_id"], p, body.account)
    await db.projects.update_one({"id": pid}, {"$set": {"account": body.account}})
    po = po_of(pid)
    return {**_view({**p, "account": body.account}), "balance": await po.balance()}


def po_symbol(t: dict) -> str:
    from engine import alias_asset
    a = alias_asset(t["asset"])
    if prices.category(a) == "stocks" and not a.startswith("#"):
        a = "#" + a
    return a + ("_otc" if t["otc"] else "")


def stake(p: dict, t: dict, my_bal: float, tr_bal) -> tuple:
    """Same share of the deposit as the trader: trader_amount / trader_balance × my balance."""
    amt, why = p["min_stake"], "минимум (сумма трейдера не прочитана)"
    if t.get("amount") and tr_bal:
        amt, why = t["amount"] / tr_bal * my_bal, f"{t['amount']}/{tr_bal:.0f} × {my_bal:.0f}"
    return round(min(max(amt, p["min_stake"]), p["max_stake"]), 2), why


async def _day_loss(uid: str, pid: str) -> float:
    start = now().replace(hour=0, minute=0, second=0, microsecond=0)
    p = await db.projects.find_one({"user_id": uid, "id": pid}, {"_id": 0, "limits_reset_at": 1}) or {}
    rows = await db.trades.find({"user_id": uid, "project_id": pid, "status": "closed", "opened_at": {"$gte": max(iso(start), p.get("limits_reset_at") or "")}},
                                {"profit": 1}).to_list(5000)
    return -sum(r.get("profit") or 0 for r in rows)


INV = {"win": "loss", "loss": "win", "draw": "draw"}
OPP = {"call": "put", "put": "call"}
BUCKETS = [0, 2000, 3000, 4000, 5000, 7000, 10000]
MIN_N = 20


def _bucket(ms: int) -> int:
    return max(b for b in BUCKETS if ms >= b)


def analyse(rows: list) -> dict:
    """Per latency bucket: result of copying as the trader vs. the opposite direction (real + mirrored virtual)."""
    out = {b: {"from_ms": b, "n": 0, "copy_w": 0, "rev_w": 0, "copy_pl": 0.0, "rev_pl": 0.0} for b in BUCKETS}
    for r in rows:
        if r.get("status") != "closed" or r.get("latency_ms") is None or not r.get("mirror"):
            continue
        real = (r["result"], r.get("profit") or 0)
        mir = (r["mirror"]["result"], r["mirror"]["profit"])
        copy, rev = (mir, real) if r.get("reversed") else (real, mir)
        g = out[_bucket(r["latency_ms"])]
        g["n"] += 1
        g["copy_w"] += copy[0] == "win"
        g["rev_w"] += rev[0] == "win"
        g["copy_pl"] += copy[1]
        g["rev_pl"] += rev[1]
    rows_b = []
    for b in BUCKETS:
        g = out[b]
        n = g["n"]
        rows_b.append({**g, "to_ms": next((x for x in BUCKETS if x > b), None), "copy_wr": round(g["copy_w"] / n * 100, 1) if n else None,
                       "rev_wr": round(g["rev_w"] / n * 100, 1) if n else None, "copy_pl": round(g["copy_pl"], 2), "rev_pl": round(g["rev_pl"], 2),
                       "better": (None if n < MIN_N else "rev" if g["rev_pl"] > g["copy_pl"] else "copy")})
    ok = [g for g in rows_b if g["better"]]
    thr = None
    for i, g in enumerate(ok):
        if g["better"] == "rev" and all(x["better"] == "rev" for x in ok[i:]):
            thr = g["from_ms"]
            break
    total = sum(g["n"] for g in rows_b)
    if not ok:
        text = f"Мало данных: нужно хотя бы {MIN_N} закрытых сделок в одной группе задержки (сейчас всего {total})."
        mode = None
    elif thr == 0:
        text, mode = "Разворот выгоднее при любой задержке — рекомендую режим «Разворот».", "on"
    elif thr:
        text, mode = f"При задержке от {thr / 1000:.0f} сек разворот выгоднее, быстрее — копировать как у трейдера. Рекомендую «Авто по задержке».", "auto"
    else:
        text, mode = "Прямое копирование выгоднее во всех группах с достаточной статистикой — разворот не нужен.", "off"
    return {"buckets": rows_b, "threshold_ms": thr, "recommend": mode, "text": text, "min_n": MIN_N}


_last_pay: dict = {}


async def refresh_threshold(uid: str, pid: str) -> None:
    rows = await db.trades.find({"user_id": uid, "project_id": pid}, {"_id": 0}).sort("opened_at", -1).to_list(2000)
    _thr_cache[pid] = analyse(rows)["threshold_ms"]


async def vol_zone(uid: str, pid: str, asset: str, vol) -> dict | None:
    """Pair volatility at entry, coloured by this project's own losses at that level (pair history, else whole project)."""
    import volatility
    if not vol:
        return None
    rows = await db.trades.find({"user_id": uid, "project_id": pid, "status": "closed", "vol": {"$ne": None}},
                                {"_id": 0, "asset": 1, "vol": 1, "result": 1, "profit": 1}).sort("opened_at", -1).to_list(3000)
    th = volatility.learn([r for r in rows if r["asset"] == asset])
    src = "pair"
    if not (th.get("threshold") or th.get("loss_series_bbw")):
        th, src = volatility.learn(rows), "project"
    z = volatility.zone(th, vol)
    return {**z, "src": src if z["basis"] in ("threshold", "loss_series") else "day"}


async def main_zone(uid: str, asset: str, vol) -> dict | None:
    """Zone by the main panel's history (all channels, fixed demo): this pair first, else its market."""
    import re
    import volatility
    if not vol:
        return None
    base = asset.replace("_otc", "").lstrip("#")
    q = {"kind": "virtual", "strategy": "fixed", "vol": {"$ne": None}}
    th = volatility.learn(await volatility._rows(uid, {**q, "asset": {"$regex": f"^#?{re.escape(base)}(_otc)?$"}}))
    src = "pair"
    if not (th.get("threshold") or th.get("loss_series_bbw")):
        cat = prices.category(base)
        rows = await db.trades.find({"user_id": uid, "status": "closed", "opened_at": {"$gte": iso(now() - timedelta(days=60))}, **q},
                                    {"_id": 0, "vol": 1, "result": 1, "profit": 1, "opened_at": 1, "asset": 1}).sort("opened_at", 1).to_list(20000)
        th, src = volatility.learn([r for r in rows if prices.category(r.get("asset", "")) == cat]), "market"
    z = volatility.zone(th, vol)
    if not z or z["basis"] not in ("threshold", "loss_series"):
        return None
    return {**z, "src": src}


def zone_color(ts: dict, h: int, wd: int):
    """Colour of the chart background at this hour/weekday: red if either half is red, green if any green, else None."""
    if not ts or ts.get("overall") is None:
        return None
    cols = []
    for src, k in ((ts["hours"], h), (ts["days"], wd)):
        c = src.get(str(k))
        if c and c["n"] >= 8 and c["wr"] != ts["overall"]:
            cols.append("green" if c["wr"] > ts["overall"] else "red")
    return "red" if "red" in cols else "green" if "green" in cols else None


_zone_ts: dict = {}


async def zone_now(uid: str, pid: str) -> dict:
    import chartx
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo
    tzn = (await get_settings(uid))["signal_tz"]
    t, ts = _zone_ts.get(pid, (0, None))
    if time.time() - t > 600:
        rows = await db.trades.find({"user_id": uid, "project_id": pid, "status": "closed"}, {"_id": 0, "result": 1, "opened_at": 1, "closed_at": 1}).to_list(5000)
        ts = chartx.time_stats(rows, tzn)
        _zone_ts[pid] = (time.time(), ts)
    n = _dt.now(ZoneInfo(tzn))
    col = zone_color(ts, n.hour, n.weekday())
    p = await db.projects.find_one({"id": pid}, {"_id": 0, "zone_on": 1}) or {}
    on = p.get("zone_on", True) if col is None else col == "green"
    if on != p.get("zone_on", True):
        await db.projects.update_one({"id": pid}, {"$set": {"zone_on": on}})
    return {"color": col, "trading": on, "hour": n.hour, "wd": n.weekday(),
            "hour_wr": (ts or {}).get("hours", {}).get(str(n.hour)), "day_wr": (ts or {}).get("days", {}).get(str(n.weekday())), "overall": (ts or {}).get("overall")}


async def copy_trade(uid: str, p: dict, t: dict, captured: float, tr_bal) -> None:
    settings = await get_settings(uid)
    if (settings.get("recovery_running_until") or "") > iso():
        return
    if await db.trades.find_one({"user_id": uid, "project_id": p["id"], "status": "reconciling", "recovery.state": "pending"}, {"_id": 0, "id": 1}):
        return
    import volatility
    po = po_of(p["id"])
    if p.get("daily_stop") and await _day_loss(uid, p["id"]) >= p["daily_stop"]:
        return
    asset = po_symbol(t)
    exp = t.get("expiry") or 60
    pre_ms = int((time.time() - captured) * 1000)
    vol_task = asyncio.create_task(volatility.indicators(po, asset, asset.replace("_otc", "").lstrip("#")))
    mode = p.get("reverse_mode", "off")
    if mode in ("auto", "series") and p["id"] not in _thr_cache:
        await refresh_threshold(uid, p["id"])
    thr = _thr_cache.get(p["id"])
    rev = mode == "on" or (mode == "auto" and thr is not None and pre_ms >= thr)
    s_gate = None
    if mode == "series":
        import series
        s_gate = await series.gate(uid, p)
        recent = (await db.trades.find({"user_id": uid, "project_id": p["id"]}, {"_id": 0}).sort("opened_at", -1).to_list(series.TREND_N))[::-1]
        rev = series.pick(recent, thr, pre_ms) == "rev"
    direction = OPP[t["direction"]] if rev else t["direction"]
    rec = {"id": str(uuid.uuid4()), "user_id": uid, "kind": "special", "project_id": p["id"], "account": p.get("account", "demo"),
           "asset": asset, "direction": direction, "trader_direction": t["direction"], "reversed": rev, "reverse_mode": mode, "amount": None, "expiry_seconds": exp, "stake_basis": None,
           "trader_amount": t.get("amount"), "trader_balance": tr_bal, "status": "open", "result": None, "profit": None,
           "opened_at": iso(), "closed_at": None, "error": None, **({"chart": t["chart"]} if t.get("chart") else {}),
           **({"ahead": True} if t.get("ahead") else {})}
    otc_stop = await volatility.otc_stop_reason(uid, settings)
    if otc_stop:
        ov = otc_stop["vol"] or {}
        rec.update(status="skipped", skip_reason="otc_volatility", closed_at=iso(),
                   error=f"Стоп по волатильности OTC ({ov.get('asset', 'OTC')}): σ {otc_stop['value']:.3f} ≥ порога {otc_stop['level']:.3f}")
        await db.trades.insert_one(dict(rec))
        return
    z_gate = None
    if p.get("zone_auto") and p.get("zone_real") and not s_gate:
        zn = await zone_now(uid, p["id"])
        if not zn["trading"]:
            z_gate = "Авто-стоп: красная зона фона графика (неудачные по истории час/день) — жду зелёную"
    if s_gate or z_gate:
        import series
        rec.update(status="skipped", skip_reason="series" if s_gate else "zone", error=s_gate or z_gate, closed_at=iso(), latency_ms=pre_ms)
        await db.trades.insert_one(dict(rec))
        if po.connected:
            asyncio.create_task(series.virtual(po, rec["id"], asset, t["direction"], exp, p.get("min_stake") or 1, _last_pay.get(asset, 80)))
        return
    await db.trades.insert_one(dict(rec))
    vz = None
    try:
        if not po.connected:
            try:
                await _connect(uid, p, p.get("account", "demo"))
            except HTTPException as e:
                raise RuntimeError(e.detail)
        t_chk = time.time()
        mp = p.get("min_payout", 80)

        async def _pay():
            try:
                return await asyncio.wait_for(po.payout(asset), 4) if mp or mode == "ai" else None
            except Exception as e:
                log.info("special payout: %s", e)

        async def _vol():
            try:
                return await asyncio.wait_for(asyncio.shield(vol_task), 6) if p.get("vol_skip", True) or p.get("vol_skip_main", True) or p.get("exp_auto", True) or p.get("exp_min_vol", "any") != "any" or mode == "ai" else None
            except Exception as e:
                log.info("special vol pre: %s", e)

        pay, vol_now = await asyncio.gather(_pay(), _vol())
        if pay is not None:
            await db.trades.update_one({"id": rec["id"]}, {"$set": {"payout": pay}})
            if mp and float(pay) < mp:
                    await db.trades.update_one({"id": rec["id"]}, {"$set": {"status": "skipped", "skip_reason": "payout", "closed_at": iso(),
                                                                             "error": f"Пропуск: выплата {pay}% ниже порога {mp:g}%"}})
                    return
        if p.get("vol_skip", True) and vol_now:
            vz, zm = await asyncio.gather(vol_zone(uid, p["id"], asset, vol_now), main_zone(uid, asset, vol_now) if p.get("vol_skip_main", True) else asyncio.sleep(0))
        else:
            zm = await main_zone(uid, asset, vol_now) if p.get("vol_skip_main", True) and vol_now else None
        if p.get("vol_skip", True):
            if vz and vz.get("danger"):
                await db.trades.update_one({"id": rec["id"]}, {"$set": {"status": "skipped", "skip_reason": "vol", "vol": vz, "closed_at": iso(),
                                                                         "error": "Пропуск: σ пары в красной зоне на входе"}})
                return
        if p.get("vol_skip_main", True):
            if zm:
                await db.trades.update_one({"id": rec["id"]}, {"$set": {"vol_main": zm}})
                if zm.get("danger"):
                    await db.trades.update_one({"id": rec["id"]}, {"$set": {"status": "skipped", "skip_reason": "vol_main", "closed_at": iso(),
                                                                             "error": f"Пропуск: красная зона σ по истории основной панели ({'пара' if zm['src'] == 'pair' else 'рынок'})"}})
                    return
        if p.get("exp_auto", True) or p.get("exp_min_s"):
            import expvol
            why = await expvol.gate(uid, p, exp, vol_now)
            if why:
                await db.trades.update_one({"id": rec["id"]}, {"$set": {"status": "skipped", "skip_reason": "exp_vol", "closed_at": iso(), "error": why,
                                                                         **({"vol": vz} if vz else {})}})
                return
        if mode == "ai":
            import aitrade
            import series
            vmix = {**(vz or {}), **(vol_now or {})} or None
            dec, info, pg = await aitrade.gate(uid, p, t, captured, exp, vmix, pay)
            await db.trades.update_one({"id": rec["id"]}, {"$set": {"ai": info, "ping": pg, **({"vol": vmix} if vmix else {})}})
            if dec == "pause":
                await db.trades.update_one({"id": rec["id"]}, {"$set": {"status": "skipped", "skip_reason": "ai", "closed_at": iso(),
                                                                         "error": f"ИИ: пауза — шанс как у трейдера {info['p_copy']}%, разворота {info['p_rev']}%, нужно ≥{info['be'] + aitrade.MARGIN * 100:.1f}%"}})
                asyncio.create_task(series.virtual(po, rec["id"], asset, t["direction"], exp, p.get("min_stake") or 1, float(pay or 80)))
                return
            if dec == "rev":
                rev, direction = True, OPP[t["direction"]]
                await db.trades.update_one({"id": rec["id"]}, {"$set": {"direction": direction, "reversed": True}})
        checks_ms = int((time.time() - t_chk) * 1000)
        my_bal = await po.balance()
        if not my_bal:
            raise RuntimeError("Баланс Pocket Option недоступен — переподключите счёт проекта")
        amount, why = stake(p, t, my_bal, tr_bal)
        await db.trades.update_one({"id": rec["id"]}, {"$set": {"amount": amount, "stake_basis": why, "account": po.account, "po_identity": getattr(po, "identity", None)}})
        fn = po.client.buy if direction == "call" else po.client.sell
        t_ord = time.time()
        from placement_gate import lock, PlacementPaused
        async with lock(uid):
            fresh = await get_settings(uid)
            project = await db.projects.find_one({"user_id": uid, "id": p["id"]}, {"_id": 0, "enabled": 1})
            pending = await db.trades.find_one({"user_id": uid, "project_id": p["id"], "status": "reconciling", "recovery.state": "pending"}, {"_id": 0, "id": 1})
            if (fresh.get("recovery_running_until") or "") > iso() or not project or not project.get("enabled") or pending:
                raise PlacementPaused("Сверка или пауза проекта — заявка не отправлена")
            try:
                tid, _ = await fn(asset, amount, exp)
            except Exception as e:
                if "not found" not in str(e) or asset.endswith("_otc"):
                    raise
                asset += "_otc"
                tid, _ = await fn(asset, amount, exp)
            await db.trades.update_one({"id": rec["id"], "user_id": uid}, {"$set": {"po_trade_id": str(tid), "asset": asset}})
        t_open = time.time()
        if mode == "series":
            await series.opened(uid, p)
        lat = int((t_open - captured) * 1000)
        parts = {"upload_ms": t.get("upload_ms"), "ai_ms": t.get("ai_ms"), "checks_ms": checks_ms, "order_ms": int((t_open - t_ord) * 1000)}
        await db.trades.update_one({"id": rec["id"]}, {"$set": {"po_trade_id": str(tid), "asset": asset, "latency_ms": lat, "lat_parts": parts, "bal_before": my_bal}})
        import delay
        asyncio.create_task(delay.track(po, rec["id"], asset, direction, delay.trader_ts(captured, t), t_open, exp,
                                        None if rev else t.get("open_price")))
        try:
            await db.trades.update_one({"id": rec["id"]}, {"$set": {"vol": vz or await vol_zone(uid, p["id"], asset, await asyncio.wait_for(vol_task, 15))}})
        except Exception as e:
            log.info("special vol: %s", e)
        try:
            pay = float(await po.payout(asset) or 0)
        except Exception:
            pay = 0
        r = dict(await po.client.check_win(str(tid), timeout_seconds=exp + 90))
        from trade_reconcile import settlement
        verified = settlement(r, {**rec, "po_trade_id": str(tid), "asset": asset, "amount": amount})
        if not verified:
            await db.trades.update_one({"id": rec["id"], "user_id": uid}, {"$set": {"status": "reconciling", "recovery": {
                "state": "pending", "at": iso(), "reason": "Неполный или противоречивый результат брокера"}}})
            return
        profit, res = verified["profit"], verified["result"]
        if res == "win" and amount:
            pay = profit / amount * 100
        pay = pay or _last_pay.get(asset, 0)
        if pay:
            _last_pay[asset] = pay
        mres = INV.get(res, "draw")
        mprofit = round(amount * pay / 100 if mres == "win" else -amount if mres == "loss" else 0, 2)
        mirror = {"direction": OPP[direction], "result": mres, "profit": mprofit} if pay or mres != "win" else None
        try:
            bal_after = await asyncio.wait_for(po.balance(), 5)
        except Exception:
            bal_after = None
        await db.trades.update_one({"id": rec["id"]}, {"$set": {
            "status": "closed", "result": res, "profit": profit, "closed_at": iso(), "payout": round(pay, 1), "mirror": mirror, "bal_after": bal_after}})
        await refresh_threshold(uid, p["id"])
        if mode == "series":
            await series.on_close(p, profit, amount)
        if mode == "ai":
            aitrade._cache.pop(p["id"], None)
    except Exception as e:
        from placement_gate import PlacementPaused
        st = "skipped" if isinstance(e, PlacementPaused) or any(x in str(e) for x in ("market is closed", "not active", "not found")) else "error"
        from elog import event
        await event(uid, "special", "warn" if st == "skipped" else "error", f"Спецпроект {p['name']}: {asset} не скопирован", str(e))
        await db.trades.update_one({"id": rec["id"]}, {"$set": {"status": st, "error": str(e)[:300], "closed_at": iso()}})
        if mode == "series" and "t_open" in locals():
            await series.on_error(p)


class FrameIn(BaseModel):
    image: str = Field(min_length=100, max_length=2_000_000)
    captured_at: Optional[float] = None


class VideoRectIn(BaseModel):
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)


@router.put("/projects/{pid}/video-rect")
async def set_video_rect(pid: str, body: VideoRectIn, u: dict = Depends(get_current_user)):
    await _mine(u["user_id"], pid)
    rect = body.model_dump()
    if rect["x"] + rect["w"] > 1 or rect["y"] + rect["h"] > 1:
        raise HTTPException(422, "Рамка выходит за границы видео")
    await db.projects.update_one({"id": pid, "user_id": u["user_id"]}, {"$set": {"video_rect": rect}})
    return {"video_rect": rect}


@router.delete("/projects/{pid}/video-rect")
async def clear_video_rect(pid: str, u: dict = Depends(get_current_user)):
    await _mine(u["user_id"], pid)
    await db.projects.update_one({"id": pid, "user_id": u["user_id"]}, {"$unset": {"video_rect": ""}})
    return {"video_rect": None}


@router.post("/projects/{pid}/frame")
async def frame(pid: str, body: FrameIn, u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    if await __import__("focus").blocks(uid, f"proj:{pid}"):
        return {"paused": True, "trades": [], "copied": [], "note": "Фокус на другом канале — копирование на паузе"}
    p = await _mine(uid, pid)
    if not p.get("enabled"):
        raise HTTPException(400, "Проект выключен")
    captured = (body.captured_at or time.time() * 1000) / 1000
    t0 = time.time()
    ann = []
    try:
        b64 = body.image.split(",", 1)[-1]
        trades, bal, ann = await video.read_frame_ahead(b64) if p.get("ahead") else (*(await video.read_frame_full(b64)), [])
    except Exception as e:
        log.warning("special frame %s: %s", pid, str(e)[:400])
        raise HTTPException(422, f"Кадр не прочитан: {str(e)[:120]}")
    if trades:
        _last_asset[pid] = (trades[-1]["asset"], trades[-1]["otc"])
    import ahead_live
    for a in ann:
        if ahead_live.fresh_text(f"proj:{pid}", a):
            asyncio.create_task(ahead_live.special_text(uid, p, a, "screen", _last_asset.get(pid)))
    if bal:
        _trader_bal[pid] = bal
    if p.get("reverse_mode") == "ai":
        import aitrade
        aitrade.touch(pid, p.get("account", "demo"))
    fresh = video.new_trades(uid, f"proj:{pid}", trades)
    if p.get("ahead"):
        fresh = [t for t in fresh if not ahead_live.planned_match(f"proj:{pid}", t["asset"], t["direction"])]
    fresh = [t for t in fresh if not await db.trades.find_one({"user_id": uid, "project_id": pid, "status": "open",
                                                               "asset": po_symbol(t), "direction": t["direction"]}, {"_id": 1})]
    ai_ms = int((time.time() - t0) * 1000)
    for t in fresh:
        asyncio.create_task(copy_trade(uid, p, {**t, "ai_ms": ai_ms, "upload_ms": max(0, int((t0 - captured) * 1000))}, captured, _trader_bal.get(pid)))
    return {"trades": trades, "new": fresh, "trader_balance": _trader_bal.get(pid), "ms": int((time.time() - t0) * 1000),
            **video.state(uid, f"proj:{pid}")}


@router.post("/projects/{pid}/audio")
async def audio(pid: str, file: UploadFile = File(...), lang: str = Form("ru"), u: dict = Depends(get_current_user)):
    """Звук эфира спецпроекта → Whisper → «сигнал заранее» (время + направление + экспирация)."""
    import io
    import ahead_live
    from emergentintegrations.llm.openai import OpenAISpeechToText
    from extras import WHISPER_PROMPT, clean_transcript
    uid = u["user_id"]
    if await __import__("focus").blocks(uid, f"proj:{pid}"):
        return {"text": "", "paused": True}
    p = await _mine(uid, pid)
    if not p.get("ahead") or not p.get("enabled"):
        raise HTTPException(400, "Для проекта выключен «сигнал заранее»")
    data = await file.read()
    if len(data) > 3_000_000:
        raise HTTPException(413, "Слишком большой кусок аудио")
    if len(data) < 2000:
        return {"text": ""}
    buf = io.BytesIO(data)
    buf.name = "chunk.webm"
    try:
        r = await OpenAISpeechToText(api_key=stt_key()).transcribe(
            file=buf, model="whisper-1", response_format="verbose_json", language=lang.split("-")[0][:2], prompt=WHISPER_PROMPT, timestamp_granularities=["segment"])
    except Exception as e:
        raise HTTPException(422, f"Распознавание не удалось: {str(e)[:120]}")
    text = clean_transcript(r)
    plan = await ahead_live.special_text(uid, p, text, "voice", _last_asset.get(pid)) if text else None
    return {"text": text, "plan": plan}


@router.get("/projects/{pid}/stats")
async def stats(pid: str, u: dict = Depends(get_current_user)):
    proj = await _mine(u["user_id"], pid)
    rows = await db.trades.find({"user_id": u["user_id"], "project_id": pid}, {"_id": 0}).sort("opened_at", -1).to_list(2000)
    closed = [r for r in rows if r["status"] == "closed"]
    w = sum(r["result"] == "win" for r in closed)
    lo = sum(r["result"] == "loss" for r in closed)
    lat = [r["latency_ms"] for r in rows if r.get("latency_ms")]
    an = analyse(rows)
    vz = [r for r in closed if (r.get("vol") or {}).get("danger") is not None and r["result"] in ("win", "loss")]
    red = [r for r in vz if r["vol"]["danger"]]
    green = [r for r in vz if not r["vol"]["danger"]]
    lr = lambda xs: round(sum(r["result"] == "loss" for r in xs) / len(xs) * 100, 1) if xs else None  # noqa: E731
    vol_sum = {"red": len(red), "red_loss_rate": lr(red), "green": len(green), "green_loss_rate": lr(green)}
    _thr_cache[pid] = an["threshold_ms"]
    mir = [r["mirror"] for r in closed if r.get("mirror")]
    mw = sum(m["result"] == "win" for m in mir)
    ml = sum(m["result"] == "loss" for m in mir)
    return {"trades": len(closed), "wins": w, "losses": lo, "winrate": round(w / (w + lo) * 100, 1) if w + lo else 0,
            "profit": round(sum(r.get("profit") or 0 for r in closed), 2), "open": sum(r["status"] == "open" for r in rows),
            "errors": sum(r["status"] in ("error", "skipped") and r.get("skip_reason") not in ("vol", "payout", "vol_main", "series", "zone", "exp_vol", "ai") for r in rows),
            "vol_skipped": sum(r.get("skip_reason") == "vol" for r in rows),
            "vol_main_skipped": sum(r.get("skip_reason") == "vol_main" for r in rows),
            "exp_vol_skipped": sum(r.get("skip_reason") == "exp_vol" for r in rows),
            "ai_skipped": sum(r.get("skip_reason") == "ai" for r in rows),
            "payout_skipped": sum(r.get("skip_reason") == "payout" for r in rows),
            "latency_avg": round(sum(lat) / len(lat)) if lat else None, "recent": rows[:50], "analysis": an, "vol": vol_sum,
            "mirror": {"trades": len(mir), "wins": mw, "losses": ml, "winrate": round(mw / (mw + ml) * 100, 1) if mw + ml else 0,
                       "profit": round(sum(m["profit"] for m in mir), 2)},
            "delay": __import__("delay").summary(rows), "speed": speed_tips(rows, proj)}


def speed_tips(rows: list, p: dict) -> dict:
    """Where the copy delay comes from and every way to cut it, from in-app switches to hosting on a VPS."""
    import delay
    parts = [r["lat_parts"] for r in rows if r.get("lat_parts")]
    avg = lambda k: round(sum(x.get(k) or 0 for x in parts) / len(parts)) if parts else None  # noqa: E731
    b = {k: avg(k) for k in ("upload_ms", "ai_ms", "checks_ms", "order_ms")}
    lag = delay.summary(rows)
    tips = []
    if b["upload_ms"] is not None and b["upload_ms"] > 400:
        tips.append(("Передача кадра", f"кадр идёт на сервер ~{b['upload_ms']} мс: обведите рамкой только блок открытых сделок (меньше картинка — быстрее), закройте лишние вкладки, используйте проводной интернет."))
    if b["ai_ms"] is not None and b["ai_ms"] > 1500:
        tips.append(("Чтение экрана ИИ", f"ИИ читает кадр ~{b['ai_ms']} мс: узкая рамка вокруг списка сделок ускоряет распознавание в 1.5–2 раза."))
    if b["checks_ms"] is not None and b["checks_ms"] > 700:
        tips.append(("Фильтры перед входом", f"проверки выплаты и σ занимают ~{b['checks_ms']} мс: если важнее скорость, отключите «Пропуск по σ проекта/панели» или поставьте мин. выплату 0."))
    if b["order_ms"] is not None and b["order_ms"] > 600:
        tips.append(("Ответ Pocket Option", f"ставка открывается ~{b['order_ms']} мс — сервер далеко от Pocket Option. VPS в Европе (Франкфурт / Амстердам) обычно даёт 50–150 мс."))
    tips += [
        ("Live-край эфира", "держите эфир на самом «живом» месте (кнопка LIVE на YouTube, скорость 1×); при отставании плеера на 5–20 с сделки трейдера уже идут — часть задержки именно здесь."),
        ("Захват в Chrome", "запускайте копирование в Chrome на этой же вкладке — захват привязан к окну эфира и не теряет рамку при прокрутке."),
        ("Авто-разворот", "при большой задержке включите режим «авто» в развороте — бот сам переворачивает вход, когда задержка выше порога, при котором копия по истории проигрывает."),
        ("VPS для браузера", "вынесите браузер с вкладкой «Спецпроект» на Windows-VPS в Европе рядом с серверами Pocket Option и YouTube: кадры не идут через домашний интернет, задержка стабильная, ПК можно выключать."),
        ("Свой аккаунт PO", "отдельный SSID для проекта (ниже) не делит соединение с основной панелью — нет очереди ставок при одновременных сигналах."),
    ]
    if p.get("reverse_mode") != "auto" and (lag.get("lag_avg") or 0) > 5:
        tips.insert(0, ("Задержка велика", f"средняя задержка от входа трейдера {lag['lag_avg']} с — копия входит по худшей цене; включите авто-разворот или сократите задержку по советам ниже."))
    return {"breakdown": b, "tips": [{"title": t, "text": x} for t, x in tips]}


def _line(label: str, xs: list) -> str:
    d = [r for r in xs if r["result"] in ("win", "loss")]
    wr = sum(r["result"] == "win" for r in d) / len(d) * 100 if d else 0
    return f"{label}: {len(xs)} сд · WR {wr:.1f}% · {sum(r.get('profit') or 0 for r in xs):+.2f}"


async def build_special_report(uid: str, day_start_iso: str) -> str | None:
    projects = await db.projects.find({"user_id": uid}, {"_id": 0}).to_list(50)
    if not projects:
        return None
    lines = [f"🚀 Спецпроекты за {day_start_iso[:10]}"]
    for p in projects:
        rows = await db.trades.find({"user_id": uid, "project_id": p["id"], "opened_at": {"$gte": day_start_iso}}, {"_id": 0}).to_list(5000)
        closed = [r for r in rows if r["status"] == "closed"]
        red = [r for r in closed if (r.get("vol") or {}).get("danger") is True]
        green = [r for r in closed if (r.get("vol") or {}).get("danger") is False]
        skipped = sum(r.get("skip_reason") == "vol" for r in rows)
        pskip = sum(r.get("skip_reason") == "payout" for r in rows)
        mskip = sum(r.get("skip_reason") == "vol_main" for r in rows)
        lines.append(f"\n• {p['name']} ({'REAL' if p.get('account') == 'real' else 'DEMO'})\n  {_line('итого', closed)}"
                     f"\n  🔴 {_line('σ красная', red)}\n  🟢 {_line('σ зелёная', green)}"
                     f"\n  пропущено по σ: {skipped}{'' if p.get('vol_skip', True) else ' (пропуск выкл)'}"
                     f"\n  пропущено по σ основной панели: {mskip}"
                     f"\n  пропущено по выплате <{p.get('min_payout', 80):g}%: {pskip}")
    return "\n".join(lines)


PAY_GRID = [0, 60, 65, 70, 75, 78, 80, 82, 84, 86, 88, 90, 92]


def tune_payout(rows: list, current: float):
    """Best min payout % for the steadiest profit growth on the project's own entered trades. None if < 20 trades."""
    from optimizer import stability
    rows = [r for r in rows if r.get("payout") and r.get("result") in ("win", "loss", "draw")]
    if len(rows) < 20:
        return None
    sim = lambda thr: stability([(r["opened_at"], r.get("profit") or 0) for r in rows if float(r["payout"]) >= thr])  # noqa: E731
    best = {**sim(current), "thr": current}
    for thr in PAY_GRID:
        r = sim(thr)
        if r["trades"] >= 10 and r["score"] > best["score"] + 1e-9:
            best = {**r, "thr": thr}
    base = sim(0)
    return {k: v for k, v in best.items() if k != "score"} | {"base_profit": base["profit"], "base_dd": base["dd"], "n": len(rows), "at": iso()}


async def autotune_payout(uid: str, pid: str = None) -> None:
    for p in await db.projects.find({"user_id": uid, **({"id": pid} if pid else {})}, {"_id": 0, "id": 1, "min_payout": 1, "payout_auto": 1}).to_list(50):
        rows = await db.trades.find({"user_id": uid, "project_id": p["id"], "status": "closed"}, {"_id": 0, "payout": 1, "result": 1, "profit": 1, "opened_at": 1}).to_list(5000)
        rec = tune_payout(rows, float(p.get("min_payout", 80)))
        upd = {"payout_rec": rec}
        if rec and p.get("payout_auto", True):
            upd["min_payout"] = rec["thr"]
        await db.projects.update_one({"id": p["id"]}, {"$set": upd})


class SeriesIn(BaseModel):
    auto: bool = True
    max_day: int = Field(0, ge=0, le=100)
    pause_loss: float = Field(30, ge=0, le=1440)
    pause_win: float = Field(0, ge=0, le=1440)


@router.post("/projects/{pid}/series")
async def set_series(pid: str, body: SeriesIn, u: dict = Depends(get_current_user)):
    await _mine(u["user_id"], pid)
    await db.projects.update_one({"id": pid}, {"$set": {"series": body.model_dump()}})
    if body.auto:
        import series
        await series.autotune(u["user_id"], pid)
    return _view(await _mine(u["user_id"], pid))


@router.post("/projects/{pid}/series-tune")
async def series_tune(pid: str, u: dict = Depends(get_current_user)):
    import series
    await _mine(u["user_id"], pid)
    await series.autotune(u["user_id"], pid)
    return _view(await _mine(u["user_id"], pid))


@router.post("/projects/{pid}/payout-tune")
async def payout_tune(pid: str, u: dict = Depends(get_current_user)):
    await _mine(u["user_id"], pid)
    await autotune_payout(u["user_id"], pid)
    return _view(await _mine(u["user_id"], pid))


async def chart_data(uid: str, pid: str, account: str = None, slot: int = 15) -> dict:
    """Equity of the project (copy) and of the virtual reverse, plus volatility bars — same layout as the main panel."""
    from server import vol_bars
    rows = await db.trades.find({"user_id": uid, "project_id": pid, "$or": [{"status": "closed"}, {"status": "skipped", "virtual": {"$ne": None}}],
                                 **({"account": account} if account else {})}, {"_id": 0}).sort("closed_at", 1).to_list(5000)
    import chartx
    from zoneinfo import ZoneInfo
    tzn = (await get_settings(uid))["signal_tz"]
    tz = ZoneInfo(tzn)
    vb = vol_bars(rows)
    thr = analyse(rows)["threshold_ms"]
    cur, rev, auto, trd, eq = 0.0, 0.0, 0.0, 0.0, [{"n": 0, "copy": 0.0, "reverse": 0.0, "auto": 0.0, "ai": 0.0, "trader": 0.0}]
    n_trd, bal0, bal = 0, {}, {}
    tstats = chartx.time_stats([r for r in rows if r["status"] == "closed"], tzn)
    v2, v2_on, v2_n = 0.0, True, 0
    import aitrade
    ai_pl, ai = aitrade.walk(rows, tz)["pl"], 0.0
    for r in rows:
        g = chartx.tags(r, tz)
        col = zone_color(tstats, g["h"], g["wd"])
        v2_on = v2_on if col is None else col == "green"
        if v2_on:
            out = (r.get("profit") or 0) if r["status"] == "closed" else (r.get("virtual") or {}).get("trader", 0)
            v2 += out or 0
            v2_n += 1
        acc = r.get("account") or "demo"
        b = r.get("bal_after") if r.get("bal_after") is not None else (r["bal_before"] + (r.get("profit") or 0) if r.get("bal_before") is not None else None)
        if b is not None:
            bal0.setdefault(acc, r["bal_before"] if r.get("bal_before") is not None else b - (r.get("profit") or 0))
            bal[acc] = b
        real = r.get("profit") or 0
        mir = (r.get("mirror") or {}).get("profit")
        cur += real
        rev += mir or 0
        as_trader, opposite = (mir, real) if r.get("reversed") else (real, mir)
        flip = thr is not None and r.get("latency_ms") is not None and r["latency_ms"] >= thr
        auto += (opposite if flip else as_trader) or 0
        ai += ai_pl.get(r["id"], 0)
        hyp = (r.get("delay") or {}).get("hyp_result")
        if hyp and r.get("amount"):
            if r.get("reversed"):
                hyp = {"win": "loss", "loss": "win"}.get(hyp, hyp)
            trd += r["amount"] * float(r.get("payout") or 80) / 100 if hyp == "win" else -r["amount"] if hyp == "loss" else 0
            n_trd += 1
        eq.append({"n": len(eq), "time": r.get("closed_at"), **chartx.tags(r, tz), "copy": round(cur, 2), "reverse": round(rev, 2),
                   "auto": round(auto, 2), "ai": round(ai, 2), "trader": round(trd, 2), "v2": round(v2, 2), "zone": col, **{f"bal_{a}": round(v - bal0[a], 2) for a, v in bal.items()},
                   **vb["by_id"].get(r["id"], {})})
    return {"balances": {a: {"start": round(bal0[a], 2), "now": round(bal[a], 2)} for a in bal}, "equity": eq, "vol_link": vb["summary"], "time_stats": tstats, "auto_threshold_ms": thr, "v2_n": v2_n, "zone_now": await zone_now(uid, pid), "trader_n": n_trd,
            "payout": {**chartx.payout_bars(rows, slot, tz), "thr": float((await db.projects.find_one({"id": pid}, {"_id": 0, "min_payout": 1}) or {}).get("min_payout", 80))}}


@router.get("/projects/{pid}/expvol")
async def expvol_table(pid: str, u: dict = Depends(get_current_user)):
    import expvol
    await _mine(u["user_id"], pid)
    return await expvol.table(u["user_id"], pid)


@router.get("/projects/{pid}/chart")
async def chart(pid: str, account: Optional[str] = None, slot: int = 15, u: dict = Depends(get_current_user)):
    await _mine(u["user_id"], pid)
    return await chart_data(u["user_id"], pid, account if account in ("demo", "real") else None, slot if slot in (5, 15) else 15)


@router.get("/projects/{pid}/ai")
async def ai_view(pid: str, u: dict = Depends(get_current_user)):
    import aitrade
    return await aitrade.view(u["user_id"], await _mine(u["user_id"], pid))
