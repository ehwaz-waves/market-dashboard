"""Massive (formerly Polygon.io) market data: a thin REST client plus a key check.

Massive covers US stocks (every exchange, dark pools, OTC), options (OPRA), 10,000+ indices, CME futures,
forex and crypto. Docs: https://massive.com/docs (index for AI tools: https://massive.com/docs/llms.txt).

Standard library + requests only, like the rest of the pipeline. The official `massive` package needs
Python 3.10+, and the local .venv is 3.9.

Put a key from https://massive.com/dashboard/keys in MASSIVE_API_KEY, then see what it can reach:

  .venv/bin/python -m pipeline massive
"""
from __future__ import annotations

import datetime as dt
import os
import time

from . import common

BASE = "https://api.massive.com"
KEYS_URL = "https://massive.com/dashboard/keys"


class MassiveError(RuntimeError):
    """An API call that did not return data. `status` is the HTTP code (None for a network error)."""

    def __init__(self, status: int | None, message: str, path: str):
        self.status, self.message, self.path = status, message, path
        super().__init__(f"Massive {path}: {status or 'no response'} {message}")

    @property
    def not_on_plan(self) -> bool:
        return self.status == 403

    @property
    def bad_key(self) -> bool:
        return self.status == 401


def api_key() -> str:
    return os.environ.get("MASSIVE_API_KEY", "").strip()


def _message(r) -> str:
    try:
        body = r.json()
    except ValueError:
        return r.text[:200]
    return body.get("message") or body.get("error") or body.get("status") or ""


def get(path: str, params: dict | None = None, *, timeout: float = 30, tries: int = 4) -> dict:
    """GET one endpoint and return its JSON. `path` is like /v2/aggs/ticker/QQQ/prev, or a full next_url.

    The key goes in the Authorization header, so it never shows up in URLs, logs or errors. A 429 (too many
    calls a minute, common on free keys) waits 15 s, 30 s, then 45 s before trying again."""
    import requests

    key = api_key()
    if not key:
        raise MassiveError(None, f"MASSIVE_API_KEY is not set (get a key at {KEYS_URL})", path)
    url = path if path.startswith("http") else BASE + path
    session = common._requests_session()
    for attempt in range(tries):
        last = attempt == tries - 1
        try:
            r = session.get(url, params=params, headers={"Authorization": f"Bearer {key}"}, timeout=timeout)
        except requests.RequestException as e:
            if last:
                raise MassiveError(None, f"{type(e).__name__}: {e}", path) from e
            time.sleep(5 * (attempt + 1))
            continue
        if r.status_code == 200:
            return r.json()
        if not last and (r.status_code == 429 or r.status_code >= 500):
            time.sleep((15 if r.status_code == 429 else 5) * (attempt + 1))
            continue
        raise MassiveError(r.status_code, _message(r), path)
    raise AssertionError("unreachable")


def paged(path: str, params: dict | None = None, *, max_pages: int | None = None):
    """Yield every item of `results`, following next_url from page to page."""
    data, pages = get(path, params), 1
    while True:
        yield from data.get("results") or []
        nxt = data.get("next_url")
        if not nxt or (max_pages and pages >= max_pages):
            return
        data, pages = get(nxt), pages + 1


def _iso(d) -> str:
    """A date, datetime or "YYYY-MM-DD" string as "YYYY-MM-DD"."""
    return d if isinstance(d, str) else common.iso(d)


def _session_date(t_ms: int) -> dt.date:
    """The trading day a daily bar belongs to. Since Dec 6, 2026 Massive's stock day opens with the 9 PM ET
    overnight session the evening before, so a daily bar is stamped 9 PM ET on the previous calendar day
    (older bars: midnight ET). A stamp in the evening therefore means the next day's session."""
    t = dt.datetime.fromtimestamp(t_ms / 1000, common.ET)
    return t.date() + dt.timedelta(days=1 if t.hour >= 18 else 0)


def _bar(b: dict) -> dict:
    """A daily bar (not intraday: the date rule in _session_date only holds for whole days)."""
    return {
        "date": common.iso(_session_date(b["t"])),
        "open": b.get("o"), "high": b.get("h"), "low": b.get("l"), "close": b.get("c"),
        "volume": b.get("v"), "vwap": b.get("vw"), "trades": b.get("n"),
    }


def daily_bars(ticker: str, start, end, *, adjusted: bool = True) -> list[dict]:
    """Daily OHLCV, oldest first. adjusted=True means split-adjusted only: unlike Yahoo's auto_adjust,
    Massive does not fold dividends into past prices."""
    path = f"/v2/aggs/ticker/{ticker}/range/1/day/{_iso(start)}/{_iso(end)}"
    params = {"adjusted": str(adjusted).lower(), "sort": "asc", "limit": 50000}
    return [_bar(b) for b in paged(path, params)]


def previous_bar(ticker: str) -> dict | None:
    rows = get(f"/v2/aggs/ticker/{ticker}/prev", {"adjusted": "true"}).get("results") or []
    return _bar(rows[0]) if rows else None


def grouped_daily(day) -> list[dict]:
    """One session's bar for every US stock, in a single call. Each row gets a `ticker`."""
    data = get(f"/v2/aggs/grouped/locale/us/market/stocks/{_iso(day)}", {"adjusted": "true"})
    return [{"ticker": b.get("T"), **_bar(b)} for b in data.get("results") or []]


