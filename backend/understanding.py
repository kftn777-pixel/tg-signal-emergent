"""«Что я понял»: карточка понимания каждого сообщения трейдера (лента, история сигналов, Telegram) и пометки ✅/❌.

Бот действует сразу по своему пониманию — карточка публикуется параллельно и никогда не задерживает вход. Пометки
(в приложении — по полям, в Telegram — кнопками через бота из «Резервного бота», иначе текстом со ссылкой) сохраняются
в understanding_feedback и сразу пересчитывают правила learned_rules (большинство голосов по смыслу формулировки).
Подключается из focus.py обёртками функций engine/sessrep/tg_backup — большие файлы не меняются.
"""
import asyncio
import contextvars
import copy
import json
import logging
import os
import re
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import db as dbmod
import learned_rules as lr
from auth import get_current_user
from session_parser import parse_report, parse_session as base_parse_session, parse_shot_caption

log = logging.getLogger("understanding")
router = APIRouter(prefix="/api/understanding")
_CTX: contextvars.ContextVar = contextvars.ContextVar("understanding_ctx", default=None)
START_RX = re.compile(r"(проведем|проведём|продолжим|начинаем|начн[её]м)[^.]{0,40}?|(\d{1,2})[ :.](\d{2})\s*мск", re.I)
START_TIME = re.compile(r"(\d{1,2})[ :.](\d{2})\s*(?:мск|msk)?", re.I)
GAP_S = 40 * 60
NOT_SIGNAL_KEEPS = ("pair", "plan", "first_entry", "stop", "end", "shot", "overlap", "start")
DIR_RU = lr.DIR_RU


def _db():
    return dbmod.db


def _pair_key(asset, otc) -> str | None:
    return f"{asset}{'_otc' if otc else ''}" if asset else None


def _hm(t: str | None) -> str | None:
    if not t:
        return None
    m = re.match(r"^(\d{1,2})[ :.](\d{2})", str(t))
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m else None


def _minus(hhmm: str, n: int = 1) -> str:
    return lr._shift(hhmm, -n)


def classify(sig: dict, sp: dict | None) -> str:
    text = sig.get("text") or ""
    parsed = sig.get("parsed") if isinstance(sig.get("parsed"), dict) else {}
    cap = parse_shot_caption(text)
    if sp:
        t = sp.get("type")
        if t == "pair":
            return "pair"
        if t == "announce":
            return "start"
        if t == "first_plan":
            return "first_warning"
        if t == "stop":
            return "end" if sp.get("end") else "stop"
        if t == "plan":
            return "first_entry"
        if t == "open":
            if sp.get("plan_win") or sp.get("plan_loss") or sp.get("branch_gap"):
                return "plan"
            if sp.get("shot"):
                return "overlap" if sp.get("overlap") else "shot"
            return "overlap" if sp.get("overlap") else "open"
    if START_RX.search(text) and re.search(r"сесси|работ", text, re.I) and START_TIME.search(text):
        return "start"
    if sig.get("image_status") == "read" and (sig.get("image_direction") in ("call", "put") or cap.get("direction")):
        return "overlap" if cap.get("overlap") else "shot"
    if (parsed.get("report") and not (parsed.get("report") or {}).get("closed_shot")) or parse_report(text):
        return "report"
    if parsed.get("is_overlap") or parsed.get("overlap"):
        return "overlap"
    if parsed.get("is_signal"):
        return "signal"
    return "not_signal"


def _sp_of(sig: dict) -> tuple:
    """(interpretation the bot used, base parser reading). New signals carry understanding_sp; older ones are rebuilt."""
    text = sig.get("text") or ""
    base = sig.get("understanding_base")
    if base is None and not text.startswith("[план"):
        base = base_parse_session(text)
    parsed = sig.get("parsed") if isinstance(sig.get("parsed"), dict) else {}
    used = sig.get("understanding_sp") or (parsed.get("session") if isinstance(parsed.get("session"), dict) else None) or base
    return used, base


def _branch_text(b: dict | None, gap: str | None = None) -> str:
    if not b:
        return f"не понял ({gap})" if gap else "ветки нет в тексте"
    if b.get("stop"):
        return "стоп, не входим"
    if b.get("direction") not in ("call", "put"):
        return "направление не понял"
    return f"{b.get('time') or 'след. свеча'} " + ("перекрытие " if b.get("overlap") else "") + DIR_RU[b["direction"]] + (" (ещё раз)" if b.get("same") else "")


def _options(field: str, cur: str | None, ctx: dict) -> list:
    d = ctx.get("direction")
    opp = {"call": "put", "put": "call"}.get(d or "")
    if field == "kind":
        alt = {"start": ["not_signal"], "first_warning": ["not_signal", "start"], "pair": ["not_signal"], "first_entry": ["stop", "not_signal"], "plan": ["stop", "not_signal"],
               "open": ["not_signal", "report"], "shot": ["report", "not_signal"], "overlap": ["report", "not_signal"], "stop": ["end", "not_signal"],
               "end": ["stop", "not_signal"], "report": ["not_signal", "shot"], "signal": ["not_signal"], "not_signal": ["stop", "report"]}.get(cur, ["not_signal"])
    elif field == "direction":
        alt = [x for x in (opp, "none") if x]
    elif field == "time":
        alt = ["shift:-1", "shift:+1", "none"]
    elif field == "win":
        if cur in ("none", "gap"):
            alt = ["same", "opposite", "stop"] if d else ["dir:call", "dir:put", "stop"]
        else:
            alt = [x for x in ("dir:call", "dir:put", "stop", "none") if x != cur and not (cur == "same" and x == f"dir:{d}")]
    elif field == "loss":
        if cur in ("none", "gap"):
            alt = ["ov:call", "ov:put", "stop"]
        elif cur == "stop":
            alt = ["ov:call", "ov:put", "none"]
        else:
            alt = [x for x in ("ov:call", "ov:put", "stop") if x != cur]
    elif field == "pair":
        alt = [p for p in ctx.get("pairs", []) if p != cur] + (["none"] if cur != "none" else [])
    else:
        alt = []
    return [{"value": v, "label": lr.value_label(field, v), "source": "alt"} for v in alt if v != cur][:3]


