"""Dashboard: una pagina web statica con l'andamento di tutti i bot.

Legge i file in data/ e scrive site/index.html (nessuna dipendenza esterna:
grafici in SVG, la pagina funziona anche offline). Viene rigenerata da GitHub
dopo ogni esecuzione di un bot.

Uso:
    python -m bot.dashboard
"""
import html
import math
import json
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SITE = ROOT / "site"

# nome, cartella in data/, colore
BOTS = [
    ("Mensile (ETF + Europa + stop)", "mensile", "#2563eb"),
    ("Momentum (esempio Lumibot)", "momentum", "#059669"),
    ("Giornata, ogni 15 minuti", "giornata-15m", "#d97706"),
    ("Giornata, ogni ora", "giornata-1h", "#7c3aed"),
    ("Volatile (crypto)", "volatile", "#dc2626"),
]
SPY_COLOR = "#6b7280"


def _read(path: Path) -> pd.DataFrame:
    try:
        return pd.read_csv(path) if path.exists() else pd.DataFrame()
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def growth_index(j: pd.DataFrame) -> pd.Series:
    """Crescita di 1 $ nel tempo, senza contare versamenti e ripartenze come guadagni o perdite."""
    if j.empty or "value" not in j:
        return pd.Series(dtype=float)
    j = j.assign(date=pd.to_datetime(j["date"])).sort_values("date")
    v = pd.to_numeric(j["value"], errors="coerce")
    flow = pd.to_numeric(j["flow"], errors="coerce").fillna(0) if "flow" in j else 0.0
    seg = j["segment"] if "segment" in j else pd.Series(1, index=j.index)
    prev = v.shift(1)
    r = ((v - flow) / prev - 1).where((seg == seg.shift(1)) & (prev > 0), 0.0).fillna(0.0)
    return pd.Series((1 + r).cumprod().values, index=j["date"].values)


def load(data: Path = DATA):
    bots = []
    for name, folder, color in BOTS:
        j, t = _read(data / folder / "journal.csv"), _read(data / folder / "trades.csv")
        idx = growth_index(j)
        positions, value, restarts = {}, None, 0
        if not j.empty:
            value = float(j["value"].iloc[-1])
            restarts = int(pd.to_numeric(j.get("segment", 1), errors="coerce").max() or 1) - 1
            try:
                positions = json.loads(j["positions"].iloc[-1])
            except (ValueError, TypeError, KeyError):
                pass
        bots.append({"name": name, "series": idx, "value": value, "trades": t, "positions": positions,
                     "color": color, "restarts": restarts})
    monthly = _read(data / "mensile" / "journal.csv")
    spy = pd.Series(dtype=float)
    if not monthly.empty and "spy" in monthly:
        spy = pd.Series(pd.to_numeric(monthly["spy"], errors="coerce").values,
                        index=pd.to_datetime(monthly["date"])).dropna().sort_index()
    return bots, spy


def summary(s: pd.Series) -> dict:
    if len(s) == 0:
        return {}
    out = {"total": s.iloc[-1] / s.iloc[0] - 1, "dd": (s / s.cummax() - 1).min(),
           "since": s.index[0].date().isoformat()}
    ago = s[s.index <= s.index[-1] - pd.Timedelta(days=30)]
    out["m30"] = s.iloc[-1] / ago.iloc[-1] - 1 if len(ago) else None
    return out


def pct(x) -> str:
    return "—" if x is None or pd.isna(x) else f"{x:+.1%}"


