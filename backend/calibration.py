"""Price/time calibration of our feed against the broker's deal feed and the trader's entries — suggestion only, never applied.

Evidence 01.01.2027 (docs/EXACT_COPY.md): the broker settles on its own deal feed (DEMO EURGBP_otc +0.0040…+0.0057 above our
stream, REAL BHDCNY_otc ≈ +0.0035) whose minute direction agrees with our stream only ≈ 50%; a constant offset therefore cannot
make our candle read match the trader, so nothing here changes an entry, a price or a user setting. The numbers are shown in the
post-session exactness lines and in GET /api/trader-match so the gap is visible.
"""
from datetime import datetime
from statistics import median

MIN_N = 5


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def deal_offsets(trades: list) -> dict:
    """{asset: [broker deal open − our stream open at the same send]} from PO rows that stored both prices (oldest first)."""
    out: dict = {}
    for t in sorted(trades, key=lambda r: r.get("opened_at") or ""):
        if t.get("kind") != "pocket":
            continue
        po, st = _f(t.get("po_open_price")), _f(t.get("stream_open_price"))
        if po is None or st is None:
            continue
        out.setdefault(t.get("asset") or "?", []).append(round(po - st, 6))
    return out


def rolling_median(values: list, n: int = 50):
    vals = [v for v in values if v is not None][-n:]
    return round(median(vals), 6) if vals else None


def mad(values: list):
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    m = median(vals)
    return round(median(abs(v - m) for v in vals), 6)


def entry_seconds(t: dict):
    """Our entry relative to the candle boundary (s, negative = before it): the broker send time for PO rows, else opened_at."""
    if t.get("sent_at") and t.get("s_before_close") is not None:
        return round(-float(t["s_before_close"]), 3)
    if not t.get("opened_at"):
        return None
    ts = datetime.fromisoformat(t["opened_at"]).timestamp()
    sec = ts % 60
    return round(sec - 60 if sec > 30 else sec, 3)


def suggest(trades: list, n: int = 50) -> dict:
    """Rolling medians over the last n rows: price offset per pair (+ spread), our entry second, broker ack lag. stable = enough
    rows and the spread (MAD) small against the offset — only then would an offset mean anything; it is still not applied."""
    offs = deal_offsets(trades)
    pairs = {}
    for a, v in offs.items():
        m, d = rolling_median(v, n), mad(v[-n:])
        pairs[a] = {"median": m, "mad": d, "n": len(v[-n:]), "stable": len(v[-n:]) >= MIN_N and m is not None and d is not None and d <= 0.2 * abs(m)}
    entry = [entry_seconds(t) for t in trades if t.get("kind") in ("pocket", "virtual")]
    ack = [_f(t.get("ack_s")) for t in trades if t.get("kind") == "pocket"]
    return {"deal_minus_stream": pairs, "entry_s": rolling_median(entry, n), "ack_s": rolling_median(ack, n),
            "n_entry": len([x for x in entry if x is not None][-n:]), "applied": False}
