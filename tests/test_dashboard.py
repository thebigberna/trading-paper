import tempfile
import unittest
from pathlib import Path

import pandas as pd

from bot.dashboard import build, growth_index


class DashboardTest(unittest.TestCase):
    def test_empty_data(self):
        with tempfile.TemporaryDirectory() as d:
            page = build(Path(d))
        self.assertIn("Ancora nessun dato", page)
        self.assertIn("Nessuna operazione ancora", page)

    def test_growth_ignores_topups_and_restarts(self):
        j = pd.DataFrame({"date": ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"],
                          "value": [10000, 11000, 16000, 5000, 5500],
                          "flow": [10000, 0, 5000, 0, 0],      # ricarica di 5.000 il 3
                          "segment": [1, 1, 1, 2, 2]})          # ripartenza il 4
        g = growth_index(j)
        self.assertAlmostEqual(g.iloc[1], 1.10)
        self.assertAlmostEqual(g.iloc[2], 1.10)        # la ricarica non è un guadagno
        self.assertAlmostEqual(g.iloc[3], 1.10)        # la ripartenza non è una perdita
        self.assertAlmostEqual(g.iloc[4], 1.21)

    def test_with_data(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "mensile").mkdir()
            (d / "mensile" / "journal.csv").write_text(
                'date,value,flow,segment,positions,note,spy\n'
                '2026-12-01,40000,40000,1,"{""SPY"": 20000}",x,600\n'
                '2026-12-02,40400,0,1,"{""SPY"": 20400}",x,606\n')
            (d / "mensile" / "trades.csv").write_text(
                "time,symbol,side,qty,price,usd,kind,order_id\n2026-12-01T15:01:00,SPY,buy,33.3,600,20000,buy,a\n")
            (d / "volatile").mkdir()
            (d / "volatile" / "trades.csv").write_text(
                "time,symbol,side,qty,price,usd,kind,order_id\n2026-12-02T08:07:00,SOL/USD,sell,2,150,300,stop,b\n")
            page = build(Path(d))
        self.assertIn("+1.0%", page)
        self.assertIn("<polyline", page)
        self.assertIn("Compra e tieni SPY", page)
        self.assertIn("stop scattato", page)
        self.assertIn("Momentum (esempio Lumibot)", page)


if __name__ == "__main__":
    unittest.main()
