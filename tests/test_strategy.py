import unittest

import numpy as np
import pandas as pd

from bot.backtest import report, simulate
from bot.config import StrategyParams
from bot.strategy import plan_orders, target_weights

P = StrategyParams()


def synthetic(days=800, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2020-01-01", periods=days)
    drift = {"SPY": 0.0005, "QQQ": 0.0007, "IWM": 0.0002, "EFA": -0.0003, "VGK": -0.0002,
             "EWI": 0.0003, "EZU": -0.0001, "EWG": 0.0001,
             "GLD": 0.0001, "TLT": -0.0006, "BIL": 0.0001}
    data = {s: 100 * np.exp(np.cumsum(d + rng.normal(0, 0.01, days))) for s, d in drift.items()}
    return pd.DataFrame(data, index=idx)


class StrategyTest(unittest.TestCase):
    def test_weights_sum_to_one(self):
        w = target_weights(synthetic(), P)
        self.assertAlmostEqual(sum(w.values()), 1.0)
        self.assertLessEqual(len([s for s in w if s != P.defensive]), P.top_n)

    def test_all_falling_goes_defensive(self):
        idx = pd.bdate_range("2020-01-01", periods=300)
        falling = np.linspace(100, 50, 300)
        df = pd.DataFrame({s: falling for s in P.universe}, index=idx)
        df[P.defensive] = 100.0
        self.assertEqual(target_weights(df, P), {P.defensive: 1.0})

    def test_not_enough_history_goes_defensive(self):
        self.assertEqual(target_weights(synthetic(days=50), P), {P.defensive: 1.0})

    def test_plan_sells_before_buys(self):
        orders = plan_orders({"SPY": 0.5, "BIL": 0.5}, {"QQQ": 1000.0}, 1000.0, P)
        self.assertEqual(orders[0], ("QQQ", "sell_all", 1000.0))
        self.assertEqual({o[0] for o in orders[1:]}, {"SPY", "BIL"})
        self.assertTrue(all(o[1] == "buy" for o in orders[1:]))

    def test_small_differences_ignored(self):
        self.assertEqual(plan_orders({"SPY": 1.0}, {"SPY": 998.0}, 1000.0, P), [])

    def test_backtest_runs_without_lookahead(self):
        df = synthetic()
        curve = simulate(df, P)
        self.assertGreater(len(curve), 100)
        # Cambiare un prezzo FUTURO non deve cambiare il passato della curva.
        df2 = df.copy()
        df2.iloc[-1] *= 10
        pd.testing.assert_series_equal(simulate(df2, P).iloc[:-1], curve.iloc[:-1])
        self.assertIn("Strategia", report(df, P))



class StopTest(unittest.TestCase):
    def test_stop_price_and_peaks(self):
        from bot.strategy import stop_price, update_peaks
        self.assertEqual(stop_price(100.0, P), 90.0)
        peaks = update_peaks({"SPY": 110.0}, {"SPY": 105.0, "QQQ": 50.0, "BIL": 91.0}, P)
        self.assertEqual(peaks, {"SPY": 110.0, "QQQ": 50.0})  # il difensivo non ha stop

    def test_backtest_stop_limits_crash(self):
        from dataclasses import replace
        idx = pd.bdate_range("2020-01-01", periods=400)
        up = np.linspace(100, 200, 300)
        crash = np.linspace(200, 100, 100)  # -50% nel mese finale
        df = pd.DataFrame({s: np.r_[up, crash] for s in P.universe}, index=idx)
        df[P.defensive] = 100.0
        with_stop = simulate(df, P)
        no_stop = simulate(df, replace(P, stop_pct=None))
        self.assertGreater(with_stop.iloc[-1], no_stop.iloc[-1])


if __name__ == "__main__":
    unittest.main()
