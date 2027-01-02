"""Bot mensile: esecuzione giornaliera sul suo sottoconto (quota in config.ALLOCATIONS["mensile"]).

Ogni giorno di borsa:
- conta gli ordini eseguiti dall'ultima volta (anche gli stop scattati);
- il primo giorno del mese ricalcola i pesi e ribilancia;
- rinnova gli stop di protezione (-10% dal massimo) sul server di Alpaca;
- scrive una riga nel registro (data/mensile/journal.csv).

Uso:
    python -m bot.run            # esegue davvero (sul conto paper)
    python -m bot.run --dry-run  # mostra cosa farebbe, senza inviare ordini
    python -m bot.run --force    # ribilancia anche se questo mese l'ha già fatto
"""
import argparse
import json
from datetime import datetime, timedelta, timezone

from .alpaca import Alpaca
from .config import ALLOCATIONS, PARAMS, load_credentials
from .ledger import Ledger, order_kind
from .orders import buy
from .strategy import plan_orders, stop_price, target_weights, update_peaks

BOT = "mensile"


def load_state(L: Ledger) -> dict:
    path = L.folder / "state.json"
    return json.loads(path.read_text()) if path.exists() else {}


def save_state(L: Ledger, state: dict):
    (L.folder / "state.json").write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")


def try_submit(api, L, **kw):
    try:
        return api.submit(client_id=L.client_id(kw.pop("kind"), kw["symbol"]), **kw)
    except Exception as e:  # un ordine rifiutato non deve fermare tutto il bot
        print(f"  ordine rifiutato {kw.get('symbol')} {kw.get('side')}: {e}")
        return None


def rebalance(api: Alpaca, L: Ledger, today: str, prices: dict, real: dict, dry_run: bool) -> tuple[str, bool]:
    """Ritorna (descrizione, riuscito). Se un ordine viene rifiutato si riprova il giorno dopo."""
    closes = api.daily_closes(PARAMS.all_symbols, start=datetime.now(timezone.utc) - timedelta(days=420))
    closes = closes[closes.index < today]  # decido solo sulle chiusure passate (come nel backtest)
    weights = target_weights(closes, PARAMS)
    print("Pesi obiettivo:", {k: round(v, 3) for k, v in weights.items()})
    values = {s: q * prices[s] for s, q in L.holdings.items()}
    orders = plan_orders(weights, values, L.value(prices), PARAMS)
    if not orders or dry_run:
        for o in orders:
            print("  [prova]", o)
        return ("nessun ordine necessario" if not orders else "prova senza ordini"), True

    sent, ok = [], True
    for sym, side, usd in [o for o in orders if o[1] != "buy"]:
        have = L.sellable(sym, real.get(sym, {}).get("qty", 0))
        qty = have if side == "sell_all" else min(have, usd / prices[sym])
        if qty > 0:
            o = try_submit(api, L, kind="sell", symbol=sym, side="sell", qty=qty)
            sent += [o["id"]] if o else []
            ok = ok and o is not None
    L.wait_and_apply(api, sent)

    buys = [o for o in orders if o[1] == "buy"]
    total = sum(o[2] for o in buys)
    scale = min(1.0, max(L.cash, 0) * 0.995 / total) if total else 0  # mai oltre la propria liquidità
    for sym, _, usd in buys:
        if usd * scale >= PARAMS.min_trade_usd:
            ok = buy(api, L, sym, notional=usd * scale) is not None and ok
    return f"ribilanciato: {len(orders)} ordini" + ("" if ok else " (alcuni rifiutati, riprovo domani)"), ok


def place_stops(api: Alpaca, L: Ledger, state: dict, prices: dict, dry_run: bool) -> list:
    if not PARAMS.stop_pct:
        return []
    real = api.positions_detail()
    held = {s: prices[s] for s in L.held() if s in prices}
    state["peaks"] = update_peaks(state.get("peaks", {}), held, PARAMS)
    placed = []
    for sym, peak in sorted(state["peaks"].items()):
        stop, qty = stop_price(peak, PARAMS), L.sellable(sym, real.get(sym, {}).get("qty", 0))
        if qty <= 0:
            continue
        if dry_run:
            print(f"  [prova] stop {sym} a {stop} (massimo {peak:.2f})")
            continue
        if prices[sym] <= stop:  # già sotto la soglia: vendo subito
            o = try_submit(api, L, kind="stop", symbol=sym, side="sell", qty=qty)
            L.wait_and_apply(api, [o["id"]] if o else [])
            continue
        # con le quote frazionarie Alpaca accetta solo stop validi per la giornata: li rinnovo ogni giorno
        if try_submit(api, L, kind="stop", symbol=sym, side="sell", qty=qty, type="stop", stop_price=stop):
            placed.append(f"{sym}@{stop}")
    return placed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    api = Alpaca(load_credentials())
    print("Bot mensile —", "PAPER (simulato)" if api.is_paper else "REALE")
    clock = api.clock()
    if not clock["is_open"]:
        print("Mercato chiuso.")
        return
    today, month = clock["timestamp"][:10], clock["timestamp"][:7]

    L = Ledger.load(BOT)
    state = load_state(L)
    L.sync_allocation(ALLOCATIONS[BOT])
    if not args.dry_run:
        L.cancel_own(api, "stop")  # vanno tolti prima di ribilanciare, altrimenti bloccano le vendite
    stops = [o["symbol"] for o in L.apply_fills(api) if order_kind(o, BOT) == "stop"]
    if L.check_consistency(api, api.account()):
        state = {}
    if stops:
        state["stopped"] = sorted(set(state.get("stopped", [])) | set(stops))
    # il massimo di un ETF venduto non vale più: se viene ricomprato si riparte dal nuovo prezzo
    state["peaks"] = {s: v for s, v in state.get("peaks", {}).items() if s in L.held()}

    real = api.positions_detail()
    prices = api.latest_prices(sorted(set(PARAMS.all_symbols) | set(L.holdings) | {"SPY"}))
    action = "già ribilanciato questo mese"
    if args.force or state.get("last_rebalance_month") != month:
        action, ok = rebalance(api, L, today, prices, real, args.dry_run)
        if ok and not args.dry_run:
            state.update(last_rebalance_month=month, last_rebalance_date=today, stopped=[])
    if stops:
        action += f"; stop scattati: {', '.join(stops)}"
    placed = place_stops(api, L, state, prices, args.dry_run)
    if placed:
        action += f"; stop attivi: {', '.join(placed)}"

    if not args.dry_run:
        L.write_journal(today, prices, extra={"spy": f"{prices.get('SPY', '')}"}, note=action)
        L.save()
        save_state(L, state)
    print(f"{today}: sottoconto {L.value(prices):,.2f} $ — {action}")


if __name__ == "__main__":
    main()
