"""Positioning, flows, liquidity and cross-asset ("alternative") data for the QQQ page.

Each indicator here follows the same rules as risk.py: a function (data, asof, cfg) that only looks
at data up to `asof` and returns value / score (-1 bearish, 0, +1 benign) / note. Each also has a raw
daily series so we can chart it and test what QQQ did after high vs low readings.
"""
from __future__ import annotations

import datetime as dt
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from . import common, sources

FINRA_FILE = common.DATA / "history" / "finra_short.json"
REV_FILE = common.DATA / "history" / "revisions.json"
BREADTH_FILE = common.DATA / "history" / "breadth.json"
ALT_FILE = common.DATA / "history" / "altdata.json"
FINRA_SYMBOLS = ["QQQ", "SPY", "AAPL", "COST", "WMT", "PLTR", "MET", "NVDA", "MSFT"]


def log(msg):
    print(f"[alt] {msg}", flush=True)


# ---- loading ------------------------------------------------------------------------------

def _finra_history(backfill_days=320):
    """Cached daily FINRA short volume for a few symbols; fetches only missing weekdays."""
    store = common.read_json(FINRA_FILE, {}) or {}
    days = store.get("days", {})
    misses = set(store.get("missing", []))
    today = common.now_et().date()
    want = []
    d = today - dt.timedelta(days=int(backfill_days * 7 / 5))
    while d <= today:
        iso = d.isoformat()
        if d.weekday() < 5 and iso not in days and (iso not in misses or (today - d).days <= 4):
            want.append(d)
        d += dt.timedelta(days=1)
    if want:
        log(f"FINRA short volume: fetching {len(want)} days")
        with ThreadPoolExecutor(6) as ex:
            for day, row in zip(want, ex.map(lambda x: sources.finra_short_volume_day(x, FINRA_SYMBOLS), want)):
                if row:
                    days[day.isoformat()] = row
                    misses.discard(day.isoformat())
                elif (today - day).days > 4:
                    misses.add(day.isoformat())
    common.write_json(FINRA_FILE, {"updatedAt": common.utc_now_iso(), "symbols": FINRA_SYMBOLS,
                                   "days": dict(sorted(days.items())), "missing": sorted(misses)}, compact=True)
    out = {}
    for sym in FINRA_SYMBOLS:
        vals = {pd.Timestamp(k): v[sym][0] / v[sym][1] for k, v in days.items() if sym in v and v[sym][1] > 0}
        out[sym] = pd.Series(vals).sort_index() if vals else None
    return out


def _revisions_history(members, live):
    store = common.read_json(REV_FILE, {"rows": []})
    min_cover = max(1, int(0.5 * len(members or [])))
    if live and members:
        try:
            agg = sources.eps_revisions_breadth(members)
            if agg.get("covered", 0) >= min_cover:
                today = common.now_et().date().isoformat()
                store["rows"] = [r for r in store["rows"] if r["date"] != today] + [{"date": today, **agg}]
                store["updatedAt"] = common.utc_now_iso()
                common.write_json(REV_FILE, store)
            else:
                log(f"EPS revisions: only {agg.get('covered')} of {len(members)} stocks answered; not recorded today")
        except Exception as e:  # noqa: BLE001
            log(f"EPS revisions failed: {e}")
    rows = [r for r in store.get("rows", []) if (r.get("covered") or 0) >= min_cover]
    if not rows:
        return None
    return pd.DataFrame({"ny": [r["+1y"]["breadth"] for r in rows], "cy": [r["0y"]["breadth"] for r in rows],
                         "covered": [r.get("covered") for r in rows]},
                        index=pd.to_datetime([r["date"] for r in rows])).sort_index()


