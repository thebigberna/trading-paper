"""Broker finto per i test: un solo conto condiviso, ordini a mercato eseguiti subito."""
import itertools
from datetime import datetime, timezone


class FakeBroker:
    def __init__(self, prices):
        self.prices = dict(prices)
        self.positions = {}
        self.all_orders = []
        self.account_id = "acc-1"
        self.ids = itertools.count(1)

    def _now(self):
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def account(self):
        return {"id": self.account_id, "equity": "100000", "cash": "100000"}

    def positions_detail(self):
        return {s: {"qty": q, "price": self.prices[s], "value": q * self.prices[s]}
                for s, q in self.positions.items() if q > 1e-9}

    def submit(self, symbol, side, client_id, qty=None, notional=None, type="market", tif="day",
               stop_price=None, limit_price=None):
        price = self.prices[symbol]
        if qty is None:
            qty = notional / price
        if side == "sell" and type == "market" and qty > self.positions.get(symbol, 0) + 1e-9:
            raise RuntimeError("vendita allo scoperto")
        o = {"id": f"o{next(self.ids)}", "client_order_id": client_id, "symbol": symbol, "side": side,
             "qty": qty, "type": type, "stop_price": stop_price, "status": "new", "filled_qty": "0",
             "filled_avg_price": None, "submitted_at": self._now(), "updated_at": self._now()}
        self.all_orders.append(o)
        if type == "market":
            self._fill(o, price)
        return o

    def _fill(self, o, price):
        o.update(status="filled", filled_qty=str(o["qty"]), filled_avg_price=str(price),
                 filled_at=self._now(), updated_at=self._now())
        sign = 1 if o["side"] == "buy" else -1
        self.positions[o["symbol"]] = self.positions.get(o["symbol"], 0) + sign * o["qty"]

    def move(self, symbol, price):
        """Cambia il prezzo e fa scattare gli stop."""
        self.prices[symbol] = price
        for o in self.all_orders:
            if o["status"] == "new" and o["symbol"] == symbol and o["type"] in ("stop", "stop_limit") \
                    and price <= o["stop_price"]:
                self._fill(o, price)

    def orders(self, status, after=None):
        if status == "open":
            return [o for o in self.all_orders if o["status"] == "new"]
        return [o for o in self.all_orders if o["status"] != "new"]

    def get_order(self, oid):
        return next(o for o in self.all_orders if o["id"] == oid)

    def cancel_order(self, oid):
        o = self.get_order(oid)
        if o["status"] == "new":
            o["status"] = "canceled"

    def reset(self):
        self.positions, self.all_orders, self.account_id = {}, [], "acc-1"
