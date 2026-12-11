"""«Чтение заранее»: ИИ понимает сообщение канала по смыслу вместе с предыдущими сообщениями и выдаёт
текущую/будущую сделку и план «если зайдёт / не зайдёт» — в формате сессионного парсера."""
from llm_cfg import llm_key, model_for
import os
import re
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from emergentintegrations.llm.chat import LlmChat, UserMessage

from db import db, iso, now
from signal_parser import _extract_json

HINT = re.compile(r"\d{1,2}[:.]\d{2}|зайд|перекр|если|вверх|вниз|выше|ниже|покуп|продаж|call|put|buy|sell|⬆|⬇|🔼|🔽", re.I)
TZ_WORD = re.compile(r"дуба|dubai|мск|моск|msk|киев|kyiv|utc|gmt|времени|time zone|timezone|по\s+[а-я]+\s+времени|[+-]\d{1,2}\s*(ч|h|utc|gmt)", re.I)
SYS = """You read a binary-options trading Telegram channel (Pocket Option, 1-minute candles). Understand the LATEST message by meaning,
using the previous messages as context (pair announced earlier, the trader's ongoing series, overlaps/martingale).
Return ONLY JSON:
{"kind": "open"|"plan"|"none",
 "asset": "EURUSD" or null (pair if stated in this or previous messages), "otc": true|false,
 "direction": "call"|"put"|null (the trade opened/announced in THIS message), "time": "HH:MM"|null (minute of that trade as written by the trader),
 "overlap": true|false (this trade is an overlap/перекрытие of a losing one), "expiry_seconds": trade duration as stated ("на 5 минут" = 300, "M1" = 60), 60 if not stated,
 "plan_win": {"time": "HH:MM", "direction": "call"|"put", "overlap": false} or {"stop": true} or null  (what the trader will do at the next time IF the current trade wins),
 "plan_loss": {"time": "HH:MM", "direction": "call"|"put", "overlap": true} or {"stop": true} or null  (IF it loses)}
kind = "open" when the message opens/announces a concrete trade (now or at a future time), "plan" when it only describes conditional next steps, "none" otherwise
(reports, chat, ads, results). Buy/вверх/покупка/выше = call, sell/вниз/продажа/ниже = put. Times: always 24-hour HH:MM (01:30 PM → 13:30). "tz": UTC offset in hours of the time zone the message states for its times
(Дубай/Dubai +4, Москва/МСК +3, Киев +2, UTC/GMT 0, …), null if no time zone is stated. Add "tz" as a top-level key."""


async def read(uid: str, chat_id, text: str, tz_name: str | None = None) -> dict | None:
    if not HINT.search(text or ""):
        return None
    prev = await db.signals.find({"user_id": uid, "channel_id": chat_id, "received_at": {"$gte": iso(now() - timedelta(minutes=30))}},
                                 {"_id": 0, "text": 1, "received_at": 1}).sort("received_at", -1).to_list(9)
    ctx = "\n".join(f"[{p['received_at'][11:19]} UTC] {p['text'][:300]}" for p in reversed(prev[1:]))
    return await parse(text, ctx, tz_name)


async def parse(text: str, ctx: str, tz_name: str | None = None) -> dict | None:
    """Same AI reading for any text source (Telegram, YouTube voice, special-project voice/screen)."""
    if not HINT.search(text or ""):
        return None
    chat = LlmChat(api_key=llm_key(), session_id=f"ahead-{uuid.uuid4()}", system_message=SYS).with_model(*model_for("openai", "gpt-5.4-mini"))
    raw = await chat.send_message(UserMessage(text=f"PREVIOUS MESSAGES:\n{ctx or '(none)'}\n\nLATEST MESSAGE [{now().strftime('%H:%M:%S')} UTC]:\n{text[:1500]}"))
    d = _extract_json(raw) or {}
    if d.get("kind") not in ("open", "plan"):
        return None
    norm = lambda p: None if not isinstance(p, dict) else {"stop": True} if p.get("stop") else (  # noqa: E731
        {"time": p["time"], "direction": p["direction"], "overlap": bool(p.get("overlap"))} if p.get("direction") in ("call", "put") and re.fullmatch(r"\d{1,2}:\d{2}", str(p.get("time") or "")) else None)
    sp = {"type": "open" if d["kind"] == "open" and d.get("direction") in ("call", "put") else "plan", "direction": d.get("direction"),
          "overlap": bool(d.get("overlap")), "time": d.get("time") if re.fullmatch(r"\d{1,2}:\d{2}", str(d.get("time") or "")) else None,
          "expiry": int(d.get("expiry_seconds") or 60), "plan_win": norm(d.get("plan_win")), "plan_loss": norm(d.get("plan_loss")), "ai": True}
    shift = 0
    if isinstance(d.get("tz"), (int, float)) and tz_name and TZ_WORD.search(text):
        shift = round((datetime.now(ZoneInfo(tz_name)).utcoffset().total_seconds() / 3600 - float(d["tz"])) * 60)

    def fix(t):
        h, m = map(int, t.split(":"))
        x = (h * 60 + m + shift) % 1440
        return f"{x // 60:02d}:{x % 60:02d}"
    if sp["time"]:
        sp["time"] = fix(sp["time"])
    for k in ("plan_win", "plan_loss"):
        if sp[k] and sp[k].get("time"):
            sp[k]["time"] = fix(sp[k]["time"])
    if sp["type"] == "plan" and not (sp["plan_win"] or sp["plan_loss"]):
        return None
    if d.get("asset"):
        sp["asset"], sp["otc"] = re.sub(r"[^A-Z]", "", str(d["asset"]).upper())[:6], bool(d.get("otc"))
    return sp
