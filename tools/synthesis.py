"""Strategist I/O: compact digest in, validated synthesis out.

    python -m tools.synthesis digest [--now ...]       # < 15 KB JSON for the strategist
    python -m tools.synthesis finalize <draft.json>    # resolve KPIs + week-ahead from data,
                                                       # add swarm health, audit, save
    python -m tools.synthesis audit <draft.json>       # audit only (no save)
    python -m tools.synthesis correct <week> <patch.json>
                                                       # correct a published edition; keeps the replaced
                                                       # text and a public correction note

The strategist writes prose and picks which figures matter. Code supplies the
figures (KPI tiles, week-ahead dates and weekdays, health), so the published
numbers always equal the logged numbers.
"""
import json
import re
import sys
from datetime import date, timedelta

from collectors import common as C
from tools import expectations, ledger, store

SYN_DIR = C.DATA / "synthesis"
DRAFT_KEYS = ("regime", "executive_summary", "narrative", "domain_scorecard", "regime_watch",
              "week_ahead", "kpis", "slack_summary")
# optional: house_figures [{figure, why}], policy_view [{bank, meeting, house_bp, why}],
#           calls [{id, statement, ref, op, value}] (scored later by tools.ledger)


def _week_bounds(now):
    monday = now.date() - timedelta(days=now.weekday())
    return monday, monday + timedelta(days=4)


def digest(now=None):
    now = now or C.now_et()
    mon, fri = _week_bounds(now)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=now.weekday() + 3)  # incl. last Fri pm
    domains = []
    for dom in C.domains_config():
        latest = store.latest_per_report(dom["id"])
        idx = {r["id"]: r for r in dom["reports"]}
        domains.append({
            "domain": dom["id"],
            "name": dom["name"],
            "stance": store.stance(dom["id"]).get("stance"),
            "stance_updated": store.stance(dom["id"]).get("updated_at"),
            "latest": [{
                "report": r["report"], "ref": r["ref"],
                "metrics": r.get("metrics"),
                "consensus": r.get("consensus"), "surprise": r.get("surprise"),
                "read": r.get("read"), "status": r.get("status"),
                "gaps": r.get("gaps"), "vintage": r.get("vintage"),
                "context": {k: v for k, v in ((r.get("context") or {}).get("metrics") or {}).items()
                            if k in (C.thresholds()["surprise"].get(r["report"]) or {})} or None,
                "freq": idx[r["report"]].get("freq"),
            } for r in latest.values()],
        })
    fresh = [{"domain": r["domain"], "report": r["report"], "ref": r["ref"], "detected_at": r["detected_at"],
              "alert": (r.get("alert") or {}).get("alert")}
             for r in store.detected_between(start, now)]
    cal = C.load_json(C.DATA / "calendar.json", {"events": []})
    next_mon = mon + timedelta(days=7)
    ahead = [e for e in cal["events"] if next_mon.isoformat() <= e["date"] <= (next_mon + timedelta(days=4)).isoformat()]
    prior_files = sorted(SYN_DIR.glob("*.json"))
    prior = C.load_json(prior_files[-1]) if prior_files else None
    m = C.load_json(C.DATA / "markets_latest.json", {})
    from collectors import queue as Q
    pend = Q.items()
    return {
        "generated_at": C.fmt_et(now),
        "week": C.iso_week(now.date()),
        "week_ending": fri.isoformat(),
        "health": _compact_health(store.health(now)),
        "fresh_this_week": fresh,
        "unanalysed_pending": [{"report": p["report"], "ref": p["ref"]} for p in pend],
        "domains": domains,
        "markets_as_of": m.get("as_of"),
        "markets_window": "chg_5d = change vs the same weekday one week before markets_as_of",
        "markets_issues": m.get("issues") or [],
        "markets": {k: {"level": v["level"], "date": v.get("date"), "chg_5d": next((x for kk, x in v.items() if kk.startswith("chg_") and kk != "chg_1d"), None),
                        "unit": v.get("unit")} for k, v in (m.get("series") or {}).items()},
        "next_week_calendar": ahead,
        "prior_synthesis": None if not prior else {k: prior.get(k) for k in ("week", "regime", "regime_watch")},
        "policy_expectations": expectations.for_digest(now),
        "track_record": ledger.summary(),
        "figure_placeholders_help": "write every figure as {{<domain>/<report>/<ref>:<metric_key>}} or {{markets:<series>}} / {{markets:<series>.chg_5d}}; add |abs to drop the sign",
        "kpi_refs_help": "kpis[].ref = '<domain>/<report>/<ref>:<metric_key>' or 'markets:<series>'",
    }