def load(d, members, live=True):
    """Attach alt data to the risk Data object as d.alt (dict)."""
    alt, errors = {}, {}

    def attempt(name, fn):
        t0 = time.time()
        try:
            r = fn()
            log(f"{name}: ok ({time.time() - t0:.1f}s)")
            return r
        except Exception as e:  # noqa: BLE001
            errors[name] = f"{type(e).__name__}: {str(e)[:200]}"
            log(f"{name}: FAILED {errors[name]}")
            return None

    alt["squeeze"] = attempt("squeezemetrics DIX/GEX", sources.squeeze_dix_gex)
    tq = attempt("proshares TQQQ", lambda: sources.proshares("TQQQ"))
    sq = attempt("proshares SQQQ", lambda: sources.proshares("SQQQ"))
    alt["levflow"] = _leveraged_flows(tq, sq) if tq is not None and sq is not None else None
    alt["cot"] = attempt("cftc nasdaq futures", sources.cftc_nasdaq)
    alt["finra"] = attempt("finra short volume", _finra_history) or {}
    alt["revisions"] = attempt("eps revisions", lambda: _revisions_history(members, live))
    alt["wiki"] = attempt("wikipedia attention", lambda: sources.wiki_pageviews("Stock_market_crash"))
    alt["breadth"] = attempt("full-market breadth", _breadth_history)
    if live:
        alt["earnings"] = attempt("earnings dates", lambda: sources.earnings_dates(
            [m["symbol"] for m in sorted(members_meta(d), key=lambda m: -(m.get("marketCap") or 0))[:10]]))
    d.alt = alt
    d.errors.update({f"alt {k}": v for k, v in errors.items()})
    return alt


def members_meta(d):
    return d.members or []


def _leveraged_flows(tq, sq):
    """Daily creations/redemptions in $M for TQQQ and SQQQ, ignoring split days."""
    out = {}
    for name, df in (("tqqq", tq), ("sqqq", sq)):
        r_sh = df["shares"] / df["shares"].shift()
        r_nav = df["nav"] / df["nav"].shift()
        split = ((r_sh > 1.8) | (r_sh < 0.55)) & ((r_sh * r_nav - 1).abs() < 0.25)
        flow = (df["shares"].diff() * df["nav"]).where(~split, 0.0)  # shares in millions x $ = $M
        out[name] = flow
        out[name + "Aum"] = df["aum"]
    f = pd.DataFrame(out).dropna(subset=["tqqq", "sqqq"])
    f["net"] = f["tqqq"] - f["sqqq"]
    f["net20"] = f["net"].rolling(20).sum()
    return f


def _breadth_history():
    b = common.read_json(BREADTH_FILE)
    if not b or not b.get("rows"):
        raise ValueError("no breadth history yet (written by the screener)")
    df = pd.DataFrame(b["rows"]).set_index("date")
    df.index = pd.to_datetime(df.index)
    return df.sort_index()


# ---- helpers ------------------------------------------------------------------------------

def upto(s, asof, n=1):
    if s is None:
        return None
    s = s.loc[:asof].dropna()
    return s if len(s) >= n else None


def pctile(s, v, window):
    w = s.iloc[-window:]
    return float((w < v).mean() * 100)


def res(value, score, note, details=None, as_of=None, source=None):
    return {"value": value, "score": score, "note": note, "details": details or {},
            "asOf": common.iso(as_of) if as_of is not None else None, "source": source}


def close(d, t):
    return d.close(t)


# ---- raw daily series (for charts and forward tests) ------------------------------------------
# Each series is built once per run and cached on the Data object, so the 3-year backfill
# (hundreds of as-of dates) only slices it instead of rebuilding it every day.

def _cached(fn):
    def wrap(d):
        key = ("alt-series", fn.__name__)
        if key not in d.cache:
            d.cache[key] = fn(d)
        return d.cache[key]
    wrap.__name__ = fn.__name__
    return wrap


@_cached
def s_gex(d):
    sq = d.alt.get("squeeze")
    return None if sq is None else sq["gex"] / 1e9


