"""«Что я понял» + обучение по пометкам: карточки для каждого типа сообщения (тексты сессий 20–21.12), хранение пометок,
правило с первой пометки, большинство голосов, равенство → свежая пометка + «спорное», группировка по смыслу, отключение/удаление/сброс,
kill switch, аудит в примечании, ретроспективная разметка не меняет сделки, торговля не ждёт пометок, строки отчёта сессии."""
import asyncio
import copy
import json
import types

import pytest

from test_goodtrade_session_chain import CH_ID, UID, sim  # noqa: F401  (env + stubs before engine)
from test_goodtrade_session_1221 import SESSION_1221, replay_1221, minute_of  # noqa: E402
import engine  # noqa: E402
import learned_rules as lr  # noqa: E402
import sessrep  # noqa: E402
import understanding as uf  # noqa: E402

U = {"user_id": UID, "email": "owner@example.com"}


def msg(prefix):
    return next((m[1], m[2]) for m in SESSION_1221 if m[1].startswith(prefix))


def sig(text, extra=None, **kw):
    return {"id": kw.pop("id", f"s-{abs(hash(text)) % 10 ** 8}"), "user_id": UID, "text": text, "channel": "GOODTRADE СИГНАЛЫ", "channel_id": CH_ID,
            "source": "telegram", "received_at": kw.pop("received_at", "2026-12-21T06:30:28+00:00"), "status": "ignored", "parsed": None, "note": "",
            **(extra or {}), **kw}


def fields(card):
    return {f["field"]: f for f in card["fields"]}


def run(coro):
    return asyncio.run(coro)


_SIM = []


@pytest.fixture(autouse=True)
def _clear_cache():
    lr.invalidate()
    yield
    lr.invalidate()


# ── 1. cards for every message type ───────────────────────────────────────────────────────────────────────────────

def test_card_first_entry_plan_both_branches():
    c = uf.build_card(sig("Если сделка зайдёт, в 9 31 продадим, если сделка не зайдёт, в 9 31 перекрытие покупка"), "CADCHF_otc")
    f = fields(c)
    assert c["kind"] == "first_entry" and c["uncertain"] == []
    assert f["win"]["value"] == "dir:put" and f["loss"]["value"] == "ov:call" and f["pair"]["value"] == "CADCHF_otc"
    assert "Зайдёт → 09:31 продажа" in c["lines"] and "Не зайдёт → 09:31 перекрытие покупка" in c["lines"]
    assert any("09:30:59.4" in x for x in c["lines"]), c["lines"]
    assert {o["value"] for o in f["win"]["options"]} >= {"dir:call", "stop"} and 2 <= len(f["win"]["options"]) <= 3


def test_card_shorthand_loss_without_if_is_flagged():
    # the user's shorthand: the base parser reads no «не зайдёт» branch here — the card says so and offers options
    c = uf.build_card(sig("Если сделка зайдёт, в 9 31 продадим, не зайдёт — 9 31 перекрытие покупка"))
    f = fields(c)
    assert f["win"]["value"] == "dir:put" and f["loss"]["value"] == "gap" and "loss" in c["uncertain"]
    assert [o["value"] for o in f["loss"]["options"]] == ["ov:call", "ov:put", "stop"]


def test_card_overlap_with_stop_and_someone_again():
    text = "В 09:33 открыли перекрытие продажи, если кто-то зайдёт, продадим ещё раз 09:34, если сделка не зайдёт, фиксируем убыток останавливаем торговля"
    c = uf.build_card(sig(text))
    f = fields(c)
    assert c["kind"] == "plan" and f["direction"]["value"] == "put" and f["time"]["value"] == "shift:0"
    assert f["win"]["value"] == "dir:put" and "win" in c["uncertain"]  # «кто-то», «ещё раз»
    assert f["loss"]["value"] == "stop" and "Не зайдёт → стоп, не входим" in c["lines"]
    assert "Сейчас: перекрытие продажа в 09:33" in c["lines"]


