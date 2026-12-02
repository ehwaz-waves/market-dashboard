"""Scoring, composite and manual-input handling.

Standard library only, so `python -m pipeline refresh` runs without pandas/yfinance
(the daily Claude task uses it after editing data/manual.json).

Score convention: -1 = bearish, 0 = neutral, +1 = bullish (benign). None = unavailable.
"""
from __future__ import annotations

import datetime as dt

STATES = {-1: "bearish", 0: "neutral", 1: "bullish"}


def state_of(score) -> str:
    return "unavailable" if score is None else STATES[int(score)]


def threshold_score(value, bear_above=None, bull_below=None, bear_below=None, bull_above=None):
    """Generic band scorer. Returns -1/0/+1, or None if value is None."""
    if value is None:
        return None
    if bear_above is not None and value > bear_above:
        return -1
    if bear_below is not None and value < bear_below:
        return -1
    if bull_below is not None and value < bull_below:
        return 1
    if bull_above is not None and value > bull_above:
        return 1
    return 0


# ---- scorers shared by the pipeline and manual overrides -------------------------

def score_aaii(spread_pts, c):
    return threshold_score(spread_pts, bear_above=c["bearAbove"], bull_below=c["bullBelow"])


def score_put_call(ratio, c):
    return threshold_score(ratio, bear_below=c["bearBelow"], bull_above=c["bullAbove"])


def score_naaim(value, c):
    return threshold_score(value, bear_above=c["bearAbove"], bull_below=c["bullBelow"])


def score_forward_pe(pe, c):
    return threshold_score(pe, bear_above=c["bearAbove"], bull_below=c["bullBelow"])


def score_top10(weight_pct, c):
    return threshold_score(weight_pct, bear_above=c["bearAbove"], bull_below=c["bullBelow"])


def score_burry(posture: dict | None):
    """Map a hand-entered stance to a score. Net short / puts on = bearish."""
    if not posture or not posture.get("stance"):
        return None
    stance = str(posture["stance"]).lower()
    puts = str(posture.get("ndxPuts") or "").lower()
    puts_on = puts in ("on", "yes", "true", "active", "full")
    if "short" in stance:
        return -1
    if any(w in stance for w in ("hedged", "neutral", "mixed", "cash")):
        return 0
    if "long" in stance:
        return 0 if puts_on else 1
    return 0


OVERRIDE_SCORERS = {
    "aaii": score_aaii,
    "equity_put_call": score_put_call,
    "naaim": score_naaim,
    "ndx_forward_pe": score_forward_pe,
    "top10_weight": score_top10,
}


# ---- composite ---------------------------------------------------------------------

def regime_for(score, cfg) -> str | None:
    if score is None:
        return None
    for r in cfg["composite"]["regimes"]:
        if score >= r["min"]:
            return r["id"]
    return cfg["composite"]["regimes"][-1]["id"]


def composite(indicators: list[dict], cfg, forward_only: bool = False) -> dict:
    """Weighted average of scores. forward_only=True -> the forward-looking blend (indicators
    flagged "forward" in config: positioning, flows, sentiment, options, cross-asset)."""
    used = total = acc = 0.0
    for ind in indicators:
        icfg = cfg["indicators"].get(ind["id"], {})
        if forward_only and not icfg.get("forward"):
            continue
        w = float(icfg.get("weight", 0))
        total += w
        if ind.get("score") is None:
            continue
        used += w
        acc += w * ind["score"]
    score = round(acc / used, 3) if used else None
    return {
        "score": score,
        "regime": regime_for(score, cfg),
        "coverage": round(used / total, 3) if total else 0,
        "weightUsed": round(used, 3),
        "weightTotal": round(total, 3),
    }


def categories(indicators: list[dict], cfg) -> list[dict]:
    out = []
    for cid, label in cfg["categories"].items():
        members = [i for i in indicators if i["category"] == cid]
        w_all = sum(float(cfg["indicators"][i["id"]]["weight"]) for i in members)
        avail = [i for i in members if i.get("score") is not None]
        w = sum(float(cfg["indicators"][i["id"]]["weight"]) for i in avail)
        score = (
            round(sum(float(cfg["indicators"][i["id"]]["weight"]) * i["score"] for i in avail) / w, 3)
            if w
            else None
        )
        out.append({
            "id": cid,
            "label": label,
            "score": score,
            "state": None if score is None else ("bearish" if score <= -0.34 else "bullish" if score >= 0.34 else "neutral"),
            "weight": round(w_all, 3),
            "available": len(avail),
            "count": len(members),
        })
    return out


