"""LLM paper trading: two virtual books fed by the dashboard's own data, run twice a day.

  python -m pipeline paper --mode close     after the close: fills, stops, exits, new ideas, day-trade replay,
                                            Claude's review and tomorrow's day-trade list
  python -m pipeline paper --mode morning   before the open: pre-market check (Claude may cancel an order, close a
                                            position at the open or change a day-trade bias). Does nothing once the
                                            market is open, so no decision is ever made with hindsight.

SWING book (hold 1 week to ~2 months). Ideas come from the screener, the insider data and price trends:
  - breakout   long: uptrend (price > 50-day > rising 200-day), near the 52-week high, beating the market
  - pullback   long: same uptrend, pulled back to support with the selling drying up
  - insider    long: several insiders / a top executive buying, and the price has stopped falling
  - breakdown  short: downtrend (price < 50-day < falling 200-day), near the 52-week low, lagging the market
  Insider data (the Insider tab's Form 4 feed) also adjusts the others: +6 for a long when insiders are buying, -8 when
  they are selling heavily; +8 for a short when insiders are selling, and no short at all while insiders are buying.
  Open positions are flagged when insiders trade against them, and Claude sees every idea's insider activity.
  An idea is scored 0-100 every evening. It must score 70+ to be watched, show up on at least 3 of the last 6
  sessions, average 78+ over its last 3, and confirm (a breakout that holds 2 closes, a reversal day) before it
  becomes an order. Claude reviews each order that evening; orders fill at the NEXT open.
  Risk: 1% of the book per trade, stop 2x the daily range (ATR) away, breakeven after +1R, then a trailing stop
  (best close - 2.5 ATR) from +2R; exits for no progress after 10 sessions, a close through the 50-day, or 40
  sessions. No rule-based exit in the first 5 sessions apart from the stop: this is not day trading.

DAY book (experiment). Each evening the most "in play" stocks of the day (unusual volume and a big move, from the
whole market) become tomorrow's list; Claude picks up to 8 and a bias, and may adjust it before the open. After the
next close the day's 5-minute bars are replayed against fixed rules. No trades in the first 90 minutes:
  - 9:30-11:00, the read: seven votes per ticker (price vs VWAP, share of closes above VWAP, VWAP slope, place in
    the 90-minute range, move vs QQQ, up vs down volume, QQQ vs its VWAP). +4 or more = long, -4 or less = short,
    otherwise no trade. Claude's bias is a filter: long/short allow only that side, "both" lets the read decide.
  - after 11:00, in the read's direction only, one trade per stock: range90 = a 5-minute close beyond the 90-minute
    high (low) on the right side of VWAP; pullback = a dip to VWAP that closes back on the trend side.
  - stop 0.4-1.0 ATR away (beyond VWAP / the range middle / the dip), hit only by a 5-minute CLOSE beyond it, with a
    hard stop at 1.5x that distance for real collapses; target 2R; out by 15:55; last entry 15:00.
  Risk 0.5% of the book per trade (to the 5-minute-close stop), at most 6 trades a day.

Fills include slippage. Claude (claude-opus-5-5) only approves or skips ideas, may close a position at the open,
and picks the day-trade list; stops and sizes stay mechanical. With no API credentials the rules decide alone.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os

import numpy as np
import pandas as pd

from . import common, sources

STATE = common.DATA / "paper" / "state.json"
SCREEN = common.DATA / "screener" / "latest.json"
INSIDER = common.DATA / "insider" / "latest.json"
RISK = common.DATA / "latest.json"
MODEL = "claude-opus-5-5"

SWING = {"start": 100_000, "riskPct": 1.0, "atrStop": 2.0, "trailAtr": 2.5, "maxPositions": 8, "maxNewPerDay": 2,
         "maxPerSector": 3, "maxPositionPct": 12, "slippage": 0.0005, "minObs": 3, "obsWindow": 6, "minAvgScore": 78,
         "minLastScore": 75, "watchScore": 70, "minHold": 5, "noProgressDays": 10, "maxHold": 40, "chaseAtr": 1.0}
DAY = {"start": 100_000, "riskPct": 0.5, "maxTrades": 6, "maxPositionPct": 25, "slippage": 0.0003, "tickers": 8,
       "observeUntil": "11:00", "readNeed": 4, "lastEntry": "15:00", "exitBy": "15:55",
       "minStopAtr": 0.4, "maxStopAtr": 1.0, "backstop": 1.5, "target": 2.0, "closeStops": True}


def log(msg):
    print(f"[paper] {msg}", flush=True)


# ----------------------------------------------------------------------------------------------- state
def load_state():
    st = common.read_json(STATE)
    if st:
        return st
    today = common.now_et().date().isoformat()
    return {
        "startedAt": today, "rules": {"swing": SWING, "day": DAY}, "model": MODEL,
        "swing": {"cash": SWING["start"], "positions": [], "pending": [], "watch": {}, "closed": [], "equity": [], "lastClose": None},
        "day": {"equity": DAY["start"], "plan": None, "trades": [], "equityCurve": [], "lastReplay": None, "days": []},
        "notes": [], "runs": [],
    }


def note(st, run, text, by):
    st["notes"].append({"at": common.utc_now_iso(), "run": run, "by": by, "text": text})
    st["notes"] = st["notes"][-40:]


# ----------------------------------------------------------------------------------------------- Claude
def ask_claude(system, payload, schema, effort="high"):
    """One structured-output call. Returns (dict, None) or (None, reason); never raises."""
    try:
        import anthropic
    except ImportError:
        return None, "anthropic SDK not installed"
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get("ANTHROPIC_PROFILE")
            or os.path.isdir(os.path.expanduser("~/.config/anthropic"))):
        return None, "no Anthropic credentials (set the ANTHROPIC_API_KEY secret)"
    try:
        client = anthropic.Anthropic()
        with client.beta.messages.stream(
            model=MODEL, max_tokens=32000,
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            system=system,
            messages=[{"role": "user", "content": json.dumps(payload, default=str)}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        ) as stream:
            resp = stream.get_final_message()
    except anthropic.AuthenticationError:
        return None, "Anthropic credentials rejected"
    except anthropic.RateLimitError:
        return None, "rate limited"
    except anthropic.APIStatusError as e:
        return None, f"API error {e.status_code}"
    except anthropic.APIConnectionError:
        return None, "network error"
    except Exception as e:  # noqa: BLE001 - a paper-trading run must not die on the LLM
        return None, f"{type(e).__name__}: {e}"
    if resp.stop_reason == "refusal":
        return None, "declined"
    if resp.stop_reason == "max_tokens":
        return None, "answer cut off"
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        return json.loads(text), None
    except json.JSONDecodeError:
        return None, "unreadable answer"


SYSTEM_EVENING = """You manage two PAPER trading books (virtual money, for learning) on a personal market dashboard.
It is the evening after the close.

SWING book: holds of one week to about two months, never day trades. The rules engine has found ideas that
qualified over several sessions; you see their evidence. For each proposed order decide approve or skip. Approve only
when the evidence is consistent and the risk is sensible: trend, relative strength, volume, insider activity, the
market regime, and an earnings date inside the first two weeks (a coin flip you usually want to avoid). Skipping is
fine; there is no quota. Write a one-sentence thesis and the concrete thing that would prove it wrong. You may also
close an open position at the next open, but only with a specific reason (its thesis broke, or new information);
positions held under 5 sessions should normally be left alone. Stops and sizes are mechanical: do not discuss sizing.

Insider data (SEC Form 4 open-market trades, last 30 days) comes with each idea, position and candidate. Buying by
several insiders at once, or by a CEO/CFO/chair or director with real money, supports a long and argues against a
short; an insider buying a stock the book is short (insiderAlert) is new information worth acting on. Selling is
weaker evidence (pay, taxes, pre-planned 10b5-1 sales) unless it is unusually heavy. 10% owners are often funds.

DAY book (experiment): from tomorrow's in-play candidates choose at most 8 tickers for the rule-based day trades and
a bias for each (long, short, both, or skip), from the size of today's move, the volume behind it and the backdrop.
The rules never trade the open: from 9:30 to 11:00 they only score each ticker's direction (VWAP, VWAP slope, place in
the 90-minute range, strength vs QQQ, up/down volume, QQQ's own trend), then trade only that direction. Your bias is a
filter on that read: long or short allows only that side; use both when you want the first 90 minutes to decide.

