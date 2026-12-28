"""Automatic Pocket Option SSID refresh (ssid_refresh.py): push endpoint auth/validation/rate limits, validate-before-replace with
hot reload, masking, health states + one Telegram alert per 6 h, helper/userscript generation. Pocket Option, Telegram and the
DB are stubbed (mongomock); no network, no real SSID, and no order may ever be sent."""
import asyncio
import io
import json
import os
import sys
import types
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "ssid_refresh_test")
os.environ.setdefault("JWT_SECRET", "TEST_jwt_secret_only")
os.environ.setdefault("CORS_ORIGINS", "https://app.example.com")
if "BinaryOptionsToolsV2" not in sys.modules:
    try:
        import BinaryOptionsToolsV2  # noqa: F401
    except ImportError:
        pkg = types.ModuleType("BinaryOptionsToolsV2")
        sub = types.ModuleType("BinaryOptionsToolsV2.pocketoption")
        sub.PocketOptionAsync = object
        pkg.pocketoption = sub
        sys.modules["BinaryOptionsToolsV2"] = pkg
        sys.modules["BinaryOptionsToolsV2.pocketoption"] = sub

import auth  # noqa: E402
import db as dbmod  # noqa: E402
import elog  # noqa: E402
import engine  # noqa: E402
import hub  # noqa: E402
import po_client  # noqa: E402
import poaccounts  # noqa: E402
import recon  # noqa: E402
import ssid_refresh as sr  # noqa: E402
import watch  # noqa: E402
import ytext  # noqa: E402

UID = "TEST_ssid_user"
SESSION_OLD = "TESTOLDSESSION0123456789abcdef"
SESSION_NEW = "TESTNEWSESSION9876543210fedcba"
API = "https://api.example.com"


def frame(session=SESSION_NEW, uid=777001, demo=1):
    return "42" + json.dumps(["auth", {"session": session, "isDemo": demo, "uid": uid, "platform": 2}])


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t


class FakePM:
    """Stands in for PocketManager: connect() succeeds only for SSIDs in `good`; orders are forbidden."""
    good: set = set()
    made: list = []

    def __init__(self, account=None, connected=False, alive=True):
        self.account, self.client, self.error, self.uid = account, (object() if connected else None), None, None
        self.is_demo = None if account is None else account == "demo"
        self.alive, self.connects = alive, []
        self.place = AsyncMock(side_effect=AssertionError("NO ORDERS FROM SSID REFRESH"))
        FakePM.made.append(self)

    @property
    def connected(self):
        return self.client is not None

    def responsive(self):
        return self.connected and self.alive

    def stall_note(self):
        return None if self.alive else "ставка не подтверждена брокером: Timeout error: trade_with_id after 60s"

    async def connect(self, ssid, account):
        self.connects.append(ssid)
        if ssid not in FakePM.good:
            self.error = f"Pocket Option не отвечает ни на одном сервере (SSID {ssid})"
            raise RuntimeError(self.error)
        self.client, self.account, self.is_demo, self.alive, self.error = object(), account, '"isDemo":1' in ssid.replace(" ", ""), True, None

    async def disconnect(self):
        self.client, self.account = None, None


@pytest.fixture
def env(monkeypatch):
    mdb = AsyncMongoMockClient()["ssid_refresh_test"]
    for mod in (dbmod, sr, ytext, elog, watch, engine, auth):
        monkeypatch.setattr(mod, "db", mdb, raising=False)
    clock = Clock()
    monkeypatch.setattr(dbmod, "now", clock)
    monkeypatch.setattr(sr, "now", clock)
    monkeypatch.setattr(watch, "now", clock)
    main = FakePM("demo", connected=True)
    monkeypatch.setattr(hub, "po_for", lambda uid: main)
    monkeypatch.setattr(po_client, "PocketManager", FakePM)
    sent = []
    monkeypatch.setattr(engine, "send_tg", AsyncMock(side_effect=lambda uid, text, *a: sent.append(text)))
    monkeypatch.setattr(recon, "_real", {})
    monkeypatch.setattr(poaccounts, "_mgr", {})
    for d in (sr._busy, sr._tasks, sr._bad_tokens, sr._last_health):
        d.clear()
    po_client._FAIL.clear()
    FakePM.good, FakePM.made = {frame(SESSION_OLD)}, []
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(dbmod.update_settings(UID, {
        "po_ssid_demo": frame(SESSION_OLD), "po_account": "demo", "po_autoconnect": True, "auto_trade": True,
        "po_ssid_meta": {"demo": {"saved_at": (clock.t - timedelta(hours=255)).isoformat(), "fails": 0}}}))
    yield NS(db=mdb, clock=clock, main=main, sent=sent, loop=loop)
    loop.close()


