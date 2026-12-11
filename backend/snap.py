"""Снимки графика Pocket Option (свечи + Bollinger + Stochastic + RSI одной картинкой) для каналов Telegram:
ИИ изучает проигрышные сделки канала и перед реальной ставкой оценивает вероятность проигрыша по снимку."""
from llm_cfg import llm_key, model_for
import asyncio
import base64
import io
import json
import logging
import os
import time
import uuid
from datetime import datetime

from emergentintegrations.llm.chat import ImageContent, LlmChat, UserMessage
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

import storage
from auth import get_current_user
from db import db, get_settings, iso, update_settings

log = logging.getLogger("snap")
router = APIRouter(prefix="/api/snap")
N_EACH = 8
_jobs: dict = {}

LEARN_SYS = """You are a binary-options analyst. Each image is a Pocket Option 1-minute chart snapshot taken right BEFORE a trade of one Telegram channel:
candles with Bollinger Bands (20,2), Stochastic (14,3,3) and RSI(14) panels; the vertical dashed line is the entry, the arrow is the trade direction.
Every image is labelled LOSS or WIN. Find what distinguishes LOSING entries from WINNING ones (trend vs direction, position vs bands,
stochastic/RSI extremes and crosses, candle sizes, volatility, entering against momentum, etc.).
Return ONLY JSON: {"lessons": ["short concrete rule in Russian, e.g. 'Покупка, когда цена у верхней полосы Боллинджера и Stoch > 85 — чаще минус'", ...up to 8],
"summary": "2 sentences in Russian"}"""
GATE_SYS = """You are a binary-options risk filter. The image is the current Pocket Option 1-minute chart (candles + Bollinger 20,2, Stochastic 14,3,3, RSI 14)
right before a trade; the arrow shows the intended direction. Using the channel's lessons from its past losing trades, estimate the probability (0-100)
that THIS trade loses. Return ONLY JSON: {"p_loss": 0-100, "why": "one short sentence in Russian"}"""


def _ind(c):
    cl = [x["close"] for x in c]
    bb_m, bb_u, bb_l, k, d, rsi = [], [], [], [], [], []
    for i in range(len(c)):
        w = cl[max(0, i - 19):i + 1]
        m = sum(w) / len(w)
        sd = (sum((x - m) ** 2 for x in w) / len(w)) ** 0.5
        bb_m.append(m)
        bb_u.append(m + 2 * sd)
        bb_l.append(m - 2 * sd)
        hh = max(x["high"] for x in c[max(0, i - 13):i + 1])
        ll = min(x["low"] for x in c[max(0, i - 13):i + 1])
        k.append(100 * (cl[i] - ll) / (hh - ll) if hh > ll else 50)
    ks = [sum(k[max(0, i - 2):i + 1]) / len(k[max(0, i - 2):i + 1]) for i in range(len(k))]
    d = [sum(ks[max(0, i - 2):i + 1]) / len(ks[max(0, i - 2):i + 1]) for i in range(len(ks))]
    g = lo = 0.0
    for i in range(len(cl)):
        ch = cl[i] - cl[i - 1] if i else 0
        g = (g * 13 + max(ch, 0)) / 14
        lo = (lo * 13 + max(-ch, 0)) / 14
        rsi.append(100 - 100 / (1 + g / lo) if lo else 100)
    return bb_m, bb_u, bb_l, ks, d, rsi


