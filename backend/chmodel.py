"""Per-channel AI memory: learned style + user corrections, injected into the signal parser for that channel."""
from llm_cfg import llm_key, model_for
import json
import os
import uuid

from emergentintegrations.llm.chat import LlmChat, UserMessage
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from auth import get_current_user
from db import db, iso

router = APIRouter(prefix="/api/chmodel")
MAX_EX = 40


def _uid(u: dict) -> str:
    return u["user_id"]


async def memory(uid: str, cid, d=None) -> dict | None:
    m = await (db if d is None else d).ch_memory.find_one({"user_id": uid, "channel_id": str(cid)}, {"_id": 0})
    return m if m and (m.get("style") or m.get("examples") or m.get("rules") or m.get("session_terms")) else None


def prompt_addon(m: dict | None) -> str:
    if not m:
        return ""
    out = []
    if m.get("rules"):
        out.append(f"ПРАВИЛА ЭТОГО КАНАЛА ОТ ПОЛЬЗОВАТЕЛЯ (главный приоритет, исполняй буквально):\n{m['rules']}")
    if m.get("style"):
        out.append(f"ОСОБЕННОСТИ ЭТОГО КАНАЛА (выучено):\n{m['style']}")
    if m.get("session_terms"):
        out.append("Статистика слов этого канала, только подсказки для неоднозначного текста. "
                   "Не создавай вход или перекрытие по одному слову. Явные поля и исправления важнее. "
                   + json.dumps(m["session_terms"], ensure_ascii=False))
    ex = (m.get("examples") or [])[-MAX_EX:]
    if ex:
        out.append("ИСПРАВЛЕНИЯ ПОЛЬЗОВАТЕЛЯ ПО ЭТОМУ КАНАЛУ (приоритет выше общих правил):")
        for e in ex:
            out.append(f"- Сообщение: «{e['text'][:400]}»\n  Ты ошибочно понял: {json.dumps(e.get('ai') or {}, ensure_ascii=False)}\n  Правильно: {e['comment']}")
    return "\n\n" + "\n".join(out)


def _llm(system: str) -> LlmChat:
    return LlmChat(api_key=llm_key(), session_id=f"chm-{uuid.uuid4()}", system_message=system).with_model(*model_for("openai", "gpt-5.4-mini"))


STYLE_SYS = """Ты изучаешь Telegram-канал с сигналами бинарных опционов. По примерам сообщений и исправлениям пользователя
составь краткую памятку (до 12 пунктов, по-русски) для парсера: как в этом канале пишут пару, направление, время экспирации,
время входа, перекрытия/догоны, какие сообщения НЕ являются сигналами (реклама, отчёты, итоги), особые словечки и эмодзи.
Учитывай исправления пользователя как истину. Верни только памятку, без вступления."""


async def _messages(uid: str, cid: str, n: int) -> list:
    return await db.signals.find({"user_id": uid, "channel_id": {"$in": [cid, _num(cid)]}},
                                 {"_id": 0, "id": 1, "text": 1, "parsed": 1, "status": 1, "received_at": 1, "ai_check": 1, "fix": 1}).sort("received_at", -1).to_list(n)


def _num(cid: str):
    try:
        return int(cid)
    except ValueError:
        return cid


@router.get("/{cid}")
async def get_model(cid: str, u: dict = Depends(get_current_user)):
    m = await db.ch_memory.find_one({"user_id": _uid(u), "channel_id": cid}, {"_id": 0}) or {}
    return {"style": m.get("style", ""), "examples": m.get("examples", []), "rules": m.get("rules", ""), "learned_at": m.get("learned_at"), "messages": await _messages(_uid(u), cid, 40)}