# ---- manual inputs -------------------------------------------------------------------

def _age_days(as_of: str | None, ref: str) -> float:
    if not as_of:
        return 1e9
    try:
        return (dt.date.fromisoformat(ref) - dt.date.fromisoformat(as_of[:10])).days
    except ValueError:
        return 1e9


def apply_manual(auto: dict, manual: dict, cfg) -> dict:
    """Return a new snapshot built from the pipeline's automated output (`auto`, never
    mutated) plus manual inputs: NAAIM, Burry posture, fresh overrides for automated
    indicators that came back unavailable. Then recompute the composite.
    Always starting from `auto` keeps this idempotent."""
    import copy

    latest = copy.deepcopy(auto)
    manual = manual or {}
    ref = latest["asOf"]
    max_age = manual.get("maxOverrideAgeDays", 10)
    by_id = {i["id"]: i for i in latest["indicators"]}

    # NAAIM went subscription-only in Aug 2026 -> manual entry.
    naaim = manual.get("naaim")
    ind = by_id.get("naaim")
    if ind is not None:
        if naaim and naaim.get("value") is not None and _age_days(naaim.get("asOf"), ref) <= max_age:
            v = float(naaim["value"])
            s = score_naaim(v, cfg["indicators"]["naaim"])
            ind.update(value=v, score=s, state=state_of(s), asOf=naaim.get("asOf"),
                       source=naaim.get("source", "manual"),
                       note=f"NAAIM exposure {v:.1f} (entered manually)")
        else:
            ind.update(value=None, score=None, state="unavailable", source="manual",
                       note="Not entered (NAAIM data is subscription-only since Aug 2026)")

    # Burry posture
    posture = manual.get("burryPosture")
    ind = by_id.get("burry_posture")
    if ind is not None:
        s = score_burry(posture)
        ind.update(value=(posture or {}).get("stance"), score=s, state=state_of(s),
                   asOf=(posture or {}).get("asOf"), source="manual",
                   note=_posture_note(posture))
    latest["burryPosture"] = posture

    # Overrides for automated indicators that failed to fetch.
    for iid, ov in (manual.get("overrides") or {}).items():
        ind = by_id.get(iid)
        if ind is None or ov is None or ind.get("score") is not None:
            continue
        if iid not in OVERRIDE_SCORERS or ov.get("value") is None:
            continue
        if _age_days(ov.get("asOf"), ref) > max_age:
            continue
        v = float(ov["value"])
        s = OVERRIDE_SCORERS[iid](v, cfg["indicators"][iid])
        ind.update(value=v, score=s, state=state_of(s), asOf=ov.get("asOf"),
                   source=f"manual override ({ov.get('source', 'unspecified')})",
                   note=(ind.get("note") or "") + " | manual value used")

    # Depreciation gap: a recent useful-life extension forces bearish.
    ind = by_id.get("depreciation_gap")
    changes = manual.get("usefulLifeChanges") or []
    recent = [c for c in changes
              if c.get("direction", "extended") == "extended" and _age_days(c.get("filed"), ref) <= 365]
    if ind is not None:
        ind.setdefault("details", {})
        ind["details"]["usefulLifeExtensions12m"] = recent
        if recent and ind.get("score") is not None and ind["score"] > -1:
            ind["score"] = -1
            ind["state"] = "bearish"
            ind["note"] = (ind.get("note") or "") + f" | useful-life extension in last 12m: " + ", ".join(
                c.get("company", "?") for c in recent)

    latest["composite"] = composite(latest["indicators"], cfg)
    latest["forward"] = composite(latest["indicators"], cfg, forward_only=True)
    latest["categories"] = categories(latest["indicators"], cfg)
    return latest


def _posture_note(p) -> str:
    if not p or not p.get("stance"):
        return "Not entered"
    bits = [f"Stance: {p['stance']}"]
    if p.get("ndxPuts"):
        bits.append(f"NDX puts: {p['ndxPuts']}")
    if p.get("keptPuts"):
        bits.append("kept puts: " + ", ".join(p["keptPuts"]))
    if p.get("verified") is False:
        bits.append("unverified")
    return "; ".join(bits)
