---
title: "Wrap up a conductor mode chat in place: workers report and stop, the chat returns to the default agent"
summary: "Nothing built; it changes no code. Proposes a **Wrap up crew** action: each open worker gets a bounded final turn to `work_report` and is closed, the conductor writes one summary, and the switch to the default agent commits only with no live crew member; the ledger and Dashboard page are kept, so turning conductor mode on again restores them. Refs [#39557](https://github.com/kirodotdev/KiroCrew/issues/39557)."
status: draft
author: unstablebrainiac
created: 2026-11-21
last-audited: 2027-01-01
audited-at: 19cb1d73af
doc-pr: 40478
implementation-prs: []
tracking-issues: [39557]
supersedes: []
superseded-by: []
---

# RFC: Wrap Up a Conductor Mode Chat in Place

> **Status:** `draft`. Nothing in this document is built, and it changes no
> code. It needs a maintainer's and the owner's sign-off, because it reopens a
> recorded decision: a conductor mode chat is locked on its conductor after its
> first message. The baseline was verified at `88928409be` and re-checked at
> `19cb1d73af`.

## Summary

Add one action to a conductor mode chat: **Wrap up crew**. After the person
confirms, every open worker gets one bounded final turn to report what it has
and stop. The gateway closes the workers, the conductor writes one summary of
their reports into the chat, and the chat switches to the default agent. The
Board tab goes away, and a Dashboard tab the chat had before conductor mode
shows again, as on any chat that leaves conductor mode. The work ledger and the
Dashboard page stay on disk. Turning conductor mode on again in the same chat
brings the Board back with the same items.

The switch to the default agent commits only when the chat has **zero open
crew members**, checked under the slot lock. That is what keeps every worker
chat out of the sidebar, which is the reason in-place turn-off was set aside
on 2026-11-19.

```
person: Wrap up crew
  └─ confirm card: open items, running workers, pending approvals, worker crons
       └─ each open worker: steer "report what you have, then stop" (bounded)
            └─ worker: work_report ──▶ root's work ledger
       └─ gateway closes the line (existing conductor close path)
       └─ conductor: one summary turn from the ledger (fallback: gateway text)
       └─ switch to the default agent, admitted only with zero open members
            └─ Board tab dropped; ledger and page kept
```

## Motivation

### Current state

A **conductor mode root** is a root session running a conductor template
(`crew_mode.runs_crew_mode`, `crew_mode._row_is_root`). Once its transcript has
a user message, the gateway refuses every switch off the conductor with
`409 crew_mode_locked` (`dashboard/chat_api/agent_switch.py`,
`_crew_mode_lock_refusal`). The composer offers the turn-off only before the
first message (`website/src/pages/chat/page/crewModeSwitch.ts`,
`crewModeCancellable`). The rule is recorded in
`docs/decisions/2026-10-27-crew-mode-is-a-composer-switch-to-the-conductor-template.md`
("locked after it") and
`docs/decisions/2026-11-02-an-ultra-mode-row-shows-only-what-needs-attention.md`
("It is one way").

Two changes followed in November:

