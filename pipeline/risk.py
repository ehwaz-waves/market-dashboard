"""QQQ risk dashboard: fetch inputs, score each indicator -1/0/+1, build the composite.

Score convention: -1 bearish, 0 neutral, +1 bullish/benign. Every indicator function
takes (data, asof, cfg) and only looks at data up to `asof`, so the same code
backfills history without look-ahead.
"""
from __future__ import annotations

import bisect
import datetime as dt
import math
import time

import numpy as np
import pandas as pd

from . import common, publish, scoring, sources

CORE = ["QQQ", "QQEW", "^NDX", "^VIX", "^VIX3M", "^VVIX", "^VXN", "HYG", "IEF",
        "DX-Y.NYB", "SMH", "NVDA", "BIZD", "ORCL", "CRWV",
        "^MOVE", "JPY=X", "BTC-USD", "SPHB", "SPLV", "HG=F", "GC=F"]
FRED_IDS = ["BAMLH0A0HYM2", "DFII10", "T10Y2Y", "NFCI", "WALCL", "WTREGEN", "RRPONTSYD"]
EDGAR_CONCEPTS = {
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
    "ocf": ["NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "rev": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"],
    "da": ["DepreciationDepletionAndAmortization", "DepreciationAmortizationAndOther",
           "DepreciationAndAmortization", "DepreciationAmortizationAndAccretionNet", "Depreciation"],
}
DISCLAIMER = ("Information to help you decide, not financial advice. QQQ tends to rise over time; "
              "most of these signals are risk warnings, not precise entry points.")


def log(msg):
    print(f"[risk] {msg}", flush=True)


def pct(x, n=1):
    return f"{x * 100:+.{n}f}%"


class Data:
    def __init__(self):
        self.px = None
        self.qqq_bars = None      # QQQ daily High / Low / Volume (for VWAP), aligned to px
        self.session_vwap = None  # latest session's intraday VWAP (live runs only)
        self.ndx_long = None
        self.members = []
        self.members_px = None
        self.fred = {}
        self.aaii = None
        self.putcall = None
        self.finra = None
        self.tqqq = None
        self.edgar = {}
        self.fpe = {}
        self.alt = {}
        self.errors = {}
        self.cache = {}

    def close(self, t):
        if self.px is None or t not in self.px.columns:
            return None
        s = self.px[t].dropna()
        return s if len(s) else None


def load(cfg) -> Data:
    d = Data()

    def attempt(name, fn):
        t0 = time.time()
        try:
            r = fn()
            log(f"{name}: ok ({time.time() - t0:.1f}s)")
            return r
        except Exception as e:  # noqa: BLE001
            d.errors[name] = f"{type(e).__name__}: {str(e)[:300]}"
            log(f"{name}: FAILED {d.errors[name]}")
            return None

    core = attempt("yahoo core", lambda: sources.yahoo_download(CORE, period="5y", fields=("Close", "High", "Low", "Volume")))
    px = (core or {}).get("Close")
    if px is None or "QQQ" not in px.columns or px["QQQ"].dropna().empty:
        raise SystemExit("Could not download core prices; aborting without writing data.")
    d.px = px
    d.px = d.px.loc[: d.close("QQQ").index[-1]]
    d.px = sources.drop_partial_session(d.px)
    hlv = {f: core[f]["QQQ"] for f in ("High", "Low", "Volume") if "QQQ" in core[f].columns}
    if len(hlv) == 3:
        d.qqq_bars = pd.DataFrame(hlv).reindex(d.px.index)
    d.session_vwap = attempt("qqq session vwap", lambda: sources.session_vwap("QQQ"))
    ndx = attempt("yahoo NDX full history", lambda: sources.yahoo_download(["^NDX"], period="max")["Close"])
    if ndx is not None and "^NDX" in ndx.columns:
        d.ndx_long = sources.drop_partial_session(ndx[["^NDX"]].dropna())["^NDX"]
    d.members = attempt("nasdaq-100 members", sources.nasdaq100_members) or []
    syms = [m["symbol"] for m in d.members]
    if syms:
        mp = attempt("yahoo NDX members", lambda: sources.yahoo_download(syms, period="4y", chunk=120)["Close"])
        if mp is not None and not mp.empty:
            d.members_px = sources.drop_partial_session(mp)
    fred, ferr = sources.fred_series(FRED_IDS, start="2016-01-01")
    d.fred = fred
    for k, v in ferr.items():
        d.errors[f"fred {k}"] = v
        log(f"fred {k}: FAILED {v}")
    if fred:
        log(f"fred: ok ({', '.join(fred)})")
    d.aaii = attempt("aaii", sources.aaii_spread)
    d.putcall = attempt("cboe put/call", sources.cboe_equity_put_call)
    d.finra = attempt("finra margin", sources.finra_margin)
    d.tqqq = attempt("tqqq shares", sources.tqqq_shares)
    for tkr, cik in cfg["hyperscalers"].items():
        cf = attempt(f"edgar {tkr}", lambda cik=cik: sources.sec_companyfacts(cik))
        if cf:
            d.edgar[tkr] = {k: _concept_facts(cf, names) for k, names in EDGAR_CONCEPTS.items()}
        time.sleep(0.2)
    if syms:
        d.fpe = attempt("forward P/E", lambda: sources.forward_pe(syms)) or {}
    from . import altdata
    altdata.load(d, syms, live=True)
    return d


# ---- small helpers ------------------------------------------------------------------------

def upto(s, asof, n=1):
    if s is None:
        return None
    s = s.loc[:asof].dropna()
    return s if len(s) >= n else None


def near_high(s, pct_band, lookback=252):
    return s.iloc[-1] >= s.iloc[-lookback:].max() * (1 - pct_band / 100)


def res(value, score, note, details=None, as_of=None, source=None):
    return {"value": value, "score": score, "note": note, "details": details or {},
            "asOf": common.iso(as_of) if as_of is not None else None, "source": source}


def rsi(s, n=14):
    delta = s.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn)


def weekly(s):
    return s.resample("W-FRI").last().dropna()


# ---- classic indicators ----------------------------------------------------------------------

