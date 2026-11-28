# trading-paper

Bot di trading **simulato** su [Alpaca Paper Trading](https://alpaca.markets/): soldi finti, prezzi veri.
Lo scopo è vedere per qualche mese come si comporta una regola semplice, prima di decidere se rischiare soldi veri.

> Non è un consiglio finanziario. I risultati passati e quelli simulati non garantiscono quelli futuri.

## La strategia, in parole semplici

Ogni primo giorno di borsa del mese il bot guarda 6 ETF molto diffusi
(SPY azioni USA, QQQ Nasdaq, IWM small cap, EFA azioni estere, GLD oro, TLT titoli di Stato lunghi):

1. scarta quelli in calo: prezzo sotto la media degli ultimi 200 giorni, oppure in perdita negli ultimi 6 mesi;
2. dei rimasti tiene i 3 andati meglio negli ultimi 6 mesi, un terzo del capitale ciascuno;
3. se ne restano meno di 3, la parte avanzata va in BIL (titoli di Stato USA a 1-3 mesi, quasi liquidità).

Negli altri giorni non fa niente, registra solo il valore del conto.
Fa pochi ordini (al massimo una manciata al mese), così le commissioni e gli errori pesano poco.

**Cosa aspettarsi.** In un mercato che sale sempre, il semplice "compra e tieni SPY" di solito fa meglio.
Questa regola serve soprattutto a perdere meno nei crolli lunghi (tipo 2008 o 2022), e in cambio rientra in ritardo.

## Come attivarlo

1. Crea un account su alpaca.markets (basta l'email) e apri la sezione **Paper Trading**.
2. Genera una coppia di chiavi API (API Key e Secret) per il conto paper.
3. Nel repository GitHub: **Settings → Secrets and variables → Actions → New repository secret**, crea
   `ALPACA_API_KEY` e `ALPACA_API_SECRET` con le due chiavi.
4. In **Actions** lancia a mano "Backtest" per vedere come sarebbe andata dal 2016, e "Bot giornaliero"
   con l'opzione di prova attiva per vedere cosa farebbe.
5. Da lì in poi il bot gira da solo ogni giorno feriale alle 16:00 ora italiana e salva i risultati in `data/`.

## File

| File | Cosa contiene |
|---|---|
| `bot/strategy.py` | la regola di scelta degli ETF |
| `bot/config.py` | i parametri (ETF, quanti tenerne, finestre di calcolo) |
| `bot/run.py` | l'esecuzione giornaliera sul conto |
| `bot/backtest.py` | la simulazione sui dati storici, confrontata con "compra e tieni SPY" |
| `data/journal.csv` | il valore del conto giorno per giorno |
| `data/trades.csv` | ogni ordine inviato |
| `data/backtest.md` | l'ultimo risultato del backtest |

## Sicurezza

Il bot usa **solo** il conto paper. Per puntarlo su un conto reale bisogna impostare di proposito
la variabile `ALPACA_LIVE=si-sono-sicuro`: non succede per errore.
Non usa mai la leva: compra solo con la liquidità che c'è davvero.

## Prova in locale

```bash
pip install -r requirements.txt
python -m unittest -v
ALPACA_API_KEY=... ALPACA_API_SECRET=... python -m bot.run --dry-run
```
