# Iteration 36: own signals (images -> AI rules -> scan), candle_rules DSL unit tests, special project delete
import os
import sys
import pytest
import requests

sys.path.insert(0, "/app/backend")
from dotenv import load_dotenv  # noqa: E402
load_dotenv("/app/frontend/.env")
BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
API = f"{BASE_URL}/api"
ADMIN = ("kftn777@gmail.com", "Stk5zSjnoljyOG")
PNGS = ["/tmp/own0.png", "/tmp/own1.png", "/tmp/own2.png"]

import candle_rules as cr  # noqa: E402


@pytest.fixture(scope="module")
def s():
    x = requests.Session()
    r = x.post(f"{API}/auth/login", json={"email": ADMIN[0], "password": ADMIN[1]})
    if r.status_code != 200:
        pytest.skip("admin login failed")
    return x


@pytest.fixture(scope="module")
def sig(s):
    r = s.post(f"{API}/own/signals", json={"name": "TEST_iter36 молот", "description": ""})
    assert r.status_code == 200, r.text
    d = r.json()
    yield d
    s.put(f"{API}/own/signals/{d['id']}", json={"active": False})
    s.delete(f"{API}/own/signals/{d['id']}")


# --- candle_rules DSL unit ---
def _c(o, h, l, c):
    return {"open": o, "high": h, "low": l, "close": c}


def test_rules_colors_and_match():
    base = [_c(1, 1.1, 0.9, 1.05) for _ in range(30)]
    tail = [_c(1.0, 1.01, 0.9, 0.91), _c(0.91, 0.92, 0.8, 0.81), _c(0.81, 0.82, 0.7, 0.71), _c(0.71, 0.75, 0.6, 0.74)]
    c = base + tail
    assert cr.cond_ok(c, {"t": "colors", "seq": ["red", "red", "red", "green"]})
    assert not cr.cond_ok(c, {"t": "colors", "seq": ["green", "red", "red", "green"]})
    assert cr.cond_ok(c, {"t": "wick", "i": -1, "side": "lower", "op": ">", "v": 0.5})
    assert cr.match(c, {"conditions": [{"t": "colors", "seq": ["red", "red", "any"]}]})
    assert not cr.match(c[:20], {"conditions": [{"t": "colors", "seq": ["any"]}]})  # <30 candles
    assert not cr.match(c, {"conditions": []})
    assert "🟥" in cr.describe({"t": "colors", "seq": ["red"]})


def test_rules_rsi_trend():
    up = [_c(i, i + 1.5, i - 0.5, i + 1) for i in range(40)]
    assert cr.cond_ok(up, {"t": "rsi", "period": 14, "op": ">", "v": 70})
    assert cr.cond_ok(up, {"t": "trend", "lookback": 10, "dir": "up", "min_pct": 1})
    assert cr.cond_ok(up, {"t": "price_vs_ema", "period": 20, "side": "above"})
    assert not cr.cond_ok(up, {"t": "unknown"})


# --- own signals API ---
def test_list_contains_created(s, sig):
    r = s.get(f"{API}/own/signals")
    assert r.status_code == 200
    d = next(x for x in r.json() if x["id"] == sig["id"])
    assert d["name"] == "TEST_iter36 молот" and d["images"] == [] and d["rules"] is None
    assert d["stage_tfs"] == [60] and d["expand_n"] == 20 and d["combos"] == {}
    assert d["timeframes"] == [5, 10, 15, 30, 60, 300, 900]


def test_validation(s):
    assert s.post(f"{API}/own/signals", json={"name": ""}).status_code == 422
    assert s.put(f"{API}/own/signals/nope0000", json={"name": "x"}).status_code == 404
    assert requests.get(f"{API}/own/signals").status_code in (401, 403)


def test_activate_without_rules_400(s, sig):
    r = s.put(f"{API}/own/signals/{sig['id']}", json={"active": True})
    assert r.status_code == 400


