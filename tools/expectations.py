"""Market pricing and survey consensus for upcoming central bank meetings.

    python -m tools.expectations due [--days 10]       # meetings that need a fresh record
    python -m tools.expectations brief <bank> <date>   # context packet for one domain-analyst
    python -m tools.expectations apply <inbox.json>    # validate and save
    python -m tools.expectations show                  # records for the next 14 days

W49 called a "hawkish hold" the base case while every polled economist and
the futures market expected a 25bp hike. The strategist does not browse, so
what the market prices has to be logged data like everything else. Records
live in data/expectations/<bank>-<meeting>.json; a re-check keeps the earlier
record in `history`.
"""
import json
import sys
from datetime import date, timedelta
from pathlib import Path

from collectors import common as C

FRESH_DAYS = 3          # re-check a record older than this before a meeting
BANK_NAMES = {"fed": "FOMC", "ecb": "ECB", "boe": "BoE"}


def _path(bank, meeting):
    return C.DATA / "expectations" / f"{bank}-{meeting}.json"


def load(bank, meeting):
    return C.load_json(_path(bank, meeting))


def upcoming(now, days=14):
    """[(bank, meeting_date_str)] for meetings from today through today+days."""
    cal = C.load_json(C.DATA / "calendar.json", {}) or {}
    today = now.date()
    out = []
    for bank, meetings in (cal.get("cb_meetings") or {}).items():
        for m in meetings:
            d = date.fromisoformat(m)
            if today <= d <= today + timedelta(days=days):
                out.append((bank, m))
    return sorted(out, key=lambda x: x[1])


def is_fresh(rec, now):
    if not rec or not rec.get("as_of"):
        return False
    return (now.date() - date.fromisoformat(rec["as_of"])).days <= FRESH_DAYS


def cmd_due(now, days=10):
    due = [{"bank": b, "meeting": m, "name": BANK_NAMES.get(b, b),
            "has_record": load(b, m) is not None}
           for b, m in upcoming(now, days) if not is_fresh(load(b, m), now)]
    print(json.dumps({"count": len(due), "items": due}, indent=2))


def cmd_brief(bank, meeting):
    rate = None
    for rid, (_, rep) in C.report_index().items():
        if rep.get("bank") == bank:
            recs = sorted((C.DATA / "releases" / "policy" / rid).glob("*.json"))
            if recs:
                last = C.load_json(recs[-1])
                rate = {"meeting": last.get("ref"), "metrics": last.get("metrics"), "fields": last.get("fields")}
    packet = {
        "task": "policy_expectations",
        "inbox_file": f"data/inbox/expectations-{bank}-{meeting}.json",
        "bank": bank, "name": BANK_NAMES.get(bank, bank), "meeting": meeting,
        "last_decision": rate,
        "previous_record": load(bank, meeting),
        "schema": {
            "bank": bank, "meeting": meeting, "as_of": "YYYY-MM-DD (date of the pricing you found)",
            "market": {"move_bp": "number: the move priced for this meeting, +25 = hike, 0 = hold, -25 = cut",
                       "probability_pct": "number 0-100: probability of that move",
                       "source": "e.g. CME FedWatch, 2026-12-04"},
            "survey": {"median_bp": "number or null", "share_pct": "number or null: share of economists expecting it",
                       "source": "e.g. Reuters poll, 2026-12-02"},
            "sources": ["https://... (at least one)"],
            "note": "<= 200 chars: what moved pricing recently",
        },
    }
    print(json.dumps(packet, indent=2, ensure_ascii=False))


def _num(x, lo=None, hi=None):
    return isinstance(x, (int, float)) and (lo is None or x >= lo) and (hi is None or x <= hi)


