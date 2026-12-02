"""Shared helpers: paths, HTTP, JSON I/O, dates. Standard library + requests only."""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import subprocess
import time
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
ET = ZoneInfo("America/New_York")

USER_AGENT = os.environ.get(
    "HTTP_USER_AGENT", "market-dashboard-pipeline/1.0 (personal research script)"
)

_session = None


def _requests_session():
    global _session
    if _session is None:
        import requests

        _session = requests.Session()
        _session.headers["User-Agent"] = USER_AGENT
    return _session


def http_get(url: str, *, headers: dict | None = None, timeout: float = 30, retries: int = 2):
    """GET with retries on network errors and 429/5xx. Returns a requests.Response."""
    import requests

    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            r = _requests_session().get(url, headers=headers, timeout=timeout)
            if r.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(f"HTTP {r.status_code} for {url}")
            r.raise_for_status()
            return r
        except Exception as e:  # noqa: BLE001 - we re-raise the last one
            last_err = e
            if attempt < retries:
                time.sleep(2.0 * (attempt + 1))
    assert last_err is not None
    raise last_err


def curl_get(url: str, timeout: int = 30) -> bytes:
    """Fetch with the system curl binary (its default user agent). FRED's public CSV
    endpoint rejects Python TLS clients and custom agents but accepts plain curl."""
    out = subprocess.run(
        ["curl", "-sS", "-f", "-L", "-m", str(timeout), url],
        capture_output=True,
        check=True,
    )
    return out.stdout


def read_json(path: Path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def _clean(o):
    """Make an object JSON-safe: NaN/inf -> None, numpy scalars -> Python."""
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if hasattr(o, "item") and not isinstance(o, (str, bytes)):
        try:
            o = o.item()
        except Exception:  # noqa: BLE001
            pass
    if isinstance(o, float) and (math.isnan(o) or math.isinf(o)):
        return None
    return o


def write_json(path: Path, obj, *, compact: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        if compact:
            json.dump(_clean(obj), f, separators=(",", ":"), ensure_ascii=False)
        else:
            json.dump(_clean(obj), f, indent=2, ensure_ascii=False)
        f.write("\n")
    tmp.replace(path)


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def now_et() -> dt.datetime:
    return dt.datetime.now(ET)


def session_is_final(day: dt.date) -> bool:
    """True if the regular session for `day` has closed (or `day` is in the past)."""
    now = now_et()
    if day < now.date():
        return True
    if day > now.date():
        return False
    return now.time() >= dt.time(16, 15)


def iso(d) -> str:
    if d is None:
        return None
    if hasattr(d, "date") and callable(d.date):
        d = d.date()
    return d.isoformat()


def rnd(x, n: int = 4):
    if x is None:
        return None
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    if math.isnan(x) or math.isinf(x):
        return None
    return round(x, n)
