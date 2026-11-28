import unittest

import pandas as pd

from bot.config import StrategyParams
from bot.report import build_report
from tests.test_strategy import synthetic

P = StrategyParams()


class ReportTest(unittest.TestCase):
    def test_report_without_history(self):
        closes = synthetic(days=900)
        text = build_report(closes, pd.DataFrame(), pd.DataFrame(), P, "2023-06")
        for section in ("Il mercato", "Come sta andando", "Difetti", "Varianti", "compra e tieni SPY"):
            self.assertIn(section, text)

    def test_report_flags_lagging_and_drawdown(self):
        closes = synthetic(days=900)
        dates = closes.index[-120:]
        journal = pd.DataFrame({"date": dates.strftime("%Y-%m-%d"),
                                "equity": [100000 * (1 - 0.002 * i) for i in range(len(dates))]})
        trades = pd.DataFrame({"date": ["2023-01-03", "2023-02-01", "2023-02-01", "2023-03-01"],
                               "symbol": ["QQQ", "QQQ", "GLD", "GLD"],
                               "side": ["buy", "sell_all", "buy", "sell_all"], "usd": [1, 1, 1, 1]})
        text = build_report(closes, journal, trades, P)
        self.assertIn("Perdita dal picco oltre il 10%", text)
        self.assertIn("Entra ed esce troppo in fretta", text)

    def test_report_compares_bots_and_intraday(self):
        from tests.test_intraday import day_bars
        closes = synthetic(days=900)
        d = closes.index[-60:]
        bots = {"Mensile": (pd.Series(range(100, 160), index=d, dtype=float), 4),
                "Giornata, ogni 15 minuti": (pd.Series(dtype=float), 0)}
        bars = pd.concat([day_bars("2024-03-05", s, [100] * 6 + [101 + i * 0.05 for i in range(72)])
                          for s in ("SPY", "QQQ")])
        text = build_report(closes, pd.DataFrame(), pd.DataFrame(), P, "2024-03", bots, bars)
        self.assertIn("Confronto dei bot", text)
        self.assertIn("ancora nessun dato", text)
        self.assertIn("ogni 15 minuti", text)


if __name__ == "__main__":
    unittest.main()
