---
name: macro-release
description: Drain the macro release queue. For each newly collected release, run a domain-analyst subagent, validate and merge its output, re-render the blackboard, post the alerts that pass the gate to Google Chat, and commit. Used by the macro-release routine; safe to run by hand.
---

# macro-release

Read `config/deployment.json` first: `github.branch`, `chat.conversation_id`, `routines.release.label`.

## 0. Sync

```bash
git fetch origin <branch> && git checkout <branch> && git pull --ff-only origin <branch>
python -m tools.pending list
python -m tools.expectations due
python -m tools.consensus due
python -m tools.pending health
```

If all four `count`s are 0: answer `Quiet: nothing pending.` and stop. No commit, no Chat post. This is the common case and must stay cheap. If only `tools.pending health` has a count, skip to step 4 (alerts) and step 5 (commit the outbox).

Items with `kind: revision` are periods the agency revised after we analysed them (GDP second estimate, UMich final). They go through the same steps; the brief tells the analyst what changed.

## 1. Analyse (one subagent per release, in parallel)

For each pending item:

```bash
python -m tools.pending brief <report> <ref>
```

Spawn the `domain-analyst` subagent with that JSON packet as its prompt (prefix: "Context packet:"). Run up to 7 in parallel. Each writes `data/inbox/<report>-<ref>.json`.

## 1b. Market pricing for upcoming central bank meetings

For each item from `python -m tools.expectations due` (meetings in the next 10 days without a record from the last 3 days):

```bash
python -m tools.expectations brief <bank> <meeting>
```

Spawn the `domain-analyst` subagent with that packet (prefix: "Context packet:"). It writes `data/inbox/expectations-<bank>-<meeting>.json`. Merge with `python -m tools.expectations apply <file>`; on `ok: false`, send the errors back once. No Chat post for these.

## 1c. Consensus before release day

For each item from `python -m tools.consensus due` (calendar releases in the next 3 days with surprise thresholds and no consensus yet):

```bash
python -m tools.consensus brief <report> <release_date>
```

Spawn the `domain-analyst` with that packet. It writes `data/inbox/consensus-<report>-<release_date>.json`; merge with `python -m tools.consensus apply <file>` (send errors back once). A `not_found` result is saved and retried after 20 hours. No Chat post. When the release arrives, its brief carries `preloaded_consensus`, so the release analyst doesn't have to search on the day.

## 2. Merge

For each inbox file:

```bash
python -m tools.pending apply data/inbox/<report>-<ref>.json
```

If it returns `ok: false`, send the errors back to the same analyst once and apply again. If it still fails, leave the item pending (the next run retries) and mention it in your final answer. Never edit release files yourself.

A `web` report whose release isn't out yet produces no inbox file; leave it pending.

## 3. Render

```bash
python -m tools.render_blackboard
```

## 4. Alert

```bash
python -m tools.pending alerts
```

`messages` also carries a one-off "Missing release" line for any calendar release that is overdue and not ingested (the freshness check), even when nothing else is pending. Post each entry of `messages` as its own message to `conversation_id` with the Google Chat connector's `send_message` tool (load it with ToolSearch `select:mcp__Chatmcp_MCP__send_message`; Markdown text, no cards). Each entry already starts with a bold title line naming this agent (`routines.release.label`) and the release. Post the text verbatim, then add one last line `[Claude thread](<url>)`, where `<url>` is this session's Claude-Session URL (`https://claude.ai/code/session_...`) if it appears in your context, otherwise the routine page `https://claude.ai/code/routines/<trigger id>` if you know it; leave the line out only if you have neither. If the Google Chat connector isn't attached or the post fails, don't retry in a loop: keep the outbox (skip step 5's `--clear`) and report `WRITE BLOCKED` with the exact texts.

When all posts succeeded:

```bash
python -m tools.pending alerts --clear
```

## 5. Commit

```bash
git add data blackboard
git commit -m "release: <report ref, ...>"   # add "expectations: ..." / "consensus: ..." for those records
git push origin <branch>
```

If the session assigned a different working branch, push there too, then fast-forward the deployment branch with `git push origin HEAD:<branch>` (standing permission, see CLAUDE.md). The run is not published until `<branch>` has the commit.

If the push is rejected because the Action committed meanwhile: `git pull --rebase origin <branch>` and push again (data files don't overlap). If pushing isn't permitted at all, report `WRITE BLOCKED` and list the files.

## Final answer

Two to five lines: what was analysed, what alerted, anything left pending and why.
