"""Data for the Bounce or Bust page (bounce/): today's decline next to the 2000 and 2008 bear
markets, plus a study of every S&P 500 decline of 10% or more since 1928.

  python -m pipeline bounce        writes data/bounce/market.json

Prices are unadjusted closes (index-style levels), so drawdowns match the published figures.
"""
from __future__ import annotations

import datetime as dt
import warnings

import numpy as np
import pandas as pd

from . import common

warnings.filterwarnings("ignore", category=FutureWarning)

OUT = common.DATA / "bounce" / "market.json"

RALLY = 0.10        # a "rally" = a close at least 10% above the lowest close since the -10% day
DEEP = -0.15        # rally that starts above this drawdown = "rally first" (2000); below = "fall first" (2008)
BEAR = -0.20        # bear market threshold
LOWER = -0.05       # a failed rally must lead to a low at least 5% under the rally's starting low

ERAS = {
    # id: (label, search window for the peak, search end for the bottom)
    "dotcom": ("Dot-com 2000", ("1999-01-01", "2000-12-31"), "2003-03-31"),
    "gfc": ("2008 crisis", ("2007-01-01", "2008-06-30"), "2009-12-31"),
}

TILES = [
    ("SPY", "S&P 500 ETF", "market"),
    ("QQQ", "Nasdaq-100 ETF", "market"),
    ("NVDA", "Nvidia", "ai"),
    ("ORCL", "Oracle", "ai"),
    ("CRWV", "CoreWeave", "ai"),
    ("OWL", "Blue Owl, private credit", "credit"),
    ("MET", "MetLife, life insurer", "credit"),
    ("HYG", "High-yield bond ETF", "credit"),
    ("BZ=F", "Brent crude", "macro"),
    ("^VIX", "VIX fear gauge", "macro"),
]


def log(msg: str) -> None:
    print(f"[bounce] {msg}", flush=True)