journal: 4-6 plain sentences on today: what the books did, whether the rules behaved as intended, one lesson or
thing to watch. marketNote: 2-3 sentences on the backdrop for tomorrow. Use only the symbols you are given. Be brief
and concrete, no hype."""

SCHEMA_EVENING = {
    "type": "object",
    "properties": {
        "journal": {"type": "string"},
        "marketNote": {"type": "string"},
        "swing": {"type": "array", "items": {"type": "object", "properties": {
            "symbol": {"type": "string"}, "decision": {"type": "string", "enum": ["approve", "skip"]},
            "conviction": {"type": "integer", "enum": [1, 2, 3, 4, 5]},
            "thesis": {"type": "string"}, "invalidation": {"type": "string"}},
            "required": ["symbol", "decision", "conviction", "thesis", "invalidation"], "additionalProperties": False}},
        "exits": {"type": "array", "items": {"type": "object", "properties": {
            "symbol": {"type": "string"}, "reason": {"type": "string"}},
            "required": ["symbol", "reason"], "additionalProperties": False}},
        "day": {"type": "array", "items": {"type": "object", "properties": {
            "symbol": {"type": "string"}, "bias": {"type": "string", "enum": ["long", "short", "both", "skip"]},
            "note": {"type": "string"}},
            "required": ["symbol", "bias", "note"], "additionalProperties": False}},
    },
    "required": ["journal", "marketNote", "swing", "exits", "day"], "additionalProperties": False,
}

SYSTEM_PREMARKET = """You manage two PAPER trading books (virtual money, for learning) on a personal market dashboard.
It is before today's open. Last night you approved swing orders that fill at today's open and picked today's
day-trade list. You now see pre-market prices.

Swing orders: keep or cancel each. Cancel only for a concrete reason, such as a gap that already used up most of the
expected move or that breaks the setup. A gap of more than 1 ATR past the signal close is cancelled automatically at
the open anyway. Open positions: you may close one at the open only with a specific reason; the stop handles most
risk. Day list: confirm or change each bias (long, short, both, skip) given the gap; remember no day trade happens
before 11:00, when the first 90 minutes have set the direction, so "both" is often the right answer after a big gap. marketNote: 1-2 sentences. Use
only the symbols you are given. Be brief and concrete."""

SCHEMA_PREMARKET = {
    "type": "object",
    "properties": {
        "marketNote": {"type": "string"},
        "swing": {"type": "array", "items": {"type": "object", "properties": {
            "symbol": {"type": "string"}, "decision": {"type": "string", "enum": ["keep", "cancel"]},
            "reason": {"type": "string"}},
            "required": ["symbol", "decision", "reason"], "additionalProperties": False}},
        "exits": {"type": "array", "items": {"type": "object", "properties": {
            "symbol": {"type": "string"}, "reason": {"type": "string"}},
            "required": ["symbol", "reason"], "additionalProperties": False}},
        "day": {"type": "array", "items": {"type": "object", "properties": {
            "symbol": {"type": "string"}, "bias": {"type": "string", "enum": ["long", "short", "both", "skip"]},
            "note": {"type": "string"}},
            "required": ["symbol", "bias", "note"], "additionalProperties": False}},
    },
    "required": ["marketNote", "swing", "exits", "day"], "additionalProperties": False,
}


# ----------------------------------------------------------------------------------------------- indicators
def rsi(c, n):
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def atr_series(h, l, c, n=14):
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return tr.rolling(n).mean()


def feats(s, o, h, l, c, v, spy):
    """Daily + weekly indicators for one stock (all Series on the same index). None when history is too short."""
    c = c.dropna()
    if len(c) < 260:
        return None
    o, h, l, v = (x.reindex(c.index) for x in (o, h, l, v))
    a = atr_series(h, l, c)
    sma20, sma50, sma200 = c.rolling(20).mean(), c.rolling(50).mean(), c.rolling(200).mean()
    wk = c.resample("W-FRI").last().dropna()
    w10 = wk.rolling(10).mean()
    sp = spy.reindex(c.index).ffill()
    last = float(c.iloc[-1])
    up_v = v.where(c > c.shift()).iloc[-20:].sum()
    dn_v = v.where(c < c.shift()).iloc[-20:].sum()
    f = {
        "s": s, "date": common.iso(c.index[-1]), "close": last, "open": float(o.iloc[-1]), "high": float(h.iloc[-1]), "low": float(l.iloc[-1]),
        "prevHigh": float(h.iloc[-2]), "prevLow": float(l.iloc[-2]), "prevClose": float(c.iloc[-2]),
        "atr": float(a.iloc[-1]), "atrPct": float(a.iloc[-1] / last * 100),
        "sma20": float(sma20.iloc[-1]), "sma50": float(sma50.iloc[-1]), "sma200": float(sma200.iloc[-1]),
        "sma200Rising": bool(sma200.iloc[-1] > sma200.iloc[-21]), "sma50Rising": bool(sma50.iloc[-1] > sma50.iloc[-11]),
        "sma20Rising": bool(sma20.iloc[-1] > sma20.iloc[-6]),
        "rsi14": float(rsi(c, 14).iloc[-1]), "rsi2": float(rsi(c, 2).iloc[-1]), "rsi2Min3": float(rsi(c, 2).iloc[-4:-1].min()),
        "hi252": float(c.iloc[-252:].max()), "lo252": float(c.iloc[-252:].min()),
        "ret20": float(c.iloc[-1] / c.iloc[-21] - 1) * 100, "ret63": float(c.iloc[-1] / c.iloc[-64] - 1) * 100,
        "ret126": float(c.iloc[-1] / c.iloc[-127] - 1) * 100, "mom12_1": float(c.iloc[-22] / c.iloc[-253] - 1) * 100,
        "rs63": float((c.iloc[-1] / c.iloc[-64]) / (sp.iloc[-1] / sp.iloc[-64]) - 1) * 100,
        "rs20": float((c.iloc[-1] / c.iloc[-21]) / (sp.iloc[-1] / sp.iloc[-21]) - 1) * 100,
        "volTrend": float(v.iloc[-20:].mean() / v.iloc[-50:].mean()) if v.iloc[-50:].mean() else 1.0,
        "vol5": float(v.iloc[-5:].mean() / v.iloc[-50:].mean()) if v.iloc[-50:].mean() else 1.0,
        "upDownVol": float(up_v / dn_v) if dn_v else 2.0,
        "ext20": float((last - sma20.iloc[-1]) / a.iloc[-1]),
        "wkAbove10": bool(wk.iloc[-1] > w10.iloc[-1]), "wk10Rising": bool(w10.iloc[-1] > w10.iloc[-3]),
        "wkRsi": float(rsi(wk, 14).iloc[-1]),
        # 20-day high / low as they stood 5 sessions ago: a breakout must have cleared it and still hold
        "brkHi": float(c.iloc[-26:-5].max()), "brkLo": float(c.iloc[-26:-5].min()),
        "hi10": float(c.iloc[-11:-1].max()), "lo10": float(c.iloc[-11:-1].min()),
        "last2": [float(c.iloc[-2]), last],
    }
    return f


def lin(x, lo, hi, pts):
    """0 at lo, pts at hi, clipped."""
    if hi == lo:
        return 0.0
    return float(max(0.0, min(1.0, (x - lo) / (hi - lo))) * pts)


# ----------------------------------------------------------------------------------------------- insider data
def insider_view(ins):
    """Per symbol: 30-day insider counts, the Insider tab's trend signals, and the biggest unusual buy and sell."""
    by = {}
    for c in ins.get("companies", []):
        w, p = c["w30"], c["prior60"]
        sig = []
        if w["buyers"] >= 3 and w["buyers"] > p["buyers"] / 2 * 1.5:
            sig.append("clusterBuy")
        elif w["buyers"] >= 2 and p["buyers"] == 0:
            sig.append("buyingStarts")
        if w["topBuyers"] >= 1 and w["buyValue"] >= 250_000:
            sig.append("topBuy")
        if w["sellers"] >= 5 and w["sellers"] > p["sellers"] / 2 * 1.5:
            sig.append("clusterSell")
        elif w["sellers"] >= 3 and p["sellers"] == 0:
            sig.append("sellingStarts")
        by[c["s"]] = {"w30": w, "prior60": p, "signals": sig}
    for u in ins.get("unusual", []):
        v = by.setdefault(u["s"], {"w30": None, "prior60": None, "signals": []})
        k = "bigBuy" if u["type"] == "P" else "bigSell"
        if not v.get(k) or u["score"] > v[k]["score"]:
            v[k] = {k2: u.get(k2) for k2 in ("date", "who", "title", "role", "value", "price", "score", "url")}
    for v in by.values():
        bb, bs, sig = v.get("bigBuy"), v.get("bigSell"), set(v["signals"])
        # 10% owners are often funds: their trades count in the totals but don't make a signal on their own
        v["buying"] = bool(sig & {"clusterBuy", "buyingStarts", "topBuy"}) or bool(bb and bb["role"] != "owner" and bb["score"] >= 1)
        v["selling"] = bool(sig & {"clusterSell", "sellingStarts"}) or bool(bs and bs["role"] != "owner" and bs["score"] >= 1.5)
    return by