def run(env, coro):
    return env.loop.run_until_complete(coro)


async def settle():
    for t in list(sr._tasks.values()):
        await t


def dump(env) -> str:
    async def collect():
        docs = []
        for name in await env.db.list_collection_names():
            if name == "settings":
                continue
            docs += await env.db[name].find({}, {"_id": 0}).to_list(1000)
        s = await dbmod.get_settings(UID)
        return json.dumps(docs, default=str) + json.dumps({k: v for k, v in s.items() if k not in ("po_ssid_demo", "po_ssid_real")}, default=str)
    return run(env, collect())


# ---------- parsing / masking ----------

def test_parse_accepts_trading_frames_and_rejects_others():
    ssid, acc, broker = sr.parse(frame(demo=0, uid=42))
    assert (acc, broker) == ("real", "42") and ssid.startswith('42["auth"')
    assert sr.parse(' "' + frame()[2:].replace('"', '\\"') + '" ')[1] == "demo"
    bad = ['42["auth",{"sessionToken":"' + SESSION_NEW + '","currentUrl":"x"}]', frame(uid=0), frame(uid="abc"),
           "42" + json.dumps(["auth", {"session": SESSION_NEW, "uid": 5}]), "42" + json.dumps(["auth", {"session": "short", "uid": 5, "isDemo": 1}]),
           "cookie=" + SESSION_NEW]
    for raw in bad:
        with pytest.raises(ValueError) as e:
            sr.parse(raw)
        assert SESSION_NEW not in str(e.value)


def test_scrub_and_fingerprint_never_show_the_session():
    f = frame()
    assert SESSION_NEW not in sr.scrub(f"boom {f} and {SESSION_NEW}", f)
    assert SESSION_NEW not in sr.scrub(f"lib said {f}")
    assert len(sr.fingerprint(f)) == 10 and SESSION_NEW not in sr.fingerprint(f)


# ---------- validate before replace / hot reload ----------

def test_failed_validation_keeps_old_ssid(env):
    out = run(env, sr.submit(UID, frame(), "userscript"))
    assert out["status"] == "validating"
    run(env, settle())
    s = run(env, dbmod.get_settings(UID))
    assert s["po_ssid_demo"] == frame(SESSION_OLD)
    assert s["po_ssid_push"]["demo"]["state"] == "rejected" and SESSION_NEW not in json.dumps(s["po_ssid_push"])
    assert env.main.connects == [] and s["po_account"] == "demo" and s["auto_trade"] is True
    assert SESSION_NEW not in dump(env)


def test_valid_ssid_replaces_and_hot_reloads_dead_connection(env):
    env.main.alive = False
    FakePM.good.add(frame())
    out = run(env, sr.submit(UID, frame(), "extension"))
    run(env, settle())
    s = run(env, dbmod.get_settings(UID))
    assert out["status"] == "validating" and s["po_ssid_demo"] == frame() and s["po_uid_demo"] == "777001"
    assert s["po_ssid_meta"]["demo"]["saved_at"] == env.clock.t.isoformat()
    assert s["po_ssid_live"]["demo"]["state"] == "alive" and s["po_ssid_push"]["demo"]["state"] == "applied"
    assert env.main.connects == [frame()] and env.main.responsive()
    assert s["po_account"] == "demo" and s["auto_trade"] is True
    validator = [m for m in FakePM.made if m is not env.main]
    assert validator and not validator[0].connected
    assert all(m.place.await_count == 0 for m in FakePM.made)
    assert SESSION_NEW not in dump(env)