def ind_qqq_trend(d, asof, c):
    s = upto(d.close("QQQ"), asof, 210)
    if s is None:
        return None
    sma50, sma200 = s.rolling(50).mean(), s.rolling(200).mean()
    C, a, b = s.iloc[-1], sma50.iloc[-1], sma200.iloc[-1]
    diff = (sma50 - sma200).dropna()
    sign = np.sign(diff)
    flips = diff.index[(sign != sign.shift()) & sign.shift().notna()]
    last_cross = None
    if len(flips):
        t = flips[-1]
        last_cross = {"date": common.iso(t), "type": "golden" if sign.loc[t] > 0 else "death"}
    score = -1 if (C < b or a < b) else (0 if C < a else 1)
    note = (f"QQQ {C:.2f}: {pct(C / b - 1)} vs 200-day, {pct(C / a - 1)} vs 50-day; "
            f"50-day {'above' if a > b else 'below'} 200-day")
    if last_cross:
        note += f" (last {last_cross['type']} cross {last_cross['date']})"
    return res(common.rnd((C / b - 1) * 100, 2), score, note,
               {"close": common.rnd(C, 2), "sma50": common.rnd(a, 2), "sma200": common.rnd(b, 2),
                "lastCross": last_cross}, s.index[-1], "Yahoo Finance")


def vwap_bars(d):
    """QQQ daily bars with typical price x volume ((H+L+C)/3 x V), the building block of every VWAP."""
    if "vwap_bars" not in d.cache:
        b, c = d.qqq_bars, d.close("QQQ")
        if b is None or c is None:
            d.cache["vwap_bars"] = None
        else:
            df = b.assign(Close=c).dropna()
            df = df[df["Volume"] > 0]
            df["tpv"] = (df["High"] + df["Low"] + df["Close"]) / 3 * df["Volume"]
            d.cache["vwap_bars"] = df
    return d.cache["vwap_bars"]


def rolling_vwap(b, n):
    return b["tpv"].rolling(n).sum() / b["Volume"].rolling(n).sum()


def ind_qqq_vwap(d, asof, c):
    """QQQ vs volume-weighted average prices: a rolling N-day VWAP and two anchored VWAPs (the average
    price paid since the lowest low and since the highest high of the lookback window).
    Bearish: below the VWAP from the low (the rally's average buyer is underwater), or below a falling
    N-day VWAP and the VWAP from the high (sellers in control). Bullish: above a rising N-day VWAP and
    the VWAP from the high (or at a fresh high). Everything else, e.g. a shallow dip in an uptrend, is neutral."""
    b = vwap_bars(d)
    if b is None:
        return None
    b = b.loc[:asof]
    n, look, slope = c["window"], c["anchorLookback"], c["slopeDays"]
    if len(b) < max(look, n + slope) + 1:
        return None
    roll = rolling_vwap(b, n)
    C, v, v_prev = b["Close"].iloc[-1], roll.iloc[-1], roll.iloc[-1 - slope]
    rising = bool(v > v_prev)
    w = b.iloc[-look:]
    lo_t, hi_t = w["Low"].idxmin(), w["High"].idxmax()

    def anchored(t):
        s = b.loc[t:]
        return s["tpv"].sum() / s["Volume"].sum()

    a_lo, a_hi = anchored(lo_t), anchored(hi_t)
    # A high set in the last few sessions anchors a VWAP of just those days; price at/near a fresh high has
    # no overhead supply to clear, so that test counts as passed.
    fresh_high = len(b.loc[hi_t:]) <= slope

    def vs(x):
        return (C / x - 1) * 100

    lo_d, hi_d = common.iso(lo_t), common.iso(hi_t)
    if C < a_lo:
        score, why = -1, f"below the average price paid since the {lo_d} low: the rally's buyers are underwater"
    elif C < v and not rising and C < a_hi:
        score, why = -1, f"below a falling {n}-day VWAP and the average price paid since the {hi_d} high: sellers in control"
    elif C > v and rising and (C > a_hi or fresh_high):
        score, why = 1, (f"above a rising {n}-day VWAP" +
                         (f", near the {hi_d} high" if fresh_high else " and both anchored VWAPs"))
    else:
        score, why = 0, "mixed"
    note = (f"QQQ {C:.2f}: {vs(v):+.1f}% vs {n}-day VWAP ${v:.2f} ({'rising' if rising else 'falling'}), "
            f"{vs(a_lo):+.1f}% vs VWAP from the {lo_d} low (${a_lo:.2f}), "
            f"{vs(a_hi):+.1f}% vs VWAP from the {hi_d} high (${a_hi:.2f})")
    if score:
        note += f"; {why}"
    details = {"close": common.rnd(C, 2), "vwap": common.rnd(v, 2), "vwapWindow": n, "vwapRising": rising,
               "avwapLow": common.rnd(a_lo, 2), "avwapLowAnchor": lo_d, "pctVsAvwapLow": common.rnd(vs(a_lo), 2),
               "avwapHigh": common.rnd(a_hi, 2), "avwapHighAnchor": hi_d, "pctVsAvwapHigh": common.rnd(vs(a_hi), 2)}
    sv = d.session_vwap
    if sv and sv["date"] == common.iso(asof):
        sp = (sv["close"] / sv["vwap"] - 1) * 100
        note += f". Last session closed {sp:+.2f}% vs its intraday VWAP (${sv['vwap']:.2f})"
        details.update(sessionVwap=common.rnd(sv["vwap"], 2), sessionPctVsVwap=common.rnd(sp, 2))
    return res(common.rnd(vs(v), 2), score, note, details, b.index[-1], "Yahoo Finance (daily bars; 5-min bars for the session VWAP)")


def breadth_series(d):
    if "breadth" not in d.cache:
        m = d.members_px
        if m is None or m.shape[1] < 50:
            d.cache["breadth"] = None
        else:
            sma = m.rolling(200, min_periods=200).mean()
            valid = sma.notna() & m.notna()
            cnt = valid.sum(axis=1)
            share = ((m > sma) & valid).sum(axis=1) / cnt.replace(0, np.nan) * 100
            d.cache["breadth"] = share.where(cnt >= 50).dropna()
    return d.cache["breadth"]


