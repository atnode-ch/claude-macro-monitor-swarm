"""Static site -> docs/<pages.slug>/ (staging copy; tools.publish_pages mirrors it to the pages repo).

    python -m tools.build_site [--week 2026-W41]

Pages per edition: reports/<week>.html (business briefing), blackboard/<week>.html
(full blackboard), audit/<week>.html (automated internal consistency check). index.html is
regenerated from the files on disk, so there are no insert markers to maintain.
Everything is plain HTML/CSS, no CDN.
"""
import argparse
import html
import re
import shutil
import sys

from collectors import common as C
from tools import render_blackboard, store

SITE = C.ROOT / "docs" / C.deployment().get("pages", {}).get("slug", "macro-monitor")

CSS = """/* ThoughtNode "Tactile Archival". Tokens from tn-skill-brand-thoughtnode. Fonts and mark are copied from site_assets/ (self-hosted, from thoughtnode.ch). */
@font-face{font-family:Newsreader;src:url(fonts/newsreader-400.woff2) format("woff2");font-weight:400;font-style:normal;font-display:swap}
@font-face{font-family:Newsreader;src:url(fonts/newsreader-500.woff2) format("woff2");font-weight:500;font-style:normal;font-display:swap}
@font-face{font-family:Newsreader;src:url(fonts/newsreader-400italic.woff2) format("woff2");font-weight:400;font-style:italic;font-display:swap}
@font-face{font-family:"Source Sans 3";src:url(fonts/sourcesans3-400.woff2) format("woff2");font-weight:400;font-style:normal;font-display:swap}
@font-face{font-family:"Source Sans 3";src:url(fonts/sourcesans3-600.woff2) format("woff2");font-weight:600;font-style:normal;font-display:swap}
@font-face{font-family:"IBM Plex Mono";src:url(fonts/plexmono-400.woff2) format("woff2");font-weight:400;font-style:normal;font-display:swap}
:root{--vellum:#F9F6F0;--linen:#F1ECE2;--card:#FFFDF9;--ink:#1C2321;--ink2:#4A524E;--dim:#646A65;--rule:rgba(28,35,33,.12);
--oxblood:#7A2E2A;--brass:#A8813A;--sage:#56654A;--cloth:#1C2321;--cloth-ink:#EEE9DF;--cloth-brass:#D2AE68;
--serif:Newsreader,"Iowan Old Style",Georgia,"Times New Roman",serif;--sans:"Source Sans 3","Source Sans Pro",system-ui,-apple-system,"Segoe UI",sans-serif;--mono:"IBM Plex Mono",ui-monospace,Menlo,Consolas,monospace}
@media (prefers-color-scheme:dark){:root{--vellum:#1c2321;--linen:#232b28;--card:#27302d;--ink:#eee9df;--ink2:#c3c1b7;--dim:#9a9c93;--rule:rgba(238,233,223,.13);--oxblood:#c9776e;--brass:#d2ae68;--sage:#a9b99a;--cloth:#141a18}}
*{box-sizing:border-box}
body{margin:0;background:var(--vellum);color:var(--ink);font:18px/1.65 var(--sans)}
main{max-width:920px;margin:0 auto;padding:0 20px 72px}
header.mast{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;padding:22px 0 14px;border-bottom:1px solid var(--rule);margin-bottom:36px}
.brand{display:flex;align-items:center;gap:10px;text-decoration:none;color:var(--ink);font:400 24px/1 var(--serif)}
.brand img{height:32px;width:auto;flex:none}
@media (prefers-color-scheme:dark){.brand img{background:#F9F6F0;border-radius:6px;padding:3px}}.brand em{font-style:normal;color:var(--dim);font-size:15px;font-family:var(--sans);letter-spacing:.02em;margin-left:4px}
nav{display:flex;gap:6px;font-size:14px;font-weight:600}
nav a{padding:6px 14px;border:1px solid var(--rule);border-bottom-color:var(--brass);border-radius:6px 6px 0 0;text-decoration:none;color:var(--ink2);background:var(--linen)}
nav a:hover{color:var(--oxblood)}
a{color:var(--oxblood);text-underline-offset:3px}
h1{font:400 40px/1.15 var(--serif);margin:4px 0 8px;letter-spacing:-.01em}
h2{font:500 24px/1.25 var(--serif);margin:44px 0 12px;padding-bottom:6px;border-bottom:1px solid var(--rule)}
h3{font:500 19px/1.3 var(--serif);margin:24px 0 4px}
p{margin:0 0 14px}
.muted{color:var(--dim);font-size:15px}
.muted:first-child{font-family:var(--mono);font-size:13px;letter-spacing:.04em;text-transform:uppercase}
.banner{background:var(--card);border:1px solid var(--rule);border-left:4px solid var(--oxblood);border-radius:4px;padding:16px 20px;margin:20px 0;font:italic 400 22px/1.4 var(--serif);box-shadow:0 1px 3px rgba(28,35,33,.08)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:14px;margin:20px 0}
.kpi{background:var(--card);border:1px solid var(--rule);border-top:3px solid var(--brass);border-radius:4px;padding:14px 16px;box-shadow:0 1px 3px rgba(28,35,33,.08)}
.kpi .v{font:400 30px/1.1 var(--mono);color:var(--ink)}.kpi .l{font-size:14px;color:var(--dim);margin-top:4px}
.table-wrap{overflow-x:auto;border:1px solid var(--rule);border-radius:4px;background:var(--card)}
table{border-collapse:collapse;width:100%;font-size:15px;line-height:1.5}
th,td{border-bottom:1px solid var(--rule);padding:9px 12px;text-align:left;vertical-align:top}
tr:last-child td{border-bottom:0}
th{background:var(--linen);font:600 12px/1.3 var(--sans);letter-spacing:.08em;text-transform:uppercase;color:var(--ink2);border-bottom:2px solid var(--brass)}
td:first-child{font-weight:600}
.bars{display:flex;gap:16px;align-items:flex-end;height:190px;border-bottom:1px solid var(--ink2);padding:8px 0;margin:14px 0}
.bar{flex:1;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;height:100%}
.bar .b{width:56%;background:var(--brass);border-radius:2px 2px 0 0}
.bar .t{font:400 14px var(--mono);margin-bottom:4px}.bar .n{font-size:13px;color:var(--dim);margin-top:6px;text-align:center}
.row{display:flex;justify-content:space-between;align-items:center;gap:16px;padding:14px 0;border-bottom:1px solid var(--rule)}
.row strong{font:500 18px var(--mono);color:var(--oxblood);margin-right:6px}
.row div:last-child{white-space:nowrap;font-size:15px}
.qa{display:inline-block;font:600 11px/1 var(--sans);letter-spacing:.12em;text-transform:uppercase;color:var(--sage);border:1.5px solid var(--sage);border-radius:3px;padding:4px 7px;margin-right:12px;transform:rotate(-2deg)}
.qa.open{color:var(--oxblood);border-color:var(--oxblood)}
@media (max-width:640px){body{font-size:17px}h1{font-size:32px}.row{flex-direction:column;align-items:flex-start;gap:8px}.row div:last-child{white-space:normal}}
footer{margin-top:56px;padding-top:16px;border-top:1px solid var(--rule);font-size:14px;color:var(--dim)}
footer .tag{font:italic 400 16px var(--serif);color:var(--ink2);display:block;margin-bottom:4px}
"""


