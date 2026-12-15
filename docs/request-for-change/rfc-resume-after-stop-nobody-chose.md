---
title: Chats cut by a stop nobody chose resume on the next start, also on the same build
status: in-progress
author: adele-with-a-b
created: 2026-12-15
last-audited: 2026-12-15
audited-at: 35e71a790b
doc-pr: null
implementation-prs: [53383]
tracking-issues: [53098]
supersedes: []
superseded-by: []
---

# RFC: Chats cut by a stop nobody chose resume on the next start

- Status: `in-progress`. A maintainer's approval of this document's pull request is the design sign-off for [#53098](https://github.com/kirodotdev/KiroCrew/issues/53098) (`tier:T3`). The change is built in [#53383](https://github.com/kirodotdev/KiroCrew/pull/53383), which is open; nothing of it is on main. Code read at main `35e71a790b` and at `5293911f371d`, the head of #53383. This document lands on its own because the change moves a default, and the First Principles lane reads that decision off the base branch.
- Tracking issue: [#53098](https://github.com/kirodotdev/KiroCrew/issues/53098)
- Implementation: [#53383](https://github.com/kirodotdev/KiroCrew/pull/53383)
- Amends: the rule of [#40021](https://github.com/kirodotdev/KiroCrew/pull/40021), whose row for any stop (`kirocrew stop`, `systemctl stop`/`restart`, Ctrl-C, desktop quit) reads "recorded, never resumed on their own".

## Problem

When something other than the user stops the gateway and the next start runs the same build, the chats that stop cut stay cut. That is a host reboot, a reinstall of the same version, a service restart a script or an operator runs (`systemctl --user restart`, `launchctl kickstart -k`), a bare SIGTERM, or `kirocrew restart`. The boot logs one WARNING, and each chat waits for someone to run `kirocrew resume` or press Resume. On a host nobody is watching, unattended work (a long build, a review loop) stops until the owner reads a log.

#40021 chose that rule for every stop: "a stop is how an operator ends runaway turns, so a stop must not bring them back on its own". The project already tells a stop the user chose from one they did not: only the first writes the user-stop mark, and only it ends YOLO and chat trust ([2026-11-18](../decisions/2026-11-18-yolo-and-chat-trust-survive-every-exit-the-user-did-not-choose.md)). A desktop relaunch that comes back on the version it left resumes its chats ([2026-12-08](../decisions/2026-12-08-updates-install-overnight-and-never-pop-up.md)). A `systemctl restart` on the same build keeps the grants and leaves the chats cut.

## Current behavior

Verified at main `35e71a790b`:

1. The graceful shutdown records the chats it cuts, with its build, in `resume-after-stop.json` (`record_running_slots` with `stop=True`, in `src/kiro_crew/dashboard/restart_resume.py`).
2. The first boot after it resumes them only on another build: `record_resumes` returns `stop_build is None or stop_build != build`. On the same build the boot logs "N chat(s) were cut by the last stop (...). To resume them, run: kirocrew resume" (`log_last_stop`).
3. `kirocrew stop`, the desktop Quit, Ctrl+C and `POST /api/shutdown` with `user_stop` write the user-stop mark (`mark_user_stop` in `src/kiro_crew/kept_grants.py`). No other exit writes it. The boot reads it once per process (`boot_verdict`).
4. `kirocrew restart` writes no mark. Its docstring says it "resumes nothing itself: a stop may have been the way to end those turns, so resuming them is the operator's call" (`_restart` in `src/kiro_crew/cli_server_restart.py`).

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
| `kirocrew stop`, desktop Quit, Ctrl+C, `POST /api/shutdown` with `user_stop` | yes | resumes nothing | resumes nothing |
| a service manager's stop or restart, a host reboot, a bare SIGTERM | no | resumes nothing | resumes the chats the stop cut |
| `kirocrew restart` (service restart, or stop and spawn) | no | resumes nothing | resumes the chats the stop cut |

- A start on another build resumes the stop's chats, as today. The planned in-app restarts (dashboard or desktop Restart, Slack `/kirocrew restart`, the overnight restart, the desktop relaunch) and a crash are unchanged.
- The resume is the one a boot after an update already runs, with its bounds: one decision per stop (`boot_seen`, written before acting), only within 30 minutes of the stop, one `start_resume_all` run with its concurrency bound and refusals, and no resumed turn counts as one a person sent.
- Sub-agent runs a stop cut follow the same rule as the chats (`take_record` in `src/kiro_crew/subagent_restart_resume.py`).
- Loop guard: a chat this rule resumed, which the next graceful stop cuts again while it is still in that resumed turn, is written as `held` in that stop's record. The boot after it, on the same build, leaves the chat interrupted and logs one WARNING with the `kirocrew resume` hint. So a turn whose own command restarts the gateway is resumed once, not in a loop.

Why A: the reason #40021 gave still holds for every stop an operator chooses. `kirocrew stop`, the desktop Quit and Ctrl+C end runaway turns and keep them ended. The rule changes only for a stop that left no mark. Why A1: 2026-11-18 already counts `kirocrew restart` among the restarts that keep grants, and the stop that ends turns is `kirocrew stop`.

## What an operator does to keep turns ended

No setting restores today's default. To end turns so that they stay ended, stop with `kirocrew stop`, the desktop Quit or Ctrl+C, then start. After `kirocrew restart`, a service manager's stop or restart, or a plain `kill`, a start on the same build within 30 minutes resumes the cut turns once. `kirocrew resume` and the Resume buttons work as today.

## Backward compatibility

The stop record gains two optional fields (`user_stop`, `held`) and the sub-agent record one (`user_stop`). A record without them is decided by the boot's own reading of the mark, and main reads a record that carries them by its `names`, `build` and `boot_seen`. A `git revert` of #53383 restores today's rule.

## Not decided here

- A general retry or retry budget for interrupted turns ([#20750](https://github.com/kirodotdev/KiroCrew/pull/20750)).
- Any change to `kirocrew resume`, to the Resume and Resume-all buttons, or to what a crash does.
