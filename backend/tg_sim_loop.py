"""Переключатель «Симуляция торговли» тестового канала: пока включён, в канале идут сессии в стиле Goodtrade одна за другой.

Каждая сессия: анонс → пара → таблица «Торговый сигнал» → ответы-планы каждую минуту («Если сделка зайдёт… если не зайдёт,
в HH:MM перекрытие…») → скрины «С первого раза» / «Первое…Третье перекрытие» → «Закончим на сегодня, взяли N из M»; затем пауза
и следующая сессия. Время реальное (МСК), пары — OTC с живой выплатой PO. Итог каждой минуты «трейдер» берёт по котировкам PO
(engine._price_at); нет котировок — жребий (в журнале отмечено). Бот торгует по этим постам как по обычному каналу.

Безопасность:
- публикация только в SIM_CHANNEL (проверка id перед каждым постом; GOODTRADE и любые другие каналы — отказ);
- у канала должно быть включено «только виртуально» (virtual_channel: нет PO DEMO/REAL и зеркала) — проверка при включении
  и перед каждым постом; флаг сняли → симуляция выключается сама, ничего не отправив;
- публикация существующим способом tg_sim (tg_sim.check / tg_sim.post), токены и сессии не читаются и не пишутся;
- только администратор; настройки пользователя не меняются (пишется только db.tg_sim_toggle).
Состояние (вкл/выкл, счётчики, текущая сессия) хранится в БД: после перезапуска ВКЛ возобновляется на лидере, ВЫКЛ — нет."""
import asyncio
import logging
import random
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import require_admin
from db import db, iso

import tg_sim
import tg_sim_plan as P
import virtual_channel

log = logging.getLogger("tg_sim_loop")
router = APIRouter(prefix="/api/tg-sim/toggle")
SIM_CHANNEL = -1005623699565  # «Му 1st Signal Channel» — собственный тестовый канал пользователя
GOODTRADE_CHANNEL = -1003659359280
PAIRS = ("EUR/CHF OTC", "GBP/USD OTC", "AUD/CAD OTC", "CAD/JPY OTC", "EUR/HUF OTC", "CAD/CHF OTC", "BHD/CNY OTC",
         "CHF/JPY OTC", "EUR/GBP OTC", "AUD/CHF OTC", "USD/CAD OTC", "EUR/USD OTC")
LEAD_S = 225  # first entry ≥ this far after the session starts (announce ~3.5 min before, like the trader)
PAUSE_S = (240, 480)  # between sessions
SERIES = (3, 5)  # series per session
SAME_DIR_OVERLAP = 0.7
RESULT_AT_S = 4.0  # the trader's result of a minute is read this long after the candle closed
PRICE_TIMEOUT_S = 6.0
COIN_WIN = 0.55
RESUME_FINISH_S = 30 * 60  # a session interrupted by a restart gets its «Закончим» only if it is this fresh
SUPERVISE_S = 5.0
LOG_KEEP = 40
_tasks: dict = {}
_locks: dict = {}
_sup: dict = {"task": None}


class Stopped(Exception):
    pass


class ToggleIn(BaseModel):
    enabled: bool


def allowed(cid) -> bool:
    try:
        c = int(cid)
    except (TypeError, ValueError):
        return False
    return c == SIM_CHANNEL and c != GOODTRADE_CHANNEL


def po_asset(pair: str) -> str:
    return pair.replace(" OTC", "").replace("/", "") + "_otc"


def hm(ts: float) -> str:
    return P.hm(datetime.fromtimestamp(ts, timezone.utc))


def final_text(won: int, done: int) -> str:
    return f"Закончим на сегодня, взяли {won} из {done}\n\nКто заработал ставим 👍🏻" if done else "Закончим на сегодня"


async def get_state(uid: str) -> dict:
    return await db.tg_sim_toggle.find_one({"_id": uid}) or {}


async def _set(uid: str, **fields) -> None:
    await db.tg_sim_toggle.update_one({"_id": uid}, {"$set": fields}, upsert=True)


async def _log(uid: str, line: str) -> None:
    log.info("tg_sim_loop %s: %s", uid, line)
    await db.tg_sim_toggle.update_one({"_id": uid}, {"$push": {"log": {"$each": [f"{iso()[11:19]} {line}"], "$slice": -LOG_KEEP}}},
                                      upsert=True)