def ind_breadth(d, asof, c):
    p = upto(breadth_series(d), asof, 70)
    ndx = upto(d.close("^NDX"), asof, 252)
    if p is None or ndx is None:
        return None
    v, prior_max = p.iloc[-1], p.iloc[-64:-1].max()
    div = bool(near_high(ndx, c["nearHighPct"]) and v <= prior_max - c["divergencePts"])
    score = -1 if (div or v < c["bearBelow"]) else (1 if v >= c["bullAbove"] else 0)
    note = f"{v:.0f}% of Nasdaq-100 members are above their 200-day"
    if div:
        note += f"; index near its high while breadth fell from {prior_max:.0f}%"
    return res(common.rnd(v, 1), score, note, {"max63d": common.rnd(prior_max, 1), "divergence": div},
               p.index[-1], "Yahoo Finance (current members)")


def ind_qqew_qqq(d, asof, c):
    q, e = upto(d.close("QQQ"), asof, 252), upto(d.close("QQEW"), asof, 60)
    if q is None or e is None:
        return None
    r = (e / q).dropna()
    sma = r.rolling(50).mean()
    chg20 = (r.iloc[-1] / r.iloc[-21] - 1) * 100
    vs50 = (r.iloc[-1] / sma.iloc[-1] - 1) * 100
    nh = bool(near_high(q, c["nearHighPct"]))
    if nh and vs50 < 0 and chg20 <= c["drop20dPct"]:
        score, note = -1, f"QQQ near its high while equal-weight lags: ratio {chg20:+.1f}% in 20 days"
    elif vs50 > 0:
        score, note = 1, f"Equal-weight keeping up: ratio {vs50:+.1f}% vs its 50-day"
    else:
        score, note = 0, f"Ratio {vs50:+.1f}% vs its 50-day, {chg20:+.1f}% in 20 days"
    return res(common.rnd(r.iloc[-1], 4), score, note,
               {"vs50dPct": common.rnd(vs50, 2), "change20dPct": common.rnd(chg20, 2), "qqqNearHigh": nh},
               r.index[-1], "Yahoo Finance")


def ind_weekly_rsi(d, asof, c):
    s = upto(d.close("QQQ"), asof, 300)
    if s is None:
        return None
    w = weekly(s)
    r = rsi(w)
    recent, prior = w.iloc[-8:], w.iloc[-26:-8]
    i1, i0 = recent.idxmax(), prior.idxmax()
    div = bool(w.loc[i1] > w.loc[i0] and r.loc[i1] < r.loc[i0] - 2)
    v = r.iloc[-1]
    if div or v < c["bearBelow"]:
        score = -1
    elif c["bullLow"] <= v <= c["bullHigh"]:
        score = 1
    else:
        score = 0
    note = f"Weekly RSI {v:.1f}"
    if div:
        note += (f"; bearish divergence: price high {w.loc[i1]:.2f} ({common.iso(i1)}) above "
                 f"{w.loc[i0]:.2f} ({common.iso(i0)}) but RSI {r.loc[i1]:.1f} < {r.loc[i0]:.1f}")
    elif v > c["bullHigh"]:
        note += " (overbought)"
    return res(common.rnd(v, 1), score, note, {"divergence": div}, w.index[-1], "Yahoo Finance")


def ind_weekly_macd(d, asof, c):
    s = upto(d.close("QQQ"), asof, 300)
    if s is None:
        return None
    w = weekly(s)
    macd = w.ewm(span=12, adjust=False).mean() - w.ewm(span=26, adjust=False).mean()
    sig = macd.ewm(span=9, adjust=False).mean()
    hist = macd - sig
    m, sg = macd.iloc[-1], sig.iloc[-1]
    crossed = hist.iloc[-6:]
    cross_down = bool(((crossed.shift() > 0) & (crossed < 0)).any())
    if m < sg:
        score, note = -1, "Weekly MACD below its signal line" + (" (crossed down in last 6 weeks)" if cross_down else "")
    elif m > 0:
        score, note = 1, "Weekly MACD above its signal line and above zero"
    else:
        score, note = 0, "Weekly MACD above its signal line but below zero"
    return res(common.rnd(hist.iloc[-1], 3), score, note,
               {"macd": common.rnd(m, 3), "signal": common.rnd(sg, 3), "crossDown6w": cross_down},
               w.index[-1], "Yahoo Finance")


def ind_vix_term(d, asof, c):
    vix, v3 = upto(d.close("^VIX"), asof), upto(d.close("^VIX3M"), asof)
    if vix is None or v3 is None:
        return None
    both = pd.concat([vix, v3], axis=1).dropna()
    if both.empty:
        return None
    v, three = both.iloc[-1, 0], both.iloc[-1, 1]
    ratio = v / three
    vxn = upto(d.close("^VXN"), asof)
    if ratio >= 1:
        score, note = -1, f"VIX {v:.1f} above 3-month VIX {three:.1f}: curve inverted"
    elif v < c["complacentBelow"]:
        score, note = -1, f"VIX {v:.1f} under {c['complacentBelow']}: complacency"
    elif ratio < c["calmRatio"] and v < c["calmVix"]:
        score, note = 1, f"VIX {v:.1f} / VIX3M {three:.1f} = {ratio:.2f}: normal upward curve"
    else:
        score, note = 0, f"VIX {v:.1f} / VIX3M {three:.1f} = {ratio:.2f}"
    return res(common.rnd(ratio, 3), score, note,
               {"vix": common.rnd(v, 2), "vix3m": common.rnd(three, 2),
                "vxn": common.rnd(vxn.iloc[-1], 2) if vxn is not None else None},
               both.index[-1], "Yahoo Finance (CBOE indices)")


def ind_vvix(d, asof, c):
    s = upto(d.close("^VVIX"), asof)
    if s is None:
        return None
    v = s.iloc[-1]
    score = -1 if v >= c["bearAbove"] else (1 if c["bullLow"] <= v <= c["bullHigh"] else 0)
    return res(common.rnd(v, 2), score, f"VVIX {v:.1f}", None, s.index[-1], "Yahoo Finance (CBOE)")