def ins_brief(v):
    """Compact insider summary stored with ideas, orders, positions and day picks (and sent to Claude)."""
    if not v:
        return None
    w = v.get("w30") or {}
    b = {"buyers": w.get("buyers", 0), "sellers": w.get("sellers", 0), "topBuyers": w.get("topBuyers", 0),
         "buyValue": w.get("buyValue", 0), "sellValue": w.get("sellValue", 0), "signals": v.get("signals", []),
         "buying": v.get("buying", False), "selling": v.get("selling", False)}
    for k in ("bigBuy", "bigSell"):
        if v.get(k):
            b[k] = {k2: v[k][k2] for k2 in ("date", "who", "title", "value", "score")}
    if not (b["buyers"] or b["sellers"] or "bigBuy" in b or "bigSell" in b):
        return None
    return b


def ins_text(v):
    w = v.get("w30") or {}
    bits = []
    if w.get("buyers"):
        bits.append(f"{w['buyers']} bought ${w['buyValue'] / 1e6:,.1f}M")
    if w.get("sellers"):
        bits.append(f"{w['sellers']} sold ${w['sellValue'] / 1e6:,.1f}M")
    bb = v.get("bigBuy")
    if bb and bb["role"] != "owner":
        bits.append(f"{bb['who']} bought ${bb['value'] / 1e6:,.1f}M on {bb['date']}")
    return "insiders (30 days): " + ", ".join(bits) if bits else ""


def setups(f, ins):
    """Every setup this stock qualifies for today: (side, setup, score 0-100, ready, notes).
    `ins` is this stock's insider_view entry (or None): insider buying supports longs and blocks shorts."""
    out = []
    c = f["close"]
    iv = ins or {}
    buying, selling = iv.get("buying", False), iv.get("selling", False)
    itxt = ins_text(iv) if iv else ""

    def insider_adj(side):
        """Score change and notes from insider trades, for the long setups and the short one."""
        if side == "long":
            if buying:
                return 6, [itxt or "insiders buying"]
            if selling:
                return -8, [itxt or "insiders selling"]
        else:
            if selling and not buying:
                return 8, [itxt or "insiders selling"]
        return 0, []
    up = c > f["sma50"] > f["sma200"] and f["sma200Rising"]
    down = c < f["sma50"] < f["sma200"] and not f["sma200Rising"]

    if up and c >= 0.93 * f["hi252"]:
        sc = 15 + (10 if f["wkAbove10"] and f["wk10Rising"] else 5 if f["wkAbove10"] else 0)
        sc += lin(f["rs63"], 0, 30, 20) + (15 if c >= 0.97 * f["hi252"] else 8)
        sc += lin(f["upDownVol"], 1.0, 1.8, 15) + lin(f["volTrend"], 0.9, 1.4, 10) + lin(f["mom12_1"], 0, 60, 10)
        sc += 5 if f["ext20"] <= 2.5 else -15 if f["ext20"] > 4 else 0
        held = all(x > f["brkHi"] for x in f["last2"])
        notes = [f"{c / f['hi252'] * 100 - 100:+.1f}% vs 52-wk high", f"RS 3m {f['rs63']:+.1f}%", f"up/down volume {f['upDownVol']:.2f}"]
        if f["ext20"] > 4:
            notes.append(f"extended {f['ext20']:.1f} ATR above 20-day")
        adj, extra = insider_adj("long")
        out.append(("long", "breakout", sc + adj, held and f["ext20"] <= 4, notes + extra + (["breakout held 2 closes"] if held else ["waiting: 2 closes above the prior 20-day high"])))

    if up and f["ret126"] > 0 and f["rsi14"] <= 45 and c < f["sma20"] and f["ret20"] < 0:
        sc = 15 + lin(f["rs63"], -5, 20, 20) + (15 if 30 <= f["rsi14"] <= 42 else 5)
        sc += 15 if abs(c - f["sma50"]) <= f["atr"] else 5 if c > f["sma50"] else 0
        sc += 15 if f["wkAbove10"] else 0
        sc += 10 if f["vol5"] < 0.8 else 5 if f["vol5"] < 0.95 else 0
        sc += lin(f["mom12_1"], 0, 50, 10)
        reversal = c > f["prevHigh"] and f["rsi2Min3"] < 20
        notes = [f"RSI {f['rsi14']:.0f}", f"{(c / f['sma50'] - 1) * 100:+.1f}% vs 50-day", "selling drying up" if f["vol5"] < 0.9 else "volume still heavy"]
        adj, extra = insider_adj("long")
        out.append(("long", "pullback", sc + adj, reversal, notes + extra + (["reversal day: closed above yesterday's high"] if reversal else ["waiting: a close above the prior day's high"])))

    if buying and c > 1.05 * f["lo252"] and (c > f["sma20"] or c > f["sma50"]):
        w = iv.get("w30") or {"buyers": 0, "topBuyers": 0, "buyValue": 0, "netMcapPct": 0}
        prior = iv.get("prior60") or {"buyers": 0}
        bb = iv.get("bigBuy") if (iv.get("bigBuy") or {}).get("role") != "owner" else None
        strength = min(1.0, w["buyers"] / 5) * 15 + (10 if w["topBuyers"] else 0) + lin(w.get("netMcapPct") or 0, 0, 0.1, 5)
        strength += lin(bb["score"], 1, 4, 10) if bb else 0
        sc = strength + (15 if c > f["sma20"] and f["sma20Rising"] else 7 if c > f["sma20"] else 0) + (10 if c > f["sma50"] else 0)
        sc += lin(f["rs20"], -5, 5, 20) + lin(f["upDownVol"], 0.9, 1.4, 10) + (10 if w["buyers"] > prior["buyers"] / 2 * 1.5 else 0)
        sc -= 10 if selling else 0
        ready = all(x > f["sma20"] for x in f["last2"]) and c > f["hi10"]
        notes = [itxt, f"RS 1m {f['rs20']:+.1f}%"] + (["insiders selling too"] if selling else [])
        out.append(("long", "insider", sc, ready, notes + (["above 20-day and a 10-day high"] if ready else ["waiting: 2 closes above the 20-day and a 10-day high"])))

    if down and c <= 1.07 * f["lo252"]:
        sc = 15 + (10 if not f["wkAbove10"] and not f["wk10Rising"] else 5 if not f["wkAbove10"] else 0)
        sc += lin(-f["rs63"], 0, 30, 20) + (15 if c <= 1.03 * f["lo252"] else 8)
        sc += lin(1 / max(f["upDownVol"], 0.01), 1.0, 1.8, 15) + lin(f["volTrend"], 0.9, 1.4, 10) + lin(-f["mom12_1"], 0, 60, 10)
        sc += 5 if f["ext20"] >= -2.5 else -15 if f["ext20"] < -4 else 0
        held = all(x < f["brkLo"] for x in f["last2"])
        notes = [f"{c / f['lo252'] * 100 - 100:+.1f}% vs 52-wk low", f"RS 3m {f['rs63']:+.1f}%", f"up/down volume {f['upDownVol']:.2f}"]
        adj, extra = insider_adj("short")
        if buying:
            out.append(("short", "breakdown", sc - 15, False, notes + [itxt or "insiders buying", "blocked: insiders are buying, no short"]))
        else:
            out.append(("short", "breakdown", sc + adj, held and f["ext20"] >= -4, notes + extra + (["breakdown held 2 closes"] if held else ["waiting: 2 closes below the prior 20-day low"])))
    return [(side, name, round(min(100.0, sc), 1), ready, notes) for side, name, sc, ready, notes in out]


# ----------------------------------------------------------------------------------------------- data
def risk_state():
    r = common.read_json(RISK, {}) or {}
    comp = r.get("composite") or {}
    return {"asOf": r.get("asOf"), "score": comp.get("score"), "regime": comp.get("regime") or "neutral",
            "forward": (r.get("forward") or {}).get("regime")}


