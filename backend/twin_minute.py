"""Двойник ALEXGOODTRADE: вход КАЖДУЮ минуту внутри сессии (как трейдер в сессиях GOODTRADE), вне сессии — ничего.

Сессия: старт кнопкой «Начать сессию» (POST /api/twin-alex/session/start) или по расписанию (twin_alex.schedule, по умолчанию
HH:00 МСК 08–16 ч — 14 из 17 реальных стартов в начале часа), одна пара на сессию (настройка session_pair или лучший рейтинг из
whitelist), окно ~10 мин / до 10 входов. Внутри сессии на каждой минутной границе ровно один вход (решение за engine.DECIDE до
закрытия свечи, вход за entry_lead): плюс → на следующей минуте новая серия с базы; минус → перекрытие (до cap, ×mult —
общая логика серий Goodtrade через twin_alex.emit/finish_series и series_streak); последнее перекрытие не зашло → сессия
остановлена (голосовое 18). Стоп также по «Макс. N серий подряд», дневному убытку, лимиту сделок/входов, кнопке «Остановить».
Направление: правило v1, иначе отбой от уровня / против импульса (twin_learn.minute_decision, «принудительный вход»).
force_entry=False — внутри сессии входит только по сигналу правил. Только виртуально: каждый сигнал own_virtual_only."""
import asyncio
import random
import time
import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response

import twin_feed as feed
import twin_learn as L
import twin_levels as tl
from auth import get_current_user
from db import db, get_settings, iso

router = APIRouter(prefix="/api/twin-alex")
MSK = ZoneInfo("Europe/Moscow")
_locks: dict = {}


def settings(s: dict, rules: dict | None = None) -> dict:
    """twin_alex settings of v2; missing key = default, an explicit False/[] is kept."""
    d = s.get("twin_alex") or {}
    sched = d.get("schedule")
    return {"every_minute": d.get("every_minute") is not False, "force_entry": d.get("force_entry") is not False,
            "publish_feed": d.get("publish_feed") is not False,
            "schedule": [x for x in sched if isinstance(x, str)] if isinstance(sched, list) else L.schedule_slots(rules),
            "schedule_default": not isinstance(sched, list),
            "session_pair": d.get("session_pair") or None,
            "min_payout": d.get("min_payout", 90), "max_payout_skips": d.get("max_payout_skips", 3),
            "pairs": [p for p in d["pairs"] if isinstance(p, str)] if isinstance(d.get("pairs"), list) else list(L.PAIRS)}


def _lock(uid: str) -> asyncio.Lock:
    return _locks.setdefault(uid, asyncio.Lock())


def session_rules(rules: dict) -> dict:
    m = L.mcfg(rules)
    return {**rules, "session": {**rules["session"], "max_entries": int(m["max_entries"]), "window_min": float(m["window_min"])}}


async def fetch(po, pair: str, close_at: float, look: int, at: float) -> tuple:
    import twin_alex as ta
    try:
        closed = await ta.closed_candles(po, pair, look)
    except Exception as e:  # noqa: BLE001
        return None, f"{pair}: нет свечей PO ({type(e).__name__})"
    await asyncio.sleep(max(0.0, at - ta.CLOSE_READ_S - time.time()))
    ticks = await ta.fresh_ticks(po, pair, at)
    await asyncio.sleep(max(0.0, at - time.time()))
    cs, why = ta.forming(closed, ticks, int(close_at) - 60, time.time())
    return (cs, None) if not why else (None, f"{pair}: {why}")


async def minute(uid: str, close_at: float, s: dict, c: dict) -> None:
    async with _lock(uid):
        await _minute(uid, close_at, s, c)


