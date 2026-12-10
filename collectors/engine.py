"""Collector engine: one pass over config/domains.json.

Writes figures to data/releases/**, keeps data/state.json (dedup baseline +
collector health) and queues anything new in data/pending/ for the
macro-release routine. Numbers come from official APIs only; the LLM never
types a figure for an API-backed report.

    python -m collectors.engine                 # normal run
    python -m collectors.engine --seed          # first run: set baselines, queue nothing
    python -m collectors.engine --domain inflation --dry-run
    python -m collectors.engine --now "2026-10-07 09:00"
"""
import argparse
import calendar as cal
import json
import os
import re
import sys
from datetime import date, timedelta

from collectors import common as C
from collectors import queue as Q

STATE = C.DATA / "state.json"
MARKETS_LATEST = C.DATA / "markets_latest.json"
CALENDAR = C.DATA / "calendar.json"

DECISION_GRACE_MIN = 30  # minutes after the decision time before we look for the new rate


# ---------- metric maths ----------

def _value_at(series, d):
    """Latest observation on or before d."""
    best = None
    for dt, v in series:
        if dt <= d:
            best = (dt, v)
        else:
            break
    return best


def _prev(series, d):
    prior = None
    for dt, v in series:
        if dt >= d:
            break
        prior = (dt, v)
    return prior


def _year_ago(series, d, freq):
    if freq in ("monthly", "quarterly"):
        target = date(d.year - 1, d.month, 1)
        for dt, v in series:
            if dt == target:
                return dt, v
        return None
    return _value_at(series, d - timedelta(days=364))


def _r(x, nd=3):
    return None if x is None else round(x, nd)


def part_metrics(part, main, yoy_series, at, freq):
    """Compute a part's transforms for the observation at date `at`."""
    scale = part.get("scale", 1.0)
    cur = _value_at(main, at)
    if cur is None:
        return {}
    prev = _prev(main, cur[0])
    out = {}
    for t in part["transforms"]:
        if t == "level":
            out[t] = _r(cur[1] * scale)
        elif t == "diff":
            out[t] = _r((cur[1] - prev[1]) * scale) if prev else None
        elif t == "chg_pct":
            out[t] = _r((cur[1] / prev[1] - 1.0) * 100.0) if prev and prev[1] else None
        elif t == "yoy_pct":
            ys = yoy_series or main
            c2 = _value_at(ys, cur[0])
            if c2 and c2[0] != cur[0]:
                c2 = None  # y/y series not posted for this period yet: no mixed-period ratio
            ya = _year_ago(ys, cur[0], freq)
            out[t] = _r((c2[1] / ya[1] - 1.0) * 100.0) if c2 and ya and ya[1] else None
    return out


def compute_series_report(rep, series_map, at=None):
    """-> (ref_date, metrics, prior_metrics, part_dates). Reference date =
    latest date of the first part's main series (or `at`, to recompute an
    older period). Each part's prior is that part's own previous
    observation: weekly continuing claims run a week behind initial claims,
    and pairing both weeks with the same continuing value hid its change.
    part_dates lists parts whose observation date differs from the ref."""
    parts = rep["parts"]
    first = next(iter(parts.values()))
    main_first = series_map[first["id"]]
    if not main_first:
        raise RuntimeError(f"no data for {first['id']}")
    ref = at or main_first[-1][0]
    metrics, prior, part_dates = {}, {}, {}
    for name, part in parts.items():
        main = series_map.get(part["id"], [])
        yoy = series_map.get(part.get("yoy_id")) if part.get("yoy_id") else None
        cur = _value_at(main, ref)
        if cur is None:
            continue
        if cur[0] != ref:
            part_dates[name] = cur[0].isoformat()
        for k, v in part_metrics(part, main, yoy, cur[0], rep["freq"]).items():
            metrics[f"{name}.{k}"] = v
        prev = _prev(main, cur[0])
        if prev:
            for k, v in part_metrics(part, main, yoy, prev[0], rep["freq"]).items():
                prior[f"{name}.{k}"] = v
    return ref, metrics, prior, part_dates