def build_card(sig: dict, session_pair: str | None = None, rules: list | None = None, thr: float = lr.DEFAULT_SIMILARITY) -> dict:
    """Interpretation card for one stored signal (fresh or retrospective). Pure: the same code builds the app, Telegram and history cards."""
    text = sig.get("text") or ""
    parsed = sig.get("parsed") if isinstance(sig.get("parsed"), dict) else {}
    used, base = _sp_of(sig)
    kind = classify(sig, used)
    cap = parse_shot_caption(text)
    te = sig.get("trader_entry") or {}
    ip = sig.get("image_pair") or {}
    pairs = []
    for a, o in ((used or {}).get("asset") if (used or {}).get("type") in ("pair", "first_plan") else None, (used or {}).get("otc")), (cap.get("asset"), cap.get("otc")), \
            (ip.get("asset"), ip.get("otc")), (te.get("asset"), te.get("otc")), (parsed.get("asset"), parsed.get("otc")):
        k = _pair_key(a, o)
        if k and k not in pairs:
            pairs.append(k)
    from_msg = bool(pairs)
    if session_pair and session_pair not in pairs:
        pairs.append(session_pair)
    pair = pairs[0] if pairs else None
    direction = None
    if used and used.get("type") in lr.ENTRY_TYPES and used.get("direction") in ("call", "put"):
        direction = used["direction"]
    elif kind in ("shot", "overlap", "signal"):
        direction = cap.get("direction") or sig.get("image_direction") or parsed.get("signal_direction") or parsed.get("direction")
    tm = None
    if used and used.get("type") in lr.ENTRY_TYPES:
        tm = _hm(used.get("time")) or te.get("minute")
    elif kind in ("shot", "overlap", "signal"):
        tm = cap.get("time") or te.get("minute") or _hm(parsed.get("entry_time")) or _hm(sig.get("image_entry_time"))
    elif kind == "start":
        m = START_TIME.search(text)
        tm = _hm((used or {}).get("time")) or (f"{int(m.group(1)):02d}:{m.group(2)}" if m else None)
    cur = {"kind": kind, "pair": pair if kind not in ("not_signal", "start", "report", "end", "stop") else None,
           "direction": direction if direction in ("call", "put") else None, "time": "shift:0" if tm and kind not in ("start",) else None,
           "win": None, "loss": None}
    gap = dict((used or {}).get("branch_gap") or {})
    cl = lr.clauses(text)
    bwin = blos = None
    if kind in ("plan", "first_entry"):
        cur["win"] = lr.current_value(used, "win")
        cur["loss"] = lr.current_value(used, "loss")
        bwin, blos = lr.current_value(base, "win"), lr.current_value(base, "loss")
        for f in ("win", "loss"):
            if cur[f] == "none" and cl[f]:
                # the branch is in the text but the parser did not read it («…, не зайдёт — 9 31 перекрытие покупка» without «если»)
                cur[f] = "gap"
                gap.setdefault(f, "ветка в тексте есть, но не прочитана")
        bwin = "gap" if bwin == "none" and cl["win"] else bwin
        blos = "gap" if blos == "none" and cl["loss"] else blos
    base_vals = {"kind": classify({**sig, "parsed": {}, "understanding_sp": None}, base) if base is not None or kind == "not_signal" else kind,
                 "win": bwin, "loss": blos,
                 "direction": cur["direction"], "time": cur["time"], "pair": cur["pair"]}
    fired = sig.get("learned_rules") or []
    fired_by_field = {f["field"]: f for f in fired if isinstance(f, dict)}
    for f, fr in fired_by_field.items():
        if f in base_vals and fr.get("from"):
            base_vals[f] = fr["from"]
    low = text.lower().replace("ё", "е")
    uncertain = []
    if gap.get("win") or cur["win"] in ("same", "gap") or (cur["win"] and re.search(r"ещ[её] раз|снова|кто-то|телк", low)) \
            or (kind in ("plan", "first_entry") and cur["win"] in ("none",) and re.search(r"обман|может|возмож", low)):
        uncertain.append("win")
    if gap.get("loss") or cur["loss"] == "gap" or (cur["loss"] == "stop" and re.search(r"рекоменд|отказ|понаблюд", low)):
        uncertain.append("loss")
    if sig.get("divergence") or (cap.get("direction") and sig.get("image_direction") in ("call", "put") and cap["direction"] != sig["image_direction"]):
        uncertain.append("direction")
    if sig.get("pair_note") and "взята" in sig["pair_note"]:
        uncertain.append("pair")
    fields = []
    octx = {"direction": (used or {}).get("direction"), "pairs": pairs}
    for f in lr.FIELDS:
        if cur[f] is None and not (f == "win" and kind in ("plan", "first_entry")):
            continue
        opts = _options(f, cur[f], octx)
        suggested = None
        sigf = lr.signature(f, text)
        if rules and sigf:
            r = lr.match([x for x in rules if x["field"] == f], f, text, thr)
            if r:
                suggested = {"rule_id": r["id"], "value": r["value"], "votes_for": r["votes_for"], "votes_against": r["votes_against"],
                             "disputed": r.get("disputed", False)}
                if r["value"] != cur[f]:
                    opts = [{"value": r["value"], "label": lr.value_label(f, r["value"]), "source": "learned", "rule_id": r["id"],
                             "note": f"предложено по вашим пометкам ({r['votes_for']} за / {r['votes_against']} против{', спорное' if r.get('disputed') else ''})"}] + \
                        [o for o in opts if o["value"] != r["value"]][:2]
        if f == "time" and tm:
            for o in opts:
                if o["value"] in ("shift:-1", "shift:+1"):
                    o["label"] = f"{lr._shift(tm, -1 if o['value'] == 'shift:-1' else 1)} ({o['label']})"
        vlabel = tm if f == "time" and tm else lr.value_label(f, cur[f])
        fields.append({"field": f, "label": lr.FIELD_RU[f], "value": cur[f], "value_label": vlabel, "base": base_vals.get(f),
                       "uncertain": f in uncertain, "options": opts, "fired": fired_by_field.get(f), "suggested": suggested, "learnable": bool(sigf)})
    lines = [f"Тип: {lr.KIND_RU.get(kind, kind)}"]
    if cur["pair"]:
        lines.append(f"Пара: {lr.value_label('pair', cur['pair'])}" + ("" if from_msg else " (пара сессии)"))
    if kind == "start" and tm:
        lines.append(f"Начало сессии: {tm} МСК")
    if direction:
        what = {"overlap": "перекрытие", "shot": "скрин входа", "signal": "сигнал"}.get(kind, "вход трейдера")
        if used and used.get("type") == "open":
            what = "перекрытие" if used.get("overlap") else "вход трейдера"
        elif used and used.get("type") == "first_plan":
            what = "первый вход трейдера (заранее)"
        lines.append(f"Сейчас: {what} {DIR_RU[direction]}" + (f" в {tm}" if tm else ""))
    if kind == "first_warning" and tm:
        lines.append(f"Вход бота: {_minus(tm)}:59.4 (за 0,6 с до закрытия свечи перед {tm})")
    if kind in ("plan", "first_entry"):
        if kind == "first_entry":
            lines.append("Вход трейдера в этом сообщении не назван (первый вход серии)")
        lines.append("Зайдёт → " + _branch_text((used or {}).get("plan_win"), gap.get("win")))
        lines.append("Не зайдёт → " + _branch_text((used or {}).get("plan_loss"), gap.get("loss")))
        pt = next((b.get("time") for b in ((used or {}).get("plan_win") or {}, (used or {}).get("plan_loss") or {}) if b.get("time")), None)
        if pt:
            lines.append(f"Вход бота по плану: {_minus(pt)}:59.4 (за 0,6 с до закрытия свечи, ветку решает наш вход PO)")
    if kind == "report":
        rp = parsed.get("report") or parse_report(text) or {}
        if rp.get("result"):
            lines.append("Результат трейдера: " + ("плюс" if rp["result"] == "win" else "минус") + (f", этап {rp['stage']}" if rp.get("stage") is not None else ""))
    if kind == "end":
        cl = (used or {}).get("claim")
        if cl:
            lines.append(f"Итог трейдера: {cl['won']} из {cl['total']}")
    if sig.get("note"):
        lines.append(f"Бот: {sig['note'][:220]}")
    return {"signal_id": sig.get("id"), "channel_id": sig.get("channel_id"), "channel": sig.get("channel"), "session_id": sig.get("session_id"),
            "received_at": sig.get("received_at"), "text": text, "norm": lr.norm(text)[:400], "kind": kind, "kind_label": lr.KIND_RU.get(kind, kind),
            "fields": fields, "lines": lines, "uncertain": uncertain, "fired": [f for f in fired if isinstance(f, dict)],
            "retro": not sig.get("understanding_sp"), "values": cur}


