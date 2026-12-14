# Market Radar

Two daily data products, published as static JSON on GitHub Pages:

1. **QQQ risk dashboard**: 26 indicators, each scored −1 (bearish), 0 or +1 (benign), combined into a weighted composite with a regime label (risk-on / neutral / caution / risk-off). Updated weekdays after the close.
2. **Unusual-stock screen**: every US-listed common stock (about 6,000), with each stock's last 5 sessions compared to the 50 before them. Updated weekdays before the open.

Live page: https://ehwaz-waves.github.io/market-dashboard/

**Bounce or Bust** (`bounce/`, live at https://ehwaz-waves.github.io/market-dashboard/bounce/): a dot-com-style side page that puts today's S&P 500 decline next to 2000 and 2008, with the odds of a "rally before the crash" from every 10% S&P drop since 1928, the five lookalike declines, research on the spring 2000 and spring 2008 rallies, today's crisis files and a news feed for each era. The prices and odds refresh with the evening `risk.yml` run; the text and `bounce/news.json` are written by hand.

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
| `data/insider/latest.json` | Insider tab: unusual insider buys/sells (30 days), per-company and per-sector trends, your shorts (SEC Form 4 via OpenInsider) |
| `data/insider/weekly.json` | Market-wide insiders buying vs selling per week, one year |
| `data/bounce/market.json` | Bounce or Bust page: SPY and QQQ paths from the top for 2000, 2008 and today, every 10% S&P decline since 1928 with its outcome, the odds, lookalikes and price tiles |
| `data/paper/state.json` | LLM paper trades tab: the virtual swing book and day-trading experiment (orders, positions, ideas being built, closed trades, day plan and trades, Claude's notes) |
| `data/positions.private.json` | **Local only, gitignored.** Real option fills and contract counts; locally the pipeline also writes `data/shorts/latest.private.json` (gitignored), which the page prefers |

Angular: copy `angular/market-data.service.ts` and `market-data.models.ts` into your app.

## Schedules (GitHub Actions)

- `risk.yml`: weekdays 21:30 UTC (1:30pm PST / 2:30pm PDT); also rebuilds the Bounce or Bust data
- `screen.yml`: weekdays 12:40 UTC (7:40am EST / 8:40am EDT)
- `insider.yml`: weekdays 23:30 UTC (6:30pm EST / 7:30pm EDT)
- `paper.yml`: weekdays 21:20 UTC, right after the close, with a 22:30 UTC backup (day-trade replay, fills, stops, new ideas, Claude's review, tomorrow's plan), and 11:30 UTC (pre-market check; it changes nothing if it starts after the 9:30 ET open)

Any of them can also be started by hand from the Actions tab ("Run workflow").

Optional repository secrets (Settings → Secrets and variables → Actions):
- `FRED_API_KEY`: a free key from fred.stlouisfed.org. Without it the pipeline uses FRED's public CSV.
- `SEC_USER_AGENT`: e.g. `Your Name you@example.com`. The SEC asks automated clients to identify themselves.
- `ANTHROPIC_API_KEY`: a Claude API key from console.anthropic.com, for the LLM paper trades (Claude Opus 5.5 reviews the ideas, two calls a weekday). Without it the rules trade alone.

## Run locally

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pipeline risk --force      # QQQ risk (add --backfill 252 for a year of history)
.venv/bin/python -m pipeline screen --force    # full-market screen (about 5 minutes)
.venv/bin/python -m pipeline refresh           # re-apply data/manual.json (no network)
.venv/bin/python -m pipeline paper --mode close   # paper trading, evening run (Claude needs Python 3.10+ and credentials)
.venv/bin/python -m pipeline bounce            # Bounce or Bust page data (a few seconds)
python3 -m http.server                         # then open http://localhost:8000 (Bounce or Bust: /bounce/)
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
