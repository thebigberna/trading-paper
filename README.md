# trading-paper

Cinque bot che girano insieme su **un solo conto simulato** [Alpaca Paper Trading](https://alpaca.markets/)
da 100.000 $ (soldi finti, prezzi veri), per capire con i numeri quale approccio funziona e come migliorarlo.

> Non è un consiglio finanziario. I risultati passati e quelli simulati non garantiscono quelli futuri.

| Bot | Cosa fa | Quanto spesso | Quota |
|---|---|---|---|
| **Mensile** | ruota tra 7 ETF in tendenza (USA, Europa, Italia, oro, titoli di Stato), stop al -10% | ribilancia una volta al mese, controlla ogni giorno | 40.000 $ |
| **Momentum** | strategia di esempio di [Lumibot](https://github.com/Lumiwealth/lumibot): tiene il migliore tra SPY, VEU e AGG degli ultimi 2 giorni | ogni 2 giorni di borsa | 20.000 $ |
| **Giornata 15m** | rottura del range di apertura su SPY e QQQ, chiude tutto la sera | ogni 15 minuti in orario di borsa | 10.000 $ |
| **Giornata 1h** | stessa regola | ogni ora | 10.000 $ |
| **Volatile** | Bitcoin, Ethereum, Solana in tendenza, stop al -12% | ogni 4 ore, anche nel weekend | 5.000 $ |
| *Riserva* | per QuantConnect più avanti o per rafforzare il bot migliore | | 15.000 $ |

Le quote sono in `bot/config.py` (`ALLOCATIONS`).

## Un conto, cinque sottoconti

Ogni bot ha un sottoconto virtuale (`data/<bot>/ledger.json`): la sua liquidità e le sue quantità di ogni titolo.
Ogni ordine porta un'etichetta che inizia con il nome del bot (es. `mensile-buy-SPY-…`), e ogni bot conta
solo gli ordini eseguiti con la sua etichetta, compresi gli stop scattati quando era spento.

- Due bot possono tenere lo stesso titolo (es. SPY): ognuno vende solo la sua parte.
- Un bot non vende mai più di quanto è suo e di quanto c'è davvero sul conto, e non compra oltre la sua liquidità.
- Nessun bot usa "chiudi tutto" o "cancella tutti gli ordini": toccherebbe anche gli altri.
- Alpaca rifiuta un acquisto se sul conto c'è uno stop di vendita aperto sullo stesso titolo, anche di un altro bot.
  Per comprare, un bot sospende quello stop per qualche secondo e poi lo rimette uguale (`bot/orders.py`).
- La commissione crypto (0,25%) è trattenuta su ciò che si riceve e viene tolta dal sottoconto a ogni operazione.

**Ricaricare un bot:** aumenta la sua cifra in `ALLOCATIONS`. La differenza è registrata come versamento,
non come guadagno, quindi i rendimenti restano corretti. Se il conto paper non ha abbastanza liquidità,
su Alpaca puoi azzerarlo (Reset) con il capitale che vuoi.

**Se il conto paper viene azzerato** (o qualcuno vende a mano), i bot se ne accorgono perché le loro posizioni
non ci sono più: ripartono da capo con la loro quota, scrivono "RIPARTENZA" nel registro e lo storico resta.
Nei rendimenti la ripartenza non conta né come guadagno né come perdita.

## Le strategie

**Mensile.** Ogni primo giorno di borsa del mese guarda SPY, QQQ, IWM, VGK (Europa), EWI (Italia), GLD e TLT.
Scarta quelli sotto la media dei 200 giorni o in perdita negli ultimi 6 mesi, tiene i 3 migliori
(un terzo ciascuno) e mette il resto in BIL (quasi liquidità). VGK ed EWI sono in dollari: conta anche il cambio.
Ogni ETF (tranne BIL) ha uno stop al -10% dal massimo sul server di Alpaca, rinnovato ogni giorno alle 16:00
italiane (con le quote frazionarie Alpaca accetta solo stop giornalieri: la prima mezz'ora resta scoperta).
Dopo uno stop quella parte resta in liquidità fino al mese dopo.

**Momentum (esempio Lumibot).** La regola di `lumibot/example_strategies/stock_momentum.py`, riscritta qui:
il programma Lumibot vede tutte le posizioni del conto e sul conto condiviso venderebbe anche quelle degli altri.
Ogni 2 giorni di borsa tiene il 100% nel migliore tra SPY, VEU e AGG degli ultimi 2 giorni, in quote intere.
Nessuno stop, come nell'originale.

**Giornata (15 minuti e 1 ora).** Dalle 9:30 alle 10:00 di New York (15:30-16:00 in Italia) segna massimo e minimo
di SPY e QQQ. Dalle 10:00 alle 15:00, se il prezzo supera il massimo, compra e mette subito uno stop sul minimo.
Un acquisto per ETF al giorno. Dalle 15:30 vende tutto il suo: di notte non tiene niente.
Nelle mezze giornate (chiusura alle 13:00) vende dalle 12:30. Siccome GitHub può saltare dei giri, un giro che parte
nell'ultima ora e mezza con posizioni aperte e nessun acquisto ancora possibile resta acceso e chiude lui.
Se saltano tutti i giri del pomeriggio la posizione resta fino al mattino dopo, ma con lo stop attivo.
Il conto è sopra i 25.000 $, quindi la regola americana sui "pattern day trader" non blocca gli ordini.

**Volatile.** Ogni 4 ore tiene le 2 crypto più forti dell'ultima settimana tra BTC, ETH e SOL, se sono sopra la
media dei 20 giorni. Stop-limit al -12% dal massimo (se il prezzo lo salta, vende a mercato al giro dopo); dopo uno stop quella crypto resta fuori 3 giorni.
Nel backtest la stessa regola è provata anche su ETF a leva tripla (TQQQ, SOXL), mai sul conto.

## Come attivarlo

1. Crea un account su alpaca.markets (basta l'email) e apri **Paper Trading** con 100.000 $.
2. Genera le chiavi API del conto paper (Key e Secret).
3. Nel repository GitHub: **Settings → Secrets and variables → Actions → New repository secret**,
   crea `ALPACA_KEY` e `ALPACA_SECRET` (le chiavi del conto paper).
4. In **Actions** lancia a mano "Backtest" e ogni bot con l'opzione di prova attiva.
5. Da lì in poi i bot girano da soli e salvano tutto in `data/`.

## Dashboard

Una pagina web con una scheda per bot, il grafico di tutti i bot contro "compra e tieni SPY" e le ultime
operazioni. Si rigenera ogni volta che un bot salva dati nuovi: `https://<utente>.github.io/trading-paper/`.

1. **Settings → General → Danger Zone → Change visibility → Public.** Con il piano gratuito GitHub Pages
   funziona solo sui repository pubblici: chiunque abbia il link vede codice, dashboard e registri.
   Le chiavi Alpaca restano segrete (sono nei Secrets, mai nel codice).
2. **Settings → Pages → Build and deployment → Source: GitHub Actions.**
3. In **Actions** lancia "Dashboard (a mano)" per la prima pubblicazione.

## Rapporto mensile

Il 5 di ogni mese viene scritto un rapporto in `data/reports/` e si apre una issue su GitHub (ti arriva un'email):
il mercato, il confronto dei bot, i difetti osservati con possibili correzioni, le varianti delle strategie
ricalcolate sui dati storici. I bot non si modificano da soli: si cambia una regola al massimo ogni 3 mesi,
solo se un difetto si ripete e la correzione regge anche sul backtest lungo.

## File

| File | Cosa contiene |
|---|---|
| `bot/config.py` | parametri del bot mensile e quote dei bot |
| `bot/ledger.py` | i sottoconti dei bot sul conto condiviso |
| `bot/orders.py` | acquisti sul conto condiviso, con gli stop degli altri sospesi e rimessi |
| `bot/strategy.py`, `bot/run.py` | bot mensile |
| `bot/momentum.py` | bot Momentum (esempio Lumibot) |
| `bot/intraday.py` | bot di giornata e suo backtest |
| `bot/volatile.py` | bot volatile e backtest con ETF a leva |
| `bot/backtest.py` | backtest del bot mensile |
| `bot/report.py` | rapporto mensile |
| `bot/dashboard.py` | pagina della dashboard |
| `data/<bot>/journal.csv` | una riga al giorno: valore, versamenti, ripartenze, posizioni |
| `data/<bot>/trades.csv` | ogni ordine eseguito, stop compresi |
| `data/reports/` | i rapporti mensili |

## Prova in locale

```bash
pip install -r requirements.txt
python -m unittest -v
ALPACA_API_KEY=... ALPACA_API_SECRET=... python -m bot.run --dry-run
```
