"""Insider buying and selling across US stocks, from SEC Form 4 filings as compiled by OpenInsider.

Pulls every open-market purchase (P) and sale (S) filed in the last 90 days, then writes
data/insider/latest.json with:
  - unusual: trades that are unusually large, by dollar size, by size vs the company (% of market cap),
    or by how much they change the insider's stake; scored and tagged with the reasons
  - companies: per-company activity over 30 and 90 days (distinct insiders buying / selling, dollars,
    net as % of market cap) plus the prior 60 days, so the page can spot clusters and changes of pace
  - sectors: the same, rolled up by sector, last 30 days
  - weeks: market-wide insiders buying vs selling per week (kept in data/insider/weekly.json, a year)
  - yourShorts: every trade in the stocks in data/positions.json

Option exercises, grants, gifts and tax withholding are not open-market trades and are left out.
"""
from __future__ import annotations

import datetime as dt
import html
import math
import re
import time
from collections import defaultdict

from . import common

OUT = common.DATA / "insider" / "latest.json"
WEEKLY = common.DATA / "insider" / "weekly.json"
SCREEN = common.DATA / "screener" / "latest.json"
POSITIONS = common.DATA / "positions.json"
SOURCE = "http://openinsider.com/screener"
PAGE = 5000

# What counts as unusual. Sales are far more common and larger (much of it is pre-planned, under
# 10b5-1 plans), so the bar for a sale is higher than for a purchase.
RULES = {
    "P": {"large": 1_000_000, "mcapPct": 0.05, "stakePct": 50, "minValue": 100_000, "topExec": 250_000},
    "S": {"large": 10_000_000, "mcapPct": 0.25, "stakePct": 50, "minValue": 1_000_000, "topExec": None},
}


def log(msg):
    print(f"[insider] {msg}", flush=True)


def _params(days, page):
    q = dict(s="", o="", pl="", ph="", ll="", lh="", fd=days, fdr="", td=0, tdr="", fdlyl="", fdlyh="", daysago="",
             xp=1, xs=1, vl="", vh="", ocl="", och="", sic1=-1, sicl=100, sich=9999, grp=0, nfl="", nfh="", nil="",
             nih="", nol="", noh="", v2l="", v2h="", oc2l="", oc2h="", sortcol=0, cnt=PAGE, page=page)
    return "&".join(f"{k}={v}" for k, v in q.items())


