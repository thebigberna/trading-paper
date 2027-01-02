"""Broker finto per i test: un solo conto condiviso, con le regole di Alpaca che contano per i bot.

- commissione crypto dello 0,25% trattenuta su ciò che si riceve;
- acquisto rifiutato se sul conto c'è uno stop di vendita sullo stesso titolo ("wash trade");
- le quote impegnate in un ordine aperto non si possono vendere finché la cancellazione non è confermata;
- `after` filtra sulla data di invio dell'ordine.
"""
import itertools
from datetime import datetime, timedelta, timezone

import pandas as pd

OPEN = ("new", "pending_cancel")


class FakeBroker:
    is_paper = True

    def __init__(self, prices, now=None, next_close=None):
        self.prices = dict(prices)
        self.positions = {}
        self.all_orders = []
        self.account_id = "acc-1"
        self.ids = itertools.count(1)
        self.now = now                  # None = ora vera
        self.next_close = next_close
        self.cancel_polls = 1           # quante letture servono prima che una cancellazione sia confermata
        self.reject = lambda order: None  # per simulare altri rifiuti
        self.closes = self.day_bars = None

    def _now(self):
        return (self.now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="microseconds")

    def sleep(self, seconds):
        if self.now:
            self.now += timedelta(seconds=seconds)

    def clock(self):
        return {"is_open": True, "timestamp": self.now.isoformat(), "next_close": self.next_close.isoformat()}

    def account(self):
        return {"id": self.account_id, "equity": "100000", "cash": "100000"}

    def positions_detail(self):
        return {s: {"qty": q, "price": self.prices[s], "value": q * self.prices[s]}
                for s, q in self.positions.items() if q > 1e-9}

    def latest_prices(self, symbols, crypto=False):
        return {s: self.prices[s] for s in symbols}

    def daily_closes(self, symbols, start, end=None, crypto=False):
        return self.closes

    def bars(self, symbols, timeframe, start, end=None, feed=None, crypto=False):
        return self.day_bars.copy()

    def submit(self, symbol, side, client_id, qty=None, notional=None, type="market", tif="day",
               stop_price=None, limit_price=None):
        self.sleep(0.01)  # due ordini non hanno mai lo stesso istante
        price = self.prices[symbol]
        if qty is None:
            qty = notional / price
        o = {"id": f"o{next(self.ids)}", "client_order_id": client_id, "symbol": symbol, "side": side,
             "qty": str(qty), "type": type, "time_in_force": tif, "stop_price": stop_price,
             "limit_price": limit_price, "status": "new", "filled_qty": "0",
             "filled_avg_price": None, "submitted_at": self._now(), "updated_at": self._now(), "polls": 0}
        same = [x for x in self.all_orders if x["status"] in OPEN and x["symbol"] == symbol]
        if self.reject(o):
            raise RuntimeError("403 rifiutato")
        if side == "buy" and any(x["side"] == "sell" for x in same):
            raise RuntimeError("403 potential wash trade detected")
        if side == "sell":
            busy = sum(float(x["qty"]) for x in same if x["side"] == "sell")
            if qty > self.positions.get(symbol, 0) - busy + 1e-9:
                raise RuntimeError("403 insufficient qty available")
        self.all_orders.append(o)
        if type == "market":
            self._fill(o, price)
        return dict(o)

    def _fill(self, o, price):
        qty = float(o["qty"])
        o.update(status="filled", filled_qty=str(qty), filled_avg_price=str(price),
                 filled_at=self._now(), updated_at=self._now())
        received = qty * (1 - 0.0025) if "/" in o["symbol"] else qty
        self.positions[o["symbol"]] = self.positions.get(o["symbol"], 0) + (received if o["side"] == "buy" else -qty)

    def move(self, symbol, price):
        """Cambia il prezzo e fa scattare gli stop (uno stop-limit non viene eseguito sotto il suo limite)."""
        self.prices[symbol] = price
        for o in self.all_orders:
            if o["status"] in OPEN and o["symbol"] == symbol and o["type"] in ("stop", "stop_limit") \
                    and price <= o["stop_price"] and price >= (o["limit_price"] or 0):
                self._fill(o, price)

    def orders(self, status, after=None):
        found = [o for o in self.all_orders if (o["status"] in OPEN) == (status == "open")]
        if after:
            found = [o for o in found if datetime.fromisoformat(o["submitted_at"]) > datetime.fromisoformat(after)]
        return [dict(o) for o in found]

    def get_order(self, oid):
        o = next(o for o in self.all_orders if o["id"] == oid)
        if o["status"] == "pending_cancel":
            o["polls"] += 1
            if o["polls"] >= self.cancel_polls:
                o["status"] = "canceled"
        return dict(o)

    def cancel_order(self, oid):
        o = next(o for o in self.all_orders if o["id"] == oid)
        if o["status"] == "new":
            o["status"] = "pending_cancel"

    def open_stops(self, bot=""):
        return [(o["client_order_id"].rsplit("-", 1)[0], float(o["qty"]), o["stop_price"])
                for o in self.all_orders if o["status"] in OPEN and o["client_order_id"].startswith(bot)]

    def reset(self):
        self.positions, self.all_orders, self.account_id = {}, [], "acc-1"


def flat_closes(levels: dict, days=260, before=None):
    """Chiusure che salgono piano fino al livello indicato (tendenza positiva per tutti i simboli)."""
    end = pd.Timestamp(before or datetime.now(timezone.utc).date()) - pd.Timedelta(days=1)
    idx = pd.date_range(end=end, periods=days)
    return pd.DataFrame({s: [v * (0.7 + 0.3 * i / (days - 1)) for i in range(days)] for s, v in levels.items()}, index=idx)
