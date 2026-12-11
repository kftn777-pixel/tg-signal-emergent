# Iteration 37: extra Pocket Option accounts per channel (CRUD, ssid hiding, routing) + own-signal history check logic
import asyncio
import os
import sys
import pytest
import requests

sys.path.insert(0, "/app/backend")
from dotenv import load_dotenv  # noqa: E402
load_dotenv("/app/frontend/.env")
load_dotenv("/app/backend/.env")
BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
API = f"{BASE_URL}/api"
ADMIN = ("kftn777@gmail.com", "Stk5zSjnoljyOG")

import poaccounts  # noqa: E402
import ownsig  # noqa: E402


@pytest.fixture(scope="module")
def s():
    x = requests.Session()
    r = x.post(f"{API}/auth/login", json={"email": ADMIN[0], "password": ADMIN[1]})
    if r.status_code != 200:
        pytest.skip("admin login failed")
    return x


@pytest.fixture(scope="module")
def chans(s):
    r = s.get(f"{API}/status")
    assert r.status_code == 200
    ch = r.json()["trade_channels"]
    if len(ch) < 2:
        pytest.skip("need >=2 channels")
    return [c["id"] for c in ch]


@pytest.fixture(scope="module")
def created(s):
    ids = []
    yield ids
    for i in ids:
        s.delete(f"{API}/po-accounts/{i}")


# --- poaccounts unit ---
def test_route_and_apply():
    st = {"po_accounts": [{"id": "a", "ssid": "", "channels": ["1"]}, {"id": "b", "ssid": "x", "channels": ["1", "-100"]}],
          "fixed_amount": 5, "percent": 2, "max_daily_loss": 50, "max_trades_per_day": 20}
    assert poaccounts.route(st, 1)["id"] == "b"
    assert poaccounts.route(st, -100)["id"] == "b"
    assert poaccounts.route(st, 2) is None
    assert poaccounts.route({"po_accounts": [{"id": "a", "ssid": "", "channels": ["7"]}]}, 7) is None
    out = poaccounts.apply(st, {"fixed_amount": 10, "percent": None, "max_daily_loss": 0, "max_trades_per_day": None})
    assert out["fixed_amount"] == 10 and out["percent"] == 2 and out["max_daily_loss"] == 0 and out["max_trades_per_day"] == 20


# --- po-accounts API ---
def test_crud_no_ssid_leak(s, chans, created):
    r = s.post(f"{API}/po-accounts", json={"name": "TEST_acc1", "account": "demo", "ssid": None, "channels": [chans[0]], "fixed_amount": 3})
    assert r.status_code == 200, r.text
    a = r.json(); created.append(a["id"])
    assert "ssid" not in a and a["has_ssid"] is False and a["channels"] == [chans[0]] and a["fixed_amount"] == 3
    r = s.post(f"{API}/po-accounts", json={"name": "TEST_acc2", "account": "demo", "ssid": "TEST_SSID", "channels": [chans[0], chans[1]]})
    assert r.status_code == 200
    b = r.json(); created.append(b["id"])
    assert "ssid" not in b and b["has_ssid"] is True
    lst = {x["id"]: x for x in s.get(f"{API}/po-accounts").json()}
    assert all("ssid" not in x for x in lst.values())
    assert lst[a["id"]]["channels"] == []  # channel moved to acc2
    assert set(lst[b["id"]]["channels"]) == {chans[0], chans[1]}
    st = s.get(f"{API}/settings").json()
    assert all("ssid" not in x for x in st.get("po_accounts", []))
    # update acc1 takes chans[1] back
    r = s.put(f"{API}/po-accounts/{a['id']}", json={"name": "TEST_acc1b", "account": "demo", "channels": [chans[1]], "percent": 5})
    assert r.status_code == 200 and r.json()["name"] == "TEST_acc1b" and r.json()["percent"] == 5 and r.json()["fixed_amount"] is None
    lst = {x["id"]: x for x in s.get(f"{API}/po-accounts").json()}
    assert lst[b["id"]]["channels"] == [chans[0]] and lst[a["id"]]["channels"] == [chans[1]]
    # PUT without ssid keeps has_ssid
    r = s.put(f"{API}/po-accounts/{b['id']}", json={"name": "TEST_acc2", "account": "demo", "channels": [chans[0]]})
    assert r.json()["has_ssid"] is True