def _num(s):
    s = (s or "").replace("$", "").replace(",", "").replace("+", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def _own(s):
    """Change in holdings: '+23%' -> 23, 'New' -> None with new=True, '>999%' -> 999."""
    s = (s or "").strip()
    if s.lower() == "new":
        return None, True
    m = re.match(r"^([<>]?)([+-]?\d+(?:\.\d+)?)%$", s.replace(",", ""))
    return (float(m.group(2)) if m else None), False


def _text(cell):
    return html.unescape(re.sub(r"<[^>]+>", "", cell)).strip()


def parse(page_html):
    t = page_html[page_html.find('class="tinytable"'):]
    t = t[: t.find("</table>")]
    out = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        if len(cells) < 13:
            continue
        sym = re.search(r'href="/([A-Za-z0-9.\-]+)"', cells[3])
        filing = re.search(r'href="(https?://www\.sec\.gov/[^"]+)"', cells[1])
        ins = re.search(r'href="/insider/[^"/]+/(\d+)"', cells[5])
        kind = _text(cells[7])
        if not sym or kind[:1] not in ("P", "S"):
            continue
        own, new = _own(_text(cells[11]))
        out.append({
            "flags": _text(cells[0]), "filed": _text(cells[1])[:10], "date": _text(cells[2])[:10],
            "s": sym.group(1).upper(), "co": _text(cells[4]), "who": _text(cells[5]), "whoId": ins.group(1) if ins else _text(cells[5]),
            "title": _text(cells[6]), "type": kind[:1], "afterExercise": "OE" in kind,
            "price": _num(_text(cells[8])), "qty": _num(_text(cells[9])), "owned": _num(_text(cells[10])),
            "ownChg": own, "newStake": new, "value": abs(_num(_text(cells[12])) or 0.0),
            "url": filing.group(1) if filing else None,
        })
    return out


def fetch(days):
    rows, page, seen_pages = [], 1, set()
    while True:
        r = common.http_get(f"{SOURCE}?{_params(days, page)}", timeout=90)
        got = parse(r.text)
        # Past the last page the site repeats the final page: stop when a page brings nothing new.
        sig = tuple((x["url"], x["whoId"], x["qty"]) for x in got[:5] + got[-5:])
        if sig in seen_pages:
            break
        seen_pages.add(sig)
        rows += got
        log(f"  {days}-day filings, page {page}: {len(got)} trades")
        if len(got) < PAGE * 0.95 or page >= 25:
            break
        page += 1
        time.sleep(2)  # be gentle
    # Amended filings repeat the original trade, and related entities (a fund, its general partner, its
    # manager) report the same shares jointly: keep one row per trade and count the other filers.
    keep = {}
    for x in sorted(rows, key=lambda x: x["filed"], reverse=True):
        k = (x["s"], x["date"], x["type"], x["qty"], x["price"])
        if k not in keep:
            x["jointFilers"] = 0
            keep[k] = x
        elif x["whoId"] != keep[k]["whoId"]:
            keep[k]["jointFilers"] += 1
    return list(keep.values())


def role(title):
    t = (title or "").upper()
    if re.search(r"\bCEO\b|CHIEF EXEC|\bCOB\b|CHAIRMAN|\bCFO\b|CHIEF FIN|\bPRES\b|PRESIDENT|\bCOO\b", t):
        return "top"       # CEO, CFO, president, chair, COO
    if re.search(r"\bDIR\b|DIRECTOR", t):
        return "director"
    if re.search(r"10%", t):
        return "owner"     # 10% owner, often a fund
    return "officer"


ROLE_LABEL = {"top": "Top executive", "officer": "Officer", "director": "Director", "owner": "10% owner"}


def score(x, mc_m):
    """How unusual one trade is. 1 = right at the bar on its strongest measure; each doubling past the bar
    adds 1 (log scale, so one extreme number can't swamp the rest). Returns (score, reasons)."""
    r = RULES[x["type"]]
    v = x["value"]
    pct = v / (mc_m * 1e6) * 100 if mc_m else None
    if pct is not None and pct > 25:   # more than a quarter of the company in one trade: the market cap is wrong
        pct = None
    x["mcapPct"] = common.rnd(pct, 4) if pct is not None else None
    parts, why = [], []
    if v >= r["minValue"] or v >= r["large"]:
        parts.append(v / r["large"])
        if v >= r["large"]:
            why.append(f"${v / 1e6:,.1f}M trade")
        if pct is not None:
            parts.append(pct / r["mcapPct"])
            if pct >= r["mcapPct"]:
                why.append(f"{pct:.2f}% of the company")
        stake = x["ownChg"]
        if x["type"] == "P" and x["newStake"]:
            parts.append(1.5)
            why.append("new stake")
        elif x["type"] == "P" and stake is not None and stake >= r["stakePct"]:
            parts.append(stake / r["stakePct"])
            why.append(f"stake +{stake:.0f}%")
        elif x["type"] == "S" and stake is not None and -stake >= r["stakePct"] and not x["afterExercise"]:
            parts.append(-stake / r["stakePct"])
            why.append(f"sold {-stake:.0f}% of stake")
        if r["topExec"] and x["role"] == "top" and v >= r["topExec"]:
            parts.append(v / r["topExec"] * 0.5 + 0.5)
            why.append(f"{x['title'] or 'top executive'} buying")
    best = max(parts) if parts else 0.0
    sc = 1 + math.log2(best) if best >= 1 else best
    if x["role"] == "top":
        sc += 0.5
    return sc, why


def week_of(d):
    d = dt.date.fromisoformat(d)
    return (d - dt.timedelta(days=d.weekday())).isoformat()


def weekly(trades, since):
    """Market-wide activity per week (Monday), for weeks starting on/after `since` (trade dates there are complete)."""
    w = defaultdict(lambda: {"P": set(), "S": set(), "Pco": set(), "Sco": set(), "Pv": 0.0, "Sv": 0.0, "Pn": 0, "Sn": 0})
    for x in trades:
        if x["date"] < since:
            continue
        b = w[week_of(x["date"])]
        k = x["type"]
        b[k].add((x["s"], x["whoId"]))
        b[k + "co"].add(x["s"])
        b[k + "v"] += x["value"]
        b[k + "n"] += 1
    return {wk: {"buyers": len(b["P"]), "sellers": len(b["S"]), "buyCos": len(b["Pco"]), "sellCos": len(b["Sco"]),
                 "buyValue": round(b["Pv"]), "sellValue": round(b["Sv"]), "buyTrades": b["Pn"], "sellTrades": b["Sn"]}
            for wk, b in w.items() if wk >= since}


def side_stats(xs):
    b = [x for x in xs if x["type"] == "P"]
    s = [x for x in xs if x["type"] == "S"]
    return {"buyers": len({x["whoId"] for x in b}), "sellers": len({x["whoId"] for x in s}),
            "topBuyers": len({x["whoId"] for x in b if x["role"] == "top"}),
            "topSellers": len({x["whoId"] for x in s if x["role"] == "top"}),
            "buyValue": round(sum(x["value"] for x in b)), "sellValue": round(sum(x["value"] for x in s)),
            "buyTrades": len(b), "sellTrades": len(s)}


def run(backfill=False):
    today = common.now_et().date()
    screen = {d["s"]: d for d in (common.read_json(SCREEN, {}) or {}).get("stocks", [])}
    shorts = [p["symbol"] for p in (common.read_json(POSITIONS, {}) or {}).get("positions", [])]

    hist = common.read_json(WEEKLY, {}) or {}
    weeks = hist.get("weeks", {})
    need_year = backfill or len(weeks) < 40
    trades = fetch(365 if need_year else 90)
    log(f"{len(trades)} open-market trades ({sum(x['type'] == 'P' for x in trades)} buys, {sum(x['type'] == 'S' for x in trades)} sells)")
    for x in trades:
        x["role"] = role(x["title"])

    # Weekly market history: recompute every week whose trades are all in this download; keep a year.
    start = today - dt.timedelta(days=365 if need_year else 90)
    first_full = week_of((start + dt.timedelta(days=7)).isoformat())
    weeks.update(weekly(trades, first_full))
    cutoff = week_of((today - dt.timedelta(days=371)).isoformat())
    weeks = {k: v for k, v in sorted(weeks.items()) if k >= cutoff}
    common.write_json(WEEKLY, {"updatedAt": common.utc_now_iso(), "source": "OpenInsider (SEC Form 4)", "weeks": weeks}, compact=True)

    d90 = (today - dt.timedelta(days=90)).isoformat()
    d30 = (today - dt.timedelta(days=30)).isoformat()
    recent = [x for x in trades if x["date"] >= d90]

    # Per-company activity.
    by_co = defaultdict(list)
    for x in recent:
        by_co[x["s"]].append(x)
    companies = []
    for s, xs in by_co.items():
        sc = screen.get(s, {})
        mc = sc.get("mc")
        w30 = side_stats([x for x in xs if x["date"] >= d30])
        w90 = side_stats(xs)
        prior = side_stats([x for x in xs if x["date"] < d30])
        if not (w90["buyers"] >= 2 or w90["sellers"] >= 3 or w90["buyValue"] >= 1e6 or w90["sellValue"] >= 2e7 or s in shorts):
            continue
        for w in (w30, w90):
            net = w["buyValue"] - w["sellValue"]
            w["net"] = net
            w["netMcapPct"] = common.rnd(net / (mc * 1e6) * 100, 4) if mc else None
        companies.append({"s": s, "n": sc.get("n") or xs[0]["co"], "sec": sc.get("sec"), "mc": mc, "p": sc.get("p"),
                          "r1w": sc.get("r1w"), "fromHi": sc.get("fromHi"), "last": max(x["date"] for x in xs),
                          "w30": w30, "w90": w90, "prior60": {"buyers": prior["buyers"], "sellers": prior["sellers"]},
                          "short": s in shorts})

    # Clusters feed the trade tags.
    cluster = {c["s"]: c["w30"]["buyers"] for c in companies if c["w30"]["buyers"] >= 3}

    # Unusual trades: last 30 days by trade date.
    unusual = []
    for x in recent:
        if x["date"] < d30:
            continue
        sc_, why = score(x, (screen.get(x["s"]) or {}).get("mc"))
        if sc_ < 1:
            continue
        if x["type"] == "P" and x["s"] in cluster:
            why.append(f"{cluster[x['s']]} insiders buying this month")
        if x["s"] in shorts:
            why.append("your short")
        unusual.append({**{k: x[k] for k in ("filed", "date", "s", "co", "who", "title", "role", "type", "price", "qty", "value",
                                              "ownChg", "newStake", "mcapPct", "afterExercise", "jointFilers", "url")},
                        "n": (screen.get(x["s"]) or {}).get("n") or x["co"], "sec": (screen.get(x["s"]) or {}).get("sec"),
                        "mc": (screen.get(x["s"]) or {}).get("mc"),
                        "score": common.rnd(sc_, 2), "why": why})
    unusual.sort(key=lambda u: -u["score"])
    unusual = [u for u in unusual if u["type"] == "P"][:400] + [u for u in unusual if u["type"] == "S"][:400]

    # Sectors, last 30 days.
    sec = defaultdict(list)
    for x in recent:
        if x["date"] >= d30:
            sec[(screen.get(x["s"]) or {}).get("sec") or "Other / not in screen"].append(x)
    sectors = []
    for name, xs in sec.items():
        st = side_stats(xs)
        st["companiesBuying"] = len({x["s"] for x in xs if x["type"] == "P"})
        st["companiesSelling"] = len({x["s"] for x in xs if x["type"] == "S"})
        sectors.append({"sector": name, **st})
    sectors.sort(key=lambda r: -(r["buyers"] + r["sellers"]))

    mine = [{k: x[k] for k in ("filed", "date", "s", "who", "title", "role", "type", "price", "qty", "value", "ownChg", "afterExercise", "url")}
            for x in sorted(recent, key=lambda x: x["date"], reverse=True) if x["s"] in shorts]

    out = {
        "generatedAt": common.utc_now_iso(), "asOf": today.isoformat(),
        "source": {"name": "OpenInsider", "url": "http://openinsider.com", "note": "SEC Form 4 filings; open-market purchases (P) and sales (S) only"},
        "rules": RULES, "windows": {"d30": d30, "d90": d90},
        "totals": {"d30": side_stats([x for x in recent if x["date"] >= d30]), "d90": side_stats(recent)},
        "unusual": unusual, "companies": companies, "sectors": sectors, "yourShorts": mine, "shorts": shorts,
        "weeks": [{"week": k, **v} for k, v in sorted(weeks.items())],
    }
    common.write_json(OUT, out, compact=True)
    log(f"wrote {OUT.name}: {len(unusual)} unusual trades, {len(companies)} companies, {len(weeks)} weeks of history, "
        f"{sum(1 for c in companies if c['w30']['buyers'] >= 3)} cluster buys")
    return out
