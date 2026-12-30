"""Запуск имитации 3 сессий Goodtrade в собственном тестовом канале (настоящие посты Telegram через API приложения).

  APP_EMAIL=… APP_PASSWORD=… python scripts/tg_sim/run.py --channel -1005623699565 [--dry] [--out DIR]
  python scripts/tg_sim/run.py --stop RUN_ID

Сначала GET /api/tg-sim/check: канал должен быть «только виртуально» и принадлежать пользователю, иначе ничего не отправляется.
Пока идёт имитация — печатает журнал сервера; Ctrl+C = остановить (POST /api/tg-sim/stop)."""
import argparse
import base64
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tg_sim_plan  # noqa: E402
import render  # noqa: E402

API = os.environ.get("APP_API", "https://truthful-caring-production-2afb0cf6.up.railway.app/api")


def session() -> requests.Session:
    s = requests.Session()
    r = s.post(API + "/auth/login", json={"email": os.environ["APP_EMAIL"], "password": os.environ["APP_PASSWORD"]}, timeout=30)
    r.raise_for_status()
    tok = s.cookies.get("access_token") or r.json().get("access_token")
    if tok:
        s.headers["Authorization"] = "Bearer " + tok
    return s


def payload(channel: str, launch: datetime, out: Path = None) -> dict:
    plan = tg_sim_plan.build(launch)
    msgs = []
    for i, m in enumerate(plan["messages"]):
        x = {"at": m["at"], "kind": m["kind"], "text": m["text"], "reply_to": m["reply"], "session": m["session"], "label": m["label"]}
        if m["kind"] == "photo":
            img = render.image_for(m["image"], tg_sim_plan.CARD_FOOTER, seed=1000 + i)
            x["image_b64"] = base64.b64encode(img).decode()
            if out:
                (out / f"{i:02d}_{m['image']['type']}.png").write_bytes(img)
        msgs.append(x)
    return {"channel_id": channel, "method": "auto", "name": "3 сессии Goodtrade (имитация)", "messages": msgs,
            "ledger": plan["ledger"], "sessions": plan["sessions"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="-1005623699565")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--out", default="")
    ap.add_argument("--stop", default="")
    a = ap.parse_args()
    out = Path(a.out) if a.out else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
    if a.dry:
        p = payload(a.channel, datetime.now(timezone.utc), out)
        for i, m in enumerate(p["messages"]):
            print(i, datetime.fromtimestamp(m["at"], tg_sim_plan.MSK).strftime("%H:%M:%S"), m["kind"], m["label"], repr(m["text"][:80]))
        return
    s = session()
    if a.stop:
        print(s.post(API + "/tg-sim/stop", json={"run_id": a.stop}, timeout=30).json())
        return
    chk = s.get(API + "/tg-sim/check", params={"channel_id": a.channel}, timeout=60).json()
    print("check:", json.dumps({k: chk.get(k) for k in ("title", "virtual_only", "owner_ok", "method", "reasons", "ok")}, ensure_ascii=False))
    if not chk.get("ok"):
        sys.exit("Публиковать нельзя — ничего не отправлено")
    p = payload(a.channel, datetime.now(timezone.utc), out)
    if out:
        (out / "plan.json").write_text(json.dumps({k: p[k] for k in ("ledger", "sessions")}, ensure_ascii=False, indent=1))
    body = {k: p[k] for k in ("channel_id", "method", "name", "messages", "ledger")}
    r = s.post(API + "/tg-sim/start", json=body, timeout=120)
    print("start:", r.status_code, r.text[:400])
    r.raise_for_status()
    run_id = r.json()["run_id"]
    if out:
        (out / "run_id.txt").write_text(run_id)
    seen = 0
    try:
        while True:
            st = s.get(API + "/tg-sim/status", params={"run_id": run_id}, timeout=60).json()
            for line in st.get("log", [])[seen:]:
                print(line, flush=True)
            seen = len(st.get("log", []))
            if st.get("status") != "running":
                print("status:", st.get("status"), st.get("stop_reason") or "")
                break
            time.sleep(5)
    except KeyboardInterrupt:
        print(s.post(API + "/tg-sim/stop", json={"run_id": run_id}, timeout=30).json())


if __name__ == "__main__":
    main()