# ---------- fetchers ----------

def fetch_series_map(rep, now):
    ids = []
    for p in rep["parts"].values():
        ids.append(p["id"])
        if p.get("yoy_id"):
            ids.append(p["yoy_id"])
    if rep["source"] == "bls":
        return C.bls_series(ids, now.year - 2, now.year)
    if rep["source"] == "umich":
        return umich_map(rep)
    return {i: C.fred_csv(i) for i in ids}


def umich_series(sid):
    """'<table>:<col>' from the survey's data files. These hold finals only."""
    table, _, col = sid.partition(":")
    return C.umich_csv(table, int(col or 1))


def umich_map(rep, front=None):
    """Data-file series (finals) plus the front page's newer month, which is
    the preliminary reading until the final is posted. `_vintage` maps each
    month to preliminary/final for the record's `vintage`. A front-page value
    that can't be read is left out (that part then shows its own older date
    in part_dates) rather than guessed."""
    smap = {p["id"]: umich_series(p["id"]) for p in rep["parts"].values()}
    smap["_vintage"] = {}
    if front is None:
        try:
            front = C.umich_front()
        except Exception:
            front = None
    if front and front.get("_unparsed"):
        print(f"UMICH front page: could not read {json.dumps(front['_unparsed'])}", file=sys.stderr)
    first = smap[next(iter(rep["parts"].values()))["id"]]
    if front and (not first or front["month"] > first[-1][0]):
        for name, part in rep["parts"].items():
            v = front.get(name)
            if isinstance(v, (int, float)):
                smap[part["id"]] = smap[part["id"]] + [(front["month"], v)]
        smap["_vintage"][front["month"]] = front["vintage"]
    return smap


def vintage_label(rep, smap, ref_d):
    """'preliminary' or 'final' for reports that publish both (UMich), else
    None. Months from the data files are finals."""
    if rep.get("source") != "umich":
        return None
    return (smap or {}).get("_vintage", {}).get(ref_d, "final")


def fetch_boe_rate():
    html = C.http_get("https://www.bankofengland.co.uk/monetary-policy/upcoming-mpc-dates")
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
    m = re.search(r"Current Bank Rate\s*([0-9]+(?:\.[0-9]+)?)%", text)
    return float(m.group(1)) if m else None


# ---------- due-date rules for web reports ----------

def due_date(rule, y, m):
    r = rule["rule"]
    if r == "nth_business_day":
        return C.business_days_in_month(y, m)[rule["n"] - 1]
    if r == "nth_weekday":
        days = [date(y, m, d) for d in range(1, cal.monthrange(y, m)[1] + 1)]
        hits = [d for d in days if d.weekday() == rule["weekday"]]
        return hits[rule["n"] - 1]
    if r == "last_weekday":
        last = date(y, m, cal.monthrange(y, m)[1])
        while last.weekday() != rule["weekday"]:
            last -= timedelta(days=1)
        return last
    if r == "day_of_month":
        d = date(y, m, min(rule["day"], cal.monthrange(y, m)[1]))
        while d.weekday() >= 5:
            d += timedelta(days=1)
        return d
    raise ValueError(f"unknown due rule {r}")


# ---------- state helpers ----------

def load_state():
    return C.load_json(STATE, {"reports": {}, "collectors": {}})


def release_path(domain_id, report_id, ref):
    return C.DATA / "releases" / domain_id / report_id / f"{ref}.json"


def _queue(item):
    return Q.add(item)


def _new_release(domain, rep, ref, now, **kw):
    rec = {
        "domain": domain["id"],
        "report": rep["id"],
        "name": rep["name"],
        "ref": ref,
        "tier": rep.get("tier", 3),
        "detected_at": C.fmt_et(now),
        "source": rep.get("source", "web"),
        "source_url": rep.get("release_url"),
        "metrics": {},
        "prior": {},
        "verified": rep.get("type") != "web",
        "consensus": None,
        "consensus_source": None,
        "surprise": None,
        "read": None,
        "status": "pending_analysis",
    }
    rec.update(kw)
    return rec