def test_connect_and_validation(s, created):
    aid = created[0]  # no ssid
    r = s.post(f"{API}/po-accounts/{aid}/connect")
    assert r.status_code == 400 and "SSID" in r.json()["detail"]
    assert s.put(f"{API}/po-accounts/nonexist", json={"name": "x", "account": "demo", "channels": []}).status_code == 404
    assert s.post(f"{API}/po-accounts", json={"name": "", "account": "demo"}).status_code == 422
    assert s.post(f"{API}/po-accounts", json={"name": "TEST_x", "account": "live"}).status_code == 422
    assert s.post(f"{API}/po-accounts", json={"name": "TEST_x", "fixed_amount": 0}).status_code == 422
    assert s.post(f"{API}/po-accounts", json={"name": "TEST_x", "percent": 150}).status_code == 422
    r = s.post(f"{API}/po-accounts/{created[1]}/connect")  # fake ssid -> 400 error
    assert r.status_code == 400, r.text


def test_delete(s, created):
    aid = created.pop(0)
    assert s.delete(f"{API}/po-accounts/{aid}").status_code == 200
    assert aid not in [x["id"] for x in s.get(f"{API}/po-accounts").json()]


def test_unauth():
    assert requests.get(f"{API}/po-accounts").status_code == 401


# --- own history ---
def test_history_untrained_400(s):
    r = s.post(f"{API}/own/signals", json={"name": "TEST_iter37 hist", "description": ""})
    sid = r.json()["id"]
    try:
        r = s.post(f"{API}/own/signals/{sid}/history")
        assert r.status_code == 400 and "обучите" in r.json()["detail"]
    finally:
        s.delete(f"{API}/own/signals/{sid}")


def test_second_wave_history_view(s):
    sigs = s.get(f"{API}/own/signals").json()
    d = next((x for x in sigs if x["name"] == "Вторая волна"), None)
    if not d:
        pytest.skip("no Вторая волна")
    h = d.get("history") or {}
    print({k: v for k, v in h.items() if k != "combos"})
    assert h.get("combos") and h.get("pairs") and h.get("n") is not None
    assert d["stage_tfs"] == (d.get("timeframes") or [5, 10, 15, 30, 60, 300, 900])
    assert any(o.get("hist") for o in d["combos"].values())
    for o in d["combos"].values():
        hh = o.get("hist") or {}
        if o["n"] < 8 and hh.get("n", 0) >= 5 and hh["wr"] < 48:
            assert o["status"] == "loser_hist"


class _Cur:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, n):
        return self.rows


class _Coll:
    def __init__(self, rows):
        self.rows = rows

    def find(self, *a, **k):
        return _Cur(self.rows)


class _DB:
    def __init__(self, sigs, trades):
        self.signals, self.trades = _Coll(sigs), _Coll(trades)


def test_combo_stats_logic(monkeypatch):
    sigs = [{"id": f"s{i}", "own_combo": "EURUSD_otc|60"} for i in range(10)]
    trades = [{"signal_id": f"s{i}", "result": "win" if i < 7 else "loss", "profit": 1} for i in range(10)]
    monkeypatch.setattr(ownsig, "db", _DB(sigs, trades))
    hist = {"combos": {"EURUSD_otc|60": {"n": 20, "wr": 30.0}, "GBPUSD_otc|60": {"n": 10, "wr": 40.0},
                       "AUDUSD_otc|60": {"n": 4, "wr": 10.0}, "USDJPY_otc|60": {"n": 12, "wr": 60.0}}}
    st = asyncio.get_event_loop().run_until_complete(ownsig.combo_stats("u", "x", hist)) if False else asyncio.run(ownsig.combo_stats("u", "x", hist))
    assert st["EURUSD_otc|60"]["status"] == "winner"  # live n>=8 overrides history
    assert st["GBPUSD_otc|60"]["status"] == "loser_hist"
    assert st["AUDUSD_otc|60"]["status"] == "explore"  # history n<HIST_MIN(5)
    assert st["USDJPY_otc|60"]["status"] == "explore"
    assert st["GBPUSD_otc|60"]["hist"] == {"n": 10, "wr": 40.0}


def test_stage_tfs():
    d = {"base_tf": 60, "timeframes": [60, 300, 900]}
    assert ownsig.stage_tfs(d, {}) == [60]
    assert ownsig.stage_tfs({**d, "history": {"combos": {"a|60": {}}}}, {}) == [60, 300, 900]
