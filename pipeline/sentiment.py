"""Options positioning and crowd sentiment.

  data/history/putcall.json    CBOE daily put/call ratios since Oct 2019 + VIX + QQQ, and a simple
                               test of what QQQ did after high / low put-call readings
  data/history/sentiment.json  daily snapshots that have no free history, recorded from today on:
                               Stocktwits QQQ bull/bear tags, QQQ options put/call (volume, open interest)

Put/call and crowd sentiment are contrarian: extreme fear (high put/call) has tended to come near
lows, extreme greed (low put/call) near tops. Tendencies, not timing signals.
"""
from __future__ import annotations

import datetime as dt
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from . import common, sources

PC_FILE = common.DATA / "history" / "putcall.json"
SENT_FILE = common.DATA / "history" / "sentiment.json"
CBOE_START = dt.date(2019, 10, 7)
NAMES = {"TOTAL PUT/CALL RATIO": "total", "INDEX PUT/CALL RATIO": "index",
         "EXCHANGE TRADED PRODUCTS PUT/CALL RATIO": "etp", "EQUITY PUT/CALL RATIO": "equity"}


def log(msg):
    print(f"[sentiment] {msg}", flush=True)


def _cboe_day(day: dt.date):
    url = f"https://cdn.cboe.com/data/us/options/market_statistics/daily/{day.isoformat()}_daily_options"
    try:
        j = common.http_get(url, timeout=20, retries=1).json()
    except Exception:  # noqa: BLE001 - holiday, not published yet
        return day, None
    row = {}
    for x in j.get("ratios", []):
        k = NAMES.get(str(x.get("name", "")).upper())
        v = sources._num(x.get("value"))
        if k and v:  # CBOE occasionally publishes 0 for a bad day; treat as missing
            row[k] = v
    return day, row or None


def update_putcall():
    old = common.read_json(PC_FILE, {}) or {}
    have = {r["date"]: r for r in old.get("rows", [])}
    misses = set(old.get("missing", []))
    today = common.now_et().date()
    want, d = [], CBOE_START
    while d <= today:
        iso = d.isoformat()
        recent = (today - d).days <= 5
        if d.weekday() < 5 and iso not in have and (iso not in misses or recent):
            want.append(d)
        d += dt.timedelta(days=1)
    log(f"CBOE put/call: {len(have)} days cached, fetching {len(want)}")
    with ThreadPoolExecutor(8) as ex:
        for day, row in ex.map(_cboe_day, want):
            if row:
                have[day.isoformat()] = {"date": day.isoformat(), **row}
                misses.discard(day.isoformat())
            elif (today - day).days > 5:
                misses.add(day.isoformat())
    df = pd.DataFrame(sorted(have.values(), key=lambda r: r["date"])).set_index("date")
    df.index = pd.to_datetime(df.index)
    px = sources.yahoo_download(["^VIX", "QQQ"], period="8y")["Close"]
    px = sources.drop_partial_session(px)
    df["vix"] = px["^VIX"].reindex(df.index)
    df["qqq"] = px["QQQ"].reindex(df.index)
    df["equity10"] = df["equity"].rolling(10, min_periods=5).mean()
    stats = forward_stats(df, px["QQQ"].dropna())
    rows = [{"date": common.iso(t), **{k: common.rnd(v, 3 if k != "qqq" else 2) for k, v in r.items()}}
            for t, r in df.iterrows()]
    common.write_json(PC_FILE, {"generatedAt": common.utc_now_iso(), "source": "CBOE daily market statistics; VIX and QQQ from Yahoo",
                                "rows": rows, "missing": sorted(misses), "forwardStats": stats}, compact=True)
    last = df.iloc[-1]
    log(f"put/call through {common.iso(df.index[-1])}: equity {last['equity']}, 10d avg {last['equity10']:.2f}, VIX {last['vix']}")
    return df


