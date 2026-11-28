"""Rapporto mensile: com'è il mercato, come sta andando il bot, quali difetti
si vedono e quali varianti della strategia vale la pena provare.

Il rapporto NON cambia la strategia da solo: propone, e la decisione la
prendiamo noi leggendo i numeri. Regola d'oro: si cambia un parametro solo se
la variante è migliore sul backtest lungo E il difetto si è visto davvero.

Uso:
    python -m bot.report            # scarica i dati da Alpaca, scrive data/reports/AAAA-MM.md
    python -m bot.report --csv prezzi.csv
"""
import argparse
import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from .backtest import simulate, stats
from .config import PARAMS, StrategyParams
from .strategy import target_weights

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

# Varianti confrontate ogni mese con la strategia attuale.
VARIANTS = {
    "attuale": {},
    "2 ETF invece di 3": {"top_n": 2},
    "4 ETF invece di 3": {"top_n": 4},
    "momentum 3 mesi": {"momentum_days": 63},
    "momentum 12 mesi": {"momentum_days": 252},
    "media 100 giorni": {"sma_days": 100},
    "senza stop": {"stop_pct": None},
    "stop al -5%": {"stop_pct": 0.05},
}


def pct(x) -> str:
    return "n/d" if x is None or pd.isna(x) else f"{x:+.1%}"


def market_table(closes: pd.DataFrame, p: StrategyParams) -> tuple[str, dict]:
    rows = ["| ETF | 1 mese | 3 mesi | 6 mesi | sopra media 200g | scelto |", "|---|---|---|---|---|---|"]
    weights = target_weights(closes, p)
    for sym in p.all_symbols:
        if sym not in closes:
            continue
        s = closes[sym].dropna()
        def ret(n):
            return s.iloc[-1] / s.iloc[-1 - n] - 1 if len(s) > n else None
        above = s.iloc[-1] > s.iloc[-p.sma_days:].mean() if len(s) >= p.sma_days else None
        rows.append(f"| {sym} | {pct(ret(21))} | {pct(ret(63))} | {pct(ret(126))} | "
                    f"{'sì' if above else 'no' if above is not None else 'n/d'} | "
                    f"{f'{weights[sym]:.0%}' if sym in weights else ''} |")
    return "\n".join(rows), weights


def performance(journal: pd.DataFrame, closes: pd.DataFrame) -> tuple[str, dict]:
    if journal.empty:
        return "Il conto non ha ancora un registro: il primo rapporto completo arriverà dopo un mese di attività.", {}
    j = journal.sort_values("date")
    start, end = j.iloc[0], j.iloc[-1]
    bot = end.equity / start.equity - 1
    spy = closes["SPY"].dropna()
    spy_ret = spy.asof(pd.Timestamp(end.date)) / spy.asof(pd.Timestamp(start.date)) - 1
    eq = j.set_index(pd.to_datetime(j.date)).equity
    dd = (eq / eq.cummax() - 1).min()
    last_month = eq.iloc[-1] / eq[eq.index <= eq.index[-1] - pd.Timedelta(days=30)].iloc[-1] - 1 \
        if (eq.index <= eq.index[-1] - pd.Timedelta(days=30)).any() else None
    text = (f"Dal {start.date} al {end.date}: conto {pct(bot)}, compra-e-tieni SPY {pct(spy_ret)}. "
            f"Ultimi 30 giorni: {pct(last_month)}. Perdita massima dal picco: {pct(dd)}.")
    return text, {"bot": bot, "spy": spy_ret, "drawdown": dd, "days": (eq.index[-1] - eq.index[0]).days}


