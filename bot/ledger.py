"""Conti separati per ogni bot sullo stesso conto Alpaca.

Il conto paper è uno solo (100.000 $), ma ogni bot ha il suo "sottoconto" virtuale:
una quota di capitale, la sua liquidità e le sue quantità di ogni titolo.
Ogni ordine porta un'etichetta che inizia con il nome del bot (es. "mensile-buy-SPY-…"):
leggendo gli ordini eseguiti con la sua etichetta, ogni bot aggiorna solo il proprio sottoconto.

Regole di sicurezza:
- un bot non vende mai più di quanto risulta suo E di quanto c'è davvero sul conto (niente vendite allo scoperto);
- un bot non compra mai oltre la sua liquidità;
- se il conto viene azzerato (reset del paper) o modificato a mano, il bot se ne accorge,
  riparte da capo con la sua quota e lo scrive nel registro: lo storico resta nel repository;
- se la quota viene aumentata (ricarica), la differenza è registrata come versamento,
  non come guadagno, così i rendimenti restano corretti.
"""
import csv
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .alpaca import norm_symbol

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

# Commissione crypto di Alpaca (fascia più bassa), trattenuta su ciò che si riceve:
# comprando arriva un po' meno crypto, vendendo arrivano un po' meno dollari.
CRYPTO_FEE = 0.0025
# Quanto indietro rileggere gli ordini: Alpaca filtra sulla data di invio, quindi uno stop inviato
# il venerdì e scattato deve essere ancora visibile dopo un weekend lungo o qualche giro saltato.
LOOKBACK_DAYS = 10
# Differenze più piccole di così tra sottoconto e conto vero sono arrotondamenti: ci si allinea.
TOLERANCE = 0.01

CLOSED = ("filled", "canceled", "expired", "rejected")

TRADE_HEADER = ["time", "symbol", "side", "qty", "price", "usd", "kind", "order_id"]
JOURNAL_HEADER = ["date", "value", "flow", "segment", "positions", "note"]


def order_kind(order: dict, bot: str) -> str:
    """'giornata-15m-stop-SPY-123' -> 'stop' (il nome del bot può contenere trattini)."""
    cid = order.get("client_order_id") or ""
    return cid[len(bot) + 1:].split("-")[0] if cid.startswith(bot + "-") else ""


def cancel_and_wait(api, orders: list, tries: int = 15, pause: float = 1):
    """Cancella e aspetta la conferma: finché non arriva, Alpaca tiene bloccate le quote dell'ordine."""
    for o in orders:
        api.cancel_order(o["id"])
    pending = {o["id"] for o in orders}
    for i in range(tries):
        pending = {oid for oid in pending if api.get_order(oid)["status"] not in CLOSED}
        if not pending:
            return
        time.sleep(pause)
    print(f"  {len(pending)} ordini non ancora cancellati")


def append_csv(path: Path, header: list, row: list):
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(header)
        w.writerow(row)


