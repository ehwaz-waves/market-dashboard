"""Weekly unusual-activity screen of every US-listed common stock.

Runs before the open. Universe: Nasdaq's screener list (NASDAQ, NYSE, AMEX) minus warrants,
units, rights, preferreds and notes. Daily bars from Yahoo. For each stock, the last 5
sessions are compared with the 50 sessions before them:

  z      5-day log return / (baseline daily volatility * sqrt(5))
  rvol   average volume this week / baseline average volume (rvolMax = biggest single day)
  gap    largest open-vs-prior-close gap this week
  atr    average true range this week / baseline average true range

Each measure is scaled so 1.0 = its threshold; the unusual score is the length of that
vector, so a stock that trips two signals ranks above one that trips a single signal.
"""
from __future__ import annotations

import math
import re
import time

import numpy as np
import pandas as pd

from . import common, sources

OUT = common.DATA / "screener"
EXCLUDE_NAME = re.compile(
    r"\b(warrants?|rights?|units?|preferred|pfd|notes due|debentures?|subordinated|"
    r"senior notes|baby bonds?|trust preferred|depositary shares? (?:each )?representing)\b"
    r"|%\s|\d+(?:\.\d+)?%", re.I)


def log(msg):
    print(f"[screen] {msg}", flush=True)


def universe(rows):
    out = []
    for r in rows:
        sym = (r.get("symbol") or "").strip()
        name = (r.get("name") or "").strip()
        if not sym or "^" in sym or " " in sym or len(sym) > 6:
            continue
        if EXCLUDE_NAME.search(name):
            continue
        out.append({
            "s": sources.yahoo_symbol(sym),
            "n": re.sub(r"\s+(Common Stock|Class [A-C] (?:Common|Ordinary) Shares?|Ordinary Shares|"
                        r"American Depositary Shares?.*|Common Shares?|Inc\.? Common Stock)$", "",
                        name, flags=re.I).strip(),
            "sec": (r.get("sector") or "").strip() or "Other",
            "ind": (r.get("industry") or "").strip() or "Other",
            "mc": sources._num(r.get("marketCap")) or 0.0,
            "cty": (r.get("country") or "").strip(),
        })
    seen, uniq = set(), []
    for u in out:
        if u["s"] not in seen:
            seen.add(u["s"])
            uniq.append(u)
    return uniq


def compute(o, h, l, c, v, cfg):
    """Vectorised metrics. Inputs are aligned DataFrames (dates x tickers)."""
    W, B = cfg["windowDays"], cfg["baselineDays"]
    n = len(c)
    win, base = slice(n - W, n), slice(n - W - B, n - W)
    c_prev = c.shift(1)
    logret = np.log(c / c_prev)
    sigma = logret.iloc[base].std()
    nbase = logret.iloc[base].notna().sum()
    r1w = c.iloc[-1] / c.iloc[-W - 1] - 1
    r1d = c.iloc[-1] / c.iloc[-2] - 1
    z = np.log1p(r1w) / (sigma * math.sqrt(W))
    vbase = v.iloc[base].mean()
    rvol = v.iloc[win].mean() / vbase
    rvol_max = v.iloc[win].max() / vbase
    dvol = (c * v).iloc[base].mean()
    gaps = (o / c_prev - 1).iloc[win]
    g = gaps.to_numpy()
    with np.errstate(invalid="ignore"):
        absg = np.where(np.isnan(g), -1, np.abs(g))
    gi = absg.argmax(axis=0)
    gap = pd.Series(g[gi, np.arange(g.shape[1])], index=c.columns)
    tr = pd.concat({"hl": h - l, "hc": (h - c_prev).abs(), "lc": (l - c_prev).abs()}).groupby(level=1).max()
    tr = tr.reindex(c.index) / c_prev
    atr = tr.iloc[win].mean() / tr.iloc[base].mean()
    hist = c.iloc[:n - W].notna().sum()
    hi_prior = h.iloc[max(0, n - 252):n - W].max()
    lo_prior = l.iloc[max(0, n - 252):n - W].min()
    new_hi = (h.iloc[win].max() > hi_prior) & (hist >= 120)
    new_lo = (l.iloc[win].min() < lo_prior) & (hist >= 120)
    hi52 = h.iloc[-252:].max()
    lo52 = l.iloc[-252:].min()
    sma200 = c.rolling(200, min_periods=200).mean()
    above_now = c.iloc[-1] > sma200.iloc[-1]
    above_then = c.iloc[-W - 1] > sma200.iloc[-W - 1]
    has_sma = sma200.iloc[-1].notna() & sma200.iloc[-W - 1].notna()
    df = pd.DataFrame({
        "p": c.iloc[-1], "r1d": r1d, "r1w": r1w, "z": z, "rv": rvol, "rvMax": rvol_max,
        "gap": gap, "atr": atr, "dv": dvol, "nbase": nbase,
        "fromHi": c.iloc[-1] / hi52 - 1, "fromLo": c.iloc[-1] / lo52 - 1,
        "newHi": new_hi, "newLo": new_lo,
        "smaUp": has_sma & above_now & ~above_then, "smaDn": has_sma & ~above_now & above_then,
    })
    df = df[(df["nbase"] >= 30) & df["p"].notna() & df["r1w"].notna() & (vbase > 0)]
    t_z = (df["z"].abs() / cfg["zThreshold"]).fillna(0)
    t_rv = (np.log(df["rv"].clip(lower=1)) / math.log(cfg["rvolThreshold"])).fillna(0)
    t_gap = (df["gap"].abs() / cfg["gapThreshold"]).fillna(0)
    t_atr = (np.log(df["atr"].clip(lower=1)) / math.log(cfg["atrThreshold"])).fillna(0)
    df["u"] = np.sqrt(t_z ** 2 + t_rv ** 2 + t_gap ** 2 + t_atr ** 2)
    df["fVol"] = (t_rv >= 1) | (df["rvMax"] >= cfg["rvolDayThreshold"])
    df["fMove"] = (t_z >= 1) & (df["r1w"].abs() * 100 >= cfg["minMovePct"])
    df["fGap"] = t_gap >= 1
    df["fRange"] = t_atr >= 1
    df["unusual"] = df[["fVol", "fMove", "fGap", "fRange"]].any(axis=1)
    df["liquid"] = (df["p"] >= cfg["liquidMinPrice"]) & (df["dv"] >= cfg["liquidMinDollarVolume"])
    return df


