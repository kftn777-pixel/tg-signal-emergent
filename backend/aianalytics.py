"""«ИИ аналитика»: DEMO/REAL vs virtual divergence, channel/pair stability, toggleable improvements."""
import logging
import statistics
import uuid
from collections import defaultdict
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from auth import get_current_user
from db import db, get_settings, iso, now, update_settings

log = logging.getLogger("aianalytics")
router = APIRouter(prefix="/api/ai-analytics")

LISTS = ("tg_channels", "yt_channels", "own_channels")
SETTING_KEYS = {"mult": float, "sequential": bool, "candle_sync": bool, "snap_guard": bool,
                "exp_override": bool, "exp_override_s": int}
SYS = """Ты — аналитик автоторговли бинарными опционами (Pocket Option). Тебе дают агрегированную статистику:
сравнение реальных сделок (DEMO и REAL счёт) с виртуальными по тем же сигналам, причины расхождений,
устойчивость каналов и пар (прибыль, WR, доля прибыльных дней, просадка).
Ответь СТРОГО JSON:
{"summary": "2-4 предложения простым языком",
 "divergence_reasons": [{"title": "...", "detail": "...", "share": число 0-100 или null}],
 "hints": ["конкретная подсказка, как убрать расхождение", ...],
 "stable": [{"channel_id": "...", "asset": "пара или null", "why": "..."}],
 "actions": [{"type": "channel_real"|"pair_block"|"channel_setting", "channel_id": "...", "asset": "только для pair_block",
              "key": "только для channel_setting: mult|sequential|candle_sync|snap_guard|exp_override|exp_override_s",
              "value": значение, "title": "коротко что сделать", "reason": "почему, с цифрами", "gain": ожидаемый прирост $ или null}]}
Правила: предлагай только действия по channel_id из входных данных; channel_real=false — отключить реальные ставки
убыточного канала, true — включить устойчиво прибыльный; pair_block — отключить реальные ставки по паре в канале,
если пара стабильно в минусе (>=8 сделок); mult — множитель ставки 0.1-5 (повышать только устойчивым каналам).
Не больше 12 действий. Не выдумывай цифры."""


def _key(cid) -> str:
    return str(cid)


def _day(ts: str) -> str:
    return (ts or "")[:10]


def _stab(rows: list) -> dict:
    closed = [r for r in rows if r.get("result") in ("win", "loss", "draw")]
    wins = sum(r["result"] == "win" for r in closed)
    dec = sum(r["result"] != "draw" for r in closed)
    profit = round(sum(r.get("profit") or 0 for r in closed), 2)
    days = defaultdict(float)
    eq, peak, dd = 0.0, 0.0, 0.0
    for r in sorted(closed, key=lambda r: r.get("opened_at") or ""):
        days[_day(r.get("opened_at"))] += r.get("profit") or 0
        eq += r.get("profit") or 0
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    pos_days = sum(v > 0 for v in days.values())
    return {"n": len(closed), "wr": round(wins / dec * 100, 1) if dec else None, "profit": profit,
            "days": len(days), "pos_days_pct": round(pos_days / len(days) * 100) if days else None,
            "max_dd": round(dd, 2), "score": round(profit / (dd + 1) * (pos_days / len(days) if days else 0), 2)}


