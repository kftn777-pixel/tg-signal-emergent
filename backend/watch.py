"""Background watchers: SSID health & forecast, diagnosis alerts, morning AI advice, chart photos to Telegram."""
import asyncio
import io
import logging
from datetime import datetime, timedelta
from statistics import median
from zoneinfo import ZoneInfo

from db import db, get_settings, iso, now, update_settings
from engine import send_tg
from hub import po_for, tg_for
from po_client import PocketManager
import ssid_refresh

log = logging.getLogger("watch")
ACCS = ("demo", "real")
SSID_EVERY = timedelta(minutes=30)


# ---------- SSID health ----------

def _hours(a: str, b: datetime) -> float:
    return (b - datetime.fromisoformat(a)).total_seconds() / 3600


def ssid_view(s: dict) -> dict:
    """Per account: age, forecast from past SSID lifetimes, last check, warning level (ok / soon / bad)."""
    meta, out = s.get("po_ssid_meta") or {}, {}
    t = now()
    for acc in ACCS:
        if not s.get(f"po_ssid_{acc}"):
            continue
        m = meta.get(acc) or {}
        age = round(_hours(m["saved_at"], t), 1) if m.get("saved_at") else None
        lives = (s.get("po_ssid_lifetimes") or {}).get(acc) or []
        life = round(median(lives), 1) if lives else None
        left = round(life - age, 1) if life is not None and age is not None else None
        level = "bad" if m.get("fails", 0) >= 1 else "soon" if left is not None and left < 12 else "ok"
        live = ssid_refresh.view(s).get(acc) or {}
        if live.get("state") == "stale":
            level = "bad"
        elif live.get("state") == "alive" and level == "soon" and live.get("ok_ago_h") is not None and live["ok_ago_h"] < 1:
            level = "ok"
        out[acc] = {"age_h": age, "life_h": life, "left_h": left, "samples": len(lives), "checked_at": m.get("checked_at"),
                    "fails": m.get("fails", 0), "error": m.get("error") or (live.get("reason") if live.get("state") == "stale" else None),
                    "level": level, **live}
    return out


def on_ssid_saved(s: dict, fields: dict) -> dict:
    """Called from PUT /settings: closes the previous SSID's lifetime and starts the new one."""
    meta, lives, extra = dict(s.get("po_ssid_meta") or {}), dict(s.get("po_ssid_lifetimes") or {}), {}
    for acc in ACCS:
        v = fields.get(f"po_ssid_{acc}")
        if not v or v == s.get(f"po_ssid_{acc}"):
            continue
        m = meta.get(acc) or {}
        if m.get("saved_at"):
            end = datetime.fromisoformat(m["first_fail_at"]) if m.get("first_fail_at") else now()
            h = round((end - datetime.fromisoformat(m["saved_at"])).total_seconds() / 3600, 1)
            if h > 0.5 and m.get("first_fail_at") and not m.get("unknown_start"):
                lives[acc] = (lives.get(acc) or [])[-9:] + [h]
        meta[acc] = {"saved_at": iso(), "fails": 0}
        extra = {"po_ssid_meta": meta, "po_ssid_lifetimes": lives}
    return extra


async def _probe(uid: str, s: dict, acc: str) -> tuple:
    import special
    live = [po_for(uid)] + [special.po_of(p["id"]) for p in await db.projects.find({"user_id": uid, f"ssid_{acc}": {"$exists": False}}, {"_id": 0, "id": 1}).to_list(50)]
    for m in live:
        if m.connected and m.account == acc:
            try:
                bal = await asyncio.wait_for(m.client.balance(), 10)
                return (bal is not None and bal >= 0), None
            except Exception as e:
                return False, str(e)[:200]
    tmp = PocketManager()
    tmp.uid = uid
    try:
        await tmp.connect(s[f"po_ssid_{acc}"], acc)
        return True, None
    except Exception as e:
        return False, (tmp.error or str(e))[:200]
    finally:
        await tmp.disconnect()


async def check_ssid(uid: str) -> None:
    s = await get_settings(uid)
    meta = dict(s.get("po_ssid_meta") or {})
    before = ssid_view(s)
    for acc in ACCS:
        if not s.get(f"po_ssid_{acc}"):
            continue
        m = dict(meta.get(acc) or {"saved_at": iso(), "fails": 0, "unknown_start": True})
        ok, err = await _probe(uid, s, acc)
        m.update(checked_at=iso(), error=None if ok else err, fails=0 if ok else m.get("fails", 0) + 1)
        if not ok and not m.get("first_fail_at"):
            m["first_fail_at"] = iso()
        if ok:
            m.pop("first_fail_at", None)
        meta[acc] = m
    await update_settings(uid, {"po_ssid_meta": meta})
    after = ssid_view({**s, "po_ssid_meta": meta})
    for acc, v in after.items():
        was = (before.get(acc) or {}).get("level", "ok")
        name = "Demo" if acc == "demo" else "Real"
        if v["level"] == "bad" and was != "bad":
            await send_tg(uid, f"⚠️ Pocket Option {name}: SSID перестал работать ({v['error'] or 'нет ответа'}). Вставьте новый SSID на панели Pocket Option, иначе сделки остановятся.")
        elif v["level"] == "soon" and was == "ok":
            await send_tg(uid, f"⏳ Pocket Option {name}: сессия скоро может закончиться — по прошлым SSID осталось ~{max(v['left_h'], 0):g} ч. Подготовьте новый SSID.")