def test_valid_ssid_does_not_touch_a_healthy_or_other_account_socket(env):
    FakePM.good.add(frame())
    run(env, sr.submit(UID, frame(), "extension"))
    run(env, settle())
    assert env.main.connects == [] and run(env, dbmod.get_settings(UID))["po_ssid_demo"] == frame()
    env.main.account, env.main.is_demo = "real", False
    real_frame = frame(demo=0, session="TESTREALSESSIONabcdefgh123456")
    run(env, dbmod.update_settings(UID, {"po_ssid_real": frame(demo=0, session="TESTREALOLDabcdefgh123456789"), "po_uid_real": "777001"}))
    run(env, sr.submit(UID, frame(session="TESTNEWER0123456789abcdefghij"), "extension"))
    run(env, settle())
    assert env.main.connects == []
    FakePM.good.add(real_frame)
    feed = FakePM("real", connected=True, alive=False)
    recon._real[UID] = feed
    env.main.account, env.main.is_demo = "demo", True
    run(env, sr.submit(UID, real_frame, "extension"))
    run(env, settle())
    assert run(env, dbmod.get_settings(UID))["po_ssid_real"] == real_frame and env.main.connects == []


def test_real_feed_reconnects_with_new_real_ssid(env, monkeypatch):
    real_old, real_new = frame(demo=0, session="TESTREALOLDabcdefgh123456789"), frame(demo=0, session="TESTREALNEWabcdefgh123456789")
    run(env, dbmod.update_settings(UID, {"po_ssid_real": real_old}))
    feed = FakePM("real", connected=True, alive=False)
    recon._real[UID] = feed
    calls = []

    async def real_feed(uid, force=False):
        calls.append(force)
        s = await dbmod.get_settings(uid)
        await feed.connect(s["po_ssid_real"], "real")
    monkeypatch.setattr(recon, "real_feed", real_feed)
    FakePM.good.add(real_new)
    run(env, sr.submit(UID, real_new, "userscript"))
    run(env, settle())
    assert calls == [True] and feed.connects[-1] == real_new and feed.responsive()
    assert run(env, dbmod.get_settings(UID))["po_ssid_demo"] == frame(SESSION_OLD)


def test_unbound_other_account_same_and_wrong_type(env):
    assert run(env, sr.submit(UID, frame(demo=0), "x"))["status"] == "unbound"
    assert run(env, sr.submit(UID, frame(uid=999), "x"))["status"] == "other_account"
    assert run(env, sr.submit(UID, frame(SESSION_OLD), "x"))["status"] == "same"
    assert run(env, sr.submit(UID, frame(), "app", expect="real"))["status"] == "invalid"
    assert run(env, sr.submit(UID, "garbage", "x"))["status"] == "invalid"
    assert sr._tasks == {} and run(env, dbmod.get_settings(UID)).get("po_ssid_real") == ""


def test_new_ssid_rate_limit(env):
    statuses = []
    for i in range(sr.NEW_PER_HOUR + 1):
        statuses.append(run(env, sr.submit(UID, frame(session=f"TESTRATE{i:02d}abcdefghijklmnop"), "userscript"))["status"])
        run(env, settle())
    assert statuses[:-1] == ["validating"] * sr.NEW_PER_HOUR and statuses[-1] == "rate_limited"
    env.clock.t += timedelta(hours=1, minutes=1)
    assert run(env, sr.submit(UID, frame(session="TESTRATEafterhourabcdefghij"), "userscript"))["status"] == "validating"
    run(env, settle())


# ---------- HTTP endpoint ----------

def client(env):
    app = FastAPI()
    app.include_router(sr.router)
    return TestClient(app)


def token(env) -> str:
    tok = "po_TESTTOKEN_" + "x" * 30
    run(env, env.db.po_push_tokens.insert_one({"_id": UID, "hash": sr._h(tok), "issued_at": dbmod.iso()}))
    return tok