def breadth_history(h, l, c, v, cfg, sessions=270):
    """Daily breadth for liquid US stocks (price >= $3, 50-day avg dollar volume >= $5M that day)."""
    dvol = (c * v).rolling(50, min_periods=40).mean()
    liquid = (c >= cfg["liquidMinPrice"]) & (dvol >= cfg["liquidMinDollarVolume"])
    sma50 = c.rolling(50, min_periods=50).mean()
    sma200 = c.rolling(200, min_periods=200).mean()
    hi252 = h.rolling(252, min_periods=252).max()
    lo252 = l.rolling(252, min_periods=252).min()
    up = c > c.shift()
    dn = c < c.shift()
    rows = []
    for t in c.index[-sessions:]:
        lq = liquid.loc[t]
        n = int(lq.sum())
        if n < 500:
            continue
        v200 = lq & sma200.loc[t].notna()
        v252 = lq & hi252.loc[t].notna()
        rows.append({
            "date": common.iso(t), "n": n,
            "pct50": common.rnd(((c.loc[t] > sma50.loc[t]) & lq).sum() / max(1, (lq & sma50.loc[t].notna()).sum()) * 100, 2),
            "pct200": common.rnd(((c.loc[t] > sma200.loc[t]) & v200).sum() / max(1, v200.sum()) * 100, 2) if v200.sum() > 300 else None,
            "newHighs": int(((h.loc[t] >= hi252.loc[t]) & v252).sum()),
            "newLows": int(((l.loc[t] <= lo252.loc[t]) & v252).sum()),
            "advancers": int((up.loc[t] & lq).sum()), "decliners": int((dn.loc[t] & lq).sum()),
        })
    return rows


FLAG_COLS = [("fVol", "volume"), ("fMove", "move"), ("fGap", "gap"), ("fRange", "range"),
             ("newHi", "high52"), ("newLo", "low52"), ("smaUp", "sma200up"), ("smaDn", "sma200down")]


def _row(sym, meta, m):
    flags = [name for col, name in FLAG_COLS if bool(m[col])]
    rnd = common.rnd
    return {
        "s": sym, "n": meta["n"], "sec": meta["sec"], "ind": meta["ind"],
        "mc": round(meta["mc"] / 1e6, 1) if meta["mc"] else None,  # $ millions
        "p": rnd(m["p"], 2), "r1d": rnd(m["r1d"] * 100, 2), "r1w": rnd(m["r1w"] * 100, 2),
        "z": rnd(m["z"], 2), "rv": rnd(m["rv"], 2), "rvMax": rnd(m["rvMax"], 2),
        "gap": rnd(m["gap"] * 100, 2), "atr": rnd(m["atr"], 2), "dv": rnd(m["dv"] / 1e6, 2),
        "fromHi": rnd(m["fromHi"] * 100, 1), "fromLo": rnd(m["fromLo"] * 100, 1),
        "u": rnd(m["u"], 2), "unusual": bool(m["unusual"]), "liquid": bool(m["liquid"]), "f": flags,
    }


def sector_summary(rows):
    by = {}
    for r in rows:
        if not r["mc"] or r["r1w"] is None:
            continue
        s = by.setdefault(r["sec"], {"sector": r["sec"], "count": 0, "unusual": 0, "mc": 0.0, "w1w": 0.0, "w1d": 0.0})
        s["count"] += 1
        s["unusual"] += int(r["unusual"] and r["liquid"])
        s["mc"] += r["mc"]
        s["w1w"] += r["mc"] * r["r1w"]
        s["w1d"] += r["mc"] * (r["r1d"] or 0)
    out = []
    for s in by.values():
        out.append({"sector": s["sector"], "count": s["count"], "unusualLiquid": s["unusual"],
                    "marketCapBn": round(s["mc"] / 1000, 1),
                    "r1w": round(s["w1w"] / s["mc"], 2) if s["mc"] else None,
                    "r1d": round(s["w1d"] / s["mc"], 2) if s["mc"] else None})
    return sorted(out, key=lambda x: -x["marketCapBn"])


