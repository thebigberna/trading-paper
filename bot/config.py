"""Parametri della strategia e delle connessioni.

I parametri sono fissati PRIMA di guardare i risultati del conto simulato.
Cambiarli inseguendo i risultati passati porta a una strategia "su misura"
del passato che poi delude nel futuro (overfitting).
"""
import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class StrategyParams:
    # ETF molto liquidi quotati negli USA: azioni USA, Nasdaq, small cap, Europa, Italia,
    # oro, titoli di Stato USA lunghi. VGK ed EWI sono in dollari: conta anche il cambio euro/dollaro.
    universe: tuple = ("SPY", "QQQ", "IWM", "VGK", "EWI", "GLD", "TLT")
    # Dove va la parte "non investita": ETF di titoli di Stato USA a 1-3 mesi (quasi liquidità).
    defensive: str = "BIL"
    top_n: int = 3              # quanti ETF tenere al massimo
    sma_days: int = 200         # media mobile per il filtro di tendenza
    momentum_days: int = 126    # circa 6 mesi di borsa
    cost_bps: float = 10.0      # costo stimato per operazione (spread + slittamento), in punti base
    min_trade_usd: float = 5.0  # sotto questa cifra non vale la pena fare l'ordine
    # Stop di protezione: vende un ETF se scende di questa percentuale dal suo massimo
    # da quando lo teniamo. None = nessuno stop. Dopo uno stop si resta fuori fino al mese dopo.
    stop_pct: float | None = 0.10

    @property
    def all_symbols(self) -> tuple:
        return tuple(self.universe) + (self.defensive,)

    @property
    def lookback_days(self) -> int:
        return max(self.sma_days, self.momentum_days) + 1


PARAMS = StrategyParams()

# Come sono divisi i 100.000 $ del conto paper tra i bot (il resto è riserva).
# Per ricaricare un bot basta aumentare la sua cifra: la differenza viene registrata
# come versamento, non come guadagno.
ALLOCATIONS = {
    "mensile": 40_000,
    "momentum": 20_000,       # strategia di esempio di Lumibot
    "giornata-15m": 10_000,
    "giornata-1h": 10_000,
    "volatile": 5_000,
}
RESERVE_NOTE = "15.000 $ di riserva, per QuantConnect più avanti o per rafforzare il bot migliore"

PAPER_URL = "https://paper-api.alpaca.markets"
LIVE_URL = "https://api.alpaca.markets"
DATA_URL = "https://data.alpaca.markets"


@dataclass(frozen=True)
class Credentials:
    key: str
    secret: str
    base_url: str = PAPER_URL
    data_feed: str = field(default="sip")


def load_credentials() -> Credentials:
    key = os.environ.get("ALPACA_API_KEY", "")
    secret = os.environ.get("ALPACA_API_SECRET", "")
    if not key or not secret:
        raise SystemExit("Mancano ALPACA_API_KEY e ALPACA_API_SECRET (vedi README).")
    # Blocco di sicurezza: si usa il conto reale SOLO se lo chiedi in modo esplicito.
    live = os.environ.get("ALPACA_LIVE", "").strip().lower() == "si-sono-sicuro"
    return Credentials(
        key=key,
        secret=secret,
        base_url=LIVE_URL if live else PAPER_URL,
        data_feed=os.environ.get("ALPACA_DATA_FEED", "sip"),
    )