def test_endpoint_auth_validation_and_masking(env, monkeypatch):
    c = client(env)
    tok = token(env)
    monkeypatch.setattr(sr, "submit", AsyncMock(side_effect=lambda uid, raw, source, expect: {"status": "validating", "account": "demo", "po_uid": "1", "info": "i", "updated": [], "ssid": raw}))
    assert c.post("/api/po/ssid", json={"ssid": frame()}).status_code == 401
    assert c.post("/api/po/ssid", json={"ssid": frame()}, headers={"X-PO-Push-Token": "po_wrong_" + "y" * 30}).status_code == 401
    assert c.post("/api/po/ssid", json={"ssid": "x"}, headers={"X-PO-Push-Token": tok}).status_code == 422
    assert c.post("/api/po/ssid", json={"ssid": frame(), "account": "both"}, headers={"X-PO-Push-Token": tok}).status_code == 422
    assert c.post("/api/po/ssid", json={"ssid": frame()}, headers={"X-PO-Push-Token": tok, "X-Forwarded-Proto": "http"}).status_code == 400
    r = c.post("/api/po/ssid", json={"ssid": frame(), "source": "userscript"}, headers={"X-PO-Push-Token": tok, "X-Forwarded-Proto": "https"})
    assert r.status_code == 202 and SESSION_NEW not in r.text and r.json()["status"] == "validating"
    assert sr.submit.await_args.args[0] == UID and sr.submit.await_args.args[2] == "userscript"


def test_endpoint_status_codes_follow_submit(env):
    c = client(env)
    tok = token(env)
    h = {"X-PO-Push-Token": tok}
    assert c.post("/api/po/ssid", json={"ssid": frame(SESSION_OLD)}, headers=h).status_code == 200
    assert c.post("/api/po/ssid", json={"ssid": frame(uid=5)}, headers=h).status_code == 409
    assert c.post("/api/po/ssid", json={"ssid": frame(demo=0)}, headers=h).status_code == 409
    r = c.post("/api/po/ssid", json={"ssid": "42[\"auth\",{\"sessionToken\":\"abcdefghijklmnop\"}]"}, headers=h)
    assert r.status_code == 400 and "abcdefghijklmnop" not in r.text


def test_bad_token_brute_force_is_rate_limited(env):
    c = client(env)
    codes = [c.post("/api/po/ssid", json={"ssid": frame()}, headers={"X-PO-Push-Token": f"po_bad_{i:03d}" + "z" * 30}).status_code for i in range(sr.BAD_TOKEN_PER_10MIN + 1)]
    assert codes[:-1] == [401] * sr.BAD_TOKEN_PER_10MIN and codes[-1] == 429
    tok = token(env)
    assert c.post("/api/po/ssid", json={"ssid": frame(SESSION_OLD)}, headers={"X-PO-Push-Token": tok}).status_code == 429


def test_token_lookup_constant_time_and_revocation(env, monkeypatch):
    tok = token(env)
    seen = []
    real = sr.hmac.compare_digest
    monkeypatch.setattr(sr.hmac, "compare_digest", lambda a, b: seen.append(1) or real(a, b))
    assert run(env, sr.token_uid(tok)) == UID and seen
    assert run(env, sr.token_uid("short")) is None and run(env, sr.token_uid(None)) is None
    run(env, sr.revoke({"user_id": UID}))
    assert run(env, sr.token_uid(tok)) is None


def test_helper_issues_userscript_for_trusted_https_api_only(env, monkeypatch):
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "api.example.com")
    req = NS(headers={"host": "10.0.0.5:8001"})
    with pytest.raises(HTTPException):
        run(env, sr.helper(sr.HelperIn(api="https://evil.example.net"), req, {"user_id": UID}))
    with pytest.raises(HTTPException):
        run(env, sr.helper(sr.HelperIn(api="http://api.example.com"), req, {"user_id": UID}))
    out = run(env, sr.helper(sr.HelperIn(api=API), req, {"user_id": UID}))
    js = out["userscript"]
    tok = json.loads(js.split("const TOKEN = ")[1].split(";")[0])
    assert run(env, sr.token_uid(tok)) == UID
    assert "// @connect      api.example.com" in js and 'const API = "https://api.example.com"' in js and "/api/po/ssid" in js
    assert "@match        https://pocketoption.com/*" in js and "http://" not in js
    assert ".buy" not in js and ".sell" not in js and "open(" not in js
    out2 = run(env, sr.helper(sr.HelperIn(api=API), req, {"user_id": UID}))
    assert run(env, sr.token_uid(tok)) is None and out2["userscript"] != js
    doc = run(env, env.db.po_push_tokens.find_one({"_id": UID}))
    assert tok not in json.dumps(doc, default=str)