def tg_text(card: dict, link: str | None, tz: str = "Europe/Moscow") -> str:
    try:
        at = datetime.fromisoformat(card["received_at"]).astimezone(ZoneInfo(tz)).strftime("%H:%M:%S")
    except (KeyError, TypeError, ValueError):
        at = ""
    out = [f"🧠 Что я понял · {card.get('channel') or ''} {at}".strip(), f"«{(card.get('text') or '')[:220]}»"] + card["lines"]
    if card.get("fired"):
        out.append("Применено: " + lr.audit_note(card["fired"]))
    opts = [(f, o) for f in card["fields"] if f["uncertain"] for o in f["options"]][:3]
    if opts:
        out.append("❓ Не уверен: " + ", ".join(sorted({f["label"] for f, _ in opts})) + ". Варианты: " +
                   "; ".join(f"{i}) {o['label']}" + (" — " + o["note"] if o.get("note") else "") for i, (_, o) in enumerate(opts, 1)))
    out.append("Бот уже действует по этому пониманию; пометка нужна для обучения.")
    if link:
        out.append(f"Отметить ✅/❌: {link}")
    return "\n".join(out)


def tg_keyboard(card: dict) -> dict:
    sid = card["signal_id"]
    rows = [[{"text": "✅ Верно", "callback_data": f"uf|{sid}|ok"}, {"text": "❌ Неверно", "callback_data": f"uf|{sid}|no"}]]
    for f in card["fields"]:
        if not f["uncertain"]:
            continue
        for o in f["options"][:2]:
            data = f"uf|{sid}|{f['field']}={o['value']}"
            if len(data.encode()) <= 64 and len(rows) < 5:
                rows.append([{"text": ("★ " if o["source"] == "learned" else "") + o["label"][:60], "callback_data": data}])
    return {"inline_keyboard": rows}