def _compact_health(h):
    fr = h.get("freshness") or {}
    return {"all_ok": h["all_ok"], "alert_text": h["alert_text"],
            "problems": [d for d in h["domains"] if d["stale"] or d["errors"]],
            "missing_releases": fr.get("missing", []), "awaiting_releases": fr.get("awaiting", [])}


def resolve_ref(ref):
    """'inflation/pce/2026-08:core.yoy_pct' -> value; 'markets:hy_oas' -> level;
    'markets:ust_2y.chg_5d' -> that field."""
    if ref.startswith("markets:"):
        m = C.load_json(C.DATA / "markets_latest.json", {})
        series, _, field = ref.split(":", 1)[1].partition(".")
        s = (m.get("series") or {}).get(series)
        if s is None:
            return None
        if field.startswith("chg_") and field not in s:
            field = next((k for k in s if k.startswith("chg_") and k != "chg_1d"), field)
        return s.get(field or "level")
    path, _, key = ref.partition(":")
    rec = C.load_json(C.DATA / "releases" / f"{path}.json")
    if rec is None:
        return None
    return (rec.get("metrics") or {}).get(key)


PH_RE = re.compile(r"\{\{\s*([^}|\s]+)\s*(?:\|\s*(abs)\s*)?\}\}")


def _short(v, max_nd=2):
    """Fewest decimals (1 to max_nd) that keep the value: 4.0, 4.75, 55.4."""
    for nd in range(1, max_nd + 1):
        if abs(round(v, nd) - v) < 1e-9:
            return f"{v:.{nd}f}"
    return f"{v:.{max_nd}f}"


def fmt_ref(ref, v, absolute=False):
    """Display string for a placeholder value. Units follow the metric key."""
    if v is None:
        return None
    sign = "" if absolute else "+"
    a = abs(v) if absolute else v
    if ref.startswith("markets:"):
        series, _, field = ref.split(":", 1)[1].partition(".")
        m = C.load_json(C.DATA / "markets_latest.json", {})
        unit = ((m.get("series") or {}).get(series) or {}).get("unit", "bp")
        if field.startswith("chg_"):
            return f"{a:{sign}.0f}bp" if unit == "bp" else f"{a:{sign}.1f}"
        return f"{a:.2f}%" if unit == "bp" else f"{a:.1f}"
    key = ref.split(":", 1)[1]
    part, _, t = key.rpartition(".") if "." in key else (key, "", "level")
    if t in ("chg_pct", "yoy_pct"):
        return f"{a:{sign}.1f}%" if t == "chg_pct" else f"{a:.1f}%"
    if t == "change_bp":
        return f"{a:{sign}.0f}bp"
    if part.endswith("_k"):
        return f"{a:{sign},.0f}k" if t == "diff" else f"{a:,.0f}k"
    if part.endswith("_bn"):
        return f"${a:,.1f}bn"
    if part.endswith("_m"):
        return f"{a:.2f}m"
    pct = "rate" in part or part.endswith("_pct") or part.endswith("_saar") or part.startswith("infl_exp")
    if t == "diff":
        if pct:
            return f"{a:{sign}.1f}pp"
        return f"{a:{sign},.0f}" if abs(a) >= 1000 else f"{a:{sign}.1f}"
    if pct:
        return _short(a) + "%"
    if abs(a) >= 1e6:
        return f"{a / 1e6:.2f}M"
    if abs(a) >= 1000:
        return f"{a:,.0f}"
    return _short(a)


def _text_fields(d):
    """(getter, setter) pairs over every prose field of a draft."""
    out = []
    for k in ("regime", "executive_summary", "regime_watch", "slack_summary"):
        if isinstance(d.get(k), str):
            out.append((lambda k=k: d[k], lambda v, k=k: d.__setitem__(k, v)))
    for lst, k in (("narrative", "body"), ("narrative", "title"), ("week_ahead", "why"), ("domain_scorecard", "note")):
        for item in d.get(lst, []) or []:
            if isinstance(item.get(k), str):
                out.append((lambda i=item, k=k: i[k], lambda v, i=item, k=k: i.__setitem__(k, v)))
    return out


