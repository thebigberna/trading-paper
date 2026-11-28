"""La strategia: rotazione mensile tra ETF con filtro di tendenza.

Regola, ogni inizio mese:
1. Per ogni ETF calcolo il rendimento degli ultimi ~6 mesi (momentum)
   e controllo se il prezzo è sopra la media degli ultimi 200 giorni.
2. Tengo solo gli ETF in tendenza positiva (sopra la media E momentum > 0).
3. Fra questi scelgo i migliori `top_n` per momentum, ciascuno con peso 1/top_n.
4. Le "caselle" rimaste vuote vanno nell'ETF difensivo (quasi liquidità).

Nei mercati in forte calo il bot finisce quasi tutto in difensivo:
è il suo modo di limitare le perdite, al prezzo di rientrare in ritardo.
"""
import pandas as pd

from .config import StrategyParams


def target_weights(closes: pd.DataFrame, p: StrategyParams) -> dict:
    """closes: prezzi di chiusura giornalieri (righe = date, colonne = simboli),
    usando SOLO dati già noti al momento della decisione."""
    scores = {}
    for sym in p.universe:
        if sym not in closes:
            continue
        s = closes[sym].dropna()
        if len(s) < p.lookback_days:
            continue
        last = s.iloc[-1]
        sma = s.iloc[-p.sma_days:].mean()
        mom = last / s.iloc[-1 - p.momentum_days] - 1
        if last > sma and mom > 0:
            scores[sym] = mom

    chosen = sorted(scores, key=scores.get, reverse=True)[: p.top_n]
    w = 1.0 / p.top_n
    weights = {sym: w for sym in chosen}
    leftover = 1.0 - w * len(chosen)
    if leftover > 1e-9:
        weights[p.defensive] = weights.get(p.defensive, 0.0) + leftover
    return weights


def plan_orders(weights: dict, positions: dict, equity: float, p: StrategyParams) -> list:
    """Trasforma i pesi obiettivo in ordini in dollari (frazionari).

    positions: simbolo -> valore di mercato attuale in USD
    Ritorna una lista di (simbolo, 'buy'|'sell', importo_usd); prima le vendite,
    così le vendite liberano la liquidità per gli acquisti.
    """
    symbols = set(weights) | set(positions)
    orders = []
    for sym in symbols:
        target = weights.get(sym, 0.0) * equity
        current = positions.get(sym, 0.0)
        diff = target - current
        if abs(diff) < p.min_trade_usd:
            continue
        if weights.get(sym, 0.0) == 0.0:
            orders.append((sym, "sell_all", current))
        elif diff < 0:
            orders.append((sym, "sell", -diff))
        else:
            orders.append((sym, "buy", diff))
    order_rank = {"sell_all": 0, "sell": 1, "buy": 2}
    orders.sort(key=lambda o: (order_rank[o[1]], o[0]))
    return orders


def stop_price(peak: float, p: StrategyParams) -> float | None:
    """Prezzo sotto il quale scatta la vendita di protezione."""
    if not p.stop_pct:
        return None
    return round(peak * (1 - p.stop_pct), 2)


def update_peaks(peaks: dict, prices: dict, p: StrategyParams) -> dict:
    """Massimo raggiunto da ogni ETF tenuto (escluso il difensivo) da quando lo teniamo."""
    return {sym: max(peaks.get(sym, price), price)
            for sym, price in prices.items() if sym != p.defensive}