def page(title, body, depth=1):
    dep = C.deployment()
    up = "../" * depth
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title><link rel="stylesheet" href="{up}style.css"></head><body><main>
<header class="mast"><a class="brand" href="{up}index.html"><img src="{up}img/mark-flat.svg" alt="" width="39" height="32">ThoughtNode<em>Macro Monitor</em></a><nav><a href="{up}index.html">Editions</a></nav></header>
{body}
<footer><span class="tag">Master the machine. Multiply the mind.</span>{html.escape(dep['site'].get('footer', ''))}</footer></main></body></html>
"""


def md_to_html(md):
    """Enough markdown for the blackboard: headings, pipe tables, bold, italics, links, paragraphs."""
    def inline(s):
        s = html.escape(s, quote=False)
        s = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r'<a href="\2" target="_blank" rel="noopener">\1</a>', s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"(?<![\w])_([^_]+)_(?![\w])", r"<em>\1</em>", s)
        return s.replace("\\|", "|")
    out, table = [], []

    def flush():
        if not table:
            return
        rows = [re.split(r"(?<!\\)\|", r.strip().strip("|")) for r in table if not re.match(r"^\|[-|: ]+\|$", r.strip())]
        h = "".join(f"<th>{inline(c.strip())}</th>" for c in rows[0])
        b = "".join("<tr>" + "".join(f"<td>{inline(c.strip())}</td>" for c in r) + "</tr>" for r in rows[1:])
        out.append(f'<div class="table-wrap"><table><thead><tr>{h}</tr></thead><tbody>{b}</tbody></table></div>')
        table.clear()
    for ln in md.splitlines():
        if ln.strip().startswith("|"):
            table.append(ln)
            continue
        flush()
        if ln.startswith("# "):
            out.append(f"<h1>{inline(ln[2:])}</h1>")
        elif ln.startswith("## "):
            out.append(f"<h2>{inline(ln[3:])}</h2>")
        elif ln.strip():
            out.append(f"<p>{inline(ln)}</p>")
    flush()
    return "\n".join(out)


def _fmt_kpi(k):
    v = k.get("value")
    if v is None:
        return "n/a"
    unit = k.get("unit", "")
    return f"{v:,.1f}{unit}" if abs(v) < 1000 else f"{v:,.0f}{unit}"


def inflation_bars():
    bars = []
    for rid, key, label in (("cpi", "headline.yoy_pct", "CPI"), ("cpi", "core.yoy_pct", "Core CPI"),
                            ("pce", "headline.yoy_pct", "PCE"), ("pce", "core.yoy_pct", "Core PCE")):
        latest = store.latest_per_report("inflation").get(rid)
        v = (latest or {}).get("metrics", {}).get(key)
        if v is None:
            continue
        h = max(0.0, min(100.0, v / 8 * 100))
        bars.append(f'<div class="bar"><div class="t">{v:+.1f}%</div><div class="b" style="height:{h:.1f}%"></div>'
                    f'<div class="n">{label}<br>{latest["ref"]}</div></div>')
    if not bars:
        return ""
    return '<h2>Inflation, y/y</h2><div class="bars">' + "".join(bars) + "</div><p class='muted'>Scale 0 to 8%. Fed target: 2% headline PCE over the longer run.</p>"


def _bp(v):
    return "n/a" if not isinstance(v, (int, float)) else "{:+.0f}bp".format(v)


def report_page(s):
    esc = html.escape
    kpis = "".join(f'<div class="kpi"><div class="v">{_fmt_kpi(k)}</div><div class="l">{esc(k["label"])}</div></div>'
                   for k in s.get("kpis", []))
    score = "".join(f"<tr><td>{esc(d.get('domain', ''))}</td><td>{esc(d.get('signal', ''))}</td><td>{esc(d.get('note', ''))}</td></tr>"
                    for d in s.get("domain_scorecard", []))
    narr = "".join(f"<h3>{esc(p.get('title', ''))}</h3><p>{esc(p.get('body', ''))}</p>" for p in s.get("narrative", []))
    wa = "".join(f"<tr><td>{esc(e.get('weekday') or '')} {esc(e.get('date') or 'tbc')}</td><td>{esc(e.get('time_et') or '')}</td>"
                 f"<td>{esc(e.get('name', ''))}{' (est.)' if e.get('date_source') == 'estimate' else ''}</td><td>{esc(e.get('why', ''))}</td></tr>"
                 for e in s.get("week_ahead", []))
    issues = len(s.get("audit", {}).get("issues", []))
    dc = s.get("data_cutoff") or {}
    cutoff = ""
    if dc:
        late = dc.get("released_after_market_data") or []
        cutoff = (f"<p class='muted'>Data cutoff: written {esc(dc.get('generated_at') or '')}; market figures as of "
                  f"{esc(dc.get('markets_as_of') or 'n/a')}"
                  + (f". Released after the market data end, so not reflected in the market figures: {esc(', '.join(late))}" if late else "")
                  + ".</p>")
    pol = s.get("policy_pricing") or []
    pol_html = ""
    if pol:
        rows = "".join(
            f"<tr><td>{esc(r['name'])} {esc(r['meeting'])}</td><td>{esc(r['market_line'].split(': ', 1)[-1])}</td>"
            f"<td>{_bp(r.get('house_bp'))}"
            f"{' (differs from market)' if r.get('differs') else ''}</td><td>{esc(r.get('why') or '')}</td></tr>" for r in pol)
        pol_html = ("<h2>Central bank meetings: market pricing vs house view</h2><div class='table-wrap'><table><thead><tr>"
                    "<th>Meeting</th><th>Market pricing and survey (logged)</th><th>House view</th><th>Why</th></tr></thead>"
                    f"<tbody>{rows}</tbody></table></div>")
    corr = s.get("corrections") or []
    corr_html = ""
    if corr:
        items = "".join(f"<li><strong>{esc(c.get('date', ''))}</strong>: {esc(c.get('summary', ''))}"
                        + ("<ul>" + "".join(f"<li>{esc(x)}</li>" for x in c.get("items", [])) + "</ul>" if c.get("items") else "")
                        + ("<p class='muted'>Sources: " + " · ".join(f'<a href="{esc(u)}">{esc(u.split("/")[2])}</a>' for u in c.get("sources", [])) + "</p>" if c.get("sources") else "")
                        + "</li>" for c in corr)
        corr_html = f"<div class='banner'>Corrected edition. See the correction note at the end.</div>"
        corr_tail = f"<h2>Corrections</h2><ul>{items}</ul>"
    else:
        corr_tail = ""
    body = f"""<p class="muted">No. {esc(s['week'])} · week ending {esc(s['week_ending'])}</p>