# ---------- per-type collection ----------

CONTEXT_PERIODS = {"monthly": 36, "quarterly": 16, "weekly": 104}


def series_context(rep, smap, ref_d):
    """Longer history than the analyst's last-3-release window, from the
    series already downloaded: 3-period average and the last period that was
    as low / as high as now. 'first negative print' claims came from the
    analyst seeing only 3 logged releases."""
    n = CONTEXT_PERIODS.get(rep["freq"], 36)
    first = next(iter(rep["parts"].values()))
    dates = [d for d, _ in smap.get(first["id"], []) if d <= ref_d][-(n + 1):]
    if len(dates) < 2:
        return None
    hist = {}
    for d in dates:
        _, m, _, _ = compute_series_report(rep, smap, at=d)
        for k, v in m.items():
            if isinstance(v, (int, float)):
                hist.setdefault(k, []).append((d, v))
    out = {"window_from": dates[0].isoformat(), "periods": len(dates) - 1, "metrics": {}}
    for k, pts in hist.items():
        if not pts or pts[-1][0] != ref_d:
            continue
        cur = pts[-1][1]
        earlier = pts[:-1]
        low = next((d for d, v in reversed(earlier) if v <= cur), None)
        high = next((d for d, v in reversed(earlier) if v >= cur), None)
        last3 = [v for _, v in pts[-3:]]
        vals = [v for _, v in pts]
        rank = 100.0 * sum(1 for v in vals[:-1] if v < cur) / max(1, len(vals) - 1)
        out["metrics"][k] = {
            "avg_3": _r(sum(last3) / len(last3)),
            "pct_rank": round(rank),
            "min": _r(min(vals)), "max": _r(max(vals)),
            "last_as_low": low.isoformat() if low else f"lowest since at least {dates[0].isoformat()}",
            "last_as_high": high.isoformat() if high else f"highest since at least {dates[0].isoformat()}",
        }
    return out


REVISION_LOOKBACK = 3   # logged periods re-checked on every run
EPS = 1e-6


def _changed(old, new):
    """{key: (old, new)} for metrics whose value moved. A value appearing where
    there was none (a late y/y input) is a fill, not a revision."""
    out = {}
    for k, v in (new or {}).items():
        o = (old or {}).get(k)
        if isinstance(v, (int, float)) and isinstance(o, (int, float)) and abs(v - o) > EPS:
            out[k] = (o, v)
    return out


def fill_yoy_gaps(rep, ref_d, rec, fetch=None):
    """A y/y our maths can't produce (year-ago month missing at the source)
    is taken from the agency's own published 12-month change when the part
    names one (yoy_fallback_bls); otherwise the gap is recorded in
    rec['gaps'] so reads and the weekly report say y/y is unavailable
    instead of skipping it silently."""
    missing = {name: part for name, part in rep["parts"].items()
               if "yoy_pct" in part.get("transforms", []) and rec["metrics"].get(f"{name}.yoy_pct") is None}
    if not missing:
        return
    ids = {part["yoy_fallback_bls"]: name for name, part in missing.items() if part.get("yoy_fallback_bls")}
    got = {}
    if ids and rep.get("freq") == "monthly":
        try:
            got = (fetch or C.bls_pct12)(list(ids), ref_d.year - 1, ref_d.year)
        except Exception as e:  # the fallback is best effort
            rec.setdefault("gaps", {})["_bls_error"] = f"{type(e).__name__}: {e}"[:200]
    for name in missing:
        key = f"{name}.yoy_pct"
        sid = missing[name].get("yoy_fallback_bls")
        val = (got.get(sid) or {}).get(ref_d) if sid else None
        if val is not None:
            rec["metrics"][key] = val
            rec.setdefault("metric_sources", {})[key] = f"BLS published 12-month change ({sid})"
        else:
            rec.setdefault("gaps", {})[key] = "y/y unavailable: the year-ago observation is missing at the source"