# ---------- diagnosis alerts ----------

ALERT_EVERY = timedelta(hours=6)


async def diag_alert(uid: str, chk: dict, reason: str) -> None:
    """Telegram alert for a problem self-diagnosis could not fix; at most once per 6 h per problem."""
    s = await get_settings(uid)
    sent = dict(s.get("diag_alerted") or {})
    last = sent.get(chk["key"])
    if last and now() - datetime.fromisoformat(last) < ALERT_EVERY:
        return
    sent[chk["key"]] = iso()
    await update_settings(uid, {"diag_alerted": sent})
    hint = f"\nЧто сделать: {chk['hint']}" if chk.get("hint") else ""
    await send_tg(uid, f"🩺 Самодиагностика: «{chk['title']}» — {chk.get('detail')}. {reason}{hint}")


async def diag_ok(uid: str, key: str, s: dict) -> None:
    if (s.get("diag_alerted") or {}).get(key):
        sent = dict(s["diag_alerted"])
        sent.pop(key)
        await update_settings(uid, {"diag_alerted": sent})


# ---------- morning AI advice ----------

async def morning_advice(uid: str, s: dict) -> str:
    from assistant import ask
    from reports import build_report
    tz = ZoneInfo(s["signal_tz"])
    y0 = (datetime.now(tz) - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = await db.trades.find({"user_id": uid, "status": "closed", "opened_at": {"$gte": y0.astimezone(ZoneInfo("UTC")).isoformat(),
                                 "$lt": (y0 + timedelta(days=1)).astimezone(ZoneInfo("UTC")).isoformat()}}, {"_id": 0, "kind": 1}).to_list(1)
    rep = await build_report(uid, s, y0.astimezone(ZoneInfo("UTC")).isoformat(), (y0 + timedelta(days=1)).astimezone(ZoneInfo("UTC")).isoformat()) if rows else "Вчера закрытых сделок не было."
    q = ("Утренний разбор. Вот итоги за вчера:\n" + rep[:3500] +
         "\n\nКоротко (до 120 слов): 1) что вчера сработало, 2) что не сработало, 3) 2–3 конкретных изменения настроек на сегодня с цифрами из истории.")
    return "☀️ Совет ИИ на сегодня\n\n" + (await ask(uid, f"morning-{uid}-{y0.date()}", q)).replace("**", "")


# ---------- charts ----------

def _shade(ax, eq: list, ts: dict) -> None:
    """Background: top half = hour of day, bottom half = weekday; green favourable, red unfavourable (by history WR)."""
    if not ts or ts.get("overall") is None:
        return
    for key, src, y0, y1 in (("h", ts["hours"], 0.5, 1.0), ("wd", ts["days"], 0.0, 0.5)):
        i = 0
        while i < len(eq):
            v = eq[i].get(key)
            j = i
            while j + 1 < len(eq) and eq[j + 1].get(key) == v:
                j += 1
            c = src.get(str(v)) if v is not None else None
            if c and c["n"] >= 8:
                sc = max(-1.0, min(1.0, (c["wr"] - ts["overall"]) / 20))
                ax.axvspan(eq[i]["n"] - 0.5, eq[j]["n"] + 0.5, ymin=y0, ymax=y1, color="#00E676" if sc > 0 else "#FF3B30", alpha=0.03 + 0.22 * abs(sc), linewidth=0)
            i = j + 1


def _png(title: str, eq: list, lines: dict, ts: dict = None) -> bytes:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, (a, b) = plt.subplots(2, 1, figsize=(10, 5.6), gridspec_kw={"height_ratios": [3, 1]}, sharex=True, facecolor="#0a0a0a")
    for ax in (a, b):
        ax.set_facecolor("#0a0a0a")
        ax.tick_params(colors="#a1a1aa", labelsize=8)
        for sp in ax.spines.values():
            sp.set_color("#27272a")
        ax.grid(color="#27272a", linestyle=":", linewidth=0.6)
    xs = [p["n"] for p in eq]
    _shade(a, eq, ts)
    for key, (label, color) in lines.items():
        a.step(xs, [p.get(key) if p.get(key) is not None else float("nan") for p in eq], where="post", color=color, linewidth=1.4, label=label)
    a.legend(facecolor="#18181b", edgecolor="#27272a", labelcolor="#e4e4e7", fontsize=8, loc="upper left")
    a.set_title(title, color="#fafafa", fontsize=11, loc="left")
    bx = [p["n"] for p in eq if p.get("vr") is not None]
    bh = [min(p["vr"], 3) for p in eq if p.get("vr") is not None]
    col = [("#FF3B30" if p.get("vz") else "#00E676" if p.get("vz") is False else "#52525b") for p in eq if p.get("vr") is not None]
    alpha = [1.0 if p.get("vres") == "loss" else 0.45 for p in eq if p.get("vr") is not None]
    for x, h, c, al in zip(bx, bh, col, alpha):
        b.bar(x, h, color=c, alpha=al, width=1.0)
    b.axhline(1, color="#a1a1aa", linewidth=0.6, linestyle="--")
    b.set_ylabel("σ / порог", color="#a1a1aa", fontsize=8)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110, facecolor=fig.get_facecolor())
    plt.close(fig)
    return buf.getvalue()