def resolve_placeholders(draft):
    """Replace {{ref}} / {{ref|abs}} in all prose with logged values. Returns
    (resolved draft, refs used, unresolved refs)."""
    import copy
    d = copy.deepcopy(draft)
    used, missing = [], []

    def sub(m):
        ref, mod = m.group(1), m.group(2)
        txt = fmt_ref(ref, resolve_ref(ref), absolute=mod == "abs")
        if txt is None:
            missing.append(ref)
            return m.group(0)
        used.append(ref)
        return txt

    for get, put in _text_fields(d):
        put(PH_RE.sub(sub, get()))
    return d, sorted(set(used)), sorted(set(missing))


DATE_RE = re.compile(r"\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*\.?,?\s+(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\b"
                     r"|\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*\.?,?\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(\d{1,2})\b")
MON = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
NUM_RE = re.compile(r"(?<![\w.$-])[-+$]?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\w.])"           # 181,000
                    r"|(?<![\w.$-])[-+$]?\d+(?:\.\d+)?\s?(?:%|pp|bp|k\b|m\b|M\b|bn\b|pt\b|pts\b)"   # 0.3%, 25bp, 144k
                    r"|(?<![\w.$-])[-+]?\d+\.\d+(?![\w.%])")                                    # 55.8


def audit(draft, now=None):
    """Deterministic checks. Returns {issues: [...], ok, house_figures, figure_refs}.
    Figures must come from {{ref}} placeholders that code fills from data/.
    A raw figure in the prose is an issue unless config allows it or the draft
    declares it in house_figures (the strategist's own thresholds or
    estimates, listed publicly on the audit page)."""
    now = now or C.now_et()
    issues = []
    resolved, used, missing = resolve_placeholders(draft)
    for ref in missing:
        issues.append({"type": "figure_ref", "text": ref, "problem": "placeholder does not resolve to logged data"})
    raw = "\n".join(PH_RE.sub(" ", get()) for get, _ in _text_fields(draft))
    allowed = set((C.thresholds().get("audit") or {}).get("allowed_figures", []))
    house = [h for h in draft.get("house_figures", []) or [] if isinstance(h, dict) and h.get("figure")]
    allowed |= {h["figure"].strip() for h in house}
    norm = lambda x: x.replace(" ", "")
    allowed_n = {norm(a) for a in allowed}
    unbound = sorted({m.group(0).strip() for m in NUM_RE.finditer(raw) if norm(m.group(0).strip()) not in allowed_n})
    if unbound:
        issues.append({"type": "figure", "text": ", ".join(unbound[:20]),
                       "problem": "raw figure: write it as a {{ref}} placeholder, or declare it in house_figures if it is a threshold or estimate of your own"})
    blob = "\n".join(get() for get, _ in _text_fields(resolved))
    # 1. weekday/date consistency for any "Fri 13 Nov" / "Friday, Nov 13" mention
    for m in DATE_RE.finditer(blob):
        wd = (m.group(1) or m.group(4))[:3]
        day = int(m.group(2) or m.group(6))
        mon = MON[(m.group(3) or m.group(5))[:3]]
        year = now.year + (1 if mon < now.month - 6 else 0)
        try:
            real = date(year, mon, day).strftime("%a")
        except ValueError:
            issues.append({"type": "date", "text": m.group(0), "problem": "invalid date"})
            continue
        if real != wd:
            issues.append({"type": "date", "text": m.group(0), "problem": f"{day} {(m.group(3) or m.group(5))[:3]} {year} is a {real}"})
        if real in ("Sat", "Sun"):
            issues.append({"type": "date", "text": m.group(0), "problem": "weekend date for a release/meeting"})
    # 2. week-ahead items must exist in the calendar
    cal = C.load_json(C.DATA / "calendar.json", {"events": []})
    cal_reports = {e["report"] for e in cal["events"]}
    for e in draft.get("week_ahead", []):
        if e.get("report") not in cal_reports:
            issues.append({"type": "week_ahead", "text": e.get("report"), "problem": "not in data/calendar.json"})
    # 4. KPI refs resolve
    for k in draft.get("kpis", []):
        if resolve_ref(k.get("ref", "")) is None:
            issues.append({"type": "kpi", "text": k.get("ref"), "problem": "ref does not resolve"})
    missing = [k for k in DRAFT_KEYS if k not in draft]
    if missing:
        issues.append({"type": "schema", "text": ", ".join(missing), "problem": "missing draft keys"})
    issues += direction_checks(draft)
    for e in ledger.validate_calls(draft.get("calls")):
        issues.append({"type": "call", "text": "calls", "problem": e})
    issues += policy_checks(resolved, now)
    return {"issues": issues, "ok": not issues, "checked_at": C.fmt_et(now),
            "house_figures": house, "figure_refs": used,
            "scope": "Internal consistency only: dates, calendar, figures against logged data, direction words against "
                     "logged changes, KPI references, market-pricing records. It does not check that the logged data are complete or current, "
                     "or that the interpretation is right."}


