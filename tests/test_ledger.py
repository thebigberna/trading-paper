import tempfile
import unittest
from pathlib import Path
from unittest import mock

import bot.ledger as ledger
from bot.ledger import Ledger
from tests.fake_broker import FakeBroker


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(ledger, "DATA", Path(self.tmp.name))
        self.patch.start()
        self.api = FakeBroker({"SPY": 500.0, "QQQ": 400.0})

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def buy(self, L, sym, usd):
        o = self.api.submit(sym, "buy", L.client_id("buy", sym), notional=usd)
        L.apply_fills(self.api)
        return o

    def test_two_bots_same_symbol_stay_separate(self):
        a, b = Ledger.load("mensile"), Ledger.load("giornata-15m")
        a.sync_allocation(40000)
        b.sync_allocation(10000)
        self.buy(a, "SPY", 20000)
        self.buy(b, "SPY", 5000)
        a.apply_fills(self.api)  # non deve contare l'ordine dell'altro bot
        self.assertAlmostEqual(a.holdings["SPY"], 40)
        self.assertAlmostEqual(b.holdings["SPY"], 10)
        self.assertAlmostEqual(a.cash, 20000)
        self.assertAlmostEqual(self.api.positions["SPY"], 50)
        # b vende tutto il suo: a non viene toccato
        qty = b.sellable("SPY", self.api.positions["SPY"])
        self.assertAlmostEqual(qty, 10)
        self.api.submit("SPY", "sell", b.client_id("sell", "SPY"), qty=qty)
        b.apply_fills(self.api)
        self.assertAlmostEqual(self.api.positions["SPY"], 40)
        self.assertAlmostEqual(b.cash, 10000)
        self.assertFalse(a.check_consistency(self.api, self.api.account()))

    def test_stop_fill_between_runs_is_counted_once(self):
        a = Ledger.load("mensile")
        a.sync_allocation(40000)
        self.buy(a, "SPY", 10000)
        self.api.submit("SPY", "sell", a.client_id("stop", "SPY"), qty=20, type="stop", stop_price=450)
        self.api.move("SPY", 440)
        fills = a.apply_fills(self.api)
        a.apply_fills(self.api)
        self.assertEqual(len(fills), 1)
        self.assertNotIn("SPY", {s: q for s, q in a.holdings.items() if q > 1e-9})
        self.assertAlmostEqual(a.cash, 30000 + 20 * 440)

    def test_reset_starts_new_segment_and_keeps_history(self):
        a = Ledger.load("mensile")
        a.sync_allocation(40000)
        self.buy(a, "SPY", 10000)
        a.write_journal("2026-12-01", self.api.prices)
        self.api.reset()  # il conto paper viene azzerato
        self.assertTrue(a.check_consistency(self.api, self.api.account()))
        self.assertEqual(a.segment, 2)
        self.assertEqual(a.holdings, {})
        self.assertEqual(a.cash, 40000)
        a.write_journal("2026-12-02", self.api.prices)
        rows = (a.folder / "journal.csv").read_text().splitlines()
        self.assertEqual(len(rows), 3)          # intestazione + 2 giorni: lo storico resta
        self.assertIn("RIPARTENZA", rows[-1])

    def test_topup_is_a_flow_not_a_gain(self):
        a = Ledger.load("volatile")
        a.sync_allocation(5000)
        a.write_journal("2026-12-01", {})
        a.sync_allocation(8000)
        self.assertEqual(a.cash, 8000)
        a.write_journal("2026-12-02", {})
        last = (a.folder / "journal.csv").read_text().splitlines()[-1].split(",")
        self.assertEqual(last[1:3], ["8000.00", "3000.00"])

    def test_save_and_load(self):
        a = Ledger.load("momentum")
        a.sync_allocation(20000)
        self.buy(a, "QQQ", 4000)
        a.save()
        b = Ledger.load("momentum")
        self.assertAlmostEqual(b.holdings["QQQ"], 10)
        self.assertEqual(b.seen, a.seen)


if __name__ == "__main__":
    unittest.main()