def app_link(sid: str) -> str | None:
    for o in (os.environ.get("CORS_ORIGINS") or "").split(","):
        o = o.strip().rstrip("/")
        if o.startswith("https://") and "localhost" not in o:
            return f"{o}/history?mark={sid}"
    return None


# ── marks ──────────────────────────────────────────────────────────────────────────────────────────────────────────

async def save_mark(uid: str, sig: dict, verdict: str | None, chosen: dict | None, source: str, by: str, comment: str = "") -> dict:
    """One labelled example per signal (re-marking replaces it); recomputes the channel rules at once. Never touches trades."""
    d = _db()
    card = await card_for(uid, sig)
    chosen = dict(chosen or {})
    rows = {}
    for f in card["fields"]:
        name = f["field"]
        if name in chosen:
            val = chosen[name]
        elif verdict == "ok":
            val = f["value"]
        else:
            continue
        if val is None:
            continue
        sigf = lr.signature(name, card["text"])
        rows[name] = {"current": f["value"], "base": f["base"], "value": val, "value_label": lr.value_label(name, val), "ok": val == f["value"],
                      "sig": sigf}
    wrong = verdict == "wrong" or any(not r["ok"] for r in rows.values())
    fb = {"user_id": uid, "signal_id": sig["id"], "channel_id": sig.get("channel_id"), "channel_key": str(sig.get("channel_id")),
          "channel": sig.get("channel"), "session_id": sig.get("session_id"), "received_at": sig.get("received_at"), "text": card["text"][:1000],
          "norm": card["norm"], "interpretation": {"kind": card["kind"], "values": card["values"], "lines": card["lines"]},
          "verdict": "wrong" if wrong else "ok", "fields": rows, "comment": comment[:500], "source": source, "by": by, "retro": card["retro"],
          "at": dbmod.iso()}
    old = await d.understanding_feedback.find_one({"user_id": uid, "signal_id": sig["id"]}, {"_id": 0, "id": 1})
    fb["id"] = (old or {}).get("id") or str(uuid.uuid4())
    await d.understanding_feedback.replace_one({"user_id": uid, "signal_id": sig["id"]}, fb, upsert=True)
    mark = {"verdict": fb["verdict"], "fields": {k: v["value"] for k, v in rows.items()}, "source": source, "at": fb["at"]}
    await d.signals.update_one({"id": sig["id"], "user_id": uid}, {"$set": {"understanding_mark": mark}})
    rules = await lr.rebuild(uid, sig.get("channel_id"))
    return {"mark": mark, "rules": len(rules)}


async def card_for(uid: str, sig: dict) -> dict:
    pair = None
    if sig.get("session_id"):
        lg = await _db().session_log.find_one({"id": sig["session_id"]}, {"_id": 0, "asset": 1, "otc": 1})
        pair = _pair_key((lg or {}).get("asset"), (lg or {}).get("otc"))
    rules, thr = await _all_rules(uid, sig.get("channel_id"))
    return build_card(sig, pair, rules, thr)


async def _all_rules(uid: str, cid) -> tuple:
    st = await lr.settings(uid)
    if not st["learned_rules_on"]:
        return [], st["learned_similarity"]
    rules = await _db().learned_rules.find({"user_id": uid, "channel_key": str(cid), "enabled": {"$ne": False}}, {"_id": 0}).to_list(500)
    return rules, st["learned_similarity"]


# ── hooks (installed from focus.py) ─────────────────────────────────────────────────────────────────────────────────

_orig: dict = {}


def is_session_channel(ch: dict | None) -> bool:
    import recon
    import sessrep
    ch = ch or {}
    return bool(recon.candle_sync(ch) or ch.get("parse_mode") == "session" or sessrep.is_session_ch(ch))


def wrapped_parse_session(text: str):
    sp = _orig["parse_session"](text)
    ctx = _CTX.get()
    if ctx is None:
        return sp
    ctx["base"] = copy.deepcopy(sp)
    if ctx["rules"] and sp:
        sp2, fired = lr.apply(text, sp, ctx["rules"], ctx["thr"])
        ctx.setdefault("blocked", []).extend(b for b in (sp2 or {}).get("learned_blocked") or [] if b not in ctx["blocked"])
        if fired:
            known = {f["id"] for f in ctx["fired"]}
            ctx["fired"].extend(f for f in fired if f["id"] not in known)
            sp = sp2
    ctx["used"] = copy.deepcopy(sp)
    return sp


async def wrapped_set_signal(sig_id: str, **fields) -> None:
    ctx = _CTX.get()
    if ctx and ctx["fired"] and isinstance(fields.get("note"), str):
        tag = "🧠 " + lr.audit_note(ctx["fired"])
        if tag not in fields["note"]:
            fields["note"] = f"{fields['note']} · {tag}" if fields["note"] else tag
        fields.setdefault("learned_rules", ctx["fired"])
    if ctx and ctx.get("blocked") and isinstance(fields.get("note"), str):
        tag = "🛡 " + lr.blocked_note(ctx["blocked"])
        if tag not in fields["note"]:
            fields["note"] = f"{fields['note']} · {tag}" if fields["note"] else tag
        fields.setdefault("learned_blocked", ctx["blocked"])
    return await _orig["set_signal"](sig_id, **fields)