def test_status_masks_ssid(env):
    out = run(env, sr.status({"user_id": UID}))
    text = json.dumps(out, default=str)
    assert SESSION_OLD not in text and out["accounts"]["demo"]["fp"] == sr.fingerprint(frame(SESSION_OLD))
    assert out["auto_login"]["available"] is False


# ---------- health ----------

def test_health_alive_then_stale_notifies_once_per_6h(env):
    live = run(env, sr.health(UID, force=True))
    assert live["demo"]["state"] == "alive" and env.sent == []
    env.main.alive = False
    env.clock.t += timedelta(minutes=5)
    live = run(env, sr.health(UID, force=True))
    assert live["demo"]["state"] == "stale" and "trade_with_id" in live["demo"]["reason"] and env.sent == []
    s = run(env, dbmod.get_settings(UID))
    assert watch.ssid_view(s)["demo"]["level"] == "bad"
    env.clock.t += timedelta(minutes=5)
    run(env, sr.health(UID, force=True))
    assert env.sent == []
    env.clock.t += timedelta(minutes=4)
    run(env, sr.health(UID, force=True))
    assert len(env.sent) == 1 and "DEMO" in env.sent[0] and "Обновить SSID" in env.sent[0] and SESSION_OLD not in env.sent[0]
    for _ in range(5):
        env.clock.t += timedelta(minutes=30)
        run(env, sr.health(UID, force=True))
    assert len(env.sent) == 1
    env.clock.t += timedelta(hours=4)
    run(env, sr.health(UID, force=True))
    assert len(env.sent) == 2
    env.main.alive = True
    live = run(env, sr.health(UID, force=True))
    assert live["demo"]["state"] == "alive" and live["demo"]["stale_since"] is None


def test_short_stall_that_heals_does_not_notify(env):
    env.main.alive = False
    run(env, sr.health(UID, force=True))
    env.main.alive = True
    env.clock.t += timedelta(minutes=3)
    run(env, sr.health(UID, force=True))
    env.main.alive = False
    env.clock.t += timedelta(minutes=3)
    run(env, sr.health(UID, force=True))
    assert env.sent == []


def test_disconnected_autoconnect_account_with_error_is_stale(env):
    env.main.client, env.main.account = None, None
    env.main.error = f"Сессия не авторизована {frame(SESSION_OLD)}"
    live = run(env, sr.health(UID, force=True))
    assert live["demo"]["state"] == "stale" and SESSION_OLD not in live["demo"]["reason"]


def test_idle_real_is_probed_at_most_every_6h(env, monkeypatch):
    run(env, dbmod.update_settings(UID, {"po_ssid_real": frame(demo=0, session="TESTREALOLDabcdefgh123456789")}))
    probe = AsyncMock(return_value=(False, "Pocket Option не отвечает"))
    monkeypatch.setattr(watch, "_probe", probe)
    live = run(env, sr.health(UID, force=True))
    assert live["real"]["state"] == "stale" and probe.await_count == 1
    env.clock.t += timedelta(hours=1)
    run(env, sr.health(UID, force=True))
    assert probe.await_count == 1
    env.clock.t += timedelta(hours=6)
    probe.return_value = (True, None)
    live = run(env, sr.health(UID, force=True))
    assert probe.await_count == 2 and live["real"]["state"] == "alive"