def collect_series(domain, rep, now, rstate, seed, smap=None):
    smap = smap if smap is not None else fetch_series_map(rep, now)
    ref_d, metrics, prior, part_dates = compute_series_report(rep, smap)
    ref = C.ref_period(ref_d, rep["freq"])
    last = rstate.get("last_ref")
    if last is not None and ref <= last:
        return None
    rec = _new_release(domain, rep, ref, now, metrics=metrics, prior=prior)
    fill_yoy_gaps(rep, ref_d, rec)
    rec["context"] = series_context(rep, smap, ref_d)
    if part_dates:
        rec["part_dates"] = part_dates
    vin = vintage_label(rep, smap, ref_d)
    if vin:
        rec["vintage"] = vin
    if seed:
        rec["status"] = "baseline"
    return rec


def scan_revisions(domain, rep, smap, now, skip_ref=None, rstate=None):
    """Recompute the last REVISION_LOOKBACK logged periods from the current
    vintage. Changed figures replace the stored ones; the replaced values are
    kept in rec['vintages']. Returns [{ref, key, old, new, latest}], where
    latest marks the newest logged period (a GDP second estimate, a UMich
    final). Fills (None -> value) and a preliminary turning final are
    written silently."""
    base = C.DATA / "releases" / domain["id"] / rep["id"]
    files = sorted(base.glob("*.json"))
    if not files:
        return []
    newest = files[-1].stem
    out = []
    for path in files[-REVISION_LOOKBACK:]:
        ref = path.stem
        if ref == skip_ref:
            continue
        rec = C.load_json(path)
        try:
            ref_d = C.ref_date(ref, rep["freq"])
            _, metrics, prior, part_dates = compute_series_report(rep, smap, at=ref_d)
        except Exception:
            continue
        if not metrics:
            continue
        moved = _changed(rec.get("metrics"), metrics)
        filled = {k: v for k, v in metrics.items()
                  if v is not None and (rec.get("metrics") or {}).get(k) is None}
        vin = vintage_label(rep, smap, ref_d)
        went_final = vin == "final" and rec.get("vintage") == "preliminary"
        dates_changed = (rec.get("part_dates") or {}) != (part_dates or {})
        if not (moved or filled or went_final or dates_changed):
            continue
        if (moved or went_final) and rstate is not None:
            rstate["last_detected"] = C.fmt_et(now)   # a new vintage arrived (freshness check)
            if went_final:
                rstate["last_detected_final"] = C.fmt_et(now)
        if moved:
            rec.setdefault("vintages", []).append({
                "replaced_at": C.fmt_et(now), "vintage": rec.get("vintage"),
                "metrics": {k: o for k, (o, _) in moved.items()}})
            rec["revised_at"] = C.fmt_et(now)
            for k, (o, n) in moved.items():
                out.append({"ref": ref, "key": k, "old": o, "new": n, "latest": ref == newest})
        rec["metrics"] = {**(rec.get("metrics") or {}), **moved_new(moved), **filled}
        # which parts sit on an older date than the ref: recomputed with the figures,
        # so a part that caught up (UMich 5y on the front page) loses its stale date
        if part_dates:
            rec["part_dates"] = part_dates
        else:
            rec.pop("part_dates", None)
        if vin:
            rec["vintage"] = vin
        C.save_json(path, rec)
    return out


def moved_new(moved):
    return {k: n for k, (_, n) in moved.items()}


