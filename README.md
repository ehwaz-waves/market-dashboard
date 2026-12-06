# Market Radar

Two daily data products, published as static JSON on GitHub Pages:

1. **QQQ risk dashboard**: 26 indicators, each scored −1 (bearish), 0 or +1 (benign), combined into a weighted composite with a regime label (risk-on / neutral / caution / risk-off). Updated weekdays after the close.
2. **Unusual-stock screen**: every US-listed common stock (about 6,000), with each stock's last 5 sessions compared to the 50 before them. Updated weekdays before the open.

Live page: https://ehwaz-waves.github.io/market-dashboard/

This is information to help you decide, not financial advice.

## Data files

| File | What |
|---|---|
| `data/latest.json` | Today's QQQ risk snapshot |
| `data/history/indicators.json` | One row per trading day (composite + every indicator) |
| `data/history/qqq.json` | QQQ with 50/200-day averages, 20-day VWAP, Krinsky signal dates, $550 reference level |
| `data/screener/latest.json` | Full-market weekly screen (every stock + flags) |
| `data/screener/archive/YYYY-MM-DD.json` | Top unusual stocks for each day |
| `data/notes/YYYY-MM-DD.md` | Daily commentary (written by the Claude task) |
| `data/manual.json` | Hand-entered inputs: Burry posture, NAAIM, overrides |
| `data/positions.json` | Tracked positions, their exit-plan settings and the put held for each |
| `data/shorts/latest.json` | Positions page: P&L, exit plans, put value / IV / Greeks (per contract, estimated premium) |
| `data/shorts/options.json` | Daily history of each put: price, IV, delta |
| `data/positions.private.json` | **Local only, gitignored.** Real option fills and contract counts; locally the pipeline also writes `data/shorts/latest.private.json` (gitignored), which the page prefers |

Angular: copy `angular/market-data.service.ts` and `market-data.models.ts` into your app.

## Schedules (GitHub Actions)

- `risk.yml`: weekdays 21:30 UTC (1:30pm PST / 2:30pm PDT)
- `screen.yml`: weekdays 12:40 UTC (7:40am EST / 8:40am EDT)

Either one can also be started by hand from the Actions tab ("Run workflow").

Optional repository secrets (Settings → Secrets and variables → Actions):
- `FRED_API_KEY`: a free key from fred.stlouisfed.org. Without it the pipeline uses FRED's public CSV.
- `SEC_USER_AGENT`: e.g. `Your Name you@example.com`. The SEC asks automated clients to identify themselves.

## Run locally

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pipeline risk --force      # QQQ risk (add --backfill 252 for a year of history)
.venv/bin/python -m pipeline screen --force    # full-market screen (about 5 minutes)
.venv/bin/python -m pipeline refresh           # re-apply data/manual.json (no network)
python3 -m http.server                         # then open http://localhost:8000
```

Thresholds and weights live in `config.json`.

## Sources and caveats

- Yahoo Finance (via yfinance) for prices. Nasdaq for the stock universe, sectors and market caps.
- FRED for the HY spread, real yields, 2s10s and NFCI. SEC EDGAR for hyperscaler capex, cash flow and depreciation.
- CBOE for the equity put/call ratio, AAII for sentiment, FINRA for margin debt, ProShares for TQQQ shares.
- NAAIM went subscription-only in Aug 2026, so it's a manual input.
- Forward P/E uses Yahoo's next-fiscal-year EPS, which reads lower than the 12-month-forward figures FactSet quotes.
- Breadth backfill uses today's Nasdaq-100 members (survivorship bias).
- ORCL and CRWV bond spreads need a paid bond feed. The AI credit-stress indicator uses BDCs (BIZD) and the HY spread as proxies.