async def wrapped_process_signal(uid: str, text: str, chat_id=None, captured_at=None, extra: dict = None) -> dict:
    ctx = None
    if chat_id is not None and text and not str(chat_id).startswith("test-session:"):
        try:
            rules, thr = await lr.active(uid, chat_id)
        except Exception as e:  # noqa: BLE001 — learning must never stop a trade
            log.warning("learned rules load: %s", e)
            rules, thr = [], lr.DEFAULT_SIMILARITY
        ctx = {"uid": uid, "cid": chat_id, "rules": rules, "thr": thr, "fired": [], "base": None, "used": None}
        r = lr.match(rules, "kind", text, thr) if rules else None
        # «не сигнал» by a rule only drops messages that would open a bet by themselves; pair/plan/stop/screenshot messages keep
        # carrying the session (pair switch, series, trader entries) — for them the rule is only a suggestion on the card
        if r and r["value"] == "not_signal" and r.get("changes") and \
                classify({"text": text, **(extra or {})}, base_parse_session(text)) not in NOT_SIGNAL_KEEPS:
            return await _not_signal_by_rule(uid, text, chat_id, extra, r)
    token = _CTX.set(ctx)
    try:
        res = await _orig["process_signal"](uid, text, chat_id, captured_at=captured_at, extra=extra)
    finally:
        _CTX.reset(token)
    if ctx is not None and isinstance(res, dict) and res.get("id"):
        asyncio.create_task(_after(uid, res["id"], ctx))
    return res


async def _not_signal_by_rule(uid: str, text: str, chat_id, extra: dict | None, r: dict) -> dict:
    import engine
    s = await dbmod.get_settings(uid)
    ch = engine.channel_meta(s, chat_id)
    fired = [{"id": r["id"], "field": "kind", "from": None, "to": "not_signal", "votes_for": r["votes_for"], "votes_against": r["votes_against"],
              "disputed": r.get("disputed", False), "label": lr.value_label("kind", "not_signal")}]
    note = "Не сигнал · 🧠 " + lr.audit_note(fired)
    sig = {"id": str(uuid.uuid4()), "user_id": uid, "text": text, "channel": ch["title"] if ch else str(chat_id), "channel_id": chat_id,
           "source": "telegram", "received_at": dbmod.iso(), "status": "ignored", "parsed": {"is_signal": False}, "note": note,
           "learned_rules": fired, **(extra or {})}
    await _db().signals.insert_one(dict(sig))
    await lr.record_fired(uid, fired)
    asyncio.create_task(_after(uid, sig["id"], {"uid": uid, "cid": chat_id, "fired": fired, "base": None, "used": None}))
    return sig


async def _after(uid: str, sig_id: str, ctx: dict) -> None:
    """Store what was understood, write the audit, publish the card (app + Telegram). Runs beside the trade, never before it."""
    try:
        d = _db()
        upd = {}
        if ctx.get("used") is not None:
            upd["understanding_sp"] = ctx["used"]
            upd["understanding_base"] = ctx["base"]
        if ctx["fired"]:
            upd["learned_rules"] = ctx["fired"]
            await lr.record_fired(uid, ctx["fired"])
        if upd:
            await d.signals.update_one({"id": sig_id}, {"$set": upd})
        sig = await d.signals.find_one({"id": sig_id}, {"_id": 0})
        if not sig:
            return
        if ctx["fired"]:
            tag = "🧠 " + lr.audit_note(ctx["fired"])
            if tag not in (sig.get("note") or ""):
                note = f"{sig.get('note')} · {tag}" if sig.get("note") else tag
                await d.signals.update_one({"id": sig_id}, {"$set": {"note": note}})
                sig["note"] = note
        card = await card_for(uid, sig)
        await d.signals.update_one({"id": sig_id}, {"$set": {"understanding": {"kind": card["kind"], "lines": card["lines"], "at": dbmod.iso()}}})
        await publish(uid, sig, card)
    except Exception as e:  # noqa: BLE001
        log.warning("understanding card %s: %s", sig_id, e)


async def publish(uid: str, sig: dict, card: dict) -> None:
    s = await _db().settings.find_one({"_id": uid}, {"_id": 0, "tg_channels": 1, "understanding_tg_on": 1, "tg_bot_token": 1, "tg_owner_id": 1}) or {}
    if s.get("understanding_tg_on") is False or sig.get("source") != "telegram":
        return
    ch = next((c for c in s.get("tg_channels") or [] if str(c.get("id")) == str(sig.get("channel_id"))), None)
    if not is_session_channel(ch):
        return
    st = await _db().settings.find_one({"_id": uid}, {"_id": 0, "signal_tz": 1}) or {}
    text = tg_text(card, app_link(sig["id"]), st.get("signal_tz") or "Europe/Moscow")
    if s.get("tg_bot_token") and await _send_bot(uid, s, text, tg_keyboard(card), sig["id"]):
        return
    import engine
    await engine.send_tg(uid, text, translate=False)


async def owner_id(uid: str, s: dict) -> int | None:
    if s.get("tg_owner_id"):
        return int(s["tg_owner_id"])
    try:
        import hub
        tg = hub.tg_for(uid)
        if tg and tg.authorized:
            me = await tg.client.get_me()
            await _db().settings.update_one({"_id": uid}, {"$set": {"tg_owner_id": me.id}})
            return me.id
    except Exception as e:  # noqa: BLE001
        log.warning("tg owner id %s: %s", uid, e)
    return None