def render(c: list, direction: str, title: str) -> bytes:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    bb_m, bb_u, bb_l, k, d, rsi = _ind(c)
    n = len(c)
    fig, ax = plt.subplots(3, 1, figsize=(7, 5.2), dpi=90, sharex=True, gridspec_kw={"height_ratios": [3, 1, 1]})
    fig.patch.set_facecolor("#0b0b0e")
    for a in ax:
        a.set_facecolor("#0b0b0e")
        a.tick_params(colors="#888", labelsize=7)
        for sp in a.spines.values():
            sp.set_color("#333")
    for i, x in enumerate(c):
        col = "#22c55e" if x["close"] >= x["open"] else "#ef4444"
        ax[0].plot([i, i], [x["low"], x["high"]], color=col, lw=0.8)
        ax[0].add_patch(plt.Rectangle((i - 0.35, min(x["open"], x["close"])), 0.7, abs(x["close"] - x["open"]) or 1e-9, color=col))
    ax[0].plot(bb_u, color="#60a5fa", lw=0.8)
    ax[0].plot(bb_m, color="#a1a1aa", lw=0.6, ls=":")
    ax[0].plot(bb_l, color="#60a5fa", lw=0.8)
    last = c[-1]["close"]
    ax[0].annotate("", xy=(n + 1.5, last * (1.0006 if direction == "call" else 0.9994)), xytext=(n + 1.5, last),
                   arrowprops={"color": "#22c55e" if direction == "call" else "#ef4444", "width": 3, "headwidth": 9})
    ax[1].plot(k, color="#f59e0b", lw=0.9)
    ax[1].plot(d, color="#a855f7", lw=0.8)
    ax[2].plot(rsi, color="#38bdf8", lw=0.9)
    for a, lv in ((ax[1], (20, 80)), (ax[2], (30, 70))):
        a.set_ylim(0, 100)
        for y in lv:
            a.axhline(y, color="#444", lw=0.6, ls="--")
    for a in ax:
        a.axvline(n - 0.5, color="#e4e4e7", lw=0.8, ls="--")
    ax[0].set_xlim(-1, n + 3)
    ax[0].set_title(title, color="#ddd", fontsize=9, loc="left")
    ax[1].set_ylabel("Stoch", color="#888", fontsize=7)
    ax[2].set_ylabel("RSI", color="#888", fontsize=7)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
    plt.close(fig)
    return buf.getvalue()


def _rows(raw) -> list:
    out = []
    for r in raw:
        ts = int(r.get("timestamp") or r.get("time") or 0)
        if ts and r.get("open") is not None:
            out.append({"t": ts, "open": float(r["open"]), "close": float(r["close"]), "high": float(r["high"]), "low": float(r["low"])})
    return sorted({x["t"]: x for x in out}.values(), key=lambda x: x["t"])


async def candles_before(po, asset: str, ts: int, n: int = 60) -> list:
    for sym in (asset,) + ((asset + "_otc",) if not asset.endswith("_otc") else ()):
        try:
            if ts > time.time() - 90:
                rows = _rows(await asyncio.wait_for(po.client.candles(sym, 60, n + 5), 10))
            else:
                rows = _rows(await asyncio.wait_for(po.client.get_candles_advanced(sym, 60, (n + 2) * 60, ts), 15))
        except Exception as e:
            log.info("snap candles %s: %s", sym, e)
            if "half closed" in str(e):
                raise RuntimeError("соединение с Pocket Option оборвалось — переподключите счёт на панели Pocket Option")
            continue
        rows = [x for x in rows if x["t"] < ts - ts % 60 + (60 if ts > time.time() - 90 else 0)][-n:]
        if len(rows) >= 30:
            return rows
    return []


def _cfg(ch) -> dict:
    return {"on": bool((ch or {}).get("snap_guard")), "threshold": int((ch or {}).get("snap_threshold") or 70)}


def _json(raw: str) -> dict:
    s = raw[raw.find("{"):raw.rfind("}") + 1]
    return json.loads(s) if s else {}


async def _snap_trade(uid: str, po, t: dict) -> dict | None:
    ex = await db.snaps.find_one({"user_id": uid, "trade_id": t["id"]}, {"_id": 0})
    if ex:
        return ex
    ts = int(datetime.fromisoformat(t["opened_at"]).timestamp())
    c = await candles_before(po, t["asset"], ts)
    if not c:
        return None
    png = await asyncio.to_thread(render, c, t["direction"], f"{t['asset']} · {'ВВЕРХ' if t['direction'] == 'call' else 'ВНИЗ'} · {t['opened_at'][:16].replace('T', ' ')} UTC")
    path = f"{storage.APP}/snaps/{uid}/{uuid.uuid4()}.png"
    await asyncio.to_thread(storage.put_object, path, png, "image/png")
    doc = {"id": str(uuid.uuid4()), "user_id": uid, "channel_id": t["channel_id"], "trade_id": t["id"], "path": path, "asset": t["asset"],
           "direction": t["direction"], "result": t["result"], "opened_at": t["opened_at"], "at": iso()}
    await db.snaps.insert_one(dict(doc))
    return doc