@_cached
def s_dix(d):
    sq = d.alt.get("squeeze")
    return None if sq is None else sq["dix"] * 100


@_cached
def s_levflow(d):
    f = d.alt.get("levflow")
    return None if f is None else f["net20"]


@_cached
def s_cot(d):
    c = d.alt.get("cot")
    if c is None:
        return None
    s = (c["levLong"] - c["levShort"]) / c["oi"] * 100
    s.index = s.index + pd.Timedelta(days=3)  # Tuesday data, published Friday
    return s


@_cached
def s_shortvol(d):
    s = (d.alt.get("finra") or {}).get("QQQ")
    return None if s is None else (s * 100).rolling(10, min_periods=5).mean()


@_cached
def s_revisions(d):
    r = d.alt.get("revisions")
    return None if r is None else r["ny"] * 100


@_cached
def s_wiki(d):
    w = d.alt.get("wiki")
    return None if w is None else w.rolling(7, min_periods=5).mean()


@_cached
def s_netliq(d):
    f = d.fred
    if not all(k in f for k in ("WALCL", "WTREGEN", "RRPONTSYD")):
        return None
    idx = pd.date_range(min(f["WALCL"].index[0], f["RRPONTSYD"].index[0]), max(s.index[-1] for s in (f["WALCL"], f["WTREGEN"], f["RRPONTSYD"])))
    walcl = f["WALCL"].reindex(idx).ffill() / 1000
    tga = f["WTREGEN"].reindex(idx).ffill() / 1000
    rrp = f["RRPONTSYD"].reindex(idx).ffill()
    return (walcl - tga - rrp).dropna()


@_cached
def s_move(d):
    return close(d, "^MOVE")


@_cached
def s_usdjpy(d):
    return close(d, "JPY=X")


@_cached
def s_btc(d):
    return close(d, "BTC-USD")


@_cached
def s_beta(d):
    a, b = close(d, "SPHB"), close(d, "SPLV")
    return None if a is None or b is None else (a / b).dropna()


@_cached
def s_cugold(d):
    a, b = close(d, "HG=F"), close(d, "GC=F")
    return None if a is None or b is None else (a / b * 1000).dropna()


@_cached
def s_breadth(d):
    b = d.alt.get("breadth")
    return None if b is None else b["pct200"]


# ---- indicators -----------------------------------------------------------------------------

def ind_gamma(d, asof, c):
    s = upto(s_gex(d), asof, 60)
    if s is None or (asof - s.index[-1]).days > 7:
        return None
    v, med = s.iloc[-1], s.iloc[-252:].median()
    if v < 0:
        score, note = -1, f"Dealers short gamma (GEX {v:+.1f}B): hedging amplifies moves; sharp drops are likelier"
    elif v > med:
        score, note = 1, f"Dealers long gamma (GEX {v:+.1f}B, above its 1-year median {med:.1f}B): hedging damps moves, dips get bought"
    else:
        score, note = 0, f"Dealers modestly long gamma (GEX {v:+.1f}B vs 1-year median {med:.1f}B)"
    return res(common.rnd(v, 2), score, note, {"median1y": common.rnd(med, 2)}, s.index[-1], "SqueezeMetrics (S&P 500 options)")


def ind_dix(d, asof, c):
    s = upto(s_dix(d), asof, 20)
    if s is None or (asof - s.index[-1]).days > 7:
        return None
    v, avg5 = s.iloc[-1], s.iloc[-5:].mean()
    score = 1 if avg5 >= c["bullAbove"] else (-1 if avg5 <= c["bearBelow"] else 0)
    return res(common.rnd(avg5, 2), score, f"Dark-pool buying share (DIX) {avg5:.1f}% (5-day avg); above {c['bullAbove']}% has leaned bullish",
               {"latest": common.rnd(v, 2)}, s.index[-1], "SqueezeMetrics")