def option_root(contract: str) -> str:
    """The root of an option ticker: O:QQQ270108P00640000 -> QQQ (the last 15 characters are
    expiry YYMMDD, C/P and strike x 1000)."""
    return contract.removeprefix("O:")[:-15]


def option_chain(underlying: str, params: dict | None = None, *, max_pages: int | None = 1,
                 standard_only: bool = True) -> list[dict]:
    """Snapshot of an underlying's options: details, IV, Greeks, open interest, last trade (and last quote
    if the plan includes quotes). Filter with params such as {"expiration_date.gte": "2027-01-15",
    "strike_price.lte": 600, "contract_type": "put", "limit": 250}.

    standard_only drops series whose root is not the underlying itself, such as QQQ's European-style
    B1QQQ contracts, which sort first and would otherwise fill the first page."""
    rows = paged(f"/v3/snapshot/options/{underlying}", params, max_pages=max_pages)
    return [r for r in rows if not standard_only
            or option_root((r.get("details") or {}).get("ticker", "")) == underlying.upper()]


# ---------------------------------------------------------------- key check

def _row(n: int, name: str, status: str, detail: str) -> None:
    print(f"  {n}. {name:<26} {status:<12} {detail}")


def _check(n: int, name: str, fn) -> object:
    """Run one check, print one line, and return fn's result (None if it failed)."""
    try:
        result, detail = fn()
    except MassiveError as e:
        status = "BAD KEY" if e.bad_key else "NOT ON PLAN" if e.not_on_plan else "FAILED"
        _row(n, name, status, e.message or f"HTTP {e.status}")
        return None
    except Exception as e:  # noqa: BLE001 - report it and go on to the next check
        _row(n, name, "FAILED", f"{type(e).__name__}: {e}")
        return None
    _row(n, name, "OK", detail)
    return result


def _compare_with_yahoo(bars: list[dict]) -> str:
    stored = common.read_json(common.DATA / "history" / "qqq.json", {}) or {}
    yahoo = {r["date"]: r["close"] for r in stored.get("rows") or [] if r.get("close")}
    gaps = [abs(b["close"] / yahoo[b["date"]] - 1) * 100 for b in bars if b["date"] in yahoo and b["close"]]
    if not gaps:
        return "no overlapping days in data/history/qqq.json to compare"
    close = sum(g <= 0.25 for g in gaps)
    return (f"{close} of {len(gaps)} closes within 0.25% of data/history/qqq.json (Yahoo); "
            f"largest gap {max(gaps):.2f}%")


def run() -> int:
    print("Massive key check")
    if not api_key():
        print(f"  MASSIVE_API_KEY is not set. Get a key at {KEYS_URL}, then:\n"
              f"    export MASSIVE_API_KEY=...   (or add it to your shell profile)")
        return 1

    def status():
        s = get("/v1/marketstatus/now")
        return s, f"market {s.get('market', '?')}, server time {s.get('serverTime', '?')}"

    if _check(1, "Market status", status) is None:
        print("  The key did not work, so the other checks were skipped.")
        return 1

    def prev():
        b = previous_bar("QQQ")
        if not b:
            raise RuntimeError("no bar returned")
        return b, f"{b['date']}  close {b['close']}  volume {b['volume'] or 0:,.0f}"

    last = _check(2, "QQQ previous day bar", prev)

    def history():
        end = common.now_et().date()
        bars = daily_bars("QQQ", end - dt.timedelta(days=45), end)
        return bars, f"{len(bars)} bars. {_compare_with_yahoo(bars)}"

    _check(3, "QQQ daily bars, 45 days", history)

    def market():
        day = last["date"] if last else common.now_et().date() - dt.timedelta(days=1)
        rows = grouped_daily(day)
        return rows, f"{len(rows):,} tickers for {_iso(day)} in one call (the screen asks Yahoo for ~6,000)"

    _check(4, "Whole market, one day", market)

    def chain():
        today = common.now_et().date()
        params = {"expiration_date.gte": common.iso(today + dt.timedelta(days=21)),
                  "expiration_date.lte": common.iso(today + dt.timedelta(days=75)),
                  "contract_type": "put", "limit": 250}
        if last:
            params.update({"strike_price.gte": round(last["close"] * 0.95), "strike_price.lte": round(last["close"])})
        rows = option_chain("QQQ", params, max_pages=3)
        if not rows:
            return rows, "no standard QQQ puts matched"
        c = max(rows, key=lambda r: r.get("open_interest") or 0)  # the most-held put, as an example
        d, g = c.get("details") or {}, c.get("greeks") or {}
        q, tr = c.get("last_quote") or {}, c.get("last_trade") or {}
        parts = [f"{len(rows)} puts; most held: {d.get('ticker', '?')}"]
        if c.get("open_interest") is not None:
            parts.append(f"OI {c['open_interest']:,}")
        if c.get("implied_volatility") is not None:
            parts.append(f"IV {c['implied_volatility']:.1%}")
        if g.get("delta") is not None:
            parts.append(f"delta {g['delta']:.2f}")
        if tr.get("price") is not None:
            parts.append(f"last trade {tr['price']} ({tr.get('timeframe', '?').lower()})")
        parts.append(f"bid/ask {q['bid']}/{q.get('ask')}" if q.get("bid") is not None else "no bid/ask in response")
        return rows, "  ".join(parts)

    _check(5, "QQQ option chain snapshot", chain)
    print("  NOT ON PLAN means the key works but its plan does not include that data.")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