def ind_hy_oas(d, asof, c):
    s = upto(d.fred.get("BAMLH0A0HYM2"), asof, 30)
    if s is None:
        return None
    v = s.iloc[-1]
    low = s.iloc[-c["lookback"]:].min()
    wid = v - low
    ch20 = v - s.iloc[-21]
    score = -1 if wid >= c["bearWidening"] else (0 if wid >= c["neutralWidening"] else 1)
    note = f"HY spread {v:.2f}%: {wid * 100:+.0f}bp from its 1-year low of {low:.2f}%, {ch20 * 100:+.0f}bp in 20 days"
    out = res(common.rnd(v, 3), score, note,
              {"low1y": common.rnd(low, 3), "wideningBp": common.rnd(wid * 100, 0)},
              s.index[-1], "FRED (ICE BofA BAMLH0A0HYM2)")
    out["change20d"] = common.rnd(ch20, 3)
    return out


def ind_hyg_ief(d, asof, c):
    h, i = upto(d.close("HYG"), asof, 210), upto(d.close("IEF"), asof, 210)
    if h is None or i is None:
        return None
    r = (h / i).dropna()
    a, b = r.rolling(50).mean().iloc[-1], r.rolling(200).mean().iloc[-1]
    v = r.iloc[-1]
    score = -1 if (v < a and v < b) else (1 if (v > a and v > b) else 0)
    note = f"HYG/IEF {pct(v / a - 1)} vs 50-day, {pct(v / b - 1)} vs 200-day"
    return res(common.rnd(v, 4), score, note, {"sma50": common.rnd(a, 4), "sma200": common.rnd(b, 4)},
               r.index[-1], "Yahoo Finance")


def ind_real_10y(d, asof, c):
    s = upto(d.fred.get("DFII10"), asof, c["lookback"] + 2)
    if s is None:
        return None
    v, ch = s.iloc[-1], s.iloc[-1] - s.iloc[-1 - c["lookback"]]
    score = -1 if ch >= c["bearJump"] else (1 if ch <= c["bullDrop"] else 0)
    out = res(common.rnd(v, 3), score, f"Real 10y {v:.2f}%, {ch * 100:+.0f}bp over 1 month",
              {"change1mBp": common.rnd(ch * 100, 0)}, s.index[-1], "FRED (DFII10)")
    out["change20d"] = common.rnd(ch, 3)
    return out


def ind_curve(d, asof, c):
    s = upto(d.fred.get("T10Y2Y"), asof, c["lookback"] + 2)
    if s is None:
        return None
    v = s.iloc[-1]
    ch = v - s.iloc[-1 - c["lookback"]]
    inv_recent = bool(s.iloc[-c["inversionLookback"]:].min() < 0)
    if inv_recent and v > 0 and ch >= c["steepening"]:
        score, note = -1, f"2s10s {v:+.2f}: steepened {ch * 100:+.0f}bp in 3 months after an inversion"
    elif v < 0:
        score, note = 0, f"2s10s {v:+.2f}: inverted"
    elif abs(ch) < c["steepening"]:
        score, note = 1, f"2s10s {v:+.2f}, {ch * 100:+.0f}bp in 3 months"
    else:
        score, note = 0, f"2s10s {v:+.2f}, {ch * 100:+.0f}bp in 3 months"
    return res(common.rnd(v, 3), score, note, {"change3mBp": common.rnd(ch * 100, 0),
               "invertedLast2y": inv_recent}, s.index[-1], "FRED (T10Y2Y)")


def ind_nfci(d, asof, c):
    s = upto(d.fred.get("NFCI"), asof, 15)
    if s is None:
        return None
    v, ch = s.iloc[-1], s.iloc[-1] - s.iloc[-14]
    if v > 0 or ch >= c["tightening13w"]:
        score, note = -1, f"NFCI {v:+.3f} ({ch:+.3f} over 13 weeks): conditions tightening"
    elif v < c["bullBelow"] and ch <= 0.05:
        score, note = 1, f"NFCI {v:+.3f} ({ch:+.3f} over 13 weeks): loose"
    else:
        score, note = 0, f"NFCI {v:+.3f} ({ch:+.3f} over 13 weeks)"
    return res(common.rnd(v, 3), score, note, {"change13w": common.rnd(ch, 3)}, s.index[-1], "FRED (NFCI)")


def ind_dxy(d, asof, c):
    s = upto(d.close("DX-Y.NYB"), asof, c["lookback"] + 2)
    if s is None:
        return None
    v, ch = s.iloc[-1], (s.iloc[-1] / s.iloc[-1 - c["lookback"]] - 1) * 100
    score = -1 if ch >= c["bearChangePct"] else (1 if ch <= c["bullChangePct"] else 0)
    return res(common.rnd(v, 2), score, f"DXY {v:.2f}, {ch:+.1f}% over 3 months",
               {"change3mPct": common.rnd(ch, 2)}, s.index[-1], "Yahoo Finance (ICE)")


def ind_aaii(d, asof, c):
    s = upto(d.aaii, asof)
    if s is None or (asof - s.index[-1]).days > 14:
        return None
    v = s.iloc[-1]
    return res(common.rnd(v, 1), scoring.score_aaii(v, c),
               f"Bulls minus bears {v:+.1f} pts (week of {common.iso(s.index[-1])})",
               {"avg4w": common.rnd(s.iloc[-4:].mean(), 1)}, s.index[-1], "AAII sentiment survey")


def ind_put_call(d, asof, c):
    s = upto(d.putcall, asof)
    if s is None or (asof - s.index[-1]).days > 7:
        return None
    avg = s.iloc[-5:].mean()
    return res(common.rnd(avg, 3), scoring.score_put_call(avg, c),
               f"Equity put/call {s.iloc[-1]:.2f}, {min(5, len(s))}-day avg {avg:.2f}",
               {"latest": common.rnd(s.iloc[-1], 3)}, s.index[-1], "CBOE")


