from llm_cfg import llm_key, model_for
import json
import logging
import os
import re
import time
import uuid
from collections import Counter

from emergentintegrations.llm.chat import ImageContent, LlmChat, UserMessage

log = logging.getLogger("video")

SYS = """You read a cropped screenshot of a trader's Pocket Option screen during a live stream.
List every trade that is currently OPEN (active, with a running countdown) that you can see.
Return ONLY JSON: {"balance": 1234.5, "chart": {"flips": 4, "swing": 0.35}, "trades": [{"asset": "EUR/USD", "otc": true, "direction": "call"|"put", "amount": 10, "seconds_left": 25, "open_price": 1.08345}]}
chart: the trading robot's price chart window on screen — flips = how many times the price line changed direction over the last ~30 visible candles/segments (integer); swing = typical height of those swings as a fraction of the chart's height (0..1). null if no chart is visible.
balance: the account balance shown on screen as a number, or null if not visible.
direction: call = up / higher / buy / green arrow up; put = down / lower / sell / red arrow down.
amount: stake as a number or null. seconds_left: remaining time in seconds or null. open_price: the trade's opening price if shown, else null. If nothing is open return {"trades": []}. Never guess unreadable assets."""

STD = [5, 10, 15, 30, 60, 120, 180, 300, 600, 900, 1800, 3600]
STATE: dict = {}


def std_expiry(left):
    if not isinstance(left, (int, float)) or left <= 0:
        return None
    return next((x for x in STD if x >= left), 3600)


async def read_frame(b64: str) -> list:
    return (await read_frame_full(b64))[0]


AHEAD_SYS = SYS + """
ALSO add "announced": text visible anywhere on screen (stream chat, captions, overlays, the trader's notes) that announces a FUTURE trade with a time,
e.g. «в 14:05 вверх на 1 минуту», "EUR/USD 14:05 CALL 1M". List them as {"text": "<the exact visible announcement text>"}; [] if none."""


async def _ask(b64: str, sys: str) -> dict:
    chat = LlmChat(api_key=llm_key(), session_id=f"video-{uuid.uuid4()}", system_message=sys) \
        .with_model(*model_for("gemini", "gemini-2.5-flash"))
    raw = await chat.send_message(UserMessage(text="Open trades on this screen?", file_contents=[ImageContent(image_base64=b64)]))
    m = re.search(r"\{.*\}", raw or "", re.S)
    return json.loads(m.group(0)) if m else {}


async def read_frame_ahead(b64: str):
    """Like read_frame_full plus on-screen announcements of future trades (texts)."""
    data = await _ask(b64, AHEAD_SYS)
    out, bal = _trades(data)
    ann = [str(a.get("text"))[:200] for a in (data.get("announced") or []) if isinstance(a, dict) and a.get("text")]
    return out, bal, ann


async def read_frame_full(b64: str):
    return _trades(await _ask(b64, SYS))


def _trades(data: dict):
    trades = data.get("trades") or []
    out = []
    for t in trades:
        a = re.sub(r"[^A-Z]", "", str(t.get("asset") or "").upper().replace("OTC", ""))
        if len(a) < 3 or t.get("direction") not in ("call", "put"):
            continue
        out.append({"asset": a, "otc": bool(t.get("otc")) or "OTC" in str(t.get("asset")).upper(), "direction": t["direction"],
                    "amount": t.get("amount"), "expiry": std_expiry(t.get("seconds_left")),
                    "left": t.get("seconds_left") if isinstance(t.get("seconds_left"), (int, float)) else None,
                    "open_price": t.get("open_price") if isinstance(t.get("open_price"), (int, float)) else None})
    ch = data.get("chart") if isinstance(data.get("chart"), dict) else None
    if ch:
        ch = {k: ch[k] for k in ("flips", "swing") if isinstance(ch.get(k), (int, float))} or None
        for t in out:
            t["chart"] = ch
    bal = data.get("balance")
    return out, (float(bal) if isinstance(bal, (int, float)) and bal > 0 else None)


def new_trades(uid: str, cid: str, trades: list) -> list:
    """Trades whose (asset, otc, direction) count grew since the previous frame; the first frame is only a baseline."""
    key = lambda t: (t["asset"], t["otc"], t["direction"])  # noqa: E731
    sig = Counter(key(t) for t in trades)
    st = STATE.setdefault((uid, cid), {})
    prev, prev_at, prev_amt = st.get("seen"), st.get("at", 0), st.get("amounts", {})
    amounts = {k: {t["amount"] for t in trades if key(t) == k and t["amount"]} for k in sig}
    st.update(seen=sig, amounts=amounts, at=time.time(), open=len(trades), frames=st.get("frames", 0) + 1, detections=st.get("detections", 0))
    if prev is None or time.time() - prev_at > 120:
        return []
    fresh = []
    for k, n in sig.items():
        same = [t for t in trades if key(t) == k]
        if n > prev.get(k, 0):
            fresh += same[-(n - prev.get(k, 0)):]
        elif prev_amt.get(k) and amounts[k] and not amounts[k] & prev_amt[k]:
            fresh += [t for t in same if t["amount"] in amounts[k]][:1]
    STATE[(uid, cid)]["detections"] += len(fresh)
    return fresh


def is_overlap(uid: str, cid: str, amount) -> bool:
    """Stake clearly bigger than the trader's previous one within 5 minutes = martingale overlap."""
    st = STATE.setdefault((uid, cid), {})
    prev, at = st.get("last_amt"), st.get("last_amt_at", 0)
    if isinstance(amount, (int, float)) and amount > 0:
        st.update(last_amt=amount, last_amt_at=time.time())
        return bool(prev) and time.time() - at < 300 and amount >= prev * 1.5
    return False


def state(uid: str, cid: str) -> dict:
    st = STATE.get((uid, cid)) or {}
    return {"frames": st.get("frames", 0), "detections": st.get("detections", 0), "open": st.get("open", 0)}