@dataclass
class Ledger:
    bot: str
    allocation: float = 0.0          # quota assegnata finora (somma dei versamenti)
    cash: float = 0.0
    holdings: dict = field(default_factory=dict)  # simbolo -> quantità
    segment: int = 1                 # aumenta a ogni ripartenza da capo
    account_id: str = ""
    created: str = ""                # quando è nato il sottoconto: gli ordini più vecchi non sono suoi
    seen: list = field(default_factory=list)      # ordini già contati (ultimi 2000)
    pending_flow: float = 0.0        # versamenti da segnare nel prossimo registro
    pending_note: str = ""
    new_trades: list = field(default_factory=list)  # righe di trades.csv, scritte solo da save()

    # ---------- file ----------

    @property
    def folder(self) -> Path:
        return DATA / self.bot

    @classmethod
    def load(cls, bot: str) -> "Ledger":
        path = DATA / bot / "ledger.json"
        if path.exists():
            return cls(**json.loads(path.read_text()))
        return cls(bot=bot)

    def save(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        self.seen = self.seen[-2000:]
        self.holdings = {s: q for s, q in self.holdings.items() if q > 1e-9}
        for row in self.new_trades:
            append_csv(self.folder / "trades.csv", TRADE_HEADER, row)
        self.new_trades = []
        data = {k: v for k, v in self.__dict__.items() if k != "new_trades"}
        (self.folder / "ledger.json").write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")

    # ---------- capitale ----------

    def sync_allocation(self, target: float):
        """Applica la quota di config: la prima volta, o se è stata aumentata/diminuita."""
        if not self.created:
            self.created = now_iso()
        delta = round(target - self.allocation, 2)
        if abs(delta) >= 0.01:
            self.cash += delta
            self.allocation = target
            self.pending_flow += delta
            self.pending_note = (self.pending_note + f" quota {'+' if delta > 0 else ''}{delta:,.0f} $;").strip()

    def restart(self, reason: str):
        """Ripartenza da capo: il conto è stato azzerato o non torna più con i numeri del bot."""
        self.segment += 1
        self.holdings = {}
        self.cash = self.allocation
        self.created = now_iso()  # gli ordini di prima appartengono al segmento chiuso
        self.pending_note = (self.pending_note + f" RIPARTENZA: {reason};").strip()

    # ---------- ordini ----------

    def client_id(self, kind: str, symbol: str) -> str:
        return f"{self.bot}-{kind}-{symbol.replace('/', '')}-{int(time.time() * 1000)}"

    def owns(self, order: dict) -> bool:
        return (order.get("client_order_id") or "").startswith(self.bot + "-")

    def apply_fills(self, api) -> list:
        """Legge gli ordini chiusi del bot (anche gli stop scattati) e aggiorna il sottoconto.
        Non scrive file: se il bot si ferma prima di save(), il giro dopo rilegge tutto da capo."""
        # Gli ordini già contati sono in `seen` e non vengono contati due volte.
        since = (datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)).isoformat(timespec="seconds")
        if self.created and self.created > since:
            since = self.created
        orders = api.orders("closed", after=since)
        applied = []
        flat = []
        for o in orders:
            flat.append(o)
            flat += o.get("legs") or []
        for o in flat:
            if not self.owns(o) or o["id"] in self.seen:
                continue
            qty = float(o.get("filled_qty") or 0)
            if qty <= 0:
                self.seen.append(o["id"])
                continue
            price = float(o["filled_avg_price"])
            sym = norm_symbol(o["symbol"])
            fee = CRYPTO_FEE if "/" in sym else 0.0
            if o["side"] == "buy":
                self.holdings[sym] = self.holdings.get(sym, 0.0) + qty * (1 - fee)
                self.cash -= qty * price
            else:
                self.holdings[sym] = self.holdings.get(sym, 0.0) - qty
                self.cash += qty * price * (1 - fee)
            when = o.get("filled_at") or o.get("updated_at") or ""
            self.new_trades.append([when[:19], sym, o["side"], f"{qty:.6f}", f"{price:.4f}", f"{qty * price:.2f}",
                                    order_kind(o, self.bot), o["id"]])
            self.seen.append(o["id"])
            applied.append(o)
        return applied

    def wait_and_apply(self, api, order_ids: list, tries: int = 12, pause: float = 5) -> list:
        """Aspetta che gli ordini appena inviati siano chiusi, poi aggiorna il sottoconto."""
        pending = set(order_ids)
        for _ in range(tries):
            if not pending:
                break
            for oid in list(pending):
                if api.get_order(oid)["status"] in CLOSED:
                    pending.discard(oid)
            if pending:
                time.sleep(pause)
        return self.apply_fills(api)

    def open_orders(self, api) -> list:
        return [o for o in api.orders("open") if self.owns(o)]

    def cancel_own(self, api, kind: str | None = None):
        cancel_and_wait(api, [o for o in self.open_orders(api) if kind is None or order_kind(o, self.bot) == kind])

    def held(self) -> list:
        return [s for s, q in self.holdings.items() if q > 1e-9]

    # ---------- controlli ----------

    def check_consistency(self, api, account: dict) -> bool:
        """True se ripartito da capo. Il conto vero deve contenere ALMENO quello che il bot crede suo."""
        if self.account_id and account.get("id") and account["id"] != self.account_id:
            self.restart("conto Alpaca diverso")
            self.account_id = account["id"]
            return True
        self.account_id = account.get("id", self.account_id)
        real = api.positions_detail()
        missing = []
        for s, q in self.holdings.items():
            have = real.get(s, {}).get("qty", 0)
            if q <= 1e-6 or have >= q:
                continue
            if have < q * (1 - TOLERANCE):
                missing.append(s)
            else:
                self.holdings[s] = have  # arrotondamenti e commissioni: non è un azzeramento
        if missing:
            self.restart("posizioni sparite dal conto (" + ", ".join(missing) + "), forse un reset del paper")
            return True
        return False

    def sellable(self, symbol: str, real_qty: float) -> float:
        return max(0.0, min(self.holdings.get(symbol, 0.0), real_qty))

    def value(self, prices: dict) -> float:
        return self.cash + sum(q * prices.get(s, 0.0) for s, q in self.holdings.items())

    # ---------- registro ----------

    def write_journal(self, date: str, prices: dict, extra: dict | None = None, note: str = ""):
        """Una riga al giorno: valore del sottoconto, versamenti, segmento, posizioni."""
        jpath = self.folder / "journal.csv"
        if jpath.exists() and jpath.read_text().splitlines()[-1].startswith(date + ","):
            return False
        positions = {s: round(q * prices.get(s, 0.0), 2) for s, q in sorted(self.holdings.items()) if q > 1e-9}
        header = JOURNAL_HEADER + list((extra or {}).keys())
        append_csv(jpath, header, [date, f"{self.value(prices):.2f}", f"{self.pending_flow:.2f}", self.segment,
                                   json.dumps(positions), (self.pending_note + " " + note).strip()] + list((extra or {}).values()))
        self.pending_flow, self.pending_note = 0.0, ""
        return True


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
