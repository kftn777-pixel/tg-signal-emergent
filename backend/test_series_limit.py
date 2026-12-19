import ast, asyncio, unittest
from pathlib import Path
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

source = (Path(__file__).parent / "engine.py").read_text()
tree = ast.parse(source)
tree.body = [f for f in tree.body if getattr(f, "name", "") in {
    "next_mg_step", "series_size", "signal_depth_limit", "consecutive_losses", "series_guard", "block_active"}]
exec(compile(tree, "engine.py", "exec"))
now = datetime.now
iso = lambda t=None: (t or now()).isoformat()
bypass = lambda s, key: False
db = MagicMock()
get_settings = AsyncMock(return_value={})
update_settings = AsyncMock()
send_tg = AsyncMock()

class SeriesTests(unittest.TestCase):
    def test_limit(self):
        settings = dict(strategy="martingale", mg_max_steps=3, max_overlaps=2)
        ctx = dict(channel_id=7, channel="A")
        rows = []
        cursor = db.trades.find.return_value.sort.return_value
        step = 0
        for i in range(6):
            self.assertEqual(step, i % 3)
            step = next_mg_step(step, "loss", 3)
            rows.insert(0, dict(result="loss", series_size=3))
            cursor.to_list = AsyncMock(return_value=rows)
            self.assertEqual(asyncio.run(series_guard("u", ctx, settings, None, "demo")), i == 5)
        self.assertEqual(step, 0)
        self.assertEqual(update_settings.call_args.args[1]["loss_block"]["n"], 6)
        query = db.trades.find.call_args.args[0]
        self.assertEqual((query["channel_id"],query["account"],query["kind"]), (7,"demo","pocket"))
        rows[2] = dict(result="win", series_size=3)
        self.assertFalse(asyncio.run(series_guard("u", ctx, settings, None, "demo")))
        self.assertEqual(next_mg_step(2,"draw",3),2)
        self.assertEqual(next_mg_step(2,"win",3),0)
        self.assertEqual(series_size(settings,dict(mg_own=True,mg_steps=4)),4)
        self.assertEqual(signal_depth_limit(settings,None),2)
        self.assertEqual(series_size(dict(strategy="fixed"),None),0)

if __name__ == "__main__":
    unittest.main()