def ind_levflow(d, asof, c):
    f = d.alt.get("levflow")
    s = upto(None if f is None else f["net20"], asof, 300)
    if s is None or (asof - s.index[-1]).days > 7:
        return None
    w = s.iloc[-252:]
    z = (s.iloc[-1] - w.mean()) / w.std()
    ff = f.loc[:asof]
    t20, q20 = ff["tqqq"].iloc[-20:].sum(), ff["sqqq"].iloc[-20:].sum()
    share = ff["tqqqAum"].iloc[-1] / (ff["tqqqAum"].iloc[-1] + ff["sqqqAum"].iloc[-1]) * 100
    if z >= c["zBear"]:
        score, note = -1, "Retail piling into leveraged longs"
    elif z <= -c["zBear"]:
        score, note = 1, "Leveraged-long capitulation"
    else:
        score, note = 0, "Leveraged ETF flows normal"
    note += f": 20-day TQQQ {t20:+,.0f}M, SQQQ {q20:+,.0f}M (z {z:+.1f}); long side holds {share:.0f}% of leveraged assets"
    return res(common.rnd(s.iloc[-1], 0), score, note,
               {"tqqq20M": common.rnd(t20, 0), "sqqq20M": common.rnd(q20, 0), "z": common.rnd(z, 2), "longSharePct": common.rnd(share, 1)},
               s.index[-1], "ProShares")


def ind_cot(d, asof, c):
    s = upto(s_cot(d), asof, 60)
    if s is None or (asof - s.index[-1]).days > 14:
        return None
    v = s.iloc[-1]
    p = pctile(s, v, 156)
    cot = d.alt["cot"]
    last = cot.loc[:asof - pd.Timedelta(days=3)].iloc[-1]
    am = (last["amLong"] - last["amShort"]) / last["oi"] * 100
    score = -1 if p >= c["bearPctile"] else (1 if p <= c["bullPctile"] else 0)
    note = (f"Hedge funds (leveraged money) net {v:+.1f}% of open interest, {p:.0f}th percentile of 3 years"
            + ("; crowded long" if score == -1 else "; crowded short, squeeze fuel" if score == 1 else "")
            + f". Asset managers net {am:+.1f}%")
    return res(common.rnd(v, 2), score, note, {"percentile3y": common.rnd(p, 0), "assetMgrNetPct": common.rnd(am, 2)},
               s.index[-1], "CFTC Traders in Financial Futures (E-mini Nasdaq-100)")


def ind_shortvol(d, asof, c):
    s = upto(s_shortvol(d), asof, 120)
    if s is None or (asof - s.index[-1]).days > 7:
        return None
    v = s.iloc[-1]
    p = pctile(s, v, 252)
    score = 1 if p >= c["bullPctile"] else (-1 if p <= c["bearPctile"] else 0)
    return res(common.rnd(v, 2), score,
               f"Short sales {v:.1f}% of QQQ volume (10-day avg), {p:.0f}th percentile of the past year (heavy shorting has tended to be contrarian-bullish)",
               {"percentile1y": common.rnd(p, 0)}, s.index[-1], "FINRA Reg SHO daily short volume")


def ind_revisions(d, asof, c):
    s = upto(s_revisions(d), asof)
    if s is None or (asof - s.index[-1]).days > 7:
        return None
    v = s.iloc[-1]
    r = d.alt["revisions"].loc[:asof].iloc[-1]
    score = 1 if v >= c["bullAbove"] else (-1 if v <= c["bearBelow"] else 0)
    trend = ""
    if len(s) >= 6:
        trend = f", {v - s.iloc[-6]:+.0f} pts in a week"
    return res(common.rnd(v, 1), score,
               f"Next-year EPS revisions across the Nasdaq-100: net {v:+.0f}% up vs down over 30 days{trend}"
               + (f"; this year {r['cy'] * 100:+.0f}%" if r["cy"] == r["cy"] and r["cy"] is not None else ""),
               {"thisYearPct": common.rnd((r["cy"] or 0) * 100, 1), "covered": r["covered"]}, s.index[-1], "Yahoo analyst estimates")