UP_RE = re.compile(r"\b(rose|rise|rises|rising|increased|increase|climbed|jumped|gained|accelerated|up|higher)\b", re.I)
DOWN_RE = re.compile(r"\b(fell|fall|falls|falling|decreased|declined|dropped|slipped|eased|cooled|slowed|down|lower)\b", re.I)
FLAT_RE = re.compile(r"\b(held|holds|unchanged|flat|steady)\b", re.I)


def _change_for(ref):
    """The change behind a placeholder: the value itself for a change metric,
    else the same part's .diff / chg_5d if logged (to judge 'held at {{level}}')."""
    v = resolve_ref(ref)
    if ref.startswith("markets:"):
        series, _, field = ref.split(":", 1)[1].partition(".")
        return v if field.startswith("chg_") else resolve_ref(f"markets:{series}.chg_5d")
    path, _, key = ref.partition(":")
    part, _, t = key.rpartition(".")
    if t in ("diff", "chg_pct", "change_bp"):
        return v
    if t == "level" and part:
        return resolve_ref(f"{path}:{part}.diff")
    return None


def direction_checks(draft):
    """Direction words next to a figure must match the sign of its change:
    'continuing claims held at {{...level}}' when the logged change is +33k is
    an issue (W49), as is 'rose' with a negative change."""
    issues = []
    for get, _ in _text_fields(draft):
        text = get()
        for m in PH_RE.finditer(text):
            ch = _change_for(m.group(1))
            if not isinstance(ch, (int, float)):
                continue
            window = text[max(0, m.start() - 45):m.start()]
            window = PH_RE.sub(" ", window)
            words = [(w.start(), kind) for kind, rx in (("up", UP_RE), ("down", DOWN_RE), ("flat", FLAT_RE))
                     for w in rx.finditer(window)]
            if not words:
                continue
            kind = max(words)[1]
            bad = (kind == "up" and ch < 0) or (kind == "down" and ch > 0) or (kind == "flat" and abs(ch) > 1e-9)
            if bad:
                issues.append({"type": "direction", "text": text[max(0, m.start() - 45):m.end()].strip(),
                               "problem": f"'{kind}' wording but the logged change is {ch:+g}"})
    return issues


BANK_RE = {"fed": re.compile(r"\b(FOMC|Fed)\b"), "ecb": re.compile(r"\bECB\b"),
           "boe": re.compile(r"\b(BoE|Bank of England)\b")}


def policy_checks(draft, now):
    """A meeting in the next 10 days that the prose discusses needs a market-
    pricing record, and a policy_view row that states the house call against
    it. A house call that differs from the market must say so and why."""
    issues = []
    text = "\n".join(get() for get, _ in _text_fields(draft))
    views = {(v.get("bank"), v.get("meeting")): v for v in draft.get("policy_view", []) or [] if isinstance(v, dict)}
    for bank, meeting in expectations.upcoming(now, 10):
        name = expectations.BANK_NAMES.get(bank, bank)
        rec = expectations.load(bank, meeting)
        discussed = bool(BANK_RE[bank].search(text))
        if discussed and rec is None:
            issues.append({"type": "policy", "text": f"{name} {meeting}",
                           "problem": "discussed without a market-pricing record (run tools.expectations)"})
            continue
        if rec is None:
            continue
        v = views.get((bank, meeting))
        if v is None:
            issues.append({"type": "policy", "text": f"{name} {meeting}",
                           "problem": "policy_view row missing: state the house call next to market pricing"})
            continue
        mkt = (rec.get("market") or {}).get("move_bp")
        if mkt is None:
            mkt = (rec.get("survey") or {}).get("median_bp")
        house = v.get("house_bp")
        if not isinstance(house, (int, float)):
            issues.append({"type": "policy", "text": f"{name} {meeting}", "problem": "policy_view.house_bp must be a number"})
        elif isinstance(mkt, (int, float)) and abs(house - mkt) > 1e-9 and not (v.get("why") or "").strip():
            issues.append({"type": "policy", "text": f"{name} {meeting}",
                           "problem": f"house call {house:+.0f}bp differs from market {mkt:+.0f}bp: say why in policy_view.why"})
    return issues


