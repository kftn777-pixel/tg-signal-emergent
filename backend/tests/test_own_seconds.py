import ast
import asyncio
import re
import sys
import types
from pathlib import Path


def extract(path, names, assignments=()):
    tree = ast.parse(Path(path).read_text())
    selected = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names:
            selected.append(node)
        elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in assignments for t in node.targets):
            selected.append(node)
    ns = {"re": re}
    exec(compile(ast.Module(body=selected, type_ignores=[]), path, "exec"), ns)
    return ns


def test_own_seconds_smoke(monkeypatch):
    own = extract(str(Path(__file__).resolve().parents[1] / "ownsig.py"), {"tf_label", "_text", "fire"})
    parser = extract(str(Path(__file__).resolve().parents[1] / "signal_parser.py"), {"expiry_from_text"}, {"_NUM", "_TOKEN", "_TOKEN_MULT", "_LOOSE", "_DELAY"})

    assert own["tf_label"](5) == "S5"
    assert own["tf_label"](30) == "S30"
    assert own["tf_label"](300) == "M5"
    assert own["_text"]("EURUSD_otc", "call", 5) == "EUR/USD OTC вверх S5"
    assert own["_text"]("EURUSD_otc", "put", 30) == "EUR/USD OTC вниз S30"
    assert parser["expiry_from_text"]("EUR/USD OTC вверх S30") == 30

    class FakeCollection:
        async def update_one(self, *args, **kwargs):
            return None

    class FakeDB:
        own_signals = FakeCollection()

    calls = []
    engine = types.ModuleType("engine")
    async def process_signal(uid, text, channel, extra=None):
        calls.append((uid, text, channel, extra))
    engine.process_signal = process_signal
    watch = types.ModuleType("watch")
    async def send_photo(uid, png, caption):
        calls.append((uid, caption, "telegram_photo", png))
    watch.send_photo = send_photo
    monkeypatch.setitem(sys.modules, "engine", engine)
    monkeypatch.setitem(sys.modules, "watch", watch)

    class Rules:
        @staticmethod
        def expiry_for(candles, rules):
            return 1

    own["fire"].__globals__.update({"asyncio": asyncio, "db": FakeDB(), "cr": Rules, "iso": lambda: "now",
                                    "candle_png": lambda title, candles: b"png", "_cid": lambda sid: f"own:{sid}",
                                    "_text": own["_text"]})

    asyncio.run(own["fire"]("u", {"id": "s", "name": "S30", "rules": {"direction": "call"}, "history": {}}, "EURUSD_otc", 30, [{"time": 1}], "winner"))
    assert calls[0][1] == "EUR/USD OTC вверх S30"
    assert calls[0][2] == "own:s"
    assert any(row[2] == "telegram_photo" and "ТФ S30" in row[1] for row in calls)
    print("OWN_SECONDS_OUTPUT_PASSED")
