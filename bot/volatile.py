"""Bot "volatile": test con budget piccolo su strumenti che si muovono molto.

Sul conto paper: Bitcoin, Ethereum e Solana (aperti 24 ore su 24).
Solo nel backtest: anche ETF a leva tripla (TQQQ, SOXL), per vedere cosa succede senza rischiarci sopra.

Regola, ogni 4 ore:
1. Per ogni strumento: è sopra la media degli ultimi 20 giorni? Ha guadagnato negli ultimi 7 giorni?
2. Tiene i 2 migliori che rispettano entrambe le condizioni, metà quota ciascuno; altrimenti liquidità.
3. Stop al -12% dal massimo, sul server di Alpaca. Dopo uno stop quello strumento resta fuori 3 giorni.
4. Per non pagare commissioni a ogni giro, ribilancia solo se un peso si sposta di oltre 5 punti.

Uso:
    python -m bot.volatile run [--dry-run]
    python -m bot.volatile backtest --start 2021-01-01
"""
import argparse
import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from .backtest import stats

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class VolatileParams:
    symbols: tuple = ("BTC/USD", "ETH/USD", "SOL/USD")
    top_n: int = 2
    sma_days: int = 20
    momentum_days: int = 7
    stop_pct: float | None = 0.12
    cooldown_days: int = 3
    band: float = 0.05          # ribilancia solo se il peso si sposta di più di così
    budget_usd: float = 5000.0   # quota del bot nel backtest (sul conto: config.ALLOCATIONS)
    cost_bps: float = 25.0      # commissione crypto Alpaca (circa 0,25%) per operazione
    min_trade_usd: float = 5.0


PARAMS = VolatileParams()
LEVERAGED = replace(PARAMS, symbols=("TQQQ", "SOXL"), cost_bps=5.0)


# ---------- regole (funzioni pure) ----------

def target_weights(closes: pd.DataFrame, prices: dict, p: VolatileParams, exclude=()) -> dict:
    """closes: chiusure giornaliere passate; prices: prezzo attuale di ogni strumento."""
    scores = {}
    for sym in p.symbols:
        if sym in exclude or sym not in closes or sym not in prices:
            continue
        s = closes[sym].dropna()
        if len(s) < max(p.sma_days, p.momentum_days) + 1:
            continue
        price = prices[sym]
        sma = s.iloc[-p.sma_days:].mean()
        mom = price / s.iloc[-p.momentum_days] - 1
        if price > sma and mom > 0:
            scores[sym] = mom
    chosen = sorted(scores, key=scores.get, reverse=True)[: p.top_n]
    return {sym: 1.0 / p.top_n for sym in chosen}


def plan(weights: dict, holdings: dict, total: float, p: VolatileParams) -> list:
    """holdings: simbolo -> valore in USD. Ritorna [(simbolo, 'buy'|'sell'|'sell_all', usd)], vendite prima."""
    orders = []
    for sym in sorted(set(weights) | set(holdings)):
        target, current = weights.get(sym, 0.0) * total, holdings.get(sym, 0.0)
        if sym not in weights:
            if current >= p.min_trade_usd:
                orders.append((sym, "sell_all", current))
            continue
        diff = target - current
        if abs(diff) < max(p.min_trade_usd, p.band * total):
            continue
        orders.append((sym, "buy" if diff > 0 else "sell", abs(diff)))
    return sorted(orders, key=lambda o: o[1] == "buy")


# ---------- backtest giornaliero ----------