def validate(out):
    errs = []
    if out.get("bank") not in BANK_NAMES:
        errs.append("bank must be one of fed, ecb, boe")
    cal = (C.load_json(C.DATA / "calendar.json", {}) or {}).get("cb_meetings") or {}
    if out.get("meeting") not in cal.get(out.get("bank"), []):
        errs.append("meeting is not in data/calendar.json cb_meetings for this bank")
    try:
        date.fromisoformat(out.get("as_of") or "")
    except ValueError:
        errs.append("as_of must be YYYY-MM-DD")
    m = out.get("market") or {}
    s = out.get("survey") or {}
    has_market = _num(m.get("move_bp")) and _num(m.get("probability_pct"), 0, 100) and m.get("source")
    has_survey = _num(s.get("median_bp")) and s.get("source")
    if not (has_market or has_survey):
        errs.append("need market.move_bp + market.probability_pct + market.source, or survey.median_bp + survey.source")
    if m and not has_market and any(v is not None for v in m.values()):
        errs.append("market is incomplete: move_bp, probability_pct (0-100) and source are all required")
    if not [u for u in out.get("sources") or [] if isinstance(u, str) and u.startswith("http")]:
        errs.append("sources needs at least one URL")
    if len(out.get("note") or "") > 200:
        errs.append("note must be <= 200 chars")
    return errs


def cmd_apply(path, now):
    out = C.load_json(path)
    errs = validate(out)
    if errs:
        print(json.dumps({"ok": False, "errors": errs}, indent=2))
        return 1
    prev = load(out["bank"], out["meeting"])
    rec = {k: out.get(k) for k in ("bank", "meeting", "as_of", "market", "survey", "sources", "note")}
    rec["recorded_at"] = C.fmt_et(now)
    if prev:
        rec["history"] = (prev.get("history") or []) + [{k: prev.get(k) for k in ("as_of", "market", "survey")}]
    C.save_json(_path(out["bank"], out["meeting"]), rec)
    Path(path).unlink(missing_ok=True)
    print(json.dumps({"ok": True, "saved": str(_path(out["bank"], out["meeting"]).relative_to(C.ROOT))}, indent=2))
    return 0


def summary_line(rec):
    """'FOMC 2026-12-09: market prices +25bp (93%, CME FedWatch, 2026-12-04); survey median +25bp (Reuters poll)'"""
    name = BANK_NAMES.get(rec["bank"], rec["bank"])
    parts = []
    m, s = rec.get("market") or {}, rec.get("survey") or {}
    if _num(m.get("move_bp")):
        parts.append(f"market prices {m['move_bp']:+.0f}bp ({m.get('probability_pct'):.0f}%, {m.get('source')})")
    if _num(s.get("median_bp")):
        share = f", {s['share_pct']:.0f}% of economists" if _num(s.get("share_pct")) else ""
        parts.append(f"survey median {s['median_bp']:+.0f}bp ({s.get('source')}{share})")
    return f"{name} {rec['meeting']}: " + "; ".join(parts) + f" [as of {rec.get('as_of')}]"


def for_digest(now, days=14):
    out = []
    for b, m in upcoming(now, days):
        rec = load(b, m)
        out.append({"bank": b, "meeting": m, "name": BANK_NAMES.get(b, b),
                    "record": None if rec is None else {k: rec.get(k) for k in ("as_of", "market", "survey", "note")},
                    "fresh": is_fresh(rec, now),
                    "line": summary_line(rec) if rec else f"{BANK_NAMES.get(b, b)} {m}: no market-pricing record"})
    return out


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    now = C.now_et(argv[argv.index("--now") + 1]) if "--now" in argv else C.now_et()
    cmd = argv[0]
    if cmd == "due":
        days = int(argv[argv.index("--days") + 1]) if "--days" in argv else 10
        cmd_due(now, days)
    elif cmd == "brief":
        cmd_brief(argv[1], argv[2])
    elif cmd == "apply":
        return cmd_apply(argv[1], now)
    elif cmd == "show":
        print(json.dumps(for_digest(now), indent=2, ensure_ascii=False))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