def universe(screen, insider, st):
    """Stocks worth computing indicators for tonight: near highs, near lows, pulling back in strong names, insider buying."""
    ok = [d for d in screen if d.get("liquid") and (d.get("p") or 0) >= 10 and (d.get("mc") or 0) >= 2000 and (d.get("dv") or 0) >= 20]
    by_dv = lambda xs: [d["s"] for d in sorted(xs, key=lambda d: -(d.get("dv") or 0))]
    near_hi = by_dv([d for d in ok if (d.get("fromHi") or -99) >= -6])[:120]
    near_lo = by_dv([d for d in ok if (d.get("fromLo") or 99) <= 8 and (d.get("r1w") or 0) <= 0])[:80]
    pullback = by_dv([d for d in ok if -15 <= (d.get("fromHi") or -99) <= -4 and (d.get("fromLo") or 0) >= 30 and (d.get("r1w") or 0) < 0])[:80]
    mc = {d["s"]: d.get("mc") or 0 for d in screen}
    ins = [c["s"] for c in (insider or {}).get("companies", []) if mc.get(c["s"], 0) >= 1000 and
           (c["w30"]["buyers"] >= 3 or (c["w30"]["topBuyers"] >= 1 and c["w30"]["buyValue"] >= 250_000))][:60]
    big = [u["s"] for u in sorted((insider or {}).get("unusual", []), key=lambda u: -u["score"])
           if u["type"] == "P" and u["role"] != "owner" and u["score"] >= 1.5 and mc.get(u["s"], 0) >= 1000][:30]
    keep = [p["s"] for p in st["swing"]["positions"]] + [p["s"] for p in st["swing"]["pending"]] + [w["s"] for w in st["swing"]["watch"].values()]
    return list(dict.fromkeys(keep + near_hi + near_lo + pullback + ins + big))


def fill_from_intraday(bars, chunk=400):
    """Yahoo sometimes serves the latest daily bar with its volume but no prices for a while (seen after midnight UTC).
    Rebuild those bars from the day's hourly bars so a run never mistakes a finished session for a missing one."""
    import yfinance as yf
    C, V = bars.get("Close"), bars.get("Volume")
    if C is None or C.empty:
        return bars
    last = C.index[-1]
    missing = [s for s in C.columns if pd.isna(C.at[last, s])]
    if len(missing) < 0.5 * len(C.columns):
        return bars
    log(f"latest daily bar ({common.iso(last)}) has no prices for {len(missing)} symbols: rebuilding it from hourly bars")
    for i in range(0, len(missing), chunk):
        batch = missing[i:i + chunk]
        try:
            df = yf.download(batch, period="5d", interval="1h", prepost=False, auto_adjust=True, progress=False, group_by="column", threads=True)
        except Exception as e:  # noqa: BLE001
            log(f"  hourly bars failed: {e}")
            continue
        if df is None or df.empty:
            continue
        idx = df.index.tz_convert("America/New_York") if df.index.tz is not None else df.index
        day = df[idx.date == last.date()]
        if day.empty:
            continue
        for s in batch:
            try:
                o, h, l, c = (day[k][s].dropna() if isinstance(day.columns, pd.MultiIndex) else day[k].dropna() for k in ("Open", "High", "Low", "Close"))
            except KeyError:
                continue
            if c.empty:
                continue
            vals = {"Open": float(o.iloc[0]), "High": float(h.max()), "Low": float(l.min()), "Close": float(c.iloc[-1])}
            for k, v in vals.items():
                if k in bars and s in bars[k].columns:
                    bars[k].at[last, s] = v
    return bars


# ----------------------------------------------------------------------------------------------- swing book
def equity_of(book, px):
    val = book["cash"]
    for p in book["positions"]:
        price = px.get(p["s"], p["last"])
        val += p["shares"] * price if p["side"] == "long" else -p["shares"] * price
    return val


def close_position(book, p, price, date, reason, events):
    slip = SWING["slippage"]
    fill = price * (1 - slip) if p["side"] == "long" else price * (1 + slip)
    book["cash"] += p["shares"] * fill if p["side"] == "long" else -p["shares"] * fill
    sign = 1 if p["side"] == "long" else -1
    pnl = sign * (fill - p["entry"]) * p["shares"]
    days = int(np.busday_count(p["opened"], date)) if p["opened"] < date else 0
    rec = {**{k: p[k] for k in ("s", "side", "setup", "opened", "entry", "shares", "initStop", "thesis", "approvedBy")},
           "closedOn": date, "exit": round(fill, 4), "pnl": round(pnl, 2), "pnlPct": round(sign * (fill / p["entry"] - 1) * 100, 2),
           "r": round(pnl / (p["riskPerShare"] * p["shares"]), 2) if p["riskPerShare"] else None, "days": days, "reason": reason}
    book["closed"].append(rec)
    book["positions"].remove(p)
    events.append(f"Closed {p['side']} {p['s']} at ${fill:.2f} ({reason}): {rec['pnlPct']:+.2f}%, {rec['r']}R")


