"""Read Telegram RichText and PageBlockTable without following links or downloading media."""
import re


def _read(x, depth=0):
    if depth > 16 or x is None:
        return ""
    if isinstance(x, str):
        return x
    if isinstance(x, (list, tuple)):
        return "".join(_read(v, depth+1) for v in x)
    for key in ("text", "texts", "blocks", "items"):
        child = getattr(x, key, None)
        if child is not None:
            return _read(child, depth+1)
    return ""


def extract(message):
    rich = getattr(message, "rich_message", None)
    lines = []
    for block in getattr(rich, "blocks", None) or []:
        rows = getattr(block, "rows", None)
        if rows is None:
            lines.append(_read(block))
        else:
            lines.append(_read(getattr(block, "title", None)))
            for row in rows:
                lines.append(" | ".join(_read(cell).strip() for cell in row.cells))
    return "\n".join(line for line in lines if line.strip())


def is_table(text):
    return bool(re.search(r"валютная\s+пара", text, re.I) and re.search(r"направление", text, re.I))


def message_text(m):
    plain = getattr(m, "raw_text", None) or getattr(m, "message", None) or ""
    rich = extract(m)
    return "\n".join(dict.fromkeys(t for t in (plain, rich) if t))


def describe(m):
    rich = getattr(m, "rich_message", None)
    media = getattr(m, "media", None)
    return {"rich": rich is not None, "supports_rich": hasattr(m, "rich_message"),
            "blocks": [type(b).__name__ for b in (getattr(rich, "blocks", None) or [])][:24],
            "media_type": type(media).__name__ if media else None,
            "album": bool(getattr(m, "grouped_id", None)),
            "plain": bool(getattr(m, "raw_text", None) or getattr(m, "message", None))}