async def _collect(uid: str, days: int) -> dict:
    since = iso(now() - timedelta(days=days))
    real = await db.trades.find({"user_id": uid, "kind": "pocket", "opened_at": {"$gte": since}},
                                {"_id": 0}).to_list(20000)
    sig_ids = list({t["signal_id"] for t in real if t.get("signal_id")})
    virt = defaultdict(list)
    for i in range(0, len(sig_ids), 1000):
        async for v in db.trades.find({"user_id": uid, "kind": "virtual", "signal_id": {"$in": sig_ids[i:i + 1000]}}, {"_id": 0}):
            virt[v["signal_id"]].append(v)
    pairs = {"demo": defaultdict(int), "real": defaultdict(int)}
    lag = {"match": [], "diff": []}
    payout_gap, errors, examples = [], defaultdict(int), []
    for t in real:
        acc = "real" if t.get("account") == "real" else "demo"
        if t.get("status") in ("error", "skipped"):
            errors[(t.get("error") or "без описания")[:90]] += 1
            pairs[acc]["not_opened"] += 1
            continue
        if t.get("status") != "closed":
            continue
        vs = [v for v in virt.get(t.get("signal_id"), []) if v.get("status") == "closed" and v.get("strategy") != "real_shadow"]
        v = next((x for x in vs if x.get("strategy") == t.get("strategy")), vs[0] if vs else None)
        if not v:
            pairs[acc]["no_virtual"] += 1
            continue
        # virtual rows are later overwritten with the broker result; «was» keeps the original virtual outcome
        vres = (v.get("broker_synced") or {}).get("was") or v.get("result")
        same = vres == t.get("result")
        pairs[acc]["same" if same else f"virt_{vres}_real_{t.get('result')}"] += 1
        lg = (t.get("delay") or {}).get("lag_s")
        if isinstance(lg, (int, float)):
            lag["match" if same else "diff"].append(lg)
        if v.get("payout") and t.get("amount") and t.get("result") == "win" and t.get("profit"):
            payout_gap.append(float(v["payout"]) - t["profit"] / t["amount"] * 100)
        if not same and len(examples) < 15:
            examples.append({"account": acc, "channel": t.get("channel"), "asset": t.get("asset"), "virt": vres,
                             "real": t.get("result"), "lag_s": lg, "virt_open": v.get("open_price"), "virt_close": v.get("close_price"),
                             "at": (t.get("opened_at") or "")[:16]})
    by_ch, by_pair = defaultdict(list), defaultdict(list)
    titles = {}
    for t in real:
        if t.get("status") == "closed" and t.get("channel_id") is not None:
            by_ch[_key(t["channel_id"])].append(t)
            by_pair[(_key(t["channel_id"]), t.get("asset"))].append(t)
            titles[_key(t["channel_id"])] = t.get("channel")
    s = await get_settings(uid)
    chans = {_key(c["id"]): (lst, c) for lst in LISTS for c in s.get(lst, [])}
    ch_rows = [{"channel_id": k, "channel": titles.get(k) or (chans.get(k, (0, {}))[1].get("title")), "real_on": chans.get(k, (0, {}))[1].get("real", True),
                "mult": chans.get(k, (0, {}))[1].get("mult", 1.0), **_stab(v)} for k, v in by_ch.items()]
    ch_rows.sort(key=lambda r: -r["score"])
    pair_rows = [{"channel_id": k[0], "channel": titles.get(k[0]), "asset": k[1], **_stab(v)} for k, v in by_pair.items() if len(v) >= 5]
    pair_rows.sort(key=lambda r: r["profit"])
    med = lambda xs: round(statistics.median(xs), 2) if xs else None  # noqa: E731
    return {"days": days, "real_total": len(real),
            "accounts": {a: dict(p) for a, p in pairs.items()},
            "lag_median": {"same_result": med(lag["match"]), "different_result": med(lag["diff"])},
            "payout_gap_median": med(payout_gap),
            "not_opened": sorted(({"reason": k, "n": v} for k, v in errors.items()), key=lambda r: -r["n"])[:10],
            "examples": examples, "channels": ch_rows[:40], "pairs_worst": pair_rows[:20], "pairs_best": pair_rows[-20:][::-1]}


def _valid_action(a: dict, chans: dict) -> dict | None:
    cid = _key(a.get("channel_id"))
    if cid not in chans:
        return None
    t = a.get("type")
    out = {"id": uuid.uuid4().hex[:10], "type": t, "channel_id": cid, "channel": chans[cid][1].get("title"),
           "title": str(a.get("title") or "")[:160], "reason": str(a.get("reason") or "")[:400],
           "gain": a.get("gain") if isinstance(a.get("gain"), (int, float)) else None, "on": False}
    if t == "channel_real":
        return {**out, "value": bool(a.get("value"))}
    if t == "pair_block" and a.get("asset"):
        return {**out, "asset": str(a["asset"])[:40], "value": True}
    if t == "channel_setting" and a.get("key") in SETTING_KEYS:
        try:
            v = SETTING_KEYS[a["key"]](a.get("value"))
        except (TypeError, ValueError):
            return None
        if a["key"] == "mult":
            v = max(0.1, min(5.0, v))
        if a["key"] == "exp_override_s":
            v = max(5, min(3600, v))
        return {**out, "key": a["key"], "value": v}
    return None