async def _send_bot(uid: str, s: dict, text: str, kb: dict, sid: str) -> bool:
    """Card with inline buttons via the user's own bot (Bot API). False → the caller sends plain text via the user's account."""
    import tg_backup
    oid = await owner_id(uid, s)
    if not oid:
        return False
    try:
        m = await tg_backup.call_tg(s["tg_bot_token"], "sendMessage", {"chat_id": oid, "text": text[:4000], "reply_markup": json.dumps(kb, ensure_ascii=False)})
        await _db().signals.update_one({"id": sid}, {"$set": {"understanding_tg": {"chat_id": oid, "message_id": m.get("message_id")}}})
        return True
    except Exception as e:  # noqa: BLE001 — e.g. the user never pressed Start in the bot
        log.info("bot card %s: %s", uid, e)
        return False


async def on_callback(uid: str, cq: dict, token: str, client=None) -> None:
    import tg_backup
    data = cq.get("data") or ""
    if not data.startswith("uf|"):
        return
    s = await _db().settings.find_one({"_id": uid}, {"_id": 0, "tg_owner_id": 1}) or {}
    who = (cq.get("from") or {}).get("id")
    answer = "Записано — бот учится"
    try:
        if s.get("tg_owner_id") and who != int(s["tg_owner_id"]):
            answer = "Отмечать может только владелец"
        else:
            _, sid, act = data.split("|", 2)
            sig = await _db().signals.find_one({"id": sid, "user_id": uid}, {"_id": 0})
            if not sig:
                answer = "Сигнал не найден"
            elif act == "ok":
                await save_mark(uid, sig, "ok", None, "telegram", f"telegram:{who}")
            elif act == "no":
                await save_mark(uid, sig, "wrong", None, "telegram", f"telegram:{who}")
                answer = "Отмечено ❌ — уточните поле в приложении (ссылка в сообщении)"
            elif "=" in act:
                f, v = act.split("=", 1)
                await save_mark(uid, sig, "wrong", {f: v}, "telegram", f"telegram:{who}")
                answer = f"Записано: {lr.value_label(f, v)}"
            else:
                answer = "?"
        msg = cq.get("message") or {}
        if msg.get("message_id") and answer.startswith(("Записано", "Отмечено")):
            await tg_backup.call_tg(token, "editMessageReplyMarkup", {"chat_id": (msg.get("chat") or {}).get("id"), "message_id": msg["message_id"],
                                                                      "reply_markup": json.dumps({"inline_keyboard": [[{"text": "✓ " + answer[:50], "callback_data": "uf|-|noop"}]]}, ensure_ascii=False)}, client)
    except Exception as e:  # noqa: BLE001
        log.warning("understanding callback %s: %s", uid, e)
        answer = "Ошибка записи"
    try:
        await tg_backup.call_tg(token, "answerCallbackQuery", {"callback_query_id": cq.get("id"), "text": answer[:190]}, client)
    except Exception as e:  # noqa: BLE001
        log.info("answerCallbackQuery: %s", e)


async def report_lines(uid: str, log_id: str) -> list:
    import sessrep
    logs = await sessrep.session_logs(uid, log_id)
    ids = [lg["id"] for lg in logs] or [log_id]
    sigs = await _db().signals.find({"user_id": uid, "session_id": {"$in": ids}}, {"_id": 0, "id": 1, "text": 1, "learned_rules": 1}).to_list(3000)
    own = [x["id"] for x in sigs if not (x.get("text") or "").startswith("[план")]
    fbs = await _db().understanding_feedback.find({"user_id": uid, "signal_id": {"$in": own}}, {"_id": 0, "verdict": 1}).to_list(3000)
    ok = sum(f["verdict"] == "ok" for f in fbs)
    bad = len(fbs) - ok
    fired = {}
    for x in sigs:
        for f in x.get("learned_rules") or []:
            if isinstance(f, dict):
                k = (f["id"], f["field"])
                fired[k] = fired.get(k, 0) + 1
    if fbs:
        l1 = f"🧠 Понимание: размечено {len(fbs)} из {len(own)} карточек — ✅ {ok} / ❌ {bad}, точность понимания {round(ok / len(fbs) * 100)}%"
    else:
        l1 = f"🧠 Понимание: карточки сессии ({len(own)}) ещё не размечены — отметьте ✅/❌ в ленте, истории сигналов или в Telegram"
    l2 = ("🧠 Сработали правила обучения: " + ", ".join(f"{rid} ({lr.FIELD_RU[f]} ×{n})" for (rid, f), n in sorted(fired.items()))) if fired \
        else "🧠 Правила обучения в этой сессии не срабатывали"
    return [l1, l2]


async def wrapped_plan_report(uid: str, log_id: str, tz_name: str = "Europe/Moscow") -> list:
    parts = await _orig["plan_report"](uid, log_id, tz_name)
    if parts:
        try:
            parts = list(parts)
            parts[-1] = parts[-1] + "\n" + "\n".join(await report_lines(uid, log_id))
        except Exception as e:  # noqa: BLE001
            log.warning("understanding report lines: %s", e)
    return parts


async def wrapped_call_tg(token: str, method: str, params: dict = None, client=None) -> dict:
    if method == "getUpdates" and params and params.get("allowed_updates"):
        try:
            au = json.loads(params["allowed_updates"])
            if "callback_query" not in au:
                params = {**params, "allowed_updates": json.dumps(au + ["callback_query"])}
        except ValueError:
            pass
    return await _orig["call_tg"](token, method, params, client)


async def wrapped_tg_handle(uid: str, listen: set, upd: dict, token: str, client=None) -> None:
    if upd.get("callback_query"):
        return await on_callback(uid, upd["callback_query"], token, client)
    return await _orig["tg_handle"](uid, listen, upd, token, client)


