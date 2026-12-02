"""Track the positions in data/positions.json: P&L since entry (hourly), price, volume,
short interest, Stocktwits sentiment, Nasdaq news and Michael Burry's latest Substack posts.

Writes data/shorts/latest.json. P&L sign convention: positive = above water (profitable).
For a short that means the price is below the entry price.
"""
from __future__ import annotations

import html
import re
import time
from email.utils import parsedate_to_datetime

import numpy as np
import pandas as pd

from . import common, sources

POS_FILE = common.DATA / "positions.json"
OUT = common.DATA / "shorts" / "latest.json"
BURRY_FEED = "https://michaeljburry.substack.com/feed"


def log(msg):
    print(f"[shorts] {msg}", flush=True)


def _strip(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def nasdaq_news(sym, limit=8):
    j = common.http_get(f"https://api.nasdaq.com/api/news/topic/articlebysymbol?q={sym.lower()}|stocks&offset=0&limit={limit}",
                        timeout=20).json()
    out = []
    for r in (j.get("data") or {}).get("rows") or []:
        url = r.get("url") or ""
        out.append({"title": _strip(r.get("title")), "date": r.get("created"), "publisher": r.get("publisher"),
                    "url": url if url.startswith("http") else "https://www.nasdaq.com" + url})
    return out


def stocktwits(sym, pages=2):
    msgs, max_id = [], None
    for _ in range(pages):
        url = f"https://api.stocktwits.com/api/2/streams/symbol/{sym}.json" + (f"?max={max_id}" if max_id else "")
        batch = common.http_get(url, timeout=20, retries=1).json().get("messages", [])
        if not batch:
            break
        msgs += batch
        max_id = min(m["id"] for m in batch) - 1
        time.sleep(0.5)
    tags = [((m.get("entities") or {}).get("sentiment") or {}).get("basic") for m in msgs]
    bull, bear = tags.count("Bullish"), tags.count("Bearish")
    return {"messages": len(msgs), "bullish": bull, "bearish": bear,
            "bullShare": common.rnd(bull / (bull + bear) * 100, 0) if bull + bear else None}


def burry_posts(positions, limit=12):
    feed = common.http_get(BURRY_FEED, timeout=30).text
    posts = []
    for it in re.findall(r"<item>(.*?)</item>", feed, re.S)[:limit]:
        def tag(t):
            m = re.search(rf"<{t}>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{t}>", it, re.S)
            return m.group(1) if m else ""
        title, desc = _strip(tag("title")), _strip(tag("description"))
        body = _strip(tag("content:encoded"))
        text = " ".join([title, desc, body])
        mentions = [p["symbol"] for p in positions
                    if re.search(rf"\b{re.escape(p['symbol'])}\b", text)
                    or (p.get("name") and re.search(rf"\b{re.escape(p['name'])}\b", text, re.I))]
        try:
            date = parsedate_to_datetime(tag("pubDate")).date().isoformat()
        except (TypeError, ValueError):
            date = None
        posts.append({"title": title, "date": date, "url": _strip(tag("link")),
                      "snippet": (desc or body)[:300], "mentions": mentions,
                      "paywalled": len(body) < 1500})
    return posts


def run():
    cfg = common.read_json(POS_FILE)
    positions = cfg["positions"]
    syms = [p["symbol"] for p in positions]
    start = min(pd.Timestamp(p["entryDate"]) for p in positions)
    daily = sources.yahoo_download(syms, period="6mo", fields=("Close", "Volume"))
    c, v = daily["Close"], daily["Volume"]
    import yfinance as yf

    info = {}
    for s in syms:
        try:
            info[s] = yf.Ticker(s).info or {}
        except Exception as e:  # noqa: BLE001
            log(f"{s} info failed: {e}")
    h = yf.download(syms, period="1mo", interval="60m", auto_adjust=True, progress=False, group_by="column", multi_level_index=True)
    hc = h["Close"].copy()
    if hc.index.tz is not None:
        hc.index = hc.index.tz_convert(common.ET).tz_localize(None)

    rows, series = [], {}
    weights = {}
    for p in positions:
        s = p["symbol"]
        if s not in c.columns or c[s].dropna().empty:
            continue
        cs = c[s].dropna()
        ed = pd.Timestamp(p["entryDate"])
        entry = p.get("entryPrice") or float(cs.loc[:ed].iloc[-1])
        last, prev = float(cs.iloc[-1]), float(cs.iloc[-2])
        sign = -1 if p.get("side", "short") == "short" else 1
        pnl = sign * (last / entry - 1) * 100
        vol = v[s].dropna()
        avg50 = float(vol.iloc[-51:-1].mean()) if len(vol) > 51 else None
        hs = hc[s].dropna() if s in hc.columns else pd.Series(dtype=float)
        hs = hs[hs.index >= ed + pd.Timedelta(hours=9)]
        pts = [(common.iso(ed) + "T16:00", 0.0)] + [(t.strftime("%Y-%m-%dT%H:%M"), round(sign * (x / entry - 1) * 100, 3))
                                                   for t, x in hs.items() if t.date() > ed.date()]
        series[s] = pts
        weights[s] = (p.get("shares") or 0) * entry
        i = info.get(s, {})
        row = {
            "symbol": s, "name": i.get("longName") or p.get("name"), "side": p.get("side", "short"),
            "entryDate": p["entryDate"], "entryPrice": common.rnd(entry, 2), "entryIsClose": not p.get("entryPrice"),
            "price": common.rnd(last, 2), "dayPct": common.rnd((last / prev - 1) * 100, 2),
            "pnlPct": common.rnd(pnl, 2), "aboveWater": pnl > 0,
            "volume": common.rnd(float(vol.iloc[-1]), 0) if len(vol) else None,
            "relVolume": common.rnd(float(vol.iloc[-1]) / avg50, 2) if avg50 else None,
            "shortPctFloat": common.rnd((i.get("shortPercentOfFloat") or 0) * 100, 2) if i.get("shortPercentOfFloat") else None,
            "daysToCover": common.rnd(i.get("shortRatio"), 2),
            "shortInterestDate": pd.Timestamp(i["dateShortInterest"], unit="s").date().isoformat() if i.get("dateShortInterest") else None,
            "fiftyTwoWeekHigh": common.rnd(i.get("fiftyTwoWeekHigh"), 2), "fiftyTwoWeekLow": common.rnd(i.get("fiftyTwoWeekLow"), 2),
            "targetMeanPrice": common.rnd(i.get("targetMeanPrice"), 2), "trailingPE": common.rnd(i.get("trailingPE"), 1),
            "daily": [{"date": common.iso(t), "close": common.rnd(x, 2), "pnlPct": common.rnd(sign * (x / entry - 1) * 100, 2)}
                      for t, x in cs.loc[ed:].items()],
        }
        try:
            row["stocktwits"] = stocktwits(s)
        except Exception as e:  # noqa: BLE001
            log(f"{s} stocktwits failed: {e}")
        try:
            row["news"] = nasdaq_news(s)
        except Exception as e:  # noqa: BLE001
            log(f"{s} news failed: {e}")
            row["news"] = []
        rows.append(row)

    # Portfolio line: weighted by position value if shares are given, else equal weight.
    tot = sum(weights.values())
    w = {s: (weights[s] / tot if tot else 1 / len(series)) for s in series}
    times = sorted({t for pts in series.values() for t, _ in pts})
    lookup = {s: dict(pts) for s, pts in series.items()}
    port, lastv = [], {s: 0.0 for s in series}
    for t in times:
        for s in series:
            if t in lookup[s]:
                lastv[s] = lookup[s][t]
        port.append((t, round(sum(w[s] * lastv[s] for s in series), 3)))
    port_pnl = sum(w[r["symbol"]] * r["pnlPct"] for r in rows) if rows else None

    try:
        posts = burry_posts(positions)
    except Exception as e:  # noqa: BLE001
        log(f"burry feed failed: {e}")
        posts = []
    out = {
        "generatedAt": common.utc_now_iso(),
        "asOf": common.iso(c.index[-1]),
        "weighting": "position value" if tot else "equal weight",
        "portfolio": {"pnlPct": common.rnd(port_pnl, 2), "aboveWater": bool(port_pnl and port_pnl > 0),
                      "series": [{"t": t, "pnl": v} for t, v in port]},
        "series": {s: [{"t": t, "pnl": v} for t, v in pts] for s, pts in series.items()},
        "positions": rows,
        "burry": {"feed": BURRY_FEED, "posts": posts},
    }
    common.write_json(OUT, out)
    log(f"{out['asOf']}: portfolio {out['portfolio']['pnlPct']}% ({out['weighting']})")
    for r in rows:
        log(f"  {r['symbol']:<5} entry {r['entryPrice']} -> {r['price']}  P&L {r['pnlPct']:+.2f}%  news {len(r['news'])}")
    log(f"  burry posts: {len(posts)}, mentioning positions: {[p['title'] for p in posts if p['mentions']]}")
    return out
