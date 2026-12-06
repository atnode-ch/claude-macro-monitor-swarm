"""Offline tests: no network. Run: python -m unittest discover -s tests -v"""
import json
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from collectors import common as C
from collectors import engine as E
from collectors import calendar as CAL
from collectors import queue as Q


def _enqueue(*items):
    for it in items:
        Q.add(it)


def monthly(start_y, start_m, values):
    out, d = [], date(start_y, start_m, 1)
    for v in values:
        out.append((d, v))
        d = C.add_months(d, 1)
    return out


class TempData(unittest.TestCase):
    """Point collectors.common.DATA (and modules that captured paths) at a temp dir."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._orig = C.DATA
        C.DATA = self.tmp
        import tools.pending as P
        import tools.synthesis as S
        self._saved = (E.STATE, E.MARKETS_LATEST, E.CALENDAR, P.OUTBOX, S.SYN_DIR)
        E.STATE = self.tmp / "state.json"
        E.MARKETS_LATEST, E.CALENDAR = self.tmp / "markets_latest.json", self.tmp / "calendar.json"
        P.OUTBOX = self.tmp / "outbox.json"
        S.SYN_DIR = self.tmp / "synthesis"

    def tearDown(self):
        import tools.pending as P
        import tools.synthesis as S
        C.DATA = self._orig
        (E.STATE, E.MARKETS_LATEST, E.CALENDAR, P.OUTBOX, S.SYN_DIR) = self._saved
        shutil.rmtree(self.tmp)


class MetricTests(unittest.TestCase):
    def test_mom_yoy_and_prior(self):
        sa = monthly(2025, 1, [100 + i for i in range(20)])  # through 2026-08
        rep = {"freq": "monthly", "parts": {"headline": {"id": "SA", "yoy_id": "NSA", "transforms": ["chg_pct", "yoy_pct"]}}}
        ref, m, prior, _ = E.compute_series_report(rep, {"SA": sa, "NSA": sa})
        self.assertEqual(ref, date(2026, 8, 1))
        self.assertAlmostEqual(m["headline.chg_pct"], round((119 / 118 - 1) * 100, 3))
        self.assertAlmostEqual(m["headline.yoy_pct"], round((119 / 107 - 1) * 100, 3))
        self.assertAlmostEqual(prior["headline.chg_pct"], round((118 / 117 - 1) * 100, 3))

    def test_diff_with_scale(self):
        s = monthly(2026, 1, [1000, 1100, 1250])
        rep = {"freq": "monthly", "parts": {"p_k": {"id": "X", "scale": 0.001, "transforms": ["diff", "level"]}}}
        _, m, _, _ = E.compute_series_report(rep, {"X": s})
        self.assertAlmostEqual(m["p_k.diff"], 0.15)
        self.assertAlmostEqual(m["p_k.level"], 1.25)

    def test_ref_period(self):
        self.assertEqual(C.ref_period(date(2026, 4, 1), "quarterly"), "2026-Q2")
        self.assertEqual(C.ref_period(date(2026, 4, 1), "monthly"), "2026-04")


class ConfigTests(unittest.TestCase):
    def test_ppi_uses_final_demand(self):
        _, ppi = C.report_index()["ppi"]
        ids = {p["id"] for p in ppi["parts"].values()} | {p.get("yoy_id") for p in ppi["parts"].values()}
        self.assertNotIn("WPSFD49207", ids)  # Finished Goods, the Hyperagent bug
        self.assertIn("PPIFIS", ids)          # = BLS WPSFD4, Final Demand SA

    def test_every_report_has_threshold_or_is_exempt(self):
        thr = C.thresholds()["surprise"]
        for rid, (_, rep) in C.report_index().items():
            if rep["type"] in ("series", "web") and rid not in ("nfci", "sloos", "carts"):
                self.assertIn(rid, thr, rid)

    def test_no_account_ids_outside_deployment(self):
        root = C.ROOT
        offenders = []
        for p in list((root / "collectors").glob("*.py")) + list((root / "tools").glob("*.py")) + \
                list((root / ".claude").rglob("*.md")) + [root / "CLAUDE.md"]:
            if p.exists() and ("C0B8B76L7NH" in p.read_text() or "atnode-ai" in p.read_text()):
                offenders.append(str(p))
        self.assertEqual(offenders, [])


class DueRuleTests(unittest.TestCase):
    def test_rules(self):
        self.assertEqual(E.due_date({"rule": "nth_business_day", "n": 1}, 2026, 11), date(2026, 11, 2))
        self.assertEqual(E.due_date({"rule": "nth_business_day", "n": 3}, 2026, 10), date(2026, 10, 5))
        self.assertEqual(E.due_date({"rule": "last_weekday", "weekday": 1}, 2026, 10), date(2026, 10, 27))
        self.assertEqual(E.due_date({"rule": "nth_weekday", "weekday": 4, "n": 1}, 2026, 11), date(2026, 11, 6))
        self.assertEqual(E.due_date({"rule": "day_of_month", "day": 24}, 2026, 10), date(2026, 10, 26))  # Sat -> Mon


class CalendarParseTests(unittest.TestCase):
    def test_fomc(self):
        h = ('<h4><a id="1">2026 FOMC Meetings</a></h4>'
             '<div class="fomc-meeting__month col"><strong>January</strong></div><div class="fomc-meeting__date col">27-28</div>'
             '<div class="fomc-meeting__month col"><strong>September</strong></div><div class="fomc-meeting__date col">15-16*</div>'
             '<div class="fomc-meeting__month col"><strong>Apr/May</strong></div><div class="fomc-meeting__date col">30-1</div>')
        self.assertEqual(CAL.parse_fomc(h), ["2026-01-28", "2026-05-01", "2026-09-16"])

    def test_boe(self):
        t = "2026 confirmed dates Thursday 5 November November MPC Thursday&nbsp;17 December December MPC 2027 confirmed dates Thursday 4 February"
        self.assertEqual(CAL.parse_boe(t), ["2026-11-05", "2026-12-17", "2027-02-04"])

    def test_ecb(self):
        h = "29/10/2026 Governing Council of the ECB: monetary policy meeting in Frankfurt (Day 2), followed by press conference"
        self.assertEqual(CAL.parse_ecb(h), ["2026-10-29"])


class PipelineTests(TempData):
    def _series_report(self, seed, now, data):
        dom, rep = C.report_index()["cpi"]
        orig = E.fetch_series_map
        E.fetch_series_map = lambda r, n: data
        try:
            rstate = {}
            if not seed:
                rstate["last_ref"] = "2026-07"
            return E.collect_series(dom, rep, now, rstate, seed)
        finally:
            E.fetch_series_map = orig

    def test_series_dedup(self):
        s = monthly(2025, 1, [100 + i * 0.3 for i in range(20)])
        data = {"CPIAUCSL": s, "CPIAUCNS": s, "CPILFESL": s, "CPILFENS": s}
        now = C.now_et("2026-09-11 09:00")
        rec = self._series_report(False, now, data)
        self.assertEqual(rec["ref"], "2026-08")
        dom, rep = C.report_index()["cpi"]
        orig = E.fetch_series_map
        E.fetch_series_map = lambda r, n: data
        try:
            self.assertIsNone(E.collect_series(dom, rep, now, {"last_ref": "2026-08"}, False))
        finally:
            E.fetch_series_map = orig

    def test_apply_validates_and_computes_surprise(self):
        import tools.pending as P
        rec = {"domain": "inflation", "report": "cpi", "name": "CPI", "ref": "2026-09", "tier": 1,
               "metrics": {"core.chg_pct": 0.4, "headline.chg_pct": 0.3}, "status": "pending_analysis"}
        path = self.tmp / "releases/inflation/cpi/2026-09.json"
        C.save_json(path, rec)
        rel = Path("data") / "releases/inflation/cpi/2026-09.json"
        _enqueue(*[{"domain": "inflation", "report": "cpi", "ref": "2026-09",
                                           "path": str(rel), "needs_fetch": False, "tier": 1}])
        orig_root = C.ROOT
        C.ROOT = self.tmp.parent / "_root"
        (C.ROOT).mkdir(exist_ok=True)
        try:
            (C.ROOT / "data").symlink_to(self.tmp, target_is_directory=True) if not (C.ROOT / "data").exists() else None
            bad = self.tmp / "inbox/bad.json"
            C.save_json(bad, {"report": "cpi", "ref": "2026-09", "consensus": {"core.chg_pct": "0.3"}, "read": "x"})
            self.assertEqual(P.cmd_apply(bad), 1)
            good = self.tmp / "inbox/good.json"
            C.save_json(good, {"report": "cpi", "ref": "2026-09", "consensus": {"core.chg_pct": 0.3},
                               "consensus_source": "test", "read": "Hot core.", "stance": "Re-accelerating."})
            self.assertEqual(P.cmd_apply(good), 0)
            out = C.load_json(path)
            self.assertAlmostEqual(out["surprise"]["core.chg_pct"], 0.1)
            self.assertTrue(out["alert"]["alert"])
            self.assertEqual(Q.items(), [])
            self.assertEqual(C.load_json(self.tmp / "stances/inflation.json")["stance"], "Re-accelerating.")
        finally:
            shutil.rmtree(C.ROOT)
            C.ROOT = orig_root


class AlertGateTests(unittest.TestCase):
    def test_threshold(self):
        from tools.alert_gate import evaluate
        r = evaluate({"report": "retail", "tier": 2, "metrics": {"headline.chg_pct": 1.0},
                      "consensus": {"headline.chg_pct": 0.3}})
        self.assertTrue(r["material"] and r["alert"])
        r = evaluate({"report": "retail", "tier": 2, "metrics": {"headline.chg_pct": 0.4},
                      "consensus": {"headline.chg_pct": 0.3}})
        self.assertFalse(r["alert"])

    def test_rate_change_alerts(self):
        from tools.alert_gate import evaluate
        r = evaluate({"report": "ecb", "tier": 2, "metrics": {"rate.level": 2.25, "rate.change_bp": -25}})
        self.assertTrue(r["alert"])


class AuditTests(TempData):
    def test_weekday_and_weekend(self):
        from tools.synthesis import audit
        draft = {"executive_summary": "Jackson Hole on Sat 21 Aug, CPI on Tue 13 Oct.", "narrative": [],
                 "week_ahead": [], "kpis": [], "regime_watch": "", "slack_summary": ""}
        issues = audit(draft, C.now_et("2026-10-09 17:00"))["issues"]
        texts = [i["problem"] for i in issues if i["type"] == "date"]
        self.assertTrue(any("is a Fri" in t for t in texts))     # 21 Aug 2026 is a Friday
        self.assertFalse(any("Tue 13 Oct" in i["text"] for i in issues if i["type"] == "date"))


class PublishPagesTests(unittest.TestCase):
    def test_mirror_into_slug_only(self):
        import subprocess
        from tools import publish_pages
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        src, repo = tmp / "site", tmp / "pages"
        (src / "reports").mkdir(parents=True)
        (src / "index.html").write_text("new")
        (src / "reports" / "w.html").write_text("r")
        g = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                                      check=True, capture_output=True)
        repo.mkdir()
        g("init", "-q")
        slug = publish_pages.cfg()["slug"]
        (repo / "docs" / slug).mkdir(parents=True)
        (repo / "docs" / "CNAME").write_text("x")
        (repo / "docs" / slug / "stale.html").write_text("old")
        g("add", "-A"); g("commit", "-qm", "init")
        orig = publish_pages.git
        publish_pages.git = lambda r, *a, check=True: orig(r, "-c", "user.name=t", "-c", "user.email=t@t", *a, check=check)
        self.addCleanup(setattr, publish_pages, "git", orig)
        r = publish_pages.publish(pages_dir=repo, src=src)
        self.assertTrue(r["committed"])
        self.assertFalse((repo / "docs" / slug / "stale.html").exists())
        self.assertEqual((repo / "docs" / slug / "reports" / "w.html").read_text(), "r")
        self.assertTrue((repo / "docs" / "CNAME").exists())
        self.assertFalse(publish_pages.publish(pages_dir=repo, src=src)["committed"])


if __name__ == "__main__":
    unittest.main()


class CountercheckFixTests(unittest.TestCase):
    """W43 countercheck: UMich source lag, mixed-date market snapshot, ECB DST."""

    def test_umich_csv(self):
        txt = "Month,YYYY,PX_MD,PX5_MD\nSeptember,2026,4.6,3.4\nOctober,2026,4.7,3.5\n"
        self.assertEqual(C.umich_csv("t", 2, text=txt), [(date(2026, 9, 1), 3.4), (date(2026, 10, 1), 3.5)])

    def test_umich_front_page_parse(self):
        html = ("<h2>Preliminary Results for December 2026</h2><table><tr><td>Index of Consumer Sentiment</td>"
                "<td>55.7</td><td>51.5</td><td>52.9</td></tr></table><p>Year-ahead inflation expectations fell from "
                "3.7% last month to 3.5% this month. Long-run inflation expectations slipped to 3.2% from 3.3%.</p>")
        f = C.umich_front(html)
        self.assertEqual((f["month"], f["vintage"], f["sentiment"], f["infl_exp_1y"], f["infl_exp_5y"]),
                         (date(2026, 12, 1), "preliminary", 55.7, 3.5, 3.2))
        vague = html.replace("fell from 3.7% last month to 3.5% this month", "were 3.7% and 3.5% in two readings")
        self.assertIsNone(C.umich_front(vague)["infl_exp_1y"])          # two figures, no anchor: not guessed
        self.assertIsNone(C.umich_front("<h2>Surveys of Consumers</h2>"))
        # the live page's wording, with a non-breaking hyphen, an entity and a span inside the sentence
        live = ("<h2>Preliminary Results for December 2026</h2><td>Index of Consumer Sentiment</td><td>55.7</td>"
                "<p>Year&#8209;ahead inflation expectations ticked down from 3.7% last month to 3.5% this month. "
                "<span>Long\u2011run</span> inflation expectations ticked down from 3.3% last month to 3.2%,&nbsp;landing "
                "at the top of the 2024 range of 2.8% to 3.2%.</p>")
        f = C.umich_front(live)
        self.assertEqual((f["infl_exp_1y"], f["infl_exp_5y"]), (3.5, 3.2))
        # an earlier mention (chart title with several figures, no anchor) must not stop the search
        titled = live.replace("<p>Year", "<h3>Long-Run Inflation Expectations 3.3% 3.2% 2.8%</h3><p>Year")
        self.assertEqual(C.umich_front(titled)["infl_exp_5y"], 3.2)

    def test_umich_preliminary_appended_and_labelled(self):
        _, rep = C.report_index()["umich"]
        csv = {"tbmics:1": [(date(2026, 10, 1), 48.0), (date(2026, 11, 1), 51.5)],
               "tbmpx1px5:1": [(date(2026, 10, 1), 4.7), (date(2026, 11, 1), 3.7)],
               "tbmpx1px5:2": [(date(2026, 10, 1), 3.5), (date(2026, 11, 1), 3.3)]}
        orig = E.umich_series
        E.umich_series = lambda sid: list(csv[sid])
        try:
            front = {"month": date(2026, 12, 1), "vintage": "preliminary", "sentiment": 55.7,
                     "infl_exp_1y": 3.5, "infl_exp_5y": None}
            smap = E.umich_map(rep, front=front)
            ref, m, prior, part_dates = E.compute_series_report(rep, smap)
            self.assertEqual(ref, date(2026, 12, 1))
            self.assertEqual((m["sentiment.level"], m["sentiment.diff"], m["infl_exp_1y.level"]), (55.7, 4.2, 3.5))
            self.assertEqual(part_dates, {"infl_exp_5y": "2026-11-01"})   # unreadable: shows its own month
            self.assertEqual(E.vintage_label(rep, smap, ref), "preliminary")
            self.assertEqual(E.vintage_label(rep, smap, date(2026, 11, 1)), "final")
            # once the data file has December, the front page adds nothing and December is final
            csv["tbmics:1"].append((date(2026, 12, 1), 55.1))
            smap = E.umich_map(rep, front={**front, "vintage": "final"})
            self.assertEqual(smap["tbmics:1"][-1], (date(2026, 12, 1), 55.1))
            self.assertEqual(E.vintage_label(rep, smap, date(2026, 12, 1)), "final")
        finally:
            E.umich_series = orig

    def test_snapshot_uses_one_as_of_date(self):
        d = lambda day: date(2026, 10, day)
        days = [16, 19, 20, 21, 22, 23]
        series = {
            "ust_10y": [(d(x), v) for x, v in zip(days[:-1], [5.10, 5.12, 5.15, 5.13, 4.96])],  # H.15 one day behind
            "ust_3m": [(d(x), v) for x, v in zip(days[:-1], [4.28, 4.27, 4.26, 4.25, 4.22])],
            "curve_10y3m": [(d(x), v) for x, v in zip(days, [0.82, 0.85, 0.89, 0.88, 0.74, 0.78])],
            "usd_broad": [(d(9), 121.0), (d(16), 121.4)],  # weekly, a week behind
        }
        rep = {"series": {k: k.upper() for k in series}, "points_series": ["usd_broad"]}
        out = E.snapshot_levels(rep, series, 5, 4)
        self.assertEqual(out["as_of"], "2026-10-22")
        s = out["series"]
        self.assertEqual(s["curve_10y3m"]["level"], 0.74)        # not Friday's 0.78
        self.assertEqual(s["ust_10y"]["chg_5d"], -14.0)          # vs a week earlier (first obs here, 16th)
        self.assertEqual(s["ust_10y"]["base_date"], "2026-10-16")
        self.assertTrue(s["usd_broad"]["lagging"])
        self.assertFalse([i for i in out["issues"] if "curve" in i])
        # mixing dates trips the identity check
        series["ust_10y"] = [(d(x), v) for x, v in zip(days[:-1], [5.10, 5.12, 5.15, 5.13, 5.13])]
        self.assertTrue([i for i in E.snapshot_levels(rep, series, 5, 4)["issues"] if "curve_10y3m" in i])

    def test_ecb_time_follows_both_dst_switches(self):
        self.assertEqual(C.decision_time_et("ecb", date(2026, 10, 22)), "08:15")  # both on summer time
        self.assertEqual(C.decision_time_et("ecb", date(2026, 10, 29)), "09:15")  # Europe switched 25 Oct, US 1 Nov
        self.assertEqual(C.decision_time_et("ecb", date(2026, 12, 17)), "08:15")
        self.assertEqual(C.decision_time_et("boe", date(2026, 11, 5)), "07:00")


class RevisionTests(TempData):
    """Fact-check W49: GDP second estimate and payroll revisions were dropped,
    continuing claims were paired with the wrong week."""

    def _log(self, domain, report, ref, metrics, status="analysed"):
        C.save_json(self.tmp / "releases" / domain / report / f"{ref}.json",
                    {"domain": domain, "report": report, "ref": ref, "tier": 2, "metrics": metrics,
                     "status": status, "read": "old read"})

    def test_gdp_second_estimate_is_queued_as_revision(self):
        gdp = [(date(2026, 1, 1), 1.0), (date(2026, 4, 1), 2.2), (date(2026, 7, 1), 4.3)]
        self._log("growth", "gdp", "2026-Q3", {"real_gdp_saar.level": 3.4, "real_gdp_saar.diff": 1.2})
        orig = E.fetch_series_map
        E.fetch_series_map = lambda r, n: {"A191RL1Q225SBEA": gdp} if r["id"] == "gdp" else (_ for _ in ()).throw(RuntimeError("offline"))
        orig_root = C.ROOT
        C.ROOT = self.tmp.parent
        try:
            C.save_json(E.STATE, {"reports": {"gdp": {"last_ref": "2026-Q3"}}, "collectors": {}})
            E.run(domain_filter="growth", now=C.now_et("2026-11-25 10:45"))
        finally:
            E.fetch_series_map = orig
            C.ROOT = orig_root
        rec = C.load_json(self.tmp / "releases/growth/gdp/2026-Q3.json")
        self.assertEqual(rec["metrics"]["real_gdp_saar.level"], 4.3)
        self.assertEqual(rec["vintages"][0]["metrics"]["real_gdp_saar.level"], 3.4)
        items = [i for i in Q.items() if i["report"] == "gdp"]
        self.assertEqual([(i["report"], i["ref"], i["kind"]) for i in items], [("gdp", "2026-Q3", "revision")])
        from tools.alert_gate import evaluate
        g = evaluate(rec)
        self.assertTrue(g["alert"])           # +0.9pp revision >= 0.7 GDP threshold
        self.assertTrue(any("revised" in r for r in g["reasons"]))

    def test_new_payrolls_carry_prior_month_revisions(self):
        # PAYEMS levels (thousands): Sep +3, Oct +144, Nov -6 in the current vintage
        lv = [150000, 150003, 150147, 150141]
        data = {"PAYEMS": monthly(2026, 8, lv), "UNRATE": monthly(2026, 8, [4.2, 4.2, 4.1, 4.0]),
                "CES0500000003": monthly(2025, 1, [35 + i * 0.1 for i in range(23)])}
        self._log("labor", "nfp", "2026-09", {"payrolls_k.diff": 60.0})
        self._log("labor", "nfp", "2026-10", {"payrolls_k.diff": 165.0})
        orig = E.fetch_series_map
        E.fetch_series_map = lambda r, n: data if r["id"] == "nfp" else (_ for _ in ()).throw(RuntimeError("offline"))
        orig_root = C.ROOT
        C.ROOT = self.tmp.parent
        try:
            C.save_json(E.STATE, {"reports": {"nfp": {"last_ref": "2026-10"}}, "collectors": {}})
            E.run(domain_filter="labor", now=C.now_et("2026-12-04 09:00"))
        finally:
            E.fetch_series_map = orig
            C.ROOT = orig_root
        nov = C.load_json(self.tmp / "releases/labor/nfp/2026-11.json")
        self.assertEqual(nov["metrics"]["payrolls_k.diff"], -6.0)
        revs = {(r["ref"], r["key"]): (r["old"], r["new"]) for r in nov["revisions"]}
        self.assertEqual(revs[("2026-09", "payrolls_k.diff")], (60.0, 3.0))
        self.assertEqual(revs[("2026-10", "payrolls_k.diff")], (165.0, 144.0))
        self.assertEqual(C.load_json(self.tmp / "releases/labor/nfp/2026-10.json")["metrics"]["payrolls_k.diff"], 144.0)
        items = [i for i in Q.items() if i["report"] == "nfp"]
        self.assertEqual([(i["report"], i["ref"], i.get("kind", "release")) for i in items], [("nfp", "2026-11", "release")])
        ctx = nov["context"]["metrics"]["payrolls_k.diff"]
        self.assertAlmostEqual(ctx["avg_3"], round((3 + 144 - 6) / 3, 3))
        from tools.alert_gate import evaluate
        self.assertTrue(any("revisions" in r for r in evaluate(nov)["reasons"]))   # -78k >= 75k

    def test_continuing_claims_uses_its_own_week(self):
        d = lambda m, day: date(2026, m, day)
        icsa = [(d(11, 14), 200000), (d(11, 21), 191000), (d(11, 28), 181000)]
        ccsa = [(d(11, 7), 1680000), (d(11, 14), 1686000), (d(11, 21), 1730000)]   # a week behind
        _, rep = C.report_index()["claims"]
        ref, m, prior, part_dates = E.compute_series_report(rep, {"ICSA": icsa, "IC4WSA": icsa, "CCSA": ccsa})
        self.assertEqual(ref, d(11, 28))
        self.assertEqual(m["continuing.level"], 1730000)
        self.assertEqual(prior["continuing.level"], 1686000)       # was 1730000 = "held"
        self.assertEqual(m["continuing.diff"], 44000)
        self.assertEqual(part_dates, {"continuing": "2026-11-21"})

    def test_yoy_needs_same_period_in_yoy_series(self):
        sa = monthly(2025, 1, [100 + i for i in range(20)])
        nsa = sa[:-1]   # NSA not posted for the latest month yet
        rep = {"freq": "monthly", "parts": {"h": {"id": "SA", "yoy_id": "NSA", "transforms": ["yoy_pct"]}}}
        _, m, _, _ = E.compute_series_report(rep, {"SA": sa, "NSA": nsa})
        self.assertIsNone(m["h.yoy_pct"])


class PlaceholderAuditTests(TempData):
    """Fact-check W49: the old figure check passed any small number; policy
    base case ignored market pricing."""

    def setUp(self):
        super().setUp()
        C.save_json(self.tmp / "releases/labor/nfp/2026-11.json",
                    {"report": "nfp", "ref": "2026-11", "metrics": {"payrolls_k.diff": -6.0, "unemployment_rate.level": 4.0}})
        C.save_json(self.tmp / "releases/labor/claims/2026-11-28.json",
                    {"report": "claims", "ref": "2026-11-28", "metrics": {"initial.level": 181000.0, "continuing.level": 1730000.0}})
        C.save_json(self.tmp / "markets_latest.json", {"as_of": "2026-12-02", "series": {
            "ust_2y": {"level": 4.86, "unit": "bp", "chg_1d": 0.0, "chg_5d": 25.0}}})
        C.save_json(self.tmp / "calendar.json", {"events": [], "cb_meetings": {"fed": ["2026-12-09"]}})
        self.now = C.now_et("2026-12-04 17:45")

    def _draft(self, text, **kw):
        d = {"regime": "r", "executive_summary": text, "narrative": [], "domain_scorecard": [], "regime_watch": "",
             "week_ahead": [], "kpis": [], "slack_summary": ""}
        d.update(kw)
        return d

    def test_placeholders_resolve_with_units(self):
        from tools.synthesis import resolve_placeholders
        d, used, missing = resolve_placeholders(self._draft(
            "Payrolls fell {{labor/nfp/2026-11:payrolls_k.diff|abs}} ({{labor/nfp/2026-11:payrolls_k.diff}}), "
            "unemployment {{labor/nfp/2026-11:unemployment_rate.level}}, claims {{labor/claims/2026-11-28:initial.level}}, "
            "continuing {{labor/claims/2026-11-28:continuing.level}}, 2y {{markets:ust_2y.chg_5d}} to {{markets:ust_2y}}."))
        self.assertEqual(d["executive_summary"],
                         "Payrolls fell 6k (-6k), unemployment 4.0%, claims 181,000, continuing 1.73M, 2y +25bp to 4.86%.")
        self.assertEqual(missing, [])

    def test_raw_and_unresolved_figures_are_issues(self):
        from tools.synthesis import audit
        a = audit(self._draft("Core PCE 3.3% y/y, GDP 4.6%, PMI 55.8 and {{labor/nfp/2026-10:payrolls_k.diff}}; target 2%."), self.now)
        types = {i["type"]: i for i in a["issues"]}
        self.assertIn("3.3%", types["figure"]["text"])
        self.assertIn("55.8", types["figure"]["text"])
        self.assertNotIn("2%,", types["figure"]["text"] + ",")       # the target is allowed
        self.assertIn("figure_ref", types)

    def test_house_figures_are_declared_not_issues(self):
        from tools.synthesis import audit
        a = audit(self._draft("A turn needs claims above 215k.",
                              house_figures=[{"figure": "215k", "why": "labour turn threshold"}]), self.now)
        self.assertFalse([i for i in a["issues"] if i["type"] == "figure"])
        self.assertEqual(a["house_figures"][0]["figure"], "215k")

    def test_policy_base_case_needs_pricing_record_and_view(self):
        from tools.synthesis import audit
        text = "A hawkish hold is the FOMC base case."
        self.assertTrue([i for i in audit(self._draft(text), self.now)["issues"] if "market-pricing record" in i["problem"]])
        C.save_json(self.tmp / "expectations" / "fed-2026-12-09.json", {"bank": "fed", "meeting": "2026-12-09", "as_of": "2026-12-04",
                    "market": {"move_bp": 25, "probability_pct": 93, "source": "CME FedWatch"}, "sources": ["https://x"]})
        iss = audit(self._draft(text), self.now)["issues"]
        self.assertTrue([i for i in iss if "policy_view row missing" in i["problem"]])
        iss = audit(self._draft(text, policy_view=[{"bank": "fed", "meeting": "2026-12-09", "house_bp": 0}]), self.now)["issues"]
        self.assertTrue([i for i in iss if "differs from market" in i["problem"]])
        iss = audit(self._draft(text, policy_view=[{"bank": "fed", "meeting": "2026-12-09", "house_bp": 0,
                                                    "why": "payrolls fell"}]), self.now)["issues"]
        self.assertFalse([i for i in iss if i["type"] == "policy"])

    def test_expectations_validate(self):
        from tools import expectations as X
        ok = {"bank": "fed", "meeting": "2026-12-09", "as_of": "2026-12-04",
              "market": {"move_bp": 25, "probability_pct": 93, "source": "CME FedWatch"}, "sources": ["https://example.com"]}
        self.assertEqual(X.validate(ok), [])
        self.assertTrue(X.validate({**ok, "meeting": "2026-12-10"}))
        self.assertTrue(X.validate({**ok, "sources": []}))
        self.assertTrue(X.validate({**ok, "market": {"move_bp": 25, "probability_pct": 130, "source": "x"}}))
        self.assertIn("+25bp (93%", X.summary_line(ok))


class TimelinessTests(TempData):
    """P1: releases picked up hours late, consensus searched only on the day,
    health blind to releases that never arrived."""

    def _cal(self, events):
        C.save_json(self.tmp / "calendar.json", {"events": events, "cb_meetings": {}})
        return C.load_json(self.tmp / "calendar.json")

    def _state(self, **reports):
        return {"collectors": {"labor": {"last_run": "2026-12-04 08:22 ET"}},
                "reports": {k: {"last_detected": v} for k, v in reports.items()}}

    def test_gate_runs_while_release_due_until_seen(self):
        from collectors import gate as G
        cal = self._cal([{"date": "2026-12-04", "time_et": "08:30", "report": "nfp", "source": "official", "name": "NFP"}])
        st = self._state(nfp="2026-11-06 08:37 ET")
        self.assertFalse(G.decide(C.now_et("2026-12-04 08:22"), st, cal)["run"])          # before release
        self.assertTrue(G.decide(C.now_et("2026-12-04 08:29"), st, cal)["run"])           # 2 min lead
        self.assertIn("nfp", G.decide(C.now_et("2026-12-04 08:37"), st, cal)["reason"])
        st["reports"]["nfp"]["last_detected"] = "2026-12-04 08:37 ET"
        st["collectors"]["labor"]["last_run"] = "2026-12-04 08:37 ET"
        self.assertFalse(G.decide(C.now_et("2026-12-04 08:52"), st, cal)["run"])          # seen: stop
        self.assertTrue(G.decide(C.now_et("2026-12-04 13:00"), st, cal)["run"])           # 4h sweep
        self.assertTrue(G.decide(C.now_et("2026-12-04 08:52"), st, cal, force=True)["run"])

    def test_freshness_flags_missing_gdp_estimate(self):
        from collectors import freshness as F
        cal = self._cal([
            {"date": "2026-11-25", "time_et": "08:30", "report": "gdp", "source": "official", "name": "GDP"},
            {"date": "2026-12-04", "time_et": "08:30", "report": "nfp", "source": "official", "name": "NFP"},
            {"date": "2026-12-11", "time_et": "10:00", "report": "umich", "source": "estimate", "name": "UMich (prelim)"},
        ])
        st = self._state(gdp="2026-10-29 14:49 ET", nfp="2026-12-04 08:37 ET", umich="2026-12-04 10:07 ET")
        out = F.status(C.now_et("2026-12-04 17:45"), st, cal)
        self.assertEqual([m["report"] for m in out["missing"]], ["gdp"])
        self.assertEqual([a["report"] for a in out["arrived"]], ["nfp"])
        # an estimated date that came early still counts once it is due
        out = F.status(C.now_et("2026-12-11 12:00"), st, cal)
        self.assertIn("umich", [a["report"] for a in out["arrived"]])

    def test_health_reports_missing_release(self):
        from tools import store
        self._cal([{"date": "2026-11-25", "time_et": "08:30", "report": "gdp", "source": "official", "name": "GDP"}])
        C.save_json(self.tmp / "state.json", {"collectors": {d["id"]: {"last_success": "2026-12-04 16:15 ET"}
                                                             for d in C.domains_config()},
                                              "reports": {"gdp": {"last_detected": "2026-10-29 14:49 ET"}}})
        h = store.health(C.now_et("2026-12-04 17:45"))
        self.assertFalse(h["all_ok"])
        self.assertIn("GDP expected 2026-11-25", h["alert_text"])

    def test_web_report_waits_for_release_time(self):
        dom, rep = C.report_index()["ism_mfg"]
        self.assertIsNone(E.collect_web(dom, rep, C.now_et("2026-12-01 00:09"), {"last_ref": "2026-10"}, False))
        self.assertIsNone(E.collect_web(dom, rep, C.now_et("2026-12-01 09:59"), {"last_ref": "2026-10"}, False))
        self.assertEqual(E.collect_web(dom, rep, C.now_et("2026-12-01 10:07"), {"last_ref": "2026-10"}, False)["ref"], "2026-11")

    def test_calendar_gdp_match_excludes_lookalikes(self):
        reps = {r: rep for r, (_, rep) in C.report_index().items()}
        m = lambda s: CAL.match_report(s, reps)
        self.assertEqual(m("GDP (Second Estimate) and Corporate Profits, 3rd Quarter 2026"), "gdp")
        self.assertEqual(m("Gross Domestic Product"), "gdp")
        for s in ("GDPNow", "GDP by County and Personal Income by County, 2025", "National Accounts - GDP (Eurostat)"):
            self.assertIsNone(m(s))

    def test_consensus_before_release_is_used_on_the_day(self):
        import tools.consensus as K
        import tools.pending as P
        self._cal([{"date": "2026-12-10", "time_et": "08:30", "report": "cpi", "source": "official", "name": "CPI"}])
        now = C.now_et("2026-12-08 11:07")
        good = {"report": "cpi", "release_date": "2026-12-10", "ref": "2026-11",
                "consensus": {"core.chg_pct": 0.3}, "consensus_source": "Reuters poll, 2026-12-07",
                "sources": ["https://example.com/poll"]}
        self.assertEqual(K.validate(good), [])
        self.assertTrue(K.validate({**good, "consensus": {"core.yoy_pct": 3.0}}))      # no threshold key
        self.assertTrue(K.validate({**good, "release_date": "2026-12-11"}))
        orig_root = C.ROOT
        C.ROOT = self.tmp.parent
        try:
            C.save_json(self.tmp / "inbox/c.json", good)
            self.assertEqual(K.cmd_apply(self.tmp / "inbox/c.json", now), 0)
            # release arrives; analyst finds no consensus; apply falls back to the stored one
            rec = {"domain": "inflation", "report": "cpi", "name": "CPI", "ref": "2026-11", "tier": 1,
                   "metrics": {"core.chg_pct": 0.4, "headline.chg_pct": 0.3}, "status": "pending_analysis",
                   "detected_at": "2026-12-10 08:37 ET"}
            path = self.tmp / "releases/inflation/cpi/2026-11.json"
            C.save_json(path, rec)
            _enqueue(*[{"domain": "inflation", "report": "cpi", "ref": "2026-11",
                                               "path": str(path.relative_to(C.ROOT)), "needs_fetch": False, "tier": 1}])
            C.save_json(self.tmp / "inbox/a.json", {"report": "cpi", "ref": "2026-11", "consensus": None, "read": "Hot core."})
            self.assertEqual(P.cmd_apply(self.tmp / "inbox/a.json"), 0)
            out = C.load_json(path)
            self.assertEqual(out["consensus"], {"core.chg_pct": 0.3})
            self.assertIn("collected before release", out["consensus_source"])
            self.assertAlmostEqual(out["surprise"]["core.chg_pct"], 0.1)
        finally:
            C.ROOT = orig_root


class QueueTests(TempData):
    def test_one_file_per_item_and_legacy_migration(self):
        C.save_json(self.tmp / "pending.json", {"items": [{"report": "cpi", "ref": "2026-10", "detected_at": "2026-11-10 08:37 ET"}]})
        self.assertEqual([(i["report"], i["ref"]) for i in Q.items()], [("cpi", "2026-10")])
        self.assertFalse((self.tmp / "pending.json").exists())
        self.assertTrue(Q.add({"report": "nfp", "ref": "2026-11", "detected_at": "2026-12-04 08:37 ET"}))
        self.assertFalse(Q.add({"report": "nfp", "ref": "2026-11"}))
        Q.remove("cpi", "2026-10")
        self.assertEqual(sorted(p.name for p in (self.tmp / "pending").iterdir()), ["nfp__2026-11.json"])


class RobustnessTests(TempData):
    """P2: y/y gaps, agency rounding, direction words, stance history, ledger."""

    def test_bls_published_yoy_fills_gap_else_flagged(self):
        payload = {"status": "REQUEST_SUCCEEDED", "Results": {"series": [
            {"seriesID": "CUUR0000SA0L1E", "data": [
                {"year": "2026", "period": "M10", "value": "330.1", "calculations": {"pct_changes": {"1": "0.3", "12": "2.6"}}}]}]}}
        self.assertEqual(C.bls_pct12(["CUUR0000SA0L1E"], 2025, 2026, payload_override=payload),
                         {"CUUR0000SA0L1E": {date(2026, 10, 1): 2.6}})
        _, rep = C.report_index()["cpi"]
        rec = {"metrics": {"headline.yoy_pct": None, "core.yoy_pct": None, "core.chg_pct": 0.296}}
        fetch = lambda ids, a, b: C.bls_pct12(ids, a, b, payload_override=payload)
        E.fill_yoy_gaps(rep, date(2026, 10, 1), rec, fetch=fetch)
        self.assertEqual(rec["metrics"]["core.yoy_pct"], 2.6)
        self.assertIn("BLS", rec["metric_sources"]["core.yoy_pct"])
        self.assertIn("headline.yoy_pct", rec["gaps"])       # not in the payload: flagged, not invented

    def test_published_precision(self):
        from tools import store
        self.assertEqual(store.published_metrics({"core.chg_pct": 0.296, "ahe.yoy_pct": 2.973, "payrolls_k.diff": -6.4,
                                                  "unemployment_rate.level": 4.04, "initial.level": 181000.0}),
                         {"core.chg_pct": 0.3, "ahe.yoy_pct": 3.0, "payrolls_k.diff": -6, "unemployment_rate.level": 4.0,
                          "initial.level": 181000.0})

    def test_direction_words_must_match_logged_change(self):
        from tools.synthesis import direction_checks
        C.save_json(self.tmp / "releases/labor/claims/2026-11-28.json",
                    {"report": "claims", "ref": "2026-11-28",
                     "metrics": {"initial.level": 181000.0, "initial.diff": -10000.0,
                                 "continuing.level": 1730000.0, "continuing.diff": 33000.0}})
        d = lambda t: {"executive_summary": t}
        iss = direction_checks(d("continuing claims held at {{labor/claims/2026-11-28:continuing.level}}"))
        self.assertEqual(iss[0]["type"], "direction")
        self.assertTrue(direction_checks(d("initial claims rose {{labor/claims/2026-11-28:initial.diff|abs}}")))
        self.assertFalse(direction_checks(d("initial claims fell {{labor/claims/2026-11-28:initial.diff|abs}} to "
                                            "{{labor/claims/2026-11-28:initial.level}}, continuing claims rose to "
                                            "{{labor/claims/2026-11-28:continuing.level}}")))

    def test_ledger_scores_policy_and_metric_calls(self):
        from tools import ledger
        s = {"week": "2026-W49",
             "policy_pricing": [{"bank": "fed", "meeting": "2026-12-09", "house_bp": 0, "market_bp": 25}],
             "calls": [{"id": "core-cpi-nov", "statement": "core CPI >= 0.3", "ref": "inflation/cpi/2026-11:core.chg_pct",
                        "op": ">=", "value": 0.25}]}
        now = C.now_et("2026-12-04 17:45")
        ledger.record(s, now)
        ledger.record(s, now)                                   # idempotent
        self.assertEqual(len(ledger.load()["calls"]), 2)
        self.assertEqual(ledger.score(now)["scored"], 0)        # nothing logged yet
        C.save_json(self.tmp / "releases/policy/fomc/2026-12-09.json",
                    {"report": "fomc", "ref": "2026-12-09", "metrics": {"rate.level": 4.25, "rate.change_bp": 25.0}})
        C.save_json(self.tmp / "releases/inflation/cpi/2026-11.json",
                    {"report": "cpi", "ref": "2026-11", "metrics": {"core.chg_pct": 0.21}})
        out = ledger.score(C.now_et("2026-12-10 09:00"))
        self.assertEqual(out["scored"], 2)
        self.assertEqual((out["policy_house_right"], out["policy_market_right"], out["metric_right"]), (0, 1, 0))
        self.assertTrue(ledger.validate_calls([{"id": "x", "statement": "y", "ref": "markets:ust_2y", "op": ">=", "value": 1}]))


class ReissueTests(TempData):
    def test_reissue_keeps_corrections(self):
        from tools import synthesis as S
        now = C.now_et("2026-12-06 10:00")
        C.save_json(S.SYN_DIR / "2026-W49.json", {"week": "2026-W49", "regime": "old", "corrections": [{"date": "2026-12-06", "summary": "fixed"}]})
        C.save_json(self.tmp / "calendar.json", {"events": [], "cb_meetings": {}})
        out = S.finalize({"regime": "new", "executive_summary": "", "narrative": [], "domain_scorecard": [],
                          "regime_watch": "", "week_ahead": [], "kpis": [], "slack_summary": ""}, now)
        self.assertEqual([c["summary"][:9] for c in out["corrections"]], ["fixed", "Edition r"])


class PollOnlyTests(TempData):
    def test_poll_only_date_is_polled_but_never_missing(self):
        from collectors import freshness as F, gate as G
        cal = {"events": [{"date": "2026-12-04", "time_et": "10:00", "report": "umich", "source": "estimate",
                           "name": "UMich (possible preliminary date)", "poll_only": True, "vintage": "preliminary"}], "cb_meetings": {}}
        st = {"collectors": {"sentiment": {"last_run": "2026-12-04 09:52 ET"}},
              "reports": {"umich": {"last_detected": "2026-11-27 10:07 ET", "last_detected_final": "2026-11-27 10:07 ET",
                                    "last_detected_preliminary": "2026-11-13 10:07 ET"}}}
        self.assertTrue(G.decide(C.now_et("2026-12-04 10:07"), st, cal)["run"])    # Nov final doesn't count
        st["reports"]["umich"]["last_detected_preliminary"] = "2026-12-04 10:07 ET"
        st["collectors"]["sentiment"]["last_run"] = "2026-12-04 10:07 ET"
        self.assertFalse(G.decide(C.now_et("2026-12-04 10:22"), st, cal)["run"])   # seen: stop
        self.assertEqual(F.status(C.now_et("2026-12-07 12:00"), st, cal)["missing"], [])


    def test_prelim_and_final_tracked_separately(self):
        from collectors import freshness as F
        cal = {"events": [
            {"date": "2026-12-11", "time_et": "10:00", "report": "umich", "source": "estimate", "vintage": "preliminary", "name": "UMich (preliminary)"},
            {"date": "2026-12-25", "time_et": "10:00", "report": "umich", "source": "estimate", "vintage": "final", "name": "UMich (final)"}],
            "cb_meetings": {}}
        st = {"reports": {"umich": {"last_detected_final": "2026-11-27 10:07 ET", "last_detected_preliminary": "2026-12-04 10:07 ET"}}}
        out = F.status(C.now_et("2026-12-12 12:00"), st, cal)
        self.assertEqual([a["report"] for a in out["arrived"]], ["umich"])        # prelim came a week early: fine
        out = F.status(C.now_et("2026-12-27 12:00"), st, cal)
        self.assertEqual([m["date"] for m in out["missing"]], ["2026-12-25"])     # Dec final never seen
        st["reports"]["umich"]["last_detected_final"] = "2026-12-18 10:07 ET"
        self.assertEqual(F.status(C.now_et("2026-12-27 12:00"), st, cal)["missing"], [])


class PartDatesRefreshTests(TempData):
    def test_part_dates_follow_the_recomputed_figures(self):
        _, rep = C.report_index()["umich"]
        dom = C.report_index()["umich"][0]
        C.save_json(self.tmp / "releases/sentiment/umich/2026-12.json",
                    {"report": "umich", "ref": "2026-12", "vintage": "preliminary", "status": "analysed",
                     "metrics": {"sentiment.level": 55.7, "infl_exp_5y.level": 3.3},
                     "part_dates": {"infl_exp_5y": "2026-11-01"}})
        smap = {"tbmics:1": [(date(2026, 11, 1), 51.5), (date(2026, 12, 1), 55.7)],
                "tbmpx1px5:1": [(date(2026, 11, 1), 3.7), (date(2026, 12, 1), 3.5)],
                "tbmpx1px5:2": [(date(2026, 11, 1), 3.3), (date(2026, 12, 1), 3.2)],
                "_vintage": {date(2026, 12, 1): "preliminary"}}
        changes = E.scan_revisions(dom, rep, smap, C.now_et("2026-12-06 05:31"))
        rec = C.load_json(self.tmp / "releases/sentiment/umich/2026-12.json")
        self.assertEqual(rec["metrics"]["infl_exp_5y.level"], 3.2)
        self.assertNotIn("part_dates", rec)                        # 5y caught up: no stale November label
        self.assertIn(("infl_exp_5y.level", 3.3, 3.2), [(c["key"], c["old"], c["new"]) for c in changes])
        # a part still behind keeps its own date
        smap["tbmpx1px5:2"] = smap["tbmpx1px5:2"][:1]
        C.save_json(self.tmp / "releases/sentiment/umich/2026-12.json", {**rec, "metrics": {**rec["metrics"], "infl_exp_5y.level": 3.3}})
        E.scan_revisions(dom, rep, smap, C.now_et("2026-12-06 06:00"))
        self.assertEqual(C.load_json(self.tmp / "releases/sentiment/umich/2026-12.json")["part_dates"], {"infl_exp_5y": "2026-11-01"})