def collect_decision(domain, rep, now, rstate, seed, cal_data):
    bank = rep["bank"]
    meetings = sorted((cal_data.get("cb_meetings") or {}).get(bank, []))
    today = now.date()
    h, mi = map(int, C.decision_time_et(bank, today).split(":"))
    grace = h + (mi + DECISION_GRACE_MIN) / 60
    held = [m for m in meetings
            if date.fromisoformat(m) < today
            or (date.fromisoformat(m) == today and now.hour + now.minute / 60 >= grace)]
    if not held:
        return None
    meeting = held[-1]
    last = rstate.get("last_ref")
    if last is not None and meeting <= last:
        return None
    md = date.fromisoformat(meeting)
    metrics, prior = {}, {}
    if rep["source"] == "fred":
        s = C.fred_csv(rep["rate_id"])
        after = _value_at(s, md + timedelta(days=1)) or _value_at(s, md)
        before = _value_at(s, md - timedelta(days=1))
        if after and after[0] <= md:
            # FRED carries the old target on the meeting day itself; the new one is
            # dated the day after. Wait for an observation past the meeting.
            after = None
        if after is None:
            return None
        metrics["rate.level"] = after[1]
        if before:
            prior["rate.level"] = before[1]
            metrics["rate.change_bp"] = _r((after[1] - before[1]) * 100, 1)
        if rep.get("rate_lower_id"):
            lo = _value_at(C.fred_csv(rep["rate_lower_id"]), md + timedelta(days=1))
            if lo:
                metrics["rate_lower.level"] = lo[1]
    elif rep["source"] == "boe_page":
        rate = fetch_boe_rate()
        if rate is None:
            raise RuntimeError("BoE Bank Rate not found on page")
        metrics["rate.level"] = rate
        if rstate.get("last_rate") is not None:
            prior["rate.level"] = rstate["last_rate"]
            metrics["rate.change_bp"] = _r((rate - rstate["last_rate"]) * 100, 1)
        rstate["last_rate"] = rate
    rec = _new_release(domain, rep, meeting, now, metrics=metrics, prior=prior,
                       needs_fetch=rep.get("fields", []))
    if seed:
        rec["status"] = "baseline"
    return rec


def _released(rep, now):
    """True once a web report's release time (time_et, ET) has passed today.
    Without a time, from 08:30 ET. ISM used to be queued at midnight before its
    10:00 release."""
    h, m = map(int, (rep.get("time_et") or "08:30").split(":"))
    return (now.hour, now.minute) >= (h, m)


def collect_web(domain, rep, now, rstate, seed):
    today = now.date()
    candidates = []
    for back in (1, 0):
        mstart = C.add_months(date(today.year, today.month, 1), -back)
        due = due_date(rep["due_rule"], mstart.year, mstart.month)
        if due < today or (due == today and _released(rep, now)):
            ref_d = C.add_months(mstart, -rep.get("ref_lag_months", 1))
            candidates.append((due, C.ref_period(ref_d, "monthly")))
    if not candidates:
        return None
    due, ref = candidates[-1]
    last = rstate.get("last_ref")
    if last is not None and ref <= last:
        return None
    rec = _new_release(domain, rep, ref, now, due_date=due.isoformat(),
                       needs_fetch=rep.get("fields", []))
    if seed:
        rec["status"] = "baseline"
    return rec


CURVE_IDENTITIES = {"curve_10y2y": ("ust_10y", "ust_2y"), "curve_10y3m": ("ust_10y", "ust_3m")}