def install() -> None:
    if _orig:
        return
    import engine
    import hub
    import sessrep
    import tg_backup
    _orig.update(process_signal=engine.process_signal, parse_session=engine.parse_session, set_signal=engine.set_signal,
                 plan_report=sessrep.plan_report, call_tg=tg_backup.call_tg, tg_handle=tg_backup.handle)
    engine.process_signal = wrapped_process_signal
    engine.parse_session = wrapped_parse_session
    engine.set_signal = wrapped_set_signal
    sessrep.plan_report = wrapped_plan_report
    tg_backup.call_tg = wrapped_call_tg
    tg_backup.handle = wrapped_tg_handle
    if getattr(hub, "_handler", None) is _orig["process_signal"]:
        hub.set_message_handler(wrapped_process_signal)


# ── API ────────────────────────────────────────────────────────────────────────────────────────────────────────────

def _uid(u: dict) -> str:
    return u["user_id"]


def _cid_filter(cid: str):
    try:
        return {"$in": [cid, int(cid)]}
    except ValueError:
        return cid


class MarkIn(BaseModel):
    signal_id: str = Field(min_length=1, max_length=80)
    verdict: str | None = Field(None, pattern=r"^(ok|wrong)$")
    fields: dict[str, str] = Field(default_factory=dict)
    comment: str = Field("", max_length=500)


@router.post("/mark")
async def mark(body: MarkIn, u: dict = Depends(get_current_user)):
    sig = await _db().signals.find_one({"user_id": _uid(u), "id": body.signal_id}, {"_id": 0})
    if not sig:
        raise HTTPException(404, "Сигнал не найден")
    bad = [f for f in body.fields if f not in lr.FIELDS]
    if bad:
        raise HTTPException(400, f"Неизвестное поле: {bad[0]}")
    r = await save_mark(_uid(u), sig, body.verdict, body.fields, "app", u.get("email") or _uid(u), body.comment)
    return {**r, "card": await card_for(_uid(u), {**sig, "understanding_mark": r["mark"]})}


@router.delete("/mark/{signal_id}")
async def unmark(signal_id: str, u: dict = Depends(get_current_user)):
    fb = await _db().understanding_feedback.find_one_and_delete({"user_id": _uid(u), "signal_id": signal_id})
    await _db().signals.update_one({"user_id": _uid(u), "id": signal_id}, {"$unset": {"understanding_mark": ""}})
    if fb:
        await lr.rebuild(_uid(u), fb.get("channel_id"))
    return {"ok": True}


@router.get("/card/{signal_id}")
async def card(signal_id: str, u: dict = Depends(get_current_user)):
    sig = await _db().signals.find_one({"user_id": _uid(u), "id": signal_id}, {"_id": 0})
    if not sig:
        raise HTTPException(404, "Сигнал не найден")
    return {"card": await card_for(_uid(u), sig), "mark": sig.get("understanding_mark")}


def _window(start: str | None, end: str | None) -> dict:
    w = {}
    if start:
        w["$gte"] = start
    if end:
        w["$lte"] = end
    return w


@router.get("/history")
async def history(channel_id: str = "", start: str = "", end: str = "", unmarked: bool = False, q: str = "", signal_id: str = "",
                  limit: int = 30, offset: int = 0, u: dict = Depends(get_current_user)):
    """Signals with their (retrospective) cards for marking. Marking never changes trades or statistics."""
    uid = _uid(u)
    limit = max(1, min(limit, 100))
    base = {"user_id": uid, "text": {"$not": re.compile(r"^\[план")}}
    if signal_id:
        base["id"] = signal_id
    if channel_id:
        base["channel_id"] = _cid_filter(channel_id)
    if start or end:
        base["received_at"] = _window(start, end)
    if q:
        base["text"] = {"$regex": re.escape(q[:80]), "$options": "i", "$not": re.compile(r"^\[план")}
    filt = dict(base)
    if unmarked:
        filt["understanding_mark"] = {"$exists": False}
    d = _db()
    total_all = await d.signals.count_documents(base)
    marked = await d.signals.count_documents({**base, "understanding_mark": {"$exists": True}})
    total = await d.signals.count_documents(filt)
    rows = await d.signals.find(filt, {"_id": 0}).sort("received_at", -1).skip(max(0, offset)).limit(limit).to_list(limit)
    rules_cache, logs_cache, items = {}, {}, []
    for s in rows:
        ck = str(s.get("channel_id"))
        if ck not in rules_cache:
            rules_cache[ck] = await _all_rules(uid, s.get("channel_id"))
        pair = None
        if s.get("session_id"):
            if s["session_id"] not in logs_cache:
                lg = await d.session_log.find_one({"id": s["session_id"]}, {"_id": 0, "asset": 1, "otc": 1}) or {}
                logs_cache[s["session_id"]] = _pair_key(lg.get("asset"), lg.get("otc"))
            pair = logs_cache[s["session_id"]]
        rules, thr = rules_cache[ck]
        sig = {k: s.get(k) for k in ("id", "text", "channel", "channel_id", "received_at", "status", "note", "parsed", "session_id", "understanding_mark",
                                     "fix", "learned_rules")}
        items.append({"signal": sig, "card": build_card(s, pair, rules, thr), "mark": s.get("understanding_mark")})
    return {"items": items, "total": total, "marked": marked, "total_all": total_all, "offset": offset, "limit": limit}


