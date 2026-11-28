import unittest

import numpy as np
import pandas as pd

from bot.momentum import PARAMS, best_asset, simulate


class MomentumTest(unittest.TestCase):
    def test_best_and_keep_on_tie(self):
        idx = pd.bdate_range("2024-01-01", periods=5)
        c = pd.DataFrame({"SPY": [100] * 5, "VEU": [50] * 5, "AGG": [90] * 5}, index=idx, dtype=float)
        self.assertEqual(best_asset(c, {"SPY": 101, "VEU": 52, "AGG": 90}, "", PARAMS), "VEU")
        self.assertEqual(best_asset(c, {"SPY": 102, "VEU": 51, "AGG": 90}, "SPY", PARAMS), "SPY")

    def test_simulation_whole_shares_and_follows_winner(self):
        idx = pd.bdate_range("2024-01-01", periods=60)
        c = pd.DataFrame({"SPY": np.linspace(100, 130, 60), "VEU": [50.0] * 60, "AGG": [90.0] * 60}, index=idx)
        curve = simulate(c)
        self.assertGreater(curve.iloc[-1], PARAMS.budget_usd * 1.2)


if __name__ == "__main__":
    unittest.main()