def ind_margin(d, asof, c):
    if d.finra is None:
        return None
    s = d.finra[d.finra.index + pd.Timedelta(days=25) <= asof]
    if len(s) < 13:
        return None
    yoy = s / s.shift(12) - 1
    v, peak6, y, ymax6 = s.iloc[-1], s.iloc[-6:].max(), yoy.iloc[-1] * 100, yoy.iloc[-6:].max() * 100
    rolling = bool(v <= peak6 * (1 - c["rollPct"] / 100))
    if ymax6 >= c["growthPct"] and rolling:
        score, note = -1, f"Margin debt ${v / 1000:,.0f}bn is {pct(v / peak6 - 1)} off its peak after {ymax6:.0f}% 12-month growth: rolling over"
    elif y >= c["frothPct"]:
        score, note = 0, f"Margin debt ${v / 1000:,.0f}bn, up {y:.0f}% over 12 months and still climbing"
    elif rolling:
        score, note = 0, f"Margin debt ${v / 1000:,.0f}bn, {pct(v / peak6 - 1)} off its 6-month peak"
    else:
        score, note = 1, f"Margin debt ${v / 1000:,.0f}bn, {y:+.0f}% over 12 months"
    return res(common.rnd(y, 1), score, note + f" ({s.index[-1]:%b %Y})",
               {"debitBalancesBn": common.rnd(v / 1000, 1), "offPeak6mPct": common.rnd((v / peak6 - 1) * 100, 1),
                "maxYoy6mPct": common.rnd(ymax6, 1)}, s.index[-1], "FINRA")


def ind_tqqq(d, asof, c):
    s = upto(d.tqqq, asof, 60)
    if s is None or (asof - s.index[-1]).days > 7:
        return None
    w = s.iloc[-252:]
    v = s.iloc[-1]
    rank = (w < v).mean() * 100
    score = -1 if rank >= c["bearPctile"] else (1 if rank <= c["bullPctile"] else 0)
    return res(common.rnd(v, 1), score,
               f"{v:,.0f}M shares, {rank:.0f}th percentile of the past year",
               {"percentile1y": common.rnd(rank, 0), "change3mPct": common.rnd((v / w.iloc[-min(63, len(w))] - 1) * 100, 1)},
               s.index[-1], "ProShares")


def ind_forward_pe(d, asof, c):
    if not d.fpe or not d.members:
        return None
    caps = {m["symbol"]: m["marketCap"] for m in d.members if m.get("marketCap")}
    tot = sum(caps.values())
    num = den = 0.0
    for sym, cap in caps.items():
        pe = d.fpe.get(sym)
        if pe and pe > 0:
            num += cap
            den += cap / pe
    cover = num / tot if tot else 0
    if den == 0 or cover < c["minCoverage"]:
        return None
    pe = num / den
    return res(common.rnd(pe, 2), scoring.score_forward_pe(pe, c),
               f"Cap-weighted P/E on next-fiscal-year EPS {pe:.1f} ({cover:.0%} of index cap with positive "
               f"estimates). Reads lower than 12-month-forward figures quoted by FactSet.",
               {"coverage": common.rnd(cover, 3), "basis": "Yahoo forwardPE = price / next fiscal year EPS"},
               asof, "Yahoo Finance estimates, Nasdaq market caps")


def ind_top10(d, asof, c):
    caps = sorted((m["marketCap"] for m in d.members if m.get("marketCap")), reverse=True)
    if len(caps) < 90:
        return None
    w = sum(caps[:10]) / sum(caps) * 100
    top = sorted(d.members, key=lambda m: m.get("marketCap") or 0, reverse=True)[:10]
    return res(common.rnd(w, 2), scoring.score_top10(w, c),
               f"Top 10 hold {w:.1f}% of Nasdaq-100 market cap (uncapped)",
               {"top10": [m["symbol"] for m in top]}, asof, "Nasdaq")


# ---- Burry-inspired indicators ------------------------------------------------------------------

def krinsky_signals(s, drop, rally):
    """NDX falls `drop` from its running peak, then rallies `rally` off the trough."""
    sigs, phase, peak, trough = [], "drop", None, None
    for t, c in s.items():
        if phase == "drop":
            peak = c if peak is None else max(peak, c)
            if c <= peak * (1 - drop):
                phase, trough = "rally", c
        else:
            trough = min(trough, c)
            if c >= trough * (1 + rally):
                sigs.append({"date": t, "peak": peak, "trough": trough})
                phase, peak = "drop", c
    return sigs


def krinsky_state(d, cfg):
    if "krinsky" in d.cache:
        return d.cache["krinsky"]
    k = cfg["krinsky"]
    s = d.ndx_long
    if s is None or len(s) < 300:
        d.cache["krinsky"] = None
        return None
    sigs = krinsky_signals(s, k["dropPct"] / 100, k["rallyPct"] / 100)
    pos = {t: i for i, t in enumerate(s.index)}
    fwd_min = s[::-1].rolling(21, min_periods=21).min()[::-1].shift(-1)
    base_mdd = (fwd_min / s - 1).dropna()
    dd, rets = [], []
    for sg in sigs:
        i = pos[sg["date"]]
        if i + 21 < len(s):
            dd.append(s.iloc[i + 1:i + 22].min() / s.iloc[i] - 1)
            rets.append(s.iloc[i + 21] / s.iloc[i] - 1)
    stats = {
        "signals": len(dd),
        "since": common.iso(s.index[0]),
        "avgMaxDrawdown30d": common.rnd(np.mean(dd) * 100, 1) if dd else None,
        "medianMaxDrawdown30d": common.rnd(np.median(dd) * 100, 1) if dd else None,
        "avgReturn30d": common.rnd(np.mean(rets) * 100, 1) if rets else None,
        "shareWithDrawdownOver5pct": common.rnd(np.mean(np.array(dd) <= -0.05) * 100, 0) if dd else None,
        "baselineAvgMaxDrawdown30d": common.rnd(base_mdd.mean() * 100, 1),
    }
    d.cache["krinsky"] = {"signals": sigs, "stats": stats}
    return d.cache["krinsky"]