def diagnostics(closes: pd.DataFrame, weights: dict, perf: dict, trades: pd.DataFrame,
                journal: pd.DataFrame, p: StrategyParams) -> list[str]:
    """Controlli automatici: ogni voce dice il difetto, perché succede e cosa si potrebbe fare."""
    notes = []
    held = [s for s in weights if s != p.defensive]

    if perf and perf["days"] >= 60 and perf["bot"] < perf["spy"] - 0.03:
        notes.append(
            f"**Resta indietro rispetto a SPY** ({pct(perf['bot'])} contro {pct(perf['spy'])}). "
            "Tipico quando il mercato riparte dopo un calo: il filtro della media a 200 giorni fa rientrare tardi. "
            "Possibile correzione: momentum più corto (vedi la variante \"momentum 3 mesi\"), "
            "da adottare solo se migliora anche sul backtest lungo.")

    if perf and perf["drawdown"] < -0.10:
        notes.append(
            f"**Perdita dal picco oltre il 10%** ({pct(perf['drawdown'])}). Il controllo è solo mensile, "
            "quindi un crollo a metà mese non viene fermato. Possibile correzione: un controllo settimanale "
            "che esce da un ETF se scende sotto la sua media.")

    if len(held) >= 2:
        corr = closes[held].pct_change().iloc[-63:].corr()
        pairs = [(a, b, corr.at[a, b]) for i, a in enumerate(held) for b in held[i + 1:]]
        high = [f"{a}-{b} ({c:.2f})" for a, b, c in pairs if c > 0.85]
        if high:
            notes.append(
                "**Poca diversificazione**: gli ETF scelti si muovono quasi insieme negli ultimi 3 mesi: "
                + ", ".join(high) + ". Se scende uno, scendono tutti. Possibile correzione: "
                "non tenere insieme due ETF con correlazione sopra 0,85.")

    if p.defensive in weights and weights[p.defensive] >= 0.66:
        notes.append(
            f"**Quasi tutto in difensivo** ({weights[p.defensive]:.0%} in {p.defensive}). "
            "Protegge in un mercato debole ma, se dura mesi, il conto guadagna solo l'interesse dei titoli di Stato. "
            "Va bene così finché il mercato è in calo; se il mercato sale e il bot resta fuori, è un segnale di ritardo.")

    if not trades.empty:
        t = trades.copy()
        t["date"] = pd.to_datetime(t["date"])
        flips = 0
        for sym, g in t.groupby("symbol"):
            buys = g[g.side == "buy"].date
            exits = g[g.side == "sell_all"].date
            flips += sum(((exits - b).dt.days.between(1, 62)).any() for b in buys)
        if flips >= 2:
            notes.append(
                f"**Entra ed esce troppo in fretta** ({flips} ETF comprati e venduti entro 2 mesi). "
                "Ogni giro costa spread e, nel reale, tasse. Possibile correzione: uscire solo se un ETF "
                "scende sotto la media di almeno l'1-2%, non appena la tocca.")

    if not notes:
        notes.append("Nessun difetto evidente questo mese: la strategia si sta comportando come previsto.")
    return notes


def variants_table(closes: pd.DataFrame, p: StrategyParams) -> str:
    rows = ["| Variante | Rendimento annuo | Perdita massima | Sharpe | Ultimi 12 mesi |", "|---|---|---|---|---|"]
    year_ago = closes.index[-1] - pd.Timedelta(days=365)
    for name, change in VARIANTS.items():
        curve = simulate(closes, replace(p, **change))
        if len(curve) < 30:
            continue
        s = stats(curve)
        recent = curve[curve.index >= year_ago]
        r12 = recent.iloc[-1] / recent.iloc[0] - 1 if len(recent) > 1 else None
        rows.append(f"| {name} | {pct(s['rendimento annuo'])} | {pct(s['perdita massima'])} | "
                    f"{s['Sharpe (approx)']:.2f} | {pct(r12)} |")
    spy = stats(closes["SPY"].dropna().loc[simulate(closes, p).index[0]:])
    rows.append(f"| *compra e tieni SPY* | {pct(spy['rendimento annuo'])} | {pct(spy['perdita massima'])} | "
                f"{spy['Sharpe (approx)']:.2f} | |")
    return "\n".join(rows)


def build_report(closes: pd.DataFrame, journal: pd.DataFrame, trades: pd.DataFrame,
                 p: StrategyParams = PARAMS, month: str | None = None) -> str:
    month = month or closes.index[-1].strftime("%Y-%m")
    market, weights = market_table(closes, p)
    perf_text, perf = performance(journal, closes)
    notes = diagnostics(closes, weights, perf, trades, journal, p)
    return "\n".join([
        f"# Rapporto mensile {month}", "",
        "## Il mercato", "", market, "",
        "## Come sta andando il bot", "", perf_text, "",
        "## Difetti osservati e possibili correzioni", "",
        *[f"- {n}" for n in notes], "",
        f"## Varianti della strategia (backtest dal {closes.index[0].date()})", "",
        "Servono a capire se un'altra impostazione sarebbe stata migliore. Attenzione: scegliere ogni mese "
        "la variante andata meglio nel passato è il modo più rapido per peggiorare. Si cambia solo se una "
        "variante è migliore in modo chiaro e stabile per più mesi di fila.", "",
        variants_table(closes, p), "",
        "*Non è un consiglio finanziario. Risultati passati e simulati non garantiscono quelli futuri.*",
    ]) + "\n"


def read_csv(path: Path, columns: list) -> pd.DataFrame:
    return pd.read_csv(path) if path.exists() else pd.DataFrame(columns=columns)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv")
    ap.add_argument("--start", default="2016-01-01")
    args = ap.parse_args()
    if args.csv:
        closes = pd.read_csv(args.csv, index_col=0, parse_dates=True)
    else:
        from .alpaca import Alpaca
        from .config import load_credentials
        api = Alpaca(load_credentials())
        closes = api.daily_closes(PARAMS.all_symbols,
                                  start=datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc))
    journal = read_csv(DATA / "journal.csv", ["date", "equity", "cash", "positions", "action"])
    trades = read_csv(DATA / "trades.csv", ["date", "symbol", "side", "usd", "order_id"])
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    text = build_report(closes, journal, trades, PARAMS, month)
    out = DATA / "reports" / f"{month}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    print(text)


if __name__ == "__main__":
    main()