def ind_wiki(d, asof, c):
    s = upto(s_wiki(d), asof, 365)
    if s is None or (asof - s.index[-1]).days > 7:
        return None
    v = s.iloc[-1]
    p = pctile(s, v, 365)
    if p >= c["panicPctile"]:
        score, note = 1, "Panic attention spike (contrarian bullish)"
    elif p <= c["calmPctile"]:
        score, note = -1, "Very little crash attention (complacency)"
    else:
        score, note = 0, "Crash attention normal"
    return res(common.rnd(v, 0), score, f"{note}: 'Stock market crash' Wikipedia views {v:,.0f}/day (7-day avg), {p:.0f}th percentile of the year",
               {"percentile1y": common.rnd(p, 0)}, s.index[-1], "Wikimedia pageviews")


def ind_netliq(d, asof, c):
    s = upto(s_netliq(d), asof, 120)
    if s is None:
        return None
    v = s.iloc[-1]
    prev = s.loc[:asof - pd.Timedelta(days=91)]
    if prev.empty:
        return None
    ch = (v / prev.iloc[-1] - 1) * 100
    score = -1 if ch <= c["bearChangePct"] else (1 if ch >= c["bullChangePct"] else 0)
    return res(common.rnd(v, 0), score,
               f"Fed net liquidity ${v / 1000:.2f}T ({ch:+.1f}% over 13 weeks)" + (": draining" if score == -1 else ": rising" if score == 1 else ""),
               {"change13wPct": common.rnd(ch, 2)}, s.index[-1], "FRED (WALCL - WTREGEN - RRPONTSYD)")


def ind_move(d, asof, c):
    s = upto(s_move(d), asof, 30)
    if s is None:
        return None
    v, ch = s.iloc[-1], (s.iloc[-1] / s.iloc[-21] - 1) * 100
    if v >= c["bearAbove"] or ch >= c["jumpPct"]:
        score = -1
    elif v <= c["bullBelow"]:
        score = 1
    else:
        score = 0
    return res(common.rnd(v, 1), score, f"Bond volatility (MOVE) {v:.0f}, {ch:+.0f}% in 20 days",
               {"change20dPct": common.rnd(ch, 1)}, s.index[-1], "Yahoo (ICE BofA MOVE)")


def ind_yen(d, asof, c):
    s = upto(s_usdjpy(d), asof, 30)
    if s is None:
        return None
    v, ch = s.iloc[-1], (s.iloc[-1] / s.iloc[-21] - 1) * 100
    score = -1 if ch <= c["bearChangePct"] else 0
    return res(common.rnd(v, 2), score,
               f"USD/JPY {v:.1f}, {ch:+.1f}% in 20 days" + (": yen surging, carry-trade unwind risk" if score == -1 else ""),
               {"change20dPct": common.rnd(ch, 2)}, s.index[-1], "Yahoo")


def ind_btc(d, asof, c):
    s = upto(s_btc(d), asof, 60)
    if s is None:
        return None
    v = s.iloc[-1]
    vs50 = (v / s.rolling(50).mean().iloc[-1] - 1) * 100
    r20 = (v / s.iloc[-21] - 1) * 100
    if vs50 < 0 and r20 <= c["bearChangePct"]:
        score = -1
    elif vs50 > 0:
        score = 1
    else:
        score = 0
    return res(common.rnd(v, 0), score, f"Bitcoin ${v:,.0f}: {vs50:+.1f}% vs 50-day, {r20:+.1f}% in 20 days",
               {"vs50dPct": common.rnd(vs50, 1), "change20dPct": common.rnd(r20, 1)}, s.index[-1], "Yahoo")


