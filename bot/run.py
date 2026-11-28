"""Esecuzione giornaliera del bot.

Ogni giorno di borsa:
- registra gli stop scattati dall'ultima esecuzione;
- il primo giorno del mese ricalcola i pesi e ribilancia;
- rinnova gli stop di protezione (-10% dal massimo) direttamente su Alpaca,
  così vendono da soli anche quando il bot non è in esecuzione;
- registra il valore del conto.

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
from .strategy import plan_orders, stop_price, target_weights, update_peaks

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
        append_csv(TRADES, TRADE_HEADER,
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
            append_csv(TRADES, TRADE_HEADER,
                       [today, sym, "buy", f"{amount:.2f}", res.get("id", "")])
    return f"ribilanciato: {len(orders)} ordini"


STOP_PREFIX = "stop-"
TRADE_HEADER = ["date", "symbol", "side", "usd", "order_id"]


def record_stop_fills(api: Alpaca, state: dict, today: str) -> list:
    """Gli stop scattati dall'ultima esecuzione: li registro e segno l'ETF come 'fuori fino al mese dopo'."""
    after = state.get("last_run_ts")
    if not after:
        return []
    hit = []
    for o in api.closed_orders(after):
        if (o.get("client_order_id") or "").startswith(STOP_PREFIX) and o.get("status") == "filled":
            usd = float(o["filled_qty"]) * float(o["filled_avg_price"])
            append_csv(TRADES, TRADE_HEADER, [o["filled_at"][:10], o["symbol"], "stop", f"{usd:.2f}", o["id"]])
            hit.append(o["symbol"])
    stopped = set(state.get("stopped", [])) | set(hit)
    state["stopped"] = sorted(stopped)
    return hit


def cancel_stops(api: Alpaca):
    for o in api.open_orders():
        if (o.get("client_order_id") or "").startswith(STOP_PREFIX):
            api.cancel_order(o["id"])


def place_stops(api: Alpaca, state: dict, today: str, dry_run: bool) -> list:
    if not PARAMS.stop_pct:
        return []
    detail = api.positions_detail()
    prices = {s: d["price"] for s, d in detail.items()}
    state["peaks"] = update_peaks(state.get("peaks", {}), prices, PARAMS)
    placed = []
    for sym, peak in sorted(state["peaks"].items()):
        stop, d = stop_price(peak, PARAMS), detail[sym]
        if dry_run:
            print(f"  [prova] stop {sym} a {stop} (massimo {peak:.2f}, ora {d['price']:.2f})")
            continue
        if d["price"] <= stop:
            # Già sotto la soglia (per esempio dopo un'apertura in forte calo): vendo subito.
            res = api.close_position(sym)
            append_csv(TRADES, TRADE_HEADER, [today, sym, "stop", f"{d['value']:.2f}", res.get("id", "")])
            state["stopped"] = sorted(set(state.get("stopped", [])) | {sym})
            continue
        api.submit_stop(sym, d["qty"], stop, f"{STOP_PREFIX}{sym}-{today}-{int(time.time())}")
        placed.append(f"{sym}@{stop}")
    return placed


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
        hit = [] if args.dry_run else record_stop_fills(api, state, today)
        if not args.dry_run:
            cancel_stops(api)  # vanno tolti prima di ribilanciare, altrimenti bloccano le vendite
            time.sleep(2)
        if args.force or state.get("last_rebalance_month") != month:
            if not args.dry_run and api.open_orders():
                action = "ordini ancora aperti, rimando"
            else:
                action = rebalance(api, today, args.dry_run)
                if not args.dry_run:
                    state["last_rebalance_month"] = month
                    state["last_rebalance_date"] = today
                    state["stopped"] = []
                    for _ in range(12):  # aspetto che gli acquisti siano eseguiti prima di mettere gli stop
                        if not api.open_orders():
                            break
                        time.sleep(5)
        else:
            action = "già ribilanciato questo mese"
        if hit:
            action += f"; stop scattati: {', '.join(hit)}"
        placed = place_stops(api, state, today, args.dry_run)
        if placed:
            action += f"; stop attivi: {', '.join(placed)}"
        if not args.dry_run:
            state["last_run_ts"] = clock["timestamp"]

    acct = api.account()
    positions = api.positions()
    if not args.dry_run and state.get("last_journal_date") != today:
        try:  # prezzo di SPY per il confronto "compra e tieni" nella dashboard
            spy = api.bars(["SPY"], "1Day", datetime.now(timezone.utc) - timedelta(days=7),
                           end=datetime.now(timezone.utc), feed="iex")["close"].iloc[-1]
        except Exception:
            spy = ""
        append_csv(JOURNAL, ["date", "equity", "cash", "positions", "action", "spy"],
                   [today, acct["equity"], acct["cash"],
                    json.dumps({k: round(v, 2) for k, v in sorted(positions.items())}), action, spy])
        state["last_journal_date"] = today
        state.setdefault("start_equity", float(acct["equity"]))
        state.setdefault("start_date", today)
    if not args.dry_run:
        save_state(state)
    print(f"{today}: valore conto {float(acct['equity']):,.2f} USD — {action}")


if __name__ == "__main__":
    main()