def snapshot_levels(rep, series, look, lagging_days):
    """One as-of date for every series. FRED posts H.15 yields a day after the
    spreads, curves and VIX; taking each series' own last value mixed two days.
    as_of = the latest date every current series has. A series more than
    `lagging_days` behind the freshest (e.g. the weekly-posted dollar index)
    keeps its own date and is marked lagging. The window is `look` business
    days as calendar weeks, so chg_5d is the same weekday a week earlier."""
    last = {k: s[-1][0] for k, s in series.items()}
    out = {"as_of": None, "series": {}, "issues": []}
    if not last:
        return out
    newest = max(last.values())
    current = [k for k, d in last.items() if (newest - d).days <= lagging_days]
    as_of = min(last[k] for k in current)
    points = set(rep.get("points_series", []))
    for key, s in series.items():
        lagging = key not in current
        cur = _value_at(s, last[key] if lagging else as_of)
        prev1 = _prev(s, cur[0]) or cur
        back = _value_at(s, cur[0] - timedelta(days=round(look * 7 / 5))) or s[0]
        mult = 1 if key in points else 100  # rates move in bp, indices in points
        out["series"][key] = {
            "id": rep["series"][key], "date": cur[0].isoformat(), "level": cur[1],
            "unit": "pts" if key in points else "bp",
            "chg_1d": _r((cur[1] - prev1[1]) * mult, 1),
            f"chg_{look}d": _r((cur[1] - back[1]) * mult, 1),
            f"level_{look}d_ago": back[1],
            "base_date": back[0].isoformat(),
        }
        if lagging:
            out["series"][key]["lagging"] = True
            out["issues"].append(f"{key} lags: last value {last[key].isoformat()}, snapshot as of {as_of.isoformat()}")
    out["as_of"] = as_of.isoformat()
    lv = {k: v["level"] for k, v in out["series"].items()}
    for curve, (long_, short) in CURVE_IDENTITIES.items():
        if all(k in lv for k in (curve, long_, short)) and abs(lv[long_] - lv[short] - lv[curve]) > 0.015:
            out["issues"].append(f"{curve} {lv[curve]:.2f} != {long_} - {short} = {lv[long_] - lv[short]:.2f}: mixed dates")
    return out


def collect_snapshot(domain, rep, now, rstate, seed, thr, dry_run=False):
    mt = thr["markets"]
    look = mt["lookback_days"]
    fetched = {key: C.fred_csv(sid, years=1) for key, sid in rep["series"].items()}
    latest = snapshot_levels(rep, {k: s for k, s in fetched.items() if s}, look, mt.get("lagging_days", 4))
    latest["updated_at"] = C.fmt_et(now)
    if not dry_run:
        C.save_json(MARKETS_LATEST, latest)

    signals = []
    for key, bp in mt["move_bp"].items():
        s = latest["series"].get(key)
        if s and abs(s[f"chg_{look}d"] or 0) >= bp:
            signals.append(f"{key} {s[f'chg_{look}d']:+.0f}{s['unit']} over {look}d (level {s['level']:.2f})")
    for key in mt.get("sign_change", []):
        s = latest["series"].get(key)
        if s and (s["level"] > 0) != (s[f"level_{look}d_ago"] > 0):
            signals.append(f"{key} crossed zero ({s[f'level_{look}d_ago']:+.2f} -> {s['level']:+.2f})")
    ref = latest["as_of"]
    fed_key = mt.get("fedwatch_trigger")
    fed_s = latest["series"].get(fed_key, {})
    fedwatch = abs(fed_s.get(f"chg_{look}d") or 0) >= mt["move_bp"].get(fed_key, 999)
    if not signals or seed:
        return None
    # one material-move release per week at most: dedup on ISO week
    week = C.iso_week(date.fromisoformat(ref))
    if rstate.get("last_ref") and rstate["last_ref"] >= week:
        return None
    metrics = {k: v["level"] for k, v in latest["series"].items()}
    return _new_release(domain, rep, week, now, metrics=metrics, signals=signals,
                        fedwatch_check_needed=fedwatch, as_of=ref)


# ---------- main loop ----------