def test_update_desc_tfs_real(s, sig):
    r = s.put(f"{API}/own/signals/{sig['id']}", json={"description": "TEST после 3 красных молот", "timeframes": [300, 999], "real": True})
    assert r.status_code == 200 and r.json()["timeframes"] == [300]
    d = next(x for x in s.get(f"{API}/own/signals").json() if x["id"] == sig["id"])
    assert d["description"] == "TEST после 3 красных молот" and d["real"] is True and d["timeframes"] == [300]
    r = s.put(f"{API}/own/signals/{sig['id']}", json={"timeframes": [], "real": False})
    assert r.json()["timeframes"] == [5, 10, 15, 30, 60, 300, 900]


def test_own_channel_synced(s, sig):
    r = s.get(f"{API}/settings")
    if r.status_code != 200:
        pytest.skip("no /settings")
    chs = r.json().get("own_channels")
    if chs is None:
        pytest.skip("own_channels not exposed in settings")
    assert any(c["id"] == f"own:{sig['id']}" for c in chs)


def test_upload_reject_non_image(s, sig):
    r = s.post(f"{API}/own/signals/{sig['id']}/images", files=[("files", ("a.txt", b"hello", "text/plain"))])
    assert r.status_code == 400


def test_upload_get_note_delete(s, sig):
    files = [("files", (os.path.basename(p), open(p, "rb").read(), "image/png")) for p in PNGS]
    r = s.post(f"{API}/own/signals/{sig['id']}/images", files=files)
    assert r.status_code == 200, r.text
    added = r.json()["added"]
    assert len(added) == 3
    iid = added[0]["id"]
    g = s.get(f"{API}/own/signals/{sig['id']}/images/{iid}")
    assert g.status_code == 200 and g.headers["content-type"] == "image/png"
    assert g.content == open(PNGS[0], "rb").read()
    assert requests.get(f"{API}/own/signals/{sig['id']}/images/{iid}").status_code in (401, 403)
    assert s.put(f"{API}/own/signals/{sig['id']}/images/{iid}", json={"note": " молот тут "}).status_code == 200
    d = next(x for x in s.get(f"{API}/own/signals").json() if x["id"] == sig["id"])
    assert d["images"][0]["note"] == "молот тут" and len(d["images"]) == 3
    assert s.delete(f"{API}/own/signals/{sig['id']}/images/{added[2]['id']}").status_code == 200
    assert s.get(f"{API}/own/signals/{sig['id']}/images/{added[2]['id']}").status_code == 404


def test_max_20_images(s, sig):
    data = open(PNGS[0], "rb").read()
    files = [("files", (f"x{i}.png", data, "image/png")) for i in range(19)]
    r = s.post(f"{API}/own/signals/{sig['id']}/images", files=files)
    assert r.status_code == 400  # 2 existing + 19 > 20


def test_train_then_activate(s, sig):
    r = s.post(f"{API}/own/signals/{sig['id']}/train", timeout=120)
    assert r.status_code == 200, r.text
    d = r.json()
    rl = d["rules"]
    assert rl["direction"] in ("call", "put") and 1 <= rl["expiry_candles"] <= 5
    assert rl["timeframe"] in (5, 10, 15, 30, 60, 300, 900, None)
    assert 1 <= len(rl["conditions"]) <= 6 and len(d["rules_text"]) == len(rl["conditions"])
    print("RULES", rl, d["rules_text"])
    a = s.put(f"{API}/own/signals/{sig['id']}", json={"active": True})
    assert a.status_code == 200 and a.json()["active"] is True
    b = s.put(f"{API}/own/signals/{sig['id']}", json={"active": False})
    assert b.json()["active"] is False


def test_train_no_images_400(s):
    r = s.post(f"{API}/own/signals", json={"name": "TEST_iter36 empty"})
    sid = r.json()["id"]
    try:
        assert s.post(f"{API}/own/signals/{sid}/train").status_code == 400
    finally:
        assert s.delete(f"{API}/own/signals/{sid}").status_code == 200
    assert s.put(f"{API}/own/signals/{sid}", json={"name": "x"}).status_code == 404


# --- special project delete ---
def test_special_project_delete(s):
    r = s.post(f"{API}/special/projects", json={"name": "TEST_iter36 proj"})
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    assert s.delete(f"{API}/special/projects/{pid}").status_code == 200
    lst = s.get(f"{API}/special/projects").json()
    assert all(p["id"] != pid for p in (lst if isinstance(lst, list) else lst.get("projects", [])))
    assert s.delete(f"{API}/special/projects/{pid}").status_code == 404
