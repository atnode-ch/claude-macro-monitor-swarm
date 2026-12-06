"""Should this scheduled run collect? Cheap, no network.

    python -m collectors.gate [--now ...] [--force]

The collect workflow now fires every 15 minutes through the US release
windows. Most firings have nothing due and stop here in a second, without a
commit. A run collects when:
  - a calendar release is due: from 2 minutes before its time until it is
    seen, for up to POLL_HOURS (an estimated date can be wrong);
  - no collector run for SWEEP_HOURS (keeps health fresh, catches releases
    the calendar does not list);
  - --force (manual dispatch).

Before this, three fixed crons (two of them on the hour, which GitHub delays
or drops under load) picked up November payrolls at 16:23 ET and October CPI
at 15:19 ET, about 8 and 7 hours after release.

Writes run=true|false and reason=... to $GITHUB_OUTPUT.
"""
import argparse
import json
import os
import sys
from datetime import timedelta

from collectors import common as C
from collectors import freshness as F

SWEEP_HOURS = 4
LEAD_MIN = 2
POLL_HOURS = 4       # poll a due release this long; after that the sweep keeps looking


def decide(now, state=None, cal=None, force=False):
    state = state if state is not None else C.load_json(C.DATA / "state.json", {"reports": {}, "collectors": {}})
    if force:
        return {"run": True, "reason": "manual dispatch", "due": []}
    if not state.get("collectors"):
        return {"run": True, "reason": "no state yet", "due": []}
    st = F.status(now + timedelta(minutes=LEAD_MIN), state, cal, include_poll_only=True)
    due = [f"{i['report']} {i['date']} {i.get('time_et') or ''}".strip() for i in st["awaiting"]
           if i["hours_since_due"] <= POLL_HOURS]
    if due:
        return {"run": True, "reason": "release due: " + ", ".join(due), "due": due}
    runs = [C.parse_et(c.get("last_run")) for c in state["collectors"].values() if c.get("last_run")]
    last = max([r for r in runs if r], default=None)
    if last is None or (now - last).total_seconds() > SWEEP_HOURS * 3600:
        return {"run": True, "reason": f"sweep (last run {C.fmt_et(last) if last else 'never'})", "due": []}
    return {"run": False, "reason": f"nothing due; last run {C.fmt_et(last)}", "due": []}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--now")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    d = decide(C.now_et(a.now) if a.now else C.now_et(), force=a.force)
    print(json.dumps(d, indent=2))
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as fh:
            fh.write(f"run={'true' if d['run'] else 'false'}\n")
            fh.write(f"reason={d['reason'][:200]}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