def ind_beta(d, asof, c):
    s = upto(s_beta(d), asof, 60)
    if s is None:
        return None
    v = s.iloc[-1]
    vs50 = (v / s.rolling(50).mean().iloc[-1] - 1) * 100
    ch = (v / s.iloc[-21] - 1) * 100
    if vs50 < 0 and ch <= c["bearChangePct"]:
        score = -1
    elif vs50 > 0:
        score = 1
    else:
        score = 0
    return res(common.rnd(v, 4), score, f"High-beta vs low-volatility stocks (SPHB/SPLV) {vs50:+.1f}% vs 50-day, {ch:+.1f}% in 20 days",
               {"vs50dPct": common.rnd(vs50, 2), "change20dPct": common.rnd(ch, 2)}, s.index[-1], "Yahoo")


def ind_cugold(d, asof, c):
    s = upto(s_cugold(d), asof, 70)
    if s is None:
        return None
    v, ch = s.iloc[-1], (s.iloc[-1] / s.iloc[-64] - 1) * 100
    score = -1 if ch <= c["bearChangePct"] else (1 if ch >= c["bullChangePct"] else 0)
    return res(common.rnd(v, 3), score, f"Copper/gold ratio {ch:+.1f}% over 3 months" + (": growth worries" if score == -1 else ""),
               {"change3mPct": common.rnd(ch, 2)}, s.index[-1], "Yahoo (COMEX futures)")


def ind_breadth(d, asof, c):
    b = d.alt.get("breadth")
    if b is None:
        return None
    b = b.loc[:asof]
    if len(b) < 10 or (asof - b.index[-1]).days > 7:
        return None
    hl = (b["newHighs"] - b["newLows"]).iloc[-10:].mean() / b["n"].iloc[-1] * 100
    p200 = b["pct200"].iloc[-1]
    if hl < 0 or p200 < c["bearBelow"]:
        score = -1
    elif hl > 0 and p200 > c["bullAbove"]:
        score = 1
    else:
        score = 0
    last = b.iloc[-1]
    return res(common.rnd(p200, 1), score,
               f"All US stocks: {p200:.0f}% above their 200-day; new highs minus lows {hl:+.1f}% of stocks (10-day avg); "
               f"yesterday {int(last['newHighs'])} highs vs {int(last['newLows'])} lows",
               {"netHighsPct10d": common.rnd(hl, 2), "pct50": common.rnd(last.get("pct50"), 1), "stocks": int(last["n"])},
               b.index[-1], "Yahoo (full-market screen, liquid stocks)")


INDICATORS = [
    ("dealer_gamma", ind_gamma, s_gex), ("dark_pool_dix", ind_dix, s_dix), ("leveraged_etf_flows", ind_levflow, s_levflow),
    ("cot_nasdaq", ind_cot, s_cot), ("short_volume", ind_shortvol, s_shortvol), ("eps_revisions", ind_revisions, s_revisions),
    ("crash_attention", ind_wiki, s_wiki), ("net_liquidity", ind_netliq, s_netliq), ("bond_vol", ind_move, s_move),
    ("yen_carry", ind_yen, s_usdjpy), ("bitcoin", ind_btc, s_btc), ("beta_appetite", ind_beta, s_beta),
    ("copper_gold", ind_cugold, s_cugold), ("market_breadth", ind_breadth, s_breadth),
]


# ---- forward tests + chart data ---------------------------------------------------------------

