---
title: Sub-agent wakes — no paid turn for a result already seen, and a crash continues the runs it cut
summary: "Accepted 2026-12-29 by buluoray on [#61756](https://github.com/kirodotdev/KiroCrew/pull/61756), D1 included. Nothing built; it changes no code. Answers [#38872](https://github.com/kirodotdev/KiroCrew/issues/38872) and [#49972](https://github.com/kirodotdev/KiroCrew/issues/49972). Verified at `24cade00b9`: a busy parent turns each sub-agent completion into a turn of its own (`subagent_injection.py`), and after an unplanned exit a cut chat keeps its Resume button while a cut run under an idle parent becomes a notice that waits for the next turn (`_orphan_notify`), with no resume and no wake."
status: accepted
author: buluoray (drafted with an agent session)
created: 2026-12-29
last-audited: 2026-12-29
audited-at: 24cade00b9
doc-pr: 61756
implementation-prs: []
tracking-issues: [38872, 49972]
supersedes: []
superseded-by: []
---

# RFC: Sub-agent wakes

**Status:** accepted 2026-12-29 by buluoray on #61756. Nothing is built, and this
document changes no code. It answers
[#38872](https://github.com/kirodotdev/KiroCrew/issues/38872) and
[#49972](https://github.com/kirodotdev/KiroCrew/issues/49972), which both ask for a
design sign-off before a change to when a parent chat is woken. Code read at
`24cade00b9`, after #61528. It adds to
[rfc-resumable-subagent-sessions.md](rfc-resumable-subagent-sessions.md) and amends
nothing.

## 1. Summary

Two changes to how a sub-agent's result reaches its parent chat, built in two pull
requests:

1. **#38872.** A completion that finds its parent busy in a turn another completion
   opened, on kiro or KAS, is steered into that running turn at its next tool
   boundary. Anything not confirmed consumed, and every
   completion on other backends or during a person's turn, keeps today's path: it
   waits for the turn to end, then starts or queues a turn of its own.
2. **#49972.** After an unplanned exit (watchdog, crash, kill -9) the boot continues
   the sub-agent runs a planned restart would have continued, with the same cap, and
   wakes an idle parent that holds the cut runs' notices. Both are bounded per
   conversation, so a crash loop ends. A chat whose own turn the crash cut keeps its
   Resume button, which since #61528 also covers a chat cut while it waited for its
   sub-agents; the boot does not press it.

No setting, prompt or new text for the person. Nothing may lose a result: when the
gateway cannot tell, one extra turn is the price.

## 2. What main does today

**Busy parent.** `_route_subagent_to_tab` (`slack/gateway_runtime/subagent_injection.py`)
makes each completion wait on the running turn, then start a turn of its own or queue
one. Queued completions never merge (`subagent.md`, "each completion is still processed
in its own turn").
The only skip is a result the blocking `spawn_sub_agents` tool returned inline, or a
`spawn_status` read in the turn that spawned the run (the ruling on #38872 keeps that
rule). A parent that reads results from files leaves no mark, so the late notice
starts a turn that finds nothing new.

**Unplanned exit.** A planned restart records running work
(`dashboard/restart_resume.py` `record_running_slots`), and the boot continues the
cut chats through `chat_resume_all.start_resume_all` and the cut runs through
`subagent_restart_resume.resume_orphan`, at most `MAX_AUTOMATIC_RESUMES = 2`
(`subagent_restart_resume.py`) times per conversation per 24 hours. A crash records
nothing, so nothing goes on by itself.

What a person sees after a crash today:
- **A chat whose own turn was cut**: the interruption row and, in the dashboard, a
  Resume button; since #61528 that includes a chat cut while it waited for its
  sub-agents. Pressing it continues the chat. After a crash, a Bot or Slack thread has
  no button: it goes on at the person's next message, and this RFC does not change that.
- **A cut run whose parent chat was idle** (its turn had ended, the run went on in the
  background): a failed sub-agent card. The boot sweep turns the run into a notice
  (`subagent_manager/monitoring.py` `_notify_orphan_impl`): a row, and an entry in
  `slot._pending_subagent_failures`, which only the next turn's prompt reads. The chat
  shows no Resume, since its own turn finished, and has no next turn until the person
  types.

So two things are missing: the cut run is not continued, and the idle parent is not
told until the person writes.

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

### 4.1 Steer into a running completion turn

A completion is steered when all of these hold:
- the backend is in `ACP_BACKENDS_STEER` (kiro, KAS), which report a steer consumed
  mid-turn and carry its origin;
- the running turn's prompt was a sub-agent completion, recorded on the slot at turn
  start (`_turn_takes_completion_steer`). A person's, an app's, a cron's or a
  synthesis turn takes no steer;
- nothing else was steered into that turn, and no steer is pending;
- no run it carries may have been spawned by the running turn, since a blocking
  `spawn_sub_agents` call returns that run inline; `_inline_verdict` still says deliver;
- the tab is the parent's own, local, with no Stop hold, and the turn's prompt is in
  flight (`turn_prompt_in_flight`);
- the incoming report would run as the running turn does: both in memory or both out
  of it (`child_report_mark`), no job's report agent on either (`report_agent_of`,
  `report_runs`), so the chat's own approval mode applies to both;
- no older completion is still queued, so results reach the model in order.

When unsure, the completion keeps today's path. One deadline, the existing
`INJECTION_TIMEOUT`, covers the steer's write and the wait for its echo. A turn that
already ended quietly (`nothing_to_do`) does not count an echo as delivery, and only
reply text after the batch's final result counts as that turn's consolidated reply.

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

1. **Only on proof of an unclean exit.** Main already marks an orderly exit: the last
   step of each orderly shutdown, and an in-place restart's exec, creates
   `<dump>.clean` beside the crash-dump file the gateway opened at start
   (`dashboard/crash_dump_store.py` `record_clean_exit`), and
   `crash_dump_store.unexplained_exits` lists the header-only dumps of dead gateways
   that have none (a kill or a crash). A watchdog exit leaves a dump that holds stacks,
   which that list skips, so the crash path takes the newest dump of a dead owner with
   no `.clean` marker, header-only or holding stacks. The running gateway's own dump is
   never one, since its owner is alive. Its heartbeat is that dump's `alarm-due=`
   header value: the armed exit alarm's deadline, the last beat plus `exit_after`.
   Every beat moves it, and the watchdog's 5-second poll writes it when it changed
   (`loop_watchdog.py` `_record_alarm_due`, written by
   `crash_dump_store.record_alarm_due`, read by `crash_dump_store._alarm_due`). While
   no exit alarm is armed the header holds no value, `_alarm_due` reads None, and None
   is no proof: no crash path. The path runs only when the value is at most 30 minutes
   old, the planned record's own age limit (`restart_resume._INTENT_MAX_AGE_SECS`). A
   quit on purpose, or a crash followed by long downtime, resumes and wakes nothing.
   Two more markers sit beside the dump. Every planned exit (a signal, Ctrl+C once or
   twice, a quit, a restart, an update) creates `<dump>.stopping` before it writes any
   record, so a planned exit killed on its way is no crash, and a marker that cannot be
   read counts as there. A start creates `<dump>.restored` once its own restore ended:
   the chats' records taken, the boot sweep done and the stop's wake record dropped.
   Without it the crashed start may hold the last stop's records half acted on, so the
   next start follows the records left and acts on no crash. Only the newest dump of
   another start decides, and one whose owner is not confirmed dead is no crash. One crash
   proves once: the start that takes it creates `<dump>.used` first, and a start that
   finds it there acts on nothing; rotation keeps a fresh claimed dump, and a dump a
   later start came up healthy after proves nothing. Whether a planned record still waits plays no part.
2. **Cut runs.** Each run records the start that ran it (its dump's name). The boot
   builds, from the orphans the crashed start ran, the set the planned path would have
   recorded, with the planned path's exclusions: execution started, result not
   whole, persistent memory, conversation on disk; not a run that parents another
   orphan. The planned path also skips a run whose parent chat it resumes; the boot
   resumes no chat, so a run under a cut chat continues too. That chat's Resume refuses
   while the run is live (`continue_slot_turn` refuses a chat with running sub-agents),
   and the run's completion then reaches an idle parent. `resume_orphan` registers a
   run only after the parent tabs are back, so a press in between would see nothing
   running and repeat the spawn. The boot therefore records the crash set before the
   tabs load, and until `resume_orphan` has registered or refused each run of a chat,
   that chat's Resume answers with the same running-sub-agents refusal. Any end of the
   sweep, an error in `resume_orphan` or a sweep that dies midway included, clears the
   hold for that chat in the sweep's `finally`, and a sweep that never starts sets no
   hold, so Resume is never refused for good. Each goes
   through the unchanged `resume_orphan`, with its refusals and its cap.
3. **Idle parents.** Once the boot's notices are in place, each idle parent tab holding
   them is woken (4.3) through `start_resume_all`'s admission and concurrency bound.
   The wake entry swaps both of its per-chat steps: it picks idle parents that hold
   notices, not interrupted chats, and dispatches `wake_for_notices`, not
   `continue_slot_turn` (which refuses a turn that ended cleanly).
4. **Cut parents.** A chat whose own turn the crash cut is not resumed by the boot. It
   keeps its Resume button, and the person presses it; its cut runs continue under
   item 2.

| Bound | Guards |
|---|---|
| 2 resumes per run conversation per 24 h (existing, shared with planned restarts) | a run whose work brings the gateway down, resumed for ever |
| 2 crash wakes per chat per 24 h (new, same counts file, key `wake:<chat>`) | a parent turn that brings the gateway down, woken for ever |
| counts written before dispatch; an unreadable file reads as spent | a crash between count and start, or a damaged file, opening a cap |
| 2 wake attempts per notice | a turn that fails before reading its prompt, woken for ever |
| clean-exit mark and 30-minute heartbeat age | a deliberate quit, or old work, resuming silently |
| stop mark, restore mark and the run's own start | a stop killed on its way, or a start killed in its restore, acting on one run or chat twice |

There is no cap across all runs: each run and each chat is bounded on its own.

**A run that kills the gateway.** A run whose own work ends the gateway (a `kill -9`
of the gateway, memory exhaustion) looks like any other crash: nothing tells the two
apart. It is resumed again under the per-conversation cap, so it can bring the gateway
down three times in 24 hours before only its notice is left.

**Approvals.** A resumed run takes the cut run's own settings (`_settings_from`),
re-applies `owner_grants_withheld`, and finds every approval card closed, so a call
asks again. `approval_mode` is not persisted, so a resumed run can only have fewer
grants. A wake turn is an ordinary system turn in the chat's own mode.

**Stop.** A run the person stopped has its tombstone and is not an orphan. A chat
whose newest turn ends with the Stop card is never woken or resumed.

## 6. Decisions

| # | Question | Pick |
|---|---|---|
| D1 | Resume a chat whose own turn a crash cut | no: it keeps its Resume button; the boot only continues runs and wakes idle parents |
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
2. #49972: unclean-exit check, crash resume set, boot wake. Touches the exit path,
   `subagent_restart_resume.py`, the boot sweep, `restart_resume.py` (one new entry
   into `start_resume_all` for wakes only: its own pick and its own dispatch, with the
   admission check and the concurrency bound kept), the Resume refusal while the crash
   set is pending (`chat_api/continue_turn.py`), `subagent.md` and `session.md`. It follows pull request 1
   and calls the functions #61528 (merged) changed without changing them.
