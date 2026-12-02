"""Command line:

  python -m pipeline risk [--backfill N] [--force]   fetch data, score indicators, publish (after the close)
  python -m pipeline screen [--force]                full-market weekly unusual-activity screen (before the open)
  python -m pipeline refresh                         re-apply data/manual.json + notes index (no network,
                                                     standard library only - used by the daily Claude task)
"""
from __future__ import annotations

import argparse
import sys


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m pipeline")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("risk", help="QQQ risk indicators + composite")
    r.add_argument("--backfill", type=int, default=0, help="also compute N past sessions for the history chart")
    r.add_argument("--force", action="store_true", help="rebuild even if this session is already published")
    s = sub.add_parser("screen", help="weekly unusual-activity screen of every US stock")
    s.add_argument("--force", action="store_true")
    s.add_argument("--limit", type=int, default=0, help="screen only the first N symbols (testing)")
    sub.add_parser("refresh", help="re-apply manual inputs and rebuild the notes index")
    sh = sub.add_parser("shorts", help="track positions in data/positions.json")
    sh.add_argument("--st-pages", type=int, default=6, help="Stocktwits pages (30 posts each) to read per ticker")
    sub.add_parser("sentiment", help="put/call history, VIX, Stocktwits and QQQ options snapshot")
    a = p.parse_args(argv)

    if a.cmd == "risk":
        from . import risk
        risk.run(backfill_days=a.backfill, force=a.force)
    elif a.cmd == "screen":
        from . import screener
        screener.run(force=a.force, limit=a.limit)
    elif a.cmd == "shorts":
        from . import shorts
        shorts.run(st_pages=a.st_pages)
    elif a.cmd == "sentiment":
        from . import sentiment
        sentiment.run()
    elif a.cmd == "refresh":
        from . import publish
        latest = publish.publish()
        c = latest["composite"]
        print(f"[refresh] {latest['asOf']}: composite {c['score']} ({c['regime']}), coverage {c['coverage']:.0%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
