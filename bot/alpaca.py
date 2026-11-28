"""Piccolo client per le API REST di Alpaca (solo quello che serve al bot)."""
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests

from .config import DATA_URL, Credentials


class Alpaca:
    def __init__(self, creds: Credentials):
        self.c = creds
        self.s = requests.Session()
        self.s.headers.update({
            "APCA-API-KEY-ID": creds.key,
            "APCA-API-SECRET-KEY": creds.secret,
        })

    @property
    def is_paper(self) -> bool:
        return "paper-api" in self.c.base_url

    def _get(self, url, **params):
        r = self.s.get(url, params=params, timeout=30)
        r.raise_for_status()
        return r.json()

    def clock(self):
        return self._get(f"{self.c.base_url}/v2/clock")

    def account(self):
        return self._get(f"{self.c.base_url}/v2/account")

    def positions(self) -> dict:
        data = self._get(f"{self.c.base_url}/v2/positions")
        return {p["symbol"]: float(p["market_value"]) for p in data}

    def positions_detail(self) -> dict:
        data = self._get(f"{self.c.base_url}/v2/positions")
        return {p["symbol"]: {"qty": float(p["qty"]), "price": float(p["current_price"]),
                              "value": float(p["market_value"])} for p in data}

    def open_orders(self):
        return self._get(f"{self.c.base_url}/v2/orders", status="open")

    def closed_orders(self, after: str):
        return self._get(f"{self.c.base_url}/v2/orders", status="closed", after=after, limit=500)

    def cancel_order(self, order_id: str):
        r = self.s.delete(f"{self.c.base_url}/v2/orders/{order_id}", timeout=30)
        if r.status_code not in (200, 204, 404, 422):
            r.raise_for_status()

    def submit_stop(self, symbol: str, qty: float, stop: float, client_id: str):
        """Ordine di vendita che scatta da solo sul server di Alpaca se il prezzo scende a `stop`.
        Con le azioni frazionarie Alpaca accetta solo ordini validi per la giornata: per questo
        il bot lo rinnova a ogni esecuzione."""
        body = {"symbol": symbol, "side": "sell", "type": "stop", "time_in_force": "day",
                "qty": f"{qty:.9f}".rstrip("0").rstrip("."), "stop_price": f"{stop:.2f}",
                "client_order_id": client_id}
        r = self.s.post(f"{self.c.base_url}/v2/orders", json=body, timeout=30)
        r.raise_for_status()
        return r.json()

    def submit(self, symbol: str, side: str, notional: float):
        body = {"symbol": symbol, "side": side, "type": "market", "time_in_force": "day",
                "notional": f"{notional:.2f}"}
        r = self.s.post(f"{self.c.base_url}/v2/orders", json=body, timeout=30)
        r.raise_for_status()
        return r.json()

    def close_position(self, symbol: str):
        r = self.s.delete(f"{self.c.base_url}/v2/positions/{symbol}", timeout=30)
        r.raise_for_status()
        return r.json()

    def bars(self, symbols, timeframe: str, start: datetime, end: datetime | None = None,
             feed: str | None = None, crypto: bool = False) -> pd.DataFrame:
        """Barre OHLC in formato lungo: colonne time, symbol, open, high, low, close."""
        end = end or datetime.now(timezone.utc) - timedelta(minutes=20)
        params = {
            "symbols": ",".join(symbols), "timeframe": timeframe, "limit": 10000,
            "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        if crypto:
            url = f"{DATA_URL}/v1beta3/crypto/us/bars"
        else:
            url = f"{DATA_URL}/v2/stocks/bars"
            params.update(adjustment="all", feed=feed or self.c.data_feed)
        rows = []
        while True:
            try:
                data = self._get(url, **params)
            except requests.HTTPError as e:
                # Il feed "sip" può non essere incluso nel piano gratuito: ripiego su "iex".
                if params.get("feed", "iex") != "iex" and e.response is not None and e.response.status_code in (402, 403):
                    params["feed"] = "iex"
                    rows = []
                    params.pop("page_token", None)
                    continue
                raise
            for sym, bars in (data.get("bars") or {}).items():
                rows += [(b["t"], sym, float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"]))
                         for b in bars]
            token = data.get("next_page_token")
            if not token:
                break
            params["page_token"] = token
        if not rows:
            raise RuntimeError("Nessun dato di prezzo ricevuto da Alpaca.")
        df = pd.DataFrame(rows, columns=["time", "symbol", "open", "high", "low", "close"])
        df["time"] = pd.to_datetime(df["time"], utc=True)
        return df.sort_values(["symbol", "time"]).reset_index(drop=True)

    def daily_closes(self, symbols, start: datetime, end: datetime | None = None,
                     crypto: bool = False) -> pd.DataFrame:
        """Chiusure giornaliere corrette per split e dividendi (righe = date, colonne = simboli)."""
        df = self.bars(symbols, "1Day", start, end, crypto=crypto)
        df["date"] = df["time"].dt.strftime("%Y-%m-%d")
        out = df.pivot_table(index="date", columns="symbol", values="close", aggfunc="last")
        out.index = pd.to_datetime(out.index)
        return out.sort_index()

    def submit_entry_with_stop(self, symbol: str, qty: int, stop: float, client_id: str):
        """Acquisto a mercato con stop già agganciato (ordine OTO): lo stop vive sul server di Alpaca."""
        body = {"symbol": symbol, "side": "buy", "type": "market", "time_in_force": "day",
                "qty": str(int(qty)), "order_class": "oto",
                "stop_loss": {"stop_price": f"{stop:.2f}"}, "client_order_id": client_id}
        r = self.s.post(f"{self.c.base_url}/v2/orders", json=body, timeout=30)
        r.raise_for_status()
        return r.json()

    def cancel_all_orders(self):
        r = self.s.delete(f"{self.c.base_url}/v2/orders", timeout=30)
        if r.status_code not in (200, 207, 204):
            r.raise_for_status()

    def close_all_positions(self):
        r = self.s.delete(f"{self.c.base_url}/v2/positions", params={"cancel_orders": "true"}, timeout=30)
        if r.status_code not in (200, 207, 204):
            r.raise_for_status()
        return r.json() if r.content else []

    # ---------- crypto ----------
    # Alpaca scrive i simboli crypto come "BTC/USD" negli ordini e nei dati, "BTCUSD" nelle posizioni.

    def submit_crypto(self, symbol: str, side: str, notional: float | None = None, qty: float | None = None):
        body = {"symbol": symbol, "side": side, "type": "market", "time_in_force": "gtc"}
        if notional is not None:
            body["notional"] = f"{notional:.2f}"
        else:
            body["qty"] = f"{qty:.9f}".rstrip("0").rstrip(".")
        r = self.s.post(f"{self.c.base_url}/v2/orders", json=body, timeout=30)
        r.raise_for_status()
        return r.json()

    def submit_crypto_stop(self, symbol: str, qty: float, stop: float, client_id: str):
        """Per le crypto Alpaca accetta lo stop solo come stop-limit: il limite è il 2% sotto lo stop,
        così in un crollo veloce l'ordine ha margine per essere eseguito."""
        body = {"symbol": symbol, "side": "sell", "type": "stop_limit", "time_in_force": "gtc",
                "qty": f"{qty:.9f}".rstrip("0").rstrip("."),
                "stop_price": f"{stop:.2f}", "limit_price": f"{stop * 0.98:.2f}",
                "client_order_id": client_id}
        r = self.s.post(f"{self.c.base_url}/v2/orders", json=body, timeout=30)
        r.raise_for_status()
        return r.json()
