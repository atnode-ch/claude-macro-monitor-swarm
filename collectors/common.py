"""Shared plumbing for collectors and tools. Stdlib only, so the GitHub Action
and a Claude routine can both run it without installing anything."""
import csv
import io
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover
    ET = None

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
DATA = ROOT / "data"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"


# ---------- files ----------

def load_json(path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    with p.open(encoding="utf-8") as fh:
        return json.load(fh)


def save_json(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2, ensure_ascii=False, sort_keys=False)
        fh.write("\n")
    tmp.replace(p)


def domains_config():
    return load_json(CONFIG / "domains.json")["domains"]


def thresholds():
    return load_json(CONFIG / "thresholds.json")


def deployment():
    """config/deployment.json, falling back to the example so tests and a fresh
    clone still run."""
    return load_json(CONFIG / "deployment.json") or load_json(CONFIG / "deployment.example.json")


def report_index():
    """{report_id: (domain_cfg, report_cfg)}"""
    out = {}
    for d in domains_config():
        for r in d["reports"]:
            out[r["id"]] = (d, r)
    return out


# ---------- time ----------

def now_et(override=None):
    if override:
        dt = datetime.strptime(override, "%Y-%m-%d %H:%M")
        return dt.replace(tzinfo=ET) if ET else dt
    return datetime.now(ET) if ET else datetime.now()


# Policy decision release times in each bank's own time zone.
CB_DECISION_LOCAL = {"fed": ("14:00", "America/New_York"), "ecb": ("14:15", "Europe/Berlin"),
                     "boe": ("12:00", "Europe/London")}


def decision_time_et(bank, d):
    hhmm, tz = CB_DECISION_LOCAL[bank]
    return local_time_et(d, hhmm, tz)


def local_time_et(d, hhmm, tz):
    """'HH:MM' in ET for a local wall-clock time on date d. Europe and the US
    switch DST on different dates, so a fixed offset is wrong for weeks a year."""
    if ET is None:
        return hhmm
    h, m = map(int, hhmm.split(":"))
    return datetime(d.year, d.month, d.day, h, m, tzinfo=ZoneInfo(tz)).astimezone(ET).strftime("%H:%M")


def fmt_et(dt):
    return dt.strftime("%Y-%m-%d %H:%M ET")


def parse_et(s):
    if not s:
        return None
    dt = datetime.strptime(s.replace(" ET", ""), "%Y-%m-%d %H:%M")
    return dt.replace(tzinfo=ET) if ET else dt


def iso_week(d):
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


# ---------- http ----------

def http_get(url, timeout=40, retries=3, data=None, headers=None, browser_ua=True):
    """GET (or POST when data is given). urllib honours HTTPS_PROXY.
    browser_ua=False keeps Python's default User-Agent: FRED's CDN stalls
    requests that claim to be a browser but don't behave like one."""
    hdrs = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"} if browser_ua else {}
    hdrs.update(headers or {})
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=data, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"GET {url} failed: {last}")


MONTH_NAMES = ["january", "february", "march", "april", "may", "june", "july", "august",
               "september", "october", "november", "december"]


def umich_csv(table, col=1, text=None):
    """[(date, float)] ascending from a Surveys of Consumers data table
    (sca.isr.umich.edu/files/<table>.csv: Month,YYYY,value[,value]). Read
    directly because FRED's UMCSENT posts the final a month late."""
    if text is None:
        text = http_get(f"https://www.sca.isr.umich.edu/files/{table}.csv", timeout=30)
    rows = []
    for rec in csv.reader(io.StringIO(text)):
        if len(rec) <= col + 1 or rec[0].strip().lower() not in MONTH_NAMES:
            continue
        try:
            rows.append((date(int(rec[1]), MONTH_NAMES.index(rec[0].strip().lower()) + 1, 1), float(rec[col + 1])))
        except ValueError:
            continue
    return sorted(rows)


def _infl_from_sentence(text, keyword):
    """Expectation figure from the survey's prose, without guessing: 'fell from
    3.7% last month to 3.5% this month' -> 3.5; 'unchanged at 3.2%' -> 3.2.
    Every mention is tried (the page also names the series in chart titles and
    links, with several figures and no anchor); an anchored sentence wins, a
    sentence with a single figure is the fallback; otherwise None."""
    single = None
    for m in re.finditer(keyword + r"(?:[^.]|\.(?=\d))*(?:\.|$)", text, re.I):   # a decimal point doesn't end it
        sent = m.group(0)
        for pat in (r"\bto (\d+(?:\.\d+)?)%", r"\bat (\d+(?:\.\d+)?)%", r"(\d+(?:\.\d+)?)% this month"):
            hit = re.search(pat, sent)
            if hit:
                return float(hit.group(1))
        nums = re.findall(r"(\d+(?:\.\d+)?)%", sent)
        if single is None and len(nums) == 1:
            single = float(nums[0])
    return single


