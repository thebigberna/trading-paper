import unittest
from dataclasses import replace

import numpy as np
import pandas as pd

from bot.alpaca import norm_symbol as to_order_symbol
from bot.volatile import PARAMS, backtest_text, plan, simulate, target_weights


def crypto_closes(days=300, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2022-01-01", periods=days, freq="D")
    return pd.DataFrame({s: 100 * np.exp(np.cumsum(d + rng.normal(0, 0.04, days)))
                         for s, d in {"BTC/USD": 0.002, "ETH/USD": 0.001, "SOL/USD": -0.001}.items()}, index=idx)


class VolatileTest(unittest.TestCase):
    def test_weights_pick_at_most_two_trending(self):
        c = crypto_closes()
        w = target_weights(c, c.iloc[-1].to_dict(), PARAMS)
        self.assertLessEqual(len(w), 2)
        self.assertTrue(all(v == 0.5 for v in w.values()))

    def test_falling_means_cash_and_cooldown_excludes(self):
        idx = pd.date_range("2022-01-01", periods=60, freq="D")
        down = pd.DataFrame({s: np.linspace(100, 50, 60) for s in PARAMS.symbols}, index=idx)
        self.assertEqual(target_weights(down, down.iloc[-1].to_dict(), PARAMS), {})
        up = pd.DataFrame({s: np.linspace(50, 100, 60) for s in PARAMS.symbols}, index=idx)
        w = target_weights(up, up.iloc[-1].to_dict(), PARAMS, exclude=["BTC/USD"])
        self.assertNotIn("BTC/USD", w)

    def test_band_avoids_small_rebalances(self):
        self.assertEqual(plan({"BTC/USD": 0.5}, {"BTC/USD": 480.0}, 1000.0, PARAMS), [])
        orders = plan({"ETH/USD": 0.5}, {"BTC/USD": 500.0}, 1000.0, PARAMS)
        self.assertEqual(orders[0], ("BTC/USD", "sell_all", 500.0))
        self.assertEqual(orders[1], ("ETH/USD", "buy", 500.0))

    def test_stop_limits_crash(self):
        idx = pd.date_range("2022-01-01", periods=120, freq="D")
        path = np.r_[np.linspace(100, 200, 80), np.linspace(200, 60, 40)]
        c = pd.DataFrame({s: path for s in PARAMS.symbols}, index=idx)
        with_stop, no_stop = simulate(c, PARAMS), simulate(c, replace(PARAMS, stop_pct=None))
        self.assertGreaterEqual(with_stop.iloc[-1], no_stop.iloc[-1])
        self.assertEqual(with_stop.iloc[-1], with_stop.iloc[-10])  # dopo il crollo è in liquidità
        self.assertGreater(with_stop.iloc[-1], 5000 * 0.9 * 2 * 0.8)  # ha tenuto gran parte del guadagno

    def test_symbols_and_report(self):
        self.assertEqual(to_order_symbol("BTCUSD"), "BTC/USD")
        self.assertIn("compra e tieni BTC/USD", backtest_text(crypto_closes(), None))


if __name__ == "__main__":
    unittest.main()