def test_health_runs_for_focus_users_and_is_throttled(env):
    run(env, env.db.settings.update_one({"_id": UID}, {"$set": {"focus": None}}))
    run(env, sr.health_all())
    first = run(env, dbmod.get_settings(UID))["po_ssid_live"]["demo"]["checked_at"]
    env.clock.t += timedelta(minutes=1)
    run(env, sr.health_all())
    assert run(env, dbmod.get_settings(UID))["po_ssid_live"]["demo"]["checked_at"] == first


def test_ssid_view_alive_overrides_stale_forecast_only_when_fresh(env):
    t = env.clock.t
    s = {"po_ssid_real": "x", "po_ssid_meta": {"real": {"saved_at": (t - timedelta(hours=282)).isoformat(), "fails": 0}},
         "po_ssid_lifetimes": {"real": [11.4, 8.2, 1.2, 6.1]}}
    assert watch.ssid_view(s)["real"]["level"] == "soon"
    s["po_ssid_live"] = {"real": {"state": "alive", "ok_at": (t - timedelta(minutes=10)).isoformat()}}
    v = watch.ssid_view(s)["real"]
    assert v["level"] == "ok" and v["state"] == "alive" and v["updated_h"] == 282.0
    s["po_ssid_live"]["real"]["ok_at"] = (t - timedelta(hours=3)).isoformat()
    assert watch.ssid_view(s)["real"]["level"] == "soon"


def test_po_need_asks_helper_when_connection_is_dead(env, monkeypatch):
    env.main.alive = False
    run(env, sr.health(UID, force=True))
    urls = run(env, ytext._po_need(UID, False))
    assert urls == [ytext.PO_URL["demo"]]


# ---------- Chrome helper ----------

def test_extension_po_ssid_goes_through_validation(env):
    tok = "TEST_EXT_TOKEN_" + "q" * 20
    run(env, dbmod.update_settings(UID, {"yt_ext_token_hash": ytext._h(tok)}))
    out = run(env, ytext.po_ssid(ytext.SsidIn(ssid=frame()), tok))
    assert out["status"] == "validating" and out["updated"] == ["основной DEMO"]
    run(env, settle())
    s = run(env, dbmod.get_settings(UID))
    assert s["po_ssid_demo"] == frame(SESSION_OLD) and "проверяю" in s["po_ext_ssid_info"]
    out = run(env, ytext.po_ssid(ytext.SsidIn(ssid=frame(demo=0)), tok))
    assert out["updated"] == [] and out["status"] == "unbound"
    assert run(env, ytext.po_ssid(ytext.SsidIn(ssid='42["auth",{"sessionToken":"x"}]'), tok))["ok"] is False


def test_extension_zip_posts_to_backend_api(env, monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "https://app.example.com")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "api.example.com")
    req = NS(headers={"host": "10.0.0.5:8001"})
    r = run(env, ytext.extension(req, app="https://app.example.com", api=API, u={"user_id": UID}))
    z = zipfile.ZipFile(io.BytesIO(r.body))
    cfg = z.read("signal-hub-yt/config.js").decode()
    bg = z.read("signal-hub-yt/background.js").decode()
    man = json.loads(z.read("signal-hub-yt/manifest.json"))
    assert f"const API = {json.dumps(API)};" in cfg and 'const APP = "https://app.example.com";' in cfg
    assert 'APP + "/api/' not in bg and "API_BASE + \"/api/youtube/ext/po-ssid\"" in bg
    assert f"{API}/*" in man["host_permissions"] and "https://app.example.com/*" in man["host_permissions"]
    with pytest.raises(HTTPException):
        run(env, ytext.extension(req, app="https://app.example.com", api="https://evil.example.net", u={"user_id": UID}))
    legacy = run(env, ytext.extension(req, app="https://app.example.com", api=None, u={"user_id": UID}))
    assert 'const API = "https://app.example.com"' in zipfile.ZipFile(io.BytesIO(legacy.body)).read("signal-hub-yt/config.js").decode()