def umich_front(text=None):
    """Latest reading from the Surveys of Consumers front page, which carries
    the preliminary month that the data files (finals only) don't have.
    -> {month, vintage, sentiment, infl_exp_1y, infl_exp_5y} or None."""
    if text is None:
        text = http_get("https://www.sca.isr.umich.edu/", timeout=30)
    import html as _html
    # block ends close a sentence, so a title without a full stop can't run into the next paragraph
    text = re.sub(r"(?i)</(?:p|h[1-6]|li|td|th|div|tr|caption|figcaption)>|<br\s*/?>", " . ", text)
    t = _html.unescape(re.sub(r"<[^>]+>", " ", text))
    t = re.sub(r"[\u2010-\u2015\u2212\u00ad]", "-", t)          # non-breaking / en / soft hyphens
    t = re.sub(r"\s+", " ", t.replace("\u00a0", " "))
    head = re.search(r"(Preliminary|Final) Results for ([A-Za-z]+) (\d{4})", t)
    if not head or head.group(2).lower() not in MONTH_NAMES:
        return None
    sent = re.search(r"Index of Consumer Sentiment[\s.]+(\d+(?:\.\d+)?)", t)
    if not sent:
        return None
    keys = {"infl_exp_1y": r"(?:year[- ]ahead|one[- ]year|short[- ]run) inflation expectations",
            "infl_exp_5y": r"(?:long[- ]?\s?run|long[- ]?\s?term|five[- ]year) inflation expectations"}
    out = {"month": date(int(head.group(3)), MONTH_NAMES.index(head.group(2).lower()) + 1, 1),
           "vintage": "preliminary" if head.group(1) == "Preliminary" else "final",
           "sentiment": float(sent.group(1))}
    for k, kw in keys.items():
        out[k] = _infl_from_sentence(t, kw)
        if out[k] is None:   # keep what was seen, so the collector log shows why
            out.setdefault("_unparsed", {})[k] = [t[max(0, m.start() - 40):m.end() + 160]
                                                   for m in re.finditer(kw, t, re.I)][:3]
    return out


def fred_csv(series_id, text=None, years=4):
    """[(date, float)] ascending, from FRED's keyless CSV endpoint (last
    `years` years). Missing values ('.' or blank) are skipped."""
    if text is None:
        start = date(date.today().year - years, 1, 1).isoformat()
        text = http_get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={start}",
                        timeout=30, browser_ua=False)
    if text.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
        # FRED serves its maintenance page as HTTP 200 HTML
        raise RuntimeError(f"FRED returned HTML, not CSV, for {series_id} (site maintenance?)")
    rows = []
    reader = csv.reader(io.StringIO(text))
    next(reader, None)
    for rec in reader:
        if len(rec) < 2:
            continue
        try:
            rows.append((date.fromisoformat(rec[0]), float(rec[1])))
        except ValueError:
            continue
    return rows


def bls_series(series_ids, start_year, end_year, payload_override=None):
    """{series_id: [(date, float)] ascending} from the BLS public API v2."""
    payload = {"seriesid": list(series_ids), "startyear": str(start_year), "endyear": str(end_year)}
    key = os.environ.get("BLS_API_KEY")
    if key:
        payload["registrationkey"] = key
    if payload_override is not None:
        data = payload_override
    else:
        body = http_get("https://api.bls.gov/publicAPI/v2/timeseries/data/",
                        data=json.dumps(payload).encode(),
                        headers={"Content-Type": "application/json"}, browser_ua=False)
        data = json.loads(body)
    if data.get("status") != "REQUEST_SUCCEEDED":
        raise RuntimeError(f"BLS error: {data.get('message')}")
    out = {}
    for s in data["Results"]["series"]:
        pts = []
        for d in s["data"]:
            per = d.get("period", "")
            if not per.startswith("M") or per == "M13":
                continue
            val = (d.get("value") or "").replace(",", "").strip()
            try:
                pts.append((date(int(d["year"]), int(per[1:]), 1), float(val)))
            except ValueError:
                continue
        out[s["seriesID"]] = sorted(pts)
    return out


def bls_pct12(series_ids, start_year, end_year, payload_override=None):
    """{series_id: {date: published 12-month % change}} from the BLS API with
    calculations=true. BLS publishes these with the release, so they exist
    even when our own y/y can't be computed (a year-ago month that was never
    published, as in October 2025)."""
    payload = {"seriesid": list(series_ids), "startyear": str(start_year), "endyear": str(end_year),
               "calculations": True}
    key = os.environ.get("BLS_API_KEY")
    if key:
        payload["registrationkey"] = key
    if payload_override is not None:
        data = payload_override
    else:
        body = http_get("https://api.bls.gov/publicAPI/v2/timeseries/data/",
                        data=json.dumps(payload).encode(),
                        headers={"Content-Type": "application/json"}, browser_ua=False)
        data = json.loads(body)
    if data.get("status") != "REQUEST_SUCCEEDED":
        raise RuntimeError(f"BLS error: {data.get('message')}")
    out = {}
    for s in data["Results"]["series"]:
        pts = {}
        for d in s["data"]:
            per = d.get("period", "")
            pct = ((d.get("calculations") or {}).get("pct_changes") or {}).get("12")
            if not per.startswith("M") or per == "M13" or pct in (None, "", "-"):
                continue
            try:
                pts[date(int(d["year"]), int(per[1:]), 1)] = float(pct)
            except ValueError:
                continue
        out[s["seriesID"]] = pts
    return out


# ---------- periods ----------

def ref_period(d, freq):
    if freq == "monthly":
        return f"{d.year:04d}-{d.month:02d}"
    if freq == "quarterly":
        return f"{d.year:04d}-Q{(d.month - 1) // 3 + 1}"
    return d.isoformat()


def ref_date(ref, freq):
    """Inverse of ref_period: '2026-10' -> 2026-10-01, '2026-Q3' -> 2026-07-01,
    '2026-11-28' -> that date."""
    if freq == "monthly":
        y, m = ref.split("-")
        return date(int(y), int(m), 1)
    if freq == "quarterly":
        y, q = ref.split("-Q")
        return date(int(y), (int(q) - 1) * 3 + 1, 1)
    return date.fromisoformat(ref)


def add_months(d, n):
    m = d.month - 1 + n
    return date(d.year + m // 12, m % 12 + 1, 1)


def business_days_in_month(y, m):
    d = date(y, m, 1)
    out = []
    while d.month == m:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out
