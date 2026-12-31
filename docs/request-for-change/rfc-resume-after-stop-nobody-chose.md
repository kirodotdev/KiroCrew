---
title: Chats cut by a stop nobody chose resume on the next start, also on the same build
status: in-progress
author: adele-with-a-b
created: 2026-12-15
last-audited: 2026-12-15
audited-at: 35e71a790b
doc-pr: null
implementation-prs: [53977]
tracking-issues: [53098]
supersedes: []
superseded-by: []
---

# RFC: Chats cut by a stop nobody chose resume on the next start

- Status: `in-progress`. A maintainer's approval of this document's pull request is the design sign-off for [#53098](https://github.com/kirodotdev/KiroCrew/issues/53098) (`tier:T3`). The change is built in [#53977](https://github.com/kirodotdev/KiroCrew/pull/53977), which is open; nothing of it is on main. Code read at main `35e71a790b` and `28f4b0d1bd`, and at `5293911f371d` and `ee6c5cb793`, commits of #53977. This document lands on its own because the change moves a default, and the First Principles lane reads that decision off the base branch.
- Tracking issue: [#53098](https://github.com/kirodotdev/KiroCrew/issues/53098)
- Implementation: [#53977](https://github.com/kirodotdev/KiroCrew/pull/53977)
- Amends: the rule of [#40021](https://github.com/kirodotdev/KiroCrew/pull/40021), whose row for any stop (`kirocrew stop`, `systemctl stop`/`restart`, Ctrl-C, desktop quit) reads "recorded, never resumed on their own".

## Problem

When something other than the user stops the gateway and the next start runs the same build, the chats that stop cut stay cut. That is a host reboot, a reinstall of the same version, a service restart a script or an operator runs (`systemctl --user restart`, `launchctl kickstart -k`), a bare SIGTERM, or a `kirocrew restart` that restarts the service or stops and spawns the gateway. The boot logs one WARNING, and each chat waits for someone to run `kirocrew resume` or press Resume. On a host nobody is watching, unattended work (a long build, a review loop) stops until the owner reads a log.

#40021 chose that rule for every stop: "a stop is how an operator ends runaway turns, so a stop must not bring them back on its own". The project already tells a stop the user chose from one they did not: only the first writes the user-stop mark, and only it ends YOLO and chat trust ([2026-11-18](../decisions/2026-11-18-yolo-and-chat-trust-survive-every-exit-the-user-did-not-choose.md)). A desktop relaunch that comes back on the version it left resumes its chats ([2026-12-08](../decisions/2026-12-08-updates-install-overnight-and-never-pop-up.md)). A `systemctl restart` on the same build keeps the grants and leaves the chats cut.

## Current behavior

Verified at main `35e71a790b`:

1. The graceful shutdown records the chats it cuts, with its build, in `resume-after-stop.json` (`record_running_slots` with `stop=True`, in `src/kiro_crew/dashboard/restart_resume.py`).
2. The first boot after it resumes them only on another build: `record_resumes` returns `stop_build is None or stop_build != build`. On the same build the boot logs "N chat(s) were cut by the last stop (...). To resume them, run: kirocrew resume" (`log_last_stop`).
3. `kirocrew stop`, the desktop Quit of a gateway the desktop app started, Ctrl+C and `POST /api/shutdown` with `user_stop` write the user-stop mark (`mark_user_stop` in `src/kiro_crew/kept_grants.py`). No other exit writes it. The boot reads it once per process (`boot_verdict`).
4. `kirocrew restart` writes no mark. Its docstring says it "resumes nothing itself: a stop may have been the way to end those turns, so resuming them is the operator's call" (`_restart` in `src/kiro_crew/cli_server_restart.py`).
5. A `kirocrew restart` of a POSIX gateway a supervisor runs (no generated service unit launched it, no terminal on stdin, inside its parent's process group) stops nothing: the gateway restarts itself in place (`restart_in_place` in `src/kiro_crew/cli_restart_in_place.py`, through `POST /api/restart/when-idle`). That is a planned restart: `_restart_gateway` writes `resume-after-restart.json` (`record_running_slots` without `stop`), and the next boot resumes those chats on any build while the record is fresh (`take_intent_ordered`).

## Options

| Option | Same build, after a stop that left no mark | Cost |
|---|---|---|
| A. The mark decides | the chats that stop cut resume, once | a stop meant to end a runaway turn has to be one that writes the mark |
| B. Keep today's rule | nothing resumes; the log line and `kirocrew resume` | an unattended host stays cut until someone reads a log |
| C. An opt-in setting | they resume only where an operator turned it on | a new setting where the mark already tells the two cases apart |

Under A, `kirocrew restart` has two answers:

| Option | What `kirocrew restart` does | Cost |
|---|---|---|
| A1. No mark, as today | the boot after it resumes the chats its stop cut | a restart no longer ends a runaway turn |
| A2. A mark of its own kind | holds the resume back and ends no grants | a second kind of mark; the same service restart then resumes when a script runs it and not when `kirocrew restart` does |

## Decision

Option A with A1. On the same build, the user-stop mark decides whether the first boot after a graceful stop resumes the chats that stop cut:

| Stop | Mark | Next start, same build, today | With this change |
|---|---|---|---|
| `kirocrew stop` run with the stopped gateway's data home selected (`KIROCREW_HOME`; `--port` alone leaves the mark in the caller's), the desktop Quit of a gateway the desktop app started, Ctrl+C, `POST /api/shutdown` with `user_stop` | yes | resumes nothing | resumes nothing |
| a service manager's stop or restart, a host reboot that shuts the gateway down gracefully, a bare SIGTERM, the desktop app's Restart gateway (Settings → About) | no | resumes nothing | resumes the chats the stop cut |
| `kirocrew restart` (service restart, or stop and spawn) | no | resumes nothing | resumes the chats the stop cut |

- The two unmarked rows need the stop record, which only the graceful shutdown writes. The generated systemd unit and launchd plist both give the gateway 20 seconds between SIGTERM and SIGKILL (`TimeoutStopSec`, `ExitTimeOut`). `launchctl kickstart -k`, which `kirocrew restart` runs for a launchd service, keeps to that: measured on macOS 27, it sends SIGTERM and kills only once `ExitTimeOut` has passed. A stop that ends the process before the record is written (a SIGKILL, a power loss, a Windows reboot, the forced kill of a gateway that never began its shutdown) resumes nothing: its chats stay interrupted, as today and as after a crash.
- A start on another build resumes the stop's chats, as today. The planned in-app restarts (the dashboard's Restart, Slack `/kirocrew restart`, the overnight restart, the desktop relaunch), the in-place `kirocrew restart` of a gateway a supervisor runs, and a crash are unchanged.
- The resume is the one a boot after an update already runs, with its bounds: one decision per stop (`boot_seen`, written before acting), only within 30 minutes of the stop, one `start_resume_all` run with its concurrency bound and refusals, and no resumed turn counts as one a person sent.
- Sub-agent runs a stop cut follow the same rule as the chats (`take_record` in `src/kiro_crew/subagent_restart_resume.py`).
- Loop guard: a chat this rule resumed, which the next graceful stop cuts again while it is still in that resumed turn, is written as `held` in that stop's record. The boot after it, on the same build, leaves the chat interrupted and logs one WARNING with the `kirocrew resume` hint. So a turn whose own command stops the gateway, or restarts it through a stop, is resumed once, not in a loop.

Why A: the reason #40021 gave still holds for every stop an operator chooses. `kirocrew stop`, the desktop Quit of a gateway the desktop app started and Ctrl+C end runaway turns and keep them ended on a start of the same build. The rule changes only for a stop that left no mark. Why A1: 2026-11-18 already counts `kirocrew restart` among the restarts that keep grants, and the stop that ends turns is `kirocrew stop`.

## What an operator does to keep turns ended

No setting restores today's default. To end turns so that they stay ended, stop with `kirocrew stop` run with the gateway's data home selected (`KIROCREW_HOME`; `--port` alone writes the mark in the caller's data home, not the gateway's), the desktop Quit of a gateway the desktop app started (a Quit leaves any other gateway running: stop that one with `kirocrew stop`) or Ctrl+C, then start the same build. A start on another build within 30 minutes of that stop still resumes the cut turns once, as today, so an update installed between the stop and the start brings them back. After `kirocrew restart`, the desktop app's Restart gateway, a service manager's stop or restart, or a plain `kill`, a start on the same build within 30 minutes resumes the cut turns once; after the in-place `kirocrew restart` of a gateway a supervisor runs, a start on any build does, as today. A stop that killed the gateway before it wrote the stop record resumes nothing. `kirocrew resume` and the Resume buttons work as today.

## Docs that teach a stop as the way to end turns

These say that a stop keeps the turns or runs it cut ended, or that a start resumes a stop's chats or runs only after an update. #53977 changes each of them:

- `docs/system-specs/modules/learn-cron-dashboard.md`, "A stop records the chats it cuts, and a boot resumes them only after an update": its graceful shutdown is `kirocrew stop`, a service stop or restart, Ctrl-C or a desktop quit, and "a stop that ends runaway turns keeps them ended unless an update ran in between". The paragraphs after it say `kirocrew restart` resumes nothing, and that a turn whose own command runs `kirocrew stop` or `kirocrew restart` is cut once and then waits for the owner.
- `docs/system-specs/modules/subagent.md`, "A run a restart cut off continues on its own": a stop's record resumes sub-agent runs only on another build.
- `docs/system-specs/modules/cli.md`, the `kirocrew restart` and `kirocrew resume` rows, and the same two rows of the bundled `src/kiro_crew/builtin_skills/kirocrew-commands/SKILL.md`: a start resumes a stop's chats on its own only after an update.
- Docstrings and comments: in `src/kiro_crew/dashboard/restart_resume.py`, the module docstring and those of `take_stop_cut_by_update_ordered` and `resume_after_restart`; the module docstring of `src/kiro_crew/subagent_restart_resume.py` ("A stop and start on the same build therefore keeps runaway runs ended"); the docstring of `_restart` in `src/kiro_crew/cli_server_restart.py`; the comment in `_shutdown` in `src/kiro_crew/slack/gateway_runtime/exit_path.py`; and the comment in `_reconcile_orphans_impl` in `src/kiro_crew/subagent_manager/monitoring.py`.
- Two test files: the module docstring of `test/test_restart_resume_after_update.py`, and the module docstring and one test's docstring in `test/test_shutdown_last_stop_record.py`.
- `src/kiro_crew/docs/subagents.md`, the user guide: a stop records the sub-agent runs it cuts for the next start only when that start runs another build.

No guide under `docs/guides/` or `src/kiro_crew/docs/` tells an operator to end turns with a service stop or restart. The troubleshooting guide's Emergency Recovery starts with Ctrl+C or `kirocrew stop`, which keep turns ended on the same build under this change too.

## Backward compatibility

The stop record gains two optional fields (`user_stop`, `held`) and the sub-agent record one (`user_stop`). A record without them is decided by the boot's own reading of the mark, and main reads a record that carries them by its `names`, `build` and `boot_seen`. A `git revert` of #53977 restores today's rule.

## Security considerations

- YOLO and chat trust survive every exit the user did not choose ([2026-11-18](../decisions/2026-11-18-yolo-and-chat-trust-survive-every-exit-the-user-did-not-choose.md)). With this change, a host reboot that shuts the gateway down gracefully or a service restart resumes a cut turn with nobody watching, and so do `kirocrew restart` and the desktop app's Restart gateway; the turn keeps the YOLO or chat trust it had. An operator who restarts the service to stop a runaway YOLO turn gets that turn back once, with YOLO still on. `kirocrew stop`, the desktop Quit of a gateway the desktop app started and Ctrl+C end the grants, and end the turn on a start of the same build.
- What bounds it: one decision per stop (`boot_seen`, written before the boot acts; a record it cannot mark resumes nothing), only within 30 minutes of the stop, the loop guard, and one `start_resume_all` run, which resumes only chats still interrupted and idle, at most `RESUME_ALL_MAX_RUNNING` at a time, and refuses a chat with a pending approval, running sub-agents or a message queued since the gateway started, but not one whose queue was restored wholly from disk. No resumed turn counts as one a person sent, so an operation only a person's turn may run refuses inside it.

## Not decided here

- A general retry or retry budget for interrupted turns ([#20750](https://github.com/kirodotdev/KiroCrew/pull/20750)).
- Any change to `kirocrew resume`, to the Resume and Resume-all buttons, or to what a crash does.