def svg_chart(lines: list, width=560, height=320) -> str:
    """lines: [(nome, serie in % dall'inizio, colore)]. Linee su asse dei tempi comune."""
    lines = [l for l in lines if len(l[1]) >= 2]
    if not lines:
        return '<p class="empty">Il grafico comparirà dopo i primi due giorni di dati.</p>'
    pad_l, pad_r, pad_t, pad_b = 56, 12, 12, 30
    t0 = min(s.index[0] for _, s, _ in lines)
    t1 = max(s.index[-1] for _, s, _ in lines)
    span = max((t1 - t0).total_seconds(), 1)
    lo = min(min(s.min() for _, s, _ in lines), 0)
    hi = max(max(s.max() for _, s, _ in lines), 0)
    # tacche "tonde" sull'asse verticale (1%, 2%, 5%, 10%, 20%, 50%...)
    raw = (hi - lo) / 4 or 0.01
    step = next(s for s in (0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 5) if s >= raw)
    lo = math.floor(lo / step) * step
    hi = math.ceil(hi / step) * step
    def x(t):
        return pad_l + (t - t0).total_seconds() / span * (width - pad_l - pad_r)
    def y(v):
        return pad_t + (hi - v) / (hi - lo) * (height - pad_t - pad_b)
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Rendimento dei bot dall\'inizio">']
    for k in range(round((hi - lo) / step) + 1):
        v = lo + step * k
        parts.append(f'<line x1="{pad_l}" x2="{width - pad_r}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="grid"/>'
                     f'<text x="{pad_l - 6}" y="{y(v) + 4:.1f}" text-anchor="end" class="axis">{v:+.{1 if step < 0.01 else 0}%}</text>')
    parts.append(f'<line x1="{pad_l}" x2="{width - pad_r}" y1="{y(0):.1f}" y2="{y(0):.1f}" class="zero"/>')
    parts.append(f'<text x="{pad_l}" y="{height - 6}" class="axis">{t0:%d/%m/%Y}</text>'
                 f'<text x="{width - pad_r}" y="{height - 6}" text-anchor="end" class="axis">{t1:%d/%m/%Y}</text>')
    for name, s, color in lines:
        pts = " ".join(f"{x(t):.1f},{y(v):.1f}" for t, v in s.items())
        dash = ' stroke-dasharray="5 4"' if color == SPY_COLOR else ""
        parts.append(f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2"{dash}>'
                     f'<title>{html.escape(name)}: {s.iloc[-1]:+.1%}</title></polyline>')
    parts.append("</svg>")
    return "".join(parts)


def recent_trades(bots: list, n=15) -> list:
    rows = []
    for b in bots:
        t = b["trades"]
        if t.empty:
            continue
        for _, r in t.tail(n).iterrows():
            kind = "stop" if str(r.get("kind", "")) == "stop" else str(r.get("side", ""))
            rows.append((str(r.get("time", ""))[:16], b["name"], str(r.get("symbol", "")), kind,
                         f"{float(r.get('usd', 0)):,.2f} $"))
    return sorted(rows, reverse=True)[:n]


SIDE = {"buy": "acquisto", "sell": "vendita", "stop": "stop scattato"}