def test_generated_worker_runs_in_node_harness(env, monkeypatch, tmp_path):
    import shutil
    import subprocess
    if not shutil.which("node"):
        pytest.skip("node not installed")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "api.example.com")
    req = NS(headers={})
    r = run(env, ytext.extension(req, app="https://app.example.com", api=API, u={"user_id": UID}))
    bg = zipfile.ZipFile(io.BytesIO(r.body)).read("signal-hub-yt/background.js").decode()
    (tmp_path / "bg.js").write_text(bg)
    res = subprocess.run(["node", str(ROOT / "tests" / "iter45_extension.cjs"), str(tmp_path / "bg.js"), "https://app.example.com"], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0 and "PASS configured-backend-only credential upload" in res.stdout
    probe = ("const vm=require('vm'),fs=require('fs');const f=[];const ev={addListener(){}};"
             "const chrome={runtime:{id:'x',onMessage:{addListener(fn){(global.ls=global.ls||[]).push(fn)}},onInstalled:ev,onStartup:ev},alarms:{onAlarm:ev},action:{onClicked:ev},tabs:{onRemoved:ev,onUpdated:ev}};"
             "const ctx={chrome,URL,Date,setTimeout,importScripts(){},APP:'https://app.example.com',API:'https://api.example.com',TOKEN:'T',"
             "fetch:async(u)=>{f.push(u);return {ok:true,json:async()=>({})}}};vm.createContext(ctx);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx);"
             "for(const l of global.ls)l({ssid:'42[\"auth\",{\"session\":\"S\"}]'},{url:'https://pocketoption.com/en/cabinet/',tab:{id:1}},()=>{});"
             "setTimeout(()=>{console.log(JSON.stringify(f))},50);")
    res = subprocess.run(["node", "-e", probe, str(tmp_path / "bg.js")], capture_output=True, text=True, timeout=60)
    assert json.loads(res.stdout.strip()) == ["https://api.example.com/api/youtube/ext/po-ssid"], res.stderr


def test_userscript_catches_auth_frame_and_posts_once(env, monkeypatch, tmp_path):
    import shutil
    import subprocess
    if not shutil.which("node"):
        pytest.skip("node not installed")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "api.example.com")
    js = run(env, sr.helper(sr.HelperIn(api=API), NS(headers={}), {"user_id": UID}))["userscript"]
    (tmp_path / "us.js").write_text(js)
    page = r"""
const vm=require('vm'),fs=require('fs');const posts=[],listeners=[];
function WebSocket(){};WebSocket.prototype.send=function(d){this.last=d};
const win={WebSocket,location:{origin:'https://pocketoption.com'},addEventListener:(t,f)=>listeners.push(f),
  postMessage(data,origin){for(const f of listeners)f({source:win,origin:'https://pocketoption.com',data})}};
win.window=win;
win.document={documentElement:{appendChild(s){vm.runInContext(s.textContent,ctx)}},createElement:()=>({remove(){}})};
win.GM_xmlhttpRequest=(o)=>posts.push(o);win.unsafeWindow=win;
const ctx=vm.createContext(win);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx);
const ws=vm.runInContext('new WebSocket()',ctx);
ws.send('42["auth",{"session":"TESTSESSIONabcdefghijk","isDemo":1,"uid":5,"platform":2}]');
ws.send('42["auth",{"session":"TESTSESSIONabcdefghijk","isDemo":1,"uid":5,"platform":2}]');
ws.send('42["auth",{"sessionToken":"chart","currentUrl":"x"}]');ws.send('42["ping"]');
console.log(JSON.stringify({posts:posts.map(p=>({url:p.url,method:p.method,tok:p.headers['X-PO-Push-Token'],body:JSON.parse(p.data)})),last:ws.last}));
"""
    res = subprocess.run(["node", "-e", page, str(tmp_path / "us.js")], capture_output=True, text=True, timeout=60)
    out = json.loads(res.stdout.strip())
    tok = json.loads(js.split("const TOKEN = ")[1].split(";")[0])
    assert len(out["posts"]) == 1, (res.stderr, res.stdout)
    p = out["posts"][0]
    assert p["url"] == API + "/api/po/ssid" and p["method"] == "POST" and p["tok"] == tok
    assert p["body"]["source"] == "userscript" and '"session":"TESTSESSIONabcdefghijk"' in p["body"]["ssid"]
    assert out["last"] == '42["ping"]'
