---
title: Cron MCP server check -- name a scheduled job's missing MCP servers and sign-ins before its next run
summary: "Built: [#53172](https://github.com/kirodotdev/KiroCrew/pull/53172) merged on 2026-12-19. Acceptance requested from a maintainer; the status flips to `implemented` when one records it in that document. Verified at `220e37b5746`: `McpCheck` (`cron_service/mcp_check.py`) names a job's missing MCP servers in the `cron_update` answer, on the Schedule row (`mcp_missing` in `GET /api/crons`) and in one bell note per build (`notifications/cron_mcp_check_note.py`)."
status: draft
author: jingchaodev
created: 2026-12-17
last-audited: 2026-12-19
audited-at: 220e37b5746
doc-pr: null
implementation-prs: [53172]
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Cron MCP server check

- Status: draft. On main since #53172 merged on 2026-12-19. Acceptance requested from
  a maintainer.
- Implementation: [#53172](https://github.com/kirodotdev/KiroCrew/pull/53172), merged on
  2026-12-19 as `220e37b57460`. The default it turns on, new warnings in three places
  people already use (section 4), still waits on a maintainer's sign-off.
- Code read at `220e37b5746` (main, with #53172 merged).

## Summary

A scheduled agent job's runs can call an MCP server, or a server behind a
Connections sign-in, that later goes away. Kiro Crew then names the missing server
in three places: the `cron_update` answer, the job's row on the Schedule page, and
one bell note at the first gateway start on a new build. The check never pauses,
edits or skips a job. The decision this RFC asks for: all three are on by default,
and none has a setting.

## 1. Problem

A job's next run goes on without a server when the person removes or renames it,
switches it off on the MCP Servers page, its program is no longer found, or its
Connections sign-in is gone. Today Kiro Crew tells the person only after the harm:

- The spec rebuild names a dropped program only in the gateway log
  (`src/kiro_crew/docs/troubleshooting.md`, "MCP tools not working").
- `kirocrew doctor` names a job only after it failed or auto-paused
  (`_doctor_cron_health` in `src/kiro_crew/doctor_checks/workload.py`).
- A run's result says a declared server was not ready only after that run
  (`declared_mcp_not_ready_note` in `src/kiro_crew/agent_sdk/mcp_problems.py`, which
  the cron turn calls).

Nothing checks a job when it is saved or after an update, and nothing keeps which
servers a job's runs used. A daily job that loses a server after an update fails,
or answers without its tools, once a day. The person learns it from a bad result,
often a day later.

## 2. Goals and non-goals

Goals:

- Name what a job lacks before its next run, where the person or the Bot looks: a
  save, the Schedule page, and the first start after an update.
- Read files only: no network probe, no session, no agent spec.
- Use one rule for all three places (`McpCheck` in `cron_service/mcp_check.py`), so
  they always agree.

Non-goals:

- Pausing, skipping, editing or repairing a job.
- A check before the model starts each run, or per-job tool limits (#49472).
- Showing why a failed job's last run failed (#47310).
- Probing a server over the network, or seeing a grant revoked at the provider
  while its files stay.
- Script and command jobs, whose MCP calls go through the script runner.

## 3. Design

As built in #53172:

| Part | Behaviour |
|---|---|
| What a job needs | The servers its own agent runs called that the MCP Servers page lists, kept on the job for 20 runs (`CronJob.mcp_servers_used`, `USED_RUN_WINDOW`). Each agent run records them (`mcp_check.after_agent_run`). A new job has no runs, so it has nothing to check. |
| Reasons | One fixed reason per server, each with a stable code: `not set up`, `switched off on the MCP Servers page`, `program not found`, `not signed in on the Connections page` (`McpCheck.missing`). No reason holds a command's text. |
| Which jobs | Every reason holds for a job that runs only `kirocrew` or `kirocrew-worker`, the agents whose spec carries the default agent's servers, with no Bot and no `project_path`. Any other agent job is told only `switched off`. Script, command and reminder jobs are not checked. |
| Sources | Files only, each read once per pass: the scope switches, the drop record, the MCP Servers listing and the Connections card's grant verdict. A source that cannot be read names nothing. |
| `cron_update` answer | Ends with a redacted warning that names each server and its reason. `cron_add` adds none: a new job has no runs yet. |
| Schedule row | `GET /api/crons` carries `mcp_missing: [{server, reason, code}]`. The row shows a warn badge under the job's name, and its `InfoTip` gives each reason in the page's language. |
| Bell note | One keyed `system.cron` note at the first gateway start on a new build (`restart_resume.running_build`, stored in `cron-mcp-check.json`). |

### The bell note

For one job, the note reads:

> **A scheduled job is missing MCP servers**
>
> - **daily-digest**: github (not set up), jira (program not found), notion (not
>   signed in on the Connections page), slack-x (switched off on the MCP Servers page)
>
> Fix them on the MCP Servers or Connections page before these jobs run again. Each
> job's row on the Schedule page shows what it lacks.

With more than one job, the title is "Scheduled jobs are missing MCP servers". The
body lists at most 10 enabled jobs and 4 servers per job, and counts the rest. A
paused job is left out.

How often it rings:

- At most once per build: at the first gateway start on a new build, and only when
  the set of jobs, servers and reasons differs from the stored note.
- A later start on the same build rings nothing. It only drops what is back,
  quietly, and removes the note once nothing is left.
- A new build with the same set rings nothing new.

## 4. The default this changes

All three places are on for every installation, and none has a setting. This is the
product-shape decision the review asks a maintainer to record.

Why each is on by default:

- **The `cron_update` answer.** The Bot that changes the job reads the answer and
  can tell the person at once. It costs one sentence, only when something is missing.
- **The Schedule row.** The Schedule page is where a person checks a job. The badge
  shows only on a job that lacks something, and it goes away when the server is
  back. It sends nothing.
- **The bell note.** An update is when the spec rebuild drops a program it no longer
  finds, and the person may not open the Schedule page before the next run. The
  note rings at most once per build.

Why there is no setting:

- The person who gains is the one who does not know that a job lost a server. An
  opt-in setting reaches only people who already check.
- The cost has a fixed bound: one sentence in an answer, one badge per affected row,
  and one note per build. The check changes no job and starts no turn.
- The person keeps control through what exists today: the `system.cron` channel's
  priority and mute in Settings -> Notifications, Do Not Disturb, and closing the
  note.

## 5. Alternatives

- **`kirocrew doctor`.** Not chosen: it names a job only after the job failed or
  auto-paused, and only when the person runs it. A doctor line that reuses `McpCheck`
  is a small follow-up.
- **Naming it only in a run's result.** Not chosen: the result already names a
  server that was not ready, but only after the run that lacked it. For a daily job
  that is a day late.
- **An opt-in setting, off by default.** Not chosen, for the reason in section 4. It
  is a small follow-up if a maintainer prefers it.
- **A check before each run that pauses or skips the job (#49472).** Not chosen: it
  changes what a job does. This check only names what is missing.
- **A network probe of each server.** Not chosen: it opens a connection per server
  on every pass, and probing a stdio server starts its program.

## 6. Plan

One implementation PR, #53172, merged on 2026-12-19.

## 7. Backward compatibility

Additive. `mcp_servers_used` is a new optional job field: an older record reads as
empty, and a cleared value stays cleared. `mcp_missing` is a new response field.
Only the `cron_update` answer gains a sentence. No path, record, key or validator is
removed or tightened.

## 8. Security

The check reads local files only and starts no program. Each server name is redacted
on every surface: the row (`cron_board.py`), the `cron_update` answer (`mcp_cron.py`)
and the note body. The note's stored record keeps a sha256 digest of each server
name, never the name. Each reason is one of four fixed texts, so no command text
leaves the gateway.

## 9. Open questions

1. Should a setting exist anyway, on by default, to turn the bell note off? Today the
   way to stop it is the `system.cron` mute, which also silences job result notes.
2. Should `kirocrew doctor` also list these jobs?