def ind_krinsky(d, asof, c, cfg=None):
    st = krinsky_state(d, cfg)
    if st is None:
        return None
    k = cfg["krinsky"]
    past = [s for s in st["signals"] if s["date"] <= asof]
    last = past[-1] if past else None
    end = last["date"] + pd.Timedelta(days=k["windowDays"]) if last else None
    open_ = bool(last and asof <= end)
    stt = st["stats"]
    hist = (f"after {stt['signals']} past signals the avg 30-day max drawdown was {stt['avgMaxDrawdown30d']}% "
            f"(vs {stt['baselineAvgMaxDrawdown30d']}% on all days)")
    if open_:
        note = f"Window open since {common.iso(last['date'])} until {common.iso(end)}; {hist}"
    else:
        note = f"No open window (last signal {common.iso(last['date']) if last else 'none'}); {hist}"
    ref = upto(d.close(k["referenceSymbol"]), asof)
    details = {"lastSignal": common.iso(last["date"]) if last else None, "windowEnds": common.iso(end),
               "referenceLevel": k["referenceLevel"], "referenceSymbol": k["referenceSymbol"]}
    if ref is not None:
        details["referenceClose"] = common.rnd(ref.iloc[-1], 2)
        details["pctAboveReference"] = common.rnd((ref.iloc[-1] / k["referenceLevel"] - 1) * 100, 2)
    return res(open_, -1 if open_ else 0, note, details, asof, "Yahoo Finance (^NDX)")


# EDGAR: trailing-twelve-month values from 10-K/10-Q facts, as known on a given date.

def _concept_facts(cf, names):
    best = None
    gaap = cf.get("facts", {}).get("us-gaap", {})
    for name in names:
        items = [x for x in gaap.get(name, {}).get("units", {}).get("USD", [])
                 if x.get("start") and str(x.get("form", "")).startswith(("10-K", "10-Q"))]
        if not items:
            continue
        last_end = max(x["end"] for x in items)
        if best is None or last_end > best["lastEnd"]:
            best = {"concept": name, "items": items, "lastEnd": last_end,
                    "filed": sorted({x["filed"] for x in items})}
    return best


def ttm_series(items, asof_s):
    fx = {}
    for x in items:
        if x["filed"] > asof_s:
            continue
        key = (x["start"], x["end"])
        if key not in fx or x["filed"] > fx[key]["filed"]:
            fx[key] = x
    D = dt.date.fromisoformat
    facts = [(D(s), D(e), float(v["val"])) for (s, e), v in fx.items()]
    annual = {e: val for s, e, val in facts if 350 <= (e - s).days <= 380}
    by_end = {}
    for s, e, val in facts:
        by_end.setdefault(e, []).append((s, val))
    out = []
    for e in sorted(by_end):
        if e in annual:
            out.append((e, annual[e]))
            continue
        cands = [(s, val) for s, val in by_end[e] if (e - s).days < 350]
        if not cands:
            continue
        s, ytd = min(cands, key=lambda t: t[0])
        dur = (e - s).days
        prev_annual = next((val for ae, val in annual.items() if 0 <= (s - ae).days <= 10), None)
        prior = next((v2 for s2, e2, v2 in facts
                      if abs((e - e2).days - 365) <= 12 and abs((e2 - s2).days - dur) <= 12), None)
        if prev_annual is not None and prior is not None:
            out.append((e, ytd + prev_annual - prior))
    return out


def _ttm_cached(d, tkr, key, asof_s):
    node = d.edgar.get(tkr, {}).get(key)
    if not node:
        return []
    i = bisect.bisect_right(node["filed"], asof_s)
    if i == 0:
        return []
    ck = ("ttm", tkr, key, node["filed"][i - 1])
    if ck not in d.cache:
        d.cache[ck] = ttm_series(node["items"], asof_s)
    return d.cache[ck]


def hyperscalers_at(d, asof):
    asof_s = common.iso(asof)
    ck = ("hyp", asof_s)
    if ck in d.cache:
        return d.cache[ck]
    rows = []
    for tkr in d.edgar:
        ser = {k: _ttm_cached(d, tkr, k, asof_s) for k in EDGAR_CONCEPTS}
        if not ser["capex"]:
            continue
        end, capex = ser["capex"][-1]

        def at(key, when, tol=5):
            for e, v in reversed(ser[key]):
                if abs((e - when).days) <= tol:
                    return v
            return None

        rows.append({"ticker": tkr, "periodEnd": end.isoformat(), "capexTTM": capex,
                     "ocfTTM": at("ocf", end), "daTTM": at("da", end), "revTTM": at("rev", end),
                     "revTTMYearAgo": at("rev", end - dt.timedelta(days=365), tol=12)})
    agg = None
    ok = [r for r in rows if r["ocfTTM"]]
    if len(ok) >= 3:
        cap = sum(r["capexTTM"] for r in ok)
        agg = {"capexToOcf": cap / sum(r["ocfTTM"] for r in ok), "companies": len(ok)}
        da = [r for r in rows if r["daTTM"]]
        if len(da) >= 3:
            agg["capexToDa"] = sum(r["capexTTM"] for r in da) / sum(r["daTTM"] for r in da)
        rv = [r for r in rows if r["revTTM"] and r["revTTMYearAgo"]]
        if len(rv) >= 3:
            agg["revGrowth"] = sum(r["revTTM"] for r in rv) / sum(r["revTTMYearAgo"] for r in rv) - 1
    d.cache[ck] = (rows, agg)
    return rows, agg


def _company_table(rows):
    return [{"ticker": r["ticker"], "periodEnd": r["periodEnd"],
             "capexBn": common.rnd(r["capexTTM"] / 1e9, 1),
             "capexToOcf": common.rnd(r["capexTTM"] / r["ocfTTM"], 3) if r["ocfTTM"] else None,
             "capexToDa": common.rnd(r["capexTTM"] / r["daTTM"], 2) if r["daTTM"] else None,
             "revGrowth": common.rnd(r["revTTM"] / r["revTTMYearAgo"] - 1, 3)
             if r["revTTM"] and r["revTTMYearAgo"] else None} for r in rows]


