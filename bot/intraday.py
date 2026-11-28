"""Bot di giornata: "rottura del range di apertura" su SPY e QQQ.

Regola, ogni giorno di borsa (orari di New York):
1. Dalle 9:30 alle 10:00 il bot segna il prezzo massimo e minimo di ogni ETF (il "range di apertura").
2. Dalle 10:00 alle 15:00, a ogni controllo: se il prezzo ha superato il massimo, compra
   e aggancia subito uno stop sul minimo del range. Lo stop vive sul server di Alpaca,
   quindi scatta anche tra un controllo e l'altro.
3. Al massimo un acquisto per ETF al giorno, e solo con il budget assegnato (niente leva).
4. Dalle 15:30 chiude tutto: di notte non tiene niente.

Due versioni identiche che cambiano solo la frequenza dei controlli: ogni 15 minuti e ogni ora.
Così vediamo se controllare più spesso serve davvero.

Uso:
    python -m bot.intraday run --profile 15m [--dry-run]
    python -m bot.intraday backtest --start 2024-01-01
"""
import argparse
import csv
import json
import math
from dataclasses import dataclass, replace
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

NY = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class IntradayParams:
    symbols: tuple = ("SPY", "QQQ")
    range_minutes: int = 30          # durata del range di apertura
    last_entry: dtime = dtime(15, 0)  # dopo quest'ora niente nuovi acquisti
    closeout: dtime = dtime(15, 30)   # da quest'ora si chiude tutto
    budget_usd: float = 3000.0       # capitale "finto-reale" usato dal bot, anche se il conto paper ne ha di più
    cost_bps: float = 5.0            # spread + slittamento per ogni acquisto o vendita
    check_minutes: int = 15          # ogni quanto controlla (per il backtest)
    check_offset: int = 0            # minuto del primo controllo nell'ora (per il backtest)
    delay_minutes: int = 5           # ritardo tipico di GitHub Actions (per il backtest)

    @property
    def range_end(self) -> dtime:
        return (datetime(2000, 1, 1, 9, 30) + timedelta(minutes=self.range_minutes)).time()


PROFILES = {
    "15m": IntradayParams(check_minutes=15, check_offset=0),
    "1h": IntradayParams(check_minutes=60, check_offset=35),
}


# ---------- regole (funzioni pure, testate) ----------

def opening_range(day_bars: pd.DataFrame, p: IntradayParams):
    """day_bars: barre a 5 minuti di UN simbolo in UN giorno, colonna 'time' in ora di New York.
    Ritorna (massimo, minimo) del range di apertura, o None se non è ancora completo."""
    t = day_bars["time"].dt.time
    in_range = day_bars[(t >= dtime(9, 30)) & (t < p.range_end)]
    expected = p.range_minutes // 5
    complete = (t >= p.range_end).any()  # c'è già almeno una barra dopo la fine del range
    if not complete or len(in_range) < max(1, expected - 1):  # tollero una barra mancante (feed IEX)
        return None
    return float(in_range["high"].max()), float(in_range["low"].min())


def shares_for(price: float, p: IntradayParams) -> int:
    return math.floor(p.budget_usd / len(p.symbols) / price)


# ---------- backtest ----------

def check_times(day: pd.Timestamp, p: IntradayParams) -> list:
    """Orari dei controlli in un giorno, con il ritardo tipico di GitHub."""
    start = day.replace(hour=9, minute=0)
    times, t = [], start + pd.Timedelta(minutes=p.check_offset)
    while t.time() <= dtime(16, 0):
        times.append(t + pd.Timedelta(minutes=p.delay_minutes))
        t += pd.Timedelta(minutes=p.check_minutes)
    return [x for x in times if dtime(9, 30) <= x.time() < dtime(16, 0)]


