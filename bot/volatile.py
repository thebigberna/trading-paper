"""Bot "volatile": test con budget piccolo su strumenti che si muovono molto.

Sul conto paper: Bitcoin, Ethereum e Solana (aperti 24 ore su 24).
Solo nel backtest: anche ETF a leva tripla (TQQQ, SOXL), per vedere cosa succede senza rischiarci sopra.

Regola, ogni 4 ore:
1. Per ogni strumento: è sopra la media degli ultimi 20 giorni? Ha guadagnato negli ultimi 7 giorni?
2. Tiene i 2 migliori che rispettano entrambe le condizioni, metà budget ciascuno; altrimenti liquidità.
3. Stop al -12% dal massimo, sul server di Alpaca. Dopo uno stop quello strumento resta fuori 3 giorni.
4. Per non pagare commissioni a ogni giro, ribilancia solo se un peso si sposta di oltre 5 punti.

Uso:
    python -m bot.volatile run [--dry-run]
    python -m bot.volatile backtest --start 2021-01-01
"""
import argparse
import csv
import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from .backtest import stats

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "volatile"


@dataclass(frozen=True)
class VolatileParams:
    symbols: tuple = ("BTC/USD", "ETH/USD", "SOL/USD")
    top_n: int = 2
    sma_days: int = 20
    momentum_days: int = 7
    stop_pct: float | None = 0.12
    cooldown_days: int = 3
    band: float = 0.05          # ribilancia solo se il peso si sposta di più di così
    budget_usd: float = 1000.0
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
        parts += [f"Crypto (BTC, ETH, SOL) dal {crypto_closes.index[0].date()}, budget 1.000 $, commissione 0,25%:", "",
                  table(crypto_closes, PARAMS, "BTC/USD", CRYPTO_VARIANTS), ""]
    if lev_closes is not None and len(lev_closes):
        parts += [f"ETF a leva tripla dal {lev_closes.index[0].date()} (solo backtest, mai sul conto):", "",
                  table(lev_closes, LEVERAGED, "QQQ", LEVERAGED_VARIANTS), ""]
    return "\n".join(parts)


# ---------- esecuzione sul conto paper ----------

STOP_PREFIX = "vstop-"


def to_order_symbol(position_symbol: str) -> str:
    """'BTCUSD' (posizione) -> 'BTC/USD' (ordini e dati)."""
    return position_symbol if "/" in position_symbol else position_symbol[:-3] + "/USD"


def _append(path: Path, header, row):
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(header)
        w.writerow(row)


def run(dry_run: bool):
    from .alpaca import Alpaca
    from .config import load_credentials

    p = PARAMS
    DATA.mkdir(parents=True, exist_ok=True)
    state_file, journal, trades = DATA / "state.json", DATA / "journal.csv", DATA / "trades.csv"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    api = Alpaca(load_credentials())
    print("Bot volatile —", "PAPER (simulato)" if api.is_paper else "REALE")
    now = datetime.now(timezone.utc)
    today = now.date().isoformat()
    header = ["time", "symbol", "side", "usd", "note"]

    # 1. stop scattati dall'ultima esecuzione
    if state.get("last_run") and not dry_run:
        for o in api.closed_orders(state["last_run"]):
            if (o.get("client_order_id") or "").startswith(STOP_PREFIX) and o.get("status") == "filled":
                sym = to_order_symbol(o["symbol"])
                usd = float(o["filled_qty"]) * float(o["filled_avg_price"])
                _append(trades, header, [o["filled_at"], sym, "stop", f"{usd:.2f}", "stop scattato"])
                state.setdefault("cooldown", {})[sym] = (now + timedelta(days=p.cooldown_days)).isoformat()
                state.get("peaks", {}).pop(sym, None)
    # 2. tolgo gli stop vecchi: li rimetto aggiornati alla fine
    if not dry_run:
        for o in api.open_orders():
            if (o.get("client_order_id") or "").startswith(STOP_PREFIX):
                api.cancel_order(o["id"])

    # 3. prezzi e segnali
    hourly = api.bars(p.symbols, "1Hour", now - timedelta(hours=6), end=now, crypto=True)
    prices = hourly.sort_values("time").groupby("symbol")["close"].last().to_dict()
    closes = api.daily_closes(p.symbols, now - timedelta(days=40), end=now, crypto=True)
    closes = closes[closes.index < pd.Timestamp(today)]
    cooldown = {s: u for s, u in state.get("cooldown", {}).items() if datetime.fromisoformat(u) > now}
    state["cooldown"] = cooldown
    weights = target_weights(closes, prices, p, exclude=list(cooldown))

    # 4. quanto vale il budget: 1.000 $ + guadagni/perdite del conto da quando è partito
    equity = float(api.account()["equity"])
    state.setdefault("start_equity", equity)
    state.setdefault("start_date", today)
    total = p.budget_usd + equity - state["start_equity"]
    detail = {to_order_symbol(s): d for s, d in api.positions_detail().items()}
    holdings = {s: d["value"] for s, d in detail.items()}
    orders = plan(weights, holdings, total, p)
    print("Prezzi:", {k: round(v, 2) for k, v in prices.items()}, "Pesi:", weights, f"Budget: {total:.2f}")

    cash_left = total - sum(holdings.values())
    for sym, side, usd in orders:
        if dry_run:
            print("  [prova]", sym, side, round(usd, 2))
            continue
        if side == "sell_all":
            api.close_position(sym.replace("/", ""))
            cash_left += usd
        elif side == "sell":
            api.submit_crypto(sym, "sell", qty=usd / prices[sym])
            cash_left += usd
        else:
            usd = min(usd, max(cash_left, 0))  # mai oltre il budget del bot
            if usd < p.min_trade_usd:
                continue
            api.submit_crypto(sym, "buy", notional=usd)
            cash_left -= usd
        _append(trades, header, [now.isoformat(timespec="minutes"), sym, side, f"{usd:.2f}", ""])

    # 5. stop aggiornati sul server
    if not dry_run and p.stop_pct:
        import time
        time.sleep(3)
        detail = {to_order_symbol(s): d for s, d in api.positions_detail().items()}
        peaks = state.get("peaks", {})
        state["peaks"] = {s: max(peaks.get(s, d["price"]), d["price"]) for s, d in detail.items()}
        for sym, peak in state["peaks"].items():
            stop = peak * (1 - p.stop_pct)
            if detail[sym]["price"] > stop:
                api.submit_crypto_stop(sym, detail[sym]["qty"], stop, f"{STOP_PREFIX}{sym.replace('/', '')}-{int(now.timestamp())}")

    if not dry_run:
        if state.get("last_journal_date") != today:
            positions = {s: round(d["value"], 2) for s, d in detail.items()}
            _append(journal, ["date", "budget_value", "positions"], [today, f"{total:.2f}", json.dumps(positions)])
            state["last_journal_date"] = today
        state["last_run"] = now.isoformat()
        state_file.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
    print(f"{now:%Y-%m-%d %H:%M} UTC: budget {total:.2f} $, {len(orders)} ordini")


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