def simulate(closes: pd.DataFrame, p: VolatileParams) -> pd.Series:
    closes = closes[[s for s in p.symbols if s in closes]].sort_index().ffill()
    cost = p.cost_bps / 10_000
    cash, units, peaks, cooldown = p.budget_usd, {}, {}, {}
    curve = {}
    warmup = max(p.sma_days, p.momentum_days) + 1
    for i, day in enumerate(closes.index):
        px = closes.iloc[i].to_dict()
        # stop sulla chiusura del giorno (nella realtà scatta durante il giorno, a volte più in basso)
        for sym in list(units):
            peaks[sym] = max(peaks.get(sym, px[sym]), px[sym])
            if p.stop_pct and px[sym] <= peaks[sym] * (1 - p.stop_pct):
                cash += units.pop(sym) * px[sym] * (1 - cost)
                peaks.pop(sym)
                cooldown[sym] = day + pd.Timedelta(days=p.cooldown_days)
        if i >= warmup:
            hist = closes.iloc[:i]
            excl = [s for s, until in cooldown.items() if day < until]
            w = target_weights(hist, px, p, excl)
            holdings = {s: u * px[s] for s, u in units.items()}
            total = cash + sum(holdings.values())
            for sym, side, usd in plan(w, holdings, total, p):
                if side == "buy":
                    usd = min(usd, cash)
                    units[sym] = units.get(sym, 0) + usd * (1 - cost) / px[sym]
                    cash -= usd
                    peaks.setdefault(sym, px[sym])
                else:
                    sold = units[sym] if side == "sell_all" else usd / px[sym]
                    units[sym] -= sold
                    cash += sold * px[sym] * (1 - cost)
                    if side == "sell_all" or units[sym] <= 1e-12:
                        units.pop(sym)
                        peaks.pop(sym, None)
            curve[day] = cash + sum(u * px[s] for s, u in units.items())
    return pd.Series(curve, name="volatile")


def table(closes: pd.DataFrame, p: VolatileParams, benchmark: str, variants: dict) -> str:
    rows = ["| Versione | Rendimento annuo | Rendimento totale | Perdita massima |", "|---|---|---|---|"]
    first = None
    for name, change in variants.items():
        curve = simulate(closes, replace(p, **change))
        if len(curve) < 30:
            continue
        first = first or curve.index[0]
        s = stats(curve)
        rows.append(f"| {name} | {s['rendimento annuo']:+.1%} | {s['rendimento totale']:+.1%} | {s['perdita massima']:+.1%} |")
    if first is not None and benchmark in closes:
        b = stats(closes[benchmark].dropna().loc[first:])
        rows.append(f"| *compra e tieni {benchmark}* | {b['rendimento annuo']:+.1%} | {b['rendimento totale']:+.1%} | {b['perdita massima']:+.1%} |")
    return "\n".join(rows)


CRYPTO_VARIANTS = {"attuale": {}, "senza stop": {"stop_pct": None}, "stop al -20%": {"stop_pct": 0.20},
                   "solo la migliore": {"top_n": 1}}
LEVERAGED_VARIANTS = {"TQQQ e SOXL, regola attuale": {}, "senza stop": {"stop_pct": None}}


def backtest_text(crypto_closes: pd.DataFrame | None, lev_closes: pd.DataFrame | None) -> str:
    parts = []
    if crypto_closes is not None and len(crypto_closes):
        parts += [f"Crypto (BTC, ETH, SOL) dal {crypto_closes.index[0].date()}, quota 5.000 $, commissione 0,25%:", "",
                  table(crypto_closes, PARAMS, "BTC/USD", CRYPTO_VARIANTS), ""]
    if lev_closes is not None and len(lev_closes):
        parts += [f"ETF a leva tripla dal {lev_closes.index[0].date()} (solo backtest, mai sul conto):", "",
                  table(lev_closes, LEVERAGED, "QQQ", LEVERAGED_VARIANTS), ""]
    return "\n".join(parts)


# ---------- esecuzione sul conto paper (sottoconto del bot) ----------

BOT = "volatile"