def simulate_intraday(bars: pd.DataFrame, p: IntradayParams):
    """bars: barre a 5 minuti (colonne time UTC, symbol, open, high, low, close).
    Ritorna (operazioni, valore giornaliero del budget)."""
    b = bars.copy()
    b["time"] = b["time"].dt.tz_convert(NY)
    b = b[(b["time"].dt.time >= dtime(9, 30)) & (b["time"].dt.time < dtime(16, 0))]
    b["day"] = b["time"].dt.normalize()
    b["end"] = b["time"] + pd.Timedelta(minutes=5)
    cost = p.cost_bps / 10_000
    trades = []
    for (day, sym), g in b.groupby(["day", "symbol"]):
        g = g.reset_index(drop=True)
        rng = opening_range(g, p)
        if rng is None:
            continue
        high, low = rng
        checks = check_times(day, p)
        entry = None
        for c in checks:
            if c.time() < p.range_end or c.time() >= p.last_entry:
                continue
            done = g[g["end"] <= c]
            if done.empty or done["close"].iloc[-1] <= high:
                continue
            nxt = g[g["time"] >= c]
            if nxt.empty:
                break
            price = float(nxt["open"].iloc[0])
            qty = shares_for(price, p)
            if qty < 1 or price <= low:
                break
            entry = (c, price, qty, nxt.index[0])
            break
        if entry is None:
            continue
        c, price, qty, i0 = entry
        closeout = next((x for x in checks if x.time() >= p.closeout), None)
        exit_price, reason = None, None
        for _, bar in g.loc[i0:].iterrows():
            if closeout is not None and bar["time"] >= closeout:
                exit_price, reason = float(bar["open"]), "chiusura"
                break
            if bar["low"] <= low:
                exit_price, reason = min(float(bar["open"]), low), "stop"
                break
        if exit_price is None:
            exit_price, reason = float(g["close"].iloc[-1]), "chiusura"
        pnl = qty * (exit_price * (1 - cost) - price * (1 + cost))
        trades.append({"date": day.date().isoformat(), "symbol": sym, "entry": price,
                       "exit": exit_price, "qty": qty, "pnl": pnl, "reason": reason})
    trades = pd.DataFrame(trades, columns=["date", "symbol", "entry", "exit", "qty", "pnl", "reason"])
    days = sorted(b["day"].dt.date.unique())
    daily = trades.groupby("date")["pnl"].sum() if not trades.empty else pd.Series(dtype=float)
    pnl = pd.Series([daily.get(d.isoformat(), 0.0) for d in days], index=pd.to_datetime(days))
    curve = p.budget_usd + pnl.cumsum()
    return trades, curve


def intraday_stats(trades: pd.DataFrame, curve: pd.Series, p: IntradayParams) -> dict:
    total = curve.iloc[-1] / p.budget_usd - 1 if len(curve) else float("nan")
    years = max((curve.index[-1] - curve.index[0]).days / 365.25, 1 / 365) if len(curve) > 1 else float("nan")
    dd = (curve / curve.cummax() - 1).min() if len(curve) else float("nan")
    wins = (trades["pnl"] > 0).mean() if len(trades) else float("nan")
    return {"rendimento totale": total,
            "rendimento annuo": (1 + total) ** (1 / years) - 1 if total > -1 else -1.0,
            "perdita massima": dd, "operazioni": len(trades), "operazioni in guadagno": wins,
            "costi pagati": float((trades["qty"] * (trades["entry"] + trades["exit"])).sum() * p.cost_bps / 10_000)
            if len(trades) else 0.0}


INTRADAY_VARIANTS = {
    "ogni 15 minuti": PROFILES["15m"],
    "ogni ora": PROFILES["1h"],
    "15 minuti, range di 15 minuti": replace(PROFILES["15m"], range_minutes=15),
    "ogni ora, range di 60 minuti": replace(PROFILES["1h"], range_minutes=60),
}


def intraday_table(bars: pd.DataFrame) -> str:
    rows = ["| Versione | Rendimento totale | Perdita massima | Operazioni | In guadagno | Costi pagati |",
            "|---|---|---|---|---|---|"]
    for name, p in INTRADAY_VARIANTS.items():
        t, c = simulate_intraday(bars, p)
        s = intraday_stats(t, c, p)
        rows.append(f"| {name} | {s['rendimento totale']:+.1%} | {s['perdita massima']:+.1%} | "
                    f"{s['operazioni']} | {s['operazioni in guadagno']:.0%} | {s['costi pagati']:.0f} $ |")
    spy = bars[bars.symbol == "SPY"].sort_values("time")
    if len(spy):
        r = spy["close"].iloc[-1] / spy["open"].iloc[0] - 1
        rows.append(f"| *compra e tieni SPY* | {r:+.1%} | | 1 | | |")
    return "\n".join(rows)


# ---------- esecuzione sul conto paper ----------