def forward_test(s, qqq, horizons=(20, 60)):
    """QQQ forward returns by quintile of an indicator's daily readings."""
    if s is None:
        return None
    s = s.dropna()
    s = s[~s.index.duplicated(keep="last")]
    qqq = qqq.dropna()
    # Align readings to QQQ trading days (weekly series: carry the last reading forward).
    s = s.reindex(qqq.index.union(s.index)).ffill(limit=7).reindex(qqq.index).dropna()
    if len(s) < 250:
        return {"enough": False, "days": int(len(s))}
    out = {"enough": True, "days": int(len(s)), "since": common.iso(s.index[0]), "buckets": []}
    fwd = {h: (qqq.shift(-h) / qqq - 1).reindex(s.index) for h in horizons}
    ranks = s.rank(pct=True)
    for i in range(5):
        m = (ranks > i / 5) & (ranks <= (i + 1) / 5)
        b = {"q": i + 1, "lo": common.rnd(s[m].min(), 3), "hi": common.rnd(s[m].max(), 3)}
        for h in horizons:
            r = fwd[h][m].dropna()
            b[f"avg{h}d"] = common.rnd(r.mean() * 100, 2) if len(r) else None
            b[f"up{h}d"] = common.rnd((r > 0).mean() * 100, 0) if len(r) else None
        out["buckets"].append(b)
    r60 = fwd[60].dropna()
    both = pd.concat([s, r60], axis=1, join="inner").dropna()
    out["spearman60d"] = common.rnd(both.iloc[:, 0].rank().corr(both.iloc[:, 1].rank()), 3) if len(both) > 50 else None
    lo, hi = out["buckets"][0]["avg60d"], out["buckets"][4]["avg60d"]
    out["spread60d"] = common.rnd(hi - lo, 2) if lo is not None and hi is not None else None
    cur = s.iloc[-1]
    out["currentQuintile"] = int(min(5, max(1, np.ceil((s < cur).mean() * 5 + 1e-9))))
    return out


def write_chart_data(d, cfg, history_rows):
    qqq = d.close("QQQ")
    ind_cfg = cfg["indicators"]
    out = {"generatedAt": common.utc_now_iso(), "indicators": {}, "blends": {}}
    for iid, _fn, sfn in INDICATORS:
        try:
            s = sfn(d)
        except Exception as e:  # noqa: BLE001
            log(f"{iid} series failed: {e}")
            s = None
        if s is None or s.dropna().empty:
            out["indicators"][iid] = {"label": ind_cfg[iid]["label"], "series": [], "test": None}
            continue
        s = s.dropna()
        s = s[~s.index.duplicated(keep="last")]
        recent = s.loc[s.index >= s.index[-1] - pd.Timedelta(days=3 * 365)]
        if len(recent) > 800:  # keep the file small: weekly points beyond the last year
            cut = recent.index[-1] - pd.Timedelta(days=365)
            recent = pd.concat([recent.loc[:cut].resample("W-FRI").last().dropna(), recent.loc[cut:]])
            recent = recent[~recent.index.duplicated(keep="last")]
        out["indicators"][iid] = {
            "label": ind_cfg[iid]["label"],
            "series": [[common.iso(t), common.rnd(v, 4)] for t, v in recent.items()],
            "test": forward_test(s, qqq),
        }
    if history_rows:
        h = pd.DataFrame(history_rows).set_index("date")
        h.index = pd.to_datetime(h.index)
        for key in ("composite", "forward"):
            if key in h:
                out["blends"][key] = forward_test(h[key].astype(float), qqq)
    common.write_json(ALT_FILE, out, compact=True)
    return out


def calendar(d):
    """Upcoming monthly options expirations (third Fridays) and top-10 NDX earnings dates."""
    today = common.now_et().date()
    opex = []
    y, m = today.year, today.month
    while len(opex) < 3:
        first = dt.date(y, m, 1)
        third_fri = first + dt.timedelta(days=(4 - first.weekday()) % 7 + 14)
        if third_fri >= today:
            opex.append({"date": third_fri.isoformat(), "quarterly": m in (3, 6, 9, 12)})
        m = 1 if m == 12 else m + 1
        y = y + 1 if m == 1 else y
    earn = (d.alt or {}).get("earnings") or {}
    return {"opex": opex, "earnings": [{"symbol": k, "date": v} for k, v in sorted(earn.items(), key=lambda kv: kv[1])]}