<h1>Weekly macro briefing</h1>
{corr_html}
<div class="banner">{esc(s.get('regime', ''))}</div>
<h2>Executive summary</h2><p>{esc(s.get('executive_summary', ''))}</p>
{cutoff}
<div class="kpis">{kpis}</div>
<h2>Domain scorecard</h2><div class="table-wrap"><table><thead><tr><th>Domain</th><th>Signal</th><th>Note</th></tr></thead><tbody>{score}</tbody></table></div>
<h2>What the data is saying</h2>{narr}
{inflation_bars()}
<h2>Regime watch</h2><p>{esc(s.get('regime_watch', ''))}</p>
{pol_html}
<h2>Week ahead</h2><div class="table-wrap"><table><thead><tr><th>Date</th><th>ET</th><th>Release</th><th>Why it matters</th></tr></thead><tbody>{wa}</tbody></table></div>
<h2>Monitoring status</h2><p>{esc(s.get('swarm_health', ''))}</p>
<p class="muted">Figures come from official sources (FRED, BLS, BEA, Fed, ECB, BoE) via deterministic collectors.
<a href="../blackboard/{esc(s['week'])}.html">Full blackboard</a> · <a href="../audit/{esc(s['week'])}.html">Automated internal consistency check ({issues} issue{'s' if issues != 1 else ''} detected)</a>. Independent verification: not yet run.</p>
{corr_tail}"""
    return page(f"Macro briefing {s['week']}", body)


def audit_page(s):
    a = s.get("audit", {})
    rows = "".join(f"<tr><td>{html.escape(i['type'])}</td><td>{html.escape(str(i.get('text', '')))}</td><td>{html.escape(i['problem'])}</td></tr>"
                   for i in a.get("issues", [])) or "<tr><td colspan=3>No internal consistency issues detected.</td></tr>"
    house = "".join(f"<tr><td>{html.escape(h.get('figure', ''))}</td><td>{html.escape(h.get('why', ''))}</td></tr>"
                    for h in a.get("house_figures", []))
    house_html = ("<h2>House figures</h2><p class='muted'>Figures the strategist set itself (thresholds, estimates). They are not from logged data.</p>"
                  f"<div class='table-wrap'><table><thead><tr><th>Figure</th><th>Why</th></tr></thead><tbody>{house}</tbody></table></div>") if house else ""
    refs = a.get("figure_refs")
    refs_html = f"<p class='muted'>{len(refs)} figures in the text were filled by code from logged data.</p>" if refs is not None else ""
    scope = a.get("scope") or ("Internal consistency only: weekday/date consistency, week-ahead items against the release calendar, "
                               "quoted figures against the logged data, KPI references. It does not check that the logged data are complete or current, "
                               "or that the interpretation is right.")
    body = f"""<h1>Internal consistency check {html.escape(s['week'])}</h1>