async def learn(uid: str, cid) -> None:
    from hub import po_for
    job = _jobs[(uid, cid)]
    try:
        po = po_for(uid)
        if not po.connected:
            raise RuntimeError("Pocket Option не подключён — снимки графика взять неоткуда")
        q = {"user_id": uid, "channel_id": cid, "status": "closed", "result": {"$in": ["win", "loss"]},
             "$or": [{"kind": "pocket"}, {"kind": "virtual", "strategy": "fixed"}]}
        rows = await db.trades.find(q, {"_id": 0, "id": 1, "asset": 1, "direction": 1, "result": 1, "opened_at": 1, "channel_id": 1, "kind": 1, "signal_id": 1}) \
            .sort("opened_at", -1).to_list(400)
        seen, pick = set(), {"loss": [], "win": []}
        for t in sorted(rows, key=lambda x: x["kind"] != "pocket"):
            if t["signal_id"] in seen or len(pick[t["result"]]) >= N_EACH:
                continue
            seen.add(t["signal_id"])
            pick[t["result"]].append(t)
        if len(pick["loss"]) < 2:
            raise RuntimeError("Мало проигрышных сделок канала для изучения (нужно хотя бы 2)")
        job["stage"], snaps = "делаю снимки графика", []
        for t in pick["loss"] + pick["win"]:
            sd = await _snap_trade(uid, po, t)
            if sd:
                snaps.append(sd)
                job["snaps"] = len(snaps)
        if sum(x["result"] == "loss" for x in snaps) < 2:
            raise RuntimeError("не удалось сделать снимки проигрышных сделок (нет свечей Pocket Option по их парам)")
        job["stage"] = "ИИ изучает проигрыши"
        imgs, labels = [], []
        for i, sd in enumerate(snaps):
            data, _ = await asyncio.to_thread(storage.get_object, sd["path"])
            imgs.append(ImageContent(image_base64=base64.b64encode(data).decode()))
            labels.append(f"Image {i + 1}: {'LOSS' if sd['result'] == 'loss' else 'WIN'} ({'call' if sd['direction'] == 'call' else 'put'})")
        chat = LlmChat(api_key=llm_key(), session_id=f"snap-{uuid.uuid4()}", system_message=LEARN_SYS).with_model(*model_for("openai", "gpt-5.4"))
        d = _json(await chat.send_message(UserMessage(text="\n".join(labels), file_contents=imgs)))
        lessons = [str(x)[:200] for x in (d.get("lessons") or [])][:8]
        await db.ch_snap.update_one({"user_id": uid, "channel_id": cid}, {"$set": {"lessons": lessons, "summary": str(d.get("summary") or "")[:400],
                                                                               "learned_at": iso(), "n_loss": sum(s["result"] == "loss" for s in snaps),
                                                                               "n_win": sum(s["result"] == "win" for s in snaps)}}, upsert=True)
        job.update(stage="готово", done=True)
    except Exception as e:
        log.warning("snap learn: %s", e)
        job.update(stage="ошибка", error=str(e)[:200], done=True)


