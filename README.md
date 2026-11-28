# trading-paper

Tre bot che girano in parallelo su conti simulati diversi, per capire con i numeri quale approccio funziona:

| Bot | Cosa fa | Quanto spesso |
|---|---|---|
| **Mensile** | ruota tra 7 ETF in tendenza (USA, Europa, Italia, oro, titoli di Stato), con stop al -10% | ribilancia una volta al mese, controlla una volta al giorno |
| **Giornata 15m** | rottura del range di apertura su SPY e QQQ, chiude tutto la sera | ogni 15 minuti in orario di borsa |
| **Giornata 1h** | stessa regola | ogni ora |
| **Volatile** | Bitcoin, Ethereum, Solana in tendenza, stop al -12%, budget 1.000 $ | ogni 4 ore, anche nel weekend |

Nel backtest il bot volatile viene provato anche sugli ETF a leva tripla (TQQQ, SOXL), ma solo sui dati storici.

Bot di trading **simulato** su [Alpaca Paper Trading](https://alpaca.markets/): soldi finti, prezzi veri.
Lo scopo è vedere per qualche mese come si comporta una regola semplice, prima di decidere se rischiare soldi veri.

> Non è un consiglio finanziario. I risultati passati e quelli simulati non garantiscono quelli futuri.

## La strategia, in parole semplici

Ogni primo giorno di borsa del mese il bot guarda 7 ETF molto diffusi quotati negli USA
(SPY azioni USA, QQQ Nasdaq, IWM small cap, VGK Europa, EWI Italia, GLD oro, TLT titoli di Stato lunghi).
VGK ed EWI sono in dollari, quindi il risultato dipende anche dal cambio euro/dollaro:

1. scarta quelli in calo: prezzo sotto la media degli ultimi 200 giorni, oppure in perdita negli ultimi 6 mesi;
2. dei rimasti tiene i 3 andati meglio negli ultimi 6 mesi, un terzo del capitale ciascuno;
3. se ne restano meno di 3, la parte avanzata va in BIL (titoli di Stato USA a 1-3 mesi, quasi liquidità).

**Stop di protezione.** Per ogni ETF (tranne BIL) il bot tiene su Alpaca un ordine di vendita automatico
al -10% dal massimo raggiunto da quando lo possiede. L'ordine scatta da solo sul server di Alpaca, anche
quando il bot non è in esecuzione. Dopo uno stop quella parte resta in liquidità fino al mese dopo.
Limite da conoscere: con le quote frazionarie Alpaca accetta solo stop validi per la giornata, quindi il
bot li rinnova a ogni esecuzione (16:00 ora italiana) e la prima mezz'ora di borsa resta scoperta.

Negli altri giorni non fa altro, registra solo il valore del conto.
Fa pochi ordini (al massimo una manciata al mese), così le commissioni e gli errori pesano poco.

**Cosa aspettarsi.** In un mercato che sale sempre, il semplice "compra e tieni SPY" di solito fa meglio.
Questa regola serve soprattutto a perdere meno nei crolli lunghi (tipo 2008 o 2022), e in cambio rientra in ritardo.

## Il bot di giornata

Ogni giorno di borsa (orari di New York): dalle 9:30 alle 10:00 segna massimo e minimo di SPY e QQQ.
Dalle 10:00 alle 15:00, se il prezzo supera il massimo, compra e aggancia subito uno stop sul minimo
(lo stop è sul server di Alpaca, scatta anche tra un controllo e l'altro). Al massimo un acquisto per ETF
al giorno. Dalle 15:30 chiude tutto, quindi di notte non tiene niente.

Usa un budget di 3.000 $, come se fossero i tuoi soldi veri, senza leva. Il conto paper va però creato
con almeno 30.000 $: sotto i 25.000 $ Alpaca applica anche al paper la regola americana sui "pattern day
trader" e bloccherebbe gli ordini. Il bot usa comunque solo i suoi 3.000 $.

Le due versioni (15 minuti e 1 ora) sono identiche: cambia solo la frequenza dei controlli.
GitHub può ritardare un'esecuzione di 5-15 minuti; il backtest ne tiene conto.

## Come attivarlo

1. Crea un account su alpaca.markets (basta l'email) e apri la sezione **Paper Trading**.
2. Crea quattro conti paper: uno per il bot mensile (100.000 $) due per i bot di giornata (30.000 $ ciascuno) e uno per il bot volatile (qualsiasi cifra: ne usa solo 1.000 $).
   Per ognuno genera una coppia di chiavi API (Key e Secret).
3. Nel repository GitHub: **Settings → Secrets and variables → Actions → New repository secret**, crea:
   - `ALPACA_API_KEY`, `ALPACA_API_SECRET` (bot mensile)
   - `ALPACA_INTRADAY15_KEY`, `ALPACA_INTRADAY15_SECRET` (giornata, 15 minuti)
   - `ALPACA_INTRADAY1H_KEY`, `ALPACA_INTRADAY1H_SECRET` (giornata, 1 ora)
   - `ALPACA_CRYPTO_KEY`, `ALPACA_CRYPTO_SECRET` (bot volatile, un quarto conto paper)
4. In **Actions** lancia a mano "Backtest" per vedere come sarebbe andata dal 2016, e "Bot giornaliero"
   con l'opzione di prova attiva per vedere cosa farebbe.
5. Da lì in poi il bot gira da solo ogni giorno feriale alle 16:00 ora italiana e salva i risultati in `data/`.

## Dashboard

Una pagina web con l'andamento di tutti i bot, il confronto con "compra e tieni SPY", cosa tiene
ogni bot e le ultime operazioni. Si rigenera da sola ogni volta che un bot salva dati nuovi e si apre
da telefono o computer all'indirizzo `https://<utente>.github.io/trading-paper/`.

Per attivarla (una volta sola):

1. **Settings → General → Danger Zone → Change visibility → Public.** Con il piano gratuito GitHub Pages
   funziona solo sui repository pubblici: chiunque abbia il link vede codice, dashboard e registri.
   Le chiavi Alpaca restano segrete (sono nei Secrets, mai nel codice).
2. **Settings → Pages → Build and deployment → Source: GitHub Actions.**
3. In **Actions** lancia "Dashboard (a mano)" per la prima pubblicazione.

## Rapporto mensile

Il 5 di ogni mese viene scritto un rapporto in `data/reports/` e apre una issue su GitHub
(quindi ti arriva anche un'email). Dentro trovi:

- **il mercato**: come sono andati i 6 ETF a 1, 3 e 6 mesi, quali sono in tendenza e quali ha scelto il bot;
- **l'andamento**: il conto contro il semplice "compra e tieni SPY", e la perdita massima dal picco;
- **i difetti osservati**, ciascuno con il perché e una possibile correzione: resta indietro rispetto al mercato,
  perdita dal picco oltre il 10%, ETF scelti troppo simili tra loro, troppo tempo in difensivo,
  ETF comprati e rivenduti troppo in fretta;
- **il confronto dei tre bot** e del "compra e tieni SPY": rendimento, perdita massima, numero di operazioni;
- **le versioni del bot di giornata** (15 minuti, 1 ora, range di 15 o 60 minuti) sugli ultimi 6 mesi a 5 minuti;
- **le varianti**: la stessa strategia con 2 o 4 ETF, momentum a 3 o 12 mesi, media a 100 giorni,
  ricalcolate sul backtest dal 2016, per vedere se qualcosa avrebbe funzionato meglio.

Il bot non si modifica da solo. Leggiamo il rapporto insieme e, se un difetto si ripete e una correzione
regge anche sul backtest lungo, cambiamo il codice. Ha senso farlo al massimo ogni 3 mesi: un mese
di borsa è troppo poco per distinguere un difetto vero dalla sfortuna.

## File

| File | Cosa contiene |
|---|---|
| `bot/strategy.py` | la regola di scelta degli ETF |
| `bot/config.py` | i parametri (ETF, quanti tenerne, finestre di calcolo) |
| `bot/run.py` | l'esecuzione giornaliera sul conto |
| `bot/intraday.py` | il bot di giornata e il suo backtest |
| `data/intraday-15m/`, `data/intraday-1h/` | registro e operazioni dei bot di giornata |
| `bot/volatile.py` | il bot volatile (crypto) e il backtest con ETF a leva |
| `bot/report.py` | il rapporto mensile con difetti e varianti |
| `bot/backtest.py` | la simulazione sui dati storici, confrontata con "compra e tieni SPY" |
| `data/journal.csv` | il valore del conto giorno per giorno |
| `data/trades.csv` | ogni ordine inviato |
| `bot/dashboard.py` | la pagina della dashboard |
| `data/reports/` | i rapporti mensili |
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