async def _minute(uid: str, close_at: float, s: dict, c: dict) -> None:
    import engine
    import focus
    import twin_alex as ta
    rules = await ta.load_rules(uid)
    m = L.mcfg(rules)
    v2 = settings(s, rules)
    st = await ta.get_state(uid)
    sess = st.get("session") or {}
    ser = st.get("series")
    if st.get("last_entry_t") == int(close_at):
        return  # exactly one entry per candle
    local = datetime.fromtimestamp(close_at, MSK)
    if not sess.get("active"):
        ahead = datetime.fromtimestamp(close_at + float(m["announce_before_min"]) * 60, MSK)
        akey = ahead.strftime("%Y%m%d%H:%M")
        if v2["publish_feed"] and L.slot_at(ahead, v2["schedule"]) and st.get("announced") != akey:
            await ta.set_state(uid, announced=akey)
            feed.schedule(close_at - 60 + random.uniform(12, 38), lambda: feed.publish(uid, "анонс сессии", feed.announce_text(ahead.strftime("%H:%M")), akey))
        why = None
        nxt = datetime.fromtimestamp(close_at + 60, MSK)
        if st.get("start_request"):
            why = "кнопка «Начать сессию»"
        elif L.slot_at(nxt, v2["schedule"]) and st.get("slot_done") != nxt.strftime("%Y%m%d%H:%M"):
            why = f"по расписанию {nxt:%H:%M} МСК"
        if not why:
            return  # outside a session the twin does nothing
        po, src = ta.quote_po(uid)
        checks = dict(zip(v2["pairs"], await asyncio.gather(*(ta.pair_payout(uid, p) for p in v2["pairs"])))) if po else {}
        eligible = [p for p in v2["pairs"] if not ta.payout_reason(checks[p], v2["min_payout"])] if po else []
        pair, pwhy = L.pick_pair(eligible, rules, v2["session_pair"] if v2["session_pair"] in eligible else None)
        if pair is None or po is None:
            reason = f"нет пар с выплатой >= {v2['min_payout']:g}%" + (f" ({ta.health_note(uid)})" if po is None else "")
            await ta.set_state(uid, start_request=None, slot_done=nxt.strftime("%Y%m%d%H:%M"),
                               health={"ok": False, "note": reason, "at": iso()}, last_eval={"at": iso(), "note": reason, "pairs": v2["pairs"], "payouts": checks})
            from elog import event
            await event(uid, "twin", "info", "Сессия двойника не началась", reason)
            return
        manual = bool(st.get("start_request"))
        first_at = close_at + 60  # one minute for the pair screen and the «Торговый сигнал» card, as the trader does
        sess = ta.new_session(close_at, session_rules(rules), [pair], why)
        sess.update(every_minute=True, pair=pair, pair_why=pwhy, pair_payout=checks[pair], payout_skips=0,
                    first_at=first_at, mode="minute" if v2["force_entry"] else "signal",
                    ends_at=first_at + float(m["window_min"]) * 60)
        await ta.set_state(uid, session=sess, series=None, start_request=None, stop_request=None, first_plan=None, feed_last=None, slot_done=nxt.strftime("%Y%m%d%H:%M"))
        if v2["publish_feed"]:
            if manual:
                feed.schedule(time.time() + 1, lambda: feed.publish(uid, "анонс сессии", feed.announce_text(feed.hm(first_at, MSK)), sess["id"]))
            await _pair_msgs(uid, sess, rules)
        return
    if close_at < sess.get("first_at", 0):
        return
    if not ta.bypass_focus(s) and await focus.blocks(uid, ta.TWIN_ID):
        await ta.set_state(uid, health={"ok": False, "note": "Фокус на другом канале — двойник ждёт", "at": iso()})
        return
    po, src = ta.quote_po(uid)
    pair = sess["pair"]
    if po is None:
        await ta.set_state(uid, health={"ok": False, "note": ta.health_note(uid), "at": iso()})
        if ser:
            await ta.finish_series(uid, sess, ser, "aborted", "нет живых котировок Pocket Option — перекрытие не открываю", close_at, rules)
        return
    minute_t = int(close_at) - 60
    if ser and ser.get("leg_t") != minute_t and not ser.get("pending_overlap"):
        sess = await ta.finish_series(uid, sess, ser, "aborted", "серия прервана (пропущено решение, например перезапуск сервера)", close_at, rules)
        ser = None
    look = max(int(rules.get("lookback", 60)), int(m["level_lookback"]) + 2)
    cs, why = await fetch(po, pair, close_at, look, close_at - engine.DECIDE)
    await ta.set_state(uid, health={"ok": cs is not None, "note": why or f"котировки PO живые ({src})", "at": iso(), "source": src})
    if cs is None:
        if ser:
            await ta.finish_series(uid, sess, ser, "aborted", "котировки PO устарели — результат входа не определить, перекрытие не открываю", close_at, rules)
        return
    feed_ctx = {"pair": pair, "candles": cs, "close_at": close_at}
    ch = await ta.ensure_channel(uid)
    sset = ta.series_settings(s, rules)
    srules = session_rules(rules)
    if ser and not ser.get("pending_overlap"):
        op, op_src = await ta.leg_open_price(uid, ser["last_signal_id"])
        if op is None or not engine.po_family(op_src):
            sess = await ta.finish_series(uid, sess, ser, "aborted", "нет цены входа Pocket Option — серия остановлена", close_at, rules)
            ser = None
        else:
            res = engine.outcome(ser["direction"], op, cs[-1]["c"])
            engine.register_decision(ser["last_signal_id"], cs[-1]["c"], src, op, ser["direction"], res == "win",
                                     "doji" if res == "draw" else "green", "twin")
            depth = ser.get("depth", 0)
            if res == "win" or (res == "draw" and not (rules.get("series") or {}).get("doji_is_loss", True)):
                sess = await ta.finish_series(uid, sess, ser, "win" if res == "win" else "draw",
                                              "выиграл" + (" с первого раза" if not depth else f" на перекрытии {depth}"), close_at, rules)
                _result_msg(uid, sess, ser, depth, False, feed_ctx, v2)
                ser = None
            elif depth >= sset["max_overlaps"]:
                sess = await ta.finish_series(uid, sess, ser, "loss", f"проиграно {sset['max_overlaps']} перекрытий — серия закрыта, ставка на базу", close_at, rules)
                _result_msg(uid, sess, ser, depth, True, feed_ctx, v2)
                ser = None
                if m.get("stop_on_full_loss", True):
                    await _end(uid, sess, "последнее перекрытие не зашло — сессия остановлена, убыток принят (голосовое 18)", close_at, v2, lost=True)
                    return
            else:
                payout = await ta.pair_payout(uid, pair)
                reason = ta.payout_reason(payout, v2["min_payout"])
                if reason:
                    await _skip_payout(uid, sess, {**ser, "pending_overlap": True}, reason, close_at, v2)
                    return
                nd, owhy = L.overlap_direction(cs, ser["direction"], (ser.get("evidence") or {}).get("level"), rules)
                sig = await ta.emit(uid, ch, pair, nd, close_at, sess, {**ser, "understood": f"{ser.get('understood') or ''}; {owhy}"}, None,
                                    {"prev_signal_id": ser["last_signal_id"], "multiplier": sset["multiplier"], "depth": depth + 1}, (cs[-1]["c"], src))
                sess = {**sess, "entries": sess.get("entries", 0) + 1}
                ser = {**ser, "depth": depth + 1, "direction": nd, "last_signal_id": sig, "leg_t": int(close_at)}
                sess = {**sess, "payout_skips": 0, "pair_payout": payout}
                await ta.set_state(uid, session=sess, series=ser, last_entry_t=int(close_at))
                _plan_msg(uid, sess, ser, sset, feed_ctx, v2)
                return
    if ser and ser.get("pending_overlap"):
        payout = await ta.pair_payout(uid, pair)
        reason = ta.payout_reason(payout, v2["min_payout"])
        if reason:
            await _skip_payout(uid, sess, ser, reason, close_at, v2)
            return
        nd, owhy = L.overlap_direction(cs, ser["direction"], (ser.get("evidence") or {}).get("level"), rules)
        sig = await ta.emit(uid, ch, pair, nd, close_at, sess, {**ser, "understood": f"{ser.get('understood') or ''}; {owhy}"}, None,
                            {"prev_signal_id": ser["last_signal_id"], "multiplier": sset["multiplier"], "depth": ser["depth"] + 1}, (cs[-1]["c"], src))
        sess = {**sess, "entries": sess.get("entries", 0) + 1, "payout_skips": 0, "pair_payout": payout}
        ser = {**ser, "pending_overlap": False, "depth": ser["depth"] + 1, "direction": nd, "last_signal_id": sig, "leg_t": int(close_at)}
        await ta.set_state(uid, session=sess, series=ser, last_entry_t=int(close_at))
        _plan_msg(uid, sess, ser, sset, feed_ctx, v2)
        return
    stop = await ta.stop_reason(uid, s, srules, sess)
    if stop or st.get("stop_request"):
        await _end(uid, sess, stop or "кнопка «Остановить сессию»", close_at, v2)
        return
    fp = st.get("first_plan") or {}
    plan = fp.get("d") if not sess.get("entries") and fp.get("session_id") == sess.get("id") else None
    d = plan or L.minute_decision(cs, rules, force=v2["force_entry"])
    if not d:
        await ta.set_state(uid, last_eval={"at": iso(), "pairs": [pair], "fired": None, "note": "внутри сессии: правило не дало сигнала (режим «только по сигналу»)"})
        return
    payout = await ta.pair_payout(uid, pair)
    reason = ta.payout_reason(payout, v2["min_payout"])
    if reason:
        await _skip_payout(uid, sess, None, reason, close_at, v2)
        return
    forced = bool(d.get("forced"))
    ser = {"id": uuid.uuid4().hex, "pair": pair, "direction": d["direction"], "depth": 0, "rule_id": d["rule_id"], "rule": d["rule"],
           "video": d.get("video"), "evidence": d.get("evidence") or {}, "started_at": iso(), "forced": forced,
           "understood": (f"{L.FORCED}: " if forced else "") + f"вход каждую минуту: {d.get('why')}" + (f"; {tl.understood(d)}" if not forced else "")}
    sig = await ta.emit(uid, ch, pair, d["direction"], close_at, sess, ser, {**d, "rule": ser["understood"]}, None, (cs[-1]["c"], src))
    sess = {**sess, "entries": sess.get("entries", 0) + 1, "payout_skips": 0, "pair_payout": payout}
    ser = {**ser, "last_signal_id": sig, "leg_t": int(close_at)}
    await ta.set_state(uid, session=sess, series=ser, last_entry_t=int(close_at),
                       last_eval={"at": iso(), "pairs": [pair], "fired": d["rule_id"], "forced": bool(d.get("forced"))})
    _plan_msg(uid, sess, ser, sset, feed_ctx, v2)