def closes(symbol: str, start: str) -> pd.Series:
    import yfinance as yf

    df = yf.download(symbol, start=start, interval="1d", auto_adjust=False, progress=False,
                     actions=False, multi_level_index=False)
    if df is None or df.empty:
        raise RuntimeError(f"no data for {symbol}")
    s = df["Close"].dropna()
    idx = pd.to_datetime(s.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    s.index = idx.normalize()
    s = s[~s.index.duplicated(keep="last")].sort_index()
    last = s.index[-1].date()
    if not common.session_is_final(last):
        s = s.iloc[:-1]
    return s.astype(float)


def r4(x):
    return common.rnd(x, 4)


def r2(x):
    return common.rnd(x, 2)


# ---- shape of a decline ------------------------------------------------------------------

def path_from_peak(s: pd.Series, peak: pd.Timestamp, end: pd.Timestamp | None = None) -> list:
    """[[session, pct from peak, close, date], ...] from the peak to `end` (inclusive)."""
    seg = s.loc[peak:end] if end is not None else s.loc[peak:]
    p = float(seg.iloc[0])
    return [[i, r4(v / p - 1), r2(v), d.date().isoformat()] for i, (d, v) in enumerate(seg.items())]


def zigzag_rallies(seg: pd.Series, threshold: float = RALLY) -> list:
    """Rallies of at least `threshold` from a low, inside one decline (closing prices)."""
    v = seg.values
    d = seg.index
    out = []
    lo_i = 0
    hi_i = None
    mode = "down"
    for i in range(1, len(v)):
        if mode == "down":
            if v[i] < v[lo_i]:
                lo_i = i
            elif v[i] >= v[lo_i] * (1 + threshold):
                mode, hi_i = "up", i
        else:
            if v[i] > v[hi_i]:
                hi_i = i
            elif v[i] <= v[hi_i] * (1 - threshold):
                out.append((lo_i, hi_i))
                mode, lo_i = "down", i
    if mode == "up":
        out.append((lo_i, hi_i))
    p = v[0]
    return [{
        "start": d[a].date().isoformat(), "end": d[b].date().isoformat(),
        "s0": int(a), "s1": int(b), "gain": r4(v[b] / v[a] - 1),
        "ddStart": r4(v[a] / p - 1), "ddEnd": r4(v[b] / p - 1),
    } for a, b in out]


def era_block(s: pd.Series, label: str, peak_win, bottom_end) -> dict:
    w = s.loc[peak_win[0]:peak_win[1]]
    peak = w.idxmax()
    after = s.loc[peak:bottom_end]
    bottom = after.idxmin()
    seg = s.loc[peak:bottom]
    return {
        "label": label,
        "peakDate": peak.date().isoformat(), "peak": r2(s[peak]),
        "bottomDate": bottom.date().isoformat(), "bottom": r2(s[bottom]),
        "maxDd": r4(s[bottom] / s[peak] - 1), "sessions": len(seg) - 1,
        "points": path_from_peak(s, peak, bottom),
        "rallies": zigzag_rallies(seg),
    }


def current_block(s: pd.Series, label: str = "AI 2026") -> dict:
    """The decline in progress: from the highest close of the last two years to today."""
    recent = s.iloc[-504:]
    peak = recent.idxmax()
    seg = s.loc[peak:]
    low = seg.idxmin()
    after_low = s.loc[low:]
    hi_after = after_low.idxmax()
    return {
        "label": label,
        "peakDate": peak.date().isoformat(), "peak": r2(s[peak]),
        "lastDate": s.index[-1].date().isoformat(), "last": r2(s.iloc[-1]),
        "dd": r4(s.iloc[-1] / s[peak] - 1), "sessions": len(seg) - 1,
        "lowDate": low.date().isoformat(), "low": r2(s[low]), "lowDd": r4(s[low] / s[peak] - 1),
        "bounceHighDate": hi_after.date().isoformat(), "bounceHigh": r2(s[hi_after]),
        "bounce": r4(s[hi_after] / s[low] - 1),
        "points": path_from_peak(s, peak),
        "rallies": zigzag_rallies(seg),
    }


# ---- every S&P 500 decline of 10%+ since 1928 ------------------------------------------------

def find_events(s: pd.Series) -> list:
    """A decline starts the first day the close is 10% under its 52-week closing high. It ends
    (re-arms) at the next 52-week closing high. The peak is that 52-week high."""
    c = s.values
    d = s.index
    n = len(c)
    hi = pd.Series(c).rolling(252, min_periods=1).max().values
    events = []
    armed = True
    i = 0
    while i < n:
        if not armed:
            if c[i] >= hi[i] - 1e-9:
                armed = True
            i += 1
            continue
        if c[i] <= 0.90 * hi[i]:
            w0 = max(0, i - 251)
            p_i = w0 + int(np.argmax(c[w0:i + 1]))
            j = i + 1
            while j < n and c[j] < hi[j] - 1e-9:
                j += 1
            events.append({"p": p_i, "te": i, "end": j, "ongoing": j >= n})
            armed = False
        i += 1
    return events


def first_rally(c: np.ndarray, te: int, end: int, P: float, upto: int | None = None) -> dict | None:
    """First close >= 10% above the running low (from the -10% day on), and how that rally ended."""
    stop = end if upto is None else min(end, upto + 1)
    lo, lo_i = c[te], te
    for k in range(te, stop):
        if c[k] < lo:
            lo, lo_i = c[k], k
        if c[k] >= lo * (1 + RALLY):
            m, pk = k, k
            while m < end and c[m] >= lo:
                if c[m] > c[pk]:
                    pk = m
                m += 1
            failed = m < end
            later = float(c[m:end].min()) if failed else None
            return {"low_i": lo_i, "cross_i": k, "peak_i": pk, "lowDd": lo / P - 1,
                    "gain": c[pk] / lo - 1, "peakDd": c[pk] / P - 1, "failed": failed,
                    "after": (later / lo - 1) if failed else None}
    return None


def classify(maxdd: float, rally: dict | None) -> str:
    if maxdd > BEAR:
        return "correction"
    if rally and rally["failed"] and rally["after"] is not None and rally["after"] <= LOWER:
        return "rally_first" if rally["lowDd"] > DEEP else "fall_first"
    return "straight_down"


def event_rows(s: pd.Series) -> list:
    c = s.values
    d = s.index
    rows = []
    for ev in find_events(s):
        p, te, end = ev["p"], ev["te"], ev["end"]
        P = c[p]
        seg = c[te:end]
        tr = te + int(np.argmin(seg))
        rally = None if ev["ongoing"] else first_rally(c, te, end, P)
        rec = np.where(c[te:] >= P)[0]
        row = {
            "peak": d[p].date().isoformat(), "peakLevel": r2(P),
            "te": d[te].date().isoformat(), "teDd": r4(c[te] / P - 1), "sPeakTe": te - p,
            "trough": d[tr].date().isoformat(), "maxDd": r4(c[tr] / P - 1), "sTeTrough": tr - te,
            "sPeakTrough": tr - p,
            "recovered": d[te + rec[0]].date().isoformat() if len(rec) else None,
            "ongoing": ev["ongoing"],
            "_p": p, "_te": te, "_end": end, "_tr": tr,
        }
        if rally:
            row["rally"] = {
                "lowDate": d[rally["low_i"]].date().isoformat(), "lowDd": r4(rally["lowDd"]),
                "peakDate": d[rally["peak_i"]].date().isoformat(), "gain": r4(rally["gain"]),
                "peakDd": r4(rally["peakDd"]), "failed": rally["failed"], "after": r4(rally["after"]),
                "sTeLow": rally["low_i"] - te, "sLowPeak": rally["peak_i"] - rally["low_i"],
                "sTePeak": rally["peak_i"] - te,
            }
        row["cls"] = "ongoing" if ev["ongoing"] else classify(c[tr] / P - 1, rally)
        rows.append(row)
    return rows


def state_at(c: np.ndarray, row: dict, k: int) -> dict:
    """Where a decline stood k sessions after its -10% day: deepest drawdown so far, today's
    drawdown, and whether a 10% rally or a full recovery had already happened."""
    p, te, end = row["_p"], row["_te"], row["_end"]
    P = c[p]
    t = min(te + k, len(c) - 1)
    seg = c[p:t + 1]
    rally = first_rally(c, te, end, P, upto=t)
    return {"maxDd": float(seg.min() / P - 1), "dd": float(c[t] / P - 1),
            "rallied": rally is not None and rally["cross_i"] <= t,
            "recovered": bool((c[te:t + 1] >= P).any())}


def tally(rows: list) -> dict:
    keys = ["rally_first", "fall_first", "straight_down", "correction"]
    n = len(rows)
    out = {"n": n}
    for k in keys:
        hit = [r for r in rows if r["cls"] == k]
        out[k] = {"count": len(hit), "share": r4(len(hit) / n) if n else None,
                  "years": [r["peak"][:4] for r in hit]}
    bears = [r for r in rows if r["cls"] != "correction"]
    rallies = [r["rally"] for r in rows if r["cls"] in ("rally_first", "fall_first")]
    out["bear"] = {"count": len(bears), "share": r4(len(bears) / n) if n else None}
    out["rallyBeforeLowGivenBear"] = r4(len(rallies) / len(bears)) if bears else None
    if rallies:
        out["rallyMedian"] = {
            "gain": r4(float(np.median([x["gain"] for x in rallies]))),
            "peakDd": r4(float(np.median([x["peakDd"] for x in rallies]))),
            "sTePeak": int(np.median([x["sTePeak"] for x in rallies])),
            "sLowPeak": int(np.median([x["sLowPeak"] for x in rallies])),
            "after": r4(float(np.median([x["after"] for x in rallies]))),
        }
    return out


def odds_block(s: pd.Series) -> dict:
    c = s.values
    rows = event_rows(s)
    done = [r for r in rows if not r["ongoing"]]
    cur = rows[-1] if rows and rows[-1]["ongoing"] else None
    matched_rows = []
    state = None
    if cur is not None:
        k = len(c) - 1 - cur["_te"]
        st = state_at(c, cur, k)
        state = {"k": k, **{kk: r4(v) if isinstance(v, float) else v for kk, v in st.items()}}
        for r in done:
            h = state_at(c, r, k)
            # Same situation as today: k sessions after the -10% day it had not broken -15%,
            # had not rallied 10% off the low, and was still at least 5% under the peak.
            if (not h["rallied"]) and (not h["recovered"]) and h["maxDd"] > DEEP and h["dd"] <= -0.05:
                r["matched"] = True
                matched_rows.append(r)
    levels = None
    if cur is not None:
        P = float(c[cur["_p"]])
        lo = float(c[cur["_p"]:].min())
        levels = {
            "peak": r2(P), "low": r2(lo),
            "rally10": r2(lo * (1 + RALLY)), "deep15": r2(P * (1 + DEEP)), "bear20": r2(P * (1 + BEAR)),
        }
    clean = [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]
    return {
        "source": "S&P 500 index (^GSPC), daily closes since 1928",
        "rules": {"rally": RALLY, "deep": DEEP, "bear": BEAR, "lower": LOWER},
        "events": clean,
        "all": tally(done),
        "since1950": tally([r for r in done if r["peak"] >= "1950"]),
        "matched": tally(matched_rows),
        "state": state,
        "levels": levels,
    }


def analogs_block(s: pd.Series, top: int = 5, ahead: int = 250) -> dict:
    """The past declines whose first N sessions from the peak look most like today's."""
    c = s.values
    d = s.index
    rows = event_rows(s)
    cur = rows[-1] if rows and rows[-1]["ongoing"] else None
    if cur is None:
        return {"n": 0, "items": []}
    p0 = cur["_p"]
    now = c[p0:] / c[p0] - 1
    N = len(now)
    out = []
    for r in rows[:-1]:
        p = r["_p"]
        if p + N + 5 >= len(c):
            continue
        past = c[p:p + N] / c[p] - 1
        rmse = float(np.sqrt(np.mean((past - now) ** 2)))
        out.append((rmse, r))
    out.sort(key=lambda x: x[0])
    items = []
    for rmse, r in out[:top]:
        p = r["_p"]
        stop = min(len(c), p + N + ahead)
        path = [[i, r4(c[p + i] / c[p] - 1)] for i in range(stop - p)]
        base = c[p + N - 1]
        fwd = {}
        for h in (21, 63, 126, 250):
            if p + N - 1 + h < len(c):
                fwd[str(h)] = r4(c[p + N - 1 + h] / base - 1)
        nxt = c[p + N - 1: stop]
        items.append({
            "peak": r["peak"], "rmse": r4(rmse), "cls": r["cls"], "maxDd": r["maxDd"],
            "trough": r["trough"], "path": path, "fwd": fwd,
            "worstAhead": r4(float(nxt.min() / c[p] - 1)), "bestAhead": r4(float(nxt.max() / c[p] - 1)),
        })
    return {"n": N, "ahead": ahead, "items": items}


def tiles_block(peak_date: str) -> list:
    import yfinance as yf

    syms = [t[0] for t in TILES]
    df = yf.download(syms, period="1y", interval="1d", auto_adjust=False, progress=False,
                     actions=False, group_by="column", multi_level_index=True)
    close = df["Close"]
    idx = pd.to_datetime(close.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    close.index = idx.normalize()
    out = []
    for sym, label, group in TILES:
        if sym not in close.columns:
            continue
        s = close[sym].dropna()
        if s.empty:
            continue
        if not common.session_is_final(s.index[-1].date()):
            s = s.iloc[:-1]
        since = s.loc[peak_date:]
        base = float(since.iloc[0]) if len(since) else None
        out.append({
            "sym": sym, "label": label, "group": group,
            "date": s.index[-1].date().isoformat(), "last": r2(s.iloc[-1]),
            "day": r4(s.iloc[-1] / s.iloc[-2] - 1) if len(s) > 1 else None,
            "sincePeak": r4(s.iloc[-1] / base - 1) if base else None,
            "hi": r2(since.max()) if len(since) else None,
            "hiDate": since.idxmax().date().isoformat() if len(since) else None,
            "spark": [r2(v) for v in since.values[-80:]],
        })
    return out


def run() -> dict:
    log("downloading SPY, QQQ and the S&P 500 since 1928")
    spy = closes("SPY", "1993-01-01")
    qqq = closes("QQQ", "1999-03-01")
    spx = closes("^GSPC", "1927-12-01")

    overlay = {}
    for sym, s in (("SPY", spy), ("QQQ", qqq)):
        eras = {"now": current_block(s)}
        for eid, (label, win, bottom_end) in ERAS.items():
            eras[eid] = era_block(s, label, win, bottom_end)
        overlay[sym] = eras

    log("studying every 10% decline since 1928")
    odds = odds_block(spx)
    analogs = analogs_block(spx)
    try:
        tiles = tiles_block(overlay["SPY"]["now"]["peakDate"])
    except Exception as e:  # noqa: BLE001
        log(f"tiles failed: {type(e).__name__}: {e}")
        tiles = []

    spx_now = current_block(spx, "S&P 500")
    spx_now.pop("points", None)
    # where the S&P stood in 2000 and 2007 after as many sessions as today's decline has run
    spx_now["then"] = {}
    for eid, (label, win, bottom_end) in ERAS.items():
        pts = era_block(spx, label, win, bottom_end)["points"]
        k = spx_now["sessions"]
        spx_now["then"][eid] = pts[k][1] if k < len(pts) else None

    out = {
        "generatedAt": common.utc_now_iso(),
        "asOf": spy.index[-1].date().isoformat(),
        "overlay": overlay,
        "spx": spx_now,
        "odds": odds,
        "analogs": analogs,
        "tiles": tiles,
    }
    common.write_json(OUT, out, compact=True)
    a = odds["all"]
    log(f"{out['asOf']}: SPY {overlay['SPY']['now']['dd']:+.1%} from {overlay['SPY']['now']['peakDate']}; "
        f"{a['n']} past declines: rally-first {a['rally_first']['count']}, fall-first {a['fall_first']['count']}, "
        f"straight-down {a['straight_down']['count']}, correction {a['correction']['count']}; "
        f"matched {odds['matched']['n']}")
    return out
