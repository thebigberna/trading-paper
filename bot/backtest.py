"""Backtest: come sarebbe andata la strategia sui dati storici.

Uso:
    python -m bot.backtest                   # scarica i dati da Alpaca (servono le chiavi)
    python -m bot.backtest --csv prezzi.csv  # usa un file (colonne: date + un simbolo per colonna)

Confronta sempre con il semplice "compra e tieni SPY": se la strategia non fa
meglio a parità di rischio, non ha senso usarla.
"""
import argparse
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from .config import PARAMS, StrategyParams
from .strategy import target_weights


def simulate(closes: pd.DataFrame, p: StrategyParams) -> pd.Series:
    """Ritorna il valore del portafoglio giorno per giorno (partenza = 1.0)."""
    closes = closes.sort_index().ffill()
    rets = closes.pct_change().fillna(0.0)
    months = closes.index.to_period("M")
    first_days = closes.index[np.r_[True, months[1:] != months[:-1]]]

    value = 1.0
    holdings = {}  # simbolo -> valore ("CASH" = liquidità dopo uno stop, rendimento zero)
    peaks = {}     # simbolo -> prezzo massimo da quando lo teniamo
    curve = []
    started = False
    for day in closes.index:
        if holdings:
            for sym in holdings:
                if sym != "CASH":
                    holdings[sym] *= 1 + rets.at[day, sym]
            value = sum(holdings.values())
            # Stop di protezione, approssimato sulla chiusura (nella realtà può andare un po' peggio).
            if p.stop_pct:
                for sym in [s for s in holdings if s not in ("CASH", p.defensive)]:
                    price = closes.at[day, sym]
                    peaks[sym] = max(peaks.get(sym, price), price)
                    if price <= peaks[sym] * (1 - p.stop_pct):
                        amount = holdings.pop(sym) * (1 - p.cost_bps / 10_000)
                        holdings["CASH"] = holdings.get("CASH", 0) + amount
                        peaks.pop(sym)
                value = sum(holdings.values())
        if day in first_days:
            hist = closes[closes.index < day]  # solo il passato: niente "sbirciate" al futuro
            if len(hist) >= p.lookback_days:
                w = target_weights(hist, p)
                new = {s: value * x for s, x in w.items()}
                turnover = sum(abs(new.get(s, 0) - holdings.get(s, 0))
                               for s in (set(new) | set(holdings)) - {"CASH"})
                value -= turnover * p.cost_bps / 10_000
                holdings = {s: value * x for s, x in w.items()}
                peaks = {s: peaks.get(s, closes.at[day, s]) for s in holdings if s != p.defensive}
                started = True
        if started:
            curve.append((day, value))
    return pd.Series(dict(curve), name="strategia")


def stats(curve: pd.Series) -> dict:
    curve = curve / curve.iloc[0]
    years = (curve.index[-1] - curve.index[0]).days / 365.25
    daily = curve.pct_change().dropna()
    dd = curve / curve.cummax() - 1
    return {
        "rendimento annuo": curve.iloc[-1] ** (1 / years) - 1 if years > 0 else float("nan"),
        "rendimento totale": curve.iloc[-1] - 1,
        "volatilità annua": daily.std() * np.sqrt(252),
        "perdita massima": dd.min(),
        "Sharpe (approx)": daily.mean() / daily.std() * np.sqrt(252) if daily.std() > 0 else float("nan"),
    }


def report(closes: pd.DataFrame, p: StrategyParams = PARAMS) -> str:
    strat = simulate(closes, p)
    bench = closes["SPY"].loc[strat.index[0]:].dropna()
    s, b = stats(strat), stats(bench)
    lines = [f"Periodo: {strat.index[0].date()} → {strat.index[-1].date()}", "",
             "| | Strategia | Compra e tieni SPY |", "|---|---|---|"]
    for k in s:
        fmt = "{:.2f}" if "Sharpe" in k else "{:.1%}"
        lines.append(f"| {k} | {fmt.format(s[k])} | {fmt.format(b[k])} |")
    lines += ["", f"Costi ipotizzati: {p.cost_bps} punti base per operazione. "
              "I risultati passati non garantiscono quelli futuri."]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv")
    ap.add_argument("--start", default="2016-01-01")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "data" / "backtest.md"))
    args = ap.parse_args()
    if args.csv:
        closes = pd.read_csv(args.csv, index_col=0, parse_dates=True)
    else:
        from .alpaca import Alpaca
        from .config import load_credentials
        api = Alpaca(load_credentials())
        start = datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc)
        closes = api.daily_closes(PARAMS.all_symbols, start=start)
    text = "# Backtest\n\n" + report(closes)
    if not args.csv:
        from .momentum import PARAMS as MP, simulate as sim_momentum
        mc = api.daily_closes(MP.symbols, start=start)
        s = stats(sim_momentum(mc))
        text += ("\n\n## Momentum (esempio Lumibot)\n\n"
                 f"Rendimento annuo {s['rendimento annuo']:.1%}, perdita massima {s['perdita massima']:.1%}, "
                 f"Sharpe {s['Sharpe (approx)']:.2f}.")
    Path(args.out).write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