def ind_capex(d, asof, c):
    rows, now = hyperscalers_at(d, asof)
    _, prev = hyperscalers_at(d, asof - pd.Timedelta(days=92))
    if not now:
        return None
    v = now["capexToOcf"]
    rising = bool(prev and v > prev["capexToOcf"] + 0.005)
    slowing = bool(prev and now.get("revGrowth") is not None and prev.get("revGrowth") is not None
                   and now["revGrowth"] < prev["revGrowth"])
    if v >= c["bearAbove"] and rising and slowing:
        score = -1
    elif v < c["bullBelow"] and not rising:
        score = 1
    else:
        score = 0
    note = f"Capex is {v:.0%} of operating cash flow (TTM, {now['companies']} hyperscalers)"
    if prev:
        note += f", {'up' if rising else 'not up'} from {prev['capexToOcf']:.0%} a quarter ago"
    if now.get("revGrowth") is not None:
        note += f"; revenue growth {now['revGrowth']:.1%}" + (" and slowing" if slowing else "")
    return res(common.rnd(v, 4), score, note,
               {"previousQuarter": common.rnd(prev["capexToOcf"], 4) if prev else None,
                "revGrowth": common.rnd(now.get("revGrowth"), 4),
                "revGrowthPrevQuarter": common.rnd(prev.get("revGrowth"), 4) if prev else None,
                "rising": rising, "revenueSlowing": slowing, "companies": _company_table(rows)},
               asof, "SEC EDGAR XBRL")


def ind_depreciation(d, asof, c):
    _, now = hyperscalers_at(d, asof)
    _, q1 = hyperscalers_at(d, asof - pd.Timedelta(days=92))
    _, q2 = hyperscalers_at(d, asof - pd.Timedelta(days=184))
    if not now or "capexToDa" not in now:
        return None
    v = now["capexToDa"]
    seq = [x["capexToDa"] for x in (q2, q1) if x and "capexToDa" in x] + [v]
    rising2 = len(seq) == 3 and seq[0] < seq[1] < seq[2]
    falling = len(seq) >= 2 and seq[-1] < seq[-2]
    score = -1 if rising2 else (1 if falling else 0)
    trail = " -> ".join(f"{x:.2f}x" for x in seq)
    note = f"Capex is {v:.2f}x depreciation (TTM); last 3 quarters {trail}" + (" (still rising)" if rising2 else "")
    return res(common.rnd(v, 3), score, note, {"trail": [common.rnd(x, 3) for x in seq]},
               asof, "SEC EDGAR XBRL")


def ind_ai_credit(d, asof, c):
    bizd, q = upto(d.close("BIZD"), asof, 60), upto(d.close("QQQ"), asof, 252)
    oas = upto(d.fred.get("BAMLH0A0HYM2"), asof, 25)
    if bizd is None or q is None:
        return None
    b20 = (bizd.iloc[-1] / bizd.iloc[-21] - 1) * 100
    b_vs50 = (bizd.iloc[-1] / bizd.rolling(50).mean().iloc[-1] - 1) * 100
    oas20 = (oas.iloc[-1] - oas.iloc[-21]) if oas is not None else None
    hold = bool(near_high(q, c["nearHighPct"]))
    weak = b20 <= c["bizdDropPct"] or (oas20 is not None and oas20 >= c["oasJump"])
    orcl = upto(d.close("ORCL"), asof, 25)
    orcl_rel = ((orcl.iloc[-1] / orcl.iloc[-21]) / (q.iloc[-1] / q.iloc[-21]) - 1) * 100 if orcl is not None else None
    if weak and hold:
        score = -1
        note = f"Credit cracking while QQQ holds up: BDCs (BIZD) {b20:+.1f}% in 20 days"
    elif b_vs50 > 0 and (oas20 is None or oas20 <= 0):
        score = 1
        note = f"BDCs {b20:+.1f}% in 20 days and above their 50-day; HY spread not widening"
    else:
        score = 0
        note = f"BDCs (BIZD) {b20:+.1f}% in 20 days, {b_vs50:+.1f}% vs 50-day"
    if oas20 is not None:
        note += f"; HY spread {oas20 * 100:+.0f}bp in 20 days"
    return res(common.rnd(b20, 2), score, note,
               {"bizdVs50dPct": common.rnd(b_vs50, 2), "hyOas20dBp": common.rnd(oas20 * 100, 0) if oas20 is not None else None,
                "orclVsQqq20dPct": common.rnd(orcl_rel, 2), "qqqNearHigh": hold,
                "missing": "ORCL and CRWV bond spreads need a paid bond-price feed; add notes by hand."},
               bizd.index[-1], "Yahoo Finance, FRED")


def ind_semis(d, asof, c):
    q, smh, nv = upto(d.close("QQQ"), asof, 60), upto(d.close("SMH"), asof, 60), upto(d.close("NVDA"), asof, 60)
    if q is None or smh is None or nv is None:
        return None
    out = {}
    for name, s in (("SMH", smh), ("NVDA", nv)):
        r = (s / q).dropna()
        out[name] = (r.iloc[-1] / r.rolling(50).mean().iloc[-1] - 1) * 100
    above = sum(v > 0 for v in out.values())
    score = 1 if above == 2 else (-1 if above == 0 else 0)
    note = f"SMH/QQQ {out['SMH']:+.1f}% vs its 50-day, NVDA/QQQ {out['NVDA']:+.1f}%"
    if score == -1:
        note += ": semis leadership broken"
    return res(common.rnd(out["SMH"], 2), score, note,
               {"smhVs50dPct": common.rnd(out["SMH"], 2), "nvdaVs50dPct": common.rnd(out["NVDA"], 2)},
               q.index[-1], "Yahoo Finance")


INDICATORS = [
    ("qqq_trend", ind_qqq_trend), ("qqq_vwap", ind_qqq_vwap), ("ndx_breadth_200d", ind_breadth), ("qqew_qqq", ind_qqew_qqq),
    ("weekly_rsi", ind_weekly_rsi), ("weekly_macd", ind_weekly_macd), ("vix_term", ind_vix_term),
    ("vvix", ind_vvix), ("hy_oas", ind_hy_oas), ("hyg_ief", ind_hyg_ief), ("real_10y", ind_real_10y),
    ("curve_2s10s", ind_curve), ("nfci", ind_nfci), ("dxy", ind_dxy), ("aaii", ind_aaii),
    ("equity_put_call", ind_put_call), ("naaim", None), ("margin_debt", ind_margin),
    ("tqqq_shares", ind_tqqq), ("ndx_forward_pe", ind_forward_pe), ("top10_weight", ind_top10),
    ("krinsky", ind_krinsky), ("capex_gluttony", ind_capex), ("depreciation_gap", ind_depreciation),
    ("ai_credit_stress", ind_ai_credit), ("semis_leadership", ind_semis), ("burry_posture", None),
]


