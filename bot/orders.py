"""Acquisti sul conto condiviso.

Alpaca rifiuta (403, "wash trade") un acquisto a mercato se sullo stesso conto c'è uno stop di
vendita aperto sullo stesso titolo, anche se è di un altro bot. Perciò, per comprare:
1. sospendo gli stop aperti su quel titolo;
2. compro e aspetto l'esecuzione;
3. rimetto gli stop uguali a prima, con l'etichetta del loro bot.
Lo stop di un altro bot resta sospeso solo per i secondi dell'acquisto.
"""
import time

from .alpaca import norm_symbol
from .ledger import CLOSED, cancel_and_wait, now_iso


def buy(api, L, symbol: str, **amount):
    """Compra (qty=... oppure notional=...) e aggiorna il sottoconto. Ritorna l'ordine, o None se rifiutato."""
    since = now_iso()
    paused = [o for o in api.orders("open") if norm_symbol(o["symbol"]) == symbol and o["side"] == "sell"
              and o.get("stop_price")]
    order = None
    try:
        cancel_and_wait(api, paused)
        order = api.submit(symbol, "buy", L.client_id("buy", symbol), **amount)
        L.wait_and_apply(api, [order["id"]])
        if api.get_order(order["id"])["status"] not in CLOSED:
            # un acquisto rimasto aperto impedirebbe di rimettere gli stop
            cancel_and_wait(api, [order])
            L.apply_fills(api)
    except Exception as e:  # un ordine rifiutato non deve fermare tutto il bot
        print(f"  acquisto rifiutato {symbol}: {e}")
    finally:
        for o in paused:
            restore(api, o, since)
    return order


def restore(api, old: dict, since: str, tries: int = 3):
    """Rimette uno stop sospeso, se nel frattempo non è scattato e il suo bot non ha agito da solo."""
    label = old["client_order_id"].rsplit("-", 1)[0]  # es. "giornata-15m-stop-SPY"
    owner = label.rsplit("-", 2)[0] + "-"
    symbol, error = norm_symbol(old["symbol"]), None
    for i in range(tries):
        try:
            now = api.get_order(old["id"])
            left = float(now["qty"]) - float(now.get("filled_qty") or 0)
            if now["status"] != "canceled" or left <= 1e-9:
                return
            newer = api.orders("open") + api.orders("closed", after=since)
            if any(o["id"] != old["id"] and (o.get("client_order_id") or "").startswith(owner)
                   and norm_symbol(o["symbol"]) == symbol and o["submitted_at"] >= since for o in newer):
                return
            args = dict(qty=left, client_id=f"{label}-{int(time.time() * 1000)}")
            stop = float(old["stop_price"]) if old.get("stop_price") else None
            last = api.latest_prices([symbol], crypto="/" in symbol).get(symbol)
            if stop and last and last <= stop:  # il prezzo è già sceso sotto lo stop: vendo subito
                api.submit(symbol, "sell", **args)
            else:
                api.submit(symbol, "sell", type=old["type"], tif=old.get("time_in_force") or "day", stop_price=stop,
                           limit_price=float(old["limit_price"]) if old.get("limit_price") else None, **args)
            return
        except Exception as e:
            error = e
            time.sleep(2)
    print(f"  ATTENZIONE: stop non rimesso {label}: {error}")