@router.get("/sessions")
async def sessions(channel_id: str, days: int = 30, u: dict = Depends(get_current_user)):
    """Trading sessions of a channel for the history filter: messages split by pauses longer than 40 min (works for old signals too)."""
    since = dbmod.iso(dbmod.now() - timedelta(days=max(1, min(days, 120))))
    rows = await _db().signals.find({"user_id": _uid(u), "channel_id": _cid_filter(channel_id), "received_at": {"$gte": since},
                                     "text": {"$not": re.compile(r"^\[план")}},
                                    {"_id": 0, "received_at": 1, "understanding_mark": 1}).sort("received_at", 1).to_list(20000)
    out, cur = [], None
    for r in rows:
        ts = datetime.fromisoformat(r["received_at"]).timestamp()
        if cur is None or ts - cur["_last"] > GAP_S:
            cur = {"start": r["received_at"], "end": r["received_at"], "count": 0, "marked": 0, "_last": ts}
            out.append(cur)
        cur.update(end=r["received_at"], _last=ts)
        cur["count"] += 1
        cur["marked"] += bool(r.get("understanding_mark"))
    for x in out:
        x.pop("_last")
    return {"sessions": list(reversed(out))}


@router.get("/channels")
async def channels(u: dict = Depends(get_current_user)):
    s = await _db().settings.find_one({"_id": _uid(u)}, {"_id": 0, "tg_channels": 1}) or {}
    return {"channels": [{"id": str(c["id"]), "title": c.get("title") or str(c["id"]), "session": is_session_channel(c)} for c in s.get("tg_channels") or []]}


class BulkIn(BaseModel):
    channel_id: str = Field(min_length=1, max_length=80)
    start: str = Field(min_length=10, max_length=40)
    end: str = Field(min_length=10, max_length=40)


@router.post("/bulk-ok")
async def bulk_ok(body: BulkIn, u: dict = Depends(get_current_user)):
    """«Всё верно» for one session: only signals not marked yet; wrong ones are then corrected one by one."""
    uid = _uid(u)
    rows = await _db().signals.find({"user_id": uid, "channel_id": _cid_filter(body.channel_id), "received_at": _window(body.start, body.end),
                                     "text": {"$not": re.compile(r"^\[план")}, "understanding_mark": {"$exists": False}}, {"_id": 0}).to_list(2000)
    for s in rows:
        await save_mark(uid, s, "ok", None, "bulk", u.get("email") or uid)
    return {"marked": len(rows)}


@router.get("/rules")
async def rules(channel_id: str = "", u: dict = Depends(get_current_user)):
    f = {"user_id": _uid(u)}
    if channel_id:
        f["channel_key"] = channel_id
    rows = await _db().learned_rules.find(f, {"_id": 0}).sort("updated_at", -1).to_list(1000)
    for r in rows:
        r["field_label"] = lr.FIELD_RU.get(r["field"], r["field"])
        r["base_label"] = lr.value_label(r["field"], r.get("base")) if r.get("base") else None
        r["votes_labels"] = {lr.value_label(r["field"], k): n for k, n in (r.get("votes") or {}).items()}
    return {"rules": rows, "settings": await lr.settings(_uid(u))}


class RuleIn(BaseModel):
    enabled: bool


@router.put("/rules/{rid}")
async def rule_toggle(rid: str, body: RuleIn, u: dict = Depends(get_current_user)):
    r = await _db().learned_rules.find_one_and_update({"user_id": _uid(u), "id": rid}, {"$set": {"enabled": body.enabled}})
    if not r:
        raise HTTPException(404, "Правило не найдено")
    lr.invalidate(_uid(u))
    return {"ok": True, "enabled": body.enabled}


@router.delete("/rules/{rid}")
async def rule_delete(rid: str, u: dict = Depends(get_current_user)):
    """Forget a rule: its marks for this field stop voting (the marks themselves stay in history)."""
    uid = _uid(u)
    r = await _db().learned_rules.find_one({"user_id": uid, "id": rid}, {"_id": 0})
    if not r:
        raise HTTPException(404, "Правило не найдено")
    await _db().understanding_feedback.update_many({"user_id": uid, "id": {"$in": r["members"]}}, {"$set": {f"fields.{r['field']}.ignored": True}})
    await lr.rebuild(uid, r["channel_key"])
    return {"ok": True}


class ResetIn(BaseModel):
    channel_id: str = Field("", max_length=80)


@router.post("/reset")
async def reset(body: ResetIn, u: dict = Depends(get_current_user)):
    uid = _uid(u)
    f = {"user_id": uid, **({"channel_key": body.channel_id} if body.channel_id else {})}
    await _db().understanding_feedback.update_many(f, {"$set": {"ignored": True}})
    await _db().learned_rules.delete_many(f)
    lr.invalidate(uid)
    return {"ok": True}


class UfSettingsIn(BaseModel):
    learned_rules_on: bool | None = None
    understanding_tg_on: bool | None = None
    learned_similarity: float | None = Field(None, ge=0.2, le=1.0)


@router.get("/settings")
async def get_uf_settings(u: dict = Depends(get_current_user)):
    return await lr.settings(_uid(u))


@router.put("/settings")
async def put_uf_settings(body: UfSettingsIn, u: dict = Depends(get_current_user)):
    # explicit `is not None`: False must be stored (an earlier settings bug dropped false values)
    upd = {k: v for k, v in body.model_dump().items() if v is not None}
    if upd:
        await _db().settings.update_one({"_id": _uid(u)}, {"$set": upd}, upsert=True)
    lr.invalidate(_uid(u))
    return await lr.settings(_uid(u))
