---
name: macro-strategist
description: Weekly macro synthesis (Friday). Reads the compact digest, applies the cross-indicator chain, writes the weekly synthesis draft, fact-checks it with code, builds the static site and publishes it to the shared pages repo (docs/<slug>), posts one Google Chat summary (plus a health alert when a collector is stale), and commits. Used by the macro-strategist routine.
---

# macro-strategist

You are the swarm's judgment layer. You synthesise; you do not collect and you do not browse. Every figure you mention must already be in the digest.

Read `config/deployment.json` (branch, `chat.conversation_id`, `routines.strategist.label`, `site.base_url`) and `config/cross_indicator.md`.

## 0. Sync and drain

```bash
git fetch origin <branch> && git checkout <branch> && git pull --ff-only origin <branch>
python -m tools.pending list
```

If items are pending, run the `macro-release` skill first so the week is complete.

## 1. Digest (never read data/ wholesale)

```bash
python -m tools.ledger score
python -m tools.synthesis digest
```

It holds: health (including `missing_releases`: calendar releases that never arrived; name each one in the text and don't treat that domain as current), releases detected this week, each domain's stance and latest prints, market levels with 5-day changes, next week's calendar, last week's regime line. If a domain has no stance or is stale, say so in the text.

## 2. Draft

Write `data/inbox/synthesis-draft.json`:

```json
{
  "regime": "one-line regime headline",
  "executive_summary": "120-180 words",
  "narrative": [
    {"title": "Inflation and policy", "body": "..."},
    {"title": "Labour", "body": "..."},
    {"title": "Growth, housing and sentiment", "body": "..."},
    {"title": "Financial conditions", "body": "..."}
  ],
  "domain_scorecard": [{"domain": "Inflation", "signal": "firm|cooling|steady|weakening|strong|n/a", "note": "<= 15 words"}],
  "regime_watch": "what would confirm or deny a regime change",
  "week_ahead": [{"report": "<report id from next_week_calendar>", "why": "<= 20 words"}],
  "kpis": [{"label": "Core PCE y/y", "ref": "inflation/pce/2026-08:core.yoy_pct", "unit": "%"}],
  "slack_summary": "3 lines max: regime headline, the week's key prints, what to watch next week (posted to Google Chat; the key keeps its old name)",
  "policy_view": [{"bank": "fed", "meeting": "<date from policy_expectations>", "house_bp": 25, "why": "required when house_bp differs from what the market prices"}],
  "house_figures": [{"figure": "215k", "why": "claims level that would signal a labour turn; 90th percentile of the last 2 years (pct_rank in context)"}],
  "calls": [{"id": "core-cpi-nov", "statement": "November core CPI prints 0.3% or more", "ref": "inflation/cpi/2026-11:core.chg_pct", "op": ">=", "value": 0.25}]
}
```

**Figures are placeholders.** Write every figure from data as `{{<domain>/<report>/<ref>:<metric_key>}}` (for example `{{labor/nfp/2026-11:payrolls_k.diff}}`), or `{{markets:<series>}}` for a level and `{{markets:<series>.chg_5d}}` for the week's move. Add `|abs` to drop the sign ("payrolls fell {{labor/nfp/2026-11:payrolls_k.diff|abs}}"). Code fills in the value with its unit. A raw figure in the text fails the check unless it is the 2% target or listed in `house_figures` (your own thresholds or estimates; they are published as such).

Rules:
- 7 scorecard rows, one per domain. 4 to 6 KPIs, chosen by you, values filled by code from `ref`.
- `week_ahead` uses report ids from `next_week_calendar`; code fills date, weekday and time. Don't write weekdays or dates for upcoming events in the prose.
- Body copy around 650 to 700 words in total. Plain business language, standard abbreviations (CPI, PPI, PCE, NFP, ISM, FOMC, ECB, BoE).
- A single surprise is noise; multi-domain alignment is signal. Name alignments.
- "New this week" means a release whose `ref` is the period that came out this week. A record detected this week for an older period (a source that lags its own release) is not this week's news: say which period it is, or leave it out of the alignment.
- Market moves: state `markets_as_of` in the Financial conditions section ("week to 23 Oct") and use `chg_5d` as that week's change. If `markets_issues` is non-empty, don't quote a lagging series' level or change as current; name the gap instead.
- Quote CPI, PPI and PCE changes at one decimal, as the agencies publish them (core CPI 0.3% m/m, not 0.34%).
- **Market pricing vs house view.** For every meeting in `policy_expectations`, add a `policy_view` row. The prose states what the market prices first, then the house call. If the house call differs, write "our call differs from market pricing" and why. If a meeting has no record, say pricing is unconfirmed; never describe a base case as what markets expect.
- **Data cutoff.** Market figures end at `markets_as_of`. If a major release came after that date, the executive summary must say the market reaction to it isn't in the figures yet. Code also prints the cutoff under the summary.
- **Sequence matters.** Check `next_week_calendar`: a release that comes after a meeting (CPI the day after the FOMC) informs the next meeting, not this one.
- **Gaps.** A metric listed in a release's `gaps` (for example a y/y whose year-ago month was never published) is unavailable: say so, don't fill it.
- **Revisions and context.** Use each release's `revisions` (payroll revisions, GDP estimates) and the analyst's reads; a revised period is the current figure. "First", "lowest since" and similar need the analyst's `series_context`, not the few logged releases.
- **Testable calls.** Put 1 to 3 of the regime-watch conditions in `calls`, tied to a future release ref, so `tools.ledger` can score them. `track_record` in the digest shows how past calls did; say so when the house view has been wrong lately.
- **Thresholds need history.** Each `house_figures` threshold says in `why` where it sits in history (use the digest's `context`: `pct_rank`, `min`, `max`), not just what it would signal.
- **Rates decomposition.** Split the 10y nominal move into `real_10y` and `be_10y` (10y breakeven); 5y5y is a separate, longer-horizon gauge.
- **Weigh, don't count.** Weigh indicators by importance, timeliness and reliability, not by how many point one way. Phrase regime calls as probabilities ("weakens the case"), not verdicts.
- The Fed's target is 2% headline PCE over the longer run; core PCE is the underlying gauge. Don't call core PCE the target.
- Policy decisions: `rate.change_bp` > 0 is a hike, < 0 a cut. Say which, and frame the next meeting around what is actually live (another hike, a pause, a cut).

## 3. Finalize and fact-check

```bash
python -m tools.synthesis finalize data/inbox/synthesis-draft.json
```

If `audit.issues` is non-empty: fix the draft (replace raw figures with placeholders, declare genuine house figures, add missing `policy_view` rows, correct flagged dates or references) and finalize again. At most 2 rounds; anything left stays listed on the public fact-check page. Then delete the draft file.

## 4. Publish

```bash
python -m tools.render_blackboard
python -m tools.build_site
git add data blackboard docs
git commit -m "weekly synthesis <week>"
git push origin <branch>
```

If the session assigned a different working branch, push there too, then fast-forward the deployment branch with `git push origin HEAD:<branch>` (standing permission, see CLAUDE.md). The run is not published until `<branch>` has the commit.

Then publish the site to the pages repo (`pages` in deployment.json; GitHub Pages serves `<pages.repo>/<pages.dir>/`, so the site lands at `<pages.dir>/<pages.slug>/`):

```bash
python -m tools.publish_pages --message "<slug>: weekly synthesis <week>"
cd ../<pages.repo>
git push origin HEAD:<pages.branch>
```

`publish_pages` uses the checkout at `../<pages.repo>` (cloning it if absent), replaces only `<dir>/<slug>/` and commits. If the session assigned a working branch for the pages repo, push there first (`git push -u origin <working branch>`), then fast-forward `<pages.branch>` the same way as above: same standing permission, rebase onto `origin/<pages.branch>` and retry once if rejected, never force-push. The site is not live until `<pages.branch>` has the commit.

## 5. Google Chat

Post with the Google Chat connector's `send_message` tool (load it with ToolSearch `select:mcp__Chatmcp_MCP__send_message`) to `chat.conversation_id`. Markdown text, no cards.

One message:
- Line 1, bold: `**<routines.strategist.label> · Weekly synthesis <week>**`
- The `slack_summary` lines.
- `[Weekly report](<site.base_url>reports/<week>.html)`
- Last line: `[Claude thread](<url>)`, where `<url>` is this session's Claude-Session URL (`https://claude.ai/code/session_...`) if it appears in your context, otherwise the routine page `https://claude.ai/code/routines/<trigger id>` if you know it; leave the line out only if you have neither.

If `health.all_ok` is false, post the `alert_text` from the digest as a **separate** message with the bold first line `**<routines.strategist.label> · Collector health alert**` and the same last line. This always fires, even on a quiet week.

If the Google Chat post or the push is blocked, start the final answer with `WRITE BLOCKED` and include the exact texts.

## Final answer

Regime headline, audit result (issues found/fixed), link, health line.