def test_card_again_buy_and_overlap():
    c = uf.build_card(sig("Если сделка заходит, в 16:07 купим ещё раз, если сделка не заходит, в 16:07 перекрытие покупка"))
    f = fields(c)
    assert c["kind"] == "plan" and f["win"]["value"] == "dir:call" and f["loss"]["value"] == "ov:call"


def test_card_pair_start_shot_stop_end_report_not_signal():
    pair = uf.build_card(sig("EUR/GBP OTC"))
    assert pair["kind"] == "pair" and fields(pair)["pair"]["value"] == "EURGBP_otc" and "Пара: EURGBP OTC" in pair["lines"]
    start = uf.build_card(sig(SESSION_1221[0][1]))
    assert start["kind"] == "start" and "Начало сессии: 09:30 МСК" in start["lines"]
    text, extra = msg("Третье перекрытие")
    shot = uf.build_card(sig(text, extra))
    assert shot["kind"] == "overlap" and fields(shot)["direction"]["value"] == "put" and fields(shot)["pair"]["value"] == "CADJPY_otc"
    text, extra = msg("С первого раза\nС первого раза\nCAD/JPY OTC покупка")
    assert uf.build_card(sig(text, extra))["kind"] == "shot"
    assert uf.build_card(sig("Стоп, меняем валютную пару"))["kind"] == "stop"
    end = uf.build_card(sig(SESSION_1221[-1][1]))
    assert end["kind"] == "end" and "Итог трейдера: 5 из 5" in end["lines"]
    assert uf.build_card(sig("С первого раза"))["kind"] == "report"
    ns = uf.build_card(sig("Кто заработал ставим 👍🏻"))
    assert ns["kind"] == "not_signal" and [o["value"] for o in fields(ns)["kind"]["options"]] == ["stop", "report"]
    no_win = uf.build_card(sig("В 09:37 открыли покупку, здесь обманет по-любому, если сделка не зайдёт, в 09:38 перекрытие покупка"))
    assert fields(no_win)["win"]["value"] == "none" and "win" in no_win["uncertain"] and fields(no_win)["win"]["learnable"]