def swing_close(st, bars, feats_by, insider, screen_by, regime, today, events):
    book = st["swing"]
    O, H, L, C = (bars[k] for k in ("Open", "High", "Low", "Close"))
    bar = lambda s: None if s not in C or pd.isna(C[s].get(pd.Timestamp(today))) else {
        k: float(df[s].loc[pd.Timestamp(today)]) for k, df in (("o", O), ("h", H), ("l", L), ("c", C))}

    # 1. exits decided earlier (rules on a close, or Claude in the morning): at today's open
    for p in list(book["positions"]):
        if p.get("exitNext") and p.get("exitFlagged", "") < today:
            b = bar(p["s"])
            if b:
                close_position(book, p, b["o"], today, p["exitNext"], events)

    # 2. pending orders decided on an earlier session: fill at today's open unless skipped or the open runs away
    equity0 = equity_of(book, {p["s"]: p["last"] for p in book["positions"]})
    for o in list(book["pending"]):
        if o["decided"] >= today:
            continue
        book["pending"].remove(o)
        if o["status"] == "skipped":
            o["outcome"] = o.get("skipReason") or "skipped by Claude"
            book.setdefault("orderLog", []).append(o)
            continue
        b = bar(o["s"])
        if not b:
            o["outcome"] = "no price today"
            book.setdefault("orderLog", []).append(o)
            continue
        sign = 1 if o["side"] == "long" else -1
        if sign * (b["o"] - o["refClose"]) > SWING["chaseAtr"] * o["atr"]:
            o["outcome"] = f"cancelled: opened ${b['o']:.2f}, more than {SWING['chaseAtr']:g} ATR past the signal close"
            book.setdefault("orderLog", []).append(o)
            events.append(f"{o['s']}: {o['outcome']}")
            continue
        fill = b["o"] * (1 + sign * SWING["slippage"])
        risk_ps = SWING["atrStop"] * o["atr"]
        gross = sum(p["shares"] * p["last"] for p in book["positions"])
        shares = math.floor(min(equity0 * SWING["riskPct"] / 100 / risk_ps, equity0 * SWING["maxPositionPct"] / 100 / fill,
                                max(0.0, equity0 - gross) / fill))
        if shares < 1:
            o["outcome"] = "no room: exposure limit"
            book.setdefault("orderLog", []).append(o)
            continue
        book["cash"] -= sign * shares * fill
        stop = fill - sign * risk_ps
        pos = {"s": o["s"], "side": o["side"], "setup": o["setup"], "opened": today, "entry": round(fill, 4), "shares": shares,
               "stop": round(stop, 4), "initStop": round(stop, 4), "riskPerShare": round(risk_ps, 4), "atr": o["atr"],
               "best": fill, "last": fill, "thesis": o.get("thesis"), "invalidation": o.get("invalidation"),
               "approvedBy": o.get("approvedBy", "rules"), "conviction": o.get("conviction"), "sector": o.get("sector"),
               "score": o.get("score"), "notes": o.get("notes"), "insiderAtEntry": o.get("insider"), "insider": o.get("insider")}
        book["positions"].append(pos)
        o["outcome"] = f"filled {shares} @ ${fill:.2f}"
        book.setdefault("orderLog", []).append(o)
        events.append(f"Opened {o['side']} {o['s']} ({o['setup']}): {shares} shares at ${fill:.2f}, stop ${stop:.2f}")

    # 3. stops on today's bar, then trail and rule-based exits on the close
    for p in list(book["positions"]):
        b = bar(p["s"])
        if not b:
            continue
        long_ = p["side"] == "long"
        if (long_ and b["l"] <= p["stop"]) or (not long_ and b["h"] >= p["stop"]):
            px = min(b["o"], p["stop"]) if long_ else max(b["o"], p["stop"])
            close_position(book, p, px, today, "stop", events)
            continue
        p["last"] = b["c"]
        f = feats_by.get(p["s"])
        a = f["atr"] if f else p["atr"]
        p["best"] = max(p["best"], b["c"]) if long_ else min(p["best"], b["c"])
        sign = 1 if long_ else -1
        r_best = sign * (p["best"] - p["entry"]) / p["riskPerShare"]
        new = p["stop"]
        if r_best >= 1:
            new = max(new, p["entry"]) if long_ else min(new, p["entry"])
        if r_best >= 2:
            new = max(new, p["best"] - SWING["trailAtr"] * a) if long_ else min(new, p["best"] + SWING["trailAtr"] * a)
        if new != p["stop"]:
            p["stop"] = round(new, 4)
        iv = insider.get(p["s"]) or {}
        p["insider"] = ins_brief(iv)
        against = None
        if not long_ and iv.get("buying"):
            bb = iv.get("bigBuy")
            against = "insiders are buying this short" + (f": {bb['who']} bought ${bb['value'] / 1e6:,.1f}M on {bb['date']}" if bb and bb["date"] >= p["opened"] else "")
        elif long_ and iv.get("selling") and not iv.get("buying"):
            against = "insiders are selling this long" + (f" ({ins_text(iv).replace('insiders (30 days): ', '')}, last 30 days)" if ins_text(iv) else "")
        if against and p.get("insiderAlert") != against:
            events.append(f"{p['s']}: {against}")
        p["insiderAlert"] = against
        days = int(np.busday_count(p["opened"], today))
        p["days"] = days
        p["r"] = round(sign * (b["c"] - p["entry"]) / p["riskPerShare"], 2)
        if p.get("exitNext"):
            continue
        reason = None
        if days >= SWING["maxHold"]:
            reason = f"max hold ({SWING['maxHold']} sessions)"
        elif days >= SWING["noProgressDays"] and p["r"] < 0.5:
            reason = f"no progress after {SWING['noProgressDays']} sessions"
        elif days >= SWING["minHold"] and f and ((long_ and b["c"] < f["sma50"]) or (not long_ and b["c"] > f["sma50"])):
            reason = "closed through the 50-day average"
        if reason:
            p["exitNext"], p["exitFlagged"] = reason, today
            events.append(f"{p['s']}: exit at the next open ({reason})")

    # 4. ideas: score today, add to the watchlist, promote confirmed ones to orders for the next open
    watch = book["watch"]
    sessions = [common.iso(t) for t in C.index[-SWING["obsWindow"]:]]
    for s, f in feats_by.items():
        for side, name, sc, ready, notes in setups(f, insider.get(s)):
            if sc < SWING["watchScore"]:
                continue
            k = f"{s}|{side}"
            w = watch.setdefault(k, {"s": s, "side": side, "first": today, "obs": []})
            w["obs"] = [x for x in w["obs"] if x["d"] != today] + [{"d": today, "setup": name, "score": sc, "ready": ready, "close": f["close"], "notes": notes}]
            w["obs"] = w["obs"][-10:]
            w["sector"] = (screen_by.get(s) or {}).get("sec")
            w["name"] = (screen_by.get(s) or {}).get("n")
            w["insider"] = ins_brief(insider.get(s))
    for k in list(watch):
        w = watch[k]
        if not w["obs"] or w["obs"][-1]["d"] < sessions[0]:
            del watch[k]  # fell out of the window without confirming

    held = {p["s"] for p in book["positions"]} | {o["s"] for o in book["pending"]}
    room = SWING["maxPositions"] - len(book["positions"]) - len(book["pending"])
    cands = []
    for k, w in watch.items():
        recent = [x for x in w["obs"] if x["d"] in sessions]
        last = recent[-1] if recent else None
        w["progress"] = {"sessions": len(recent), "need": SWING["minObs"],
                         "avg3": round(sum(x["score"] for x in recent[-3:]) / max(1, len(recent[-3:])), 1) if recent else None,
                         "ready": bool(last and last["d"] == today and last["ready"])}
        if w["s"] in held or not last or last["d"] != today:
            continue
        if len(recent) < SWING["minObs"] or w["progress"]["avg3"] < SWING["minAvgScore"] or last["score"] < SWING["minLastScore"] or not last["ready"]:
            continue
        if w["side"] == "long" and regime["regime"] == "risk-off":
            w["progress"]["blocked"] = "no new longs while the QQQ risk regime is risk-off"
            continue
        if w["side"] == "short" and regime["regime"] == "risk-on" and last["score"] < 75:
            w["progress"]["blocked"] = "shorts need a 75+ score while the regime is risk-on"
            continue
        cands.append((w["progress"]["avg3"], k, w, last))
    cands.sort(key=lambda x: -x[0])
    sectors = [p.get("sector") for p in book["positions"]] + [o.get("sector") for o in book["pending"]]
    added = 0
    for _, k, w, last in cands:
        if room <= 0 or added >= SWING["maxNewPerDay"]:
            break
        if w.get("sector") and sectors.count(w["sector"]) >= SWING["maxPerSector"]:
            continue
        f = feats_by[w["s"]]
        book["pending"].append({"s": w["s"], "side": w["side"], "setup": last["setup"], "decided": today, "refClose": f["close"],
                                "atr": round(f["atr"], 4), "score": last["score"], "avg3": w["progress"]["avg3"], "sector": w.get("sector"),
                                "name": w.get("name"), "notes": last["notes"], "status": "proposed", "approvedBy": "rules", "insider": w.get("insider"),
                                "evidence": {k2: round(f[k2], 2) if isinstance(f[k2], float) else f[k2] for k2 in
                                             ("close", "atrPct", "sma50", "sma200", "rsi14", "rs63", "rs20", "ret63", "mom12_1", "upDownVol", "ext20", "wkRsi")}})
        sectors.append(w.get("sector"))
        room -= 1
        added += 1
        events.append(f"New idea for the next open: {w['side']} {w['s']} ({last['setup']}, score {last['score']}, avg {w['progress']['avg3']})")

    px = {p["s"]: p["last"] for p in book["positions"]}
    eq = equity_of(book, px)
    spy, qqq = C["SPY"].loc[pd.Timestamp(today)], C["QQQ"].loc[pd.Timestamp(today)]
    book["equity"] = [e for e in book["equity"] if e["d"] != today] + [{"d": today, "equity": round(eq, 2), "cash": round(book["cash"], 2),
                                                                         "spy": round(float(spy), 2), "qqq": round(float(qqq), 2)}]
    book["lastClose"] = today
    book["orderLog"] = book.get("orderLog", [])[-120:]


# ----------------------------------------------------------------------------------------------- day book
def day_candidates(screen, insider=None, today=None, limit=20):
    """Today's most 'in play' stocks across the market (unusual volume x big move): tomorrow's day-trade candidates.
    Uses today's own daily bars, so it does not depend on the morning screener being fresh."""
    pool = {d["s"]: d for d in screen if d.get("liquid") and (d.get("p") or 0) >= 10 and (d.get("dv") or 0) >= 50}
    bars = sources.yahoo_download(list(pool), period="3mo", fields=("Open", "High", "Low", "Close", "Volume"), log=log)
    if bars.get("Close") is None or bars["Close"].empty:
        return []
    bars = fill_from_intraday(bars)
    C = bars["Close"]
    session = C.dropna(how="all").index[-1]
    if today and common.iso(session) != today:
        log(f"day-trade candidates: Yahoo's latest session is {common.iso(session)}, not {today}; no plan tonight")
        return []
    rows = []
    for s, info in pool.items():
        if s not in C:
            continue
        try:
            c = C[s].dropna()
            o, h, l, v = (bars[k][s].reindex(c.index) for k in ("Open", "High", "Low", "Volume"))
        except KeyError:
            continue
        if len(c) < 25 or c.index[-1] != session:
            continue
        prev, last = float(c.iloc[-2]), float(c.iloc[-1])
        avg_v = float(v.iloc[-21:-1].mean())
        if not prev or not avg_v or pd.isna(avg_v) or pd.isna(v.iloc[-1]):
            continue
        a = float(atr_series(h, l, c).iloc[-1])
        rel = float(v.iloc[-1]) / avg_v
        r1d = (last / prev - 1) * 100
        gap = (float(o.iloc[-1]) / prev - 1) * 100
        rows.append({"s": s, "name": info.get("n"), "sec": info.get("sec"), "close": round(last, 2), "atr": round(a, 4),
                     "atrPct": round(a / last * 100, 2), "r1d": round(r1d, 2), "r1w": round((last / float(c.iloc[-6]) - 1) * 100, 2),
                     "gapToday": round(gap, 2), "relVol": round(rel, 2), "dollarVolM": round(last * float(v.iloc[-1]) / 1e6, 1),
                     "score": round(rel * (abs(r1d) + 0.5) + abs(gap) / 2, 1)})
    rows.sort(key=lambda r: -r["score"])
    rows = rows[:limit]
    for r in rows:
        r["insider"] = ins_brief((insider or {}).get(r["s"]))
    return rows