async def _skip_payout(uid: str, sess: dict, ser: dict | None, reason: str, close_at: float, v2: dict) -> None:
    import engine
    import twin_alex as ta
    count = sess.get("payout_skips", 0) + 1
    sess = {**sess, "payout_skips": count}
    await ta.set_state(uid, session=sess, series=ser, health={"ok": False, "note": reason, "at": iso()},
                       last_eval={"at": iso(), "pairs": [sess["pair"]], "fired": None, "note": reason})
    if count < v2["max_payout_skips"]:
        return
    note = f"{reason}; подряд пропущено минут: {count} — сессия остановлена"
    if ser:
        sess = await ta.finish_series(uid, sess, ser, "aborted", note, close_at, await ta.load_rules(uid))
    if v2["publish_feed"]:
        await feed.publish(uid, "стоп: выплата", note, sess["id"])
    st = await ta.get_state(uid)
    if close_at - st.get("payout_alert_at", 0) >= 6 * 3600:
        await ta.set_state(uid, payout_alert_at=close_at)
        await engine.send_tg(uid, f"Двойник ALEXGOODTRADE: {note}", translate=False)
    await _end(uid, sess, note, close_at, v2)


async def _end(uid: str, sess: dict, reason: str, close_at: float, v2: dict, lost: bool = False) -> None:
    import twin_alex as ta
    await ta.end_session(uid, sess, reason, close_at)
    await ta.set_state(uid, stop_request=None)
    if v2["publish_feed"] and sess.get("entries"):
        txt = feed.final_text(sess.get("won", 0), sess.get("series", 0), sess.get("first_won", 0), lost)
        feed.schedule(close_at + random.uniform(30, 40), lambda: feed.publish(uid, "финал сессии", txt, sess["id"], extra={"reason": reason}))


