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

from . import common, options, sources

POS_FILE = common.DATA / "positions.json"
OUT = common.DATA / "shorts" / "latest.json"
# Real option fills and sizes stay on your machine: positions.private.json is gitignored, and the sized output
# goes to latest.private.json (also gitignored), which the page loads when it exists. The public repo and site
# only ever get the unsized view (estimated premium, figures per 1 contract).
PRIVATE_POS = common.DATA / "positions.private.json"
PRIVATE_OUT = common.DATA / "shorts" / "latest.private.json"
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


ST_FILE = common.DATA / "shorts" / "stocktwits.json"


def stocktwits_collect(syms, pages=6, keep_days=90):
    """Add newly seen tagged Stocktwits posts to a rolling store: {sym: [[id, created_at, +1/-1], ...]}.
    Paging stops once it reaches posts already stored. No message text is kept."""
    store = common.read_json(ST_FILE, {}) or {}
    msgs = store.get("messages", {})
    cutoff = (pd.Timestamp.utcnow() - pd.Timedelta(days=keep_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for s in syms:
        have = msgs.get(s, [])
        known = {m[0] for m in have}
        newest = max(known) if known else 0
        max_id, got = None, 0
        for _ in range(pages):
            url = f"https://api.stocktwits.com/api/2/streams/symbol/{s}.json" + (f"?max={max_id}" if max_id else "")
            try:
                batch = common.http_get(url, timeout=20, retries=1).json().get("messages", [])
            except Exception as e:  # noqa: BLE001
                log(f"{s} stocktwits page failed: {e}")
                break
            if not batch:
                break
            for m in batch:
                tag = ((m.get("entities") or {}).get("sentiment") or {}).get("basic")
                if tag in ("Bullish", "Bearish") and m["id"] not in known:
                    have.append([m["id"], m["created_at"], 1 if tag == "Bullish" else -1])
                    known.add(m["id"])
                    got += 1
            max_id = min(m["id"] for m in batch) - 1
            if max_id < newest:
                break
            time.sleep(0.5)
        msgs[s] = sorted([m for m in have if m[1] >= cutoff], key=lambda m: m[0])
        log(f"  {s} stocktwits: +{got} tagged posts, {len(msgs[s])} stored since {msgs[s][0][1][:10] if msgs[s] else '-'}")
    common.write_json(ST_FILE, {"updatedAt": common.utc_now_iso(), "messages": msgs}, compact=True)
    return msgs


def sentiment_series(msgs, syms, min_tagged=5):
    """Daily % bullish per ticker (ET dates) and an equal-weight blend across tickers."""
    daily = {}
    for s in syms:
        rows = msgs.get(s, [])
        if not rows:
            daily[s] = []
            continue
        df = pd.DataFrame(rows, columns=["id", "t", "tag"])
        df["date"] = pd.to_datetime(df["t"], utc=True).dt.tz_convert(common.ET).dt.date
        g = df.groupby("date")["tag"].agg(bull=lambda x: int((x > 0).sum()), bear=lambda x: int((x < 0).sum()))
        daily[s] = [{"date": d.isoformat(), "bull": int(r.bull), "bear": int(r.bear),
                     "share": common.rnd(r.bull / (r.bull + r.bear) * 100, 1) if r.bull + r.bear >= min_tagged else None}
                    for d, r in g.iterrows()]
    dates = sorted({x["date"] for v in daily.values() for x in v})
    blended = []
    for d in dates:
        vals = [x["share"] for s in syms for x in daily[s] if x["date"] == d and x["share"] is not None]
        if len(vals) >= 2:
            blended.append({"date": d, "share": common.rnd(float(np.mean(vals)), 1), "tickers": len(vals)})
    return {"daily": daily, "blended": blended, "minTagged": min_tagged,
            "method": "Share of Bullish among Bullish+Bearish tagged Stocktwits posts per ET day (days with fewer than "
                      f"{min_tagged} tagged posts are left blank). Blended = equal-weight average across tickers with data, "
                      "shown only on days with at least 2."}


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


FIFTHS = ["most bearish 20%", "20-40%", "middle 20%", "60-80%", "most benign 20%"]


def market_state():
    """Today's risk composite and where it sits among past readings (from the risk pipeline's files)."""
    latest = common.read_json(common.DATA / "latest.json") or {}
    blend = ((common.read_json(common.DATA / "history" / "altdata.json") or {}).get("blends") or {}).get("composite") or {}
    score = (latest.get("composite") or {}).get("score")
    q = blend.get("currentQuintile")
    if score is None or not blend.get("enough") or not q:
        return None
    b = blend["buckets"][q - 1]
    return {"score": score, "asOf": latest.get("asOf"), "fifth": q, "lo": b["lo"], "hi": b["hi"],
            "avg60d": b["avg60d"], "up60d": b["up60d"], "since": blend.get("since")}


def exit_plan(p, entry, ed, cs, hs, ls, qqq, info, sent_daily, posts, earn_date, market=None):
    """Rules for judging whether a short is still working.

    status: "exit signal" (any hard rule broken), "take profit" (closed at/below the take-profit target),
    "under pressure" (2+ warnings, or any warning while the short is losing money), else "holding".
    Hard rules: a close at/above the stop, or a confirmed new 52-week high (a close more than 1 ATR above the
    prior high, or two closes in a row above it). Everything else is a warning or context.
    Take-profit: a target (targetPrice / takeProfitPct / takeProfitAt / takeProfitAtr) arms a trailing take-profit;
    "target hit" while it trails, "take profit" once the stock bounces through it.
    """
    if p.get("side", "short") != "short" or len(cs) < 60:
        return None
    rnd = common.rnd
    last = float(cs.iloc[-1])
    prev_close = cs.shift()
    tr = pd.concat([hs - ls, (hs - prev_close).abs(), (ls - prev_close).abs()], axis=1).max(axis=1)
    atr_s = tr.rolling(14).mean()
    atr = float(atr_s.iloc[-1])

    def ma(n, back=0):
        m = cs.rolling(n).mean()
        return float(m.iloc[-1 - back]) if len(cs) >= n + back else None

    ma20, ma50, ma200, ma50_prev = ma(20), ma(50), ma(200), ma(50, 20)
    prior = cs.iloc[:-1].iloc[-252:]
    hi52, hi52_date = float(prior.max()), prior.idxmax()
    since = cs[cs.index >= ed] if p.get("entryTime") else cs[cs.index > ed]  # intraday entry: that day's close counts
    low_since = float(since.min()) if len(since) else entry
    user_stop = p.get("stopPrice")
    if user_stop:
        stop = float(user_stop)
    else:
        # Trailing volatility stop: each day's candidate = lowest close so far (or the entry) + 2.5 x that
        # day's average daily range; the stop is the lowest candidate, so it can only move down (tighten).
        run_low, cands = entry, []
        for t, x in since.items():
            run_low = min(run_low, float(x))
            a = atr_s.loc[t]
            if pd.notna(a):
                cands.append(run_low + 2.5 * float(a))
        stop = min(cands) if cands else entry + 2.5 * atr
    # Take-profit, opt-in per position. The target can be a fixed price (targetPrice), a % drop from the entry
    # (takeProfitPct), a moving average (takeProfitAt: "ma200" / "ma50", moves daily) or N x the normal daily
    # move below the entry (takeProfitAtr). Reaching it does not sell: it arms a TRAILING take-profit that
    # mirrors the stop: lowest close since the target was hit + trailAtr (default 2.5, like the stop) x that
    # day's normal daily move, only ever moving down. It fires only on a bounce bigger than that, so the gain
    # locked in keeps growing while the stock keeps falling. At 2.5 it usually sits on the stop itself.
    target_s, target_src = None, None
    tp_ma = {"ma200": 200, "ma50": 50}.get(p.get("takeProfitAt") or "")
    if p.get("targetPrice"):
        target_s, target_src = pd.Series(float(p["targetPrice"]), index=cs.index), "your targetPrice"
    elif p.get("takeProfitPct"):
        k = float(p["takeProfitPct"])
        target_s, target_src = pd.Series(entry * (1 - k / 100), index=cs.index), f"{k:g}% below your entry"
    elif tp_ma:
        target_s, target_src = cs.rolling(tp_ma).mean(), f"the {tp_ma}-day moving average (it moves a little every day)"
    elif p.get("takeProfitAtr"):
        k = float(p["takeProfitAtr"])
        a_entry = atr_s.loc[:ed].dropna()
        a0 = float(a_entry.iloc[-1]) if len(a_entry) else atr
        target_s = pd.Series(entry - k * a0, index=cs.index)
        target_src = f"{k:g}x the normal daily move at entry (${a0:.2f}) below the entry price"
    target = float(target_s.iloc[-1]) if target_s is not None and pd.notna(target_s.iloc[-1]) else None
    trail_k = float(p.get("trailAtr") or 2.5)
    # trailAfterTarget false = a fixed take-profit: "take profit" as soon as it closes at the target. On QQQ since
    # 2023 that protected gains far better in V-shaped rebounds than trailing (fast rebounds jump past a trail).
    trail_on = p.get("trailAfterTarget", True) is not False
    armed_at = trail = trail_low = None
    if target is not None and trail_on:
        hit = since[since <= target_s.reindex(since.index)]
        if len(hit):
            armed_at = hit.index[0]
            run_low, cands = float("inf"), []
            for t, x in since.loc[armed_at:].items():
                run_low = min(run_low, float(x))
                a = atr_s.loc[t]
                if pd.notna(a):
                    cands.append(run_low + trail_k * float(a))
            trail, trail_low = (min(cands) if cands else None), run_low
    checks = []

    def add(name, status, detail):
        checks.append({"name": name, "status": status, "detail": detail})

    if target is not None:
        gain_at = (1 - target / entry) * 100
        how = (f"a trailing take-profit starts {trail_k:g} normal daily moves above the lowest close and follows the stock down; "
               "it fires only on a bounce bigger than that")
        if not trail_on:
            if last <= target:
                add("Take-profit target", "profit", f"Closed at ${last:.2f}, at or below the ${target:.2f} target (+{gain_at:.1f}% from entry): "
                                                    "take the profit now, before a rebound takes it back")
            else:
                add("Take-profit target", "info", f"${last - target:.2f} above the ${target:.2f} target (+{gain_at:.1f}% from entry). "
                                                  "Fixed target: take the profit as soon as it closes there")
        elif trail is None:
            add("Take-profit target", "info", f"${last - target:.2f} above the ${target:.2f} target (+{gain_at:.1f}% from entry). Once it closes there, {how}")
        else:
            locked = (1 - trail / entry) * 100
            if last >= trail:
                add("Take-profit target", "profit", f"Target hit {common.iso(armed_at)}; now bounced to ${last:.2f}, at or above the trailing take-profit "
                                                    f"${trail:.2f} (more than {trail_k:g} normal daily moves off the ${trail_low:.2f} low): take the profit "
                                                    f"(+{(1 - last / entry) * 100:.1f}% from entry)")
            else:
                add("Take-profit target", "armed", f"Target ${target:.2f} hit {common.iso(armed_at)}. Trailing take-profit now ${trail:.2f} "
                                                   f"(lowest close ${trail_low:.2f} + {trail_k:g} x the normal daily move), locking in about "
                                                   f"+{locked:.1f}% from entry; it moves down as the stock falls")

    room = stop - last
    if last >= stop and armed_at is not None and last < entry:
        # Past the target the stop is a profit lock: hitting it banks a gain, not a loss.
        if trail is not None and last >= trail:
            add("Stop level", "info", f"Closed at ${last:.2f}, at or above the ${stop:.2f} stop: the same exit as the take-profit above")
        else:
            add("Stop level", "profit", f"Closed at ${last:.2f}, at or above the ${stop:.2f} stop after the target was hit: "
                                        f"take the profit (+{(1 - last / entry) * 100:.1f}% from entry)")
    elif last >= stop:
        add("Stop level", "fail", f"Closed at ${last:.2f}, at or above the ${stop:.2f} stop")
    elif room <= atr:
        add("Stop level", "warn", f"Only ${room:.2f} below the ${stop:.2f} stop, less than one normal day's move (${atr:.2f})")
    else:
        add("Stop level", "ok", f"${room:.2f} below the ${stop:.2f} stop ({room / atr:.1f} normal days' moves)")
    # Loss budget: how much of the loss you'd take at the stop is already used.
    max_loss = (stop / entry - 1) * 100
    loss_now = max(0.0, (last / entry - 1) * 100)
    used = loss_now / max_loss * 100 if max_loss > 0 else 0.0
    if loss_now == 0 and max_loss <= 0:
        add("Loss budget", "ok", f"In profit, and the stop at ${stop:.2f} is below your entry: it locks in +{-max_loss:.1f}% from entry")
    elif loss_now == 0:
        add("Loss budget", "ok", f"In profit; stopping out at ${stop:.2f} would cost {max_loss:.1f}% from entry")
    elif used >= 40:
        add("Loss budget", "warn", f"Down {loss_now:.1f}% of a {max_loss:.1f}% maximum: {used:.0f}% of the loss budget used")
    else:
        add("Loss budget", "info", f"Down {loss_now:.1f}% of a {max_loss:.1f}% maximum ({used:.0f}% used)")
    # Recent move against the short, judged against the stock's own normal daily move.
    atr_pct = atr / last * 100
    d1 = (last / float(cs.iloc[-2]) - 1) * 100
    r5 = (last / float(cs.iloc[-6]) - 1) * 100 if len(cs) > 6 else d1
    if d1 >= atr_pct or r5 >= 2 * atr_pct:
        add("Recent move against you", "warn",
            f"{d1:+.1f}% on the last day and {r5:+.1f}% over 5 days (a normal day is about {atr_pct:.1f}%): strong buying pressure")
    elif r5 < 0:
        add("Recent move against you", "ok", f"Down {r5:.1f}% over 5 days")
    else:
        add("Recent move against you", "info", f"{d1:+.1f}% last day, {r5:+.1f}% over 5 days (normal day about {atr_pct:.1f}%)")
    # A breakout only counts once it's decisive: a close more than one normal day's move (ATR) above the
    # prior high, or two closes in a row above it. A marginal poke above the high is a warning.
    prior_prev = cs.iloc[:-2].iloc[-252:]
    two_days = len(cs) > 2 and float(cs.iloc[-2]) >= float(prior_prev.max()) and last >= hi52
    if last >= hi52 + atr or two_days:
        why = (f"{last - hi52:.2f} above it, more than a normal day's move (${atr:.2f})" if last >= hi52 + atr
               else "the second close in a row above it")
        add("New 52-week high", "fail", f"Closed at ${last:.2f}, above the 52-week high of ${hi52:.2f} ({why}): "
                                        "a confirmed breakout, the clearest sign a short is wrong")
    elif last >= hi52:
        add("New 52-week high", "warn", f"Closed ${last - hi52:.2f} above the 52-week high of ${hi52:.2f}, less than a normal "
                                        f"day's move (${atr:.2f}): not confirmed yet. Exit signal if it closes above "
                                        f"${hi52 + atr:.2f}, or above the high again next session")
    else:
        add("New 52-week high", "ok", f"{(hi52 / last - 1) * 100:.1f}% below the 52-week high of ${hi52:.2f} ({common.iso(hi52_date)})")
    if ma50 and ma50_prev:
        rising = ma50 > ma50_prev
        if last > ma50 and rising:
            add("Trend (50-day avg)", "warn", f"Above a rising 50-day average (${ma50:.2f}): uptrend intact")
        elif last > ma50:
            add("Trend (50-day avg)", "warn", f"Back above the 50-day average (${ma50:.2f}), though it is still falling")
        elif not rising:
            add("Trend (50-day avg)", "ok", f"Below a falling 50-day average (${ma50:.2f}): downtrend intact")
        else:
            add("Trend (50-day avg)", "info", f"Below the 50-day average (${ma50:.2f}), which is still rising")
    q = qqq.dropna() if qqq is not None and p["symbol"] != "QQQ" else None  # QQQ vs itself says nothing
    if q is not None and len(q) > 21 and len(cs) > 21:
        r20 = ((cs.iloc[-1] / cs.iloc[-21]) / (q.iloc[-1] / q.iloc[-21]) - 1) * 100
        if r20 > 5:
            add("Strength vs QQQ (20 days)", "warn", f"Beating QQQ by {r20:+.1f}%: buyers still favor it")
        elif r20 < 0:
            add("Strength vs QQQ (20 days)", "ok", f"Lagging QQQ by {r20:.1f}%")
        else:
            add("Strength vs QQQ (20 days)", "info", f"Roughly in line with QQQ ({r20:+.1f}%)")
    if info.get("quoteType") == "ETF":
        add("Earnings", "info", "ETF: no earnings date of its own, but its largest holdings' reports still move it")
    elif earn_date:
        days = (pd.Timestamp(earn_date) - pd.Timestamp(common.now_et().date())).days
        if 0 <= days <= 14:
            add("Earnings", "warn", f"Reports {earn_date} (in {days} days): overnight gap risk")
        else:
            add("Earnings", "info", f"Next report {earn_date}")
    else:
        add("Earnings", "info", "Next report date unavailable right now")
    spf = (info.get("shortPercentOfFloat") or 0) * 100
    dtc = info.get("shortRatio") or 0
    if spf > 10 or dtc > 5:
        add("Short-squeeze fuel", "warn", f"{spf:.1f}% of float sold short, {dtc:.1f} days to cover")
    elif spf:
        add("Short-squeeze fuel", "ok", f"Low: {spf:.1f}% of float sold short, {dtc:.1f} days to cover")
    sd = [x for x in (sent_daily or []) if x.get("share") is not None]
    if len(sd) >= 3:
        cur = sd[-1]["share"]
        before = [x["share"] for x in sd[-6:-1]]
        avg = sum(before) / len(before)
        if cur >= 85 and cur > avg:
            add("Crowd (Stocktwits)", "warn", f"{cur:.0f}% bullish and rising (prior avg {avg:.0f}%): euphoria can fuel squeezes, though extremes often precede reversals")
        elif cur < avg - 10:
            add("Crowd (Stocktwits)", "ok", f"Bullishness fading: {cur:.0f}% vs {avg:.0f}% before")
        else:
            add("Crowd (Stocktwits)", "info", f"{cur:.0f}% bullish (prior avg {avg:.0f}%)")
    # Market washout: for an index short, the risk composite is about the very thing you're short.
    if p["symbol"] == "QQQ" and market:
        m = market
        rng = f"{m['lo']:+.2f} to {m['hi']:+.2f}"
        if m["fifth"] == 1:
            add("Market washout zone", "warn",
                f"Risk composite {m['score']:+.2f} is in its most bearish 20% of days ({rng}). Since {m['since'][:4]}, readings this low "
                f"were followed by QQQ averaging {m['avg60d']:+.1f}% over the next 60 trading days (up {m['up60d']:.0f}% of the time), "
                "driven by a few sharp rebounds: protect gains rather than count on more downside")
        else:
            add("Market washout zone", "info",
                f"Risk composite {m['score']:+.2f} ({FIFTHS[m['fifth'] - 1]} of days, {rng}); readings like this were followed by "
                f"QQQ {m['avg60d']:+.1f}% over 60 trading days on average")
    # Gap risk: stops act on closes, so an overnight jump goes straight past them.
    # (A position held as a put can't lose more than the premium: its option checklist says so instead.)
    r1 = cs.pct_change().dropna()
    if len(r1) and not p.get("option"):
        jump, jump_t = float(r1.max()), r1.idxmax()
        add("Gap risk", "info", f"Biggest one-day jump in the last {len(r1) / 252:.0f} years: {jump * 100:+.1f}% ({common.iso(jump_t)}). "
                                f"One like that from here would mean {(last * (1 + jump) / entry - 1) * 100:.1f}% lost from entry, "
                                "straight past the stop: size the position so that's survivable")
    tgt = info.get("targetMeanPrice")
    if tgt:
        add("Analysts", "info", f"Average target ${tgt:.0f} ({(tgt / last - 1) * 100:+.0f}% vs price)")
    mention = next((x for x in (posts or []) if p["symbol"] in x.get("mentions", [])), None)
    add("Burry", "info", f"Mentioned in \"{mention['title']}\" ({mention['date']})" if mention else "Not mentioned in his recent posts")
    fails = sum(x["status"] == "fail" for x in checks)
    warns = sum(x["status"] == "warn" for x in checks)
    losing = last > entry
    took = any(x["status"] == "profit" for x in checks)
    armed = any(x["status"] == "armed" for x in checks)
    # Any warning counts when the short is already losing money; otherwise it takes two.
    status = ("exit signal" if fails else "take profit" if took else "target hit" if armed else
              "under pressure" if warns >= 2 or (losing and warns >= 1) else "holding")
    hist = cs.iloc[-130:]
    m50 = cs.rolling(50).mean().reindex(hist.index)
    m200 = cs.rolling(200).mean().reindex(hist.index)
    return {
        "status": status, "fails": fails, "warns": warns, "lossBudgetUsedPct": rnd(used, 1),
        "stop": rnd(stop, 2), "stopSource": "your stopPrice" if user_stop else "automatic: lowest close since entry + 2.5x the average daily range; it only ever moves down",
        "atr": rnd(atr, 2), "atrPct": rnd(atr / last * 100, 2), "targetSource": target_src, "trailAtr": trail_k if trail_on else None,
        "targetHit": common.iso(armed_at) if armed_at is not None else None,
        "levels": {"entry": rnd(entry, 2), "stop": rnd(stop, 2), "target": rnd(target, 2), "trail": rnd(trail, 2),
                   "ma20": rnd(ma20, 2), "ma50": rnd(ma50, 2), "ma200": rnd(ma200, 2),
                   "high52": rnd(hi52, 2), "lowSinceEntry": rnd(low_since, 2), "last": rnd(last, 2)},
        "checks": checks, "thesis": p.get("thesis") or None,
        "chart": [[common.iso(t), rnd(x, 2), rnd(m50.loc[t], 2), rnd(m200.loc[t], 2)] for t, x in hist.items()],
    }


def options_total(legs):
    if not legs:
        return None
    cost = sum(o["costDollars"] for o in legs)
    pnl_usd = sum(o["pnlDollars"] for o in legs)
    return {"legs": len(legs), "costDollars": common.rnd(cost, 0), "pnlDollars": common.rnd(pnl_usd, 0),
            "pnlPct": common.rnd(pnl_usd / cost * 100, 2) if cost else None,
            "contractsAssumed": any(not o["contracts"] for o in legs)}


def run(st_pages=6):
    cfg = common.read_json(POS_FILE)
    positions = cfg["positions"]
    syms = [p["symbol"] for p in positions]
    daily = sources.yahoo_download(syms + ["QQQ", "^IRX"], period="2y", fields=("Close", "High", "Low", "Volume"))
    c, v, hi_px, lo_px = daily["Close"], daily["Volume"], daily["High"], daily["Low"]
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
    try:
        sent = sentiment_series(stocktwits_collect(syms, pages=st_pages), syms)
    except Exception as e:  # noqa: BLE001
        log(f"stocktwits history failed: {e}")
        sent = None
    try:
        posts = burry_posts(positions)
    except Exception as e:  # noqa: BLE001
        log(f"burry feed failed: {e}")
        posts = []
    try:
        earn = sources.earnings_dates([s for s in syms if info.get(s, {}).get("quoteType") != "ETF"])
    except Exception as e:  # noqa: BLE001
        log(f"earnings dates failed: {e}")
        earn = {}
    market = market_state()
    irx = c["^IRX"].dropna() if "^IRX" in c.columns else pd.Series(dtype=float)
    rate = float(irx.iloc[-1]) / 100 if len(irx) else 0.04  # 13-week T-bill as the risk-free rate
    opt_store = options.load_store()
    private = (common.read_json(PRIVATE_POS, {}) or {}).get("options") or {}
    private_legs = {}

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
        # Chart starts at the entry time (US Eastern) if given, otherwise at the entry day's close.
        et = p.get("entryTime")
        ets = ed + (pd.Timedelta(hours=int(et[:2]), minutes=int(et[3:5])) if et else pd.Timedelta(hours=16))
        hh = hc[s].dropna() if s in hc.columns else pd.Series(dtype=float)
        hh = hh[hh.index > ets]
        pts = [(ets.strftime("%Y-%m-%dT%H:%M"), 0.0)] + [(t.strftime("%Y-%m-%dT%H:%M"), round(sign * (x / entry - 1) * 100, 3))
                                                         for t, x in hh.items()]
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
        try:
            row["exit"] = exit_plan(p, entry, ed, cs, hi_px[s].reindex(cs.index), lo_px[s].reindex(cs.index),
                                    c["QQQ"] if "QQQ" in c.columns else None, i,
                                    (sent or {}).get("daily", {}).get(s), posts, earn.get(s), market)
        except Exception as e:  # noqa: BLE001
            log(f"{s} exit plan failed: {type(e).__name__}: {e}")
        if p.get("option"):
            try:
                ex = row.get("exit") or {}
                r1 = cs.pct_change().dropna()
                lv = ex.get("levels") or {}
                kw = dict(stop=ex.get("stop"), target=lv.get("trail") or lv.get("target"),
                          jump=float(r1.max()) if len(r1) else None)
                row["option"] = options.analyze(p, cs, i, rate, opt_store, common.iso(c.index[-1]), **kw)
                if private.get(s):
                    sized = {**p, "option": {**p["option"], **private[s]}}
                    private_legs[s] = options.analyze(sized, cs, i, rate, opt_store, common.iso(c.index[-1]), **kw)
            except Exception as e:  # noqa: BLE001
                log(f"{s} option failed: {type(e).__name__}: {e}")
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
    if any(r.get("option") for r in rows):
        options.save_store(opt_store)
    puts_total = options_total([r["option"] for r in rows if r.get("option")])

    out = {
        "generatedAt": common.utc_now_iso(),
        "asOf": common.iso(c.index[-1]),
        "weighting": "position value" if tot else "equal weight",
        "portfolio": {"pnlPct": common.rnd(port_pnl, 2), "aboveWater": bool(port_pnl and port_pnl > 0),
                      "series": [{"t": t, "pnl": v} for t, v in port]},
        "series": {s: [{"t": t, "pnl": v} for t, v in pts] for s, pts in series.items()},
        "positions": rows,
        "options": puts_total,
        "sentiment": sent,
        "burry": {"feed": BURRY_FEED, "posts": posts},
    }
    common.write_json(OUT, out)
    if private_legs:
        prows = [{**r, "option": private_legs.get(r["symbol"], r.get("option"))} for r in rows]
        common.write_json(PRIVATE_OUT, {**out, "positions": prows, "private": True,
                                        "options": options_total([r["option"] for r in prows if r.get("option")])})
        log(f"  private sizes from {PRIVATE_POS.name} -> {PRIVATE_OUT.name} (gitignored)")
        rows = prows
    log(f"{out['asOf']}: portfolio {out['portfolio']['pnlPct']}% ({out['weighting']})")
    for r in rows:
        ex = r.get("exit") or {}
        log(f"  {r['symbol']:<5} entry {r['entryPrice']} -> {r['price']}  P&L {r['pnlPct']:+.2f}%  "
            f"exit plan: {ex.get('status')} (stop {ex.get('stop')})")
        o = r.get("option")
        if o:
            log(f"        put {o['contract']}: paid {o['premium']} -> {o['value']} ({o['valueSource']})  {o['pnlPct']:+.1f}%  "
                f"IV {o['iv']} (was {o['ivAtPurchase']})  delta {o['delta']}  theta/day {o['thetaPerDay']}  at stop {o['atStop']}")
    log(f"  burry posts: {len(posts)}, mentioning positions: {[p['title'] for p in posts if p['mentions']]}")
    return out
