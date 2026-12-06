"""Expected releases vs ingested releases, from data/calendar.json.

    python -m collectors.freshness [--now "YYYY-MM-DD HH:MM"]

The collector health check used to confirm only that collectors ran. W49
showed "all domains fresh" while the Q3 GDP second estimate and the December
UMich preliminary were missing. This module compares every calendar event in
the last 14 days with the time the report was last seen (a new release, a new
vintage or a revision; state.json reports[*].last_detected).

Shared by collectors.gate (poll while a release is due) and tools.store.health
(publish only "freshness verified" when nothing expected is missing).
"""
import argparse
import json
import sys
from datetime import datetime, timedelta

from collectors import common as C

LOOKBACK_DAYS = 14
GRACE_H = {"official": 6, "estimate": 30, "decision": 24}   # hours after the release time before "missing"
# An estimated date can be wrong: a release seen this many days before it
# counts (UMich's December preliminary came a week before the estimate).
# Weekly reports get less, so last week's print doesn't count for this week.
EARLY_OK_DAYS = {"weekly": 3}
EARLY_OK_DEFAULT = 10
SKIP_TYPES = {"snapshot"}  # market snapshots have no release date


def event_dt(e):
    h, m = map(int, (e.get("time_et") or "08:30").split(":"))
    d = datetime.fromisoformat(e["date"])
    dt = d.replace(hour=h, minute=m)
    return dt.replace(tzinfo=C.ET) if C.ET else dt


def last_seen(rid, state, vintage=None):
    """Latest detection of a report: state stamp, else the newest detected_at /
    revised_at in its release files (states written before the stamp). With a
    vintage (UMich publishes a preliminary and a final each month), only that
    reading counts: last month's final is not this month's preliminary."""
    rs = (state.get("reports") or {}).get(rid, {})
    seen = C.parse_et(rs.get(f"last_detected_{vintage}" if vintage else "last_detected"))
    if seen:
        return seen
    best = None
    for p in (C.DATA / "releases").glob(f"*/{rid}/*.json"):
        rec = C.load_json(p) or {}
        if rec.get("status") == "baseline":
            continue
        if vintage and vintage == "preliminary" and not (rec.get("vintage") == "preliminary" or rec.get("vintages")):
            continue
        if vintage == "final" and rec.get("vintage") != "final":
            continue
        for k in (("detected_at",) if vintage == "preliminary" else ("detected_at", "revised_at")):
            t = C.parse_et(rec.get(k))
            if t and (best is None or t > best):
                best = t
    return best


def status(now, state=None, cal=None, include_poll_only=False):
    """{'expected': n, 'arrived': [...], 'awaiting': [...], 'missing': [...]} for
    calendar events from LOOKBACK_DAYS ago up to now."""
    state = state if state is not None else C.load_json(C.DATA / "state.json", {"reports": {}})
    cal = cal if cal is not None else C.load_json(C.DATA / "calendar.json", {"events": []})
    idx = C.report_index()
    out = {"expected": 0, "arrived": [], "awaiting": [], "missing": [], "since": None,
           "checked_at": C.fmt_et(now)}
    start = now - timedelta(days=LOOKBACK_DAYS)
    out["since"] = start.date().isoformat()
    seen_cache = {}
    for e in cal.get("events", []):
        rid = e.get("report")
        if rid not in idx or idx[rid][1].get("type") in SKIP_TYPES:
            continue
        if e.get("poll_only") and not include_poll_only:
            continue   # a possible date only: polled by the gate, never "missing"
        t = event_dt(e)
        if not (start <= t <= now):
            continue
        out["expected"] += 1
        key = (rid, e.get("vintage"))
        if key not in seen_cache:
            seen_cache[key] = last_seen(rid, state, e.get("vintage"))
        seen = seen_cache[key]
        src = e.get("source", "estimate")
        freq = idx[rid][1].get("freq")
        early = (timedelta(days=EARLY_OK_DAYS.get(freq, EARLY_OK_DEFAULT)) if src == "estimate" and not e.get("poll_only")
                 else timedelta(minutes=1))
        item = {"report": rid, "name": e.get("name", rid), "date": e["date"], "time_et": e.get("time_et"),
                "source": src, "last_seen": C.fmt_et(seen) if seen else None}
        if seen and seen >= t - early:
            out["arrived"].append(item)
            continue
        kind = "decision" if idx[rid][1].get("type") == "decision" else src
        overdue = (now - t).total_seconds() / 3600
        item["hours_since_due"] = round(overdue, 1)
        (out["missing"] if overdue > GRACE_H.get(kind, 30) else out["awaiting"]).append(item)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    print(json.dumps(status(C.now_et(a.now) if a.now else C.now_et()), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