def run(dry_run: bool):
    from .alpaca import Alpaca
    from .config import ALLOCATIONS, load_credentials
    from .ledger import Ledger, order_kind
    from .orders import buy

    p = PARAMS
    api = Alpaca(load_credentials())
    print("Bot volatile —", "PAPER (simulato)" if api.is_paper else "REALE")
    now = datetime.now(timezone.utc)
    today = now.date().isoformat()

    L = Ledger.load(BOT)
    state_file = L.folder / "state.json"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    L.sync_allocation(ALLOCATIONS[BOT])
    if not dry_run:
        L.cancel_own(api, "stop")  # li rimetto aggiornati alla fine
    for o in L.apply_fills(api):  # stop scattati dall'ultima volta: quella crypto resta fuori 3 giorni
        if order_kind(o, BOT) == "stop":
            sym = o["symbol"] if "/" in o["symbol"] else o["symbol"][:-3] + "/USD"
            state.setdefault("cooldown", {})[sym] = (now + timedelta(days=p.cooldown_days)).isoformat()
            state.get("peaks", {}).pop(sym, None)
    if L.check_consistency(api, api.account()):
        state = {}

    prices = api.latest_prices(list(p.symbols), crypto=True)
    if not dry_run and p.stop_pct:
        # Prezzo già sotto la soglia: lo stop-limit non è stato eseguito (salto di prezzo). Vendo a mercato.
        for sym in L.held():
            peak = state.get("peaks", {}).get(sym)
            if not peak or sym not in prices or prices[sym] > peak * (1 - p.stop_pct):
                continue
            qty = L.sellable(sym, api.positions_detail().get(sym, {}).get("qty", 0))
            try:
                if qty > 0:
                    L.wait_and_apply(api, [api.submit(sym, "sell", L.client_id("stop", sym), qty=qty, tif="gtc")["id"]])
                    state["peaks"].pop(sym)
                    state.setdefault("cooldown", {})[sym] = (now + timedelta(days=p.cooldown_days)).isoformat()
            except Exception as e:
                print(f"  vendita di protezione rifiutata {sym}: {e}")

    closes = api.daily_closes(p.symbols, now - timedelta(days=40), end=now, crypto=True)
    closes = closes[closes.index < pd.Timestamp(today)]
    cooldown = {s: u for s, u in state.get("cooldown", {}).items() if datetime.fromisoformat(u) > now}
    state["cooldown"] = cooldown
    weights = target_weights(closes, prices, p, exclude=list(cooldown))
    total = L.value(prices)
    holdings = {s: q * prices[s] for s, q in L.holdings.items()}
    orders = plan(weights, holdings, total, p)
    print("Prezzi:", {k: round(v, 2) for k, v in prices.items()}, "Pesi:", weights, f"Sottoconto: {total:.2f}")

    real = api.positions_detail()
    sent = []
    for sym, side, usd in [o for o in orders if o[1] != "buy"]:
        qty = L.sellable(sym, real.get(sym, {}).get("qty", 0))
        if side == "sell":
            qty = min(qty, usd / prices[sym])
        if dry_run or qty <= 0:
            print("  [prova]" if dry_run else "  niente da vendere", sym, side, round(usd, 2))
            continue
        try:
            sent.append(api.submit(sym, "sell", L.client_id("sell", sym), qty=qty, tif="gtc")["id"])
        except Exception as e:
            print(f"  vendita rifiutata {sym}: {e}")
    if sent:
        L.wait_and_apply(api, sent)
    for sym, side, usd in [o for o in orders if o[1] == "buy"]:
        usd = min(usd, L.cash * 0.99)  # mai oltre la propria liquidità
        if dry_run or usd < p.min_trade_usd:
            print("  [prova]" if dry_run else "  liquidità insufficiente", sym, side, round(usd, 2))
            continue
        buy(api, L, sym, notional=usd, tif="gtc")

    if not dry_run and p.stop_pct:
        real = api.positions_detail()
        peaks = state.get("peaks", {})
        state["peaks"] = {s: max(peaks.get(s, prices[s]), prices[s]) for s in L.held() if s in prices}
        for sym, peak in state["peaks"].items():
            stop, qty = peak * (1 - p.stop_pct), L.sellable(sym, real.get(sym, {}).get("qty", 0))
            if qty > 0 and prices[sym] > stop:
                try:  # per le crypto Alpaca accetta lo stop come stop-limit: limite 2% sotto lo stop
                    api.submit(sym, "sell", L.client_id("stop", sym), qty=qty, type="stop_limit", tif="gtc",
                               stop_price=stop, limit_price=stop * 0.98)
                except Exception as e:
                    print(f"  stop rifiutato {sym}: {e}")

    if not dry_run:
        L.write_journal(today, prices)
        L.save()
        state_file.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
    print(f"{now:%Y-%m-%d %H:%M} UTC: sottoconto {L.value(prices):.2f} $, {len(orders)} ordini")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--dry-run", action="store_true")
    b = sub.add_parser("backtest")
    b.add_argument("--start", default="2021-01-01")
    args = ap.parse_args()
    if args.cmd == "run":
        return run(args.dry_run)
    from .alpaca import Alpaca
    from .config import load_credentials
    api = Alpaca(load_credentials())
    start = datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc)
    crypto = api.daily_closes(PARAMS.symbols, start, crypto=True)
    lev = api.daily_closes(LEVERAGED.symbols + ("QQQ",), start)
    text = "# Backtest bot volatile\n\n" + backtest_text(crypto, lev)
    (ROOT / "data" / "volatile-backtest.md").write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
