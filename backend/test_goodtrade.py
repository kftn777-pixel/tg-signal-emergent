import unittest

from goodtrade import parse_table
from signal_parser import expiry_from_text

CARD = "Валютная пара | CHF/NOKOTC | Время: 14:30 | Направление: ⬇ Продажа | Экспирация: 5 мин | Перекрытие до 3x"


class GoodTradeTest(unittest.TestCase):
    def parse(self, text=CARD, **sig):
        return parse_table("GOODTRADE SIGNALS", text, sig, expiry_from_text)

    def test_telegram_table(self):
        from types import SimpleNamespace as N
        from tg_rich import message_text, is_table
        rows = [N(cells=[N(text=N(text=k)), N(text=N(texts=[N(text=v)]))])
                for k, v in [("Валютная пара", "BHD/CNY OTC"), ("Время", "08:00 МСК"),
                             ("Направление", "Покупка"), ("Экспирация", "1 минута"),
                             ("Перекрытие", "до 3x")]]
        msg = N(raw_text="", rich_message=N(blocks=[N(rows=rows)]))
        text = message_text(msg)
        self.assertTrue(is_table(text))
        self.assertEqual(self.parse(text), dict(is_signal=True, asset="BHDCNY", otc=True,
                         entry_time="08:00", direction="call", expiry_seconds=60))
        self.assertEqual(message_text(N(message="обычный текст")), "обычный текст")

    def test_table(self):
        self.assertEqual(self.parse(), dict(is_signal=True, asset="CHFNOK", otc=True,
                         entry_time="14:30", direction="put", expiry_seconds=300))

    def test_plain(self):
        raw = CARD.replace("|", "\n").replace("CHF/NOKOTC", "EURUSD").replace("⬇ Продажа", "↑").replace("5 мин", "M1")
        self.assertEqual(self.parse(raw), dict(is_signal=True, asset="EURUSD", otc=False,
                         entry_time="14:30", direction="call", expiry_seconds=60))

    def test_vision_excerpt(self):
        self.assertEqual(self.parse("CHF/NOK OTC продажа M5", image_excerpt=CARD), self.parse())

    def test_other(self):
        self.assertIsNone(parse_table("Other", CARD, {}, expiry_from_text))
        self.assertIsNone(self.parse("Начало сессии"))

    def test_reject(self):
        for text in [CARD.replace("14:30", "25:61"), CARD + " Отчёт", CARD + " Направление: вверх",
                     CARD.replace("⬇", "↑"), CARD.replace("5 мин", "0 сек")]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.parse(text)
        for sig in [dict(image_ambiguous=True), dict(image_direction="call"), dict(image_entry_time="14:31")]:
            with self.subTest(sig=sig), self.assertRaises(ValueError):
                self.parse(**sig)


if __name__ == "__main__":
    unittest.main()