async def send_photo(uid: str, png: bytes, caption: str) -> bool:
    tg = tg_for(uid)
    if not tg.authorized:
        return False
    f = io.BytesIO(png)
    f.name = "chart.png"
    try:
        await tg.client.send_file("me", f, caption=caption[:1000])
        return True
    except Exception as e:
        log.warning("photo %s: %s", uid, e)
        return False


async def send_charts(uid: str) -> int:
    import server
    import special
    sent = 0
    st = await server.stats({"user_id": uid})
    if len(st["equity"]) > 1:
        lines = {"fixed": ("Фикс.", "#3B82F6"), "percent": ("% от баланса", "#A855F7"), "martingale": ("Мартингейл", "#F59E0B")}
        cap = "📈 Основная панель · демо-стратегии\n" + " · ".join(f"{lines[k][0]}: ${v['balance']:,.0f} (WR {v['winrate']}%)" for k, v in st["strategies"].items() if k in lines)
        pal = ["#22D3EE", "#F472B6", "#FACC15", "#4ADE80", "#FB923C", "#C084FC", "#94A3B8"]
        lines.update({k: (f"Фикс. · {n}", pal[i % len(pal)]) for i, (k, n) in enumerate((st.get("channels") or {}).items())})
        png = await asyncio.to_thread(_png, "Демо-счета стратегий, каналы и волатильность входа (фон: зел./красн. — удачные/неудачные часы и дни)", st["equity"][-1500:], lines, st.get("time_stats"))
        sent += await send_photo(uid, png, cap)
    for p, acc in [(p, a) for p in await db.projects.find({"user_id": uid}, {"_id": 0, "id": 1, "name": 1}).to_list(20) for a in ("demo", "real")]:
        p = {**p, "account": acc}
        d = await special.chart_data(uid, p["id"], acc)
        if len(d["equity"]) <= 1:
            continue
        last = d["equity"][-1]
        cap = f"🚀 Спецпроект «{p['name']}» ({(p.get('account') or 'demo').upper()}) · копия {last['copy']:+.2f} · разворот (вирт.) {last['reverse']:+.2f} · сделок {len(d['equity']) - 1}"
        png = await asyncio.to_thread(_png, f"Спецпроект «{p['name']}»: P/L копии и разворота", d["equity"][-1500:], {"copy": ("Копия", "#00E676"), "reverse": ("Разворот (вирт.)", "#38bdf8"), "auto": ("Авто по задержке", "#FACC15"), "trader": ("Трейдер (цены PO)", "#F472B6"), f"bal_{acc}": ("Баланс PO (изм.)", "#FFFFFF")}, d.get("time_stats"))
        sent += await send_photo(uid, png, cap)
    return sent


# ---------- loop ----------

async def tick() -> None:
    async for raw in db.settings.find({"focus": {"$exists": False}}, {"_id": 1}):
        uid = raw["_id"]
        s = await get_settings(uid)
        t = now()
        try:
            if (s.get("po_ssid_demo") or s.get("po_ssid_real")):
                last = max([(m or {}).get("checked_at") or "" for m in (s.get("po_ssid_meta") or {}).values()] or [""])
                if not last or t - datetime.fromisoformat(last) >= SSID_EVERY:
                    await check_ssid(uid)
        except Exception as e:
            log.warning("ssid %s: %s", uid, e)
        if not s.get("tg_session") or not tg_for(uid).authorized:
            continue
        try:
            local = datetime.now(ZoneInfo(s["signal_tz"]))
            today = local.date().isoformat()
            if s.get("morning_advice", True) and local.hour == s.get("advice_hour", 7) and s.get("last_advice_date") != today:
                await update_settings(uid, {"last_advice_date": today})
                await send_tg(uid, await morning_advice(uid, s))
        except Exception as e:
            log.warning("advice %s: %s", uid, e)
        try:
            every = s.get("charts_every_h", 3)
            if every and (not s.get("last_charts_at") or t - datetime.fromisoformat(s["last_charts_at"]) >= timedelta(hours=every)):
                await update_settings(uid, {"last_charts_at": iso(t)})
                await send_charts(uid)
        except Exception as e:
            log.warning("watch %s: %s", uid, e)


async def watch_loop() -> None:
    await asyncio.sleep(60)
    while True:
        try:
            await tick()
        except Exception as e:
            log.warning("watch loop: %s", e)
        try:
            # SSID health for every user with a saved SSID — also while a channel focus is on (tick() skips those users)
            await ssid_refresh.health_all()
        except Exception as e:
            log.warning("ssid health loop: %s", e)
        await asyncio.sleep(60)