async def _pair_msgs(uid: str, sess: dict, rules: dict) -> None:
    """Pair caption + terminal screen (~65 s before the first entry), and the «Торговый сигнал» card 38–46 s before it with the
    direction decided then (the first entry keeps that direction, like the trader who posts the card in advance)."""
    import twin_alex as ta
    first_at = sess["first_at"]
    pair = sess["pair"]

    async def post_pair():
        po, _ = ta.quote_po(uid)
        cs = await ta.closed_candles(po, pair, 60) if po else []
        _, _, lv = L.level_set(cs + cs[-1:], await ta.load_rules(uid)) if len(cs) > 20 else (None, None, [])
        payout = await ta.pair_payout(uid, pair)
        label = f"выплата {payout['payout']:g}%" if payout["payout"] is not None else "выплата неизвестна"
        await feed.publish(uid, "пара", f"{feed.pair_label(pair)} · {label}", sess["id"],
                           feed.terminal(pair, cs, datetime.now(MSK).strftime("%H:%M:%S"), [x["price"] for x in lv]),
                           extra={"pair_why": sess.get("pair_why")})

    async def post_card():
        po, _ = ta.quote_po(uid)
        if po is None:
            return
        r = await ta.load_rules(uid)
        look = int(L.mcfg(r)["level_lookback"]) + 2
        closed = await ta.closed_candles(po, pair, look)
        ticks = await ta.fresh_ticks(po, pair, time.time() + 1.5)
        cs, _ = ta.forming(closed, ticks, int(first_at) - 60, time.time())
        st = await ta.get_state(uid)
        cur = st.get("session") or {}
        if cur.get("id") != sess["id"] or not cs:
            return
        s = await get_settings(uid)
        if ta.payout_reason(await ta.pair_payout(uid, pair), settings(s)["min_payout"]):
            return
        d = L.minute_decision(cs, r, force=sess.get("mode") != "signal")
        if not d:
            return
        await ta.set_state(uid, first_plan={"session_id": sess["id"], "d": d})
        s = await get_settings(uid)
        sset = ta.series_settings(s, r)
        fid = await feed.publish(uid, "таблица «Торговый сигнал»", "", sess["id"],
                                 feed.card(pair, feed.hm(first_at, MSK), d["direction"], sset["multiplier"], sset["max_overlaps"]),
                                 extra={"rule_id": d["rule_id"], "why": d.get("why"), "evidence": _ev(d), "direction": d["direction"]})
        await ta.set_state(uid, feed_last=fid)

    feed.schedule(first_at - random.uniform(62, 75), post_pair)
    feed.schedule(first_at - random.uniform(38, 46), post_card)


