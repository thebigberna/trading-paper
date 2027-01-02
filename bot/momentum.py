"""Bot "Momentum": la strategia di esempio di Lumibot, riscritta per questo progetto.

Origine: lumibot/example_strategies/stock_momentum.py nel repository Lumiwealth/lumibot.
La regola è la loro; il codice è nostro, perché il programma Lumibot gira come processo
sempre acceso e vede tutte le posizioni del conto: sul conto condiviso venderebbe anche
quelle degli altri bot. Qui usa il suo sottoconto come tutti gli altri.

Regola (come nell'esempio):
- guarda SPY (azioni USA), VEU (azioni del resto del mondo) e AGG (obbligazioni USA);
- ogni 2 giorni di borsa calcola il rendimento degli ultimi 2 giorni;
- tiene il 100% nel migliore, in quote intere; se quello che ha già rende almeno quanto
  il migliore, non cambia.
Nessuno stop: l'esempio originale non ne ha.

Uso:
    python -m bot.momentum run [--dry-run]
"""
import argparse
import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pandas as pd

BOT = "momentum"


@dataclass(frozen=True)
class MomentumParams:
    symbols: tuple = ("SPY", "VEU", "AGG")
    period: int = 2
    budget_usd: float = 20000.0
    cost_bps: float = 5.0


PARAMS = MomentumParams()


def best_asset(closes: pd.DataFrame, prices: dict, held: str, p: MomentumParams) -> str:
    """Il simbolo con il rendimento migliore negli ultimi `period` giorni (a parità, tiene quello che ha)."""
    rets = {}
    for s in p.symbols:
        if s in closes and s in prices and len(closes[s].dropna()) >= p.period:
            rets[s] = prices[s] / closes[s].dropna().iloc[-p.period] - 1
    if not rets:
        return held
    best = max(rets, key=rets.get)
    if held in rets and rets[held] >= rets[best]:
        return held
    return best


def simulate(closes: pd.DataFrame, p: MomentumParams = PARAMS) -> pd.Series:
    """Backtest sulle chiusure giornaliere: decide sulla chiusura e opera allo stesso prezzo."""
    closes = closes[list(p.symbols)].dropna().sort_index()
    cost = p.cost_bps / 10_000
    cash, held, qty, counter, curve = p.budget_usd, "", 0, 0, {}
    for i in range(p.period + 1, len(closes)):
        day, px = closes.index[i], closes.iloc[i].to_dict()
        if counter in (0, p.period):
            counter = 0
            best = best_asset(closes.iloc[:i], px, held, p)
            if best != held:
                if held:
                    cash += qty * px[held] * (1 - cost)
                held = best
                qty = math.floor(cash / (px[held] * (1 + cost)))
                cash -= qty * px[held] * (1 + cost)
        counter += 1
        curve[day] = cash + (qty * px[held] if held else 0)
    return pd.Series(curve, name="momentum")


def switch(api, L, held: str, best: str, price: float, buy) -> bool:
    """Vende quello che ha e compra il nuovo. False se un ordine viene rifiutato."""
    if held:
        qty = L.sellable(held, api.positions_detail().get(held, {}).get("qty", 0))
        try:
            if qty > 0:
                L.wait_and_apply(api, [api.submit(held, "sell", L.client_id("sell", held), qty=qty)["id"]])
        except Exception as e:
            print(f"  vendita rifiutata {held}: {e}")
            return False
    qty = math.floor(L.cash * 0.995 / price)
    return qty < 1 or buy(api, L, best, qty=qty) is not None


def run(dry_run: bool):
    from .alpaca import Alpaca
    from .config import ALLOCATIONS, load_credentials
    from .ledger import Ledger
    from .orders import buy

    p = PARAMS
    api = Alpaca(load_credentials())
    print("Bot Momentum (esempio Lumibot) —", "PAPER (simulato)" if api.is_paper else "REALE")
    clock = api.clock()
    if not clock["is_open"]:
        print("Mercato chiuso.")
        return
    today = clock["timestamp"][:10]
    L = Ledger.load(BOT)
    state_file = L.folder / "state.json"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    L.sync_allocation(ALLOCATIONS[BOT])
    L.apply_fills(api)
    if L.check_consistency(api, api.account()):
        state = {}
    if state.get("last_day") == today:
        print("Già eseguito oggi.")
        return

    prices = api.latest_prices(list(p.symbols))
    held = next((s for s in L.held() if s in p.symbols), "")
    counter = state.get("counter", 0)
    action = f"tiene {held or 'liquidità'}"
    if counter in (0, p.period):
        counter = 0
        closes = api.daily_closes(p.symbols, datetime.now(timezone.utc) - timedelta(days=15))
        closes = closes[closes.index < today]
        best = best_asset(closes, prices, held, p)
        if best != held:
            action = f"cambia {held or 'liquidità'} → {best}"
            if not dry_run and not switch(api, L, held, best, prices[best], buy):
                action += " (ordine rifiutato, riprovo al prossimo giorno di borsa)"
                counter = -1  # così domani ricalcola invece di aspettare 2 giorni
    print(f"{today}: {action}")
    if not dry_run:
        state.update(counter=counter + 1, last_day=today)
        L.write_journal(today, prices, note=action)
        L.save()
        state_file.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    run(args.dry_run)


if __name__ == "__main__":
    main()