def _policy_rows(draft, now):
    rows = []
    views = {(v.get("bank"), v.get("meeting")): v for v in draft.get("policy_view", []) or [] if isinstance(v, dict)}
    for bank, meeting in expectations.upcoming(now, 14):
        rec = expectations.load(bank, meeting)
        v = views.get((bank, meeting)) or {}
        mkt = None if rec is None else ((rec.get("market") or {}).get("move_bp")
                                        if (rec.get("market") or {}).get("move_bp") is not None
                                        else (rec.get("survey") or {}).get("median_bp"))
        house = v.get("house_bp")
        rows.append({"bank": bank, "meeting": meeting, "name": expectations.BANK_NAMES.get(bank, bank),
                     "market_line": expectations.summary_line(rec) if rec else "no market-pricing record",
                     "market_bp": mkt, "house_bp": house,
                     "differs": isinstance(house, (int, float)) and isinstance(mkt, (int, float)) and abs(house - mkt) > 1e-9,
                     "why": v.get("why", "")})
    return rows


def data_cutoff(now):
    """What the report could see: market data end, last collector run, and any
    tier-1/2 release that landed after the market data end."""
    m = C.load_json(C.DATA / "markets_latest.json", {}) or {}
    st = C.load_json(C.DATA / "state.json", {"collectors": {}}) or {}
    runs = [c.get("last_success") for c in (st.get("collectors") or {}).values() if c.get("last_success")]
    mon, _ = _week_bounds(now)
    after = []
    if m.get("as_of"):
        for rec in store.releases():
            if rec.get("status") == "baseline" or rec.get("tier", 3) > 2:
                continue
            t = C.parse_et(rec.get("detected_at"))
            if t and t.date() > date.fromisoformat(m["as_of"]) and t.date() >= mon and t <= now:
                after.append(f"{rec.get('name', rec['report'])} ({rec['ref']})")
    return {"generated_at": C.fmt_et(now), "markets_as_of": m.get("as_of"),
            "last_collector_run": max(runs) if runs else None, "released_after_market_data": sorted(set(after))}


def finalize(draft, now=None):
    now = now or C.now_et()
    rep = audit(draft, now)
    draft, _, _ = resolve_placeholders(draft)
    cal = {e["report"]: e for e in reversed(C.load_json(C.DATA / "calendar.json", {"events": []})["events"])
           if e["date"] >= now.date().isoformat()}
    names = {rid: r["name"] for rid, (_, r) in C.report_index().items()}
    wa = []
    for e in draft.get("week_ahead", []):
        ev = cal.get(e.get("report"))
        wa.append({"report": e.get("report"), "name": names.get(e.get("report"), e.get("report")),
                   "date": ev["date"] if ev else None, "weekday": ev["weekday"] if ev else None,
                   "time_et": ev.get("time_et") if ev else None,
                   "date_source": ev["source"] if ev else "unknown", "why": e.get("why", "")})
    wa.sort(key=lambda x: (x["date"] or "9999", x["time_et"] or ""))
    kpis = [{"label": k["label"], "ref": k["ref"], "value": resolve_ref(k["ref"]), "unit": k.get("unit", "")}
            for k in draft.get("kpis", [])]
    h = store.health(now)
    fr = h.get("freshness") or {}
    health_line = (f"freshness verified against expected releases: {len(fr.get('arrived', []))} of {fr.get('expected', 0)} "
                   f"calendar releases since {fr.get('since')} arrived, none missing; collectors ran with no errors"
                   + (f"; still awaiting {', '.join(a['name'] for a in fr['awaiting'])}" if fr.get("awaiting") else "")
                   if h["all_ok"] else h["alert_text"])
    out = dict(draft)
    _, fri = _week_bounds(now)
    prev = C.load_json(SYN_DIR / f"{C.iso_week(now.date())}.json")
    if prev and prev.get("corrections"):
        # a re-issue keeps the edition's correction history visible
        out["corrections"] = prev["corrections"] + [{
            "date": now.date().isoformat(), "corrected_at": C.fmt_et(now),
            "summary": "Edition re-issued from the updated pipeline (revisions, freshness check, market pricing, "
                       "figure placeholders). The text above replaces the corrected edition.",
            "items": [], "sources": [], "replaced": {"regime": prev.get("regime")}}]
    out.update({"week": C.iso_week(now.date()), "week_ending": fri.isoformat(), "week_ahead": wa, "kpis": kpis,
                "swarm_health": health_line, "health": h, "audit": rep, "finalized_at": C.fmt_et(now),
                "policy_pricing": _policy_rows(draft, now), "data_cutoff": data_cutoff(now)})
    C.save_json(SYN_DIR / f"{out['week']}.json", out)
    ledger.record(out, now)
    return out


