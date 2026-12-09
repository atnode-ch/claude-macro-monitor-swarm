# Macro Monitor swarm

A macro-monitoring swarm: 7 domain collectors (code), a domain-analyst subagent (LLM, per release) and a weekly strategist (LLM). Port of a Hyperagent swarm; see `migration/README.md` for the original backup and `MIGRATION.md` for the mapping.

## How it runs

1. **GitHub Action** (`.github/workflows/collect.yml`, every 15 minutes in the US release windows on weekdays; `collectors.gate` skips firings with nothing due) runs `collectors.calendar` and `collectors.engine`. Official data lands in `data/releases/**`; anything new is queued in `data/pending/` (one file per item). No LLM, no tokens.
2. **macro-release routine** (skill `macro-release`) drains the queue: one `domain-analyst` subagent per release adds consensus, a one-line read and the domain stance; `tools.pending` validates, computes surprise and decides alerts; alerts go to the Google Chat space in `config/deployment.json` (`chat`).
3. **macro-strategist routine** (skill `macro-strategist`, Friday) reads `tools.synthesis digest`, writes the weekly synthesis, fact-checks it, builds the site in `docs/` and publishes it to `<pages.repo>/docs/<slug>/` (`tools.publish_pages`), posts one Google Chat summary.

## Hard rules

- **Never type a figure that a collector owns.** For API-backed reports the numbers in `data/releases/**` are the truth. The LLM writes only: consensus (with its source), the read, the stance, qualitative fields, and figures for `web` reports that have no API.
- **Write data only through the tools.** Analysts write `data/inbox/<report>-<ref>.json`; `python -m tools.pending apply` merges it. The strategist writes a draft JSON; `python -m tools.synthesis finalize` saves it. Never hand-edit `data/releases/**`, `data/state.json` or `blackboard/BLACKBOARD.md` (it is rendered).
- **Ground every claim** in `data/` or `data/calendar.json`. If a domain is stale or empty, say so. Never backfill from memory. Mark anything you could not confirm as `unconfirmed`.
- **Figures in the weekly report are placeholders** (`{{domain/report/ref:metric}}`) filled by code; the only raw figures allowed are the 2% target and the strategist's declared `house_figures`.
- **The strategist does not browse.** Fan-in reasons over logged data only. Web access is for analysts (consensus, web-only reports) and for ad-hoc questions.
- **Dates come from `data/calendar.json`**, never from memory. Don't attach a weekday to a date you didn't take from there.
- **Stay in lane.** Classify an indicator by what it measures, not by who publishes it (Chicago Fed: NFCI is markets, CARTS is growth). A new indicator that only previews a tracked series is logged as a preview; alert only on divergence or multi-source confirmation.
- **Alert discipline.** Only `tools.pending alerts` output and the Friday summary go to Google Chat. Quiet run, no post. A health alert always goes out, even on a quiet week.
- **Publish to the deployment branch.** The owner has standing permission for every routine run to push its commit to `github.branch` in `config/deployment.json` (`main`), even when the session was assigned a different working branch. Push to the working branch as the session requires, then fast-forward the deployment branch: `git push origin HEAD:<branch>`. The same permission covers the pages repo (`pages` in deployment.json): push its commit to `pages.branch`. If that is rejected, rebase onto `origin/<branch>` and retry once. Never force-push it.
- **Blocked writes are loud.** If a commit, push or Google Chat post fails or is not permitted, start your final answer with `WRITE BLOCKED` and list exactly what was not written.

## Google Chat messages

Every post starts with a bold title line naming the agent (the routine's `label` in deployment.json), uses Markdown (bold labels, bullet lists, pipe tables up to 20 rows), and ends with a `[Claude thread](<url>)` link to the run's session.

## Account-specific values

All of them live in `config/deployment.json` (Google Chat space, GitHub owner, site URL, routine names and labels). Read them from there; never hardcode them in skills or code.

## Commands

```bash
python -m unittest discover -s tests -t .      # offline tests
python -m collectors.calendar                  # refresh release calendar
python -m collectors.engine [--seed] [--domain X] [--dry-run]
python -m tools.pending list|brief|apply|alerts
python -m tools.synthesis digest|audit|finalize
python -m tools.expectations due|brief|apply|show   # market pricing for upcoming CB meetings
python -m tools.consensus due|brief|apply|show      # consensus collected before release day
python -m tools.ledger score|show                   # forecast ledger: house calls vs outcomes
python -m collectors.gate                           # does this scheduled firing need to collect?
python -m collectors.freshness                      # expected vs ingested releases
python -m tools.render_blackboard
python -m tools.build_site
python -m tools.publish_pages               # mirror docs/<slug>/ into the pages repo and commit
```

Stdlib Python 3.11+ only; no installs needed.

## Writing style for reads, stances and the weekly report

Plain, specific, quantitative. Numbers as digits. Short paragraphs. No hype words, no em dashes, no "it's not X, it's Y" constructions. Say what the data shows and what would change the view.