async def _set_channel(uid: str, cid: str, fn) -> None:
    s = await get_settings(uid)
    for lst in LISTS:
        rows = s.get(lst, [])
        for c in rows:
            if _key(c["id"]) == cid:
                fn(c)
                await update_settings(uid, {lst: rows})
                return
    raise HTTPException(404, "Канал больше не найден")


async def _toggle(uid: str, a: dict, on: bool) -> dict:
    """Applies (on) or restores the remembered value (off)."""
    def apply(c):
        if a["type"] == "pair_block":
            blocked = [x for x in c.get("blocked_assets", []) if x != a["asset"]]
            c["blocked_assets"] = blocked + ([a["asset"]] if on else [])
            return
        k = "real" if a["type"] == "channel_real" else a["key"]
        if on:
            a["prev"] = c.get(k, True if k == "real" else None)
            c[k] = a["value"]
        elif "prev" in a:
            if a["prev"] is None:
                c.pop(k, None)
            else:
                c[k] = a["prev"]
    await _set_channel(uid, a["channel_id"], apply)
    if a["type"] == "channel_real" and a["channel_id"].startswith("own:"):
        real = a["value"] if on else a.get("prev", True)
        await db.own_signals.update_one({"user_id": uid, "id": a["channel_id"][4:]}, {"$set": {"real": bool(real)}})
    return {**a, "on": on, "toggled_at": iso()}


@router.get("/settings-history")
async def settings_history(days: int = Query(30, ge=1, le=180), u: dict = Depends(get_current_user)):
    """Log of on/off changes of system and channel settings, each scored against trades made before vs after."""
    uid = u["user_id"]
    since = iso(now() - timedelta(days=days))
    rows = await db.settings_log.find({"user_id": uid, "at": {"$gte": since}}, {"_id": 0}).sort("at", -1).to_list(500)
    if not rows:
        return {"events": [], "days": days}
    # per channel+key: compare closed pocket-trade WR/profit in a window before vs after each change
    trades = await db.trades.find({"user_id": uid, "kind": "pocket", "status": "closed", "opened_at": {"$gte": since}},
                                  {"_id": 0, "opened_at": 1, "channel_id": 1, "result": 1, "profit": 1}).to_list(20000)
    events = []
    for r in rows:
        at = _dt(r["at"])
        cid = str(r.get("channel_id")) if r.get("scope") == "channel" else None
        sel = [x for x in trades if (cid is None or str(x.get("channel_id")) == cid)]
        pre = [x for x in sel if at - timedelta(days=3) <= _dt(x["opened_at"]) < at]
        post = [x for x in sel if at <= _dt(x["opened_at"]) < at + timedelta(days=3)]
        def sc(lst):
            if len(lst) < 3:
                return None
            w = sum(1 for x in lst if x.get("result") == "win")
            d = sum(1 for x in lst if x.get("result") in ("win", "loss"))
            return {"n": len(lst), "wr": round(w / d * 100, 1) if d else None, "profit": round(sum(x.get("profit") or 0 for x in lst), 2)}
        b, a = sc(pre), sc(post)
        verdict = None
        if b and a:
            d_wr = round(a["wr"] - b["wr"], 1)
            d_pr = round(a["profit"] - b["profit"], 2)
            verdict = "up" if d_wr > 3 or (abs(d_wr) <= 3 and d_pr > 0.5) else ("down" if d_wr < -3 or (abs(d_wr) <= 3 and d_pr < -0.5) else "flat")
            events.append({**r, "before": b, "after": a, "wr_delta": d_wr, "profit_delta": d_pr, "verdict": verdict})
        else:
            events.append({**r, "before": b, "after": a, "wr_delta": None, "profit_delta": None, "verdict": None})
    return {"events": events, "days": days}


