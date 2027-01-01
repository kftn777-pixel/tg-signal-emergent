"""Safety guard at the rule-application layer: a learned rule («Что я понял», e.g. LR-330407) never flips a direction the trader
wrote explicitly in the same message (entry head or a «зайдёт»/«не зайдёт» branch). PR #44 fixed the reply case; this is general."""
import asyncio

from test_goodtrade_session_chain import sim  # noqa: F401  (env + stubs before engine)
import learned_rules as lr  # noqa: E402
import understanding as uf  # noqa: E402


def rule(rid, field, text, value):
    sg = lr.signature(field, text)
    return {"id": rid, "field": field, "keys": sg["keys"], "filler": sg["filler"], "value": value, "votes_for": 2, "votes_against": 0}


OPEN_SELL = "В 16:08 открыли продажу, если сделка зайдёт, в 16:09 ещё раз продадим, если сделка не зайдёт, в 16:09 перекрытие покупка"


def test_explicit_direction_per_clause():
    assert lr.explicit_direction(OPEN_SELL, "direction") == "put"
    assert lr.explicit_direction(OPEN_SELL, "win") == "put"
    assert lr.explicit_direction(OPEN_SELL, "loss") == "call"
    assert lr.explicit_direction("Если сделка зайдёт, в 16:09 будем открывать", "win") is None
    assert lr.explicit_direction("в 16:09 откроем", "direction") is None


def test_rule_cannot_flip_the_written_entry_direction():
    r = rule("LR-330407", "direction", OPEN_SELL, "call")
    sp, fired = lr.apply(OPEN_SELL, {"type": "open", "direction": "put", "time": "16:08",
                                     "plan_win": {"time": "16:09", "direction": "put"}, "plan_loss": {"time": "16:09", "direction": "call", "overlap": True}},
                         [r], 0.5)
    assert sp["direction"] == "put" and not fired
    assert sp["learned_blocked"] == [{"id": "LR-330407", "field": "direction", "from": "put", "to": "call", "explicit": "put"}]
    assert "LR-330407 не применено" in lr.blocked_note(sp["learned_blocked"])


def test_rule_cannot_flip_a_written_branch_but_may_fill_a_missing_one():
    bad = rule("LR-b1", "loss", OPEN_SELL, "ov:put")  # the text says «перекрытие покупка»
    sp, fired = lr.apply(OPEN_SELL, {"type": "open", "direction": "put", "plan_loss": {"time": "16:09", "direction": "call", "overlap": True}}, [bad], 0.5)
    assert sp["plan_loss"]["direction"] == "call" and not fired and sp["learned_blocked"][0]["field"] == "loss"
    opposite = rule("LR-b2", "win", OPEN_SELL, "opposite")  # win branch written «ещё раз продадим» = put; «opposite» would make call
    sp, fired = lr.apply(OPEN_SELL, {"type": "open", "direction": "put", "plan_win": {"time": "16:09", "direction": "put"}}, [opposite], 0.5)
    assert sp["plan_win"]["direction"] == "put" and not fired
    gap_text = "В 16:08 открыли продажу, если сделка зайдёт, в 16:09 будем открывать"
    fill = rule("LR-b3", "win", gap_text, "dir:call")  # nothing explicit in the branch → the learned reading still applies
    sp, fired = lr.apply(gap_text, {"type": "open", "direction": "put"}, [fill], 0.5)
    assert sp["plan_win"]["direction"] == "call" and fired[0]["id"] == "LR-b3" and "learned_blocked" not in sp


def test_blocked_rule_leaves_an_audit_note_on_the_signal(monkeypatch):
    r = rule("LR-330407", "direction", OPEN_SELL, "call")
    notes = {}

    async def set_signal(sig_id, **fields):
        notes[sig_id] = fields

    monkeypatch.setitem(uf._orig, "parse_session", lambda text: {"type": "open", "direction": "put", "time": "16:08"})
    monkeypatch.setitem(uf._orig, "set_signal", set_signal)

    async def go():
        token = uf._CTX.set({"uid": "u", "cid": 1, "rules": [r], "thr": 0.5, "fired": [], "base": None, "used": None})
        try:
            sp = uf.wrapped_parse_session(OPEN_SELL)
            await uf.wrapped_set_signal("s1", status="done", note="вход")
        finally:
            uf._CTX.reset(token)
        return sp
    sp = asyncio.run(go())
    assert sp["direction"] == "put"
    assert "🛡 правило LR-330407 не применено" in notes["s1"]["note"] and notes["s1"]["learned_blocked"][0]["explicit"] == "put"
