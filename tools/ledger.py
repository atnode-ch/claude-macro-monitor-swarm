"""Forecast ledger: the strategist's calls, scored against logged outcomes.

    python -m tools.ledger score      # resolve open calls whose outcome is now logged
    python -m tools.ledger show       # summary + recent calls

Two kinds of call, both written by tools.synthesis.finalize:
  - policy: each policy_view row (house_bp) next to what the market priced
    (market_bp) for a meeting. Scored against the logged decision
    (rate.change_bp). Shows whether the house view beats market pricing.
  - metric: a draft `calls` entry, a falsifiable statement tied to a
    future release: {"id", "statement", "ref": "<domain>/<report>/<ref>:<key>",
    "op": ">=" | "<=" | ">" | "<", "value": number}. Scored when the ref resolves.

Stored in data/ledger.json. Nothing is deleted: a call stays with its outcome.
"""
import json
import operator
import sys

from collectors import common as C

OPS = {">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt}
BANK_REPORT = {"fed": "fomc", "ecb": "ecb", "boe": "boe"}


def _path():
    return C.DATA / "ledger.json"


def load():
    return C.load_json(_path(), {"calls": []})


def validate_calls(calls):
    errs = []
    for c in calls or []:
        if not isinstance(c, dict):
            errs.append("calls entries must be objects")
            continue
        miss = [k for k in ("id", "statement", "ref", "op", "value") if c.get(k) in (None, "")]
        if miss:
            errs.append(f"call {c.get('id')}: missing {miss}")
        if c.get("op") not in OPS:
            errs.append(f"call {c.get('id')}: op must be one of {list(OPS)}")
        if not isinstance(c.get("value"), (int, float)):
            errs.append(f"call {c.get('id')}: value must be a number")
        if ":" not in str(c.get("ref", "")) or str(c.get("ref", "")).startswith("markets:"):
            errs.append(f"call {c.get('id')}: ref must be '<domain>/<report>/<ref>:<metric>' for a future release")
    return errs


def record(synthesis, now):
    """Add this edition's calls (idempotent per week and call)."""
    led = load()
    have = {(c["week"], c["kind"], c["key"]) for c in led["calls"]}
    week = synthesis["week"]
    for r in synthesis.get("policy_pricing") or []:
        if not isinstance(r.get("house_bp"), (int, float)):
            continue
        key = f"{r['bank']}:{r['meeting']}"
        if (week, "policy", key) in have:
            continue
        led["calls"].append({"week": week, "kind": "policy", "key": key, "made_at": C.fmt_et(now),
                             "bank": r["bank"], "meeting": r["meeting"], "house_bp": r["house_bp"],
                             "market_bp": r.get("market_bp"), "why": r.get("why", ""), "outcome": None})
    for c in synthesis.get("calls") or []:
        if validate_calls([c]) or (week, "metric", c["id"]) in have:
            continue
        led["calls"].append({"week": week, "kind": "metric", "key": c["id"], "made_at": C.fmt_et(now),
                             "statement": c["statement"], "ref": c["ref"], "op": c["op"], "value": c["value"],
                             "outcome": None})
    C.save_json(_path(), led)
    return led


def _resolve(ref):
    path, _, key = ref.partition(":")
    rec = C.load_json(C.DATA / "releases" / f"{path}.json")
    if not rec or rec.get("status") == "baseline":
        return None
    return (rec.get("metrics") or {}).get(key)


def score(now):
    led = load()
    changed = 0
    for c in led["calls"]:
        if c.get("outcome") is not None:
            continue
        if c["kind"] == "policy":
            rid = BANK_REPORT.get(c["bank"])
            dom = C.report_index().get(rid, ({"id": "policy"},))[0]["id"] if rid else "policy"
            rec = C.load_json(C.DATA / "releases" / dom / (rid or "") / f"{c['meeting']}.json")
            if not rec:
                continue
            actual = (rec.get("metrics") or {}).get("rate.change_bp")
            if actual is None:
                actual = 0.0 if "rate.level" in (rec.get("metrics") or {}) else None
            if actual is None:
                continue
            c["outcome"] = {"actual_bp": actual, "house_right": abs(c["house_bp"] - actual) < 1e-9,
                            "market_right": None if c.get("market_bp") is None else abs(c["market_bp"] - actual) < 1e-9,
                            "scored_at": C.fmt_et(now)}
            changed += 1
        else:
            v = _resolve(c["ref"])
            if v is None:
                continue
            c["outcome"] = {"actual": v, "right": OPS[c["op"]](v, c["value"]), "scored_at": C.fmt_et(now)}
            changed += 1
    if changed:
        C.save_json(_path(), led)
    return {"scored": changed, **summary(led)}


def summary(led=None):
    led = led or load()
    pol = [c for c in led["calls"] if c["kind"] == "policy" and c.get("outcome")]
    met = [c for c in led["calls"] if c["kind"] == "metric" and c.get("outcome")]
    mk = [c for c in pol if c["outcome"].get("market_right") is not None]
    return {
        "policy_scored": len(pol),
        "policy_house_right": sum(c["outcome"]["house_right"] for c in pol),
        "policy_market_right": sum(c["outcome"]["market_right"] for c in mk),
        "policy_with_market": len(mk),
        "metric_scored": len(met),
        "metric_right": sum(c["outcome"]["right"] for c in met),
        "open": sum(1 for c in led["calls"] if c.get("outcome") is None),
        "recent": [{k: c.get(k) for k in ("week", "kind", "key", "statement", "house_bp", "market_bp", "outcome")}
                   for c in led["calls"] if c.get("outcome")][-8:],
    }


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    now = C.now_et(argv[argv.index("--now") + 1]) if "--now" in argv else C.now_et()
    if argv[0] == "score":
        print(json.dumps(score(now), indent=2))
    elif argv[0] == "show":
        print(json.dumps(summary(), indent=2))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
