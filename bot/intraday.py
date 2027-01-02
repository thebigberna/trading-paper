"""Bot di giornata: "rottura del range di apertura" su SPY e QQQ.

Regola, ogni giorno di borsa (orari di New York):
1. Dalle 9:30 alle 10:00 il bot segna il prezzo massimo e minimo di ogni ETF (il "range di apertura").
2. Dalle 10:00 alle 15:00, a ogni controllo: se il prezzo ha superato il massimo, compra
   e aggancia subito uno stop sul minimo del range. Lo stop vive sul server di Alpaca,
   quindi scatta anche tra un controllo e l'altro.
3. Al massimo un acquisto per ETF al giorno, e solo con la quota del bot (niente leva).
4. Dalle 15:30 chiude tutto (mezz'ora prima della chiusura nelle mezze giornate): di notte non tiene niente.

Due versioni identiche che cambiano solo la frequenza dei controlli: ogni 15 minuti e ogni ora.
Così vediamo se controllare più spesso serve davvero.

Uso:
    python -m bot.intraday run --profile 15m [--dry-run]
    python -m bot.intraday backtest --start 2024-01-01
"""
import argparse
import json
import math
import time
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
    budget_usd: float = 10000.0      # quota del bot nel backtest (sul conto: config.ALLOCATIONS)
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


# ---------- esecuzione sul conto paper (sottoconto del bot) ----------

WAIT_MINUTES = 90  # un giro così vicino alla chiusura resta acceso finché non ha venduto tutto


def session_times(now: datetime, next_close: str, p: IntradayParams) -> tuple:
    """(ultimo acquisto, chiusura) di oggi. Nelle mezze giornate la borsa chiude alle 13:00:
    si anticipano tutti e due, tenendo la stessa distanza dalla chiusura."""
    end = datetime.fromisoformat(next_close.replace("Z", "+00:00")).astimezone(NY)
    def before(limit: dtime, hours: float) -> datetime:
        return min(now.replace(hour=limit.hour, minute=limit.minute, second=0, microsecond=0),
                   end - timedelta(hours=hours))
    return before(p.last_entry, 1), before(p.closeout, 0.5)


