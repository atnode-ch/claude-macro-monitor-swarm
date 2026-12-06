"""Consensus collected before release day.

    python -m tools.consensus due [--days 3]            # releases needing a consensus search
    python -m tools.consensus brief <report> <date>     # packet for one domain-analyst
    python -m tools.consensus apply <inbox.json>        # validate and save
    python -m tools.consensus show [<report>]

Only 13 of 67 analysed releases had a consensus: the analyst searched once,
on release day, when previews are buried under the release coverage. Polls
are published in the days before, so the macro-release routine now collects
them for every calendar release in the next 3 days that has surprise
thresholds. Records: data/consensus/<report>-<release_date>.json. A search
that finds nothing is saved as not_found and retried after RETRY_HOURS.

tools.pending uses a stored consensus when the release arrives: the analyst
sees it in its brief, and apply falls back to it when the analyst sends none.
"""
import json
import sys
from datetime import date, timedelta
from pathlib import Path

from collectors import common as C

RETRY_HOURS = 20


def _path(report, release_date):
    return C.DATA / "consensus" / f"{report}-{release_date}.json"


def metric_keys(report):
    """Metrics that have surprise thresholds: the ones a consensus is for."""
    return list((C.thresholds().get("surprise") or {}).get(report, {}).keys())


def load(report, release_date):
    return C.load_json(_path(report, release_date))


def _events(now, days):
    cal = C.load_json(C.DATA / "calendar.json", {"events": []}) or {"events": []}
    today = now.date()
    seen, out = set(), []
    for e in cal.get("events", []):
        d = date.fromisoformat(e["date"])
        if today <= d <= today + timedelta(days=days) and metric_keys(e["report"]):
            key = (e["report"], e["date"])
            if key not in seen:
                seen.add(key)
                out.append(e)
    return out


def _needs_search(rec, now):
    if rec is None:
        return True
    if rec.get("consensus"):
        return False
    t = C.parse_et(rec.get("recorded_at"))
    return t is None or (now - t).total_seconds() > RETRY_HOURS * 3600


def cmd_due(now, days=3):
    items = [{"report": e["report"], "release_date": e["date"], "time_et": e.get("time_et"),
              "name": e.get("name"), "date_source": e.get("source")}
             for e in _events(now, days) if _needs_search(load(e["report"], e["date"]), now)]
    print(json.dumps({"count": len(items), "items": items}, indent=2))


def _last_ref(report):
    dom, _ = C.report_index()[report]
    files = sorted((C.DATA / "releases" / dom["id"] / report).glob("*.json"))
    return files[-1].stem if files else None


def cmd_brief(report, release_date):
    _, rep = C.report_index()[report]
    packet = {
        "task": "consensus_preview",
        "inbox_file": f"data/inbox/consensus-{report}-{release_date}.json",
        "report": report, "name": rep["name"], "release_date": release_date,
        "last_logged_ref": _last_ref(report), "freq": rep.get("freq"),
        "metric_keys": metric_keys(report),
        "units": "percent values as percent (0.3 = 0.3%), *_k keys in thousands, other .level keys in the release's own units "
                 "(claims in persons, rates in percent)",
        "previous_record": load(report, release_date),
        "schema": {"report": report, "release_date": release_date,
                   "ref": "reference period the poll is for, same format as last_logged_ref",
                   "consensus": {"<metric_key>": "number"}, "consensus_source": "e.g. Reuters poll, 2026-12-03",
                   "sources": ["https://..."], "not_found": "true only if nothing was found (then omit consensus)"},
    }
    print(json.dumps(packet, indent=2, ensure_ascii=False))


def validate(out):
    errs = []
    report = out.get("report")
    if report not in C.report_index():
        return ["unknown report"]
    keys = set(metric_keys(report))
    cal = C.load_json(C.DATA / "calendar.json", {"events": []}) or {"events": []}
    if not any(e["report"] == report and e["date"] == out.get("release_date") for e in cal.get("events", [])):
        errs.append("release_date is not a calendar date for this report")
    if out.get("not_found"):
        if out.get("consensus"):
            errs.append("not_found and consensus are exclusive")
        return errs
    cons = out.get("consensus")
    if not isinstance(cons, dict) or not cons:
        errs.append("consensus must be a non-empty object (or set not_found: true)")
    else:
        extra = set(cons) - keys
        if extra:
            errs.append(f"consensus keys without thresholds: {sorted(extra)}; allowed: {sorted(keys)}")
        bad = [k for k, v in cons.items() if not isinstance(v, (int, float))]
        if bad:
            errs.append(f"non-numeric consensus: {bad}")
    if not out.get("consensus_source"):
        errs.append("consensus_source is required")
    if not out.get("ref"):
        errs.append("ref is required")
    if not [u for u in out.get("sources") or [] if isinstance(u, str) and u.startswith("http")]:
        errs.append("sources needs at least one URL")
    return errs


def cmd_apply(path, now):
    out = C.load_json(path)
    errs = validate(out)
    if errs:
        print(json.dumps({"ok": False, "errors": errs}, indent=2))
        return 1
    prev = load(out["report"], out["release_date"])
    rec = {k: out.get(k) for k in ("report", "release_date", "ref", "consensus", "consensus_source", "sources")}
    rec["not_found"] = bool(out.get("not_found"))
    rec["recorded_at"] = C.fmt_et(now)
    if prev:
        rec["history"] = (prev.get("history") or []) + [{k: prev.get(k) for k in ("ref", "consensus", "consensus_source", "recorded_at")}]
    C.save_json(_path(out["report"], out["release_date"]), rec)
    Path(path).unlink(missing_ok=True)
    print(json.dumps({"ok": True, "saved": str(_path(out["report"], out["release_date"]).relative_to(C.ROOT))}, indent=2))
    return 0


def lookup(report, ref, detected=None):
    """Stored consensus for a release: same ref first, else a release date
    from 3 days before to 1 day after detection."""
    best = None
    for p in sorted((C.DATA / "consensus").glob(f"{report}-*.json")):
        rec = C.load_json(p) or {}
        if not rec.get("consensus"):
            continue
        if rec.get("ref") == ref:
            best = rec
        elif detected:
            d = date.fromisoformat(rec["release_date"])
            if detected - timedelta(days=3) <= d <= detected + timedelta(days=1):
                best = best or rec
    return best


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    now = C.now_et(argv[argv.index("--now") + 1]) if "--now" in argv else C.now_et()
    cmd = argv[0]
    if cmd == "due":
        cmd_due(now, int(argv[argv.index("--days") + 1]) if "--days" in argv else 3)
    elif cmd == "brief":
        cmd_brief(argv[1], argv[2])
    elif cmd == "apply":
        return cmd_apply(argv[1], now)
    elif cmd == "show":
        recs = [C.load_json(p) for p in sorted((C.DATA / "consensus").glob(f"{argv[1] if len(argv) > 1 and not argv[1].startswith('--') else ''}*.json"))]
        print(json.dumps(recs, indent=2, ensure_ascii=False))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
