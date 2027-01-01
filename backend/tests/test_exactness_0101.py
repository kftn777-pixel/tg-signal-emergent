"""Exactness score after each Goodtrade session (01.01.2027: «бот должен копировать точно»): series/leg match %, entry offset,
missed/extra entries, causes; stored on the session document, in the post-session report and in /api/trader-match.
Plus the calibration helpers (deal feed minus our stream; suggestion only, never applied)."""
import asyncio
from datetime import datetime, timezone

from test_goodtrade_session_chain import MSK, UID, sim  # noqa: F401  (sets env + stubs before engine)
from test_goodtrade_first_entry import run_session  # noqa: E402
from test_goodtrade_mid_session_card import DAY, END, MOVES_0101, SESSION_0101  # noqa: E402
import calibration  # noqa: E402
import exactness  # noqa: E402
import sessrep  # noqa: E402


def utc(hms: str, day="2027-01-01") -> str:
    return datetime.strptime(f"{day} {hms}", "%Y-%m-%d %H:%M:%S.%f" if "." in hms else "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).isoformat()


def te(minute, direction, overlap=0):
    return {"asset": "BHDCNY", "otc": True, "direction": direction, "minute": minute, "day": "20270101", "overlap": overlap, "source": "текст"}


SIGS = [
    {"id": "s1", "received_at": utc("13:00:20"), "text": "В 16:00 открыли покупку", "trader_entry": te("16:00", "call")},
    {"id": "s2", "received_at": utc("13:01:15"), "text": "С первого раза"},
    {"id": "s3", "received_at": utc("13:01:20"), "text": "В 16:01 открыли продажу", "trader_entry": te("16:01", "put")},
    {"id": "s4", "received_at": utc("13:02:20"), "text": "В 16:02 открыли перекрытие продажа", "trader_entry": te("16:02", "put", 1)},
    {"id": "p2", "received_at": utc("13:01:50"), "text": "[план 16:02 · на закрытии свечи] зайдёт → вниз, не зайдёт → перекрытие вниз",
     "status": "skipped", "note": "Нет цены в момент решения (за 0.9 с до закрытия свечи) — вход пропущен", "parsed": {"direction": "put"}},
    {"id": "s5", "received_at": utc("13:03:10"), "text": "Первое перекрытие", "image_count": 1, "image_caption": "Первое перекрытие"},
    {"id": "s6", "received_at": utc("13:03:20"), "text": "В 16:03 открыли покупку", "trader_entry": te("16:03", "call")},
    {"id": "p3", "received_at": utc("13:02:50"), "text": "[план 16:03 · на закрытии свечи] зайдёт → вниз, не зайдёт → вверх", "parsed": {"direction": "put"}},
    {"id": "s7", "received_at": utc("13:04:10"), "text": "С первого раза"},
]


def vt(sig, opened, direction, result, **kw):
    return {"id": "t-" + sig, "kind": "virtual", "strategy": "fixed", "signal_id": sig, "opened_at": utc(opened), "direction": direction,
            "status": "closed", "result": result, **kw}


TRADES = [vt("s1", "12:59:59.400", "call", "win"), vt("s3", "13:00:59.400", "put", "loss"), vt("p3", "13:02:59.400", "put", "loss"),
          vt("x5", "13:04:59.400", "call", "win")]


def test_score_counts_legs_series_offsets_causes():
    x = exactness.compute(SIGS, TRADES, MSK)
    assert (x["legs"], x["legs_known"], x["legs_matched"], x["leg_pct"]) == (4, 4, 2, 50.0), x["rows"]
    assert (x["won_series"], x["won_series_matched"], x["series_pct"]) == (3, 1, 33.3)
    assert x["entry_offset_s"] == -0.6 and x["entries_measured"] == 3
    assert x["missed"] == 1 and x["missed_why"] == {"нет котировки PO": 1}
    assert x["extra"] == 1 and x["extra_minutes"] == ["16:05"]
    assert {k: v["n"] for k, v in x["causes"].items()} == {"3": 1, "1": 1} and x["top_cause"] in ("3", "1")
    assert x["alert"] is True and x["account"] == "виртуально"
    lines = exactness.report_lines(x)
    assert lines[0].startswith("🎯 Точность копирования (виртуально): серии 33.3% (1/3), входы 50% (2/4), сдвиг входа -0.60 с, пропущено 1, лишних 1")
    assert lines[1].startswith("⚠️ Совпадение ниже 95%") and "пропуск входа ×1" in lines[1] and "нет котировки PO ×1" in lines[1]
    assert len(lines) <= 3


def test_perfect_session_has_no_alert():
    trades = [vt("s1", "12:59:59.400", "call", "win"), vt("s3", "13:00:59.400", "put", "loss"), vt("s4", "13:01:59.400", "put", "win"),
              vt("s6", "13:02:59.400", "call", "win")]
    x = exactness.compute(SIGS, trades, MSK)
    assert x["leg_pct"] == 100.0 and x["series_pct"] == 100.0 and not x["alert"] and x["top_cause"] is None
    assert len(exactness.report_lines(x)) == 1


def test_bet_against_the_signal_is_its_own_cause():
    sigs = SIGS + [{"id": "s1b", "received_at": utc("13:00:21"), "text": "x", "parsed": {"direction": "call"}}]
    trades = [{**vt("s1b", "12:59:59.400", "put", "loss"), "kind": "pocket", "po_trade_id": "42", "account": "real"}]
    x = exactness.compute(sigs, trades, MSK)
    assert x["account"] == "PO" and x["rows"][0]["cls"] == "6" and "6" in x["causes"]


def test_draw_is_cause_7():
    trades = [vt("s1", "12:59:59.400", "call", "draw")]
    x = exactness.compute(SIGS, trades, MSK)
    assert x["rows"][0]["cls"] == "7"


def pocket(i, po, stream, ack=0.13, sbc=0.6):
    return {"kind": "pocket", "asset": "EURGBP_otc", "opened_at": f"2026-12-21T13:{i:02d}:59+00:00", "po_open_price": po,
            "stream_open_price": stream, "ack_s": ack, "sent_at": "x", "s_before_close": sbc}


def test_calibration_stable_offset_is_suggested_not_applied():
    rows = [pocket(i, round(0.8864 + i * 1e-4 + 0.0045 + (1e-5 if i % 2 else -1e-5), 6), round(0.8864 + i * 1e-4, 6)) for i in range(8)]
    s = calibration.suggest(rows)
    p = s["deal_minus_stream"]["EURGBP_otc"]
    assert abs(p["median"] - 0.0045) < 2e-5 and p["stable"] is True and p["n"] == 8
    assert s["entry_s"] == -0.6 and s["ack_s"] == 0.13 and s["applied"] is False


def test_calibration_noisy_offset_is_not_stable():
    offs = [0.0057, -0.0020, 0.0040, 0.0090, -0.0010, 0.0046, 0.0001, -0.0030, 0.0075]
    rows = [pocket(i, 1.0 + o, 1.0) for i, o in enumerate(offs)]
    assert calibration.suggest(rows)["deal_minus_stream"]["EURGBP_otc"]["stable"] is False
    assert calibration.rolling_median([1, 2, 3, 100], n=3) == 3 and calibration.rolling_median([]) is None
    assert calibration.entry_seconds({"opened_at": "2027-01-01T12:59:59.400000+00:00"}) == -0.6


def test_0101_replay_report_carries_the_exactness_lines_and_stores_them(sim, monkeypatch):
    monkeypatch.setattr(exactness, "db", sim.db)
    r = run_session(sim, monkeypatch, SESSION_0101, MOVES_0101, DAY, "16:14")
    log_id = r.by(END)["session_id"]
    text = "\n".join(asyncio.run(sessrep.plan_report(UID, log_id)))
    assert "🎯 Точность копирования" in text, text[-1500:]
    doc = asyncio.run(sim.db.session_log.find_one({"id": log_id}, {"_id": 0, "exactness": 1}))
    x = doc["exactness"]
    assert x["legs"] >= 10 and x["leg_pct"] is not None and x["entry_offset_s"] is not None and -1.5 < x["entry_offset_s"] < 0.5, x