def run(force=False, limit=0):
    cfg = common.read_json(common.ROOT / "config.json")["screener"]
    t0 = time.time()
    rows = sources.nasdaq_universe()
    uni = universe(rows)
    if limit:
        uni = sorted(uni, key=lambda u: -u["mc"])[:limit]
    log(f"universe: {len(uni)} stocks (from {len(rows)} listings)")
    meta = {u["s"]: u for u in uni}
    bars = sources.yahoo_download(list(meta), period="2y", chunk=400,
                                  fields=("Open", "High", "Low", "Close", "Volume"), log=log)
    c = bars["Close"]
    if c.empty:
        raise SystemExit("No price data downloaded; aborting without writing.")
    # Last complete session = last date where most stocks have a close.
    counts = c.notna().sum(axis=1)
    c = c.loc[counts >= counts.max() * 0.5]
    c = sources.drop_partial_session(c)
    dates = c.index
    o, h, l, v = (bars[k].reindex(index=dates, columns=c.columns) for k in ("Open", "High", "Low", "Volume"))
    asof = common.iso(dates[-1])
    prev = common.read_json(OUT / "latest.json")
    if prev and prev.get("asOf") == asof and not force:
        log(f"Already published screen for {asof}; nothing new (use --force).")
        return None
    m = compute(o, h, l, c, v, cfg)
    try:
        b = breadth_history(h, l, c, v, cfg)
        common.write_json(common.DATA / "history" / "breadth.json",
                          {"generatedAt": common.utc_now_iso(), "universe": "liquid US stocks (price >= $3, 50-day avg $ volume >= $5M)",
                           "rows": b}, compact=True)
        log(f"breadth: {len(b)} days, latest {b[-1] if b else None}")
    except Exception as e:  # noqa: BLE001
        log(f"breadth failed: {type(e).__name__}: {e}")
    stocks = [_row(sym, meta[sym], r) for sym, r in m.iterrows() if sym in meta]
    stocks.sort(key=lambda r: -(r["u"] or 0))
    W = cfg["windowDays"]
    unusual_liquid = [r for r in stocks if r["unusual"] and r["liquid"]]
    out = {
        "asOf": asof,
        "generatedAt": common.utc_now_iso(),
        "window": {"start": common.iso(dates[-W]), "end": asof, "sessions": W,
                   "baselineSessions": cfg["baselineDays"]},
        "universe": len(uni),
        "screened": len(stocks),
        "coverage": round(len(stocks) / len(uni), 3) if uni else 0,
        "unusualCount": sum(r["unusual"] for r in stocks),
        "unusualLiquidCount": len(unusual_liquid),
        "thresholds": cfg,
        "sectors": sector_summary(stocks),
        "fields": {
            "s": "symbol", "n": "name", "sec": "sector", "ind": "industry", "mc": "market cap ($M)",
            "p": "last close", "r1d": "1-day %", "r1w": "5-day %", "z": "5-day move in std devs",
            "rv": "5-day avg volume / 50-day avg", "rvMax": "biggest day volume / 50-day avg",
            "gap": "largest open gap this week %", "atr": "5-day ATR / 50-day ATR",
            "dv": "50-day avg dollar volume ($M)", "fromHi": "% from 52-week high",
            "fromLo": "% above 52-week low", "u": "unusual score (1.0 = one threshold)",
            "f": "flags: volume, move, gap, range, high52, low52, sma200up, sma200down",
        },
        "stocks": stocks,
    }
    common.write_json(OUT / "latest.json", out, compact=True)
    archive = {k: out[k] for k in ("asOf", "generatedAt", "window", "universe", "screened",
                                   "unusualCount", "unusualLiquidCount")}
    archive["top"] = [r for r in stocks if r["unusual"]][: cfg["archiveTop"]]
    common.write_json(OUT / "archive" / f"{asof}.json", archive, compact=True)
    idx = sorted(p.stem for p in (OUT / "archive").glob("*.json") if p.stem != "index")
    common.write_json(OUT / "archive" / "index.json", {"dates": idx[::-1]})
    log(f"{asof}: screened {len(stocks)}/{len(uni)} in {time.time() - t0:.0f}s; "
        f"{out['unusualCount']} unusual ({len(unusual_liquid)} liquid)")
    for r in unusual_liquid[:15]:
        log(f"  {r['s']:<6} u={r['u']:<5} 1w={r['r1w']:+.1f}% z={r['z']} rvol={r['rv']} gap={r['gap']}% {','.join(r['f'])}")
    return out
