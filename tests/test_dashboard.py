import tempfile
import unittest
from pathlib import Path

from bot.dashboard import build


class DashboardTest(unittest.TestCase):
    def test_empty_data(self):
        with tempfile.TemporaryDirectory() as d:
            page = build(Path(d))
        self.assertIn("Ancora nessun dato", page)
        self.assertIn("Nessuna operazione ancora", page)

    def test_with_data(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "journal.csv").write_text(
                'date,equity,cash,positions,action,spy\n'
                '2026-12-01,100000,0,"{""SPY"": 50000}",x,600\n'
                '2026-12-02,101000,0,"{""SPY"": 51000}",x,606\n')
            (d / "trades.csv").write_text("date,symbol,side,usd,order_id\n2026-12-01,SPY,buy,50000,a\n")
            (d / "intraday-15m").mkdir()
            (d / "intraday-15m" / "trades.csv").write_text("date,symbol,side,qty,price,note\n2026-12-02,QQQ,buy,2,500,x\n")
            page = build(Path(d))
        self.assertIn("+1.0%", page)
        self.assertIn("<polyline", page)
        self.assertIn("Compra e tieni SPY", page)
        self.assertIn("2 quote", page)


if __name__ == "__main__":
    unittest.main()
