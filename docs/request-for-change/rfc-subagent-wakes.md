---
title: Sub-agent wakes — no paid turn for a result already seen, and a crash continues the runs it cut
status: draft
author: buluoray (drafted with an agent session)
created: 2026-12-29
last-audited: 2026-12-29
audited-at: a01b749cd5
doc-pr: 61756
implementation-prs: []
tracking-issues: [38872, 49972]
supersedes: []
superseded-by: []
---

# RFC: Sub-agent wakes

Status: draft; acceptance requested from a maintainer. Nothing is built, and this
document changes no code. It answers
[#38872](https://github.com/kirodotdev/KiroCrew/issues/38872) and
[#49972](https://github.com/kirodotdev/KiroCrew/issues/49972), which both ask for a
design sign-off before a change to when a parent chat is woken. Code read at
`a01b749cd5`. It adds to
[rfc-resumable-subagent-sessions.md](rfc-resumable-subagent-sessions.md) and amends
nothing.

## 1. Summary

Two changes to how a sub-agent's result reaches its parent chat, built in two pull
requests:

1. **#38872.** A completion that finds its parent busy in a system turn (another
   completion, a synthesis, a health notice) on kiro or KAS is steered into that
   running turn at its next tool boundary. Anything not confirmed consumed, and every
   completion on other backends or during a person's turn, keeps today's path: it
   waits for the turn to end, then starts or queues a turn of its own.
2. **#49972.** After an unplanned exit (watchdog, crash, kill -9) the boot continues
   the sub-agent runs a planned restart would have continued, with the same cap, and
   wakes an idle parent that holds the cut runs' notices. Both are bounded per
   conversation, so a crash loop ends.

No setting, prompt or new text for the person. Nothing may lose a result: when the
gateway cannot tell, one extra turn is the price.

## 2. What main does today

**Busy parent.** `_route_subagent_to_tab` (`slack/gateway_runtime/subagent_injection.py`)
makes each completion wait on the running turn, then start a turn of its own or queue
one. Queued completions never merge ("Each queued completion drains as its own turn").
The only skip is a result the blocking `spawn_sub_agents` tool returned inline, or a
`spawn_status` read in the turn that spawned the run (the ruling on #38872 keeps that
rule). A parent that reads results from files leaves no mark, so the late notice
starts a turn that finds nothing new.

**Unplanned exit.** A planned restart records running work
(`dashboard/restart_resume.py` `record_running_slots`) and the boot continues cut runs
through `subagent_restart_resume.resume_orphan`, at most
`MAX_AUTOMATIC_RESUMES = 2` times per conversation per 24 hours. A crash records
nothing. The boot sweep (`subagent_manager/monitoring.py`) turns every cut run into a
notice: `_orphan_notify` shows a row and appends to `slot._pending_subagent_failures`,
which only the next turn's prompt reads. An idle chat has no next turn until the person
types.

## 3. Measurements

Scripted repros against the real `on_done` and `on_orphan_notify` callbacks, through
the existing `test/test_gateway_subagent_wiring.py` harness. No model, no sign-in. The
parent is a script that reads every finished run from its files at the start and end
of each turn. 40 waves of 3-4 runs (139 runs), run lengths 60-400 s, seeded, virtual
time. A turn is empty when it found nothing new.

**#49972:** an idle parent tab given 1 or 8 orphan notices starts 0 turns.

**#38872:**

| Turn length | Path | Turns | Empty | Delay mean / max |
|---|---|---|---|---|
| 20 s | main | 139 | 15 | 1.4 / 27.6 s |
| 20 s | lane only | 138 | 14 | 1.2 / 19.6 s |
| 20 s | steer (5 s tool steps), else today's path | 128 | 3 | 0.3 / 4.6 s |
| 20 s | steer (5 s tool steps), else lane | 128 | 3 | 0.3 / 4.6 s |
| 60 s | main | 139 | 54 | 16.0 / 148.9 s |
| 60 s | lane only | 132 | 39 | 9.6 / 59.2 s |
| 60 s | steer (5 s tool steps), else today's path | 106 | 4 | 0.7 / 5.0 s |
| 60 s | steer (5 s tool steps), else lane | 106 | 4 | 0.7 / 5.0 s |
| 60 s | steer (15 s tool steps), else today's path | 110 | 11 | 2.5 / 70.0 s |
| 60 s | steer (15 s tool steps), else lane | 110 | 10 | 2.1 / 14.7 s |
| 60 s | steer (30 s tool steps), else today's path | 117 | 24 | 5.5 / 84.5 s |
| 60 s | steer (30 s tool steps), else lane | 115 | 20 | 4.4 / 30.0 s |

No row loses a result. "Lane" is a ride-along list that the next system turn carries
(a design this RFC considered and does not take, see 4.2). The steer rows model the
busy branch in the test driver; they assume every turn is a system turn and every
backend steers, so real savings are lower when a parent sits in long tool calls.

## 4. Design for #38872

### 4.1 Steer into a running system turn

A completion is steered when all of these hold:
- the backend is in `ACP_BACKENDS_STEER` (kiro, KAS), which report a steer consumed
  mid-turn and carry its origin;
- the running turn's prompt was a sub-agent completion, recorded on the slot at turn
  start (`_turn_takes_completion_steer`). A person's, an app's, a cron's or a
  synthesis turn takes no steer;
- nothing else was steered into that turn, and no steer is pending;
- no run it carries may have been spawned by the running turn, since a blocking
  `spawn_sub_agents` call returns that run inline; `_inline_verdict` still says deliver;
- the tab is the parent's own, local, with no Stop hold.

The text is the completion announce, which already opens with the
`[Subagent completion event]` envelope, sent as Crew's own steer
(`STEER_ORIGIN_AUTOMATION`). KAS frames such a steer as from the host application, not
the person, as it does for deny notices and work-ledger wakes today. It does not go
through `steer_into_running_turn` or `_pending_steers`: it keeps its own turn-scoped
list, settled only by that live turn's steer-consumed echo, by equality. When it
settles, the completion card row is drawn and the delivery is no longer in flight, so
the running turn is the batch's one completion turn for the synthesis gate.

### 4.2 Fallback: today's path

A completion that is not steered, or whose steer the turn did not confirm consumed (the
turn ended first, a soft or hard Stop, a failed write), takes today's path unchanged:
it waits for the running turn to end, then starts or queues a turn of its own. So the
change can only remove turns, never lose a result, and the worst case is one extra
turn when a consumed steer is not confirmed.

A ride-along completion lane, carried by the next system turn and woken at a turn's
end, was weighed as the fallback. In the repro it saves at most 4 more turns at
60 s turns (24 empty against 20 at 30 s steps, and the same at 5 s steps), and it
needs a second lane, prompt-assembly and synthesis-gate changes and its own wake. It
is not taken.

### 4.3 The wake

`wake_for_notices` belongs to #49972 (section 5). It starts one system turn on an
idle tab that holds boot notices for cut runs, when the tab passes the checks
`_health_notify` uses (a `dashboard:` parent, not remote, its own session, idle,
nothing queued, not paused, no Stop hold), and its newest turn did not end with the
person's Stop card. Each notice is woken at most twice (`_MAX_INJECT_ATTEMPTS`); a wake
counts only when the woken turn did not consume its prompt. Past that the notice stays
shown and waits for the next turn.

## 5. Design for #49972

1. **Only on proof of an unclean exit.** Every graceful exit writes a clean-exit mark;
   the boot deletes it. The crash path runs only when the mark is absent and the last
   heartbeat is at most 30 minutes old (the planned record's own age limit). A quit on
   purpose, or a crash followed by long downtime, resumes and wakes nothing.
2. **Cut runs.** The boot builds the set the planned path would have recorded, from
   the orphans, with the planned path's exclusions: execution started, result not
   whole, persistent memory, conversation on disk; not a run whose parent chat was cut
   (that chat's own resume repeats the spawn); not a run that parents another orphan.
   Each goes through the unchanged `resume_orphan`, with its refusals and its cap.
3. **Idle parents.** Once the boot's notices are in place, each idle parent tab holding
   them is woken (4.3) through `start_resume_all`'s admission and concurrency bound.
4. **Cut parents.** A chat whose own turn was cut is resumed through the same
   `start_resume_all` run a planned restart uses, so the Resume button and the boot
   cannot both start it.

| Bound | Guards |
|---|---|
| 2 resumes per run conversation per 24 h (existing, shared with planned restarts) | a run whose work brings the gateway down, resumed for ever |
| 2 crash wakes or resumes per chat per 24 h (new, same counts file, key `wake:<chat>`) | a parent turn that brings the gateway down, woken for ever |
| counts written before dispatch; an unreadable file reads as spent | a crash between count and start, or a damaged file, opening a cap |
| 2 wake attempts per notice | a turn that fails before reading its prompt, woken for ever |
| clean-exit mark and 30-minute heartbeat age | a deliberate quit, or old work, resuming silently |

There is no cap across all runs: each run and each chat is bounded on its own.

**Approvals.** A resumed run takes the cut run's own settings (`_settings_from`),
re-applies `owner_grants_withheld`, and finds every approval card closed, so a call
asks again. `approval_mode` is not persisted, so a resumed run can only have fewer
grants. A wake turn is an ordinary system turn in the chat's own mode.

**Stop.** A run the person stopped has its tombstone and is not an orphan. A chat
whose newest turn ends with the Stop card is never woken or resumed.

## 6. Decisions

| # | Question | Pick |
|---|---|---|
| D1 | Resume a chat whose own turn a crash cut | yes, through `start_resume_all`, under the `wake:<chat>` cap |
| D2 | Crash wake cap | 2 per chat per 24 h |
| D3 | Fold held wave digest chunks into a starting turn | later, not in this change |

## 7. Edge cases

| Case | Result |
|---|---|
| Two crashes in a row | each spends a count; past the cap, notices and Resume only |
| Crash during the wake | the notices are re-announced at the next start; the wake is counted |
| Notice after the wake turn's prompt | steered, or today's path |
| Parent closed | bell or owner message, as today; no resume, no wake |
| Cron or channel parent | today's path; no wake |
| Wave half done | finished members keep their results; cut members resume as single runs |
| Usage-limit wait | a resumed run waits again and spends nothing until the limit lifts |
| Shared Crew | resumes and wakes are refused under admission, as resumes are today |
| Process death with a steer pending | as today for a completion that waits on a busy turn |

## 8. Pull requests

1. #38872: the steer. Touches the completion route's busy branch, the turn's
   steer-consumed handler, the slot (turn actor), one new module, and
   `docs/system-specs/modules/subagent.md`.
2. #49972: clean-exit mark, crash resume set, boot wake. Touches the exit path,
   `subagent_restart_resume.py`, the boot sweep, `restart_resume.py` (one new entry
   into `start_resume_all`), `subagent.md` and `session.md`. It follows pull request 1
   and the open #61528, which offers Resume after a crash, and calls the functions
   #61528 changes without changing them.
