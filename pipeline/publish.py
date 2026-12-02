"""Turn the pipeline's automated snapshot + data/manual.json into the published files.

Standard library only. Used by `python -m pipeline risk` and `python -m pipeline refresh`.

  data/state/auto.json           raw automated snapshot (written by the risk pipeline)
  data/manual.json               hand-entered inputs (Burry posture, NAAIM, overrides)
  data/latest.json               published snapshot = auto + manual
  data/history/indicators.json   one row per trading day
  data/notes/index.json          list of daily commentary notes
"""
from __future__ import annotations

import re

from . import common, scoring

AUTO = common.DATA / "state" / "auto.json"
LATEST = common.DATA / "latest.json"
MANUAL = common.DATA / "manual.json"
HISTORY = common.DATA / "history" / "indicators.json"
NOTES_DIR = common.DATA / "notes"


def load_config() -> dict:
    return common.read_json(common.ROOT / "config.json")


def history_row(snap: dict, backfilled: bool = False) -> dict:
    return {
        "date": snap["asOf"],
        "composite": snap["composite"]["score"],
        "regime": snap["composite"]["regime"],
        "forward": (snap.get("forward") or {}).get("score"),
        "forwardRegime": (snap.get("forward") or {}).get("regime"),
        "coverage": snap["composite"]["coverage"],
        "scores": {i["id"]: i.get("score") for i in snap["indicators"]},
        "values": {i["id"]: i.get("value") if not isinstance(i.get("value"), str) else None
                   for i in snap["indicators"]},
        **({"backfilled": True} if backfilled else {}),
    }


def upsert_history(rows: list[dict], cfg: dict) -> None:
    hist = common.read_json(HISTORY, {"rows": []})
    by_date = {r["date"]: r for r in hist.get("rows", [])}
    for r in rows:
        old = by_date.get(r["date"])
        # Never let a backfilled row replace a live one.
        if old and not old.get("backfilled") and r.get("backfilled"):
            continue
        by_date[r["date"]] = r
    out = {
        "generatedAt": common.utc_now_iso(),
        "indicators": [{"id": k, "label": v["label"], "category": v["category"]}
                       for k, v in cfg["indicators"].items()],
        "rows": [by_date[d] for d in sorted(by_date)],
    }
    common.write_json(HISTORY, out, compact=True)


def notes_index() -> dict:
    NOTES_DIR.mkdir(parents=True, exist_ok=True)
    notes = []
    for p in sorted(NOTES_DIR.glob("*.md"), reverse=True):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem):
            continue
        title = ""
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.startswith("#"):
                title = line.lstrip("#").strip()
                break
        notes.append({"date": p.stem, "path": f"notes/{p.name}", "title": title})
    idx = {"generatedAt": common.utc_now_iso(), "notes": notes}
    common.write_json(NOTES_DIR / "index.json", idx)
    return idx


def publish(auto: dict | None = None, extra_history: list[dict] | None = None) -> dict:
    """Build latest.json from auto + manual, update history and the notes index."""
    cfg = load_config()
    if auto is None:
        auto = common.read_json(AUTO)
        if auto is None:
            raise SystemExit("data/state/auto.json not found - run `python -m pipeline risk` first")
    manual = common.read_json(MANUAL, {})
    latest = scoring.apply_manual(auto, manual, cfg)
    idx = notes_index()
    latest["notes"] = {
        "latest": idx["notes"][0] if idx["notes"] else None,
        "today": next((n for n in idx["notes"] if n["date"] == latest["asOf"]), None),
    }
    latest["generatedAt"] = common.utc_now_iso()
    common.write_json(LATEST, latest)
    upsert_history((extra_history or []) + [history_row(latest)], cfg)
    return latest