def run(domain_filter=None, seed=False, dry_run=False, now=None):
    now = now or C.now_et()
    thr = C.thresholds()
    state = load_state()
    cal_data = C.load_json(CALENDAR, {})
    summary = {"run_at": C.fmt_et(now), "new": [], "revisions": [], "errors": [], "seed": seed}

    for domain in C.domains_config():
        if domain_filter and domain["id"] != domain_filter:
            continue
        dstate = state["collectors"].setdefault(domain["id"], {})
        dstate["last_run"] = C.fmt_et(now)
        domain_ok = True
        for rep in domain["reports"]:
            rstate = state["reports"].setdefault(rep["id"], {})
            try:
                t = rep["type"]
                revisions = []
                if t == "series":
                    smap = fetch_series_map(rep, now)
                    rec = collect_series(domain, rep, now, rstate, seed, smap)
                    if not seed and not dry_run:
                        revisions = scan_revisions(domain, rep, smap, now, rstate=rstate)
                        if revisions:
                            summary["revisions"].append({"report": rep["id"], "changes": revisions})
                elif t == "decision":
                    rec = collect_decision(domain, rep, now, rstate, seed, cal_data)
                elif t == "web":
                    rec = collect_web(domain, rep, now, rstate, seed)
                elif t == "snapshot":
                    rec = collect_snapshot(domain, rep, now, rstate, seed, thr, dry_run)
                else:
                    raise ValueError(f"unknown type {t}")
                rstate["last_checked"] = C.fmt_et(now)
                rstate.pop("error", None)
                if rec is None:
                    # a revised latest period (GDP second estimate, UMich final) goes back
                    # to the analyst; older periods' revisions ride on the next release
                    latest = sorted({c["ref"] for c in revisions if c["latest"]})
                    for ref in latest:
                        path = release_path(domain["id"], rep["id"], ref)
                        old = C.load_json(path)
                        if old.get("status") == "baseline":
                            continue
                        old["revision"] = [c for c in revisions if c["ref"] == ref]
                        C.save_json(path, old)
                        if _queue({
                            "domain": domain["id"], "report": rep["id"], "ref": ref, "kind": "revision",
                            "path": str(path.relative_to(C.ROOT)), "needs_fetch": False,
                            "tier": old.get("tier", rep.get("tier", 3)), "detected_at": C.fmt_et(now),
                        }):
                            summary["new"].append({"report": rep["id"], "ref": ref, "status": "revision"})
                        rstate["last_detected"] = C.fmt_et(now)
                    continue
                if revisions:
                    rec["revisions"] = revisions
                path = release_path(domain["id"], rep["id"], rec["ref"])
                if not dry_run:
                    # a seeded web report has no figures yet: keep only the dedup baseline
                    if not path.exists() and not (seed and t == "web"):
                        C.save_json(path, rec)
                    rstate["last_ref"] = rec["ref"]
                    rstate["last_detected"] = C.fmt_et(now)
                    if rec.get("vintage"):
                        rstate[f"last_detected_{rec['vintage']}"] = C.fmt_et(now)
                    if not seed:
                        _queue({
                            "domain": domain["id"], "report": rep["id"], "ref": rec["ref"],
                            "path": str(path.relative_to(C.ROOT)),
                            "needs_fetch": bool(rec.get("needs_fetch")),
                            "tier": rec["tier"], "detected_at": rec["detected_at"],
                        })
                summary["new"].append({"report": rep["id"], "ref": rec["ref"], "status": rec["status"]})
            except Exception as e:  # one broken source never stops the run
                domain_ok = False
                rstate["error"] = f"{type(e).__name__}: {e}"[:300]
                summary["errors"].append({"report": rep["id"], "error": rstate["error"]})
        if domain_ok:
            dstate["last_success"] = C.fmt_et(now)
            dstate.pop("error", None)
        else:
            dstate["error"] = "one or more reports failed; see reports[*].error"

    if not dry_run:
        C.save_json(STATE, state)
    summary["pending_total"] = len(Q.items())
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--domain")
    ap.add_argument("--seed", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    summary = run(a.domain, a.seed, a.dry_run, C.now_et(a.now) if a.now else None)
    print(json.dumps(summary, indent=2))
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a") as fh:
            fh.write(f"new_count={len([n for n in summary['new'] if n['status'] != 'baseline'])}\n")
            fh.write(f"pending_total={summary['pending_total']}\n")
            fh.write(f"error_count={len(summary['errors'])}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