def make_plan(st, cands, session, llm_day):
    """Fix the day-trade list for `session`. llm_day = Claude's picks, or None when Claude did not answer."""
    rows = [{**{k: r.get(k) for k in ("s", "name", "sec", "atr", "atrPct", "r1d", "r1w", "gapToday", "relVol", "dollarVolM", "score", "insider")},
             "prevClose": r["close"], "pre": None, "preGap": None, "bias": "both", "note": "", "picked": False} for r in cands]
    if llm_day is not None:
        picks = {x["symbol"].upper(): x for x in llm_day}
        for r in rows:
            x = picks.get(r["s"])
            if x:
                r["note"] = x["note"]
                if x["bias"] != "skip":
                    r.update(bias=x["bias"], picked=True)
        by = "claude"
    else:
        for r in rows[:DAY["tickers"]]:
            r["picked"] = True
        by = "rules"
    picked = [r for r in rows if r["picked"]][:DAY["tickers"]]
    keep = {r["s"] for r in picked}
    st["day"]["plan"] = {"date": session, "madeAt": common.utc_now_iso(), "by": by, "tickers": picked,
                         "watchedButSkipped": [r["s"] for r in rows if r["s"] not in keep]}
    return picked


def premarket(syms):
    """Latest pre-market price per symbol for today (None where Yahoo has none)."""
    import yfinance as yf
    out = {s: None for s in syms}
    today = common.now_et().date()
    try:
        df = yf.download(syms, period="2d", interval="1m", prepost=True, progress=False, group_by="ticker", auto_adjust=False, threads=True)
        if df is None or df.empty:
            return out
        idx = df.index.tz_convert("America/New_York") if df.index.tz is not None else df.index
        df = df[idx.date == today]
        for s in syms:
            try:
                x = (df[s] if len(syms) > 1 else df)["Close"].dropna()
                out[s] = round(float(x.iloc[-1]), 4) if len(x) else None
            except KeyError:
                pass
    except Exception as e:  # noqa: BLE001
        log(f"pre-market quotes failed: {e}")
    return out


def vwap(df):
    tp = (df["High"] + df["Low"] + df["Close"]) / 3
    return (tp * df["Volume"]).cumsum() / df["Volume"].cumsum().replace(0, np.nan)


def read_90(b, v, q, qv, atr, P=DAY):
    """Direction read from the observation window (bars that closed before P['observeUntil'], 9:30-11:00).
    Seven votes of +1 (long), -1 (short) or 0; a total of +/-readNeed or more is a read, anything less is neutral."""
    until = P["observeUntil"]
    t = b.index.strftime("%H:%M")
    m = t < until
    w, vw = b[m], v[m]
    if len(w) < 12 or not atr:
        return None
    px, op = float(w["Close"].iloc[-1]), float(w["Open"].iloc[0])
    vwe = float(vw.iloc[-1])
    hi, lo = float(w["High"].max()), float(w["Low"].min())
    pos = (px - lo) / (hi - lo) if hi > lo else 0.5
    held = float((w["Close"] > vw).mean())                          # share of 5-minute closes above VWAP
    slope = (vwe - float(vw.iloc[min(6, len(vw) - 1)])) / atr       # VWAP change since 10:00, in daily ranges
    qm = q.index.strftime("%H:%M") < until if len(q) else None
    qw = q[qm] if len(q) else q
    if len(qw):
        q_chg = (float(qw["Close"].iloc[-1]) / float(qw["Open"].iloc[0]) - 1) * 100
        q_vote = 1 if float(qw["Close"].iloc[-1]) > float(qv[qm].iloc[-1]) else -1
    else:
        q_chg, q_vote = 0.0, 0
    chg = (px / op - 1) * 100
    rs = (chg - q_chg) / (atr / px * 100)                           # move vs QQQ since the open, in daily ranges
    upv = float(w["Volume"][w["Close"] > w["Open"]].sum())
    dnv = float(w["Volume"][w["Close"] < w["Open"]].sum())
    udv = upv / dnv if dnv else 2.0
    s3 = lambda x, a, b_: 1 if x >= a else -1 if x <= b_ else 0
    votes = {"vwap": 1 if px > vwe else -1, "held": s3(held, 0.7, 0.3), "slope": s3(slope, 0.1, -0.1),
             "range": s3(pos, 0.65, 0.35), "vsQQQ": s3(rs, 0.2, -0.2), "volume": s3(udv, 1.3, 1 / 1.3), "market": q_vote}
    score = sum(votes.values())
    need = P["readNeed"]
    return {"read": "long" if score >= need else "short" if score <= -need else "neutral", "score": score, "votes": votes,
            "px": round(px, 4), "vwap": round(vwe, 4), "hi": round(hi, 4), "lo": round(lo, 4), "pos": round(pos, 2),
            "held": round(held, 2), "slope": round(slope, 2), "rs": round(rs, 2), "udv": round(udv, 2), "chg": round(chg, 2)}


