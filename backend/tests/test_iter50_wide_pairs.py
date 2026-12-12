# Iter50: wide pair recognition in the deterministic fast path (no-slash, indices, #stocks)
import os, sys, types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
if "emergentintegrations" not in sys.modules:
    _fake = types.ModuleType("emergentintegrations")
    _fake_llm = types.ModuleType("emergentintegrations.llm")
    _fake_chat = types.ModuleType("emergentintegrations.llm.chat")
    class LlmChat: pass
    class UserMessage:
        def __init__(self, **kw): pass
    class ImageContent:
        def __init__(self, **kw): pass
    _fake_chat.LlmChat, _fake_chat.UserMessage, _fake_chat.ImageContent = LlmChat, UserMessage, ImageContent
    sys.modules["emergentintegrations"] = _fake
    sys.modules["emergentintegrations.llm"] = _fake_llm
    sys.modules["emergentintegrations.llm.chat"] = _fake_chat
if "llm_cfg" not in sys.modules or not hasattr(sys.modules.get("llm_cfg"), "llm_key"):
    _lc = types.ModuleType("llm_cfg")
    _lc.llm_key = lambda: "x"
    _lc.stt_key = lambda: "x"
    _lc.model_for = lambda *a, **k: "m"
    sys.modules["llm_cfg"] = _lc

import pytest
from signal_parser import quick_parse, wide_pair


@pytest.mark.parametrize("text,asset,direction", [
    ("EUR/USD OTC 🔼\nM1\nвход 14:05", "EURUSD", "call"),
    ("GBP/JPY 5 мин ВНИЗ", "GBPJPY", "put"),
    ("BTC/USD M5 ⬇️ вход 09:12", "BTCUSD", "put"),
    ("валютная пара: AUD/CAD\nнаправление: вниз\nэкспирация: 1 мин\nвход: 13:45", "AUDCAD", "put"),
    ("вход в 14:05 EUR/GBP вверх", "EURGBP", "call"),
    ("#AAPL call 15:30", "AAPL", "call"),
    (" EURUSD  OTC  вверх M1 ", "EURUSD", "call"),
    ("US30 OTC 🔼 M15 вход 22:00", "US30", "call"),
    ("DAX30 вниз M1", "DAX30", "put"),
    ("USD/BRL вниз M1", "USDBRL", "put"),
])
def test_signal_parsed(text, asset, direction):
    r = quick_parse(text)
    assert r and r["is_signal"] is True
    assert r["asset"] == asset
    assert r["direction"] == direction


@pytest.mark.parametrize("text", [
    "Итоги дня: 8 WIN 2 LOSS",
    "перекрываем EUR/USD x2",
    "Привет, подписчики!",
    "ежедневный отчёт 8 win 2 loss",
])
def test_noise_ignored(text):
    assert quick_parse(text) is None


def test_wide_pair_requires_direction():
    # index alone without any direction word should still resolve as an asset name
    assert wide_pair("US30") == "US30"
    assert wide_pair(" EURUSD  OTC  вверх M1 ") == "EURUSD"