def run(profile: str, dry_run: bool):
    from .alpaca import Alpaca
    from .config import ALLOCATIONS, load_credentials
    from .ledger import Ledger, order_kind
    from .orders import buy

    p = PROFILES[profile]
    bot = f"giornata-{profile}"
    api = Alpaca(load_credentials())
    print(f"Bot di giornata {profile} —", "PAPER (simulato)" if api.is_paper else "REALE")
    clock = api.clock()
    if not clock["is_open"]:
        print("Mercato chiuso.")
        return
    now = datetime.fromisoformat(clock["timestamp"].replace("Z", "+00:00")).astimezone(NY)
    today = now.date().isoformat()
    last_entry, closeout = session_times(now, clock["next_close"], p)

    L = Ledger.load(bot)
    state_file = L.folder / "state.json"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    L.sync_allocation(ALLOCATIONS[bot])
    L.apply_fills(api)
    L.check_consistency(api, api.account())

    def sell_everything(reason: str):
        for _ in range(3):  # una vendita rifiutata si riprova: di notte non deve restare niente
            L.cancel_own(api)  # tolgo i miei stop, altrimenti bloccano la vendita
            L.apply_fills(api)
            real = api.positions_detail()
            sent = []
            for sym in L.held():
                qty = L.sellable(sym, real.get(sym, {}).get("qty", 0))
                if qty > 0:
                    try:
                        sent.append(api.submit(sym, "sell", L.client_id(reason, sym), qty=qty)["id"])
                    except Exception as e:
                        print(f"  vendita rifiutata {sym}: {e}")
            L.wait_and_apply(api, sent)
            if not L.held():
                return
            time.sleep(5)
        print("  ATTENZIONE: posizioni ancora aperte:", ", ".join(L.held()))

    def protect():
        """Ogni posizione deve avere il suo stop sul minimo del range: se manca, lo metto."""
        covered = {o["symbol"] for o in L.open_orders(api) if order_kind(o, bot) == "stop"}
        for sym in L.held():
            low = state.get("stops", {}).get(sym)
            if sym in covered or not low:
                continue
            qty = L.sellable(sym, api.positions_detail().get(sym, {}).get("qty", 0))
            if qty <= 0:
                continue
            try:
                if api.latest_prices([sym]).get(sym, low + 1) <= low:
                    L.wait_and_apply(api, [api.submit(sym, "sell", L.client_id("stop", sym), qty=qty)["id"]])
                else:  # gtc: se la chiusura serale salta, la posizione resta protetta
                    api.submit(sym, "sell", L.client_id("stop", sym), qty=qty, type="stop", tif="gtc", stop_price=low)
            except Exception as e:
                print(f"  stop rifiutato {sym}: {e}")

    def close_day():
        sell_everything("close")
        prices = api.latest_prices(list(p.symbols))
        L.write_journal(today, prices, note=f"operazioni oggi: {', '.join(state['entered']) or 'nessuna'}")
        state["journal_done"] = True

    if state.get("date") != today:
        if not dry_run and (L.held() or L.open_orders(api)):
            sell_everything("late")  # non dovrebbe succedere: posizioni o stop rimasti dalla sera prima
        state = {"date": today, "entered": []}

    if now >= closeout:
        if not dry_run and (L.held() or not state.get("journal_done")):
            close_day()
        print(f"{now:%H:%M} New York: chiusura di giornata.")
    elif p.range_end <= now.time() and now < last_entry:
        start = now.replace(hour=9, minute=30, second=0, microsecond=0).astimezone(timezone.utc)
        bars = api.bars(p.symbols, "5Min", start, end=datetime.now(timezone.utc), feed="iex")
        bars["time"] = bars["time"].dt.tz_convert(NY)
        budget_per_symbol = L.allocation / len(p.symbols)
        if not dry_run:
            protect()
        for sym in p.symbols:
            if sym in state["entered"] or sym in L.held():
                continue
            g = bars[bars.symbol == sym].reset_index(drop=True)
            rng = opening_range(g, p)
            if rng is None or g.empty:
                continue
            high, low = rng
            price = float(g["close"].iloc[-1])
            qty = math.floor(min(budget_per_symbol, L.cash * 0.995) / price)
            print(f"  {sym}: prezzo {price:.2f}, range {low:.2f}-{high:.2f}")
            if price <= high or qty < 1:
                continue
            if dry_run:
                print(f"  [prova] comprerei {qty} {sym} con stop a {low:.2f}")
                continue
            state.setdefault("stops", {})[sym] = low
            if buy(api, L, sym, qty=qty) is None:
                continue
            state["entered"].append(sym)
            protect()
    else:
        print(f"{now:%H:%M} New York: fuori dalla finestra di acquisto.")
        if not dry_run:
            protect()

    # I giri di GitHub arrivano in ritardo o saltano: se ho posizioni, non conto sul prossimo per chiudere.
    # Aspetto solo quando non ci sono più acquisti possibili, così non tolgo controlli alla strategia.
    done = now >= last_entry or set(state["entered"]) >= set(p.symbols)
    wait = (closeout - now).total_seconds()
    if not dry_run and L.held() and done and 0 < wait <= WAIT_MINUTES * 60:
        print(f"Aspetto le {closeout:%H:%M} di New York per chiudere le posizioni.")
        time.sleep(wait + 5)
        L.apply_fills(api)
        close_day()

    if not dry_run:
        L.save()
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
                "\n\nCosti ipotizzati: 5 punti base per ogni acquisto o vendita. Quota 10.000 $.\n")
        (ROOT / "data" / "intraday-backtest.md").write_text(text)
        print(text)


if __name__ == "__main__":
    main()
