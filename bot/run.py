"""Esecuzione giornaliera del bot.

Ogni giorno di borsa: registra il valore del conto.
Il primo giorno di borsa di ogni mese: ricalcola i pesi e ribilancia.

Uso:
    python -m bot.run            # esegue davvero (sul conto paper)
    python -m bot.run --dry-run  # mostra cosa farebbe, senza inviare ordini
    python -m bot.run --force    # ribilancia anche se questo mese l'ha già fatto
"""
import argparse
import csv
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .alpaca import Alpaca
from .config import PARAMS, load_credentials
from .strategy import plan_orders, target_weights

DATA = Path(__file__).resolve().parent.parent / "data"
STATE = DATA / "state.json"
JOURNAL = DATA / "journal.csv"
TRADES = DATA / "trades.csv"


def load_state() -> dict:
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save_state(state: dict):
    STATE.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")


def append_csv(path: Path, header: list, row: list):
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(header)
        w.writerow(row)


def rebalance(api: Alpaca, today: str, dry_run: bool) -> str:
    closes = api.daily_closes(PARAMS.all_symbols,
                              start=datetime.now(timezone.utc) - timedelta(days=420))
    # Decido solo sulle chiusure dei giorni precedenti (come nel backtest).
    closes = closes[closes.index < today]
    weights = target_weights(closes, PARAMS)
    print("Pesi obiettivo:", {k: round(v, 3) for k, v in weights.items()})

    acct = api.account()
    equity = float(acct["equity"])
    positions = api.positions()
    orders = plan_orders(weights, positions, equity, PARAMS)
    if not orders:
        return "nessun ordine necessario"
    if dry_run:
        for o in orders:
            print("  [prova]", o)
        return "prova senza ordini"

    for sym, side, usd in [o for o in orders if o[1] != "buy"]:
        res = api.close_position(sym) if side == "sell_all" else api.submit(sym, "sell", usd)
        append_csv(TRADES, ["date", "symbol", "side", "usd", "order_id"],
                   [today, sym, side, f"{usd:.2f}", res.get("id", "")])

    buys = [o for o in orders if o[1] == "buy"]
    if buys:
        # Aspetto che le vendite siano eseguite, poi compro solo con la liquidità vera (niente leva).
        for _ in range(12):
            if not api.open_orders():
                break
            time.sleep(5)
        cash = float(api.account()["cash"]) * 0.995
        total = sum(o[2] for o in buys)
        scale = min(1.0, cash / total) if total > 0 else 0
        for sym, _, usd in buys:
            amount = usd * scale
            if amount < PARAMS.min_trade_usd:
                continue
            res = api.submit(sym, "buy", amount)
            append_csv(TRADES, ["date", "symbol", "side", "usd", "order_id"],
                       [today, sym, "buy", f"{amount:.2f}", res.get("id", "")])
    return f"ribilanciato: {len(orders)} ordini"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    api = Alpaca(load_credentials())
    print("Conto:", "PAPER (simulato)" if api.is_paper else "REALE")
    DATA.mkdir(exist_ok=True)

    clock = api.clock()
    today = clock["timestamp"][:10]
    month = today[:7]
    state = load_state()

    action = "mercato chiuso"
    if clock["is_open"]:
        if args.force or state.get("last_rebalance_month") != month:
            if api.open_orders():
                action = "ordini ancora aperti, rimando"
            else:
                action = rebalance(api, today, args.dry_run)
                if not args.dry_run:
                    state["last_rebalance_month"] = month
                    state["last_rebalance_date"] = today
        else:
            action = "già ribilanciato questo mese"

    acct = api.account()
    positions = api.positions()
    if not args.dry_run and state.get("last_journal_date") != today:
        append_csv(JOURNAL, ["date", "equity", "cash", "positions", "action"],
                   [today, acct["equity"], acct["cash"],
                    json.dumps({k: round(v, 2) for k, v in sorted(positions.items())}), action])
        state["last_journal_date"] = today
        state.setdefault("start_equity", float(acct["equity"]))
        state.setdefault("start_date", today)
    if not args.dry_run:
        save_state(state)
    print(f"{today}: valore conto {float(acct['equity']):,.2f} USD — {action}")


if __name__ == "__main__":
    main()