async def _off(uid: str, reason: str) -> None:
    await _set(uid, enabled=False, stop_reason=reason, stopped_at=iso())
    await _log(uid, "ВЫКЛ: " + reason)


async def until(ts: float) -> None:
    while True:
        left = ts - time.time()
        if left <= 0:
            return
        await asyncio.sleep(min(left, 1.0))


def _image(spec: dict, seed: int):
    try:
        import base64
        import tg_sim_render
        return base64.b64encode(tg_sim_render.image_for(spec, P.CARD_FOOTER, seed)).decode()
    except Exception as e:  # noqa: BLE001 — no font/Pillow: the post goes out as text
        log.warning("tg_sim_loop image %s: %s", spec.get("type"), e)
        return None


def card_text(pair: str, t_hm: str, direction: str) -> str:
    return (f"Торговый сигнал\nВалютная пара\n{pair}\nВремя\n{t_hm} мск\nНаправление\n{direction}\nЭкспирация\n1 минута\n"
            f"Перекрытия\nдо 3х\n{P.CARD_FOOTER}")


async def send(uid: str, method: str, text: str, label: str, image: dict = None, reply_mid=None, final: bool = False,
               cid=SIM_CHANNEL) -> int:
    """One post of the simulated trader. Refuses any channel but SIM_CHANNEL, a switched-off toggle (except the closing
    «Закончим» of OFF) and a channel without «только виртуально»."""
    if not allowed(cid):
        raise Stopped(f"канал {cid} не тестовый — публикация запрещена")
    st = await get_state(uid)
    if not final and not st.get("enabled"):
        raise Stopped("выключено")
    if not await virtual_channel.is_virtual(uid, cid):
        await _off(uid, "у канала сняли «только виртуально» — симуляция остановлена, сообщения не отправляются")
        raise Stopped("нет «только виртуально»")
    m = {"kind": "text", "text": text}
    if image:
        b64 = _image(image, int(time.time()))
        if b64:
            m = {"kind": "photo", "text": text, "image_b64": b64}
        elif image.get("type") == "card":
            m = {"kind": "text", "text": card_text(image["pair"], image["time"], image["direction"])}
        elif not text:
            m = {"kind": "text", "text": image.get("pair") or label}
    mid = await tg_sim.post(uid, method, int(cid), m, reply_mid)
    await db.tg_sim_toggle.update_one({"_id": uid}, {"$inc": {"messages_sent": 1}, "$set": {
        "last_message": {"at": iso(), "label": label, "text": (m["text"] or "")[:200], "kind": m["kind"], "tg_message_id": mid}}})
    await _log(uid, f"опубликовано: {label}")
    return mid


async def pick_pair(uid: str, rnd: random.Random) -> tuple:
    """A random OTC pair among those with a live PO payout; without any payout data — any pair of the list."""
    import prices
    cands = list(PAIRS)
    rnd.shuffle(cands)
    for pair in cands[:6]:
        try:
            value, src = await asyncio.wait_for(prices.payout_now(uid, po_asset(pair)), 8)
        except Exception:  # noqa: BLE001
            continue
        if value and float(value) > 0 and src and "устарела" not in str(src):
            return pair, float(value)
    return cands[0], None


async def leg_result(uid: str, asset: str, direction: str, minute: float, rnd: random.Random) -> tuple:
    """(win|loss|draw, source) of a 1-min leg opened at `minute`, by PO prices; a coin when PO has no quotes."""
    import engine
    try:
        (op, _), (cl, src) = await asyncio.wait_for(asyncio.gather(engine._price_at(uid, asset, minute),
                                                                   engine._price_at(uid, asset, minute + 60)), PRICE_TIMEOUT_S)
    except Exception:  # noqa: BLE001
        op = cl = src = None
    if op is None or cl is None:
        return ("win" if rnd.random() < COIN_WIN else "loss"), "жребий (нет котировок PO)"
    return engine.outcome(direction, op, cl), f"PO: {op} → {cl} ({src})"


def flip(d: str) -> str:
    return "put" if d == "call" else "call"