def forward_stats(df, qqq):
    """QQQ forward returns grouped by the 10-day average equity put/call (quintiles)."""
    s = df["equity10"].dropna()
    q = qqq.reindex(qqq.index.union(s.index)).ffill()
    out = {"basis": "10-day avg CBOE equity put/call vs QQQ return over the next 20 and 60 trading days",
           "since": common.iso(s.index[0]), "buckets": []}
    fwd = {}
    for h in (20, 60):
        fwd[h] = (qqq.shift(-h) / qqq - 1).reindex(s.index)
    edges = s.quantile([0, .2, .4, .6, .8, 1]).values
    labels = ["Lowest 20% (most greed)", "Low", "Middle", "High", "Highest 20% (most fear)"]
    for i in range(5):
        lo, hi = edges[i], edges[i + 1]
        m = (s >= lo) & ((s < hi) if i < 4 else (s <= hi))
        b = {"label": labels[i], "range": [common.rnd(lo, 3), common.rnd(hi, 3)], "days": int(m.sum())}
        for h in (20, 60):
            r = fwd[h][m].dropna()
            b[f"avg{h}d"] = common.rnd(r.mean() * 100, 2) if len(r) else None
            b[f"pctPositive{h}d"] = common.rnd((r > 0).mean() * 100, 0) if len(r) else None
        out["buckets"].append(b)
    out["current"] = common.rnd(s.iloc[-1], 3)
    out["currentPercentile"] = common.rnd((s < s.iloc[-1]).mean() * 100, 0)
    out["caveat"] = ("About six years of data with heavily overlapping windows: roughly a handful of independent "
                     "episodes. Treat differences between buckets as hints, not proof.")
    return out


def stocktwits_qqq(pages=10):
    """Bull/bear tags on the most recent QQQ messages (Stocktwits public stream, ~30 per page)."""
    msgs, max_id = [], None
    for _ in range(pages):
        url = "https://api.stocktwits.com/api/2/streams/symbol/QQQ.json" + (f"?max={max_id}" if max_id else "")
        try:
            j = common.http_get(url, timeout=20, retries=1).json()
        except Exception as e:  # noqa: BLE001
            log(f"stocktwits page failed: {e}")
            break
        batch = j.get("messages", [])
        if not batch:
            break
        msgs += batch
        max_id = min(m["id"] for m in batch) - 1
        time.sleep(0.6)
    if not msgs:
        return None
    newest = max(m["created_at"] for m in msgs)
    cutoff = (pd.Timestamp(newest) - pd.Timedelta(hours=24)).isoformat().replace("+00:00", "Z")
    day = [m for m in msgs if m["created_at"] >= cutoff]
    tags = [((m.get("entities") or {}).get("sentiment") or {}).get("basic") for m in day]
    bull, bear = tags.count("Bullish"), tags.count("Bearish")
    tagged = bull + bear
    return {"messages": len(day), "tagged": tagged, "bullish": bull, "bearish": bear,
            "bullShare": common.rnd(bull / tagged * 100, 1) if tagged else None,
            "windowHours": common.rnd((pd.Timestamp(newest) - pd.Timestamp(min(m["created_at"] for m in day))).total_seconds() / 3600, 1)}


def qqq_options_pc(expirations=8):
    import yfinance as yf

    tk = yf.Ticker("QQQ")
    pv = cv = po = co = 0.0
    for e in list(tk.options)[:expirations]:
        ch = tk.option_chain(e)
        pv += np.nansum(ch.puts["volume"].to_numpy(dtype=float))
        cv += np.nansum(ch.calls["volume"].to_numpy(dtype=float))
        po += np.nansum(ch.puts["openInterest"].to_numpy(dtype=float))
        co += np.nansum(ch.calls["openInterest"].to_numpy(dtype=float))
    return {"volumePC": common.rnd(pv / cv, 3) if cv else None, "openInterestPC": common.rnd(po / co, 3) if co else None,
            "expirations": expirations}


def update_snapshot(asof: str):
    hist = common.read_json(SENT_FILE, {"rows": []})
    row = {"date": asof}
    try:
        row["stocktwits"] = stocktwits_qqq()
    except Exception as e:  # noqa: BLE001
        log(f"stocktwits failed: {e}")
    try:
        row["qqqOptions"] = qqq_options_pc()
    except Exception as e:  # noqa: BLE001
        log(f"QQQ options failed: {e}")
    rows = [r for r in hist["rows"] if r["date"] != asof] + [row]
    common.write_json(SENT_FILE, {"generatedAt": common.utc_now_iso(),
                                  "note": "Recorded daily from Dec 2026 on; these sources keep no free history.",
                                  "rows": sorted(rows, key=lambda r: r["date"])})
    log(f"snapshot {asof}: {row}")
    return row


def run(asof: str | None = None):
    df = update_putcall()
    update_snapshot(asof or common.iso(df.index[-1]))
