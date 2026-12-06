"""Option legs attached to positions (the "option" object in data/positions.json).

For each leg: the price at purchase and now, implied volatility (IV), Greeks, what the option would be worth
at the stock's stop / take-profit target / after a big gap, and a daily history kept in data/shorts/options.json.

Yahoo gives today's chain (bid / ask / last / its own IV) and a daily trade-price history per contract, but no
Greeks and no IV history. So IV is backed out of prices here with Black-Scholes (a European-style
approximation: close enough for American puts that are not deep in the money), and a snapshot is stored every
run so the history builds up from the first run on.
"""
from __future__ import annotations

import datetime as dt
import math

import pandas as pd

from . import common

STORE = common.DATA / "shorts" / "options.json"


def log(msg):
    print(f"[options] {msg}", flush=True)


# ---- Black-Scholes ------------------------------------------------------------------------------

def _N(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _n(x):
    return math.exp(-x * x / 2) / math.sqrt(2 * math.pi)


def bs(kind, S, K, T, r, q, v):
    """Price and Greeks. T in years, r and q continuous rates, v = volatility (0.25 = 25%).
    theta = value lost per calendar day, vega = value change per 1 point of IV, both per share."""
    if T <= 0 or v <= 0:
        intrinsic = max(K - S, 0.0) if kind == "put" else max(S - K, 0.0)
        delta = (-1.0 if S < K else 0.0) if kind == "put" else (1.0 if S > K else 0.0)
        return {"price": intrinsic, "delta": delta, "gamma": 0.0, "theta": 0.0, "vega": 0.0, "d2": None}
    sq = v * math.sqrt(T)
    d1 = (math.log(S / K) + (r - q + v * v / 2) * T) / sq
    d2 = d1 - sq
    dq, dr = math.exp(-q * T), math.exp(-r * T)
    decay = -S * dq * _n(d1) * v / (2 * math.sqrt(T))
    if kind == "put":
        price = K * dr * _N(-d2) - S * dq * _N(-d1)
        delta = -dq * _N(-d1)
        theta = decay + r * K * dr * _N(-d2) - q * S * dq * _N(-d1)
    else:
        price = S * dq * _N(d1) - K * dr * _N(d2)
        delta = dq * _N(d1)
        theta = decay - r * K * dr * _N(d2) + q * S * dq * _N(d1)
    return {"price": price, "delta": delta, "gamma": dq * _n(d1) / (S * sq), "theta": theta / 365,
            "vega": S * dq * _n(d1) * math.sqrt(T) / 100, "d2": d2}


def implied_vol(kind, price, S, K, T, r, q):
    """Volatility that makes the model price equal `price` (bisection). None if no volatility can."""
    if not price or price <= 0 or T <= 0:
        return None
    lo, hi = 0.005, 5.0
    if bs(kind, S, K, T, r, q, lo)["price"] > price or bs(kind, S, K, T, r, q, hi)["price"] < price:
        return None
    for _ in range(70):
        mid = (lo + hi) / 2
        if bs(kind, S, K, T, r, q, mid)["price"] > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def stock_for_value(kind, value, S, K, T, r, q, v):
    """Stock price at which the option is worth `value` (same IV and time). None if out of reach."""
    lo, hi = S * 0.2, S * 5
    f = lambda s: bs(kind, s, K, T, r, q, v)["price"] - value  # noqa: E731
    if f(lo) * f(hi) > 0:
        return None
    for _ in range(70):
        mid = (lo + hi) / 2
        if (f(mid) > 0) == (f(lo) > 0):
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# ---- helpers ------------------------------------------------------------------------------------

def contract_symbol(sym, opt):
    exp = dt.date.fromisoformat(opt["expiry"])
    return f"{sym}{exp:%y%m%d}{'P' if opt.get('type', 'put') == 'put' else 'C'}{int(round(float(opt['strike']) * 1000)):08d}"


def years_left(expiry: str, at: dt.datetime) -> float:
    """Calendar time from `at` to the 4pm ET close on the expiry date, in years."""
    end = dt.datetime.combine(dt.date.fromisoformat(expiry), dt.time(16), tzinfo=common.ET)
    if at.tzinfo is None:
        at = at.replace(tzinfo=common.ET)
    return max(0.0, (end - at).total_seconds() / (365 * 86400))


def at_close(d) -> dt.datetime:
    d = d.date() if hasattr(d, "date") else d
    return dt.datetime.combine(d, dt.time(16), tzinfo=common.ET)


def dividend_yield(info) -> float:
    q = info.get("trailingAnnualDividendYield") or info.get("yield") or 0.0
    q = float(q)
    return q / 100 if q > 0.2 else q  # some Yahoo fields are in percent


_fetched = {}


def fetch(sym, opt):
    """Today's quote from the chain and the contract's daily trade history (memoized per run: the public and
    the private, sized view of a position analyze the same contract)."""
    key = contract_symbol(sym, opt)
    if key not in _fetched:
        _fetched[key] = _fetch(sym, opt)
    return _fetched[key]


def _fetch(sym, opt):
    import yfinance as yf

    kind, K = opt.get("type", "put"), float(opt["strike"])
    chain = yf.Ticker(sym).option_chain(opt["expiry"])
    tab = chain.puts if kind == "put" else chain.calls
    row = tab[(tab["strike"] - K).abs() < 1e-6]
    quote = None
    if not row.empty:
        r = row.iloc[0]
        num = lambda x: float(x) if pd.notna(x) else None  # noqa: E731
        quote = {"bid": num(r.bid), "ask": num(r.ask), "last": num(r.lastPrice), "yahooIv": num(r.impliedVolatility),
                 "volume": num(r.volume), "openInterest": num(r.openInterest),
                 "lastTrade": pd.Timestamp(r.lastTradeDate).tz_convert(common.ET).strftime("%Y-%m-%d %H:%M") if pd.notna(r.lastTradeDate) else None}
    h = yf.Ticker(contract_symbol(sym, opt)).history(period="2y", interval="1d", auto_adjust=False)
    hist = pd.Series(dtype=float)
    if h is not None and not h.empty:
        idx = pd.to_datetime(h.index)
        if idx.tz is not None:
            idx = idx.tz_localize(None)
        hist = pd.Series(h["Close"].values, index=idx.normalize()).dropna()
        hist = hist[h["Volume"].values > 0] if "Volume" in h else hist
    return quote, hist


# ---- one leg ------------------------------------------------------------------------------------

def analyze(p, cs, info, rate, store, asof, stop=None, target=None, jump=None):
    """Everything the card and table show for one option leg. Updates `store` (the daily history) in place."""
    sym, opt = p["symbol"], p["option"]
    kind, K, exp = opt.get("type", "put"), float(opt["strike"]), opt["expiry"]
    cs_sym = contract_symbol(sym, opt)
    q = dividend_yield(info)
    contracts = opt.get("contracts")
    quote, hist = fetch(sym, opt)
    bought = pd.Timestamp(opt.get("bought") or p["entryDate"])
    S = float(cs.iloc[-1])
    now = common.now_et()
    T = years_left(exp, now)
    rnd = common.rnd

    # Value now: the bid/ask midpoint when both sides are quoted (the last trade can be days old on thin LEAPS).
    bid, ask = (quote or {}).get("bid"), (quote or {}).get("ask")
    if bid and ask and ask >= bid > 0:
        value, value_src = (bid + ask) / 2, "mid"
    elif quote and quote.get("last"):
        value, value_src = quote["last"], "last trade"
    elif len(hist):
        value, value_src = float(hist.iloc[-1]), f"last trade {common.iso(hist.index[-1])}"
    else:
        return None

    # Premium: your fill if given, else the contract's closing trade on the purchase day (or the nearest trade).
    if opt.get("premiumPaid"):
        prem, prem_src, prem_date = float(opt["premiumPaid"]), "your fill", bought
        s_entry = float(p.get("entryPrice") or cs.loc[:bought].iloc[-1])
        t_entry = (bought + pd.Timedelta(hours=int(p["entryTime"][:2]), minutes=int(p["entryTime"][3:5]))
                   if p.get("entryTime") else bought + pd.Timedelta(hours=16)).to_pydatetime().replace(tzinfo=common.ET)
    else:
        if not len(hist):
            return None
        on_or_before = hist.loc[:bought]
        on_or_before = on_or_before[on_or_before.index >= bought - pd.Timedelta(days=5)]
        pick = on_or_before if len(on_or_before) else hist.loc[bought:]
        prem_date = pick.index[-1] if len(on_or_before) else pick.index[0]
        prem = float(hist.loc[prem_date])
        prem_src = f"estimated: the contract's closing trade on {common.iso(prem_date)}"
        s_entry = float(cs.loc[:prem_date].iloc[-1])
        t_entry = at_close(prem_date)

    iv = implied_vol(kind, value, S, K, T, rate, q) or (quote or {}).get("yahooIv")
    iv_entry = implied_vol(kind, prem, s_entry, K, years_left(exp, t_entry), rate, q)
    g = bs(kind, S, K, T, rate, q, iv) if iv else None
    mult = 100 * (contracts or 1)
    pnl_pct = (value / prem - 1) * 100

    # Realized volatility of the stock over the last 30 sessions (annualized), to compare with IV.
    rets = cs.pct_change().dropna().iloc[-30:]
    rv = float(rets.std() * math.sqrt(252)) if len(rets) > 5 else None

    def worth(s):
        return bs(kind, s, K, T, rate, q, iv)["price"] if iv and s else None

    v_stop, v_target = worth(stop), worth(target)
    v_gap = worth(S * (1 + jump)) if jump else None
    half_at = stock_for_value(kind, prem / 2, S, K, T, rate, q, iv) if iv and prem / 2 < value else None
    breakeven = K - prem if kind == "put" else K + prem

    # Daily history: stored snapshots (mid + IV) plus Yahoo's daily trade closes, from the purchase day on.
    rows = store.setdefault(cs_sym, {})
    for d, x in hist.items():
        key = common.iso(d)
        if key not in rows or rows[key].get("src") == "trade":
            rows[key] = {"close": rnd(x, 2), "src": "trade"}
    rows[asof] = {"value": rnd(value, 2), "bid": rnd(bid, 2), "ask": rnd(ask, 2), "last": rnd((quote or {}).get("last"), 2),
                  "iv": rnd(iv, 4), "stock": rnd(S, 2), "delta": rnd(g["delta"], 3) if g else None, "src": "snapshot"}
    series = []
    for key in sorted(k for k in rows if k >= common.iso(prem_date)):
        r = rows[key]
        val = r.get("value") if r.get("value") is not None else r.get("close")
        d = pd.Timestamp(key)
        s_d = float(cs.loc[:d].iloc[-1]) if len(cs.loc[:d]) else None
        iv_d = r.get("iv") or (implied_vol(kind, val, s_d, K, years_left(exp, at_close(d)), rate, q) if s_d and val else None)
        series.append([key, rnd(val, 2), rnd(s_d, 2), rnd(iv_d, 4)])

    spread_pct = (ask - bid) / value * 100 if bid and ask and value else None
    out = {
        "contract": cs_sym, "type": kind, "strike": K, "expiry": exp, "contracts": contracts,
        "daysLeft": (dt.date.fromisoformat(exp) - now.date()).days,
        "premium": rnd(prem, 2), "premiumSource": prem_src, "premiumDate": common.iso(prem_date),
        "value": rnd(value, 2), "valueSource": value_src, "bid": rnd(bid, 2), "ask": rnd(ask, 2),
        "last": rnd((quote or {}).get("last"), 2), "lastTrade": (quote or {}).get("lastTrade"),
        "volume": (quote or {}).get("volume"), "openInterest": (quote or {}).get("openInterest"),
        "spreadPct": rnd(spread_pct, 1),
        "pnlPct": rnd(pnl_pct, 2), "pnlDollars": rnd((value - prem) * mult, 0), "costDollars": rnd(prem * mult, 0),
        "iv": rnd(iv, 4), "ivAtPurchase": rnd(iv_entry, 4), "realizedVol30d": rnd(rv, 4),
        "delta": rnd(g["delta"], 3) if g else None, "gamma": rnd(g["gamma"], 5) if g else None,
        "thetaPerDay": rnd(g["theta"] * mult, 2) if g else None, "vegaPerPoint": rnd(g["vega"] * mult, 2) if g else None,
        "probItm": rnd(_N(-g["d2"]) * 100 if kind == "put" else _N(g["d2"]) * 100, 1) if g and g["d2"] is not None else None,
        "intrinsic": rnd(max(K - S, 0) if kind == "put" else max(S - K, 0), 2),
        "breakeven": rnd(breakeven, 2), "stock": rnd(S, 2),
        "atStop": rnd(v_stop, 2), "atTarget": rnd(v_target, 2), "afterGap": rnd(v_gap, 2), "halfPremiumAt": rnd(half_at, 2),
        "rate": rnd(rate, 4), "dividendYield": rnd(q, 4), "series": series,
    }
    out["checks"] = checks(sym, out, stop, target, jump)
    return out


def checks(sym, o, stop, target, jump):
    """Option-specific checklist. Statuses: ok / warn / info (same icons as the stock checklist)."""
    out = []

    def add(name, status, detail):
        out.append({"name": name, "status": status, "detail": detail})

    prem, val = o["premium"], o["value"]
    per = "per contract" if not o["contracts"] else f"for {o['contracts']} contracts"
    # What the stock stop means for the put.
    if stop and o["atStop"] is not None:
        loss_stop = (o["atStop"] / prem - 1) * 100
        if o["pnlPct"] >= 0:
            add("Your stop, in put terms", "ok", f"In profit {o['pnlPct']:+.1f}%. If {sym} closes at the ${stop:.2f} stop, the put would be "
                                                  f"worth about ${o['atStop']:.2f} ({loss_stop:+.0f}% vs the ${prem:.2f} you paid, if IV is unchanged)")
        else:
            used = (-o["pnlPct"]) / (-loss_stop) * 100 if loss_stop < 0 else 100
            add("Your stop, in put terms", "warn" if used >= 40 else "info",
                f"Down {-o['pnlPct']:.1f}%; at the ${stop:.2f} stop the put would be worth about ${o['atStop']:.2f} ({loss_stop:+.0f}%): "
                f"{used:.0f}% of that loss already taken")
    if target and o["atTarget"] is not None:
        add("At your take-profit", "info", f"At the ${target:.2f} take-profit level, the put would be worth about ${o['atTarget']:.2f} "
                                      f"({(o['atTarget'] / prem - 1) * 100:+.0f}% vs what you paid)")
    if o["halfPremiumAt"]:
        add("Half-premium level", "info", f"The put is worth half what you paid (${prem / 2:.2f}) if {sym} rises to about ${o['halfPremiumAt']:.2f} "
                                          f"({(o['halfPremiumAt'] / o['stock'] - 1) * 100:+.1f}% from here). Many option traders cut a long put there")
    elif o["pnlPct"] <= -50:
        add("Half-premium level", "warn", f"Already down {-o['pnlPct']:.0f}%: more than half the premium is gone")
    # Max loss replaces the stock card's gap risk: a long put can't lose more than it cost.
    gap = (f" A +{jump * 100:.0f}% one-day jump from here would cut it to about ${o['afterGap']:.2f}." if jump and o["afterGap"] is not None else "")
    # Without your contract count (the public page) dollar totals mean nothing: keep these checks to per-share prices and %.
    cost = f" (${o['costDollars']:,.0f} {per})" if o["contracts"] else ""
    add("Most you can lose", "info", f"The ${prem:.2f} premium{cost}, even if {sym} gaps up overnight.{gap}")
    # Time decay.
    if o["thetaPerDay"] is not None:
        pct_day = -o["thetaPerDay"] / (val * 100 * (o["contracts"] or 1)) * 100
        msg = (f"Loses about ${-o['thetaPerDay']:.2f}/day {per} to time ({pct_day:.2f}% of its value), {o['daysLeft']} days left" if o["contracts"]
               else f"Loses about {pct_day:.2f}% of its value per day to time, {o['daysLeft']} days left")
        if o["daysLeft"] <= 60:
            add("Time decay", "warn", msg + ": decay speeds up in the last two months, so roll it out or close it")
        elif pct_day >= 1:
            add("Time decay", "warn", msg + ": fast decay for its price")
        else:
            add("Time decay", "ok" if o["daysLeft"] > 180 else "info", msg)
    # Implied volatility: a long put gains when IV rises and loses when it falls (vega).
    if o["iv"] and o["ivAtPurchase"]:
        d = (o["iv"] - o["ivAtPurchase"]) * 100
        rv = f"; the stock's own moves over 30 days annualize to {o['realizedVol30d'] * 100:.0f}%" if o["realizedVol30d"] else ""
        vega_pct = o["vegaPerPoint"] / (val * 100 * (o["contracts"] or 1)) * 100 if o["vegaPerPoint"] else None
        vega = ("" if not o["vegaPerPoint"] else f" Each IV point is worth about ${o['vegaPerPoint']:.0f} {per}." if o["contracts"]
                else f" Each IV point moves its value about {vega_pct:.1f}%.")
        if d <= -3:
            add("Implied volatility", "warn", f"IV fell from {o['ivAtPurchase'] * 100:.1f}% to {o['iv'] * 100:.1f}% since you bought: cheaper options "
                                              f"hurt the put even if {sym} doesn't move{rv}.{vega}")
        elif d >= 3:
            add("Implied volatility", "ok", f"IV rose from {o['ivAtPurchase'] * 100:.1f}% to {o['iv'] * 100:.1f}% since you bought, adding value{rv}.{vega}")
        else:
            add("Implied volatility", "info", f"IV {o['iv'] * 100:.1f}% (was {o['ivAtPurchase'] * 100:.1f}% at purchase){rv}.{vega}")
    # Liquidity.
    if o["spreadPct"] is not None:
        stale = f" Last trade {o['lastTrade']}." if o["lastTrade"] else ""
        if o["spreadPct"] > 10:
            add("Bid-ask spread", "warn", f"Wide: ${o['bid']:.2f} bid / ${o['ask']:.2f} ask ({o['spreadPct']:.0f}% of the mid). Selling at the bid would cost "
                                          f"{(1 - o['bid'] / val) * 100:.0f}% vs the mid, so use a limit order near the mid.{stale}")
        else:
            add("Bid-ask spread", "ok", f"${o['bid']:.2f} bid / ${o['ask']:.2f} ask ({o['spreadPct']:.1f}% of the mid).{stale}")
    if o["delta"] is not None:
        add("Exposure", "info", f"Delta {o['delta']:+.2f}: moves like being short about {abs(o['delta']) * 100 * (o['contracts'] or 1):.0f} shares of {sym} right now. "
                                f"Profitable at expiry below ${o['breakeven']:.2f} ({(o['breakeven'] / o['stock'] - 1) * 100:+.1f}% from here); "
                                f"the market prices a {o['probItm']:.0f}% chance it finishes in the money")
    return out


def load_store():
    return (common.read_json(STORE, {}) or {}).get("contracts", {})


def save_store(store):
    common.write_json(STORE, {"updatedAt": common.utc_now_iso(), "contracts": store}, compact=True)
