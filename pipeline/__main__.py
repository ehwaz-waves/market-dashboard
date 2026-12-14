"""Command line:

  python -m pipeline risk [--backfill N] [--force]   fetch data, score indicators, publish (after the close)
  python -m pipeline screen [--force]                full-market weekly unusual-activity screen (before the open)
  python -m pipeline paper --mode morning|close        LLM paper trading (before the open / after the close)
  python -m pipeline insider [--backfill]             unusual insider buys/sells + trends (daily)
  python -m pipeline bounce                          Bounce or Bust page: today vs 2000 and 2008 (daily)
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
    pp = sub.add_parser("paper", help="LLM paper trading: swing book + day-trading experiment")
    pp.add_argument("--mode", choices=["morning", "close"], default="close", help="morning = before the open, close = after the close")
    ins = sub.add_parser("insider", help="unusual insider buying and selling (SEC Form 4 via OpenInsider)")
    ins.add_argument("--backfill", action="store_true", help="re-download a full year for the weekly trend")
    sub.add_parser("bounce", help="Bounce or Bust page: today's decline vs 2000 and 2008, odds since 1928")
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
    elif a.cmd == "paper":
        from . import paper
        paper.run(mode=a.mode)
    elif a.cmd == "insider":
        from . import insider
        insider.run(backfill=a.backfill)
    elif a.cmd == "bounce":
        from . import bounce
        bounce.run()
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