def _get_path(d, key):
    cur = d
    for part in key.split("."):
        cur = cur[int(part)] if isinstance(cur, list) else cur.get(part)
    return cur


def _set_path(d, key, value):
    parts = key.split(".")
    cur = d
    for part in parts[:-1]:
        cur = cur[int(part)] if isinstance(cur, list) else cur[part]
    last = parts[-1]
    if isinstance(cur, list):
        cur[int(last)] = value
    else:
        cur[last] = value


def correct(week, patch, now=None):
    """Apply a correction to a finalized edition. patch = {summary, items: [...],
    sources: [...], set: {"executive_summary": "...", "narrative.1.body": "...",
    "policy_view": [...]}}. String values may use {{ref}} placeholders. The
    replaced values are kept in the correction entry; the original audit stays
    as it was (it describes the original edition)."""
    now = now or C.now_et()
    path = SYN_DIR / f"{week}.json"
    s = C.load_json(path)
    if s is None:
        raise SystemExit(f"no edition {week}")
    if not patch.get("summary") or not patch.get("set"):
        raise SystemExit("patch needs summary and set")
    tmp = {"executive_summary": "", "_set": {k: v for k, v in patch["set"].items() if isinstance(v, str)}}
    missing = []
    for k, v in list(tmp["_set"].items()):
        resolved, _, miss = resolve_placeholders({"executive_summary": v})
        tmp["_set"][k] = resolved["executive_summary"]
        missing += miss
    if missing:
        raise SystemExit(f"unresolved placeholders: {sorted(set(missing))}")
    replaced = {}
    for k, v in patch["set"].items():
        replaced[k] = _get_path(s, k)
        _set_path(s, k, tmp["_set"].get(k, v))
    if "policy_view" in patch["set"]:
        s["policy_pricing"] = _policy_rows(s, C.parse_et(s.get("finalized_at")) or now)
        ledger.record(s, now)
    s.setdefault("corrections", []).append({
        "date": now.date().isoformat(), "corrected_at": C.fmt_et(now), "summary": patch["summary"],
        "items": patch.get("items", []), "sources": patch.get("sources", []), "replaced": replaced})
    C.save_json(path, s)
    return s


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    now = None
    if "--now" in argv:
        now = C.now_et(argv[argv.index("--now") + 1])
    if argv[0] == "digest":
        print(json.dumps(digest(now), indent=1, ensure_ascii=False))
    elif argv[0] == "audit":
        print(json.dumps(audit(C.load_json(argv[1]), now), indent=2))
    elif argv[0] == "correct":
        out = correct(argv[1], C.load_json(argv[2]), now)
        print(json.dumps({"saved": f"data/synthesis/{out['week']}.json", "corrections": len(out["corrections"])}, indent=2))
    elif argv[0] == "finalize":
        out = finalize(C.load_json(argv[1]), now)
        print(json.dumps({"saved": f"data/synthesis/{out['week']}.json", "audit": out["audit"],
                          "swarm_health": out["swarm_health"]}, indent=2))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