def build(data: Path = DATA, now: datetime | None = None) -> str:
    bots, spy = load(data)
    now = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("Europe/Rome"))
    cards, lines = [], []
    for b in bots:
        s = summary(b["series"])
        if s:
            lines.append((b["name"], b["series"] - 1, b["color"]))
            body = (f'<div class="big">{pct(s["total"])}</div>'
                    f'<dl><dt>Ultimi 30 giorni</dt><dd>{pct(s["m30"])}</dd>'
                    f'<dt>Perdita massima</dt><dd>{pct(s["dd"])}</dd>'
                    f'<dt>Valore</dt><dd>{b["value"]:,.2f} $</dd>'
                    f'<dt>Operazioni</dt><dd>{len(b["trades"])}</dd>'
                    f'<dt>Dal</dt><dd>{s["since"]}</dd>'
                    + (f'<dt>Ripartenze</dt><dd>{b["restarts"]}</dd>' if b["restarts"] else "") + '</dl>')
        else:
            body = '<p class="empty">Ancora nessun dato.</p>'
        pos = ", ".join(f"{html.escape(k)} {v:,.0f} $" for k, v in b["positions"].items()) or "solo liquidità"
        cards.append(f'<section class="card"><h2><span class="dot" style="background:{b["color"]}"></span>'
                     f'{html.escape(b["name"])}</h2>{body}<p class="pos">Ora tiene: {pos}</p></section>')
    if len(spy) >= 2:
        lines.append(("Compra e tieni SPY", spy / spy.iloc[0] - 1, SPY_COLOR))
    legend = "".join(f'<span><i{" class=dash" if c == SPY_COLOR else ""} style="background:{c}"></i>{html.escape(n)}</span>'
                     for n, _, c in lines)
    trades = recent_trades(bots)
    def when(d):
        return f"{d[8:10]}/{d[5:7]} {d[11:16]}".strip()
    trade_rows = "".join(f"<tr><td>{when(d)}</td><td>{html.escape(b)}</td><td>{html.escape(s)}</td>"
                         f"<td>{SIDE.get(k, html.escape(k))}</td><td class=num>{a}</td></tr>"
                         for d, b, s, k, a in trades) or '<tr><td colspan="5" class="empty">Nessuna operazione ancora.</td></tr>'
    return f"""<!doctype html>
<html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="900">
<title>Bot di trading</title>
<style>
:root{{--bg:#f7f7f5;--card:#fff;--text:#1c1c1a;--muted:#6b6b66;--line:#e4e4df}}
@media (prefers-color-scheme:dark){{:root{{--bg:#151514;--card:#1f1f1d;--text:#ececea;--muted:#a3a39d;--line:#33332f}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--text);font:15px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}}
main{{max-width:1040px;margin:0 auto;padding:20px 16px 40px}}h1{{font-size:22px;margin:0 0 4px}}
.sub{{color:var(--muted);margin:0 0 20px}}.grid4{{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}}
.card h2{{font-size:14px;margin:0 0 8px;display:flex;align-items:center;gap:8px}}.dot{{width:10px;height:10px;border-radius:50%}}
.big{{font-size:28px;font-weight:600;font-variant-numeric:tabular-nums}}dl{{display:grid;grid-template-columns:auto auto;gap:2px 12px;margin:8px 0;font-size:13px}}
dt{{color:var(--muted)}}dd{{margin:0;text-align:right;font-variant-numeric:tabular-nums}}.pos{{font-size:12px;color:var(--muted);margin:6px 0 0}}
.chart{{margin-top:16px}}svg{{width:100%;height:auto;display:block}}.grid{{stroke:var(--line)}}.zero{{stroke:var(--muted);stroke-width:1}}
.axis{{fill:var(--muted);font-size:14px}}.legend{{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:13px;margin-top:8px}}
.legend i{{display:inline-block;width:14px;height:3px;margin-right:6px;vertical-align:middle}}.legend i.dash{{background:repeating-linear-gradient(90deg,var(--muted) 0 5px,transparent 5px 8px)!important}}
h3{{font-size:15px;margin:0 0 8px}}table{{width:100%;border-collapse:collapse;font-size:13px}}
th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);white-space:nowrap}}th{{color:var(--muted);font-weight:500}}.num{{text-align:right;font-variant-numeric:tabular-nums}}
.tablewrap{{overflow-x:auto}}.empty{{color:var(--muted)}}footer{{color:var(--muted);font-size:12px;margin-top:20px}}
</style></head><body><main>
<h1>Bot di trading simulati</h1>
<p class="sub">Aggiornata il {now:%d/%m/%Y alle %H:%M} (ora italiana). Un conto paper Alpaca da 100.000 $ diviso tra i bot: soldi finti, prezzi veri.</p>
<div class="grid4">{''.join(cards)}</div>
<section class="card chart"><h3>Rendimento dall'inizio</h3>{svg_chart(lines)}<div class="legend">{legend}</div></section>
<section class="card chart"><h3>Ultime operazioni</h3><div class="tablewrap"><table>
<thead><tr><th>Quando</th><th>Bot</th><th>Strumento</th><th>Tipo</th><th class=num>Importo</th></tr></thead>
<tbody>{trade_rows}</tbody></table></div></section>
<footer>Quote: mensile 40.000 $, Momentum 20.000 $, giornata 10.000 $ ciascuno, volatile 5.000 $, riserva 15.000 $.
I rendimenti non contano ricariche e ripartenze. Non è un consiglio finanziario.</footer>
</main></body></html>
"""


def main():
    SITE.mkdir(exist_ok=True)
    (SITE / "index.html").write_text(build())
    print("Dashboard scritta in", SITE / "index.html")


if __name__ == "__main__":
    main()
