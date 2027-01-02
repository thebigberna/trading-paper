"""Prove da capo a fondo dei bot sul broker finto: gli errori visti sul conto a dicembre 2026."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import pandas as pd

import bot.intraday as intraday
import bot.ledger as ledger
import bot.momentum as momentum
import bot.run as monthly
import bot.volatile as volatile
from bot.config import ALLOCATIONS
from bot.ledger import Ledger
from bot.orders import buy
from tests.fake_broker import FakeBroker, flat_closes

NY = ZoneInfo("America/New_York")


class BotTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.start(mock.patch.object(ledger, "DATA", self.data))
        self.start(mock.patch("time.sleep", side_effect=lambda s: self.api.sleep(s)))
        self.start(mock.patch("bot.config.load_credentials"))
        self.start(mock.patch.object(monthly, "load_credentials"))
        self.start(mock.patch("bot.alpaca.Alpaca", side_effect=lambda c: self.api))
        self.start(mock.patch.object(monthly, "Alpaca", side_effect=lambda c: self.api))
        self.start(mock.patch("builtins.print"))

    def start(self, patch):
        patch.start()
        self.addCleanup(patch.stop)

    def state(self, bot, value=None):
        path = self.data / bot / "state.json"
        if value is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value))
        return json.loads(path.read_text())

    def funded(self, bot, cash, **holdings):
        """Sottoconto già avviato, con posizioni presenti anche sul conto."""
        L = Ledger(bot=bot, allocation=ALLOCATIONS[bot], cash=cash, holdings=dict(holdings), created="2026-01-01T00:00:00+00:00")
        L.save()
        for s, q in holdings.items():
            self.api.positions[s] = self.api.positions.get(s, 0) + q
        return L


class SharedAccountTest(BotTest):
    def setUp(self):
        super().setUp()
        self.api = FakeBroker({"SPY": 500.0, "SOL/USD": 60.0})

    def test_buy_works_while_another_bot_has_a_stop(self):
        a, b = self.funded("giornata-15m", 5000, SPY=7.0), self.funded("giornata-1h", 10000)
        self.api.submit("SPY", "sell", a.client_id("stop", "SPY"), qty=7.0, type="stop", stop_price=490.0, tif="gtc")
        self.assertIsNotNone(buy(self.api, b, "SPY", qty=8))
        self.assertEqual(b.holdings["SPY"], 8)
        self.assertEqual(self.api.open_stops(), [("giornata-15m-stop-SPY", 7.0, 490.0)])
        self.api.move("SPY", 489.0)  # lo stop rimesso appartiene ancora al suo bot
        a.apply_fills(self.api)
        b.apply_fills(self.api)
        self.assertEqual(a.held(), [])
        self.assertEqual(b.holdings["SPY"], 8)

    def test_stop_is_restored_even_if_the_buy_is_rejected(self):
        a, b = self.funded("mensile", 5000, SPY=7.5), self.funded("momentum", 10000)
        self.api.submit("SPY", "sell", a.client_id("stop", "SPY"), qty=7.5, type="stop", stop_price=450.0)
        self.api.reject = lambda o: o["side"] == "buy"
        self.assertIsNone(buy(self.api, b, "SPY", qty=8))
        self.assertEqual(self.api.open_stops(), [("mensile-stop-SPY", 7.5, 450.0)])

    def test_stop_is_not_restored_if_its_bot_sold_meanwhile(self):
        a, b = self.funded("giornata-15m", 5000, SPY=7.0), self.funded("momentum", 10000)
        self.api.positions["SPY"] += 50  # quote di un terzo bot: lo stop passerebbe, ma venderebbe le sue
        self.api.submit("SPY", "sell", a.client_id("stop", "SPY"), qty=7.0, type="stop", stop_price=490.0)
        submit = self.api.submit

        def racing(symbol, side, client_id, **kw):
            o = submit(symbol, side, client_id, **kw)
            if side == "buy":
                submit("SPY", "sell", a.client_id("close", "SPY"), qty=7.0)
            return o
        self.api.submit = racing
        buy(self.api, b, "SPY", qty=8)
        self.assertEqual(self.api.open_stops(), [])

    def test_price_below_paused_stop_sells_at_once(self):
        a, b = self.funded("mensile", 5000, SPY=7.5), self.funded("momentum", 10000)
        self.api.submit("SPY", "sell", a.client_id("stop", "SPY"), qty=7.5, type="stop", stop_price=450.0)
        submit = self.api.submit

        def falling(symbol, side, client_id, **kw):
            o = submit(symbol, side, client_id, **kw)
            if side == "buy":
                self.api.prices["SPY"] = 440.0
            return o
        self.api.submit = falling
        buy(self.api, b, "SPY", qty=8)
        a.apply_fills(self.api)
        self.assertEqual(a.held(), [])
        self.assertAlmostEqual(self.api.positions["SPY"], 8)

    def test_crypto_fee_is_not_a_reset(self):
        L = self.funded("volatile", 5000)
        buy(self.api, L, "SOL/USD", notional=2400, tif="gtc")
        self.assertFalse(L.check_consistency(self.api, self.api.account()))
        self.assertAlmostEqual(L.holdings["SOL/USD"], self.api.positions["SOL/USD"])
        self.api.submit("SOL/USD", "sell", L.client_id("sell", "SOL/USD"), qty=L.holdings["SOL/USD"])
        L.apply_fills(self.api)
        self.assertAlmostEqual(L.cash, 5000 - 2400 + 2400 * 0.9975 ** 2)

    def test_stop_sent_before_a_long_weekend_is_found(self):
        L = self.funded("mensile", 1000, SPY=10.0)
        self.api.submit("SPY", "sell", L.client_id("stop", "SPY"), qty=10.0, type="stop", stop_price=450.0)
        self.api.move("SPY", 449.0)
        self.api.all_orders[0]["submitted_at"] = (datetime.now(timezone.utc) - timedelta(days=4)).isoformat()
        L.apply_fills(self.api)
        self.assertFalse(L.check_consistency(self.api, self.api.account()))
        self.assertAlmostEqual(L.cash, 1000 + 4490)

    def test_trades_are_written_once_and_only_on_save(self):
        L = self.funded("giornata-1h", 10000)
        self.api.submit("SPY", "buy", L.client_id("buy", "SPY"), qty=2)
        L.apply_fills(self.api)  # il bot si ferma qui: niente save()
        self.assertFalse((L.folder / "trades.csv").exists())
        L = Ledger.load("giornata-1h")
        L.apply_fills(self.api)
        L.save()
        L.save()
        rows = (L.folder / "trades.csv").read_text().splitlines()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1].split(",")[6], "buy")


class IntradayRunTest(BotTest):
    LOW, HIGH = 498.0, 502.0

    def at(self, hhmm, day="2026-12-16", close="16:00", price=505.0):
        now = datetime.fromisoformat(f"{day}T{hhmm}:00").replace(tzinfo=NY)
        self.api.now, self.api.next_close = now, datetime.fromisoformat(f"{day}T{close}:00").replace(tzinfo=NY)
        for s in ("SPY", "QQQ"):
            self.api.prices[s] = price
        times = pd.date_range(f"{day} 09:30", now.replace(tzinfo=None), freq="5min", inclusive="left").tz_localize(NY)
        rows = [(t, s, 500.0, self.HIGH, self.LOW, 500.0 if t.hour < 10 else price) for s in ("SPY", "QQQ") for t in times]
        self.api.day_bars = pd.DataFrame(rows, columns=["time", "symbol", "open", "high", "low", "close"])
        self.api.day_bars["time"] = self.api.day_bars["time"].dt.tz_convert("UTC")
        intraday.run("1h", False)

    def setUp(self):
        super().setUp()
        self.api = FakeBroker({"SPY": 505.0, "QQQ": 505.0})
        self.start(mock.patch.object(ledger, "now_iso", side_effect=lambda: self.api._now()))
        self.start(mock.patch("bot.orders.now_iso", side_effect=lambda: self.api._now()))
        real = datetime

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return self.api.now.astimezone(tz) if self.api.now else real.now(tz)
        self.start(mock.patch.object(ledger, "datetime", Clock))
        self.start(mock.patch.object(intraday, "datetime", Clock))

    def test_entry_has_a_stop_that_survives_the_night(self):
        self.at("10:15")
        self.assertEqual(sorted(self.api.open_stops()),
                         [("giornata-1h-stop-QQQ", 9.0, self.LOW), ("giornata-1h-stop-SPY", 9.0, self.LOW)])
        self.assertTrue(all(o["time_in_force"] == "gtc" for o in self.api.orders("open")))

    def test_late_run_waits_and_closes_the_same_day(self):
        self.at("10:15")
        self.at("15:04")  # ultimo giro arrivato quel giorno: il prossimo sarebbe a borsa chiusa
        self.assertEqual(self.api.positions_detail(), {})
        self.assertEqual(self.api.open_stops(), [])
        self.assertEqual(self.api.now.strftime("%H:%M"), "15:30")
        self.assertTrue(self.state("giornata-1h")["journal_done"])

    def test_early_run_does_not_wait(self):
        self.at("10:15")
        self.assertEqual(len(self.api.positions_detail()), 2)

    def test_half_day_closes_before_one_pm(self):
        self.at("11:20", day="2026-12-24", close="13:00")
        self.assertEqual(self.api.positions_detail(), {})
        self.assertEqual(self.api.now.strftime("%H:%M"), "12:30")

    def test_half_day_no_entry_in_the_last_hour(self):
        self.at("12:16", day="2026-12-24", close="13:00")
        self.assertEqual(self.api.all_orders, [])

    def test_close_survives_slow_cancellation_and_a_rejection(self):
        self.at("10:15")
        self.api.cancel_polls = 3
        rejected = []

        def once(o):
            if o["side"] == "sell" and o["type"] == "market" and not rejected:
                rejected.append(o)
                return True
        self.api.reject = once
        self.at("15:51")
        self.assertEqual(len(rejected), 1)
        self.assertEqual(self.api.positions_detail(), {})

    def test_missing_stop_is_put_back(self):
        self.at("10:15")
        for o in self.api.all_orders:
            if o["status"] == "new":
                o["status"] = "canceled"
        self.at("11:15")
        self.assertEqual(len(self.api.open_stops()), 2)

    def test_leftovers_are_sold_next_morning(self):
        self.at("10:15")
        self.at("09:45", day="2026-12-17")
        self.assertEqual(self.api.positions_detail(), {})
        self.assertEqual(self.api.open_stops(), [])


class MomentumRunTest(BotTest):
    def test_rejected_buy_keeps_the_sale_and_retries_next_day(self):
        now = datetime(2026, 12, 18, 15, 31, tzinfo=timezone.utc)
        self.api = FakeBroker({"SPY": 720.0, "VEU": 78.0, "AGG": 95.0}, now, now + timedelta(hours=5))
        self.api.closes = flat_closes({"SPY": 700.0, "VEU": 78.0, "AGG": 95.0}, 20, "2026-12-18")
        self.funded("momentum", 200, AGG=204.0)
        self.api.reject = lambda o: o["side"] == "buy"
        with mock.patch.object(ledger, "datetime", wraps=datetime) as d:
            d.now.side_effect = lambda tz=None: self.api.now
            momentum.run(False)
            L = Ledger.load("momentum")
            self.assertEqual(L.held(), [])
            self.assertAlmostEqual(L.cash, 200 + 204 * 95)
            self.api.reject = lambda o: None
            self.api.now += timedelta(days=1)
            momentum.run(False)
        L = Ledger.load("momentum")
        self.assertEqual(L.held(), ["SPY"])
        self.assertEqual(L.segment, 1)


class VolatileRunTest(BotTest):
    def setUp(self):
        super().setUp()
        self.api = FakeBroker({"BTC/USD": 90.0, "ETH/USD": 90.0, "SOL/USD": 84.0})
        self.api.closes = flat_closes({"BTC/USD": 200.0, "ETH/USD": 200.0, "SOL/USD": 70.0}, 40)

    def test_price_gapped_below_the_stop_is_sold_with_cooldown(self):
        self.funded("volatile", 2500, **{"SOL/USD": 30.0})
        self.state("volatile", {"peaks": {"SOL/USD": 100.0}})  # soglia 88, prezzo 84: stop-limit saltato
        volatile.run(False)
        self.assertEqual(self.api.positions_detail(), {})
        self.assertIn("SOL/USD", self.state("volatile")["cooldown"])

    def test_buy_then_next_run_keeps_position_and_stop(self):
        self.funded("volatile", 5000)
        volatile.run(False)
        volatile.run(False)
        L = Ledger.load("volatile")
        self.assertEqual(L.segment, 1)
        self.assertAlmostEqual(L.holdings["SOL/USD"], self.api.positions["SOL/USD"])
        self.assertEqual(len(self.api.open_stops()), 1)


class MonthlyRunTest(BotTest):
    def setUp(self):
        super().setUp()
        now = datetime.now(timezone.utc)
        self.api = FakeBroker({s: 88.0 for s in monthly.PARAMS.all_symbols}, now, now + timedelta(hours=5))
        self.api.closes = flat_closes({s: 88.0 for s in monthly.PARAMS.all_symbols})
        self.start(mock.patch.object(sys, "argv", ["run"]))

    def test_rebuy_after_stop_starts_from_a_new_peak(self):
        self.funded("mensile", 40000)
        self.state("mensile", {"peaks": {s: 100.0 for s in monthly.PARAMS.universe}})
        monthly.main()
        self.assertEqual(len(self.api.positions_detail()), 3)
        self.assertEqual({p for _, _, p in self.api.open_stops()}, {79.2})

    def test_rejected_rebalance_is_retried(self):
        self.funded("mensile", 40000)
        self.api.reject = lambda o: o["side"] == "buy"
        monthly.main()
        self.assertNotIn("last_rebalance_month", self.state("mensile"))
        self.api.reject = lambda o: None
        monthly.main()
        self.assertIn("last_rebalance_month", self.state("mensile"))
        self.assertEqual(len(self.api.positions_detail()), 3)

    def test_dry_run_changes_nothing(self):
        self.funded("mensile", 40000)
        before = (self.data / "mensile" / "ledger.json").read_text()
        with mock.patch.object(sys, "argv", ["run", "--dry-run"]):
            monthly.main()
        self.assertEqual(self.api.all_orders, [])
        self.assertEqual((self.data / "mensile" / "ledger.json").read_text(), before)


if __name__ == "__main__":
    unittest.main()