def _ev(d: dict) -> dict:
    ev = d.get("evidence") or {}
    return {k: ev.get(k) for k in ("level", "touches", "wicks", "strength", "wick_ratio", "dist_atr") if ev.get(k) is not None}


def _plan_msg(uid: str, sess: dict, ser: dict, sset: dict, ctx: dict, v2: dict) -> None:
    if not v2["publish_feed"]:
        return
    entry = ctx["close_at"]
    first = sess.get("entries", 0) == 1
    txt = feed.plan_text(ser["direction"], ser.get("depth", 0), feed.hm(entry, MSK), feed.next_hm(entry, MSK), first,
                         ser.get("depth", 0) < sset["max_overlaps"], random.Random(f"{ser['id']}{ser.get('depth', 0)}"))

    async def post():
        import twin_alex as ta
        fid = await feed.publish(uid, "план входа", txt, sess["id"], reply_to=(await ta.get_state(uid)).get("feed_last"),
                                 extra={"series_id": ser["id"], "depth": ser.get("depth", 0), "rule_id": ser.get("rule_id"),
                                        "understood": ser.get("understood"), "evidence": _ev(ser), "forced": ser.get("forced")})
        await ta.set_state(uid, feed_last=fid)

    feed.schedule(entry + random.uniform(20, 35), post)