- Issue [#39557](https://github.com/kirodotdev/KiroCrew/issues/39557),
  requested by maintainer iamwhatever, asks for in-place turn-off once the
  crew is idle, with the ledger kept.
- [#39568](https://github.com/kirodotdev/KiroCrew/pull/39568) built that and
  was closed on 2026-11-19: "the owner chose fork-to-a-normal-chat over
  in-place turn-off; the lock stays."
  [#39670](https://github.com/kirodotdev/KiroCrew/pull/39670) shipped the
  fork instead (`7c1f959c88`): a person's Fork of a conductor mode root lands
  on the default template (`dashboard/chat_fork_conductor.py`,
  `conductor_root_fork_template`). Its description gives the reason against
  in place: turning a chat off would pop every open worker chat into the
  sidebar, because the sidebar reads "conductor root" from the chat's agent.

### Why the sidebar objection holds for a plain turn-off

The objection is correct for a switch that runs while workers are open. The
chain on main:

1. `crew_mode.stamp_rows` finds roots with `_row_is_root`, which calls
   `runs_crew_mode` on the row's **agent**. A root moved to the default agent
   is no root. The same pass drops it from the remembered roots
   (`_known_roots.difference_update`), so it does not even count as a closed
   root.
2. A live worker's walk up its creators then never meets a root, so the row
   gets no `crew_root`.
3. The person's list hides a row only when its `crew_root` names a listed
   root: `crewModeView` and `underListedRoot` in `website/src/lib/crewMode.ts`
   on the client, `crew_mode.list_view` on the server. With no `crew_root`,
   every open worker becomes an ordinary sidebar row.

Every step reads **live** rows. A worker that is closed is not in the slot
frame at all, so it cannot pop into the sidebar. That is the property this
design builds on.

### Why Fork is not enough for this ask

Fork is the right tool for branching a conversation while the crew keeps
going. The person in #39557 wants something else: the goal is done, or they
are done with it, and the crew should stop. After a Fork:

- The original chat keeps its workers running. Their reports land on a Board
  in a chat the person has stopped reading, and the work-ledger patrol keeps
  waking that conductor.
- The conversation is split. The fork is a snapshot at fork time, so the
  workers' later reports never reach it.
- The Board and Dashboard stay on the old chat, not on the one the person
  continues in.

Wrap-up does what Fork cannot: it ends the crew's work, brings the results
into the same chat, and leaves one conversation.

## Goals

1. A person can end a conductor mode chat's crew from that chat, at any time,
   and keep talking in the same chat with the default agent.
2. Each open worker gets a chance to report its work so far before it stops.
3. The reports reach the chat as one summary turn the default agent can read.
4. No worker chat ever appears in the sidebar because of the wrap-up.
5. The work ledger and the Dashboard page are kept; turning conductor mode on
   again in the chat shows them as they were.
6. The idle case of #39557 (nothing open, nothing running) is the same action
   with nothing to wait for.

## Non-goals

- Changing Fork, or any fork of a chat that is not a conductor mode root.
- Turning a chat off without wrapping up. A switch off the conductor that does
  not come through wrap-up stays `409 crew_mode_locked`.
- Bot threads (slot `mode` `member`). They are not conductor mode roots
  (`crew_mode._row_is_mate_root`) and keep their own lifecycle.
- Incognito and Temporary chats. They cannot be conductor mode
  (`memoryModeAllowsCrewMode` in `website/src/lib/crewMode.ts`), so nothing
  changes for them.
- A Slack code channel's conductor session. It carries no `crew_mode_agent`
  stamp (`slack/code_channels/binding.py`, `resolve_session_spec`) and its
  workers are filed in the channel's folder; it is not offered the action.
- Moving, accepting or deleting ledger items. Wrap-up records reports; it does
  not decide work.
- Remote crew members (`peer_id` rows), which `liveCrewWorkers` already leaves
  out of the crew list (`website/src/lib/crewWorkers.ts`).

## Design

### 1. Entry and confirmation

The composer bolt on a conductor mode root with messages gains a menu with one
item, **Wrap up crew**. Before the first message the bolt keeps today's
turn-off, unchanged.

The item opens a confirm card filled by a read-only preview route,
`GET /api/chat/slots/{slot}/crew-wrap-up`. It answers:

| Field | Source on main |
|---|---|
| `open_items` | the root's work ledger, as the Board reads it (`dashboard/handlers/work_ledger_read.py`) |
| `workers` | live members of the root's line (`chat_api/conductor_close.py`, `_conductor_line`) with their running state |
| `pending_approvals` | members with `pending_approval` |
| `worker_crons` | cron jobs whose creating session is a member (`cron_service/model.py`, `CronJob.session_key`) |

The card says what will happen in plain words: each listed worker gets a few
minutes to report and then closes; pending approvals are rejected once; worker
crons are paused; the chat then continues on the default agent; turning
conductor mode on again later brings the Board back. **Cancel** changes
nothing.

The route uses the gate the Crew panel's routes use
(`dashboard/handlers/crew_workers.py`, `_gate`): it admits the owner and an
admitted Shared Crew teammate (`require_owner_dashboard_request` without
`host_only`) and refuses an app token.

Both this route and the run below first read the line with
`_whole_conductor_line` (`chat_api/conductor_close.py`), as the person's close
of a conductor does. After a restart the root can be restored before its
workers, and `_conductor_line` reads only the slots restored so far, so it
would answer an empty member set, not `None`. `_whole_conductor_line` waits
until every saved chat is back; when that takes too long it raises
`owed_tabs.ChatStillLoading` and the route answers the still-loading response
before anything changes.

### 2. The run

`POST /api/chat/slots/{slot}/crew-wrap-up` starts the run. A crew stopped
with Pause all is refused first: while `crew_pause.record(root)` is not `None`
the route answers `409 crew_paused`, the code the pause's own refusals use,
and the card asks the person to press Resume all. A paused crew starts no turn
(`crew_pause.holds_turn`), so no worker could report and the summary turn
could not run.

The run holds one in-memory wrap-up mark on the root for its duration. While
the mark is held:

- `session_create`, `session_fork`, `session_revive`, `session_adopt` and
  `work_ledger_record action=bind` from the root or any session in its tree
  are refused with `crew_wrapping_up`, so the line cannot grow during the run.
  The first three are the verbs that open a session (the ones the worker cap
  check in `mate_worker_conducts.py` asks), `session_adopt` moves a session's
  lineage edge into the tree, and a bind files one under the root. The close
  path already closes a session opened while the line is closing
  (`_close_managed`), so this refusal is a second wall, not the only one. A
  `spawn_run` child needs no refusal: it runs under its own `subagent:<id>`
  key with no slot row, and `_conductor_line` counts only live slots.
- `cron_add` from inside the root's tree is refused the same way. Step 1 takes
  the set of worker crons before the final turn, so a cron a worker added in
  that turn would be neither paused nor named.
- A second `POST` answers `409 crew_wrap_up_running`.

The mark is released only after step 8 has committed or been refused. The
commit's member check and the switch share one critical section (section 3),
so nothing joins the line between them. The mark covers the rest of the run,
and above all the time from step 5's close to step 8's commit, the summary
turn included. Only the conductor runs then, and a session it opens, revives
or adopts has a slot of its own, so the root's slot lock alone cannot stop it
from joining the line, where it would refuse the switch as a member the card
never listed.

Steps, in order:

1. **Pause worker crons.** Before it pauses anything, the run writes the job
   ids it is about to pause into the root's own slot metadata
   (`crew_wrap_up_paused_crons`), which is persisted with the slot like the
   `crew_mode_agent` stamp. Then each cron in `worker_crons` is paused, not
   removed, so the person can resume one from the Schedules page. The summary
   lists them, and so does the preview of any later wrap-up, read from that
   field, so a restart in the middle of a run cannot leave paused crons that
   nothing names. A preview lists only the ids in the field that are still
   paused, so a cron the person resumed drops off. The field is cleared when a
   run's switch commits, after the summary has named them, and when conductor
   mode is turned on again.
2. **Reject pending approvals once.** Each pending tool approval of a member
   is answered `reject_once`, the Reject once decision the conductor's
   approval card already sends (`website/src/api/client/approvals.ts`,
   `decideApprovalPath`). It decides that call only, and the card named it.
3. **Final turn.** Each open member gets one steer through the path a
   conductor's follow-ups use (`session_send` with `steer: true`, see the
   crew-mode spec, "Conductor-to-worker follow-ups"). The text is fixed:
   report your current state with `work_report` (`done` if the bar is met,
   otherwise `progress` with what is finished, what is not, and where it is),
   then stop and start nothing new. A busy worker receives it in its running
   turn; an idle one starts a turn.
4. **Wait, bounded.** The run waits until each bound member has written a
   `work_report` after the steer, or its turn has ended, or the bound expires.
   The bound is one fixed value for the whole run (proposed: 5 minutes). On
   expiry the gateway cancels that member's turn through the existing turn
   cancel.
5. **Close the line.** The gateway closes every live member down the line,
   each archived to History, with the layer walk the person's close of a
   conductor uses (`_close_managed`: `session_managers.holder`, then
   `close_slot(..., hand_back=False)`). That walk follows the manager record,
   and the person's close runs after the root itself closed; here the root
   stays open. So the wrap-up run takes its set from `_conductor_line` (every
   live row stamped with this root as `crew_root`) and closes any member the
   manager walk did not reach directly, such as one handed up to another
   manager inside the tree. Closing a session already retires its one loop or
   monitor (`autonudge_service/mutations.py`, `remove_by_slot`: a loop stops
   with `stop_reason` `session_closed`, and a structured monitor is retired).
   The run also closes the root's untaken ready worker with
   `ready_worker.close_for` (`dashboard/ready_worker.py`), the call the
   person's close of a conductor makes in `chat_api/slot_lifecycle.py`.
   `_conductor_line` leaves that session out (`ready_worker.unlisted`: an
   untaken ready worker is no member), and the person's close reaches it only
   because the root itself closes. Here the root stays open and stops being a
   conductor, so without this step the ready worker would stay live, held for
   a root that is no longer a conductor, until the gateway restarts.
6. **Stop the root's ledger watch.** The root's `work-ledger` loop (a slot
   holds one: the default patrol from `conductor_patrol.ensure_patrol`, or one
   the conductor armed itself) is stopped as a system stop with a new reason,
   `crew_wrap_up`, which Phase 1 adds to `_REPLACEABLE_LOOP_STOP_REASONS`
   (`autonudge_service/model.py`) with words for the loop popover. The stop
   records no monitor outcome, because `_stopped_row_is_replaceable` reads an
   outcome before the reason. `ensure_patrol` treats such a loop as none and
   replaces it, so the patrol returns by itself when conductor mode is turned
   on again and work is bound. A watch of another kind on the root, for which
   `ensure_patrol` answers `active-other-watch`, is left running and named in
   the summary, since the person may still want it on the plain chat.
7. **Summary turn.** The conductor gets one turn with a fixed prompt: read the
   ledger, write one summary of each item's last report for the person, and
   record nothing new except per-item notes through `work_ledger_record`. If
   that turn fails or exceeds its own bound, the gateway appends a plain
   summary built from the ledger instead: each item's title, state and last
   report summary.
8. **Switch.** The gateway switches the root to the default template through
   the ordinary agent switch, with a new caller flag `crew_wrap_up` on
   `SlotAgentSwitchCaller`.

### 3. The commit rule that removes the sidebar objection

`_crew_mode_lock_refusal` gains one exception: a switch with `crew_wrap_up`
set, onto the default template in the template namespace, passes when the
root's line has **no live member**. The check reads `_conductor_line` under the
slot lock, in the same critical section that commits the switch, the way the
lock already reads the transcript there.

This locked read is the last of two. The run started only after
`_whole_conductor_line` had waited for every restored worker (section 1), so
the locked read does not meet a worker a restart has not brought back yet.

The exception needs a positive read. `_conductor_line` answers `None` when the
root's row is missing and on a fault, and a `None` refuses the switch: the lock
answers `409 crew_mode_locked` and the chat stays in conductor mode. The commit
never takes the absence of an answer for an empty line.

If any member is still live, the switch is refused, the chat stays in
conductor mode, and the run reports the session that would not close (the
close path already returns it in `failed_workers`). The person sees that
worker on the Board as before and can try again.

So the sidebar outcome follows from the order of operations:

| Moment | Live members | What the sidebar shows |
|---|---|---|
| During the run | some, each with `crew_root` | nothing new: the root is still a root |
| Close failed for one | that one | nothing new: the switch is refused, the root is still a root |
| After the switch | none | nothing new: there is no live worker row to lose its `crew_root` |

No change to `stamp_rows`, `list_view` or `crewModeView` is needed. The rule
those functions follow stays true; wrap-up only makes sure there is nothing
left for them to unhide.

Closed workers stay where closed sessions are: History, unnested, as today.
Their lineage in the crew log's session tree (`crew_mode.persisted_parents`)
still names the root, so when conductor mode is turned on again they are that
root's closed workers again on the Board. A person who reopens one from
History while the chat is plain gets an ordinary session that chat created, by
their own choice; that is today's behaviour for any plain chat's child.

### 4. The default agent sees the summary

The switch resets the agent session, as every committed switch does. The next
turn is a cold start, and a cold start carries the provider-agnostic history
replay from the conversation log (`dashboard/chat_turn/prompt_assembly.py`).
The summary turn is in that log, so the default agent reads it with the rest
of the conversation. No new import path is needed.

### 5. Board and Dashboard: hidden, kept, restored

- **Board.** The Board tab (`BOARD_VIEWS`, which is `['workers']` in
  `website/src/lib/crewMode.ts`) is shown for a conductor mode root. After the
  switch the client drops it the way `turnOffCrewMode` does today
  (`dropPanelViews(key, BOARD_VIEWS)` in `crewModeSwitch.ts`). The work ledger
  files are not touched.
- **Dashboard tab.** A conductor mode chat shows no Dashboard tab, and a
  Dashboard tab stored for the chat is kept and shows again once the chat
  leaves conductor mode
  (`docs/decisions/2026-11-28-a-conductor-mode-chat-shows-the-board-and-no-dashboard-tab.md`).
  Wrap-up keeps that rule: when the switch commits, a Dashboard tab stored for
  the chat shows again. Turning conductor mode on stores none (the
  `BOARD_VIEWS` comment says so), so a chat that never had one shows none.
- **Dashboard page.** The agent switch leaves the page package alone when the
  chat leaves the conductor: `dashboard_agentic.adopt_crew_mode_board_on_switch`
  acts only on a switch onto a conductor template. The page stays.
- **Restore.** The mid-chat switch onto the conductor already works on a plain
  root with messages (`crewModeMidChat` in `crewModeSwitch.ts`). Turning it on
  makes the chat a root again, the Board reads the same ledger under the same
  session key, and the Dashboard page is the one it had. An item whose closed
  worker last reported `progress`, `blocked` or `question` reads as stale at
  once (`work_ledger_rules.is_stale` with `worker_closed`); a `done` item does
  not. Turning conductor mode on arms no patrol: `conductor_patrol.ensure_patrol`
  runs on the conductor's next dispatch or ledger bind. So those items show on
  the Board, and nothing wakes the conductor for them until the person writes
  or the conductor dispatches again.

### 6. Failure cases

| Case | Behaviour |
|---|---|
| A worker does not report by the bound | Its turn is cancelled and it is closed. The summary names it as "no final report" and quotes its last ledger report. |
| A worker is parked on a tool approval | The approval is rejected once (named on the card), then the worker gets its final turn like any other. |
| A worker is mid-push or mid-command | The steer lands in its running turn, so the command finishes first. If the bound expires first, the cancel interrupts it as a person's Stop does today; the summary says the turn was cut off and the person checks the remote. |
| A worker owns crons | Paused, not removed (step 1). Listed in the summary. |
| A worker owns monitors | Retired by the close (`remove_by_slot`). |
| The root holds a watch that is not a `work-ledger` loop | Left running and named in the summary (step 6). |
| The crew is paused (Pause all) | The run is refused with `409 crew_paused` and nothing changes; the card asks the person to press Resume all first. |
| A worker's close fails | The switch is refused, the chat stays in conductor mode, the card reports which worker. |
| The root holds an untaken ready worker | Closed in step 5 through `ready_worker.close_for`. It ran nothing and holds no item, so the summary does not name it. |
| A grandchild session | Closed down the line by `_close_managed`, like a person's close of the conductor. |
| The root's workers are still being restored after a restart | The preview and the run wait for them through `_whole_conductor_line`; on timeout the route answers still loading and nothing changes. |
| The gateway restarts mid-run | The mark is in memory, so it is gone. Nothing switched, because the switch is last. Until the next run nothing stops the conductor opening sessions, and the commit's member check alone covers that: it refuses the switch while any of them is live. Already closed workers stay closed. Crons the run paused stay paused, and the persisted `crew_wrap_up_paused_crons` field names them on the next preview and summary; the person can run wrap-up again. |
| The summary turn fails | The gateway appends the ledger-built summary and still switches. |
| A Bot thread | Not offered: not a conductor mode root. |
| Incognito or Temporary | Not offered: cannot be conductor mode. |
| Default agent is itself a conductor | Not offered: there is no plain agent to land on (the rule `conductor_root_fork_template` already applies). |
| Nothing open, nothing running | Steps 1 to 5 have nothing to do; step 6 still stops the root's ledger watch, and the run goes on to the summary and the switch. This is #39557's idle case. |

## Migration plan

Each phase is one PR and leaves main working if the later ones never land.

### Phase 1: gateway run and commit rule

The preview and run routes, the `crew_paused` refusal, the wrap-up mark, the
`crew_wrapping_up` refusals, the `crew_wrap_up` caller flag and the lock
exception, the stop of the root's ledger watch (step 6) and its stop reason,
the ledger-built summary fallback, and route tests against a real
`DashboardState`. No UI calls it yet.

Exit criteria:

- A wrap-up of a root with two open workers closes both, switches the root to
  the default template, and leaves `crew_mode_root` false on the root's row.
- A wrap-up of a root with one untaken ready worker leaves no ready worker
  held for the root after the run, and that session is closed.
- A run started while a saved worker of the root is not restored yet waits
  for it, and answers still loading without closing anything when the wait
  times out.
- A worker whose close is forced to fail keeps the root on the conductor, and
  the run answers that worker in `failed_workers`.
- After a successful run, `crew_mode.list_view(rows, "", agent=False)` holds no
  row that was a member before the run, because none is live.
- A switch off the conductor without `crew_wrap_up` is still
  `409 crew_mode_locked`.
- While the mark is held, each session verb section 2 refuses answers
  `crew_wrapping_up` from a member and from the root, and `cron_add` from a
  member answers it too.
- A run on a crew under Pause all answers `409 crew_paused` and changes
  nothing.
- After the switch the root holds no active `work-ledger` loop, a watch of
  another kind it held is still active, and once conductor mode is on again
  and an item is bound, `ensure_patrol` arms the patrol again.
- A switch with `crew_wrap_up` set whose `_conductor_line` read at the commit
  is forced to answer `None` answers `409 crew_mode_locked`, and the root stays
  on the conductor.
- The root's ledger files are byte-identical before and after the run, apart
  from the reports the workers wrote.

### Phase 2: final turns and the conductor summary

The fixed steer, the bounded wait, the cancel on expiry, cron pause, approval
reject, and the conductor's summary turn.

Exit criteria:

- A worker that calls `work_report` inside the bound has that report in the
  summary.
- A worker that does not is cancelled at the bound and named in the summary.
- When the summary turn fails, the ledger-built fallback quotes a timed-out
  worker's last ledger report, since that worker is already closed and the
  ledger is the only place its work is recorded.
- A worker's cron is paused, not removed, after the run.
- A run stopped right after the cron pause (the gateway restarted) leaves
  `crew_wrap_up_paused_crons` on the root's metadata line, and the next
  preview lists those crons.
- The first default-agent turn after the switch carries the summary in its
  history replay.
- During the summary turn, `session_create` and `session_revive` from the
  root answer `crew_wrapping_up`.

### Phase 3: composer item and confirm card

The bolt menu item, the confirm card from the preview route, the Board tab
dropped after the switch, strings in every shipped locale, and screenshots in
light and dark.

Exit criteria:

- The item shows only on a conductor mode root with messages whose default
  agent is not a conductor.
- Cancel on the card sends no request to the run route.
- After the switch the strip shows no Board tab, and a Dashboard tab stored
  for the chat before conductor mode shows again.
- Turning conductor mode on again after a wrap-up shows the same items on the
  Board.

### Decision record

Phase 1 adds a decision entry under `docs/decisions/` that supersedes, in part,
the two entries named above, with a maintainer's sign-off on the record.

## Backward compatibility

Compatible. Every switch the gateway accepts today is still accepted, and the
one new switch needs a caller flag only the wrap-up route sets. No record,
route or field is removed or renamed. A chat that is never wrapped up behaves
exactly as today.

Phase 2 adds one optional slot metadata key, `crew_wrap_up_paused_crons`, as a
new row in the `FIELDS` table of `dashboard/slot_persistence/metadata_codec.py`.
The table reads only the keys it has rows for, so a gateway without that row
ignores the key. After a downgrade, the next full save rewrites the line
without it; the crons stay paused and still show as paused on the Schedules
page.

## Security considerations

- The routes admit the owner and an admitted Shared Crew teammate and refuse
  an app token, as the Crew panel's routes do. An agent cannot start a wrap-up: there is no agent tool for it,
  and the `crew_wrap_up` flag is set only by the route.
- Rejecting a pending approval is the narrowest answer to it and is shown on
  the card before the person confirms. Nothing is approved on anyone's behalf.
- No permission or trust boundary moves. Closing sessions and pausing crons
  use the paths a person's own close and pause use.

## Alternatives considered

1. **Fork only (today).** Right for branching; leaves the crew running, splits
   the conversation, and leaves the Board on the old chat. See Motivation.
2. **In-place turn-off when idle (#39568).** Correct when nothing is open, but
   the lock still holds while one worker is parked or one item is open, and
   that is the state a person who wants to stop is often in. Wrap-up makes the
   crew idle on purpose, then does the same switch.
3. **Re-parent workers or hide them by a persisted "was a root" mark.** Keeps
   open workers out of the sidebar after the switch, but leaves sessions
   running with nobody reading their reports, and adds a second meaning to
   `crew_root` that every list must learn. Closing them is simpler and
   matches what the person asked for.
4. **Let the conductor run the wrap-up from its prompt.** No gateway work, but
   nothing would guarantee the final state: a conductor that forgets one
   worker leaves it open, and the switch would then pop it into the sidebar.
   The commit rule has to live in the gateway.
5. **A gateway-only summary.** The ledger-built text that step 7 falls back to
   needs no model turn and cannot fail on one. It lists each item's title,
   state and last report, and those reports were written for the conductor
   while the work ran. Goal 3 asks for one summary the default agent can read
   and continue from, so the conductor turn stays the first path, and the
   gateway text stays the fallback when that turn fails.

## Open questions

1. The bound: one fixed 5-minute value, or a value the person picks on the
   card. Phase 2 is blocked on this.
2. Whether a worker's cron that does not deliver to its own session (a script
   cron that only writes a dashboard record, say) should be paused too, or
   left running. Phase 2 is blocked on this.
3. Whether the summary turn should be visible as the conductor's own message,
   or rendered as a system row the person cannot reply to. Phase 2 can start
   with the conductor's message.