def _with_alt():
    from . import altdata
    return INDICATORS + [(iid, fn) for iid, fn, _s in altdata.INDICATORS]
SNAPSHOT_ONLY = {"ndx_forward_pe", "top10_weight"}


def compute_all(d, asof, cfg, live=True):
    out = []
    for iid, fn in _with_alt():
        c = cfg["indicators"][iid]
        base = {"id": iid, "category": c["category"], "label": c["label"], "weight": c["weight"],
                "forward": bool(c.get("forward"))}
        r = None
        if fn is not None and (live or iid not in SNAPSHOT_ONLY):
            try:
                r = fn(d, asof, c, cfg) if iid == "krinsky" else fn(d, asof, c)
            except Exception as e:  # noqa: BLE001
                if live:
                    log(f"{iid}: error {type(e).__name__}: {e}")
                r = {"value": None, "score": None, "note": f"error: {type(e).__name__}: {e}"}
        if r is None:
            r = {"value": None, "score": None,
                 "note": "Manual input" if fn is None else "Data unavailable"}
        base.update(r)
        base["state"] = scoring.state_of(base.get("score"))
        out.append(base)
    return out


def _calendar(d):
    try:
        from . import altdata
        return altdata.calendar(d)
    except Exception as e:  # noqa: BLE001
        log(f"calendar failed: {e}")
        return None


def krinsky_panel(d, asof, cfg):
    st = krinsky_state(d, cfg)
    ind = ind_krinsky(d, asof, cfg["indicators"]["krinsky"], cfg)
    if st is None or ind is None:
        return None
    recent = [{"date": common.iso(s["date"]),
               "windowEnds": common.iso(s["date"] + pd.Timedelta(days=cfg["krinsky"]["windowDays"])),
               "peak": common.rnd(s["peak"], 2), "trough": common.rnd(s["trough"], 2)}
              for s in st["signals"] if s["date"] >= asof - pd.Timedelta(days=730)]
    return {"windowOpen": ind["value"], **ind["details"], "stats": st["stats"], "recentSignals": recent,
            "definition": (f"{cfg['krinsky']['index']} closes {cfg['krinsky']['dropPct']}% below its running peak, "
                           f"then rallies {cfg['krinsky']['rallyPct']}% off the low; the signal opens a "
                           f"{cfg['krinsky']['windowDays']}-day high-risk window.")}


def write_price_history(d, cfg):
    q = d.close("QQQ")
    df = pd.DataFrame({"close": q, "sma50": q.rolling(50).mean(), "sma200": q.rolling(200).mean()})
    if d.close("^NDX") is not None:
        df["ndx"] = d.close("^NDX")
    vw_n = cfg["indicators"]["qqq_vwap"]["window"]
    b = vwap_bars(d)
    if b is not None:
        df["vwap"] = rolling_vwap(b, vw_n).reindex(df.index)
    df = df.iloc[-800:]
    rows = [{"date": common.iso(t), **{k: common.rnd(v, 2) for k, v in r.items()}} for t, r in df.iterrows()]
    st = krinsky_state(d, cfg)
    sigs = []
    if st:
        start = df.index[0]
        sigs = [{"date": common.iso(s["date"]),
                 "windowEnds": common.iso(s["date"] + pd.Timedelta(days=cfg["krinsky"]["windowDays"]))}
                for s in st["signals"] if s["date"] >= start]
    common.write_json(common.DATA / "history" / "qqq.json",
                      {"generatedAt": common.utc_now_iso(), "referenceLevel": cfg["krinsky"]["referenceLevel"],
                       "referenceSymbol": cfg["krinsky"]["referenceSymbol"], "krinskySignals": sigs,
                       "vwapWindow": vw_n, "rows": rows},
                      compact=True)


def run(backfill_days=0, force=False):
    cfg = publish.load_config()
    d = load(cfg)
    asof = d.close("QQQ").index[-1]
    prev = common.read_json(publish.AUTO)
    if prev and prev.get("asOf") == common.iso(asof) and not force and not backfill_days:
        log(f"Already published {common.iso(asof)}; nothing new (use --force to rebuild).")
        return None
    inds = compute_all(d, asof, cfg, live=True)
    auto = {
        "asOf": common.iso(asof),
        "generatedAt": common.utc_now_iso(),
        "indicators": inds,
        "krinsky": krinsky_panel(d, asof, cfg),
        "calendar": _calendar(d),
        "sourceErrors": d.errors,
        "disclaimer": DISCLAIMER,
    }
    common.write_json(publish.AUTO, auto)
    extra = []
    if backfill_days:
        dates = d.close("QQQ").index[-backfill_days - 1:-1]
        log(f"backfilling {len(dates)} sessions...")
        for t in dates:
            snap_inds = compute_all(d, t, cfg, live=False)
            snap = {"asOf": common.iso(t), "indicators": snap_inds}
            snap["composite"] = scoring.composite(snap_inds, cfg)
            snap["forward"] = scoring.composite(snap_inds, cfg, forward_only=True)
            extra.append(publish.history_row(snap, backfilled=True))
    latest = publish.publish(auto, extra_history=extra)
    write_price_history(d, cfg)
    try:
        from . import altdata
        hist = common.read_json(publish.HISTORY, {"rows": []})["rows"]
        altdata.write_chart_data(d, cfg, hist)
    except Exception as e:  # noqa: BLE001
        log(f"alt chart data failed: {type(e).__name__}: {e}")
    try:
        from . import sentiment
        sentiment.run(common.iso(asof))
    except Exception as e:  # noqa: BLE001 - never block the risk publish
        log(f"sentiment update failed: {type(e).__name__}: {e}")
    comp, fw = latest["composite"], latest["forward"]
    log(f"{latest['asOf']}: composite {comp['score']} ({comp['regime']}), coverage {comp['coverage']:.0%}; "
        f"forward blend {fw['score']} ({fw['regime']}), coverage {fw['coverage']:.0%}")
    for i in latest["indicators"]:
        log(f"  {i['state']:<11} {i['id']:<17} {i.get('note') or ''}")
    return latest