<p class="muted">Automated checks run {html.escape(a.get('checked_at', ''))}. {html.escape(scope)} Corrections are applied before publishing; anything left is listed here.</p>
<div class="table-wrap"><table><thead><tr><th>Check</th><th>Item</th><th>Finding</th></tr></thead><tbody>{rows}</tbody></table></div>
{refs_html}{house_html}
<p><a href="../reports/{html.escape(s['week'])}.html">Back to the briefing</a></p>"""
    return page(f"Consistency check {s['week']}", body)


def index_page():
    rows = []
    for p in sorted((SITE / "reports").glob("*.html"), reverse=True):
        wk = p.stem
        s = C.load_json(C.DATA / "synthesis" / f"{wk}.json", {})
        n = len(s.get("audit", {}).get("issues", []))
        rows.append(f'<div class="row"><div><strong>{wk}</strong> · {html.escape(s.get("regime", ""))}</div>'
                    f'<div><span class="qa{" open" if n or s.get("corrections") else ""}">'
                    f'{"Corrected" if s.get("corrections") else ("0 consistency issues" if not n else f"{n} consistency issues")}</span>'
                    f'<a href="reports/{wk}.html">Briefing</a> · <a href="blackboard/{wk}.html">Blackboard</a> · '
                    f'<a href="audit/{wk}.html">Consistency check</a></div></div>')
    from tools import ledger
    t = ledger.summary()
    track = (f"<h2>Track record</h2><p class='muted'>Central bank calls: house view right {t['policy_house_right']} of {t['policy_scored']}"
             + (f"; market pricing right {t['policy_market_right']} of {t['policy_with_market']}" if t["policy_with_market"] else "")
             + f". Testable calls: {t['metric_right']} of {t['metric_scored']} right. {t['open']} open.</p>"
             if t["policy_scored"] or t["metric_scored"] or t["open"] else "")
    body = f"""<h1>{html.escape(C.deployment()['site'].get('title', 'Macro Monitor'))}</h1>
