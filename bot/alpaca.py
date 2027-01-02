"""Piccolo client per le API REST di Alpaca (solo quello che serve ai bot).

Tutti i bot condividono UN conto paper. Per questo qui non esistono funzioni
"chiudi tutto" o "cancella tutti gli ordini": ogni bot tocca solo i propri ordini,
riconoscibili dall'etichetta (client_order_id) che inizia con il nome del bot.
Unica eccezione: gli stop degli altri vengono sospesi per pochi secondi durante un acquisto
e poi rimessi uguali (vedi orders.py).
"""
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .config import DATA_URL, Credentials


def fmt_qty(qty: float) -> str:
    return f"{qty:.9f}".rstrip("0").rstrip(".") or "0"


def norm_symbol(symbol: str) -> str:
    """Alpaca scrive le crypto 'BTC/USD' negli ordini e 'BTCUSD' nelle posizioni: uso sempre 'BTC/USD'."""
    if "/" not in symbol and symbol.endswith("USD") and len(symbol) > 4 and symbol not in ("BUSD",):
        return symbol[:-3] + "/USD"
    return symbol


class Alpaca:
    def __init__(self, creds: Credentials):
        self.c = creds
        self.s = requests.Session()
        # Un intoppo di rete non deve lasciare le posizioni senza stop a metà giro.
        # Solo letture e cancellazioni: ripetere un ordine potrebbe inviarlo due volte.
        self.s.mount("https://", HTTPAdapter(max_retries=Retry(
            total=3, backoff_factor=1, status_forcelist=(429, 502, 503, 504),
            allowed_methods=("GET", "DELETE"), raise_on_status=False)))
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

    # ---------- conto ----------

    def clock(self):
        return self._get(f"{self.c.base_url}/v2/clock")

    def account(self):
        return self._get(f"{self.c.base_url}/v2/account")

    def positions_detail(self) -> dict:
        """Posizioni TOTALI del conto (di tutti i bot): simbolo -> qty, prezzo, valore."""
        data = self._get(f"{self.c.base_url}/v2/positions")
        return {norm_symbol(p["symbol"]): {"qty": float(p["qty"]), "price": float(p["current_price"]),
                                           "value": float(p["market_value"])} for p in data}

    # ---------- ordini ----------

    def orders(self, status: str, after: str | None = None):
        """Ordini in ordine di invio. `after` filtra sulla data di INVIO, non di esecuzione."""
        params = {"status": status, "nested": "true", "limit": 500, "direction": "asc"}
        if after:
            params["after"] = after
        out = []
        while True:
            page = self._get(f"{self.c.base_url}/v2/orders", **params)
            out += page
            if len(page) < 500:
                return out
            params["after"] = page[-1]["submitted_at"]

    def get_order(self, order_id: str):
        return self._get(f"{self.c.base_url}/v2/orders/{order_id}")

    def cancel_order(self, order_id: str):
        r = self.s.delete(f"{self.c.base_url}/v2/orders/{order_id}", timeout=30)
        if r.status_code not in (200, 204, 404, 422):
            r.raise_for_status()

    def submit(self, symbol: str, side: str, client_id: str, qty: float | None = None,
               notional: float | None = None, type: str = "market", tif: str = "day",
               stop_price: float | None = None, limit_price: float | None = None):
        body = {"symbol": symbol, "side": side, "type": type, "time_in_force": tif,
                "client_order_id": client_id[:128]}
        if notional is not None:
            body["notional"] = f"{notional:.2f}"
        else:
            body["qty"] = fmt_qty(qty)
        if stop_price is not None:
            body["stop_price"] = f"{stop_price:.2f}"
        if limit_price is not None:
            body["limit_price"] = f"{limit_price:.2f}"
        r = self.s.post(f"{self.c.base_url}/v2/orders", json=body, timeout=30)
        if not r.ok:  # il motivo del rifiuto è nel testo della risposta: senza, nei log resta solo "403"
            raise requests.HTTPError(f"{r.status_code} {r.text[:300]}", response=r)
        return r.json()

    # ---------- prezzi ----------

    def latest_prices(self, symbols, crypto: bool = False) -> dict:
        if crypto:
            data = self._get(f"{DATA_URL}/v1beta3/crypto/us/latest/trades", symbols=",".join(symbols))
        else:
            data = self._get(f"{DATA_URL}/v2/stocks/trades/latest", symbols=",".join(symbols), feed="iex")
        return {s: float(t["p"]) for s, t in (data.get("trades") or {}).items()}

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
