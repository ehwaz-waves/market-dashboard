"""Data fetchers. Each returns pandas objects (or plain dicts) and raises on failure."""
from __future__ import annotations

import datetime as dt
import io
import os
import re
import time
import warnings
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from . import common

warnings.filterwarnings("ignore", category=FutureWarning)


def _num(x):
    if x is None:
        return None
    s = str(x).replace("$", "").replace(",", "").replace("%", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


# ---- Yahoo Finance (yfinance) -------------------------------------------------------

def _naive_index(df: pd.DataFrame) -> pd.DataFrame:
    idx = pd.to_datetime(df.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    df.index = idx.normalize()
    return df[~df.index.duplicated(keep="last")].sort_index()


def yahoo_download(tickers, *, period="2y", chunk=400, fields=("Close",), pause=1.0, log=None):
    """Daily bars (split/dividend adjusted). Returns {field: DataFrame[dates x tickers]}.
    Tickers that come back empty are retried once in small batches."""
    import yfinance as yf

    tickers = list(dict.fromkeys(tickers))

    def fetch(batch):
        try:
            df = yf.download(batch, period=period, interval="1d", auto_adjust=True,
                             progress=False, threads=True, group_by="column",
                             multi_level_index=True)
        except Exception as e:  # noqa: BLE001
            if log:
                log(f"  yahoo batch of {len(batch)} failed: {type(e).__name__}: {e}")
            return None
        if df is None or df.empty:
            return None
        return _naive_index(df)

    parts = {f: [] for f in fields}

    def collect(batch_list, size):
        for i in range(0, len(batch_list), size):
            batch = batch_list[i:i + size]
            df = fetch(batch)
            if df is not None:
                for f in fields:
                    if f in df.columns.get_level_values(0):
                        parts[f].append(df[f])
            if log and len(batch_list) > size:
                log(f"  yahoo {min(i + size, len(batch_list))}/{len(batch_list)}")
            if i + size < len(batch_list):
                time.sleep(pause)

    collect(tickers, chunk)
    out = {}
    for f in fields:
        if parts[f]:
            frame = pd.concat(parts[f], axis=1)
            out[f] = frame.loc[:, ~frame.columns.duplicated(keep="last")]
        else:
            out[f] = pd.DataFrame()
    close = out[fields[0]]
    missing = [t for t in tickers if t not in close.columns or close[t].notna().sum() == 0]
    if missing and len(missing) < len(tickers):
        if log:
            log(f"  retrying {len(missing)} tickers with no data")
        parts = {f: [] for f in fields}
        time.sleep(3)
        collect(missing, 50)
        for f in fields:
            if parts[f]:
                extra = pd.concat(parts[f], axis=1)
                extra = extra.loc[:, extra.notna().any()]
                base = out[f].drop(columns=[c for c in extra.columns if c in out[f].columns])
                out[f] = pd.concat([base, extra], axis=1)
    for f in fields:
        if not out[f].empty:
            out[f] = out[f].sort_index()
    return out


def drop_partial_session(df: pd.DataFrame) -> pd.DataFrame:
    """Drop today's bar if the regular session has not closed yet."""
    if df is None or df.empty:
        return df
    last = df.index[-1].date()
    if not common.session_is_final(last):
        return df.iloc[:-1]
    return df


def session_vwap(symbol: str) -> dict:
    """VWAP of the latest regular session (9:30-16:00 ET) from 5-minute bars:
    {"date", "vwap", "close", "bars"}. Yahoo keeps intraday bars for ~60 days only, so this is live-only."""
    import yfinance as yf

    df = yf.download(symbol, period="5d", interval="5m", auto_adjust=False, prepost=False,
                     progress=False, multi_level_index=False)
    if df is None or df.empty:
        raise RuntimeError(f"no intraday bars for {symbol}")
    if df.index.tz is not None:
        df.index = df.index.tz_convert(common.ET)
    day = df.index[-1].date()
    s = df[df.index.date == day].between_time("09:30", "15:59")
    s = s[s["Volume"] > 0]
    if s.empty:
        raise RuntimeError(f"no regular-session volume for {symbol} on {day}")
    tp = (s["High"] + s["Low"] + s["Close"]) / 3
    return {"date": day.isoformat(), "vwap": float((tp * s["Volume"]).sum() / s["Volume"].sum()),
            "close": float(s["Close"].iloc[-1]), "bars": len(s)}


# ---- FRED ------------------------------------------------------------------------------

def fred_series(ids, start="2016-01-01"):
    """Uses the official API if FRED_API_KEY is set; otherwise the public CSV via curl.
    Returns ({id: Series}, {id: error})."""
    key = os.environ.get("FRED_API_KEY", "").strip()
    out, errors = {}, {}
    for sid in ids:
        try:
            if key:
                url = ("https://api.stlouisfed.org/fred/series/observations"
                       f"?series_id={sid}&api_key={key}&file_type=json&observation_start={start}")
                obs = common.http_get(url, timeout=40).json()["observations"]
                s = pd.Series(
                    [np.nan if o["value"] in (".", "") else float(o["value"]) for o in obs],
                    index=pd.to_datetime([o["date"] for o in obs]),
                )
            else:
                url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={start}"
                try:
                    raw = common.curl_get(url, timeout=45)
                except Exception:  # noqa: BLE001
                    raw = common.http_get(url, timeout=45, retries=1).content
                df = pd.read_csv(io.BytesIO(raw))
                df.columns = ["date", "value"]
                s = pd.Series(pd.to_numeric(df["value"], errors="coerce").values,
                              index=pd.to_datetime(df["date"]))
            s = s.dropna().sort_index()
            if s.empty:
                raise ValueError("empty series")
            out[sid] = s
        except Exception as e:  # noqa: BLE001
            msg = f"{type(e).__name__}: {e}"
            errors[sid] = msg.replace(key, "***") if key else msg
    return out, errors


# ---- SEC EDGAR --------------------------------------------------------------------------

def sec_companyfacts(cik: int) -> dict:
    ua = os.environ.get("SEC_USER_AGENT", "").strip() or common.USER_AGENT
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json"
    r = common.http_get(url, headers={"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}, timeout=60)
    return r.json()


# ---- Sentiment / leverage -----------------------------------------------------------------

def cboe_equity_put_call(days_back=14, end: dt.date | None = None) -> pd.Series:
    end = end or common.now_et().date()
    vals = {}
    for i in range(days_back):
        day = end - dt.timedelta(days=i)
        if day.weekday() >= 5:
            continue
        url = f"https://cdn.cboe.com/data/us/options/market_statistics/daily/{day.isoformat()}_daily_options"
        try:
            j = common.http_get(url, timeout=20, retries=0).json()
        except Exception:  # noqa: BLE001 - holidays / not yet published
            continue
        for x in j.get("ratios", []):
            if str(x.get("name", "")).upper().startswith("EQUITY PUT/CALL"):
                v = _num(x.get("value"))
                if v:
                    vals[pd.Timestamp(day)] = v
    if not vals:
        raise ValueError("no CBOE put/call data in range")
    return pd.Series(vals).sort_index()


def aaii_spread() -> pd.Series:
    """Weekly AAII bull-bear spread in percentage points, indexed by survey date."""
    raw = common.http_get("https://www.aaii.com/files/surveys/sentiment.xls", timeout=60).content
    df = pd.read_excel(io.BytesIO(raw), header=None, engine="xlrd")
    dates = pd.to_datetime(df[0], errors="coerce")
    bull = pd.to_numeric(df[1], errors="coerce")
    bear = pd.to_numeric(df[3], errors="coerce")
    mask = dates.notna() & bull.notna() & bear.notna()
    spread = (bull - bear)[mask]
    if spread.abs().max() <= 1.5:  # stored as fractions
        spread = spread * 100
    s = pd.Series(spread.values, index=dates[mask]).sort_index()
    s = s[~s.index.duplicated(keep="last")]
    if s.empty:
        raise ValueError("could not parse AAII sheet")
    return s


def finra_margin() -> pd.Series:
    """Monthly debit balances in customers' securities margin accounts ($ millions)."""
    page = common.http_get(
        "https://www.finra.org/rules-guidance/key-topics/margin-accounts/margin-statistics", timeout=40).text
    m = re.search(r'href="([^"]*margin-statistics[^"]*\.xlsx)"', page, re.I)
    if not m:
        raise ValueError("margin statistics link not found")
    url = m.group(1)
    if url.startswith("/"):
        url = "https://www.finra.org" + url
    df = pd.read_excel(io.BytesIO(common.http_get(url, timeout=60).content))
    col = next(c for c in df.columns if "debit" in str(c).lower())
    idx = pd.to_datetime(df["Year-Month"].astype(str), format="%Y-%m", errors="coerce") + pd.offsets.MonthEnd(0)
    s = pd.Series(pd.to_numeric(df[col], errors="coerce").values, index=idx)
    s = s[s.index.notna()].dropna().sort_index()
    return s[~s.index.duplicated(keep="last")]


def tqqq_shares() -> pd.Series:
    """TQQQ shares outstanding (millions) from ProShares' historical NAV file."""
    raw = common.http_get("https://accounts.profunds.com/etfdata/ByFund/TQQQ-historical_nav.csv", timeout=40).content
    df = pd.read_csv(io.BytesIO(raw))
    idx = pd.to_datetime(df["Date"], format="%m/%d/%Y", errors="coerce")
    s = pd.Series(pd.to_numeric(df["Shares Outstanding (000)"], errors="coerce").values / 1000.0, index=idx)
    s = s[s.index.notna()].dropna().sort_index()
    return s[~s.index.duplicated(keep="last")]


# ---- Nasdaq lists ---------------------------------------------------------------------------

def yahoo_symbol(sym: str) -> str:
    return sym.strip().replace("/", "-").replace(".", "-")


def nasdaq100_members() -> list[dict]:
    j = common.http_get("https://api.nasdaq.com/api/quote/list-type/nasdaq100", timeout=40).json()
    rows = j["data"]["data"]["rows"]
    out = [{"symbol": yahoo_symbol(r["symbol"]), "name": r.get("companyName"),
            "marketCap": _num(r.get("marketCap"))} for r in rows]
    if len(out) < 90:
        raise ValueError(f"only {len(out)} Nasdaq-100 members returned")
    return out


def nasdaq_universe() -> list[dict]:
    """Every stock listed on NASDAQ/NYSE/AMEX with sector, industry and market cap."""
    j = common.http_get("https://api.nasdaq.com/api/screener/stocks?tableonly=true&download=true",
                        timeout=90).json()
    rows = j["data"]["rows"]
    if len(rows) < 3000:
        raise ValueError(f"only {len(rows)} rows in Nasdaq screener")
    return rows


def squeeze_dix_gex() -> pd.DataFrame:
    """SqueezeMetrics free daily file: DIX (dark-pool buying share) and GEX (S&P 500 dealer gamma, $)."""
    raw = common.http_get("https://squeezemetrics.com/monitor/static/DIX.csv", timeout=40).content
    df = pd.read_csv(io.BytesIO(raw), parse_dates=["date"]).set_index("date").sort_index()
    return df[["dix", "gex"]].astype(float)


def proshares(ticker: str) -> pd.DataFrame:
    """ProShares historical NAV file: nav, shares (millions), aum ($)."""
    raw = common.http_get(f"https://accounts.profunds.com/etfdata/ByFund/{ticker}-historical_nav.csv", timeout=40).content
    df = pd.read_csv(io.BytesIO(raw))
    idx = pd.to_datetime(df["Date"], format="%m/%d/%Y", errors="coerce")
    out = pd.DataFrame({
        "nav": pd.to_numeric(df["NAV"], errors="coerce").values,
        "shares": pd.to_numeric(df["Shares Outstanding (000)"], errors="coerce").values / 1000.0,
        "aum": pd.to_numeric(df["Assets Under Management"], errors="coerce").values,
    }, index=idx)
    out = out[out.index.notna()].dropna(subset=["nav", "shares"]).sort_index()
    return out[~out.index.duplicated(keep="last")]


def cftc_nasdaq() -> pd.DataFrame:
    """CFTC Traders in Financial Futures, E-mini Nasdaq-100 (code 209742), weekly since 2006."""
    url = ("https://publicreporting.cftc.gov/resource/gpe5-46if.json?cftc_contract_market_code=209742"
           "&$order=report_date_as_yyyy_mm_dd&$limit=5000")
    rows = common.http_get(url, timeout=60).json()
    df = pd.DataFrame(rows)
    df.index = pd.to_datetime(df["report_date_as_yyyy_mm_dd"]).dt.tz_localize(None).dt.normalize()
    cols = {"lev_money_positions_long": "levLong", "lev_money_positions_short": "levShort",
            "asset_mgr_positions_long": "amLong", "asset_mgr_positions_short": "amShort", "open_interest_all": "oi"}
    out = df[list(cols)].apply(pd.to_numeric, errors="coerce").rename(columns=cols)
    return out[~out.index.duplicated(keep="last")].sort_index()


def wiki_pageviews(article: str, start="20160101") -> pd.Series:
    end = common.now_et().strftime("%Y%m%d")
    url = (f"https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/"
           f"{article}/daily/{start}/{end}")
    items = common.http_get(url, timeout=40).json()["items"]
    s = pd.Series([i["views"] for i in items], index=pd.to_datetime([i["timestamp"][:8] for i in items], format="%Y%m%d"))
    return s.sort_index().astype(float)


def finra_short_volume_day(day: dt.date, symbols) -> dict | None:
    """FINRA consolidated daily short-sale volume for the given symbols: {sym: [short, total]}."""
    url = f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{day.strftime('%Y%m%d')}.txt"
    try:
        text = common.http_get(url, timeout=30, retries=1).text
    except Exception:  # noqa: BLE001 - holiday / not yet published
        return None
    want, out = set(symbols), {}
    for line in text.splitlines():
        p = line.split("|")
        if len(p) >= 5 and p[1] in want:
            out[p[1]] = [float(p[2]), float(p[4])]
    return out or None


def eps_revisions_breadth(symbols, workers=3) -> dict:
    """Analyst EPS revisions over the last 30 days, summed across symbols (Yahoo)."""
    import yfinance as yf

    def one(sym):
        for attempt in range(2):
            try:
                t = yf.Ticker(sym).eps_revisions
                if t is None or t.empty:
                    return sym, None
                return sym, {p: (float(t.loc[p, "upLast30days"] or 0), float(t.loc[p, "downLast30days"] or 0))
                             for p in ("0q", "+1q", "0y", "+1y") if p in t.index}
            except Exception:  # noqa: BLE001
                time.sleep(1.5 * (attempt + 1))
        return sym, None

    res = _probe_then_map(one, symbols, workers)
    agg = {}
    for p in ("0q", "+1q", "0y", "+1y"):
        up = sum(v[p][0] for v in res.values() if v and p in v)
        dn = sum(v[p][1] for v in res.values() if v and p in v)
        agg[p] = {"up": up, "down": dn, "breadth": (up - dn) / (up + dn) if up + dn else None}
    agg["covered"] = sum(1 for v in res.values() if v)
    return agg


def _probe_then_map(one, symbols, workers, probe=3):
    """Run `one(sym) -> (sym, value|None)` for every symbol, but first try a few sequentially:
    if Yahoo rejects all of them (rate limit / blocked crumb), give up at once instead of
    grinding through retries for every symbol."""
    symbols = list(symbols)
    first = [one(s) for s in symbols[:probe]]
    if not any(v is not None for _s, v in first):
        raise RuntimeError(f"Yahoo rejected the first {len(first)} lookups; skipping the rest for now")
    with ThreadPoolExecutor(workers) as ex:
        rest = list(ex.map(one, symbols[probe:]))
    return dict(first + rest)


def earnings_dates(symbols) -> dict:
    import yfinance as yf

    out, fails = {}, 0
    for s in symbols:
        try:
            d = (yf.Ticker(s).calendar or {}).get("Earnings Date") or []
            if d:
                out[s] = min(d).isoformat()
            fails = 0
        except Exception:  # noqa: BLE001
            fails += 1
            if fails >= 3 and not out:
                raise RuntimeError("Yahoo rejected the earnings-calendar lookups")
    return out


def forward_pe(symbols, workers=3) -> dict:
    """Forward P/E per symbol from Yahoo quote summaries."""
    import yfinance as yf

    def one(sym):
        for attempt in range(2):
            try:
                info = yf.Ticker(sym).info or {}
                return sym, info.get("forwardPE")
            except Exception:  # noqa: BLE001
                time.sleep(1.5 * (attempt + 1))
        return sym, None

    return _probe_then_map(one, symbols, workers)