async def gate(uid: str, ch, p: dict) -> dict | None:
    """Snapshot of the chart right now → AI loss probability using the channel's lessons."""
    from hub import po_for
    po = po_for(uid)
    if not po.connected:
        return None
    c = await candles_before(po, p["po_asset"], int(time.time()))
    if not c:
        return None
    t0 = time.time()
    png = await asyncio.to_thread(render, c, p["direction"], f"{p['po_asset']} · {'ВВЕРХ' if p['direction'] == 'call' else 'ВНИЗ'} · сейчас")
    mem = await db.ch_snap.find_one({"user_id": uid, "channel_id": ch["id"]}, {"_id": 0, "lessons": 1}) or {}
    lessons = "\n".join(f"- {x}" for x in mem.get("lessons") or []) or "(уроков пока нет — оценивай по общей логике индикаторов)"
    chat = LlmChat(api_key=llm_key(), session_id=f"snapg-{uuid.uuid4()}", system_message=GATE_SYS).with_model(*model_for("openai", "gpt-5.4-mini"))
    d = _json(await chat.send_message(UserMessage(text=f"Direction: {p['direction']}\nChannel lessons:\n{lessons}",
                                                  file_contents=[ImageContent(image_base64=base64.b64encode(png).decode())])))
    path = f"{storage.APP}/snaps/{uid}/{uuid.uuid4()}.png"
    await asyncio.to_thread(storage.put_object, path, png, "image/png")
    g = {"p_loss": max(0, min(100, int(d.get("p_loss", 50)))), "why": str(d.get("why") or "")[:200], "path": path, "ms": int((time.time() - t0) * 1000)}
    return g


class CfgIn(BaseModel):
    on: bool | None = None
    threshold: int | None = Field(None, ge=30, le=95)


def _key(cid: str):
    return int(cid) if cid.lstrip("-").isdigit() else cid


def _ch(s, cid):
    c = next((c for c in s["tg_channels"] + s.get("own_channels", []) if c["id"] == cid), None)
    if not c:
        raise HTTPException(404, "Канал не найден")
    return c


@router.get("/{cid}")
async def view(cid: str, u: dict = Depends(get_current_user)):
    uid, cid = u["user_id"], _key(cid)
    ch = _ch(await get_settings(uid), cid)
    mem = await db.ch_snap.find_one({"user_id": uid, "channel_id": cid}, {"_id": 0}) or {}
    snaps = await db.snaps.find({"user_id": uid, "channel_id": cid}, {"_id": 0, "path": 0}).sort("opened_at", -1).to_list(16)
    gates = await db.signals.find({"user_id": uid, "channel_id": cid, "snap": {"$ne": None}}, {"_id": 0, "id": 1, "received_at": 1, "snap": 1, "text": 1}) \
        .sort("received_at", -1).to_list(8)
    for g in gates:
        g["snap"].pop("path", None)
        g["text"] = g["text"][:80]
    return {**_cfg(ch), **{k: mem.get(k) for k in ("lessons", "summary", "learned_at", "n_loss", "n_win")}, "snaps": snaps, "gates": gates,
            "job": _jobs.get((uid, cid))}


@router.put("/{cid}")
async def set_cfg(cid: str, body: CfgIn, u: dict = Depends(get_current_user)):
    s, cid = await get_settings(u["user_id"]), _key(cid)
    ch = _ch(s, cid)
    if body.on is not None:
        ch["snap_guard"] = body.on
    if body.threshold is not None:
        ch["snap_threshold"] = body.threshold
    await update_settings(u["user_id"], {"tg_channels": s["tg_channels"], "own_channels": s.get("own_channels", [])})
    return _cfg(ch)


@router.post("/{cid}/learn")
async def learn_ep(cid: str, u: dict = Depends(get_current_user)):
    uid, cid = u["user_id"], _key(cid)
    _ch(await get_settings(uid), cid)
    j = _jobs.get((uid, cid))
    if j and not j.get("done"):
        return j
    _jobs[(uid, cid)] = {"stage": "старт", "snaps": 0, "done": False}
    asyncio.create_task(learn(uid, cid))
    return _jobs[(uid, cid)]


@router.get("/{cid}/image/{sid}")
async def image(cid: str, sid: str, u: dict = Depends(get_current_user)):
    cid = _key(cid)
    d = await db.snaps.find_one({"user_id": u["user_id"], "channel_id": cid, "id": sid}, {"_id": 0, "path": 1})
    if not d:
        g = await db.signals.find_one({"user_id": u["user_id"], "channel_id": cid, "id": sid}, {"_id": 0, "snap": 1})
        d = {"path": ((g or {}).get("snap") or {}).get("path")} if g else None
    if not d or not d.get("path"):
        raise HTTPException(404, "Снимок не найден")
    data, _ = await asyncio.to_thread(storage.get_object, d["path"])
    return Response(content=data, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})