def day_session(day, q, tickers, equity0, P=DAY):
    """One session of the day book. 9:30-11:00: watch only and score each ticker's direction. After 11:00: trade only in
    the direction of that read (and of the evening bias), at most one trade per stock. Every decision uses only bars
    that had already closed. Returns (trades, reads, number of signals)."""
    until, slip = P["observeUntil"], P["slippage"]
    qv = vwap(q) if len(q) else q
    risk_amt = equity0 * P["riskPct"] / 100
    signals, reads = [], []
    for t in tickers:
        if t.get("bias") == "skip":
            continue
        s = t["s"]
        if s not in day.columns.get_level_values(0):
            continue
        b = day[s].dropna(how="all")
        if len(b) < 40:
            continue
        v = vwap(b)
        atr = t["atr"]
        r = read_90(b, v, q, qv, atr, P)
        if not r:
            continue
        times = b.index.strftime("%H:%M")
        last = b[times <= P["exitBy"]]
        after = (float(last["Close"].iloc[-1]) / r["px"] - 1) * 100
        rec = {"s": s, "bias": t.get("bias", "both"), **r, "after": round(after, 2), "afterAtr": round(after / (atr / r["px"] * 100), 2),
               "right": None if r["read"] == "neutral" else (after > 0) == (r["read"] == "long"), "traded": None}
        reads.append(rec)
        side = r["read"] if r["read"] != "neutral" and t.get("bias", "both") in ("both", r["read"]) else None
        if not side:
            rec["traded"] = "no read" if r["read"] == "neutral" else f"read {r['read']}, bias {t.get('bias')}"
            continue
        sign = 1 if side == "long" else -1
        edge, mid = (r["hi"] if sign > 0 else r["lo"]), (r["hi"] + r["lo"]) / 2
        for i in range(3, len(b)):
            tm = times[i]
            if tm < until:
                continue
            if tm > P["lastEntry"]:
                break
            cl, op_, h_, l_ = (float(b[k].iloc[i]) for k in ("Close", "Open", "High", "Low"))
            vw = float(v.iloc[i])
            sig = None
            if sign * (cl - edge) > 0 and sign * (cl - vw) > 0:
                # breaks out of the 90-minute range in the read's direction: stop beyond VWAP or the range middle
                sig = ("range90", (min(vw, mid) if sign > 0 else max(vw, mid)) - sign * 0.1 * atr)
            elif (all(sign * (float(b["Close"].iloc[j]) - float(v.iloc[j])) > 0 for j in range(i - 3, i))
                  and ((sign > 0 and l_ <= vw + 0.1 * atr) or (sign < 0 and h_ >= vw - 0.1 * atr))
                  and sign * (cl - vw) > 0 and sign * (cl - op_) > 0):
                # trend intact, dips to VWAP and closes back on the trend side: stop beyond the dip
                sig = ("pullback", (l_ if sign > 0 else h_) - sign * 0.25 * atr)
            if sig:
                d = min(max(sign * (cl - sig[1]), P["minStopAtr"] * atr), P["maxStopAtr"] * atr)
                signals.append((b.index[i], s, sig[0], side, i, cl, d, rec))
                break
        if not any(x[1] == s for x in signals):
            rec["traded"] = "no entry signal"
    signals.sort(key=lambda x: x[0])
    trades = []
    for ts, s, strat, side, i, px, d, rec in signals[:P["maxTrades"]]:
        b = day[s].dropna(how="all")
        sign = 1 if side == "long" else -1
        entry = px * (1 + sign * slip)
        stop, back = entry - sign * d, entry - sign * P["backstop"] * d
        target = entry + sign * P["target"] * d if P.get("target") else None
        shares = math.floor(min(risk_amt / d, equity0 * P["maxPositionPct"] / 100 / entry))
        if shares < 1:
            continue
        exit_px = exit_t = why = None
        for j in range(i + 1, len(b)):
            hi_, lo_, op, cl = (float(b[k].iloc[j]) for k in ("High", "Low", "Open", "Close"))
            tm = b.index[j].strftime("%H:%M")
            if (sign > 0 and lo_ <= back) or (sign < 0 and hi_ >= back):
                exit_px, why = (min(op, back) if sign > 0 else max(op, back)), "hard stop"
            elif target is not None and ((sign > 0 and hi_ >= target) or (sign < 0 and lo_ <= target)):
                exit_px, why = target, f"target ({P['target']:g}R)"
            elif P["closeStops"] and sign * (cl - stop) <= 0:
                exit_px, why = cl, "stop (5-min close)"
            elif not P["closeStops"] and ((sign > 0 and lo_ <= stop) or (sign < 0 and hi_ >= stop)):
                exit_px, why = (min(op, stop) if sign > 0 else max(op, stop)), "stop"
            elif tm >= P["exitBy"]:
                exit_px, why = cl, "end of day"
            if exit_px is not None:
                exit_t = tm
                break
        if exit_px is None:
            exit_px, exit_t, why = float(b["Close"].iloc[-1]), b.index[-1].strftime("%H:%M"), "end of day"
        fill = exit_px * (1 - sign * slip)
        pnl = sign * (fill - entry) * shares
        rec["traded"] = strat
        trades.append({"s": s, "strategy": strat, "side": side, "entryTime": ts.strftime("%H:%M"), "entry": round(entry, 4),
                       "stop": round(stop, 4), "hardStop": round(back, 4), "target": round(target, 4) if target else None,
                       "shares": shares, "exitTime": exit_t, "exit": round(fill, 4), "pnl": round(pnl, 2),
                       "pnlPct": round(sign * (fill / entry - 1) * 100, 2), "r": round(pnl / (d * shares), 2), "reason": why,
                       "readScore": rec["score"]})
    for x in signals[P["maxTrades"]:]:
        x[7]["traded"] = "daily trade limit"
    return trades, reads, len(signals)


def replay_day(st, date, events):
    """Run the plan fixed before the open against the day's 5-minute bars (no hindsight)."""
    import yfinance as yf
    book = st["day"]
    plan = book.get("plan")
    if not plan or plan["date"] != date or book.get("lastReplay") == date:
        return
    active = [t for t in plan["tickers"] if t.get("bias") != "skip"]
    if not active:
        book["lastReplay"] = date
        book["days"] = (book["days"] + [{"date": date, "trades": 0, "pnl": 0.0, "signals": 0, "note": "every ticker skipped"}])[-260:]
        return
    syms = [t["s"] for t in active]
    df = yf.download(syms + ["QQQ"], period="5d", interval="5m", prepost=False, progress=False, group_by="ticker", auto_adjust=False, threads=True)
    if df is None or df.empty:
        log("no intraday bars")
        return
    idx = df.index.tz_convert("America/New_York") if df.index.tz is not None else df.index
    df.index = idx
    day = df[df.index.date == dt.date.fromisoformat(date)]
    if day.empty:
        book["lastReplay"] = date
        book["days"] = (book["days"] + [{"date": date, "trades": 0, "pnl": 0.0, "signals": 0, "note": "market closed or no data"}])[-260:]
        return
    q = day["QQQ"].dropna(how="all")
    equity0 = book["equity"]
    trades, reads, n_sig = day_session(day, q, active, equity0)
    for t in trades:
        t["date"] = date
    pnl = sum(t["pnl"] for t in trades)
    book["equity"] = round(equity0 + pnl, 2)
    book["trades"] = (book["trades"] + trades)[-400:]
    book["reads"] = (book.get("reads", []) + [{"date": date, **r} for r in reads])[-800:]
    book["equityCurve"] = [e for e in book["equityCurve"] if e["d"] != date] + [{"d": date, "equity": book["equity"]}]
    book["days"] = (book["days"] + [{"date": date, "trades": len(trades), "pnl": round(pnl, 2), "signals": n_sig}])[-260:]
    book["lastReplay"] = date
    calls = [r for r in reads if r["read"] != "neutral"]
    events.append(f"Day book: 90-minute reads {sum(r['read'] == 'long' for r in calls)} long, {sum(r['read'] == 'short' for r in calls)} short, "
                  f"{len(reads) - len(calls)} neutral ({sum(1 for r in calls if r['right'])} of {len(calls)} right by the close); "
                  f"{len(trades)} trades, {pnl / equity0 * 100:+.2f}%")
    for t in trades:
        events.append(f"  {t['strategy']} {t['side']} {t['s']} {t['entryTime']}-{t['exitTime']}: {t['r']:+.2f}R ({t['reason']})")


# ----------------------------------------------------------------------------------------------- runs
def next_session(day):
    return str(np.busday_offset(np.datetime64(day), 1, roll="forward"))