@router.post("/{cid}/learn")
async def learn(cid: str, u: dict = Depends(get_current_user)):
    """Study the channel style from stored messages + corrections, then re-parse the latest messages with the memory (no trades)."""
    from signal_parser import parse_signal
    uid = _uid(u)
    rows = await _messages(uid, cid, 150)
    if not rows:
        raise HTTPException(400, "В этом канале ещё нет сохранённых сообщений")
    m = await db.ch_memory.find_one({"user_id": uid, "channel_id": cid}, {"_id": 0}) or {}
    sample = "\n---\n".join(r["text"][:300] for r in rows[:80] if r.get("text"))
    fixes = prompt_addon({"examples": m.get("examples", [])})
    style = (await _llm(STYLE_SYS).send_message(UserMessage(text=f"СООБЩЕНИЯ КАНАЛА:\n{sample[:14000]}{fixes}"))).strip()
    await db.ch_memory.update_one({"user_id": uid, "channel_id": cid}, {"$set": {"style": style[:3000], "learned_at": iso()}}, upsert=True)
    mem = await memory(uid, cid)
    for r in rows[:30]:
        try:
            res = await parse_signal(r["text"], mem)
        except Exception as e:
            res = {"error": str(e)[:100]}
        await db.signals.update_one({"id": r["id"]}, {"$set": {"ai_check": {**res, "at": iso()}}})
    return await get_model(cid, u)


class FixIn(BaseModel):
    signal_id: str
    comment: str = Field(min_length=2, max_length=500)


@router.post("/{cid}/fix")
async def fix(cid: str, body: FixIn, u: dict = Depends(get_current_user)):
    uid = _uid(u)
    sig = await db.signals.find_one({"user_id": uid, "id": body.signal_id}, {"_id": 0, "text": 1, "parsed": 1, "ai_check": 1})
    if not sig:
        raise HTTPException(404, "Сообщение не найдено")
    ai = {k: v for k, v in (sig.get("ai_check") or sig.get("parsed") or {}).items() if k not in ("at", "session", "report")}
    ex = {"id": str(uuid.uuid4()), "signal_id": body.signal_id, "text": sig["text"][:600], "ai": ai, "comment": body.comment.strip(), "at": iso()}
    await db.ch_memory.update_one({"user_id": uid, "channel_id": cid}, {"$pull": {"examples": {"signal_id": body.signal_id}}}, upsert=True)
    await db.ch_memory.update_one({"user_id": uid, "channel_id": cid}, {"$push": {"examples": {"$each": [ex], "$slice": -MAX_EX}}})
    await db.signals.update_one({"id": body.signal_id}, {"$set": {"fix": body.comment.strip()}})
    from signal_parser import parse_signal
    res = await parse_signal(sig["text"], await memory(uid, cid))
    await db.signals.update_one({"id": body.signal_id}, {"$set": {"ai_check": {**res, "at": iso()}}})
    return {"ok": True, "recheck": res}


@router.delete("/{cid}/fix/{eid}")
async def unfix(cid: str, eid: str, u: dict = Depends(get_current_user)):
    m = await db.ch_memory.find_one({"user_id": _uid(u), "channel_id": cid}, {"_id": 0, "examples": 1}) or {}
    e = next((x for x in m.get("examples", []) if x["id"] == eid), None)
    await db.ch_memory.update_one({"user_id": _uid(u), "channel_id": cid}, {"$pull": {"examples": {"id": eid}}})
    if e:
        await db.signals.update_one({"id": e["signal_id"]}, {"$unset": {"fix": ""}})
    return {"ok": True}


class RulesIn(BaseModel):
    rules: str = Field("", max_length=2000)


@router.put("/{cid}/rules")
async def set_rules(cid: str, body: RulesIn, u: dict = Depends(get_current_user)):
    await db.ch_memory.update_one({"user_id": _uid(u), "channel_id": cid}, {"$set": {"rules": body.rules.strip()}}, upsert=True)
    return {"ok": True}


class StyleIn(BaseModel):
    style: str = Field("", max_length=3000)


@router.put("/{cid}/style")
async def set_style(cid: str, body: StyleIn, u: dict = Depends(get_current_user)):
    await db.ch_memory.update_one({"user_id": _uid(u), "channel_id": cid}, {"$set": {"style": body.style.strip()}}, upsert=True)
    return {"ok": True}