def _append(path: Path, header, row):
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(header)
        w.writerow(row)


def run(profile: str, dry_run: bool):
    from .alpaca import Alpaca
    from .config import load_credentials

    p = PROFILES[profile]
    folder = ROOT / "data" / f"intraday-{profile}"
    folder.mkdir(parents=True, exist_ok=True)
    state_file, journal, trades_file = folder / "state.json", folder / "journal.csv", folder / "trades.csv"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}

    api = Alpaca(load_credentials())
    print(f"Bot di giornata {profile} —", "PAPER (simulato)" if api.is_paper else "REALE")
    clock = api.clock()
    if not clock["is_open"]:
        print("Mercato chiuso.")
        return
    now = datetime.fromisoformat(clock["timestamp"].replace("Z", "+00:00")).astimezone(NY)
    today = now.date().isoformat()
    acct = api.account()
    equity = float(acct["equity"])
    state.setdefault("start_equity", equity)
    state.setdefault("start_date", today)

    if state.get("date") != today:
        if api.positions() and not dry_run:
            api.close_all_positions()  # non dovrebbe succedere: posizioni rimaste dalla sera prima
            _append(trades_file, ["date", "symbol", "side", "qty", "price", "note"],
                    [today, "*", "sell", "", "", "chiusura ritardata di posizioni del giorno prima"])
        state.update(date=today, entered=[], day_start_equity=equity)

    if now.time() >= p.closeout:
        if not dry_run:
            api.close_all_positions()
            if state.get("last_journal_date") != today:
                import time as _t
                _t.sleep(5)
                equity = float(api.account()["equity"])
                budget_value = p.budget_usd + equity - state["start_equity"]
                _append(journal, ["date", "equity", "day_pnl", "budget_value"],
                        [today, f"{equity:.2f}", f"{equity - state['day_start_equity']:.2f}", f"{budget_value:.2f}"])
                state["last_journal_date"] = today
        print(f"{now:%H:%M} New York: chiusura di giornata.")
    elif p.range_end <= now.time() < p.last_entry:
        start = now.replace(hour=9, minute=30, second=0, microsecond=0).astimezone(timezone.utc)
        bars = api.bars(p.symbols, "5Min", start, end=datetime.now(timezone.utc), feed="iex")
        bars["time"] = bars["time"].dt.tz_convert(NY)
        held = api.positions()
        for sym in p.symbols:
            if sym in state["entered"] or sym in held:
                continue
            g = bars[bars.symbol == sym].reset_index(drop=True)
            rng = opening_range(g, p)
            if rng is None or g.empty:
                continue
            high, low = rng
            price = float(g["close"].iloc[-1])
            qty = shares_for(price, p)
            print(f"  {sym}: prezzo {price:.2f}, range {low:.2f}-{high:.2f}")
            if price > high and qty >= 1:
                if dry_run:
                    print(f"  [prova] comprerei {qty} {sym} con stop a {low:.2f}")
                    continue
                res = api.submit_entry_with_stop(sym, qty, low, f"orb-{profile}-{sym}-{today}")
                state["entered"].append(sym)
                _append(trades_file, ["date", "symbol", "side", "qty", "price", "note"],
                        [today, sym, "buy", qty, f"{price:.2f}", f"stop {low:.2f}, ordine {res.get('id', '')}"])
    else:
        print(f"{now:%H:%M} New York: fuori dalla finestra di acquisto.")
    if not dry_run:
        state_file.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--profile", choices=list(PROFILES), required=True)
    r.add_argument("--dry-run", action="store_true")
    b = sub.add_parser("backtest")
    b.add_argument("--start", default="2024-01-01")
    args = ap.parse_args()
    if args.cmd == "run":
        run(args.profile, args.dry_run)
    else:
        from .alpaca import Alpaca
        from .config import load_credentials
        api = Alpaca(load_credentials())
        start = datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc)
        bars = api.bars(PROFILES["15m"].symbols, "5Min", start)
        text = (f"# Backtest bot di giornata (dal {args.start})\n\n" + intraday_table(bars) +
                "\n\nCosti ipotizzati: 5 punti base per ogni acquisto o vendita. Budget 3.000 $.\n")
        (ROOT / "data" / "intraday-backtest.md").write_text(text)
        print(text)


if __name__ == "__main__":
    main()
