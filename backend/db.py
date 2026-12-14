import os
from pathlib import Path
from datetime import datetime, timezone
from dotenv import load_dotenv
from motor.motor_asyncio import AsyncIOMotorClient

load_dotenv(Path(__file__).parent / ".env")

client = AsyncIOMotorClient(os.environ["MONGO_URL"])
db = client[os.environ["DB_NAME"]]

STRATEGIES = ["fixed", "percent", "martingale", "fixed_martingale", "percent_martingale"]

DEFAULT_SETTINGS = {
    "tg_api_id": "",
    "tg_api_hash": "",
    "tg_phone": "",
    "tg_session": "",
    "tg_channels": [],
    "yt_channels": [],
    "own_channels": [],
    "po_ssid_demo": "",
    "po_ssid_real": "",
    "po_account": "demo",
    "po_autoconnect": False,
    "po_dual": False,
    "auto_trade": False,
    "sequential": False,
    "trade_windows_on": False,
    "trade_windows": [],
    "strategy": "fixed",
    "fixed_amount": 1.0,
    "percent": 1.0,
    "mg_base": 1.0,
    "mg_multiplier": 2.2,
    "mg_max_steps": 3,
    "real_mg_step": 0,
    "max_trades_per_day": 50,
    "max_daily_loss": 50.0,
    "max_overlaps": 2,
    "notify_pocket": True,
    "notify_virtual": False,
    "auto_disable_wr": 0,
    "vol_filter": False,
    "red_skip": True,
    "auto_disable_min": 20,
    "auto_disable_manual": False,
    "morning_advice": True,
    "advice_hour": 7,
    "charts_every_h": 3,
    "daily_report": True,
    "report_hour": 21,
    "recon_report": True,
    "last_report_date": "",
    "default_expiry": 60,
    "priority": "signal",
    "manual_stop_losses": 2,
    "max_loss_streak": 0,
    "loss_block_hours": 24,
    "loss_block": None,
    "streak_since": {},
    "trade_bypass": {"focus": False, "channel_pause": False, "schedule": False, "loss_streak": False, "daily_limits": False, "volatility": False, "red_zone": False, "snapshot": False},
    "signal_tz": "Europe/Moscow",
    "virtual_start_balance": 50000.0,
    "virtual_payout": 85,
}

DEFAULT_CONFIG = {
    "plans": {
        "week": {"title": "Неделя", "days": 7, "price": 10.0},
        "month": {"title": "Месяц", "days": 30, "price": 30.0},
        "quarter": {"title": "3 месяца", "days": 90, "price": 75.0},
    },
    "trial_days": 3,
    "referral_days": 7,
    "trc20_wallet": "",
    "recommended": [
        {"kind": "youtube", "title": "Batman Trader", "link": "https://www.youtube.com/watch?v=XQe-oIb_KCY", "note": "Live-торговля Pocket Option"},
        {"kind": "youtube", "title": "Rolan Best Strategy", "link": "https://www.youtube.com/watch?v=h-cCgJXf-xs", "note": "Бесплатные сигналы"},
        {"kind": "youtube", "title": "Dasha Trade Live", "link": "https://www.youtube.com/watch?v=lmoBOyxtBH0", "note": "Сигналы Pocket Option"},
        {"kind": "youtube", "title": "Alejandro Fintch", "link": "https://www.youtube.com/watch?v=bb-JGkUhiCw", "note": "Эфиры с сигналами (исп.)"},
        {"kind": "youtube", "title": "Emma Mindfully Trader", "link": "https://www.youtube.com/watch?v=RzQSCaSG1c4", "note": "Сигналы, анализ"},
        {"kind": "youtube", "title": "Trader DanielFX", "link": "https://www.youtube.com/@trade_danielfx", "note": "Сигналы и аналитика"},
    ],
}


def now():
    return datetime.now(timezone.utc)


def iso(d=None):
    return (d or now()).isoformat()


async def get_settings(uid: str) -> dict:
    doc = await db.settings.find_one({"_id": uid}, {"_id": 0})
    if not doc:
        await db.settings.insert_one({"_id": uid, **DEFAULT_SETTINGS})
        return dict(DEFAULT_SETTINGS)
    return {**DEFAULT_SETTINGS, **doc}


async def update_settings(uid: str, fields: dict) -> None:
    await db.settings.update_one({"_id": uid}, {"$set": fields}, upsert=True)


async def get_config() -> dict:
    doc = await db.app_config.find_one({"_id": "main"}, {"_id": 0})
    return {**DEFAULT_CONFIG, **(doc or {})}


async def ensure_virtual_accounts(uid: str, reset: bool = False) -> None:
    s = await get_settings(uid)
    for st in STRATEGIES:
        if reset:
            await db.virtual_accounts.delete_one({"user_id": uid, "strategy": st})
        await db.virtual_accounts.update_one(
            {"user_id": uid, "strategy": st},
            {"$setOnInsert": {"user_id": uid, "strategy": st, "balance": s["virtual_start_balance"], "mg_step": 0}},
            upsert=True,
        )
