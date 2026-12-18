import unittest
from zoneinfo import ZoneInfo
from session_table import compare, reconstruct, render, sessions, stamp

TZ = ZoneInfo("Europe/Moscow")
def msg(i, time, text):
    return dict(id=str(i), received_at="2026-12-18T"+time+"+03:00", text=text)

def order(i, time, **kw):
    return dict(dict(signal_id=str(i), opened_at="2026-12-18T"+time+"+03:00",
                     asset="EURUSD_otc", account="demo", status="closed", direction="call", result="win", profit=8), **kw)

class Comparison(unittest.TestCase):
    def setUp(self):
        self.batch = [msg(0, "07:59:10", "EUR/USD OTC"), msg(1, "08:00:02", "08:00 открыл покупку"),
                      msg(2, "08:01:01", "08:01 перекрытие продажа")]
        self.t = reconstruct(self.batch, TZ)

    def test_times(self):
        rows = compare(self.t, [order(1,"08:00:01.5"),order(2,"08:01:04",overlap=True,direction="put")], {"2":1})
        out = render("Test", rows,TZ, self.t[0]["ts"], self.t[-1]["ts"])
        self.assertIn("08:01:04↓П1",out[0])
        self.assertIn("+1.5",out[0])
        self.assertIn("+4.0",out[0])

    def test_missed_and_extra(self):
        rows = compare(self.t,[order(None,"08:00:02",asset="USDJPY",signal_id=None)],{})
        self.assertEqual(len(rows),3)
        self.assertFalse(any(t and o for t,o,_ in rows))

    def test_failed(self):
        rows = compare(self.t,[order(1,"08:00:02",status="skipped",error="лимит")],{})
        self.assertIsNone(rows[0][1])
        self.assertEqual(rows[0][0]["why"],"лимит")

    def test_boundary(self):
        msgs = self.batch+[msg(3,"08:04:00","конец сессии"),msg(4,"08:06:00","старт")]
        self.assertEqual([done for _,done in sessions(msgs,stamp(msgs[-1]["received_at"])+70)],[True,False])
        self.assertTrue(sessions(msgs,stamp(msgs[-1]["received_at"])+2500)[-1][1])

    def test_pages(self):
        rows = compare(self.t, [], {})*45
        parts = render("Test",rows,TZ,0,600)
        self.assertTrue(all(len(p.encode("utf-16-le"))//2 < 4096 for p in parts))
        self.assertIn("#90 ",parts[-2])
        self.assertTrue(all("Трейдер" in p for p in parts[:-1]))

    def test_reverse(self):
        rows = compare(self.t,[order(1,"08:00:02",direction="put",account="real")],{})
        self.assertIn("против сигнала", render("Test",rows,TZ,0,600)[0])

    def test_exit(self):
        ts = self.t[0]["ts"]
        rows = compare(self.t,[order(1,"08:00:02",broker_entry=ts+1.5,broker_exit=ts+63.2)],{})
        page = render("Test", rows,TZ,0,600)[0]
        self.assertIn("08:01:03",page)
        self.assertIn("+3.2",page)
        self.assertIn("+1.5",page)

    def test_mem(self):
        from session_learning import study, vocabulary
        sample = study([dict(id="1", text="ракета вверх")], self.t)
        self.assertEqual(vocabulary([sample]*2),{})
        self.assertEqual(vocabulary([sample]*3),{"ракета":"call"})
        self.assertEqual(vocabulary([sample]*3+[{"terms":{"ракета":{"put":1}}}]),{})
        self.assertFalse(study([dict(id="1", text="если ракета вверх")], self.t)["terms"])

    def test_broker_times(self):
        from trade_reconcile import broker_times
        ts = self.t[0]["ts"]
        order_data = order(1, "08:00:00", expiry=60)
        self.assertEqual(broker_times({"openTimestamp":ts*1000,"closeTimestamp":ts+60},order_data),
                         {"broker_entry":ts,"broker_exit":ts+60})
        self.assertEqual(broker_times({"openTimestamp":"bad","closeTimestamp":ts-2},order_data),{})

    def test_separate_accounts(self):
        rows = compare(self.t,[order(1,"08:00:02"), order(1,"08:00:03", account="real",profit=-4)],{})
        summary = render("Test",rows,TZ,0,600)[-1]
        self.assertIn("DEMO", summary)
        self.assertIn("REAL", summary)
        self.assertIn("+8.00",summary)
        self.assertIn("-4.00",summary)
