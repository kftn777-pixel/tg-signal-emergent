# Unit tests for signal_parser.expiry_from_text (deterministic expiry regex)
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pytest
from signal_parser import expiry_from_text, quick_parse

CASES = [
    ("ETH/USD ⬆️ ВВЕРХ 3 мин", 180), ("EUR/USD OTC M5 PUT", 300), ("30 сек вниз BTC/USD", 30),
    ("S30 EURUSD call", 30), ("1ч GBPUSD", 3600), ("5m AUDCAD up", 300), ("GBP/JPY вверх", None),
    ("Перекрытие x2 на 2 минуты", 120), ("Перекрытие x3", None), ("M15 EURJPY", 900), ("H1 EURUSD", 3600),
    ("EUR/USD вход в 14:05 вверх", None), ("EURUSD 1 min put", 60), ("EURUSD 5 минут вверх", 300),
    ("EURUSD 2 мин. вниз", 120), ("EURUSD М5 вверх", 300), ("Перекрытие х2 3м", 180),
    ("EURUSD вверх 5 сигналов подряд", None), ("EURUSD x2.2 вверх", None),
    # iteration_6: compound / decimals / entry delays
    ("EURUSD 2 мин 30 сек", 150), ("Цена 1.08 м", None), ("EURUSD M1 вход через 30 сек", 60),
    ("EURUSD 1 мин, вход через 30 сек", 60), ("Перекрытие x2 на 5 минут", 300), ("EURUSD 5m", 300),
    ("EURUSD вверх", None), ("1ч", 3600), ("S30", 30), ("M5", 300), ("30 сек", 30), ("3 мин", 180),
    ("EURUSD вход в 14:05 на 3 мин", 180), ("EURUSD 1:30 м", None),
]


@pytest.mark.parametrize("text,exp", CASES)
def test_expiry(text, exp):
    assert expiry_from_text(text) == exp


def test_goodtrade_signal_card():
    text = """GOODTRADE СИГНАЛЫ
Торговый сигнал
Валютная пара CHF/NOK OTC
Время 08:23 МСК
Направление покупка
Экспирация 1 минута
Перекрытие до 3x"""
    assert quick_parse(text) == {
        "is_signal": True,
        "asset": "CHFNOK",
        "otc": True,
        "direction": "call",
        "expiry_seconds": 60,
        "entry_time": "08:23",
    }


def test_overlap_command_is_not_base_signal():
    assert quick_parse("Перекрытие x2 на 2 минуты") is None