def test_tg_card_text_and_buttons(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000,https://app.example.org")
    s = sig("В 09:33 открыли перекрытие продажи, если кто-то зайдёт, продадим ещё раз 09:34, если сделка не зайдёт, фиксируем убыток останавливаем торговля",
            id="0fc584b5-1111-2222-3333-444455556666")
    c = uf.build_card(s)
    text = uf.tg_text(c, uf.app_link(s["id"]))
    assert text.startswith("🧠 Что я понял") and "Зайдёт → 09:34 продажа (ещё раз)" not in text and "Зайдёт → 09:34 продажа" in text
    assert "https://app.example.org/history?mark=0fc584b5-1111-2222-3333-444455556666" in text and "❓ Не уверен" in text
    kb = uf.tg_keyboard(c)["inline_keyboard"]
    assert [b["text"] for b in kb[0]] == ["✅ Верно", "❌ Неверно"] and len(kb) >= 2
    assert all(len(b["callback_data"].encode()) <= 64 for row in kb for b in row)


# ── 2–4. marks, rules, majority, grouping ─────────────────────────────────────────────────────────────────────────

async def _insert(d, *docs):
    for x in docs:
        await d.signals.insert_one(dict(x))


def test_mark_is_stored_and_rule_from_first_mark(sim):
    s1 = sig("Если сделка зайдёт, в 9 31 продадим, не зайдёт — 9 31 перекрытие покупка", id="a1", session_id="L1")

    async def go():
        await _insert(sim.db, s1)
        r = await uf.mark(uf.MarkIn(signal_id="a1", verdict="wrong", fields={"loss": "ov:call", "win": "dir:put"}), U)
        fb = await sim.db.understanding_feedback.find_one({"signal_id": "a1"}, {"_id": 0})
        rules = await sim.db.learned_rules.find({}, {"_id": 0}).to_list(10)
        doc = await sim.db.signals.find_one({"id": "a1"}, {"_id": 0})
        return r, fb, rules, doc
    r, fb, rules, doc = run(go())
    assert fb["verdict"] == "wrong" and fb["by"] == "owner@example.com" and fb["session_id"] == "L1" and fb["channel_key"] == str(CH_ID)
    assert fb["fields"]["loss"]["value"] == "ov:call" and fb["fields"]["loss"]["current"] == "gap" and not fb["fields"]["loss"]["ok"]
    assert fb["fields"]["win"]["ok"] and fb["norm"].startswith("если сделка зайдет")
    assert doc["understanding_mark"]["verdict"] == "wrong"
    loss = next(x for x in rules if x["field"] == "loss")
    # no confirmation threshold: one mark is already an active rule
    assert loss["value"] == "ov:call" and loss["votes_for"] == 1 and loss["votes_against"] == 0 and loss["applies"] and loss["changes"]
    sp, fired = lr.apply("Если сделка зайдёт, в 9 45 продадим, не зайдёт — 9 45 перекрытие покупка",
                         {"plan_win": {"time": "09:45", "direction": "put"}, "type": "plan"}, rules, lr.DEFAULT_SIMILARITY)
    assert sp["plan_loss"] == {"time": "09:45", "direction": "call", "overlap": True} and fired[0]["id"] == loss["id"]
    assert "голоса 1 за / 0 против" in lr.audit_note(fired)


def _votes(field, items):
    return [{"field": field, "sig": lr.signature(field, t), "value": v, "base": b, "at": at, "fb_id": f"f{i}", "label": v}
            for i, (t, v, b, at) in enumerate(items)]


def test_majority_three_against_one():
    g = lr.group_votes(_votes("win", [
        ("Если сделка зайдёт, в 9 31 продадим, если сделка не зайдёт, в 9 31 перекрытие покупка", "stop", "dir:put", "2026-12-21T06:30:00"),
        ("Если сделка заходит, в 16:07 продадим, если сделка не заходит, в 16:07 перекрытие покупка", "stop", "dir:put", "2026-12-21T13:06:00"),
        ("если сделка зайдет в 10:01 продаём", "dir:put", "dir:put", "2026-12-21T14:00:00"),
        ("Если телка зайдёт, в 11:11 продадим", "stop", "dir:put", "2026-12-21T09:00:00"),
    ]), lr.DEFAULT_SIMILARITY)
    assert len(g) == 1
    d = lr.decide(g[0])
    assert d == {**d, "value": "stop", "votes_for": 3, "votes_against": 1, "disputed": False, "base": "dir:put", "changes": True}


def test_tie_goes_to_the_freshest_mark_and_is_disputed():
    items = [("Если сделка зайдёт, в 9 31 продадим", "dir:call", "dir:put", "2026-12-21T06:30:00"),
             ("Если сделка зайдёт, в 15:02 продадим", "dir:put", "dir:put", "2026-12-21T12:02:00")]
    d = lr.decide(lr.group_votes(_votes("win", items), 0.5)[0])
    assert d["value"] == "dir:put" and d["disputed"] and d["votes_for"] == 1 and d["votes_against"] == 1
    items[1] = (items[1][0], items[1][1], items[1][2], "2026-12-21T05:00:00")  # now the «вверх» mark is the fresher one
    d = lr.decide(lr.group_votes(_votes("win", items), 0.5)[0])
    assert d["value"] == "dir:call" and d["disputed"]


def test_same_meaning_groups_synonyms_and_times_but_not_different_meanings():
    thr = lr.DEFAULT_SIMILARITY
    a = lr.signature("win", "Если сделка зайдёт, в 9 31 продадим, если сделка не зайдёт, в 9 31 перекрытие покупка")
    b = lr.signature("win", "Если сделка заходит, в 16:07 продадим, если сделка не заходит, в 16:07 перекрытие покупка")
    c = lr.signature("win", "если кто-то зайдет, то в 10:15 будем продавать")
    assert lr.same_meaning(a, b, thr) and lr.same_meaning(a, c, thr)
    l1 = lr.signature("loss", "если сделка не зайдёт, в 9 31 перекрытие покупка")
    l2 = lr.signature("loss", "Если сделка зайдёт, в 16:00 продадим, не зайдёт — 16:00 перекрытием покупка")
    assert lr.same_meaning(l1, l2, thr)
    # «зайдёт → продадим» vs «не зайдёт → перекрытие покупка», «продадим» vs «купим», «ещё раз» changes the meaning
    assert not lr.same_meaning(a, l1, thr)
    assert not lr.same_meaning(a, lr.signature("win", "Если сделка зайдёт, в 9 31 купим"), thr)
    assert not lr.same_meaning(a, lr.signature("win", "Если сделка зайдёт, в 9 31 продадим ещё раз"), thr)
    g = lr.group_votes(_votes("win", [("Если сделка зайдёт, в 9 31 продадим", "stop", "dir:put", "1"),
                                      ("Если сделка зайдёт, в 9 31 купим", "dir:call", "dir:call", "2")]) +
                       _votes("loss", [("если сделка не зайдёт, в 9 31 перекрытие покупка", "ov:put", "ov:call", "3")]), thr)
    assert len(g) == 3


def test_disable_delete_reset_and_kill_switch(sim):
    text = "В 09:37 открыли покупку, здесь обманет по-любому, если сделка не зайдёт, в 09:38 перекрытие покупка"
    sp0 = {"type": "open", "direction": "call", "overlap": False, "time": "09:37", "expiry": None,
           "plan_loss": {"time": "09:38", "direction": "call", "overlap": True}}

    async def go():
        await _insert(sim.db, sig(text, id="b1"), sig("Если сделка зайдёт, в 9 31 продадим", id="b2"))
        await uf.mark(uf.MarkIn(signal_id="b1", fields={"win": "stop"}), U)
        await uf.mark(uf.MarkIn(signal_id="b2", fields={"win": "dir:call"}), U)
        out = {}
        rules, thr = await lr.active(UID, CH_ID)
        out["on"] = lr.apply(text, copy.deepcopy(sp0), rules, thr)
        rid = next(r["id"] for r in rules if r["field"] == "win" and r["value"] == "stop")
        await uf.rule_toggle(rid, uf.RuleIn(enabled=False), U)
        rules, thr = await lr.active(UID, CH_ID)
        out["disabled"] = lr.apply(text, copy.deepcopy(sp0), rules, thr)
        # disabling survives a rebuild by a new mark
        await uf.mark(uf.MarkIn(signal_id="b2", fields={"win": "dir:call"}), U)
        out["still_disabled"] = (await sim.db.learned_rules.find_one({"id": rid}))["enabled"]
        await uf.rule_delete(rid, U)
        await lr.rebuild(UID, CH_ID)
        out["after_delete"] = [r["id"] for r in await sim.db.learned_rules.find({}).to_list(10)]
        await uf.put_uf_settings(uf.UfSettingsIn(learned_rules_on=False), U)
        out["kill"] = (await uf.get_uf_settings(U), (await sim.db.settings.find_one({"_id": UID}))["learned_rules_on"], await lr.active(UID, CH_ID))
        await uf.put_uf_settings(uf.UfSettingsIn(understanding_tg_on=True), U)  # another field must not reset the false one
        out["kill2"] = (await uf.get_uf_settings(U))["learned_rules_on"]
        await uf.put_uf_settings(uf.UfSettingsIn(learned_rules_on=True), U)
        await uf.reset(uf.ResetIn(channel_id=str(CH_ID)), U)
        out["reset"] = (await sim.db.learned_rules.count_documents({}), await lr.active(UID, CH_ID))
        return out, rid
    out, rid = run(go())
    sp, fired = out["on"]
    assert sp["plan_win"] == {"stop": True} and fired[0]["id"] == rid
    assert out["disabled"][1] == [] and "plan_win" not in out["disabled"][0]
    assert out["still_disabled"] is False
    assert rid not in out["after_delete"] and out["after_delete"]  # the other rule (b2) stays
    st, stored, active = out["kill"]
    assert st["learned_rules_on"] is False and stored is False and active[0] == [] and out["kill2"] is False
    assert out["reset"][0] == 0 and out["reset"][1][0] == []


# ── 5. engine: rule applied before acting, written in the note; trading never waits for marks ────────────────────

def _prime_rule(sim, text, field, value):
    async def go():
        await sim.db.signals.insert_one(dict(sig(text, id="prior-" + field, received_at="2026-12-20T12:00:00+00:00")))
        await uf.save_mark(UID, await sim.db.signals.find_one({"id": "prior-" + field}, {"_id": 0}), "wrong", {field: value}, "app", "test")
    run(go())


@pytest.fixture
def replay(sim, monkeypatch):
    _SIM[:] = [sim]

    def go(before=None):
        if before:
            before()
        sent = []
        ids, docs, trades, logs, jr, deal = replay_1221(sim, monkeypatch, sent)
        pocket = sorted([x for x in trades if x["kind"] == "pocket" and x.get("po_trade_id")], key=lambda x: x["opened_at"])
        return types.SimpleNamespace(ids=ids, docs=docs, trades=trades, pocket=pocket, logs=logs, sent=sent,
                                     by_text={m[1]: docs[i] for m, i in zip(SESSION_1221, ids)})
    return go


BASE = [("CADCHF_otc", "09:32", "call"), ("CADCHF_otc", "09:33", "put"), ("CADCHF_otc", "09:34", "put"), ("CADJPY_otc", "09:35", "call"),
        ("CADJPY_otc", "09:36", "put"), ("CADJPY_otc", "09:37", "call"), ("CADJPY_otc", "09:38", "call"), ("CADJPY_otc", "09:39", "put"),
        ("CADJPY_otc", "09:40", "call")]


def test_cards_published_for_every_message_and_trading_never_waits(replay, monkeypatch):
    hang = []

    async def never(uid, s, card):
        hang.append(card["kind"])
        await asyncio.get_running_loop().create_future()  # nobody ever marks / Telegram never answers
    monkeypatch.setattr(uf, "publish", never)
    r = replay()
    assert [(x["asset"], minute_of(x), x["direction"]) for x in r.pocket] == BASE
    own = [d for d in r.docs.values() if not d["text"].startswith("[план")]
    assert len(own) == len(SESSION_1221) and all(d.get("understanding") for d in own), [d["text"][:30] for d in own if not d.get("understanding")]
    kinds = [r.by_text[m[1]]["understanding"]["kind"] for m in SESSION_1221]
    assert kinds[:4] == ["start", "pair", "first_entry", "plan"] and kinds[-1] == "end" and "overlap" in kinds and "shot" in kinds
    assert not any(d.get("understanding_mark") for d in own)


def test_learned_rule_overrides_parser_and_is_audited(replay):
    # the user marked earlier: «если сделка зайдёт, в … продадим» here means «вверх». Since 01.01 the safety guard keeps the direction
    # the trader wrote in the message («продадим» = вниз): the rule is not applied and the row says so (🛡 audit)
    r = replay(lambda: _prime_rule(_SIM[0], "Если сделка зайдёт, в 15:31 продадим, если сделка не зайдёт, в 15:31 перекрытие покупка", "win", "dir:call"))
    msg = r.by_text[SESSION_1221[2][1]]
    assert msg["understanding_sp"]["plan_win"] == {"time": "09:31", "direction": "put"}
    assert msg["understanding_base"]["plan_win"] == {"time": "09:31", "direction": "put"}
    blocked = msg["learned_blocked"][0]
    assert blocked["id"].startswith("LR-") and blocked["explicit"] == "put" and f"🛡 правило {blocked['id']} не применено" in msg["note"]
    assert not msg.get("learned_rules")
    plan = next(d for d in r.docs.values() if d["text"].startswith("[план 09:32"))
    assert "зайдёт → вниз" in plan["text"]


def test_kill_switch_off_means_no_rule_in_parser(replay, monkeypatch):
    import test_goodtrade_session_1221 as t1221
    seed0 = t1221.seed

    async def seed_off(sim, **kw):
        await seed0(sim, **kw)
        await sim.db.settings.update_one({"_id": UID}, {"$set": {"learned_rules_on": False}})
    monkeypatch.setattr(t1221, "seed", seed_off)
    r = replay(lambda: _prime_rule(_SIM[0], "Если сделка зайдёт, в 15:31 продадим, если сделка не зайдёт, в 15:31 перекрытие покупка", "win", "dir:call"))
    m = r.by_text[SESSION_1221[2][1]]
    assert not m.get("learned_rules") and m["understanding_sp"]["plan_win"]["direction"] == "put" and "LR-" not in (m.get("note") or "")
    assert [(x["asset"], minute_of(x), x["direction"]) for x in r.pocket] == BASE


# ── 6. retrospective marking of old signals, bulk «всё верно», no change to trades ──────────────────────────────

def test_retro_marking_old_session_does_not_change_trades(replay):
    r = replay()
    d = _SIM[0].db

    async def go():
        # make them «old» signals: no stored understanding (built before this feature)
        await d.signals.update_many({}, {"$unset": {"understanding_sp": "", "understanding_base": "", "understanding": ""}})
        before_t = await d.trades.find({}, {"_id": 0}).sort("id", 1).to_list(500)
        before_s = {x["id"]: (x["status"], x.get("parsed"), x.get("note")) for x in await d.signals.find({}, {"_id": 0}).to_list(500)}
        h = await uf.history(channel_id=str(CH_ID), unmarked=True, limit=50, u=U)
        sess = (await uf.sessions(channel_id=str(CH_ID), days=120, u=U))["sessions"]
        bulk = await uf.bulk_ok(uf.BulkIn(channel_id=str(CH_ID), start=sess[0]["start"], end=sess[0]["end"]), U)
        wrong_id = r.by_text[SESSION_1221[13][1]]["id"]
        await uf.mark(uf.MarkIn(signal_id=wrong_id, fields={"win": "stop"}), U)
        h2 = await uf.history(channel_id=str(CH_ID), unmarked=True, limit=50, u=U)
        h3 = await uf.history(channel_id=str(CH_ID), limit=5, offset=5, u=U)
        after_t = await d.trades.find({}, {"_id": 0}).sort("id", 1).to_list(500)
        after_s = {x["id"]: (x["status"], x.get("parsed"), x.get("note")) for x in await d.signals.find({}, {"_id": 0}).to_list(500)}
        fbs = await d.understanding_feedback.find({}, {"_id": 0}).to_list(100)
        rules = await d.learned_rules.find({}, {"_id": 0}).to_list(100)
        return h, sess, bulk, h2, h3, before_t, after_t, before_s, after_s, fbs, rules
    h, sess, bulk, h2, h3, before_t, after_t, before_s, after_s, fbs, rules = run(go())
    assert h["total"] == len(SESSION_1221) == h["total_all"] and h["marked"] == 0
    assert all(it["card"]["retro"] for it in h["items"]) and not any(it["signal"]["text"].startswith("[план") for it in h["items"])
    kinds = {it["signal"]["text"]: it["card"]["kind"] for it in h["items"]}
    assert kinds[SESSION_1221[2][1]] == "first_entry" and kinds["CAD/CHF OTC"] == "pair"
    assert len(sess) == 1 and sess[0]["count"] == len(SESSION_1221)
    assert bulk["marked"] == len(SESSION_1221) and h2["total"] == 0 and h2["marked"] == len(SESSION_1221)
    assert len(h3["items"]) == 5 and h3["offset"] == 5
    assert len(fbs) == len(SESSION_1221) and sum(f["verdict"] == "wrong" for f in fbs) == 1
    assert all(f["retro"] for f in fbs)
    assert any(x["field"] == "win" and x["value"] == "stop" for x in rules)
    # marking (bulk and single) never changes trades or the stored signal outcome
    assert after_t == before_t
    assert {k: v for k, v in after_s.items()} == before_s


def test_session_report_gets_understanding_lines(replay):
    r = replay()
    d = _SIM[0].db

    async def go():
        ids = [r.by_text[m[1]]["id"] for m in SESSION_1221[1:5]]  # the 09:19 announcement precedes the session journal
        await uf.mark(uf.MarkIn(signal_id=ids[0], verdict="ok"), U)
        await uf.mark(uf.MarkIn(signal_id=ids[1], verdict="ok"), U)
        await uf.mark(uf.MarkIn(signal_id=ids[2], verdict="ok"), U)
        await uf.mark(uf.MarkIn(signal_id=ids[3], fields={"loss": "stop"}), U)
        return await sessrep.plan_report(UID, r.logs[-1]["id"])
    parts = run(go())
    last = parts[-1]
    assert last.startswith("🧾 Итог сессии")
    assert "🧠 Понимание: размечено 4 из" in last and "✅ 3 / ❌ 1, точность понимания 75%" in last
    assert "🧠 Правила обучения в этой сессии не срабатывали" in last
    assert any("🧠 Понимание" in p for p in r.sent)  # the real report sent to Telegram has them too


# ── 7. Telegram: inline buttons via the user's bot, callbacks, fallback to text ─────────────────────────────────

def test_telegram_bot_buttons_callback_and_fallback(sim, monkeypatch):
    import tg_backup
    calls, texts = [], []

    async def fake_call(token, method, params=None, client=None):
        calls.append((method, params))
        if method == "sendMessage" and params["chat_id"] == 999:
            raise RuntimeError("Forbidden: bot can't initiate conversation with a user")
        return {"message_id": 77}

    async def capture(uid, text, translate=True):
        texts.append(text)
    monkeypatch.setitem(uf._orig, "call_tg", fake_call)
    monkeypatch.setattr(tg_backup, "call_tg", uf.wrapped_call_tg)
    monkeypatch.setattr(engine, "send_tg", capture)
    text = "Если сделка зайдёт, в 9 31 продадим, не зайдёт — 9 31 перекрытие покупка"

    async def go():
        await sim.db.settings.replace_one({"_id": UID}, {"_id": UID, "tg_bot_token": "1:x", "tg_owner_id": 555,
                                                         "tg_channels": [{"id": CH_ID, "title": "GOODTRADE СИГНАЛЫ", "candle_sync": True}]}, upsert=True)
        s = sig(text, id="c1")
        await sim.db.signals.insert_one(dict(s))
        await uf.publish(UID, s, uf.build_card(s))
        await uf.on_callback(UID, {"id": "q1", "data": "uf|c1|loss=ov:call", "from": {"id": 555}, "message": {"message_id": 77, "chat": {"id": 555}}}, "1:x")
        await uf.on_callback(UID, {"id": "q2", "data": "uf|c1|ok", "from": {"id": 123}}, "1:x")
        fb = await sim.db.understanding_feedback.find_one({"signal_id": "c1"}, {"_id": 0})
        await sim.db.settings.update_one({"_id": UID}, {"$set": {"tg_owner_id": 999}})
        await uf.publish(UID, s, uf.build_card(s))
        await uf.wrapped_call_tg("1:x", "getUpdates", {"timeout": 25, "allowed_updates": '["message","channel_post"]'})
        return fb
    fb = run(go())
    send = [p for m, p in calls if m == "sendMessage"]
    assert json.loads(send[0]["reply_markup"])["inline_keyboard"][0][0]["callback_data"] == "uf|c1|ok"
    assert fb["source"] == "telegram" and fb["by"] == "telegram:555" and fb["fields"]["loss"]["value"] == "ov:call"
    answers = [p["text"] for m, p in calls if m == "answerCallbackQuery"]
    assert answers[0].startswith("Записано") and answers[1] == "Отмечать может только владелец"
    assert any(m == "editMessageReplyMarkup" for m, _ in calls)
    # the bot could not write to the user → the same card as text from the user's own account
    assert len(texts) == 1 and texts[0].startswith("🧠 Что я понял")
    gu = [p for m, p in calls if m == "getUpdates"][0]
    assert json.loads(gu["allowed_updates"]) == ["message", "channel_post", "callback_query"]


def test_not_signal_rule_drops_only_self_standing_bets(sim, monkeypatch):
    from test_goodtrade_session_chain import seed

    async def no_parse(text, memory=None):
        return {"is_signal": False}
    monkeypatch.setattr(engine, "parse_signal", no_parse)

    async def go():
        await seed(sim, parse_mode="session")
        await _insert(sim.db, sig("Входим в покупку", id="n1", parsed={"is_signal": True, "asset": "EURUSD", "direction": "call"}), sig("EUR/GBP OTC", id="n2"))
        await uf.mark(uf.MarkIn(signal_id="n1", fields={"kind": "not_signal"}), U)
        await uf.mark(uf.MarkIn(signal_id="n2", fields={"kind": "not_signal"}), U)
        lr.invalidate()
        a = await engine.process_signal(UID, "Входим в покупку!", CH_ID, captured_at=sim.clock.t)
        b = await engine.process_signal(UID, "EUR/GBP OTC", CH_ID, captured_at=sim.clock.t)
        await asyncio.sleep(0)
        sess = await sim.db.channel_sessions.find_one({}, {"_id": 0})
        trades = await sim.db.trades.count_documents({"signal_id": a["id"]})
        return a, b, sess, trades
    a, b, sess, trades = run(go())
    assert a["status"] == "ignored" and "LR-" in a["note"] and "тип" in a["note"] and trades == 0
    # a pair announcement keeps switching the session pair even if it was marked «не сигнал»
    assert sess["asset"] == "EURGBP" and "LR-" not in (b.get("note") or "")


def test_time_field_shows_the_entry_time():
    c = uf.build_card(sig("В 09:38 открыли перекрытие покупка, если сделка не зайдёт, в 09:39 перекрытие продажа"))
    t = fields(c)["time"]
    assert t["value"] == "shift:0" and t["value_label"] == "09:38" and t["options"][0]["label"].startswith("09:37")
    assert "Пара" not in " ".join(c["lines"])  # no pair in the text and no session given → not invented


def test_cards_for_announce_and_first_entry_warning_from_main_18():
    a = uf.build_card(sig("В 16:00 МСК продолжим работу"))
    assert a["kind"] == "start" and "Начало сессии: 16:00 МСК" in a["lines"]
    w = uf.build_card(sig("EUR/GBP OTC, в 16:04 будем покупать"))
    f = fields(w)
    assert w["kind"] == "first_warning" and f["direction"]["value"] == "call" and f["pair"]["value"] == "EURGBP_otc"
    assert f["time"]["value_label"] == "16:04" and any("16:03:59.4" in x for x in w["lines"]), w["lines"]
    assert uf.build_card(sig("Будем заходить на продажу"))["kind"] == "first_warning"
    # a learned direction rule applies to the advance warning too; a «не сигнал» rule never drops a session announcement
    rules = [{"id": "LR-t1", "field": "direction", "keys": lr.signature("direction", "в 17:04 откроем покупку")["keys"],
              "filler": lr.signature("direction", "в 17:04 откроем покупку")["filler"], "value": "put", "votes_for": 2, "votes_against": 1},
             {"id": "LR-t0", "field": "direction", "keys": lr.signature("direction", "в 17:04 будем заходить")["keys"],
              "filler": lr.signature("direction", "в 17:04 будем заходить")["filler"], "value": "put", "votes_for": 2, "votes_against": 1}]
    sp, fired = lr.apply("в 09:10 будем заходить", {"type": "first_plan", "direction": "call", "time": "09:10"}, rules, 0.5)
    assert sp["direction"] == "put" and fired[0]["id"] == "LR-t0"
    # …but never against a direction written in the same message (safety guard, 01.01): blocked with an audit entry
    sp, fired = lr.apply("в 09:10 откроем покупку", {"type": "first_plan", "direction": "call", "time": "09:10"}, rules, 0.5)
    assert sp["direction"] == "call" and not fired and sp["learned_blocked"][0]["id"] == "LR-t1"
    assert "start" in uf.NOT_SIGNAL_KEEPS