async def run_session(uid: str, method: str, n: int, rnd: random.Random) -> dict:
    pair, payout = await pick_pair(uid, rnd)
    asset = po_asset(pair)
    E = (int(time.time() + LEAD_S) // 60 + 1) * 60
    target = rnd.randint(*SERIES)
    cur = {"n": n, "pair": pair, "payout": payout, "first_entry": hm(E), "started_at": iso(), "active": True, "sent": 0,
           "series_target": target, "series_won": 0, "series_done": 0, "legs": []}
    await _set(uid, current=cur)
    await _log(uid, f"сессия #{n}: {pair}{f' ({payout:g}%)' if payout else ''}, первый вход {hm(E)} МСК, серий {target}")

    async def post(at: float, text: str, label: str, **kw) -> int:
        await until(at)
        mid = await send(uid, method, text, label, **kw)
        cur["sent"] += 1
        await _set(uid, **{"current.sent": cur["sent"], "current.last_mid": mid})
        return mid

    await post(E - rnd.uniform(200, 215), P.ANNOUNCE.format(hm=hm(E)), "анонс сессии")
    await post(E - rnd.uniform(62, 75), pair, "пара")
    d = rnd.choice(("call", "put"))
    prev = await post(E - rnd.uniform(38, 46), "", "таблица «Торговый сигнал»",
                      image={"type": "card", "pair": pair, "time": hm(E), "direction": P.NOUN[d]})
    k, stage, won, done = 0, 0, 0, 0
    while True:
        M = E + 60 * k
        minute = datetime.fromtimestamp(M, timezone.utc)
        nxt_loss = (d if rnd.random() < SAME_DIR_OVERLAP else flip(d)) if stage < P.MAX_OVERLAPS else None
        nxt_win = None if done + 1 >= target else rnd.choice(("call", "put"))
        text = P.plan_text({"direction": d, "stage": stage}, nxt_win, nxt_loss, minute, k == 0, rnd)
        delay = rnd.uniform(18, 25) if k == 0 else rnd.uniform(20, 32) if stage == 0 else rnd.uniform(20, 40)
        prev = await post(M + delay, text, f"план {hm(M)}: {'перекрытие ' + str(stage) if stage else 'вход'} {P.NOUN[d]}", reply_mid=prev)
        await until(M + 60 + RESULT_AT_S)
        res, src = await leg_result(uid, asset, d, M, rnd)
        cur["legs"].append({"minute": hm(M), "direction": d, "stage": stage, "result": res, "source": src})
        await _set(uid, **{"current.legs": cur["legs"]})
        await _log(uid, f"{hm(M)} {P.NOUN[d]}{' перекрытие ' + str(stage) if stage else ''}: {res} — {src}")
        end = M + 60
        if res == "win":
            won, done = won + 1, done + 1
            await _set(uid, **{"current.series_won": won, "current.series_done": done})
            if nxt_win is None:
                await post(end + rnd.uniform(10, 15), P.STAGE_LABEL[stage], f"скрин итога: {P.STAGE_LABEL[stage]}", reply_mid=prev,
                           image={"type": "trade", "pair": pair, "direction": d, "clock": end - 1, "stake": round(P.BASE_STAKE * P.MULT ** stage, 2),
                                  "profit": round(P.BASE_STAKE * P.MULT ** stage * 0.92), "closed": True, "note": f"{pair} {P.NOUN[d]} M1"})
                break
            prev = await post(end + rnd.uniform(10, 15), P.STAGE_LABEL[stage], f"скрин: {P.STAGE_LABEL[stage]} → новый вход {P.NOUN[nxt_win]}",
                              reply_mid=prev, image={"type": "trade", "pair": pair, "direction": nxt_win, "clock": end + rnd.uniform(1, 3),
                                                     "stake": P.BASE_STAKE, "profit": round(P.BASE_STAKE * P.MULT ** stage * 0.92),
                                                     "note": f"{pair} {P.NOUN[nxt_win]} M1"})
            d, stage = nxt_win, 0
        elif nxt_loss is None:  # the last overlap lost (a draw counts as not won for the trader)
            done += 1
            await _set(uid, **{"current.series_done": done})
            await post(end + rnd.uniform(12, 18), "Минус. Зафиксировали убыток, стоп торговля", "минус", reply_mid=prev)
            break
        else:
            d, stage = nxt_loss, stage + 1
        k += 1
    await post(time.time() + rnd.uniform(18, 25), final_text(won, done), "финал: Закончим на сегодня")
    await db.tg_sim_toggle.update_one({"_id": uid}, {"$set": {"current.active": False, "current.ended_at": iso()}, "$inc": {"sessions": 1}})
    await _log(uid, f"сессия #{n} завершена: взяли {won} из {done}")
    return {"won": won, "done": done}


async def finish_current(uid: str, method: str = None, max_age_s: float = None) -> bool:
    """Closes an unfinished session with «Закончим на сегодня» (only once: the flag is cleared atomically first)."""
    st = await get_state(uid)
    cur = st.get("current") or {}
    r = await db.tg_sim_toggle.update_one({"_id": uid, "current.active": True}, {"$set": {"current.active": False, "current.ended_at": iso()}})
    if not r.modified_count or not cur.get("sent"):
        return False
    if max_age_s is not None:
        last = (st.get("last_message") or {}).get("at") or cur.get("started_at")
        if last and time.time() - datetime.fromisoformat(last).timestamp() > max_age_s:
            await _log(uid, f"сессия #{cur.get('n')} прервана давно — закрыта без сообщения")
            return False
    legs = cur.get("legs") or []
    done = cur.get("series_done", 0) + (1 if legs and legs[-1]["result"] != "win" else 0)
    try:
        await send(uid, method or st.get("method") or "user", final_text(cur.get("series_won", 0), done), "финал (выключение): Закончим на сегодня",
                   final=True)
    except Exception as e:  # noqa: BLE001
        await _log(uid, f"«Закончим» не отправлено: {type(e).__name__}: {str(e)[:150]}")
        return False
    await db.tg_sim_toggle.update_one({"_id": uid}, {"$inc": {"sessions": 1}})
    return True


async def loop(uid: str) -> None:
    rnd = random.Random()
    try:
        st = await get_state(uid)
        if (st.get("current") or {}).get("active"):
            await _log(uid, "продолжение после перезапуска сервера: прерванная сессия закрывается")
            await finish_current(uid, max_age_s=RESUME_FINISH_S)
            await _set(uid, next_session_at=time.time() + rnd.uniform(*PAUSE_S))
        while True:
            st = await get_state(uid)
            if not st.get("enabled"):
                return
            await until(float(st.get("next_session_at") or 0))
            if not (await get_state(uid)).get("enabled"):
                return
            c = await tg_sim.check(uid, SIM_CHANNEL)
            if not c.get("ok"):
                await _off(uid, "публиковать нельзя: " + "; ".join(c.get("reasons") or ["проверка не прошла"]))
                return
            await _set(uid, method=c["method"])
            n = int(st.get("sessions_started") or 0) + 1
            await _set(uid, sessions_started=n, last_error=None)
            try:
                await run_session(uid, c["method"], n, rnd)
            except (Stopped, asyncio.CancelledError):
                raise
            except Exception as e:  # noqa: BLE001 — a failed post ends this session; the next one starts after the pause
                log.exception("tg_sim_loop session")
                await _set(uid, last_error=f"{type(e).__name__}: {str(e)[:250]}", **{"current.active": False})
                await _log(uid, f"сессия #{n} оборвана ошибкой: {type(e).__name__}: {str(e)[:150]}")
            await _set(uid, next_session_at=time.time() + rnd.uniform(*PAUSE_S))
    except Stopped as e:
        log.info("tg_sim_loop %s stopped: %s", uid, e)
    finally:
        if _tasks.get(uid) is asyncio.current_task():
            _tasks.pop(uid, None)


def running(uid: str) -> bool:
    t = _tasks.get(uid)
    return bool(t and not t.done())


def ensure(uid: str) -> bool:
    import cluster
    if running(uid) or not cluster.state.get("leader"):
        return False
    _tasks[uid] = asyncio.create_task(loop(uid))
    return True


async def halt(uid: str) -> None:
    t = _tasks.pop(uid, None)
    if t and not t.done():
        t.cancel()
        await asyncio.wait([t], timeout=10)


async def supervise_once() -> None:
    import cluster
    if not cluster.state.get("leader"):
        for uid in list(_tasks):
            await halt(uid)
        return
    async for d in db.tg_sim_toggle.find({}, {"_id": 1, "enabled": 1, "current.active": 1}):
        if d.get("enabled"):
            ensure(d["_id"])
        elif (d.get("current") or {}).get("active") and not running(d["_id"]):
            await finish_current(d["_id"], max_age_s=RESUME_FINISH_S)


async def supervisor() -> None:
    while True:
        try:
            await supervise_once()
        except Exception:  # noqa: BLE001
            log.exception("tg_sim_loop supervisor")
        await asyncio.sleep(SUPERVISE_S)


async def start_supervisor() -> None:
    if _sup["task"] is None or _sup["task"].done():
        _sup["task"] = asyncio.ensure_future(supervisor())


async def view(uid: str) -> dict:
    st = await get_state(uid)
    ch = virtual_channel.channel_of(await virtual_channel._engine().get_settings(uid), SIM_CHANNEL)
    cur = st.get("current") or {}
    return {"enabled": bool(st.get("enabled")), "running": running(uid), "channel_id": str(SIM_CHANNEL), "title": (ch or {}).get("title"),
            "in_settings": bool(ch), "virtual_only": virtual_channel.flagged(ch), "since": st.get("since"),
            "sessions": int(st.get("sessions") or 0), "messages_sent": int(st.get("messages_sent") or 0),
            "last_message": st.get("last_message"), "next_session_at": st.get("next_session_at"),
            "current": {k: cur.get(k) for k in ("n", "pair", "first_entry", "active", "series_won", "series_done", "series_target")} if cur else None,
            "legs": (cur.get("legs") or [])[-8:], "stop_reason": st.get("stop_reason"), "last_error": st.get("last_error"),
            "log": (st.get("log") or [])[-15:]}


@router.get("")
async def toggle_state(u: dict = Depends(require_admin)):
    return await view(u["user_id"])


@router.post("")
async def toggle(body: ToggleIn, u: dict = Depends(require_admin)):
    uid = u["user_id"]
    lock = _locks.setdefault(uid, asyncio.Lock())
    async with lock:
        if not body.enabled:
            st = await get_state(uid)
            await _set(uid, enabled=False, stop_reason="выключено кнопкой", stopped_at=iso())
            await halt(uid)
            closed = await finish_current(uid)
            if st.get("enabled"):
                await _log(uid, "ВЫКЛ кнопкой" + (" — текущая сессия закрыта «Закончим на сегодня»" if closed else ""))
            return {**await view(uid), "changed": bool(st.get("enabled")), "closed_session": closed}
        st = await get_state(uid)
        if st.get("enabled"):
            ensure(uid)
            return {**await view(uid), "changed": False, "already": True}
        s = await virtual_channel._engine().get_settings(uid)
        ch = virtual_channel.channel_of(s, SIM_CHANNEL)
        if not ch:
            raise HTTPException(404, f"Тестового канала {SIM_CHANNEL} нет в ваших каналах — симуляция не запущена")
        if not virtual_channel.flagged(ch):
            raise HTTPException(403, f"У канала «{ch.get('title')}» не включено «только виртуально» — симуляция не запущена, ничего не отправлено. "
                                     "Включите «только виртуально» и нажмите ещё раз.")
        if await db.tg_sim_runs.find_one({"user_id": uid, "status": "running"}, {"_id": 1}):
            raise HTTPException(409, "Идёт разовая имитация tg_sim — дождитесь её окончания или остановите её")
        c = await tg_sim.check(uid, SIM_CHANNEL)
        if not c.get("ok"):
            raise HTTPException(403, "Публиковать нельзя: " + "; ".join(c.get("reasons") or ["проверка не прошла"]))
        await db.tg_sim_toggle.update_one({"_id": uid}, {"$set": {"enabled": True, "since": iso(), "method": c["method"], "stop_reason": None,
                                                                  "last_error": None, "next_session_at": time.time()}}, upsert=True)
        await _log(uid, f"ВКЛ: канал «{ch.get('title')}» (только виртуально), способ «{c['method']}»")
        ensure(uid)
        return {**await view(uid), "changed": True}