<p class="muted">Weekly synthesis of 7 macro domains (inflation, labour, growth, housing, sentiment, central banks, financial conditions).
Collectors pull official data every weekday; an LLM strategist writes the weekly read from that data only.</p>
{track}
<h2>Editions</h2>{''.join(rows) or '<p>No editions yet.</p>'}"""
    return page("Macro Monitor", body, depth=0)


def build(week=None):
    files = sorted((C.DATA / "synthesis").glob("*.json"))
    target = C.DATA / "synthesis" / f"{week}.json" if week else (files[-1] if files else None)
    SITE.mkdir(parents=True, exist_ok=True)
    (SITE / "style.css").write_text(CSS, encoding="utf-8")
    shutil.copytree(C.ROOT / "site_assets", SITE, dirs_exist_ok=True)
    written = ["style.css"]
    if target and target.exists():
        s = C.load_json(target)
        wk = s["week"]
        for sub, content in (("reports", report_page(s)), ("audit", audit_page(s)),
                             ("blackboard", page(f"Blackboard {wk}", md_to_html(render_blackboard.render(rows=12))))):
            (SITE / sub).mkdir(exist_ok=True)
            (SITE / sub / f"{wk}.html").write_text(content, encoding="utf-8")
            written.append(f"{sub}/{wk}.html")
    (SITE / "index.html").write_text(index_page(), encoding="utf-8")
    written.append("index.html")
    root_index = C.ROOT / "docs" / "index.html"
    if not root_index.exists():
        root_index.write_text('<!doctype html><meta http-equiv="refresh" content="0; url=macro-monitor/">', encoding="utf-8")
    return written


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--week")
    a = ap.parse_args(argv)
    print("\n".join(build(a.week)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
