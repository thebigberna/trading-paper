import unittest
from datetime import time as dtime

import numpy as np
import pandas as pd

from bot.intraday import PROFILES, check_times, intraday_table, opening_range, simulate_intraday

NY = "America/New_York"


def day_bars(day, sym, path):
    """Barre a 5 minuti dalle 9:30 con chiusure date da `path`."""
    times = pd.date_range(f"{day} 09:30", periods=len(path), freq="5min", tz=NY)
    close = np.array(path, dtype=float)
    open_ = np.r_[close[0], close[:-1]]
    return pd.DataFrame({"time": times.tz_convert("UTC"), "symbol": sym, "open": open_,
                         "high": np.maximum(open_, close) + 0.05, "low": np.minimum(open_, close) - 0.05,
                         "close": close})


class IntradayTest(unittest.TestCase):
    def test_opening_range(self):
        g = day_bars("2024-03-05", "SPY", [100, 101, 99, 100, 100.5, 100, 102, 103])
        g["time"] = g["time"].dt.tz_convert(NY)
        high, low = opening_range(g, PROFILES["15m"])
        self.assertAlmostEqual(high, 101.05)
        self.assertAlmostEqual(low, 98.95)
        self.assertIsNone(opening_range(g.iloc[:3], PROFILES["15m"]))

    def test_check_times_respect_market_hours(self):
        day = pd.Timestamp("2024-03-05", tz=NY)
        hourly = check_times(day, PROFILES["1h"])
        self.assertTrue(all(dtime(9, 30) <= t.time() < dtime(16, 0) for t in hourly))
        self.assertEqual(hourly[0].time(), dtime(9, 40))
        self.assertGreater(len(check_times(day, PROFILES["15m"])), len(hourly))

    def test_breakout_then_closeout_wins(self):
        path = [100] * 6 + list(np.linspace(100.5, 110, 72))  # sale tutto il giorno
        trades, curve = simulate_intraday(day_bars("2024-03-05", "SPY", path), PROFILES["15m"])
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades.iloc[0]["reason"], "chiusura")
        self.assertGreater(curve.iloc[-1], 10000)

    def test_breakout_then_stop_loses_little(self):
        path = [100] * 6 + [101.5] * 6 + list(np.linspace(101, 90, 66))  # rompe e poi crolla
        trades, curve = simulate_intraday(day_bars("2024-03-05", "SPY", path), PROFILES["15m"])
        self.assertEqual(trades.iloc[0]["reason"], "stop")
        self.assertLess(trades.iloc[0]["exit"], trades.iloc[0]["entry"])
        self.assertGreater(curve.iloc[-1], 10000 * 0.97)  # lo stop limita la perdita

    def test_no_breakout_no_trade(self):
        trades, curve = simulate_intraday(day_bars("2024-03-05", "SPY", [100] * 78), PROFILES["15m"])
        self.assertEqual(len(trades), 0)
        self.assertEqual(curve.iloc[-1], 10000)

    def test_table(self):
        bars = pd.concat([day_bars("2024-03-05", s, [100] * 6 + list(np.linspace(100.5, 105, 72)))
                          for s in ("SPY", "QQQ")])
        self.assertIn("ogni ora", intraday_table(bars))


if __name__ == "__main__":
    unittest.main()