def run_close(st):
    screen = (common.read_json(SCREEN, {}) or {}).get("stocks", [])
    screen_by = {d["s"]: d for d in screen}
    ins = common.read_json(INSIDER, {}) or {}
    insider = insider_view(ins)
    regime = risk_state()
    syms = universe(screen, ins, st)
    log(f"swing universe: {len(syms)} stocks")
    bars = sources.yahoo_download(syms + ["SPY", "QQQ"], period="2y", fields=("Open", "High", "Low", "Close", "Volume"), log=log)
    bars = fill_from_intraday(bars)
    C = bars["Close"]
    if pd.isna(C["SPY"].iloc[-1]):
        log(f"Yahoo has no SPY close for {common.iso(C.index[-1])} yet: stopping without changes (try again later)")
        return "retry"
    today = common.iso(C["SPY"].dropna().index[-1])
    if not common.session_is_final(dt.date.fromisoformat(today)):
        log(f"the {today} session has not closed yet (final from 4:15pm ET): stopping without changes (try again later)")
        return "retry"
    book = st["swing"]
    events = []
    if book.get("lastClose") == today:
        log(f"swing book already updated for {today}")
    else:
        spy = C["SPY"]
        fb = {}
        for s in syms:
            if s not in C:
                continue
            try:
                f = feats(s, *(bars[k][s] for k in ("Open", "High", "Low", "Close", "Volume")), spy)
            except Exception as e:  # noqa: BLE001
                log(f"  {s}: {e}")
                continue
            if f and f["date"] == today:
                fb[s] = f
        log(f"indicators for {len(fb)} stocks")
        swing_close(st, bars, fb, insider, screen_by, regime, today, events)
    try:
        replay_day(st, today, events)
    except Exception as e:  # noqa: BLE001
        log(f"day replay failed: {e}")
        events.append(f"Day replay failed: {e}")
    for e in events:
        log(e)

    llm = st.setdefault("llm", {})
    proposed = [o for o in book["pending"] if o["status"] == "proposed"]
    if llm.get("eveningSession") == today and not proposed:
        log("Claude already reviewed this session")
        st["runs"] = (st["runs"] + [{"at": common.utc_now_iso(), "mode": "close", "session": today, "events": len(events)}])[-60:]
        return

    nxt = next_session(today)
    cands = []
    try:
        cands = day_candidates(screen, insider, today)
        log(f"day-trade candidates for {nxt}: {', '.join(r['s'] for r in cands[:10])}")
    except Exception as e:  # noqa: BLE001
        log(f"day-trade candidates failed: {e}")
    earn = {}
    try:
        earn = sources.earnings_dates([o["s"] for o in proposed] + [p["s"] for p in book["positions"]]) or {}
    except Exception as e:  # noqa: BLE001
        log(f"earnings dates failed: {e}")
    today_trades = [t for t in st["day"]["trades"] if t["date"] == today]
    payload = {
        "session": today, "nextSession": nxt, "marketRegime": regime,
        "insiderMarket30d": (ins.get("totals") or {}).get("d30"),
        "todaysEvents": events,
        "swingBook": {"start": SWING["start"], "equity": book["equity"][-1] if book["equity"] else None,
                      "rules": {k: SWING[k] for k in ("riskPct", "atrStop", "trailAtr", "minHold", "noProgressDays", "maxHold")},
                      "closedTrades": len(book["closed"])},
        "openPositions": [{**{k: p.get(k) for k in ("s", "side", "setup", "opened", "entry", "stop", "last", "r", "days", "thesis", "invalidation", "exitNext",
                                                     "insider", "insiderAtEntry", "insiderAlert")},
                           "nextEarnings": earn.get(p["s"])} for p in book["positions"]],
        "proposedOrders": [{**{k: o.get(k) for k in ("s", "name", "side", "setup", "score", "avg3", "notes", "evidence", "sector", "insider")},
                            "nextEarnings": earn.get(o["s"])} for o in proposed],
        "biggestInsiderBuys30d": [{k: u.get(k) for k in ("s", "n", "date", "who", "title", "value", "score")} for u in sorted(
            [u for u in ins.get("unusual", []) if u["type"] == "P" and u["role"] != "owner" and (u.get("mc") or 0) >= 1000], key=lambda u: -u["score"])[:10]],
        "dayBook": {"start": DAY["start"], "equity": st["day"]["equity"],
                    "todaysTrades": [{k: t[k] for k in ("s", "strategy", "side", "entryTime", "exitTime", "r", "reason")} for t in today_trades]},
        "dayTradeCandidates": [{k: r.get(k) for k in ("s", "name", "sec", "close", "r1d", "r1w", "gapToday", "relVol", "atrPct", "dollarVolM", "insider")} for r in cands],
    }
    out, err = ask_claude(SYSTEM_EVENING, payload, SCHEMA_EVENING, effort="high")
    by = "claude" if out else f"rules ({err})"
    log(f"evening review by {by}")
    dec = {x["symbol"].upper(): x for x in (out or {}).get("swing", [])}
    now = common.utc_now_iso()
    for o in proposed:
        x = dec.get(o["s"])
        if x:
            o.update(status="approved" if x["decision"] == "approve" else "skipped", approvedBy="claude", thesis=x["thesis"],
                     invalidation=x["invalidation"], conviction=x["conviction"], reviewedAt=now)
            if x["decision"] == "skip":
                o["skipReason"] = f"Claude: {x['thesis']}"
        else:
            o.update(status="approved", approvedBy="rules", thesis="; ".join(o.get("notes") or []), reviewedAt=now)
    for x in (out or {}).get("exits", []):
        p = next((p for p in book["positions"] if p["s"] == x["symbol"].upper()), None)
        if p and not p.get("exitNext"):
            p["exitNext"], p["exitFlagged"] = f"Claude: {x['reason']}", today
    if cands:
        make_plan(st, cands, nxt, out["day"] if out else None)
    if out:
        note(st, "close", out["journal"], "claude")
        note(st, "outlook", out["marketNote"], "claude")
    else:
        note(st, "close", "; ".join(events[:12]) if events else "Quiet session: no fills, stops or new orders.", by)
    llm.update(evening=now, eveningSession=today, eveningBy=by)
    st["runs"] = (st["runs"] + [{"at": now, "mode": "close", "session": today, "events": len(events), "by": by}])[-60:]


def run_morning(st):
    """Pre-market check. Only before 9:30 ET on a weekday: once the market is open nothing changes."""
    now_et = common.now_et()
    today = now_et.date().isoformat()
    book, plan = st["swing"], st["day"].get("plan") or {}
    llm = st.setdefault("llm", {})
    if now_et.weekday() >= 5 or now_et.time() >= dt.time(9, 30):
        log(f"{now_et:%a %H:%M} ET: the pre-market check only runs before the 9:30 open on a weekday")
        st["runs"] = (st["runs"] + [{"at": common.utc_now_iso(), "mode": "morning", "skipped": "outside the pre-market window"}])[-60:]
        return
    orders = [o for o in book["pending"] if o["status"] == "approved" and o["decided"] < today]
    tickers = plan.get("tickers", []) if plan.get("date") == today else []
    if not orders and not tickers and not book["positions"]:
        log("nothing to check this morning")
        return
    syms = list(dict.fromkeys([o["s"] for o in orders] + [p["s"] for p in book["positions"]] + [t["s"] for t in tickers] + ["SPY", "QQQ"]))
    pre = premarket(syms)
    ref = {"SPY": None, "QQQ": None}
    if book["equity"]:
        ref = {"SPY": book["equity"][-1].get("spy"), "QQQ": book["equity"][-1].get("qqq")}
    for t in tickers:
        t["pre"] = pre.get(t["s"])
        t["preGap"] = round((t["pre"] / t["prevClose"] - 1) * 100, 2) if t["pre"] and t.get("prevClose") else None
    for o in orders:
        o["pre"] = pre.get(o["s"])
        o["preGapAtr"] = round((o["pre"] - o["refClose"]) / o["atr"], 2) if o["pre"] and o.get("atr") else None
    if llm.get("morningSession") == today:
        log("pre-market quotes refreshed (Claude already checked this morning)")
        return
    payload = {
        "date": today, "timeET": f"{now_et:%H:%M}", "marketRegime": risk_state(),
        "indexPremarket": {k: {"pre": pre.get(k), "prevClose": ref[k],
                               "gapPct": round((pre[k] / ref[k] - 1) * 100, 2) if pre.get(k) and ref[k] else None} for k in ("SPY", "QQQ")},
        "swingOrders": [{k: o.get(k) for k in ("s", "side", "setup", "refClose", "atr", "pre", "preGapAtr", "thesis", "invalidation", "conviction", "insider")} for o in orders],
        "openPositions": [{**{k: p.get(k) for k in ("s", "side", "entry", "stop", "last", "r", "days", "thesis", "insiderAlert")}, "pre": pre.get(p["s"])} for p in book["positions"]],
        "dayList": [{k: t.get(k) for k in ("s", "name", "bias", "note", "prevClose", "r1d", "relVol", "atrPct", "pre", "preGap")} for t in tickers],
    }
    out, err = ask_claude(SYSTEM_PREMARKET, payload, SCHEMA_PREMARKET, effort="medium")
    by = "claude" if out else f"rules ({err})"
    log(f"pre-market check by {by}")
    stamp = common.utc_now_iso()
    if out:
        dec = {x["symbol"].upper(): x for x in out["swing"]}
        for o in orders:
            x = dec.get(o["s"])
            if not x:
                continue
            o["premarket"] = x["reason"]
            if x["decision"] == "cancel":
                o.update(status="skipped", skipReason=f"Claude, pre-market: {x['reason']}")
        for x in out["exits"]:
            p = next((p for p in book["positions"] if p["s"] == x["symbol"].upper()), None)
            if p and not p.get("exitNext"):
                p["exitNext"], p["exitFlagged"] = f"Claude, pre-market: {x['reason']}", book.get("lastClose") or "0000"
        biases = {x["symbol"].upper(): x for x in out["day"]}
        for t in tickers:
            x = biases.get(t["s"])
            if x:
                if x["bias"] != t["bias"]:
                    t["biasEvening"] = t["bias"]
                t["bias"], t["note"] = x["bias"], x["note"] or t.get("note", "")
        note(st, "premarket", out["marketNote"], "claude")
    if tickers:
        plan["checkedAt"], plan["checkedBy"] = stamp, by
    llm.update(morning=stamp, morningSession=today, morningBy=by)
    st["runs"] = (st["runs"] + [{"at": stamp, "mode": "morning", "by": by, "orders": len(orders)}])[-60:]


def run(mode="close"):
    st = load_state()
    st["rules"] = {"swing": SWING, "day": DAY}
    if mode == "morning":
        run_morning(st)
    elif run_close(st) == "retry":
        raise SystemExit(75)  # data not ready: nothing saved; the workflow waits and tries again
    st["updatedAt"] = common.utc_now_iso()
    common.write_json(STATE, st, compact=True)
    sw = st["swing"]
    log(f"saved: swing {len(sw['positions'])} open, {len(sw['pending'])} pending, {len(sw['watch'])} building, {len(sw['closed'])} closed; "
        f"day book {len(st['day']['trades'])} trades")
    return st