def _result_msg(uid: str, sess: dict, ser: dict, depth: int, lost: bool, ctx: dict, v2: dict) -> None:
    if not v2["publish_feed"] or lost:
        return  # a lost series is reported by the session final («Минус…»)
    note = feed.STAGE.get(depth, f"Перекрытие {depth}")
    img = feed.terminal(ctx["pair"], ctx["candles"], feed.hm(ctx["close_at"], MSK) + ":02", None,
                        {"note": note, "stake_x": 2.5 ** depth})

    async def post():
        await feed.publish(uid, "результат серии", f"{note}\n{feed.pair_label(ctx['pair'])} {feed.NOUN[ser['direction']]} M1", sess["id"], img,
                           extra={"series_id": ser["id"], "depth": depth})

    feed.schedule(ctx["close_at"] + random.uniform(10, 15), post)


# ── API: session buttons, feed ───────────────────────────────────────────────────────────────────────────────────

@router.post("/session/start")
async def start_session(u: dict = Depends(get_current_user)):
    import twin_alex as ta
    uid = u["user_id"]
    s = await get_settings(uid)
    if not ta.cfg(s)["enabled"]:
        raise HTTPException(409, "Сначала включите двойника")
    st = await ta.get_state(uid)
    if (st.get("session") or {}).get("active"):
        return {"ok": True, "note": "сессия уже идёт", "session": st.get("session")}
    await ta.set_state(uid, start_request=iso(), stop_request=None)
    return {"ok": True, "note": "сессия начнётся со следующей минуты (анонс, пара, таблица, первый вход через ~1–2 мин)"}


@router.post("/session/stop")
async def stop_session(u: dict = Depends(get_current_user)):
    import twin_alex as ta
    uid = u["user_id"]
    st = await ta.get_state(uid)
    sess = st.get("session") or {}
    await ta.set_state(uid, start_request=None)
    if not sess.get("active"):
        return {"ok": True, "note": "сессии нет"}
    if st.get("series"):
        await ta.set_state(uid, stop_request=iso())
        return {"ok": True, "note": "серия доигрывается до результата/перекрытий, новых входов не будет"}
    await _end(uid, sess, "кнопка «Остановить сессию»", time.time(), settings(await get_settings(uid)))
    return {"ok": True, "note": "сессия остановлена"}


@router.get("/feed")
async def get_feed(limit: int = 50, u: dict = Depends(get_current_user)):
    rows = await db.signals.find({"user_id": u["user_id"], "channel_id": feed.TWIN_ID, "twin_feed": {"$exists": True}},
                                 {"_id": 0}).sort("received_at", -1).limit(max(1, min(limit, 200))).to_list(200)
    return rows


@router.get("/feed/image/{fid}")
async def feed_image(fid: str, u: dict = Depends(get_current_user)):
    d = await db.twin_feed_images.find_one({"_id": fid, "user_id": u["user_id"]})
    if not d:
        raise HTTPException(404, "нет картинки")
    return Response(content=bytes(d["png"]), media_type="image/png")


def utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()