def _dt(ts: str):
    from datetime import datetime
    try:
        return datetime.fromisoformat(ts)
    except (ValueError, TypeError):
        return None


@router.get("")
async def get_report(u: dict = Depends(get_current_user)):
    d = await db.ai_analytics.find_one({"_id": u["user_id"]}, {"_id": 0})
    return d or {"report": None, "actions": [], "auto_apply": False}


@router.post("/run")
async def run(days: int = Query(30, ge=3, le=180), u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    stats = await _collect(uid, days)
    if not stats["real_total"]:
        raise HTTPException(422, f"За {days} дн. нет сделок на DEMO или REAL — анализировать нечего")
    from emergentintegrations.llm.chat import LlmChat, UserMessage
    from llm_cfg import llm_key, model_for
    from llm_json import read_json
    import json
    chat = LlmChat(api_key=llm_key(), session_id=f"aian-{uuid.uuid4()}", system_message=SYS).with_model(*model_for("openai", "gpt-5.4"))
    try:
        ai = await read_json(chat, UserMessage(text=json.dumps(stats, ensure_ascii=False, default=str)), timeout=120)
    except Exception as e:
        log.warning("ai analytics %s: %s", uid[:12], e)
        raise HTTPException(502, "ИИ не ответил или ответил не по формату — попробуйте ещё раз")
    s = await get_settings(uid)
    chans = {_key(c["id"]): (lst, c) for lst in LISTS for c in s.get(lst, [])}
    prev = await db.ai_analytics.find_one({"_id": uid}) or {}
    actions = [x for x in (_valid_action(a, chans) for a in (ai.get("actions") or [])[:12]) if x]
    # Improvements that are still switched on stay listed, so they can always be switched back off.
    kept = [a for a in prev.get("actions", []) if a.get("on")]
    auto = bool(prev.get("auto_apply"))
    if auto:
        actions = [await _toggle(uid, a, True) for a in actions]
    report = {"at": iso(), "days": days, "stats": stats, "summary": str(ai.get("summary") or ""),
              "divergence_reasons": (ai.get("divergence_reasons") or [])[:8], "hints": [str(h) for h in (ai.get("hints") or [])[:10]],
              "stable": (ai.get("stable") or [])[:10]}
    await db.ai_analytics.update_one({"_id": uid}, {"$set": {"report": report, "actions": kept + actions, "auto_apply": auto}}, upsert=True)
    return await get_report(u)


class ToggleIn(BaseModel):
    on: bool


@router.post("/actions/{aid}")
async def toggle(aid: str, body: ToggleIn, u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    d = await db.ai_analytics.find_one({"_id": uid}) or {}
    acts = d.get("actions", [])
    a = next((x for x in acts if x["id"] == aid), None)
    if not a:
        raise HTTPException(404, "Улучшение не найдено — обновите анализ")
    if bool(a.get("on")) != body.on:
        a.update(await _toggle(uid, a, body.on))
    await db.ai_analytics.update_one({"_id": uid}, {"$set": {"actions": acts}})
    return a


@router.post("/actions-all")
async def toggle_all(body: ToggleIn, u: dict = Depends(get_current_user)):
    uid = u["user_id"]
    d = await db.ai_analytics.find_one({"_id": uid}) or {}
    acts = d.get("actions", [])
    for a in acts:
        if bool(a.get("on")) != body.on:
            try:
                a.update(await _toggle(uid, a, body.on))
            except HTTPException:
                continue
    await db.ai_analytics.update_one({"_id": uid}, {"$set": {"actions": acts}})
    return {"actions": acts}


@router.put("/auto")
async def set_auto(body: ToggleIn, u: dict = Depends(get_current_user)):
    await db.ai_analytics.update_one({"_id": u["user_id"]}, {"$set": {"auto_apply": body.on}}, upsert=True)
    return {"auto_apply": body.on}


def pair_blocked(ch: dict | None, asset: str) -> bool:
    return bool(ch) and asset in (ch.get("blocked_assets") or [])

