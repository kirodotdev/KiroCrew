# Monitor architecture

## Purpose

One paradigm for every monitoring loop: watch an external subject, spend an
agent turn only when the subject has usefully changed, and stay bounded when it
never does.

The goal is a substrate, not a pull-request watcher. Any loop with an external
subject plugs in -- a pipeline run, a ticket, a deployment, an alarm, a queue
depth -- and pull requests are the **first subject family**, not the subject
matter. Where a layer below names a pull request it is naming the first
implemented family; the measure of this design is whether the next family costs
less than the first did.

This spec is the contract for the consolidation proposed in
[rfc-consolidated-monitor.md](../../request-for-change/rfc-consolidated-monitor.md).
It is written as the target, and the code does not yet match it everywhere, so
every section carries its status. Read the status table before trusting a
section as a description of what runs today.

Two implementation specs sit under this one and describe what runs today:
[agent-interrupt-controller.md](agent-interrupt-controller.md) for the in-process
`irq.Probe` kernel that `autonudge_service/gate.py` drives through `irq.poll` (the
kernel path; no script-cron driver remains), and [babysit-pr-watch.md](babysit-pr-watch.md) for
the pull-request watch built on it. Where either disagrees with a layer below,
this spec states the target and that one states the present.

| Layer | Status | Where it lives today |
|---|---|---|
| Subject and registry | `partial` | `monitoring/registry.py` owns kind/objective/capability data for four public pull-request kinds plus internal `gh-pr` and `github_workflow_run`, and `monitoring/plugins.py` lets a downstream edition register further pull-request-shaped kinds at boot; `probes/__init__.py` still has its separate dispatch branch, now for two kernel-path kinds (`gh-pr`, `work-ledger`), and `work-ledger` has no registry row at all |
| Probe | `partial` | `monitoring.models.MonitorProbe` and `MonitorProbeResult` are provider-neutral and plural, and `monitoring/github_pull_request.py` batches its subjects into one GraphQL document per evidence kind; a GitHub watch hands it its target plus its open `also_wake_on` extras in one call, the other adapters loop internally, no driver batches across watches, and the `irq.Probe` path remains separate |
| Observation | `partial` | the `MonitorCondition` type and the `MonitorSeverity` / `MonitorResetsOn` vocabulary live in `monitoring/models.py`, all four pull-request kinds derive their named conditions in `monitoring/pull_request.py`, and `monitoring/decision.py` masks, ages and resets per condition; `irq.py` keeps its own copy of the vocabulary, and a subject's fingerprint is still derived from the canonical facts rather than from the conditions |
| Decision | `partial` | `decide_monitor` is IO-free but state-mutating: it coalesces successive changes to one subject over time through a window on `MonitorState` (a floor and a head-change reset) and derives its dedup comparison so an unresolved change re-asserts on a re-alert interval. It writes the window fields on the staged state and READS the alert map; the caller stamps the alert map on a wake and persists the same staged state, so decide-and-persist is a required pairing. `irq.py` keeps its own multi-signal coalescing for the kernel path |
| Persistence | `partial` | versioned in `monitoring/`; unversioned in `irq.py`, which also holds decision logic |
| Driver | `implemented` | in-session timer of `AutoNudgeService` (`autonudge_service/firing.py`; probe gate `gate.py`, judge `judge_tick.py`), which reads the subject each tick and screens it with the wake judge; the quiet branch, the judge's tick and the rules they read live in `monitoring/gated_tick.py` and `monitoring/gated_rules.py`, behind a host Protocol |
| Delivery | `implemented` | session directive keyed by the call's input digest, shared by both arming paths |

[Event watches](event-watch.md) are a second driver, for a subject that belongs to no
session: a timer in the gateway, with its own store and message delivery.

The dashboard's `autonudge_state` lifecycle frame carries the loop's public
`created_ts` runtime-budget clock alongside cadence, counters, deadline and stop
state. The dashboard caches that frame over its REST seed, so omitting this clock
would erase a known runtime-budget reading after any update (the composer
popover's; the Bot card shows no budget fields). Structured
subject fields remain withheld from the broad frame and come only from the
owner-gated monitor read.

## Three prerequisites

Nothing in the seven layers is reachable until these three exist. Each is a
property of the code today, and each one blocks the substrate rather than merely
inconveniencing it.

### A verdict that can carry its evidence

**Status: implemented at the structured-monitor boundary.** `MonitorDecision`
remains the seven-value effect selector, but `decide_monitor` returns a
`MonitorVerdict(decision, entries)` and every consumer reads the selector through
that wrapper. The entries tuple is provider-neutral and plural, so adding more
evidence no longer requires changing the return type.

The live decision places exactly one `MonitorObservation` in that tuple, and that
observation now carries the subject's **named conditions** alongside its
fingerprint, so a subject is no longer reduced to one comparable value. The
fingerprint remains the subject-level comparable that `last_fingerprint` and
`last_wake_fingerprint` hold; the conditions are what the coalescing window
masks, ages and resets. `format_monitor_wake` composes operator text from
`MonitorState.last_observation` and `wake_instructions`. That text is
kind-dispatched: `format_monitor_wake` takes the subject's `kind` from
`MonitorState.kind` -- the authoritative armed record, not the provider-supplied
canonical -- reads that kind's registry entry for its subject noun and field
list, and renders those fields, so a non-pull-request kind reads as what it is.
The return-type prerequisite is complete; the engine coalesces successive changes
over time, re-asserts an unresolved condition on a re-alert interval, and folds
simultaneous conditions of one subject into one wake, all through a window on
`MonitorState` that carries one entry per condition. What remains target work is
promoting the conditions from a field on the single observation to the verdict's
own `entries` tuple, which requires splitting the subject-level fields off
`MonitorObservation`, and deriving the fingerprint from the conditions rather
than from the canonical facts.

### A probe boundary not typed to one implementation

**Status: implemented for structured monitors.** `MonitorProbe` in `models.py`
is the public, plural Protocol and returns
`Mapping[str, MonitorProbeResult]`. `run_shadow_probe` consumes it directly.
`MonitorProbeProvider`, beside it in `models.py`, extends it with only the
`use_owner_credentials` capability the controller's delivery path owns; the
controller and the contributed-kind seam both type providers to it. GitHub,
GitLab, Azure DevOps, Bitbucket, and the workflow-run acceptance provider all
return the shared record; no boundary names a GitHub-specific result.

The remaining duplication is between the structured-monitor Protocol and
`irq.Probe`, not between provider implementations. Consolidation still has to
make those two drivers consume one extension point.

### A kind and objective vocabulary that is not one shared list

**Status: implemented for structured monitors.** `monitoring/registry.py` owns
one `MonitorKind` data row per kind. Each row declares its own objectives, its
capabilities, and how it describes itself when it wakes a session -- a subject
noun and an ordered `wake_fields` list, held as strings; `kind_supports_objective`
enforces the objective pairing and delivery reads the entry's noun and fields
through `monitor_kind`. The MCP schema, validation schema, REST handler, arming
path, and shadow path derive their answers from that registry instead of
maintaining independent allowlists, and delivery reads the same table for the
noun and fields rather than hardcoding one kind's shape.

Four pull-request kinds are publicly armable with `review_ready`. The internal
`gh-pr` kind and the `github_workflow_run` acceptance kind are registered but
not public; the latter alone declares `run_complete`. The `irq` inference path
still owns a separate `gh-pr` spelling, with `test_monitor_kind_registry.py`
pinning that the two vocabularies agree until consolidation removes the split.

## Two extension points, not yet one

There is an extension point, and an author adding a kind today conforms to it
rather than inventing it. `irq.Probe` is a base class whose docstring says
"Domain half of a watch. Subclass and implement both methods": two required hooks
raise `NotImplementedError`, and `tuning()` and `wake_suffix()` are optional
overrides. `PrWatchProbe` in `probes/gh_pr.py` conforms, and a second kernel-path
kind still subclasses `irq.Probe` and adds its branch to `build` in
`probes/__init__.py`.

The second kernel-path kind is `WorkLedgerProbe` in
`probes/work_ledger.py`, kind `work-ledger`, whose subject is a conductor's own
work ledger rather than a pull request. It conforms as described -- the two
required hooks plus both optional overrides, and one branch in `build`. It is
reachable from an arming surface: `monitor_start` and `monitor_update` accept
`watch: "work-ledger"`, which `subject.infer_monitor` turns into a monitor of
this kind on the conductor's own session. The kind still has no
`monitoring/registry.py` row and therefore no objective of its own, which is the
integration the paragraph below calls paying for two contracts; until that row
lands, `infer_monitor` stamps it with the borrowed pull-request `review_ready`
objective, and the authorization audit record names that borrowed objective.
Giving the kind its own objective (a registry row plus a per-kind stamp) is the
next step and is not part of the change that made it reachable.

A conductor does not have to remember that arm. When `work_ledger_record`
`action=bind` commits and the conductor's slot holds no ACTIVE loop,
`conductor_patrol.ensure_patrol` arms a default patrol on it: `watch:
"work-ledger"`, gated, every 300 seconds (`PATROL_INTERVAL_SECS`), with no cycle cap and the
`monitoring.max_runtime_secs` ceiling (7 days as shipped) as its runtime: the one
runaway backstop, measured from the ledger's last activity while items are open
(`rfc-permanent-patrol.md`). It goes through the
same chokepoint as an agent's own `monitor_start`
(`autonudge_authz.authorize_and_add_nudge`), create-only, as an OUTSIDE arm with
no `initiator_slot_key`: the bind route knows the calling session but not the
turn, so it cannot tell the session's own turn from a cron injection or a
sub-agent sharing the slot. A crew conductor therefore refuses it. A member
(Bot) slot admits it only as the exact fixed patrol on the attested
caller's own thread (`autonudge_authz.admits_member_default_patrol`; the route
reads the caller through `conductor_patrol.attested_caller_slot`: transport
attestation plus a member execution record; the batch `work_dispatch` route reads
it from its own request and passes it to each of its binds, and a restart's start
pass, which has no request, passes none). Its trust entry is a
default-patrol grant, not a self-arm: the fire-time guard admits its wakes only
while the stored row still carries the fixed patrol
(`conductor_patrol.is_fixed_patrol_payload`). The default patrol tells the conductor
to send next steps and answers to `question` or `blocked` workers with
`session_send` and `steer: true`, except an item that waits on a person: one whose
`reason` is `approval`, or `needs_human` unless the conductor's own rules let it
decide. The conductor does not answer that item itself: it records the ask with
`work_ask_record`, which the person-wait hold below requires, and puts the
question in its reply rather than in a blocking `ask_question` card.
`SHIPPED_PATROL_MESSAGES` retains each shipped
text verbatim so persisted loops still pass the fixed-payload check. Every fire path
takes the text it sends from `conductor_patrol.fire_text`. With the Runtime Fabric
switch on, a fixed patrol sends the on text, whichever text it stored. With it off, a
loop sends its stored text, as main does, except a fixed patrol storing one of the two
texts only an on run arms (`_ON_RUN_PATROL_MESSAGES`), which sends `PATROL_MESSAGE`.
The stored row is never rewritten. The grant
vouches for no conversation reset (rfc-conductor-default-patrol.md section 10). An
active record is left alone, so a bind never stacks a second loop. An inactive
record the SYSTEM stopped -- its subject went terminal, its
budget or cap ran out, the `_stopped_row_is_replaceable` allowlist -- counts as
no loop, whoever armed it, and is replaced by a fresh default: a new bind is new
work. An inactive record a PERSON stopped is kept and the arm is refused with
reason `user-stopped`. A refusal is logged at WARNING and the bind still
succeeds; the shutdown refusal a dispatch racing the gateway's teardown meets is
logged at DEBUG instead. the bind reply carries `patrol: armed | existing | refused |
unsupported` and `patrol_reason` (`no-loop`, `replaced-system-stopped`,
`active-work-ledger`, `active-other-watch`, `user-stopped`,
`outside-arm-refused`, `session-cannot-host-loop`, `arm-failed`,
`autonudge-disabled`, `no-ledger`), plus a `patrol_note` telling the conductor to arm its own
`monitor_start` in the same turn whenever no `work-ledger` watch is active after
the bind. After `user-stopped` the note says instead that the loop was stopped
and is kept: the conductor arms none and asks the user to resume or clear it in
the goal popover, because any re-arm over a kept stop is refused. The MCP tool
renders all three on every bind reply. A `session_create`
(`POST /api/session-control/create`, not a dry run) is a dispatch too and runs
the same `ensure_patrol` on its caller, with the same fields on its reply. So does
opening a closed worker again (`session_revive`, and a `session_send` that revives
its target), for a caller that holds a work ledger: closing a conductor closes its
workers and removes its loop, and Undo brings neither back, so the conductor that
reopens them is patrolled again. A caller with no ledger only opens a chat and gets
no patrol field. On a create, a caller that holds no work ledger gets nothing armed
(`no-ledger`): the watch would read nothing and fire on its timer, so the reply says what fits instead;
over a loop a person stopped it answers `user-stopped` with the kept-stop note. A
crew caller is still refused: neither route can tell the session's own turn
from a cron, app or sub-agent turn on the same session key, and the only path
that can (`session_directive_apply`, through `DIRECTIVE_TOOLS` and
`mcp_core.derive_directive`) is reached by the session's own `monitor_start`. A
member caller that holds a ledger gets the fixed patrol under the rule above.
A cron, app or sub-agent turn on that thread can therefore arm it too; it can
arm nothing else, and the repository owner accepted that residual. The armed loop carries `default_patrol: true`, and that tag is the one
exception to create-only: ANY create-only arm of a loop that is not itself a
default patrol -- the conductor's own `monitor_start` or `monitor_watch`, and
equally a person's dashboard create or a channel arm -- displaces an ACTIVE
default patrol (prompt and structured add paths alike) instead
of answering 409, even while its wake is in flight. That wake is not cancelled:
its timer is unregistered, not cancelled, so a channel turn issuing the arm runs
to its end. Its completion is then dropped (its record is gone), and the
replacement starts its own cycle count. As a backstop, `work_ledger_read` flags every open item
`unpatrolled` while the conductor holds no ACTIVE `work-ledger` watch, compact
read included -- a loop watching something else reads no ledger, so it does not
count. The Crew page board does not show the flag yet.

A `work-ledger` watch has its own quiet floor while no worker has reported.
Every other gated loop is delivered anyway after `_MAX_QUIET_STREAK` (10) quiet
ticks. For this kind that turn is the goal-conductor skill's active check of
each open item ("A wake with no news is a check"), so the idle floor equals the
shipped one, and a code check below answers most of it before the turn is
spent. The probe publishes `WorkLedgerProbe.revision`,
a digest of each item's worker-owned report fields (`last_report_at`,
`status`, `summary`; `no-reports` for a board read with none yet). The conductor's own writes -- a verdict, a new item -- do not
move it, though they still move the kernel epoch. The gate keeps it on the
monitor as `ledger_revision`, and every delivered turn copies it to
`ledger_delivered_revision`. While the two match, the floor is
`_IDLE_LEDGER_QUIET_FLOOR` (10) ticks, about hourly at the 300 s patrol
interval. A new worker report keeps the shipped floor.
At either floor a code check runs before the turn is spent
(`patrol_floor._floor_check_is_quiet`: `work_ledger.floor_facts` reads the
facts off the event loop, `ledger_floor_check.decide` judges them). It wakes on
a worker report since the last delivered turn, an open item that is stale,
orphaned, pending-overdue, has an undelivered report or is past its
`budget: <N>m`, a worker that owes the next move and is neither running nor
looping, a `done` item whose worker holds no loop that can fire, and on any
doubt: a read error, no open item, no recorded budget. A wake delivers the
floor turn. Quiet spends no turn and restarts the streak, so the check runs
again one floor later. A stall the probe's rate limit folded forward is still
caught there, because the check computes `stale` fresh from the ledger. A hard
backstop (`patrol_floor._patrol_backstop`, `_PATROL_BACKSTOP_SECS`, 2 h) bounds
a wrong quiet: on any quiet tick, once 2 h pass since the loop's persisted
`last_fire_ts` (else its `created_ts`), the tick delivers without consulting the
check. A missing or future stamp skips the check, so the floor delivers as it
did without one. Report and stall
wakes are untouched: they are `WAKE` verdicts and never reach the floor branch.

**The patrol shadow** (`events/ledger_source.py`, step one of moving the patrol onto the
Event service, #59689) works out the same wakes and records them beside the old
patrol's, waking nobody. It is off unless the gateway runs with
`KIROCREW_PATROL_SHADOW=1`; off, `dashboard/patrol_shadow.start` returns before it makes
a file, a task, a thread or an observer. On, it looks every `PUSH_POLL_SECS` (10 s) on one
thread of its own over every board that has a work-ledger loop, keeps a board it holds
when that loop stops or goes, and starts a board over when a new loop replaces it. Each
board keeps its own clock, the one the Event patrol will run (`CLOCK_TURN_END`): after a
wake its next tick is `PATROL_INTERVAL_SECS` after the conductor's turn ends (the first
`updated` frame with a deadline after the old loop's `fired`, which is that turn's
`notify_turn_complete` re-arm), or one interval after the wake when no turn end follows
it; a quiet tick arms the next one an interval out; and a tick that comes due while the
conductor's chat has a turn running or admitted (the service's `_slot_running_resolver`, what
the old fire path declines a busy slot on) waits and runs at
the first look after the turn ends. So ten quiet ticks reach the floor 3000 s after the
turn end, where the old patrol's floor lands. Each look also ticks at once a board whose
store change mark moved and which shows a new `done` / `blocked` / `question` report or
deliverable, as the old patrol's push does, busy or not, so it reads the item before the
conductor can close it; such a tick never delays one already due sooner. Each tick
runs the person-wait hold (`person_wait_fingerprint`), then `irq.poll` over
`WorkLedgerProbe` with a budget of its own (`budget=`, a `WakeBudget`: the `ledger_wake`
file format, and a kernel identity, under a `patrol-shadow:` key, so it never spends or
masks the old patrol's wakes), then the floor with `floor_facts`/`ledger_floor_check.decide`
(not idle while the old loop's own turns fail, as `gate._ledger_is_idle`) and the 2 h
backstop on its own last wake. A board starts where the old loop stands: its budget and
seen sets seeded from the old one (`ledger_wake.seed_from`), its `last_fire_ts`,
`quiet_streak`, delivered revision and fingerprint copied. State lives in
`events/patrol-shadow.db`, so a gateway restart resumes it. A shadow charge is recorded as
it lands and once only, so a tick that dies between the record and its budget write
leaves one row. The old side is read, never written: a `ledger_wake.observe_charges`
callback takes each charge its probe lands, and an AutoNudge observer each `fired` loop,
named by the charges it carried and by the counters that moved (`wakes`, `floor_ticks`,
`gate_fallbacks`); the loop table gives its state, and a change (`stopped:<reason>`,
`held:approval`, `held:memory`, `none`) is a `state:` row. Each old tick that gave no turn
is a `tick:` row: `tick:quiet` when an `updated` frame shows the loop's quiet streak moved
with no fire between, `tick:refused` when the service's per-loop count of undelivered
fires (`_rearm_fail_count`: a slot found mid-turn, or a failed callback) rose since the
last look. After an old `stale` or `recheck` wake the shadow did not give, its next look
writes a `fixed:<reason>` row when the item was already answered: gone or closed, its
worker running, or a report event other than its newest at the old wake (an item missing
from a board that did not read whole proves nothing). Rows hold the time, the
board, the side, the item, a reason word (`report:<status>`, `stale`, `deliverable`,
`undelivered`, `recheck`, `posture`, `growth`, `all-closed`, `floor`, `backstop`,
`fallback`, `other`), the charge token and the clock they were made under, never message
text: at most 20,000 rows and 30 days, except each board's newest old-state row. Records
of the first clock (`CLOCK_GRID`: one fixed grid for every board, the quiet count started
at the wake) and of the turn-end clock are not comparable: a file of the first clock gains
the `clock` columns on its first open, its rows read as `grid`, and each of its boards
starts over on the new clock. `python -m kiro_crew.events.ledger_report` pairs the two
sides read-only (same clock, board, item and reason, the floor and the backstop as one, in
time order, at most one tick apart), prints each clock's part apart, and lists what only
one side has, counting a shadow wake while the old patrol was not active as `old side
stopped` and an old stale or recheck wake with a `fixed:` row after it (before that item's
next old wake) as `fixed before the shadow looked`; it counts the old quiet ticks and lists the refused ones.

**A patrol wake kept on disk** (`channel_host/patrol_keep.py`, with
`channel_servers.patrol_wake_outbox` on when the gateway started; not in an LTS build; part of
#59689). Only the patrol's delivery step changes: its clock, holds, bounds and gate stay the
ones above. A claimed loop is an active, gated default patrol of a dashboard board (its own, a
Bot's or a crew member's) watching that board's own ledger with the fixed payload
(`patrol_wake.admits`); a Slack or Discord conductor, an edited row and a plain loop stay on
the old fire. For a claimed loop `firing._run_fire_cycle` calls `PatrolKeep.fire` instead of
its claim and callback:
- No cycle claim is written and `last_fire_ts` is not stamped before the turn starts, so the
  row's fingerprint (`cycle_count`, `last_fire_ts`, `monitor.gate_fallbacks`) is the charge's
  until the write-back, and a kill before it never loads as `interrupted_cycle`.
- The wake, with the briefs the gate staged and that fingerprint, is written to
  `events/patrol-outbox.db` first. A row that cannot be written falls back to today's fire.
- It is handed to today's turn starter by `channel_host/patrol_wake.hand`, whose sent mark is
  kept on the same row ([channel-host](channel-host.md) "A conductor patrol wake handed over in
  process").
- Delivered, or already ran: today's delivered settlement (`_settle_fire_cycle`) is the
  write-back (the count, `last_fire_ts`, the wake counters and the marker cleared, one write),
  then the outbox row goes. Marked but not on disk: charged the same way and never sent again;
  the loop then owes one plain patrol turn at once (its marker set again, a pulled-forward tick),
  in which the conductor reads the board, since the kernel already counts those items as
  reported.
- Kept back (busy, held, still loading, or pending in a running turn): the same entry stays,
  the marker stays set, and the loop re-arms with the refused-fire backoff. The next tick
  sends that entry before the gate (`PatrolKeep.owes`), so the gate never consumes its marker,
  and the hand-over's checks keep a second send from starting a second turn.
- Stale, refused or ended: the entry goes and the marker gives today's one fallback turn.

At a claimed loop's first tick in a process, whatever armed it (an overdue row at boot, its
timer, a worker's push, Run now), `PatrolKeep.owes` reads the outbox before the gate
(`PatrolOutbox.at_start`): a kept wake whose marker is still set and whose fingerprint still
matches is sent again instead of reading the board; any other row is dropped. With the switch
off, or on an older build, there is no keeper and the file is not opened; a kept wake's marker
then gives one plain fallback turn. A kill after the turn started and before the write-back
gives one turn more there, as a kill between a turn and its settlement does today. The
clock, holds and gate moving to the Event side is a later step. Tests: `test/test_patrol_keep.py`.

**The patrol's own clock** (`events/ledger_patrol.py`, `PatrolRunner`; part of #59689). Nothing
starts it yet: a later step gives a gateway a runner behind an owner-only switch and makes the
old clock's callers forward a claimed patrol's arms, deadline arms, cancels and boot replay to
it. The runner owns only the clock, one timer task per patrol in its own table. Each rule of a
tick is the old engine's own code, called by the runner instead of by
`firing._run_timer_callback`: the wait and the admission (`firing._wait_for_tick`,
`firing._run_admitted`), the tick (`firing._tick_prologue`, `firing._left_to_a_loop_job`,
`firing._tick_rules`, so the memory hold, the bounds and holds, the gate and the fire with its
settlement) and the arming rules (`timers._arms_refused`, `timers._arm_toward_deadline`,
`timers._retire_timer`) with the runner's table in place of `svc._timers`. The runner imports
none of them: it is handed `autonudge_service/runner_steps.py`, which reads each from its owner at
call time (typed by the `TickSteps` Protocol), so `events/` imports only the names
`test/test_event_imports_of_the_service.py` lists. The runner still depends on these old-engine
steps: the step that deletes the old engine must move them first.
The push marks, boot replays, fire window and boot pacer stay the service's own sets. Who recovers
a patrol:
- A tick that raises is caught and counted failed. The runner arms it again with the refused-fire
  backoff only when the tick left no other live timer and delivered no turn; a push its fire
  window deferred, or the re-arm a delivered turn's end makes, stays as the tick left it.
- A patrol a tick leaves with no timer on purpose (a refused store, a claim that could not be
  saved, a turn that ended without its stop hook) is the old engine's reconciler's to rescue: with
  the readers forwarded it sees the runner's timers, and its rescue arms through the forwarded
  arm, onto the runner.
- The runner has no stop of its own: the service's `stop` and `shutdown` retire its timers
  through the forwarded `_cancel_timer`, and shutdown drains a tick inside its bookkeeping.

Tests: `test/test_patrol_runner_parity.py` (a scripted day armed the same on both clocks; a tick
that raises before delivery backs off 15 s then 30 s, one whose fire window took a push still
ticks at once as a pushed tick, one whose write failed after delivery adds no tick) and
`test/test_patrol_tick_characterization.py` (each tick rule through both engines).

Every full patrol turn of a `work-ledger` watch on a dashboard thread, wake or floor, carries the
`[needs you]` list, under the cycle header (`ledger_attention.block_for`,
inserted by `nudge_dashboard_fire._work_ledger_needs_you`): each open item that is `stale`
or carries an unanswered `blocked` / `question` / `done` report, oldest first,
at most `ledger_attention.MAX_ROWS` (8) rows and a count of the rest. A row is
structural (id, case, age, status, worker state, pull request number), for the
reason `ledger_wake.wake_brief` gives. A `done` whose worker still holds a loop
that will report (`ledger_wake.worker_loop_can_report`, which a loop in its
person-wait hold is not) waits on its merge and is not listed. The steer into a
running turn carries the wake text alone. The heartbeat carries the same list with
titles (`goal_reminder.needs_you_for`); a thread a loop drives
(`goal_reminder._monitor_loop_drives`) skips its heartbeat, so every turn of a
plain or gated loop on that thread carries the list of the thread's own ledger
(`ledger_attention.block_for_thread`).
One tick charges at most `irq._MAX_LIST` (8) wakes, as many as the kernel names
in one wake body; the rest stay uncharged, and the next ticks name them in order.
A deferred report whose event leaves the item's last `_EVENT_TAIL` events before
then has still moved the revision, so the next floor check wakes on it.
The idle floor never applies while the loop's recent turns failed to start or
errored (`consecutive_start_failures`, `consecutive_failed_cycles`), or when the
revision is unknown (empty, or unreadable on load). A `gh-pr` watch waits
`_REVIEW_WAIT_QUIET_FLOOR` (40) ticks while its whole reading only waits on a reviewer: open, not a
draft, `MERGEABLE`, every check finished with none failed, and
`REVIEW_REQUIRED`, or an empty review decision with merge state `BLOCKED`, which
is what a branch rule requiring no approving review count reports while the merge
waits on a maintainer (`gate._pr_waits_only_on_review`). That reading cannot tell a
reviewer wait from a `BLOCKED` the owner could clear, and the longer floor is
accepted for both. A board read whole whose passed list is longer than the
reading keeps (only the `checks:incomplete` marker in `unknown`) still counts as
every check finished. A mergeability GitHub is still
computing (`UNKNOWN`) reads as its last settled value there, as in the reading
digest, so a recompute does not cut the wait short. An unchanged reading then
still skips the judge, because `_unchanged_reading_skips_judge` compares the
judge's knob with the shipped floor, not with this loop's. Other cases keep
the shipped floor.

A worker report whose status repeats the event right before it raises no wake
and no pull-forward (`ledger_wake.repeats_status`). A `progress` between two
equal reports makes the second one news. A `blocked` or `question` that repeats
the worker's previous report raises no wake even across the conductor's own
writes (a `decision`, a `verdict`, an `ask`; `ledger_wake.repeats_wait`): the
same status, the same `reason` as the cause last delivered for the item
(`ledger_wake.cause_token`, kept in the seen set), and for a `question` the same
summary. A new reason or a re-worded question is news. The worker's previous report is
looked for after the item's newest `bind` only, so a new worker's first wait
wakes the conductor even when the released worker before it said the same. A person's
answer to the worker's approval card (`work_vocab.APPROVAL_ANSWERED_TEXT`) ends that
search too: a `blocked` after it is a new wait. A `done` repeat is
suppressed only back to back; every `reply` is a new ask and wakes. The gateway's
report of a worker death (`ledger_wake_fabric.is_death_report`: the give-up in the gateway's
own shape, "Cause: <why>. Automatic resume gave up …" or an earlier build's prefix
first, and the report filed while `work_ledger.auto_resume` is off) repeats nothing in
either rule, and nothing repeats one: the recovery files it once per death, so each
one wakes (after the worker's own `blocked` too), and the worker's report right after
one is news (its `blocked` wakes the conductor again; `progress` never wakes). The probe and the push (`conductor_wake._repeats_status`)
both read it through `ledger_wake.repeats_status`, which takes the report's text. Two of them in the same second are one event (the content-addressed
id collapses them) and one wake.

The work-ledger probe is the one kernel-path probe that wakes once per token for
the item's life rather than re-asserting after the re-alert window. It re-reads
the same report events and the same silence on every tick while an item is open,
so the kernel's expiring mask would re-wake the conductor every
`DEFAULT_REALERT_SECS` about a report it already read. Each report event id and
each stall token (`stall:<episode>`, `ledger_wake.stall_episode`: the item's
status, the newest worker report of another status, a `decide` the worker has
not answered, its `wake_at`, and whether its session is gone) is kept in a seen
set in the
`ledger_wake` rate file: per item, per polling driver (the `irq` job id, so the
gate's terminal recheck cannot spend the loop's own wake), bounded by
`_MAX_REMEMBERED_TOKENS` and `_MAX_WATCHERS_PER_ITEM`, and dropped when the item
closes. A newer stall token replaces older ones, since only the newest can recur.
The file is parsed at most once per write: reads share one parse keyed on the
file's inode, mtime and size, and a charge, under the file's lock, stores the map
it wrote under the stamp of the file it just put there. A replace by any other
writer changes that stamp, so it is read; a write that fails stores nothing.
A `done` item whose `pending` verdict named a `pending_wake_at` raises one more
wake once that time has come (`work_ledger.is_recheck_due`): the token
`recheck:<pending_wake_at>` in the same seen set, replacing an older recheck token,
on the item's own budget, with the brief `reason=recheck_due status=done`
(`ledger_wake.recheck_brief`). A verdict still wakes nobody; it records a time.
The probe also raises host wakes that belong to no report
(`_posture_observations`): a change of the host's memory-and-disk posture, a
further fall at the same `tight` or `critical` level
(`resource_pressure.worsened()`), and a growth step of an open item's worker tree
(`resource_pressure.worker_growth()`). Each is a token in the same seen set, the
first two charged to the posture rate entry and a growth step to its item's own
budget; the thresholds and wake texts are in `src/kiro_crew/docs/work-ledger.md`.
So a worker that reports `progress` and stops, again and again, is one stall, not
one per report; the item's `stale` flag still shows on every read and on the
patrol's floor turn. The stall's observation key carries the episode too, so the
kernel's `realert_secs` mask does not hide a re-armed stall. An item with an open
`ask` record waits on a person, so the probe raises no stall for it while its
worker session is open; the board's `stale` flag is unchanged. The `[needs you]`
list exempts an item only while the Board says it waits on a person
(`work_ledger_board.awaits_person`: its `ask` stands, with no report and no
person's `steer` since it), answers a report by the Board's own rule
(`ledger_attention.is_unanswered` calls `work_ledger_board.answered_since_report`:
a `decide`, a `decision` or a person's `steer` after it), and lists a `done`
whose worker loop is failing (`ledger_wake.worker_loop_failing`) or only in its
person-wait hold rather than treating it as a merge wait.
A token is marked seen when the probe emits it, not when the turn lands. A woken
turn that fails, a recovery it queued for itself that fails, or the turn that
carries a steered wake (the running turn that took it, or the steer's own requeued
turn) that fails, is charged to the loop (see
[learn-cron-dashboard](learn-cron-dashboard.md)), so
`gate._spend_ledger_wake_retry` buys one plain patrol turn on the next tick that
reads the board, not the wake's text again.

A tick reads event tails for open items only: a closed item never wakes again,
and every observation the probe raises is `ResetsOn.NEVER`, so the epoch covers
open items alone. `_read_board` serves the last read of a board again while
`work_ledger.change_mark()` and the mtimes of the conductor folder and the items
folder are unchanged and the read is younger than `_REUSE_MAX_AGE_SECS` (30
minutes). The change mark covers writes in this process. Every store write is an
atomic rename, which moves a folder mtime, so a write from another process is
seen too. The age bound covers a file edited in place by hand. A read that began
less than `_RACY_SECS` (2 s) after the folders last changed, or that could not read
every item file or got an empty event tail for an open item, or listed no item, or
joined a listing already in flight when it began, is not kept, and kept
reads have the same budgets as the store listing memo (256 boards, 10,000 items). Staleness,
liveness and undelivered reports are judged on every tick, served read or not. The
gateway's `worker_running` binding reads the same session-activity snapshot as the
Board and `work_ledger_read`: a turn, workflow, running sub-agent, synthesis,
preparation or compaction suppresses a false stall, and queued sub-agents suppress
staleness while remaining queued. An unreadable activity probe suppresses nothing,
and background work never clears a `needs_human` report; only a new model turn does.
`test_gateway_nudge_wiring.py`, `test_crew_board_needs_you_dismiss.py`, and
`test_work_ledger_watch_board_reads.py` pin both sides.

A delivered work-ledger wake is a POINTER, not a copy of the board.
`ledger_wake.wake_turn_text` prefixes the nudge with the kernel's structural briefs
naming what moved (truncated at `MAX_WAKE_BRIEF_CHARS`, 4000) and then one
`WAKE_READ_POINTER` line telling the conductor to call
`accept_eval(item_id=<id>)` for a done item (`accept_eval(settle=true)` for
several), `work_ledger_read(item_id=<id>)` for another item a brief named, or
`work_ledger_read(compact=true)` for the board (`summary=true` past about 30
items). The conductor reads the ledger
itself, through its own identity-gated, audited and containment-judged route.

The wake does not carry the board inline. That would make the cost of one item
moving proportional to the whole goal -- on a twenty-item board, around 20 KB of
mostly-closed rows re-sent on every wake to save one tool call. Leaving the board
out also means the delivery needs no audience fence: ledger prose may enter only a
turn whose cross-surface publication is fenced for that turn's whole life, and that
fence belongs to the read route alone.

A wake that lands while the slot is already running is STEERED into that running
turn (`_steer_work_ledger_wake`) rather than declined, because its payload is small.
The steer and the fire now carry the SAME text, which the pointer is what makes
possible: a steer can be requeued, a requeue drops the running turn's fence, and the
board could therefore never ride one -- while briefs and a read pointer disclose only
item ids and statuses, the same text `irq` may already persist outside the store's
gated read path. `AutoNudgeService.notify_turn_complete` brings the busy-retry
forward to `delay=0` on turn end instead of waiting for the loop deadline, and the
per-loop wake text is held in `_pending_monitor_wake`, a `dict` keyed by loop id.
A report pulled forward while a wake is still owed adds its briefs to that text
rather than replacing it, so the delivered wake names each item that moved.

With the runtime fabric on, a refused fire that had no text is owed too, and one refused
fire is owed one turn. A report that lands while a tick reads the board cuts that
reading after the probe has counted what it read as told, so the next tick finds the
reading cut (`poll_in_flight`) and fires with no text, which a running turn refuses
because there is nothing to steer in. The refusal is on disk (`followup_ticks`), and the
end of the turn that refused it runs the loop's tick at once
(`fabric_autonudge_firing.bring_refused_fire_back`), unless a worker's push has one
armed already; the ends of later turns bring nothing forward. A person's Stop of that
turn brings it as well: Stop ends the turn, not the patrol, so what still waits on the
conductor starts a turn right after it. A tick that a turn's end or a push brought, or
that still holds the refused fire's text, reads the board before it spends that mark
(`patrol_tick_is_quiet`; an owed floor turn fires unread, as always): news fires as
always, and with nothing new it fires if the `[needs you]` list names an item, or, with
the text held, if any item is open. The patrol's turn spends the mark as it starts, also
where the board could not be read or the chat came free only after the look; a wake steered into a running turn names its own news alone, so
the mark stands and the end of that turn looks again. A board with nothing for the
conductor gets no turn, and a gateway that dies after the refusal pays at its boot
replay. Any other tick (the back-off, the deadline) spends the mark without reading, as
with the fabric off, where a refused fire that had no text waits for the deadline once
the turn ends. `test_autonudge_refused_fire_fabric.py` pins this.

The steered wake keeps the ROW the fire writes. `steer_into_running_turn` takes the
loop's `nudge_meta` (`{"cycle", "loop_id"}`) and persists the steer as a `nudge` row
with `meta.steer`, so it draws as the nudge chip and never as a bubble the person
typed; the sender names the origin, the role follows from it. A steer the turn ends
before taking is requeued with `AUTOMATION_STEER_META` on its entry: the drain
writes it as a `nudge` row too, and the entry drains alone, never merged into the
person's own queued text. Its queue card carries `meta.automationSteer` on the
`queue_push` frame and in the slot-detail queue view, so a crewmate chat
(`withQueuedAsBubbles`) does not draw the waiting wake as the person's bubble.

The wake reaches the steer through `session_deliver.deliver`, the session-side entry
point a non-human sender calls with its origin (`automation`, `cron`, `app`). The
sender never picks idle vs running or a row role: `origin_row` maps the origin to
its row, an idle slot queues a cron notification or app message as a card that the
queue drain starts at once (the drain writes the row), and a running slot gets the
steer (an automation wake) or the same queued card. A
script cron's result (`_deliver_script_result`) and a cron's `send_message` to its
origin session (`api_send_message`), both with `evict_oldest` so a full live queue
drops its oldest cron notification (never another kind of entry, retracted with a
`queue_cancel` frame; each queued cron or app card is drawn with a `queue_push`
frame, since open dashboards render queue cards from frames), and an MCP App's
`ui/message`
(`api_mcp_apps_message`) call it too, and so does a peer `session_send`
(`send_to_target`) with a `peer` origin: a `user` row on both paths, a steer only
when it asked for one and the slot is running. `send_to_target` keeps its audience
fence, cancellation shield and post-RPC re-gate around those calls. The autonudge
fire calls it too, with its own turn start as `start_turn`
(`_start_dashboard_wake_turn`, which keeps the fire's admission gate, completion
hook, background-turn budget and run kwargs): an idle slot whose queue already
holds entries drains first, so the wake never runs ahead of an older entry, and a
drain that starts a turn leaves the wake to the running-slot answer; an idle slot
with nothing to drain runs that starter,
which, once it admits the turn, writes the nudge row through
`session_deliver.write_origin_row` (the `automation` origin, plus its `monitor`
record), the same mapping a steered wake uses; a running slot declines it, and the
fire then steers a work-ledger wake or leaves the cycle to the turn's end. The starter
asks again after its last await (the crew/member mode check reads a trust record off
the loop): a Pause all, or a turn that started on the slot meanwhile (`slot.running`;
the wake itself reserves nothing), answers `BUSY`, so the cycle waits for that turn's
end and no second turn runs on the slot. That late `BUSY` is not steered. The wake's text goes out as injected context, so a picture it names reaches the model as its path: the starter runs its turn with `_text_injected`, and a requeued wake's entry carries `TEXT_INJECTED_META_KEY` for the drain.

The `monitoring/` package now has a different extension point:
`models.MonitorProbe`, a structural Protocol with no behaviour inheritance, plus
the data-only kind registry. The four source-provider adapters and the workflow
run acceptance provider conform to it. The controller still owns the concrete
default provider map, while the shadow path receives a provider explicitly.
A downstream edition adds to that map, without editing it, through
`monitoring.plugins.register_monitor_kind` (see *Adding a new monitored kind*).

That is progress, not consolidation: a kind intended for both drivers still has
to integrate with two contracts. The remaining target is one plugin shape that
both drivers consume; the acceptance fixture below proves the structured half
is provider-neutral, not that the two stacks are already one.

### Retiring `irq.Probe` is no longer gated on layer 3

Retirement was downstream of layer 3 rather than of the coalescing window the
pure decision engine gained, because that window folds successive changes to one
subject over time, which is not the mechanism the kernel path depends on. What that
path uses are the two claims named in layers 3 and 4 below: the urgency claim
both sides call `IMMEDIATE`, for a condition where waiting observes nothing
further; and the per-condition `resets_on` distinction, which decides whether a
new revision clears a condition or the condition outlives it. One fingerprint per
subject could express neither, having no per-condition identity to scope and no
severity to raise.

**The shared engine now expresses both.** `MonitorObservation` carries
`conditions`, a tuple of `MonitorCondition`, and `decide_monitor` masks, ages and
resets per condition: an `IMMEDIATE` condition bypasses the coalescing floor, and
a head change drops the revision-scoped half of the dedupe memory while the
sticky half survives. `test_monitor_conditions.py` pins both against the
behaviour `test_irq.py` and `test_irq_port_baseline.py` pin on the kernel path, each
with the differential that the same position without the claim behaves the other
way.

Two things still stand between that and deleting the extension point, and neither
is a missing behaviour. The kernel keeps its own copy of the vocabulary --
`irq.Severity` and `irq.ResetsOn`, whose two key-space characters are a persisted
encoding -- because moving it would rewrite the
kernel's own storage format for no behavioural gain; the two copies cannot drift
because `test_monitor_conditions.py` pins them member-for-member and pins the two
key-space characters. And the kernel path's plural batch assembly is a driver
change, which is the consolidation's own step. Until that step an author adding a
kernel-path kind still subclasses `irq.Probe`.

## Runtime bounds and activation evidence

`monitoring.max_runtime_secs` supplies the operator's finite runtime ceiling,
shared by MCP validation and API creation/update and applied when a budget is
written. The shipped
ceiling is seven days; setting 2592000 permits a 30-day request without changing
any stored deadline or unrelated arming default. Daily prompt maintenance uses
`interval_secs=86400`, `gate=false`, and an explicitly bounded runtime and cycle
count. Expiry is measured from the original creation timestamp across restarts.
Tool descriptors advertise the configured limit in the stdio server. Name-only
discovery on the gateway event loop skips config reads; descriptor read failures
fall back to the shipped bound without weakening invocation-time validation.
The runtime policy applies to structured budgets and legacy outer runtimes;
legacy observation metadata has unused budgets and retains only structural bounds.
The ceiling is enforced only where a budget is written: legacy and structured
creation, a legacy or structured update that supplies a budget, the API handlers
and the MCP arming tools. `_load` never rewrites a persisted budget against the
ceiling: a stored budget above the current ceiling stays exactly as stored, the
row keeps its stored `active` state and its deadline (creation time plus budget),
and the budget is validated again only when it is next written. Lowering the
ceiling therefore never deactivates a running loop, and raising it never resumes
one. Only a record the model cannot parse is quarantined, which includes a
structured budget above the absolute `MonitorBudgets` maximum (2592000). A
create or update carrying a budget rejected by the current policy returns an
audited HTTP 400 with the valid range; an update that omits the budget keeps the
stored one and is not re-checked. API creation caps the shipped runtime default
to the ceiling and bound-checks only a budget the caller supplied.
Explicit stops remain available.
Quarantine remains inspectable even below the ordinary four-hour default.

`monitoring.require_system_cli` (boolean, default `false`) decides which `gh`,
`glab` and `az` a monitor may run (`_RELAXABLE_MONITOR_CLIS`, the three the maintainer's
decision names); every other monitor CLI keeps the strict rule. It feeds the one decision
`monitoring.provider_cli.monitors_require_system_cli`, which
`resolve_provider_cli` and `resolve_monitor_gh` (the GitHub pull
request and workflow-run providers, and the prompt loop's pull request fetcher
`probes/gh_pr.py`) both read on every `gh`, `glab` or `az` probe. A `monitoring` section that is not an
object is kept as degraded (`config/validation.py` `_FAIL_CLOSED_PATHS`) and
answers on. Off, a monitor runs
the binary the gateway user could run in a terminal; on, or with
`KIROCREW_PROVIDER_BIN_STRICT=1`, only a root-owned, symlink-free one. It has no
Settings control: `kirocrew config set monitoring.require_system_cli true` sets it
(a hand edit of `config.json` waits for the owner's review like any other), and the
Advanced page shows it read-only. The rule and its accepted risk are in [security](security.md).

`monitoring.budget_notice_pct` (0, the default, is off; 1 to 99 turns it on, and
any other value reads as 0 through `coerce_budget_notice_pct`) lets a structured
watch's wake name its spend before a budget stops it. `budget_notice_pct()` reads
only the live config snapshot, on every wake, so no restart is needed. When the
agent turns, tokens or runtime have reached that share,
`decision.monitor_budget_note` builds one `Budget:` line with each bound's used and
total (the runtime as time left, the tokens as `at least` when a turn's usage went
unreported, or as `not reported` when no turn reported any), and
`format_monitor_wake` places it above the next action. Below the share, or with
the setting off, the envelope is unchanged. The line format is in
[injected-messages](../common/injected-messages.md).

`_timer` stops a prompt loop on a spent runtime budget only when it wakes, so
`_arm_from_deadline` wakes it just after (`_BUDGET_WAKE_SLACK_SECS`) a budget that
runs out before the next deadline, not an interval later; the slack keeps a timer
that asyncio runs a clock tick early from firing a turn. A work-ledger watch with
open items is extended at that wake (below) rather than stopped, as at a deadline.
Three arms keep the deadline. A structured monitor's budget is enforced by its controller after a
probe, not by `_timer`. A person-wait hold is stopped by no bound while it holds.
A budget already spent at the arm is left to the deadline because an app
reconciler revives a stopped loop every few seconds without restarting its budget,
and an immediate wake would stop it, and notify, on every pass; so a budget that
runs out during a user turn in the slot, or while the gateway is down, still waits
for the deadline.

The cycle cap is also enforced only when `_timer` wakes, so an arm that follows a
turn wakes a prompt loop whose cap is spent within `_CAP_STOP_GRACE_SECS` (two
minutes) and keeps its deadline: the turn-end re-arm (`notify_turn_complete`,
directly or deferred past a fire window, which also carries an approval answered
inside that window) and a channel loop's own re-arm after its inline turn. Not at
once, because Research Lab uses the cap as its planned cycle count and ends its own
loop a few seconds after the last cycle; a stop that beat it would post a cycle-cap
notice on every normal finish. A budget spent at a post-turn arm still waits (that
residual is kept); the cap's grace is safe there because a post-turn arm is never a
revival, so a revived capped loop takes the grace once per turn in its slot, not
once per reconciler pass. Every other arm keeps the deadline, for the reason a spent
budget does: a revival through `update()` (an app reconciler re-arms a cap-stopped
loop without zeroing its count), a settings update, `start()` after a restart, a
rollback re-arm and a reconciler rescue; one of these inside the grace replaces it
with the deadline. A structured monitor and a person-wait hold keep it too. A capped
work-ledger watch with open items is extended at that wake and re-armed toward its
unchanged deadline; one whose open items all wait on a person holds there, which
moves its deadline one interval past the wake.

With the runtime fabric on, a failing work-ledger patrol backs off instead of standing
down. When `tick_bounds._tick_bounds`
finds five failed cycles in a row (`_CONSECUTIVE_FAILURE_STANDDOWN_AFTER`) on an
active loop that observes a work ledger (`_observes_work_ledger`) whose board has an
open item at that tick (`_ledger_has_open_items`),
`fabric_autonudge_firing.ledger_backoff` keeps the loop
active, with no `expired` emit and no `stopped_reason`, and defers the wake by the
loop's interval doubled per failure past the bound, at most an hour
(`LEDGER_BACKOFF_MAX_SECS`). The deferral moves the loop's deadline
(`next_due_ts`) to the deferred wake, persisted and announced with an `updated`
frame, so the dashboard shows the countdown and keeps Fire now live. One wake per failure count is deferred
(`_ledger_backoff_paid`); the next tick fires a cycle, which the gate never answers
idle while the streak is above zero. The streak is read again after the board, so a turn
that lands meanwhile ends the back-off. The first deferral of a streak emits
`backing_off`, and the gateway sends one bell note on the monitor channel
(i18n id `patrol_backing_off`) saying the patrol keeps trying and when. While the
entry exists, a worker's pull-forward (`fire_now(defer_if_firing=True)`, the crew-log
wake) is refused with 409 and logged at DEBUG by its caller, so reports wait for the
back-off's own tick, which reads all of them; a person's Fire now still runs a cycle
at once, defers nothing and sends no notice (the streak's next deferral sends it). So with the Runtime Fabric preview on, during a back-off after failed cycles a
worker's pushed report (its `blocked`, `question` or `done` included) does not fire the
loop early, as the prompt wake on a worker report does otherwise: the first try after
the back-off delivers every report made meanwhile, because a report's wake is noted
only when a tick's probe reads it (`ledger_wake.note_wake`), and the back-off's
deferral returns before the probe gate. A landed cycle clears the streak and the entry (`notify_cycle_landed`), and
so do a revival and a remove or replacement (`remove_sync`). The entry is in memory
only: after a restart a streak still at or over the bound waits one more back-off at
its next tick, without standing down. A loop without that watch, a board with no open
item, a person's stop, the approval stall, the cycle cap and the runtime budget are
unchanged. The start-failure stand-down does not back off. With the runtime fabric off
(`edition_locks.runtime_fabric_on`), `_ledger_backoff` answers before it reads or writes
the entry, so the patrol stands down at the bound as on main, and a worker's push after
a person's press re-arms the tick as on main instead of leaving the press armed.

A prompt-path work-ledger watch is the one loop whose own bounds do not end it
while its subject is live. When `_timer` finds the cycle cap or the runtime
budget spent on a running loop that observes a work ledger
(`_observes_work_ledger`) and that ledger still holds a non-terminal item
(`probes.work_ledger.has_open_items`, positive evidence only: an unreadable
ledger answers no), it raises the spent bound server-side instead of
deactivating -- `max_cycles` to the count plus a quarter of the cap (at least
10), `max_runtime_secs` to the loop's age plus a quarter of the budget (at least
one hour), clamped to the ceiling -- logs it at WARNING and re-arms. The loop
then ends only through a user or agent stop, or when every item is closed: once
the conductor's session owns no current or queued work
(`session_activity.session_work_pending`), the probe raises a `TERMINAL` keyed
`all-accepted` or `all-closed`, and a dashboard loop settles with no turn, since
the conductor sent its final report in the turn that closed the last item. A
channel conductor (Slack, Discord) keeps the earlier shape: one wake saying every
item is closed (deduped by a digest of the closed board), the watch stays armed,
and the conductor stops it with `autonudge_stop`, because the liveness resolver
reads dashboard slots only and a channel terminal settles through an owed turn. While that turn runs the tick is quiet, so a next item opened in it
keeps the watch. A next round dispatched later is re-armed by its bind
(`conductor_patrol.ensure_patrol`) or the conductor's own `monitor_start`. Only a
`watch="work-ledger"` loop has this probe, and only `monitor_start`,
`monitor_update` and the default patrol set that watch (`POST /api/autonudge`
takes no `watch`), so a loop a person armed and no agent re-aimed at the
ledger is never ended this way. The runaway backstop is the same
`monitoring.max_runtime_secs` ceiling, measured as the ledger's quiet time: the
age of its newest item event (`probes/work_ledger.py` `last_activity_ts`), never
more than the loop's age from `created_ts`, and the loop's age when no event
stamp reads. Past it nothing is extended, the bound stops the loop as before,
and the refusal is logged at WARNING. A runtime budget already at the ceiling
cannot be raised, so `_reanchor_budget` moves `created_ts` forward to the last
activity, stored like the person-wait release; the budget then runs out one
ceiling after the ledger last moved. The age is read from `created_ts` once per
process (on the first read after a load) and advances on the awake clock
(`platform_compat.awake_now()`) from there, so a wall-clock step while the
gateway runs neither spends a loop's runtime budget nor gives it back. A
writer of `created_ts` in the running gateway moves that reading with it
instead of having it read again: a new loop and a resume of a spent budget
start it at zero, and a released approval or person-wait hold hands back the
span it held, measured on the awake clock from the hold's start, while
`created_ts` moves by the wall-clock span, which is what a restart reads. A
step before or during a hold therefore changes the budget only across a
restart.
`test_autonudge_budget.py::test_a_released_hold_hands_back_the_time_it_really_held`
pins the hold cases. The
budget is awake time while the gateway runs: `awake_now()` is
`time.monotonic()` on Linux and macOS, which stops while the host is suspended,
and the unbiased interrupt time on Windows, whose `time.monotonic()` counts a
suspend, so a suspend spends none of the budget on any of the three. Time
before a restart is read back from the stored `created_ts` on the wall clock,
so a suspend or a step that came before a restart counts in full.
`test_autonudge_budget.py::test_a_suspend_spends_no_runtime_budget_until_a_restart`
pins both readings.

A work-ledger watch also HOLDS while every open item waits on a person: each is
`blocked` or `question` with the worker's `reason` `approval` or `needs_human`
(and no such item's worker session is gone), or is a `human_approval` bar with no
worker step left -- its worker reported `done`, or no worker was bound or reported,
and no `pass` or `fail` verdict is recorded
(`probes.work_ledger._awaits_approval_answer`; the person answers it, so its
worker's session does not matter) -- each carries the conductor's current `ask`
record (`probes.work_ledger.person_wait_asked`: no report after its newest `ask`
event, read only once the fingerprint matches, so a question the conductor has
not relayed keeps the patrol running and a `decide` or `close`, which clear the
record, releases it), and the ledger's fingerprint
(`probes.work_ledger.person_wait_fingerprint`, which is
`worker_report_revision` -- the same worker-report digest the quiet floor reads,
so nothing the conductor writes moves it) equals `ledger_seen_fp`, the one read at the tick
that delivered the loop's last turn. `_holds_for_person_wait` checks this in
`_timer` ahead of the cycle cap and the runtime budget, so a held tick fires
nothing, reaches no probe gate or quiet floor, and is neither extended nor
stopped; it re-arms at the loop's interval and sets `waiting_on_person` (with
`waiting_on_person_at`), which `monitor_inspect`, the REST row and the
`autonudge_state` frame carry. Every held tick sends that frame after its re-arm,
so the dashboard never keeps a passed deadline and reads the held loop as due
(which would disable Nudge now). A worker's report changes the fingerprint and
releases it on the next tick, and so does a conductor `decide` or `close` (both clear the `ask` record); its other writes (`goal`, `verdict`, `ask`) do not; a manual fire clears `ledger_seen_fp` so it
is never held; a loop already held for an unanswered approval is left to that
hold. On release the held time is added to `created_ts`, as the approval hold
does, so it spends neither the runtime budget nor the backstop. That exemption
is on purpose and matches the approval hold: a held loop fires nothing, so a
patrol whose people never answer stays a paused row that costs one ledger read
per interval, never a runaway. Doubt fires: an unreadable ledger or a fresh loop
never holds.

An unanswered tool approval HOLDS a prompt loop rather than stopping it: it
stays active, fires nothing and spends neither bound, and it resumes on its own
once a person answers an approval, types into the dashboard session or presses
fire, or a new dashboard turn starts in the session, whoever sent it
(`_turn_open`, unarmed: that turn's end re-arms the loop)
(`release_approval_hold`). A Slack or Discord message on a channel-bound
slot does not release it; one sent into a dashboard slot linked to that
channel runs through `_run_chat`, so its turn does. `monitor_inspect` reports the hold as
`paused_for_approval` on the loop reading. A held gated loop is not blind: when
it names one pull request, each held tick reads it (`subject_reads.hold_tick`,
one `gh pr view`, no model turn) and re-arms one read interval out, so the
reconciler rescues such a held loop whose timer died like any other. Any other
held loop, ungated or naming none, reads nothing: its held tick re-arms
nothing, a turn's end arms it toward its deadline, and the reconciler skips it.
A pull request that merged or closed during a gated loop's hold settles the
loop as `monitor_terminal`, records the outcome on its monitor and sends the
expiry notice. An ungated loop is never settled by a held read, because
`gate=False` promises a terminal reading never ends it. A held loop settles
there on any surface, because a held loop delivers no turn to carry the news.
Outside a hold, a gated loop whose pull request merged or closed owes the
session one final turn (`MonitorState.terminal_pending`, its opening line
`terminal_note`, rendered by `terminal_wake_line`) on every surface, and settles
once that turn is delivered; `monitor_update` on a loop that ended this way is
refused (`_finished_watch`).

A tool's “requested” response proves receipt only. The gateway's applied notice
and a subsequent `monitor_inspect` prove activation. For crew/member sessions,
self-arm provenance is positive: the directive consumer vouches for a
`monitor_start`, `monitor_watch` or `monitor_update` only when the turn carries a
mark its dispatcher set, either the authenticated-human origin
(`_directive_user_origin`) or the delivered wake of a loop bound to this slot
(`_directive_self_wake`). A turn's `user` actor is a fallback for attribution and
never authority, so a dispatcher that names no producer grants nothing: cron, app,
native sub-agent, peer-session, restored and untagged dispatcher turns keep the
outside-arm 409. The human-origin mark rides a steer until it is consumed or
requeued, so a person's steer that the turn ends before consuming drains with it.
Successful arms use the existing self-arm trust record and SEL events; no
gateway-patrol trust kind exists. Unmatched directive delivery
produces an application-failure notice appended to the tool's own result text; its
agent instruction names `monitor_inspect` only for the monitor tools and stays
tool-neutral for every other directive tool, as does the turn-end notice for a parked
record no call claimed. A delivered maintenance wake may outlive
a user's Stop, including the prompt-loop path that removes its row, so the wake
carries its loop id and an arm it issues is refused when that row is gone or
was stopped by a person (a retained `USER_STOP`, a manual pause); a row that is
active or that its own cycle cap or runtime budget deactivated admits the arm.
The wake cannot revive a stopped loop except one its own bound deactivated, by
raising that bound. Existing update, stop, terminal and repair-budget rules
still apply.

## A monitor is a field, not a system

A reader who knows the code arrives expecting a monitor subsystem sitting beside
the nudge loop. There is no such thing. A monitor is a **nullable field on a
nudge loop**: `NudgeLoop` is one dataclass carrying `monitor: MonitorState | None`
alongside `gate: bool`.

`gate` is the discriminator, and the `monitor` field's own comment states the
rule: `gate=True` records belong to the prompt path, and controller-owned records
carry state with `gate=False`. So one class takes three shapes:

| `monitor` | `gate` | Shape |
|---|---|---|
| absent | either | a plain prompt loop with no probe state |
| present | `True` | an observation-gated prompt loop |
| present | `False` | a controller-owned structured monitor |

`is_structured_monitor_loop` selects the third by testing that `monitor` is
present and `gate` is false, and it is the guard that keeps the populations
apart everywhere they meet: the dashboard handlers, the session directive
application path, and the Slack gateway all branch on it.

The first shape still reads its subject between cycles, without becoming the
other two. A plain prompt loop with `gate=False` that names one pull request
sleeps in read-interval chunks (`subject_reads.sleep_until_cycle`) and reads
the pull request's state between them. A head that newly conflicts with its
base ends the sleep early, once per head, and the cycle runs through the normal
ladder. A cycle a busy session refuses leaves that wake owed, so the next sleep
ends again at its first read of the same conflict; a delivered cycle answers it,
and so, for the next sleep, does a tick cancelled before its fire.
`BEHIND` does not wake it: where protection requires an up-to-date head,
every sync is behind again at the next base commit. That is the read's only effect: it never suppresses a cycle and never
acts on a terminal reading, which remains the opt-out's promise. It keeps no
`MonitorState`, because a monitor on an ungated row would make it the third
shape; its fingerprint and any wake it still owes live in memory, so a restart
wakes a standing conflict once more.

What follows for this spec is that the substrate is not a new subsystem to build
beside the loop. It is a change to what that one field holds and to which
readers may look inside it.

### A plain dashboard loop runs on the quiet-time schedule

With `channel_servers.loops_on_schedule` on (off by default; Settings > Developer > Feature
previews; read as the gateway started, `dev_switches_at_start.started_on`), a plain prompt loop
(no `monitor`, `gate=False`, no judge, no watch, no default patrol) on a
dashboard tab whose transcript is saved runs on the quiet-time schedule while it runs, not on
the timers above: `AutoNudgeService.add` sends it there (`autonudge_service/schedule_bridge.route`),
as a loop job (`scheduling/loops.py`, the "Loop jobs" bullet of `channel-host.md`), and every
reader and writer of the service answers for it (the `schedule_bridge` row of
`learn-cron-dashboard.md`). Its right is who armed it: the popover's Start, the owner's route,
follows the chat's mode; `monitor_start` takes the right of its turn,
read when the directive reaches the authorizer (`wake_rights.setter_follows`: the chat's mode,
a listed sender's own right, or none); a workflow's `ctx.nudge` takes whether its run's start
still follows the chat (`RunLaunch.follows_now`). Each is asked again once the grant is
signed, and a right lost meanwhile stores the loop with none. The quiet time is clamped to
15 s to 86400 s, as the timers' own arm and edit clamp it. One loop per chat holds across
both engines, for the old engine's prompt and structured arms too
(`schedule_bridge.occupant`): a loop job holds the chat, and a row this build hides holds
none and goes in the next arm's save. At start, each running
plain dashboard loop of `autonudge.json` with a saved transcript is carried there, with its
id, text, quiet time, caps, count, start and deadline; its row stays, stopped
`moved_to_schedule`, which an older build shows as paused and this build reads around; it
goes when its job is removed. The row's stop shares the job's id, so the carry tells the service's watchers the job last (`ScheduleBridge.carry`): an open dashboard shows the carried loop running, not Paused; a job that ended or went meanwhile gets no running frame. A carried loop keeps `self_armed` only when its trust record
confirms it, as the old fire reads both. A row a person, a fire or a bound watch changes while it is
copied keeps that change and stays (the copy goes, the row's trust record with it stays), and
a loop waking at start moves at the next one. A row whose stop did not land wakes nothing
beside its job (`carried_own`); the next start stops it, and copies nothing of it over the
job unless it ran or was edited again since it was carried (`LoopRow.legacy_mark`, so a
Resume on an older build gives the job that build's count, zero included, once: the copy
writes the row's new mark in the same write). Clearing such a
loop, or closing its tab, removes the row first. A loop job's removal revokes its self-arm
record, as the old engine's removal does. A loop its stop file ended resumes once the file is
gone. The approval-hold, release and turn hooks (`timers.py`) read the slot's own shown loop (`schedule_bridge.own_by_slot`), so a moved or replaced row never shadows its job. `monitor_armed.py` (the prepare-pr skill) reads the loop jobs as well as `autonudge.json`. A
channel loop, a gated, judged, watched or patrol loop, a tab with no saved transcript, and
every arm while schedules are off stay on the timers above. With the switch off, every new arm
stays on the timers with the rights it has there, and a start carries nothing; it only
finishes a row carried already whose stop did not land. A loop job already on the schedule
runs, shows and edits there until it ends or is cleared, with the right it was armed with, and
still holds its chat's one loop: a new arm in that chat replaces it on the timers or, create-only,
is refused. Tests: `test/test_quiet_loops_switch.py` (on) and
`test/test_quiet_loops_switch_off.py` (off, and on to off to on across restarts).

## The seven layers

A monitoring loop is seven concerns, and each one has exactly one owner. The
value of the split is that six of them never learn what is being watched.

### 1. Subject

A subject is the external thing being watched. It is typed per kind and returns
a stable identity; two ticks naming the same thing must produce the same
identity, because identity is what state is filed under.

Kinds are registered as **data**, not as a branch. A new kind must not require
editing a dispatch function, because a dispatch branch is where every future
kind accumulates its special case. The structured path now has that registry;
the `irq` path's single-branch `build(kind)` is the thing consolidation still
replaces.

A subject is one addressable thing. A pipeline of several pull requests is not a
subject; it is several subjects sharing a watch.

A structured watch shares itself with other subjects in exactly one way today: a
`github_pull_request` watch may name up to three other pull requests it waits on
(`also_wake_on`, see *Extra wake subjects* below). The watch keeps its one
`target`, which alone decides its completion; the extras only wake it.

### 2. Probe

The probe turns subjects into observations. Its signature is **plural from day
one**:

```
probe(subjects, budget) -> Mapping[SubjectId, ProbeResult]
```

`ProbeResult` carries the observations, the subject's current revision, whether
the read was complete, and a classified error or `None`.

This is the single most consequential contract in this spec. A per-subject probe
interface cannot be batched later without changing every implementation and
every caller, and batching is not a micro-optimization here: fifty subjects read
one at a time is roughly 150 process invocations against one query.

**Status: the GitHub pull-request probe batches, and one caller passes more than
one subject: a GitHub watch with `also_wake_on` extras.** `GitHubPullRequestProvider.probe` spends one GraphQL document per
evidence kind per chunk of at most 25 subjects, so a tick of any size up to that
bound costs three requests instead of three per subject, and each further chunk
adds three. A read the GraphQL point budget REFUSES costs more than that, because
the fallback below is per subject rather than per chunk. It carries the (host,
credential) rule as a check rather than as a grouping pass: the credential is the
call's own argument, and a chunk is refused if it names two hosts. The
other four adapters still loop internally and declare so in their own docstrings.
`MonitorController.tick` hands the provider the watch's target and its open
extras in one call, so an extra usually adds no request: it rides every document
of that batch, as any subject does. What is missing is above the probe, not inside
it: the in-session driver arms one
`asyncio` task per loop in `autonudge_service/timers.py`, so a tick structurally sees one
monitor, and the kernel path's `irq.poll` (called from `autonudge_service/gate.py`)
runs one subject per call through `irq.Probe.observe`, which is singular. A batch therefore has no assembler; that
is a driver change, and it belongs with the consolidation rather than with the
probe.

#### Two API budgets, not one

GitHub meters GraphQL in points and REST in requests, and the two budgets are
SEPARATE. A probe bound to one bucket therefore learns nothing whenever that
bucket is spent, while the other bucket is untouched and answering — a healthy
subject reported as a provider outage. The
GitHub pull-request adapter answers a **rate limit, and only a rate limit**, by
re-reading the subject on the other bucket:

| Fact | GraphQL | REST fallback |
| --- | --- | --- |
| lifecycle, draft, head, mergeability | primary document | `repos/{o}/{r}/pulls/{n}` |
| review decision | `reviewDecision` | none — reported `unknown` |
| commit statuses | rollup `StatusContext` | `commits/{sha}/status` |
| check runs | rollup `CheckRun` | none — see below |
| review threads | `reviewThreads` | none — count reported incomplete |

Two bounds make this safe rather than merely more available:

- **A degraded observation cannot be a ready one.** What REST cannot express is
  reported as INCOMPLETE evidence, never guessed at, and
  `classify_pull_request_facts` answers incomplete checks, incomplete threads and
  an unknown review decision with `PENDING`. So the fallback can still wake a
  session on a red board and can never call a subject review-ready on half of
  one.
- **Check runs are deliberately not read on REST.** REST names no workflow for a
  check run, while the rollup builds a check run's identity as
  `"<workflow> / <name>"`, so a check run read there would carry a different
  identity for the same check and the watch would report one failure twice, once
  per transport. A commit status carries `context`, which IS its GraphQL
  identity, so the status half is exactly the half readable without that drift.

A subject the fallback cannot read either KEEPS the rate limit it was already
charged, so the second diagnosis can never substitute a terminal kind for a
retryable one. That is what makes the fallback never worse than no fallback.

Without a sign-in GitHub answers 60 REST requests an hour and no GraphQL one, and its
refusal is a rate limit that says "Authenticated requests get a higher rate limit". Both
GitHub monitors keep it as a retryable rate limit, so a public pull request is still read
on REST, and give it the reason `provider_authentication`
(`github_provider_errors.cli_failure`), which names what to repair while the watch retries.

Rules:

- A probe that *can* batch **must**. A probe that genuinely cannot implements the
  plural signature and loops internally, so the caller never encodes the
  difference.
- One query per (host, credential) per tick. Subjects sharing a credential share
  the query. An adapter satisfies this with a CHECK, not with a grouping pass: a
  pass that sorts subjects into per-host queries is machinery for a case its own
  target gate cannot construct, so it would ship unexercised, while a check is
  exercised on every call and fails closed the day a second host is accepted. A
  read whose failures are separate is a separate query: the GitHub
  adapter keeps its load-bearing primary read apart from its two supplemental
  ones, because a document that selects the check rollup hands its lifecycle
  facts to a missing Checks permission.
- A partial failure degrades only the subjects it covers. One unreadable subject
  must not fail the batch.
- A refusal that names a spent BUDGET rather than a fault is retried on any other
  budget the provider meters separately, before it is charged. Every other failure
  is charged as it was: a missing subject is missing on both buckets and a rejected
  credential is rejected on both, so a second transport only makes those slower to
  report.
- Every error is classified before it leaves this layer. An unclassified failure
  is `unknown` and counts as not passing.

#### When a subject ended, beside the facts

`PullRequestProbeResult.ended_at` and `GitHubWorkflowRunProbeResult.completed_at`
carry the provider's own merged, closed or completed time (`provider_timestamp`
rewrites it in UTC ISO 8601 through `agent_sdk.background_tasks.iso_time`, its
fraction kept; "" while open or when the provider gives none, as Bitbucket does). They are not in `canonical`, so no fingerprint and no
running monitor's comparison changes. Only `kirocrew-watch` reads them, for an
event's `timestamp` ([mcp](../../architecture/mcp.md)).

#### One read, many previous readings

`build_pull_request_probe_result` works out the parts a previous reading decides (the
head change, the `checks_settled` and `person_comment` edges, the `checks_settled_head`
latch and the fingerprint over it) in one step, `_observe`. `with_previous_reading`
runs that same step on a result built with no previous reading, so `kirocrew-watch`
can share one read among subscriptions that each compare it with their own last
reading and get what a read handed that reading would give.
`previous_reading_view` keeps only the facts those comparisons read, and
`previous_reading` turns them back into a previous reading. `observation_wire.py`
writes the observation as JSON without its text and reads it back; the monitor
loop does not use either.

### 3. Observation

An observation is a named entry, and the kernel type is now the one this layer
asks for. `irq.py` carries it as:

```
Observation(key, severity, brief="", resets_on=ResetsOn.REVISION)
```

with `Severity` carrying `WAKE`, `TERMINAL` and `IMMEDIATE`. `PrWatchProbe` in
`probes/gh_pr.py` constructs these.

Each name describes the condition, not the implementation: `resets_on` says what
clears an entry rather than which bookkeeping bucket it falls in, and `IMMEDIATE`
is an urgency claim rather than an interrupt term.

`resets_on` is an enum rather than a renamed boolean, because the field answers
*what clears this* and a boolean can only answer *yes or no*: read as a flag,
`resets_on=False` would have to mean "does not reset on -- nothing", the opposite
of what `NEVER` says. The kernel already stored the distinction as one of two
named key spaces, so a two-member enum is also what makes the in-memory type and
the persisted encoding the same shape.

`brief` stays ahead of `resets_on` positionally. Both fields have defaults, so nothing is gained by moving
`resets_on` forward, and reordering would silently redirect every existing
three-positional call rather than fail at it.

- **`key`** is a semantic string, stable across ticks, never a hash. `conflict`,
  `red:<check>`, `ready`, `comment:<id>` -- the vocabulary `PrWatchProbe` emits. A
  hash cannot be deduplicated per condition, cannot be coalesced with a sibling,
  and cannot be re-asserted, because nothing can tell whether two hashes describe
  the same condition.
- **`severity`** is `WAKE` (foldable into a coalesced wake), `TERMINAL` (an end
  state: deliver and retire the watch), or `IMMEDIATE` (bypasses the coalescing
  delay but not the budget, for a condition where waiting observes nothing
  further -- a conflicted pull request dispatches no checks, so a pending count
  never drains).
- **`resets_on`** is `ResetsOn.REVISION` when a new revision clears the condition,
  or `ResetsOn.NEVER` when it belongs to the subject rather than the revision. A
  comment survives a force-push; a failing check does not. The kernel stores a
  `REVISION` key in its epoch space and a `NEVER` key in its sticky one, so an
  epoch reset drops the first and keeps the second.
- **`brief`** is operator-facing text, delivered only if the entry wakes someone.

A subject's fingerprint, where one is still needed, is **not yet** derived from
the entries. `monitoring/pull_request.py` derives both the conditions and the
fingerprint from one canonical fact object, so the two cannot disagree about what
the subject looks like, but they are two reducers over that object rather than one
chain. Deriving the fingerprint from the conditions would drop the subject
identity axis the fingerprint also carries -- head revision, state, target -- and
would move `last_wake_fingerprint`, which the dashboard reads and the driver uses
as a claim token across a wake. That belongs with the retirement step, not here.

The structured engine's own copy of this layer is in `monitoring/models.py`:

```
MonitorCondition(key, severity=WAKE, brief="", resets_on=REVISION)
```

with `MonitorSeverity` carrying `WAKE`, `TERMINAL` and `IMMEDIATE`, and
`MonitorResetsOn` carrying `REVISION` and `NEVER`. `MonitorObservation` carries a
tuple of them, and an observation with none is read as one revision-scoped
condition keyed by its fingerprint, so a probe that names no conditions is a legal
shape rather than a migration debt. `TERMINAL` is part of the vocabulary and no
branch reads it: the structured engine takes terminality from
`MonitorObservationStatus`, which is a subject-level classification.

The engine stores each condition under a dedupe key carrying one of two key-space
characters, the same two the kernel uses, so a head change drops the
revision-scoped half without asking a probe what any stored key meant.

### 4. Decision

A pure function. No IO, no subprocess, no reading the clock -- the clock arrives
as a value:

```
decide(entries, prior_state, budgets, now) -> Verdict
```

`Verdict` is `Quiet`, `Wake(entries, brief)`, `Terminal(entries)`, or
`Stop(reason)`.

This layer knows nothing about pull requests, hosts, or agents. That is
verifiable rather than aspirational: `decide_monitor` in `monitoring/decision.py`
names no host and reaches no IO, and its clock arrives as the `now` parameter. It
imports only `hashlib`, `json`, the monitoring models,
`monitoring.also_wake.also_wake_waiting` (whether an extra still holds the stall
streak at zero; the module is IO-free too),
`monitoring.github_provider_errors.is_unattempted_probe` (the shared "this skip made
no API call" predicate) and `metrics.monitor_loops`, whose
`record_monitor_decision` counts each verdict by decision and kind as an in-memory
add that swallows its own failures. `test_monitor_decision.py`
exercises it with no network and no filesystem, and that property is what makes it
the skeleton the rest is merged into.

Evaluation order is part of the contract, because the order is what makes it
fail safe:

1. **Terminal** short-circuits everything. A merged subject is not triaged as a
   failure.
2. **Budget** exhaustion yields `Stop`. Checked before classification so an
   expensive classification cannot be what exhausts the budget.
3. **Per-key dedupe** against the re-alert window.
4. **Coalescing window**.
5. **Floor**.

### Opt-in terminal wake

A pull-request watch normally reaches its end turn-free: a merge classifies to
`SUCCESS`/`pull_request_merged` and `decide_monitor` returns `STOP_SUCCESS`, a
close to `BLOCKED`/`pull_request_closed` and `STOP_BLOCKED`, and the owner is
told only by the terminal notice (`_notify_nudge_expired`): a passive feed note
with no bell for a merge, a note at the `system.monitor` channel's priority for a
close (see [app-notifications](app-notifications.md)). A watch that ends as
`provider_setup`, `provider_authentication`, `provider_authorization` or `provider_not_found`
(a read no retry can fix) also leaves the notice's words, without the address, as one line in its chat, when
that chat is open on the dashboard with its rows loaded. It waits, unsaved, until no reply runs
there. If the gateway or the watch is restarted meanwhile, only the notice has it. Only a GitHub
or GitLab watch leaves it, and none set from Slack or Discord, or on MCP events. The session that
armed the watch gets no turn, even though the merge is often the event an agent
is waiting for.

`monitor_watch` also takes an optional `deliver: "events"`. With
`mcp_gateway.event_subscriptions.enabled` on, the applier subscribes the calling chat to
a GitHub pull request on the gateway's `kirocrew-watch` instead of arming a monitor loop
(`session_directive_apply_monitor._monitor_watch_events`, after the same arm
authorization, `autonudge_authz.authorize_arm`, the retained-stop rule and the critical
audit). The row is a watch row (`events.api.SOURCE_WATCH`) that keeps the watch's own
`MonitorState`, and `events.pr_watch` applies the rules of this page to it (the row side is
`events/mcp_watch_rows.py`, mixed into `McpSource`): each page
`kirocrew-watch` sends is a tick, and `decide_monitor` reads the event's typed
observation. What a tick, a dispatch, a completion and a stop do to the `MonitorState`
is `monitoring/transitions.py`, the one set of pure functions the monitor loop
(`apply_monitor_probe`, `record_monitor_dispatched`, the completion and
completion-evidence writers), the shadow path (`run_shadow_probe`) and `pr_watch` all
call, so a rule changed there reaches all three. A read `kirocrew-watch`'s own cooldown
skipped (`data.reason: rate_limited`) is recorded as the shared cooldown's skip and
charges nothing. The stop notice is `_notify_nudge_expired`'s. A quiet page ticks once
`cadence_secs` passed. What `pr_watch` keeps of its own: the page, the flight record of
the wake (its turn, the chat's billed totals at its start, so the end charges that turn
only), the cut condition list, an empty recorded reading (the event carries the public
facts, not the canonical one), a completion deadline owed from the wake rather than
from its dispatch, a read error of the checks or reviews arriving as a failed poll
rather than a pending reading, and an unanswered approval known in memory only
(`dashboard/mcp_watch_turns.approval_stalled`, told where a monitor loop is told, kept
only while a watch wake's turn runs in that slot, and cleared where a person's answer
or steer releases a loop's hold).
The row subscribes with `start: "current"`, so the first poll, made after the arm
audit and the policy check, carries the pull request's current state and the cursor of
that same read: a pull request already red, ready, merged or closed is decided on it, as
a monitor's first probe is. A first page that finishes the watch is answered as a
finished watch (`finished` in the answer), not a refused arm, and a provider error is
counted against the watch from its first poll on. The wake text is redacted once and the
same copy is kept on the row and in the watch's state. The same arming again is one
watch; the same pull request and interval with other settings is refused
(`settings_differ`). A wake's turn is known by the wake's own inbox id: only the turn
that took it settles it, and a head change or a one-tick edge not yet decided on
survives a later page. The runtime budget reads awake time, as the loop's does, and
runs before the first read too. Its anchor is taken at arming (`pr_watch.ARMED`, kept in
the new row's state, as `restart_runtime_clock` anchors a new loop), so a host suspend
before the first poll spends none of it; the same arming again keeps the live row's state
and its clock, and a refused one stores nothing. After a restart the stamp is another
process's and is ignored: the first read takes the anchor from the wall clock, as before. The wake is the `[Monitor wake]` envelope (`format_monitor_wake`) from the
event's facts. The wake turn's start and end come from one dashboard turn observer
(`dashboard/mcp_watch_turns.py`, keyed on the wake's inbox delivery id: a turn that
took several rows' events is the turn of the one watch whose wake in flight it names)
and are stored on the row, so the turn and token budgets hold across a restart. A turn
fact not yet stored (a start or end told while no source was bound, as during an MCP
sharing restart, or a failed write) is kept in memory and stored by one `flush`: when a
source is bound, awaited before it starts, so its watches poll and judge a deadline
only after; when any turn starts or ends; and on a bounded retry (`RETRY_SECS`), so an
idle chat loses nothing. Each turn's facts have one writer at a time, so two flushes
store an end once, and the flush a bind runs waits for a turn an older source is still
storing. A closed source answers a turn fact with `SourceClosed`, not a no, so the fact
is kept for the next source; a no means only that the row has no such wake in flight. A slot nothing has billed into yet charges from zero. A wake whose
turn never
reports stops the watch at `MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS` from the wake, as
`completion_evidence_unavailable`. An observation with `conditions_complete: false` is
not known: its tick drops no window or mask of a condition it does not name. Every
argument and default is the one without `deliver`, except `also_wake_on`, which is
refused: `kirocrew-watch` fails the whole poll when an extra cannot be read, which would
count against the watch (decision 2026-11-24). Wakes stay untrusted. The switch off is a
refusal, and without `deliver` nothing here changes. See
[mcp](../../architecture/mcp.md), "Started by the gateway".

`monitor_start` takes the same opt-in `deliver: "events"` for a gated watch of ONE GitHub
pull request (`events/pr_watch_gated.py`): a watch row whose state says `policy: "gated"`
and `tool: "kirocrew-core/monitor_start"`, holding the loop's own fields (message, judge
brief, cycle cap, runtime budget, the judge's cursors, streak, verdicts and baseline) beside
its `MonitorState`. It is refused with `gate: false`, `watch` or `banner` (the chat shows the
wake, not a banner), without a single GitHub pull request, for a message or brief that names a
session (the row reads only its pull request), and where MCP event subscriptions are off. The
applier redacts the message and the brief before it infers the subject and stores them, as
the loop's arm does, and refuses a message over 7,488 characters after redaction, so the
header and the message fit the reader's 8,000-character wake whole. The subject
is the loop's (`infer_subject`), a bare `PR <number>` resolved from the session log read off
the event loop, and the row reads it with that target's own probe message, pinned to
`github.com`, the host whose URL the holder polls (a bare number resolves hostless); the armed
notice names that URL. A page of `kirocrew-watch`
that names a change, or a quiet poll once `interval_secs` passed since the last tick, runs one
tick of the gated loop's own rules (`monitoring/gated_tick.py`, `monitoring/gated_rules.py`),
with the row as their host: the owed floor and follow-up turns, then one read of the pull
request with the owner's `gh` (`probes/gh_pr.fetch`; the event carries no comment text), then
the short-reading hold, the judge, the new-blocker override, the judge-less wake, the quiet
counters and the floor. A read that fails, or a terminal reading, wakes; a short reading is
never a quiet tick, and a delivered short reading keeps the blockers the owner was last
shown. The wake is the loop's own text, `[auto-nudge cycle N]` and the body the loop's composer
builds (`compose_nudge_body`, passed in by the gateway as `McpSource(compose_wake=...)`,
since Event imports nothing of the dashboard: the session-ledger snapshot when the chat has
one, it fits and it comes back within `COMPOSE_SECS_MAX` (it is composed under the row's
lock; a slower one sends the plain message, and while it still runs no wake of that chat
starts a second),
then the message), passed through the same two redactors as the message, since it is stored
in the outbox and the inbox, after the `[monitor finished]` line on the final turn of a merged or
closed pull request; its header and the runtime budget read one awake-time clock, the loop's
(`autonudge_service.model.runtime_elapsed`, its anchor kept per row across reads). A last
tick stored ahead of the clock is due at once. A short reading's wake keeps the blockers the
owner was last shown and adds the ones it saw, at most as many as one whole reading names
(an identity cut off reads as new again); only a whole reading drops one. An ordinary
tick is held while host memory is critical (`resource_status.admission_check`, as the loop's
memory hold) and stays due; a page that names a change is not held (it is stored as seen),
nor is a wake already owed. A spent runtime budget stops the
row at the next page, also while a wake waits for its turn, and a spent cycle cap settles
within two minutes after the last turn ends (a timer from that turn's end, bound to the
row's arming and that end, so a watch cancelled and armed again on the same pull request is
left alone), not behind the read cadence; a delivered final turn is read again as soon as it ends, and at each page
while its re-reads are owed; once they stayed unread, the cadence holds again. Each timer asks the
row's policy again before it reads. When the holder's polls fail, a due tick still runs (its own read fails, which
is the fallback turn) and the budget still stops it, also before its first page is stored; the holder's backoff is
kept. A refused
first poll (a pull request already merged or closed) ends the row and tells its caller. The wake is charged when its turn starts, with the
shared delivered-turn rules, so a wake no turn takes charges nothing, and after the
completion deadline the next tick retries it as a refused fire's follow-up tick does. A wake
the inbox refuses for good (`invalid`, `too_large`) loses its flight at once: a typed watch
stops as a structured monitor whose wake could not be dispatched (`session_unavailable`), and
a gated one retries at its next tick and counts a start failure. A wake that waits in a busy
chat is asked again when the chat takes it (`dashboard.mcp_wake_held`, from
`channel_host.wake_batch`): one that is not its row's wake in flight now (the row ended,
its budget stopped it, or a newer wake replaced it) is dropped with no turn, as a loop's
queued fire is once its loop ended. The chat knows a watch's wake only by its signature, so
while this process cannot read the signing key the wake is not sent: the one signer
(`mcp_event_sink.signed_event`) raises `events.api.KeyUnreadable`, a `Fault("unavailable")`, for an event whose payload
`watch` names its own row, as it does for a Bot's address, and the wake stays owed in the
row's outbox, tried again every `RESUME_RETRY_SECS` (60 s) by that row's own sender, with no
wake counted and no turn charged, and said once in the log. The row reads `retrying` with the
reason `KEY_WAIT` until it is sent; a retry sets the reason again when a holder's trouble
replaced it. A row that ended meanwhile (the policy stopped it) drops the wake, uncounted,
so the stop notice behind it is sent. The key is read once per process (`token_secret`), so the hold ends at a restart
with a readable key, when the outbox is sent first and the wake goes once, signed. While it
is owed the holder reads no page (`may_poll` answers no while the outbox owes), so no tick
ends the watch. The wake's completion deadline counts from the moment the inbox took it,
stored with the outbox entry's removal (`LocalEvents.outbox_done(state=...)`,
`pr_watch_gated.wake_taken`: a typed row's `completion_evidence_deadline`, a gated row's
flight `at`), so the first page after a long hold keeps the wake and its turn lands. A gated
watch whose own runtime budget ran out meanwhile stops before its wake is sent
(`WatchRows._unsent_wake`, `runtime_spent`, under the sender's row lock), as the loop's next
tick stops it before a retried fire; a cancelled row drops the wake with its outbox. A plain MCP event row and a watch
row's notice are still sent unsigned while the key is unreadable. The row counts the loop's ticks (`metrics/monitor_loops.record_tick`, `quiet` / `delivered` / `refused` / `failed`) once each step is stored, and labels its judge's delivery as the loop does at the turn's end (`judge.label_latest_delivery`, then the calibration rows through `gated_tick.append_judge_labels`): the chat turn's tail hands `mcp_watch_turns.turn_facts` the facts it hands `notify_turn_complete`, and a landed wake turn labels only the verdict its own start stamped (`pr_watch_gated.LABEL_DUE`), so a label a restart lost is missing, never put on a later delivery. A row ended by its settlement, cap or budget still takes its last turn's label, as a loop still active at that turn's end does; any other end drops it. A turn that took two watches' wakes gives both the same reading. While the source is starting, away or has not read its rows,
or the question fails, the wake waits; with MCP event subscriptions off it runs as before. A turn
running in this gateway process holds the row however long it runs; a turn started in a
process that is gone (a restart mid-turn), or one this process no longer knows
(`mcp_watch_turns.holds`, passed in as `McpSource(turn_running=...)`: no running record
whose slot still runs that turn, and no stored-to-be end), is dropped on the next page, and
the watch carries on as the loop does. A start told again by the same chat is the same
start, charged once, on a typed row too: in this process (its first telling cut off after
the write), or after a restart, when the inbox delivers the wake again because the chat's
receipt was not saved, which makes the flight this process's so the new turn's end counts.
A second turn of the same wake in this process takes nothing; the first one's end counts.
The turn records are keyed by slot key and slot object, so a chat closed and opened again
while its old wake turn cancels keeps that turn's end. One turn that took the wakes of
several watches (typed, gated or both) starts and ends each of them, each on its own, so one
row's failed write stops no other row's fact. A turn's end not yet stored on its row is also
kept in the file `mcp-watch-turn-ends.jsonl` beside `events.db`, one end per line and
every kept end written (written atomically, off the event loop, under the HIDDEN `events`
leaf), and replayed at the next bind; a torn, overlong or unknown line is passed over on
its own, and an end its row already stored changes nothing, so it counts once. A failed read resets the quiet streak, as the gate does. A wake
turn counts only by the cause its exception arm leaves (`slot._last_turn_cause`), and the
loop's own report reads the same predicate (`recovery.cycle_failure_kind`, asked by
`_note_cycle_failure` and by both terminal arms of `turn_failures`), so the two cannot count differently: a turn that
reached a session and then died (`failed`: a backend error after retries, a prompt timeout)
counts toward the five-in-a-row stand-down (`consecutive_failures`), a turn that never got a
model session toward its own (`session_start_failures`), a spent usage limit stands the watch
down at once, a structural rejection stops it at once (`structural_terminal`, as the loop's
fire guard stops a loop), and a refused one stops it as `model_refused`. A fault before
dispatch (`memory_unavailable`, `materialization_changed`, read from the error row's meta)
counts neither way, and so does a turn with no cause, whatever its stop reason: one the
owner stopped, one held for an approval, and one left for an empty-response retry or a
recovery. Both streaks start again only from the branch of
`stop_recovery._turn_persist_and_settle` that tells the loop a turn landed
(`notify_cycle_landed`), which no turn with a cause reaches except a refused one, so no turn
both clears and counts. That branch leaves a mark for the turn's conversation
(`mcp_watch_turns.landed`); any landed turn there counts, a person's too, and a tab that
shows another conversation now clears none of the first's. While MCP event subscriptions
are on (read as the broker reads them, `config_in_force`) and a live gated row (the kind
with streaks) wakes that conversation, the turn waits for the mark to be in the kept-ends
file, at most `LANDED_WRITE_SECS` (2 s); it never waits for a row lock or a row write,
which the next flush makes. Past the limit, or when the write fails, the turn goes on, a
warning is logged, and the mark stays in memory for the next flush to write. The file has
one writer task, which every caller awaits shielded, so a waiter timed out or cancelled
never cuts a write short and no second write can start beside it. No other wait of a
chat turn reaches that file: a turn's admission (`mcp_watch_turns.admitted`) stores only a
wake turn's own start on its rows, and leaves every other kept fact, and the file, to the
background flush, which keeps their order; a turn that took no wake waits for nothing
there. Each conversation keeps
its turn ends and marks in one list, in the order they happened
(`mcp_watch_turns._FACTS`, numbered by one process counter, `mcp_watch_rows.next_seq`, never
by a clock), applied strictly in that order and only up to the first entry that cannot be
stored yet; two marks merge only when no end lies between them, the newer as a new entry,
so a flush still applying the older one cannot take the newer away. A refusal counted under
the sender's row lock applies the newest mark of its chat first (a row that refuses has no
end waiting: its flight would still be held). The list is kept in
`mcp-watch-turn-ends.jsonl`, one line per end or mark (`{"landed": <inbox>}`) in that order,
and a restart reads it back in that order, in front of anything of the new process (the
previous reader passes a mark's line over). At start the source reads its rows, then stores
the kept list before any row polls or sends (`WatchRows.journal`); a conversation whose list
cannot be stored yet holds back only its own watch rows (an ordinary subscription there
polls and sends), and is tried again every `RESUME_RETRY_SECS` until it is stored: then
every send it held back goes, a stopped row's last one too, whether or not a row of that
chat polls again. None
while MCP event subscriptions are off, and none for a conversation no live row wakes.
One limit stays: a hard kill after a mark is applied but before the file is rewritten
replays it at the next start, which can clear a failure stored in between (the watch stops
a little later).
The start-failure stand-down tells its owner in its own words (the loop's stop notice has
none for it), and that notice waits on the person (`waits_on_person`, `loop_waits`) as every
other stop of the loop does, since the watch stays stopped until someone arms it again. Unlike the loop, a start failure defers no
next wake: the row wakes only at a tick, which already waits its interval. A tool approval left unanswered in the row's chat holds the row
(`pr_watch_gated.hold`), as `timers.notify_approval_stalled` holds a gated loop: held, it
fires nothing and spends neither its cycle cap nor its runtime budget, reads its pull
request every 300 seconds (or at a page that names a change) so a merge or a close still
ends it, and its owner gets one waiting note (`watch_waits`, apart from a held loop's
note in the same chat). An approval answered, a steer, or any new turn in that chat
releases it, and the held span goes back to the budget. The latest hold or release asked
for each chat is kept until the store has it: a bound source's failed write is tried
again, and a request made with no source bound (MCP event subscriptions off, or a source
starting or closing under the write) schedules and logs nothing and lands at the next
bind; one row's failed write stops no other
row of the chat, and a chat leaves the held set only once its release is stored. Until the
held chats are read at bind, every chat counts as maybe held. The note goes once no live
gated row of that chat is held: at a release, or when a held row ends however it ends
(merged or closed while held, cancelled, stopped by the provider or the policy), and a
failed read of the held chats there is tried again on a bound source. The hold
is on the row, so a restart keeps it. The stalled turn itself counts neither way. A typed
wake taken over after a restart owes its completion by a deadline from that start. A delivered final turn is read again
before the watch ends, and ahead of a spent cap or budget, with the loop's shared rule
(`gated_rules._delivered_terminal_reread`): the same ending ends it as `monitor_terminal`, a
reopened pull request or the other ending drops the marker, and an unread answer keeps it for
at most three ticks. A trustworthy still-open reading (`gated_rules._reads_still_open`) clears
a terminal debt or marker left by an ending that was reopened; a failed read clears nothing.
`max_cycles` counts delivered turns. The stop notice is the gated loop's, built from the row's
loop record, for the reasons the two share; a stop the provider caused keeps the monitor's
notice, which names the remedy.
Judge notices go to the chat as `notice` rows after the row is written. A gated row and a
typed watch on one pull request are two rows. Each watch row is judged before every holder
request by the ceiling of the tool that armed it (`mcp_owned_watch.owned_watch_permitted`,
`tool`); a row saved without one is `monitor_watch`'s.

Both kinds of watch row are seen and changed where an old-engine watch is: the popover, the
Automations page, `monitor_inspect`, `monitor_update`, `monitor_stop`, `autonudge_stop`,
`/api/autonudge/*` and `/api/monitors/*` read them through `AutoNudgeService`'s bridge for
them (`autonudge_service/event_bridge.py`), and each change is a step of
`events/watch_controls.py` stored by the row's own writer. A typed row's stop is kept as
`user_stop` (or `agent_stop`) and told as no expiry; Restart arms the same row again through
`_monitor_watch_events` with the interval it was armed with, then puts an edited interval
back (an edit keeps the row's id and digest, `armed_arguments`). Arming the same watch again
with the arguments it polls with after an edit answers as that row, which keeps its digest and
armed arguments (`events/watch_identity.py`); a Restart arms only its own row, refused once a
Clear deleted it. A new row is told to the bridge under its row lock when its arm stores it, so
the popover shows it before its first page; an interval edit then replaces the holder's poll,
and the arm still waiting hears the new poll's first page (`EventHolder.add`). Until a typed
row has an observation, or a gated row a first tick, its view has no next time (`next_due_ts`
0, shown as not scheduled), for a new arm, a Restart and a first poll retrying alike. `list(kind: "subscriptions")` adds
`watch` (`typed` or `gated`) and `target` (the pull request URL) to each watch row; a plain
event row lists as before. A gated row's Pause sets
`paused` on the row (`pr_watch_gated.PAUSED`, not the policy's `paused` health): it reads and
sends nothing until Resume, and its runtime budget does not end it while paused, but the paused
time counts, as a paused loop's clock runs (a Resume with `fresh_run` re-anchors a budget already
spent, as `mutations.update` does). Resume ticks at the next page against the kept reading, so a
change or an ending that came while paused is told once then. Run now sends one wake at once, without
the gate. An edit never moves a gated row: a new message or brief that aims at another pull
request, at none the arm could resolve, or at a session is refused in words, judged as the arm
judges one (`infer_subject` over the message and the brief together, `names_a_session`), and
nothing in the row changes; a message that names no pull request, or the same one in another
spelling, is taken. A Restart whose first reading ends the watch gives back the ended watch with
its edited interval. A watch beside the chat's own or schedule loop does not take its place: that loop
is the one a slot read and the stop and update tools answer for, and their answer names the
watch. Only the readers above ask for watches on MCP events (`event_bridge.slot_or_watch`,
`with_watches`; `get_by_slot(events=True)`, `list_all(events=True)`); every other reader of
the service (a chat's close, `/goal`, the conductor's patrol, an app's own loops, retention,
compaction, metrics) leaves them out, as before they could be seen, and a close never deletes
one.

The service and the Event source join whichever starts second: the source's
`mcp_watch_turns.bind` joins a running service, and the service's start in
`nudge_wiring` calls `mcp_watch_turns.service_started`, which joins a source bound before
it. A join made twice keeps one bridge and one subscription and reads the rows again; a
read from a source that closed or was replaced meanwhile is dropped. Until the rows are
read, the stop and update tools and `monitor_inspect` say the watches are loading while a
source is bound (`event_watches_loading`), and that they are not running when none is
(`event_watches_unavailable`), never "none"; the agent's `deliver: "events"` arm is held
then, since a stop a person kept is not known. A person's stop of a watch holds the chat
for the agent's arm until the owner clears it, whatever else runs there; the owner's
Restart of a stopped watch arms it whatever else they stopped.

The readers, one ruling each:

| Reader | Sees a watch on MCP events |
|---|---|
| `/api/autonudge` list and slot read (the popover; also `cli_chat_headless._halt`, so a headless halt of a chat whose only automation is a watch ends it) | yes |
| `/api/autonudge/session-monitor` (`monitor_inspect`; `on_events` marks a watch so the arm preflight reads nothing armed) | yes |
| `/api/monitors` list and slot read | yes, the typed watch |
| Automations page (`_autonudge_loaded`, `_autonudge_jobs`) | yes, with its kind and target |
| `monitor_update`, `monitor_stop`, `autonudge_stop` | yes when no loop holds the chat; else the loop, plus a line naming the watch |
| `ledger_wake.worker_loop_will_fire` (the heartbeat skip) | a bounded gated watch, each beside the chat's own loop; a typed watch is no clock |
| the events arm's `stop_kept` (`event_bridge.person_stopped`) | a watch a person stopped |
| a chat's close and restore, the idle sweep and retention, `/goal`, compaction and the completion sound, the sidebar, the safety-grant notice, a conductor's patrol and the work-ledger wakes and readers, the old-engine arm's in-flight check, an app's own loops, the approval release, a Bot's deletion, the patrol shadow, metrics, the terminal-notice replay and the gateway's terminal observer (a watch's stop notice is its own) | no, as on main |

`monitor_watch` takes an opt-in `wake_on_terminal` argument (default `false`,
stored on `MonitorState`, restart-durable — a legacy record without it reads
`False`). The ordinary flow stops a watch at `review_ready` (a `SUCCESS`), which
is reached before the merge, so a watch that stopped there would never see the
merge the opt-in exists to announce. When `wake_on_terminal` is set,
`_decide_effect` therefore does three things for that watch:

- `review_ready` is **held** (`RECORD_ONLY`) instead of `STOP_SUCCESS`, so the
  watch keeps probing until the PR actually merges or closes.
- the first `pull_request_merged` / `pull_request_closed` tick converts into one
  ordinary `WAKE_ACTIONABLE`, delivered through the existing
  `format_monitor_wake` envelope so the woken turn carries the reason code, the
  PR url, and the merge revision.
- a terminal tick that **already woke** returns its own terminal verdict
  (`STOP_SUCCESS` for merged, `STOP_BLOCKED` for closed), taken before the
  fingerprint dedupe so a closed (`BLOCKED`) subject stops on
  `pull_request_closed` rather than falling through to `NO_CHANGE` and polling
  until the stall detector retires it.

The one-shot pivot is `last_wake_reason_code`, which the driver stamps on
`WAKE_ACTIONABLE`. The behaviour is scoped to a watch that opts in: the default
leaves every existing and stored watch on the turn-free stop paths, with
`review_ready` and both terminal transitions stopping exactly as before.

### Extra wake subjects

`monitor_watch` and `monitor_update` take an optional `also_wake_on`: at most three
other pull requests of the watch's own kind, each parsed by that kind's target
rules, where an entry equal to the target or a repeat collapses. The first version
admits only `github_pull_request`, a kind that reads with the gateway's own CLI
identity and no per-target grant; any other kind, and a plain `monitor_start` loop,
refuse the field in band at the tool (from the session-monitor read the arming
preflight already makes, failing open) and at the applier (`monitoring.also_wake`'s
`normalize_also_wake_on`, and the legacy branch's `structured_only` refusal).
Extras never borrow, record, revoke or re-grant the target's owner-credential
grant, and an `also_wake_on`-only update never runs the retarget credential
follow-up; their credential flag is the kind's alone, so they share the target's
batched call.

`MonitorState` keeps three fields for them, all owner-only public fields
(`MONITOR_PUBLIC_FIELDS`, so `/api/monitors` carries them) and in the compact
`monitor_inspect` allowlist, never on the legacy presence reads:

- `also_wake_on`, the list as configured. Ticking never edits it: an ended extra
  stays listed, is no longer read, and shows its end state and time.
- `also_wake_state`, per extra: `state` (`open`, `merged`, `closed`,
  `unreadable`), `at` (when that end state was seen), `read_errors` and
  `wake_claimed`. No provider payload of an extra is stored or shown.
- `also_wake_claim`: the extra, end state and reason code (`also_wake_merged`,
  `also_wake_closed`, `also_wake_unreadable`) of the wake `last_wake_fingerprint`
  names, so a busy retry renders the same message.

What an extra does on a tick:

- Only an open extra is read, on the target's tick and in the same call. Its
  errors are its own: consecutive ATTEMPTED failures of its primary (lifecycle)
  read are counted, a good read resets them, an unattempted skip moves nothing,
  and supplemental reads never count. At the watch's `max_provider_errors` it is
  retired as `unreadable`. The target's lifetime and consecutive provider-error
  counts stay the target's; a failure of a shared document counts for every
  subject in it, the target included.
- It wakes the session at most once for each end state: merged, closed unmerged,
  retired as unreadable. Nothing else about an extra wakes (no checks, no reviews).
- At most one wake per tick, and the target's own wake goes first. An extra's
  undelivered end state takes the tick's wake only when the target's decision was
  `NO_CHANGE`, `RECORD_ONLY` or `RETRY_PROVIDER`; otherwise it waits.
- Its wake goes through the ordinary dispatch, authorization and completion path
  keyed on `last_wake_fingerprint`, which for an extra is derived from (extra, end
  state). It sets `last_decision` to `WAKE_ACTIONABLE` like any wake, and NEVER
  writes `last_wake_reason_code` or calls `stamp_monitor_alerted`, so it cannot
  re-arm or mask the target's one-shot terminal wake or its re-alert windows. It
  never writes `last_fingerprint`, `last_observation`, the `coalesce_*` maps or the
  stall fields. `_dispatch_claimed` takes the reason code from the claim, and
  `format_monitor_wake` adds one opening line naming the extra and what happened
  to it; a target-caused wake is byte-identical to a watch with no extras.
- The claim is honoured only while `wake_in_flight` is set and its fingerprint
  equals `last_wake_fingerprint`; otherwise it is stale (a downgrade that settled
  the wake, say) and is cleared when the record loads. It clears when the wake
  settles: its turn completes, or its completion evidence is recorded unavailable.
  An extra is marked `wake_claimed` only when a wake carrying it is claimed, and a
  stop that ends the watch before that wake was dispatched (a budget stop during a
  busy retry, an unavailable session) marks it not delivered again.

Extras never end the watch and never change the target's completion rule. One set
of budgets bounds everything: the runtime budget measured from arming
(`DEFAULT_MONITOR_RUNTIME_SECS`) and the agent-turn and token budgets; there is
no separate probe budget and no provider-error budget. `max_provider_errors`
(`MAX_MONITOR_PROVIDER_ERRORS` at most) only retires an unreadable extra. The runtime budget is awake time
while the gateway runs, on a prompt loop's clock (`runtime_elapsed`).
`keep_monitor_budget_awake` takes the watch's anchor when it is armed, and each
`MonitorController.tick` of a running watch (through
`align_monitor_budget_clock`) and each wake turn's completion first move the
watch's `created_ts`, under the service lock, by the wall clock's gain over
that awake time once the gain reaches a second, so every reader of
`now - created_ts` sees awake time and `created_ts` reads as the budget's
start rather than the arming time. A host suspend on any platform, or a
wall-clock step either way, therefore neither spends the budget nor gives it
back (`test_monitor_controller_suspend.py`). The moved
`created_ts` is stored with the watch's next write, which a probe makes, so a
suspend a tick saw stays out of the budget across a restart; one no tick saw
before a restart, such as a gateway stopped while the host slept, is read from
the stored `created_ts` on the wall clock and spent, as a prompt loop's is. The
tool descriptions tell an agent
waiting on a slow extra to raise `max_runtime_secs` and, for a long wait,
`max_provider_errors` in the same call, noting that a higher limit also slows
retiring a mistyped extra. When the target's own rules stop the watch, open extras
stop with it, and an end state not yet delivered is dropped and shows in the
stopped record as not delivered.

`monitor_update` REPLACES the list; `[]` clears it, and ended entries count toward
the three until the list is replaced without them. An entry that stays keeps its
record; one removed and later re-added starts fresh as open, so one that has
already merged wakes once more on the next tick. The change is allowed while a wake
is in flight (the woken turn is usually the one that adds an extra): it touches
neither `last_wake_fingerprint` nor `wake_in_flight`, an in-flight claim keeps its
own extra and end state, and it bumps `config_generation` so a probe that raced it
is declined. A retarget onto a listed extra removes that entry. A dashboard restart
of a stopped watch re-arms no extras: the restart route's copy clears the list,
the records and the claim together, and the shared arming path forwards the field
only when set. The chat composer's monitor popover lists each extra under the
target with its state: waiting, merged, closed or can't be read, an ended one with
the time it ended. On a stopped watch an open extra reads as stopped with the watch
and an end state never delivered reads as not delivered, and one sentence after the
exits text says Restart does not watch the extras. `monitor_inspect` and
`/api/monitors` list them too.

### A pull request that waits on people

A pull request whose checks are done and that waits only for a review or for its
mergeability classifies `PENDING`, and on its own a `PENDING` reading wakes
nobody. So without more, a watch stays silent through the two moments its
author must act: the checks finishing, and a person writing.
`pull_request_waiting_conditions` in `monitoring/pull_request.py` names those two
moments by comparing the reading with the previous one the record holds, and
attaches them to a `PENDING` reading only:

| Key | Named on the tick when |
|---|---|
| `checks_settled` | every check of a non-draft board finished, with at least one pass and none failed, pending or unknown, read from the facts (so more than 100 passing rows count), and its head has not read settled since its last failure or draft reading |
| `person_comment` | `person_comment_digest` differs from the previous reading's, on any `PENDING` reading, a draft's included |

`_decide_effect` wakes on a `PENDING` reading that names a condition, at once and
with no mask: the condition is gone on the next tick, so holding it for the floor
or behind a retryable supplemental retry would lose it, and the window stays
closed, so a failure on the next tick still wakes at once. Only the presence of a
condition is read there, never its fields. A permanent supplemental failure
(authorization, not found) still stops the watch. Every other `PENDING` tick
records as before, and the stall count still ignores `PENDING`.

These two are edges, unlike the rest of the engine (below). A reading with nothing
to compare against is a baseline: a watch's first reading (so arming on a green
board or under old comments wakes nobody), a previous reading without a board or a
person digest, and, for the checks edge, a current one without a head. An empty
board is not settled, so the moment after a push when the host reports no checks
yet is not taken for a finish. The checks edge fires once per head between drafts:
when the same head reads incomplete or pending again after a settled board (a
failed read, green checks re-running after a description edit), the shared builder
writes `checks_settled_head` into that unsettled reading's canonical and carries
it while the board stays unsettled, and a failed check or a new head drops it, so
a re-run that turns a red board green wakes and a repeat of a green one does not.
A settled board is its own evidence and carries no latch, so its canonical keeps
the shape every provider shares, unless the projection cut its passed list at the
per-bucket cap: that canonical reads incomplete, so a settled one carries the
latch. A draft reading never counts as having read settled: it woke nobody, and
marking a pull request ready re-runs some checks on the same head, so a draft
marked ready wakes once when its board next reads settled. The accepted cost: a
check registered late on the same head, after the board already read settled once,
finishes without a second wake. They are safe as edges because the reading they
compare against moves only with a decision: a decided wake persists its reading
beside the wake claim, and while that wake is in flight `apply_monitor_probe`
refuses each probe without touching `last_observation`, so a settle or a comment
that lands while the session is busy is still a difference on the next probe.

`person_comment_digest` comes from the GitHub adapter alone
(`monitoring/github_pull_request_people.py`). The comment read selects each body's
author, and its first page also reads the pull request's reviews, unpaged, in the
same document, so a document the host refuses blanks both comment digests for
that tick, as a refused comment read always did. The digest covers the non-empty
bodies a `User` other than the pull request's author wrote, logins compared
without case; a `Bot` does not count, and a row whose author is null -- a deleted
account -- is skipped rather than read as malformed. Unlike
`pr_comment_body_digest` it is non-empty on a complete read that found no such
body, so "nobody wrote" and "could not read" stay apart. An incomplete read (a
second page of reviews included, which loses the person wake for that pull
request's comments too) yields none, and the adapter then carries the previous
reading's digest forward, so a comment posted while the read failed still differs
once it recovers. Three costs are accepted rather than paid for with another read:
a machine account GitHub types as a `User` counts as a person; the watching
account's own comment, on a pull request it did not author, wakes it once (the
bounded cost `review_comment_bodies` already carries, and reading `viewer` in this
document would charge a token that cannot read it to every subject's comment
read); and a review body a person posts while the reading is `ACTIONABLE` moves the
digest without a wake of its own. `review_comment_bodies:<digest>` is unchanged: it
covers every comment body and rides on an `ACTIONABLE` reading only.

The engine is otherwise **level-triggered**, not edge-triggered, on both paths. `irq.py`
level-triggers on the live kernel path: per-key `alerted` timestamps in its loaded
state, `_dedupe_key` distinguishing `REVISION` from `NEVER` entries, a re-alert
window defaulting to six hours through `DEFAULT_REALERT_SECS`, a coalescing
window through `coalesce_secs`, and `Severity.IMMEDIATE` documented as bypassing
the delay but not the mask. `monitoring/decision.py` now level-triggers too: it
re-asserts an unresolved actionable change once its re-alert interval has elapsed
and coalesces a burst of successive changes to one subject, through a window on
`MonitorState`. So re-assertion-after-a-window is available on both paths rather
than only the kernel one. The work-ledger probe is a deliberate exception: it
dedupes each report and stall once per item's life and relies on its quiet floor
for a lost delivery (see the `work-ledger` section above).

Each key carries its own alert timestamp, and a key that is still true re-asserts
once its window has elapsed. Edge triggering loses any condition that stayed true
across a wake that did not happen -- a busy session, an exhausted budget --
because on the next tick it is no longer a change. Level triggering is also what
the industry converged on: a Kubernetes controller reconciles observed against
desired rather than
consuming events, and Prometheus re-sends a firing alert and lets the receiver
deduplicate.

The re-alert window is what makes level triggering affordable, and the budget is
what makes it safe. A notification pipeline aimed at humans needs no token
budget because a paged human self-limits; an agent does not, which is why the
budget half of this design is not optional.

**The stall streak is engine state.** A watch whose verdict has been
byte-identical across N settled ticks is stuck, and the engine stops it. That
counter belongs in the persisted state the engine reads, not in a file that only
an instruction knows to maintain -- an advisory counter maintained by prose is
lost to exactly the long-running compaction it exists to survive. `MonitorState`
holds it as `stall_digest`, `stall_streak` and `stall_started_at`, and
`decide_monitor` folds them after the effect is chosen, because the verdict a
digest summarizes does not exist before then.

Four things the shape decides, each for a reason worth keeping:

- The digest is **derived** from the verdict on every tick, never persisted
  beside a second copy of it. What the record keeps is the digest of an EARLIER
  verdict, which nothing else holds, so the one-source-of-truth rule above
  survives one layer up. The **decision** is inside the digest, not only the
  entries, and that is what makes "with no progress" the same question as
  identity: a wake, a record, a retry, a new fingerprint or a moved head all
  change the digest, so a tick that progressed cannot match. What stays
  invisible is the woken agent's own uncommitted work, and no condition
  available at this layer can see that.
- A tick counts only when it **settled the subject and the engine then did
  nothing about it** -- a `NO_CHANGE`. `PENDING` is the domain's not-concluded
  class -- `checks_incomplete`, `checks_pending`, `review_threads_incomplete` and
  the rest -- so a pending tick never counts and a watch is never retired for
  being early. An `ACTIONABLE` tick whose observation is `in_flight` counts as
  not concluded too. The pull-request builder sets the flag on any `ACTIONABLE`
  tick while a check is pending, for every provider, since all of them go
  through it. A failed check beside running ones is the common case:
  `checks_failed` outranks `checks_pending`, the fingerprint leaves the pending
  checks out, and a later result can still fail and wake. Once no check is
  pending the tick counts as before, so a red board that finished still
  retires. The price is that a pending check that never finishes (a GitHub
  `EXPECTED` status nobody posts, a GitLab manual job) holds such a watch until
  its runtime budget, as a permanent draft is held. `PROVIDER_ERROR` never
  counts either, being no evidence about the subject and already carrying its
  own budget. **Every other tick zeroes the
  streak**, because it means the watch was working: a wake acted, a `RECORD_ONLY`
  held a change inside the coalescing floor, a `RETRY_PROVIDER` waited on
  incomplete evidence, a stop already ended it. Counting a deferral is the same
  error as counting a pending tick, and at the 15s minimum cadence a held change
  reaches twelve identical `RECORD_ONLY` verdicts 180s into a 240s window --
  retiring the watch before the window could release the wake it was folding.
  Zeroing on an UNSETTLED tick is what makes reading a clock in the trip safe: a
  streak left standing through a long pending stretch would let time alone satisfy
  the floor, and the next unsettled terminal tick -- a non-retryable provider
  error -- would be filed as a stall. The price is that a subject whose checks
  flap never accumulates a streak and is retired by its runtime budget instead: a
  later stop with an honest reason, which beats an earlier one with a false
  reason.
- The trip needs a **measured wall-clock floor** as well as the count, because
  the count answers the right question in the wrong unit on its own. Cadence is
  user-set from 15s to 86400s, and the streak's clock starts on its first counted
  tick, so twelve ticks is eleven intervals -- 3300s at the 300s default, 165s at
  the 15s minimum -- and 165s of an unchanged subject is a watch whose agent is
  still working. `stall_started_at` records when the streak
  opened and the trip reads `now - stall_started_at`, so nothing is translated
  from ticks into seconds. Storing a ceiling derived from `cadence_secs` would
  make the trip a pure integer comparison, at the price of a cached value derived
  from a mutable input with nothing invalidating it: a streak opened at the
  default would carry that ceiling into a 15s cadence and trip a quarter of the
  way into its floor. Any such translation breaks on
  a cadence change in one direction or the other, so there is none, and no
  invalidation rule to get wrong. Reading the clock reopens nothing: the hazard a
  snapshot was avoiding was a predicate an operator could make true between two
  folds. The clock is `time.time()`, a wall clock rather than a monotonic one, and
  neither direction reopens that hazard: backwards, the elapsed comparison goes
  negative and only delays a trip; forwards, a jump can satisfy the floor early but
  cannot manufacture the counted ticks the other half of the condition requires.
- Both thresholds are **bounded by numbers already in the module** rather than
  chosen freely, which is what lets a reader check them. The count must exceed
  the floor's tick equivalent at the default cadence, or it never binds, and stay
  inside the ticks a default watch gets before its runtime budget, or the stall
  can never fire: `6 < 12 < 48`. The floor must clear the coalescing window by a
  wide margin, or a folded burst looks like a stall, and stay well under the
  re-alert interval, because a re-alert wakes the subject and zeroes the streak,
  so a floor at or past it could never be reached: `240 << 1800 << 21600`.
- **Extras hold the streak at zero.** While any `also_wake_on` extra is open or
  has an end state whose wake is not claimed yet, a tick is not counted, as for a
  tick that did not settle: a quiet target blocked on another pull request is
  waiting, not stuck. Once the last extra's wake is claimed the streak starts again
  from zero and the rule applies exactly as above. A watch with no extras is
  unchanged.
- The stop records `verdict_stall`, distinct from `approval_stall` (a delivery
  failure) and from every `*_budget` reason (a spent bound), because a stop that
  reads like a convergence or like a cost is the cycle-cap anti-pattern under a
  new name. The engine owns that reason through `monitor_stall_reason`, the way
  it already owns `monitor_budget_reason` -- taking the tick's `now` as a value
  for the same reason that function does, so it cannot disagree with the fold that
  decided the stop. Both writers of `stopped_reason` otherwise copy the
  observation's own code and would file a stall as `checks_failed`.

Every stop, whichever writer decided it, is also reported once more after the
store commits: `autonudge_stop_log` compares the loops active in the previous
committed store with the new one, logs each loop that stopped at WARNING with its
`stopped_reason`, and appends the same record as one JSON line to
`<data home>/logs/autonudge_stops.jsonl`. The log line is for reading live; grep
`gateway.log` for `AutoNudge:`. Each gateway boot moves `gateway.log` to
`gateway.log.prev` and keeps three older boots in `logs/gateway-boots/`, so the line is gone after five restarts. The JSONL file is the record that stays: it holds
the same scrubbed fields, is size-rotated to one `.1` generation (about 2 MiB in
total), and a failure to append costs that one record, never the store write.
To see the last stops, newest last:

```bash
tail -n 20 ~/.kiro/crew/logs/autonudge_stops.jsonl
```

Each line carries `ts`, `loop_id`, `slot_key`, `kind`, `target`, `reason`,
`detail`, `cycle_count`/`max_cycles` and `ran_secs`/`max_runtime_secs`.
A removed legacy loop has no row to carry a reason, so `remove()` takes a
`stop_reason` for that record alone. A new stop path needs nothing extra to be
recorded; a new REMOVAL path should pass its reason.

Streak counters do exist and are about something else: `quiet_streak` with
`floor_ticks` counts consecutive quiet observations and the deliveries they
force, `consecutive_provider_errors` counts provider failures, and `irq.py`
carries its own consecutive-error backstop. None of them notices a watch that
keeps reaching the same conclusion.

#### The decision is split, and only half of it is pure

`decision.py` holds the **content** policy: did the subject change (its
fingerprint against `last_wake_fingerprint`), is the budget spent
(`monitor_budget_reason`), is this error retryable (`_provider_error_decision`
against `_RETRYABLE_PROVIDER_ERRORS`). It takes the clock as a value through its
`now` parameter and performs no IO at all. A failed supplemental read on an
otherwise readable subject goes through the same kind gate: only `TRANSIENT` and
`RATE_LIMITED` are retried, and every other kind stops the watch at once. No
count of failures stops a watch. A retry is scheduled with a doubling backoff
(15 seconds up to the cadence, five minutes at most) until a read answers or the
runtime budget is spent, so a network outage does not end a watch.
Such a stop is filed as `provider_<kind>` (`monitor_supplemental_stop_reason`), the
code a failed primary read of that kind is filed as, not under the subject's own
classification such as `checks_incomplete`.

**A skip is a third outcome, and it reaches two places.** A shared GitHub
cooldown makes a probe return WITHOUT calling the API, and it borrows the shape of a
refusal to say so (`REASON_SHARED_COOLDOWN`, `is_unattempted_probe`). The cooldown is
the later of the `github:api` (primary limit) and `github:secondary` (secondary limit)
schedules still ahead of now (`shared_cooldown`), because the probe's token is refused
while either one is spent; the summary names that scope. That is
neither a success nor a provider error: it is no evidence about the subject at all,
so it moves NEITHER counter — at the one counting site both drivers call,
`monitoring.transitions.record_probe` (from `run_shadow_probe` and from
`AutoNudgeService.apply_monitor_probe` in `autonudge_service/monitor_records.py`).
The second place is the kind gate: an unattempted probe reports a rate limit, so
it is retried like one, and one reporting a non-retryable kind is still blocked.

The **delivery** policy is the other half, and it is impure. It lives in
`MonitorController.tick`, which decides whether a wake is already in flight
(`wake_in_flight`), whether the last dispatch came back busy (`wake_delivery`
holding `MonitorDispatchResult.BUSY`), and whether the evidence deadline has
passed (`completion_evidence_deadline`). That method runs the probe off-thread and
reads the wall clock through its own injected clock, so it cannot be tested the
way `decide_monitor` can.

Two facts about the wiring surprise a reader who goes looking for the decider:

- The decider is reached through the service, not from the controller. The
  controller calls `apply_monitor_probe`, and that calls `decide_monitor` through
  `monitoring.transitions.record_probe`;
  a reader who opens `controller.py` expecting the decision finds only
  `monitor_budget_reason`. Tracing the live path means going through the service to
  reach the place the verdict is made.
- `terminal_decision_for_outcome` documents its own dead branches. Its docstring
  records that `apply_monitor_probe` refuses a monitor with a recorded outcome
  **before** `decide_monitor` runs, flattening every terminal outcome to
  `STOP_BLOCKED`, so the verdict the delivery controller reports is not the one
  that function computes; `run_shadow_probe` on the persistence-only shadow path is
  the caller that still reaches them. Consolidation is where that flattening goes
  and the branches become live, which is why the function is named here rather
  than treated as dead code to delete.

What a probe, a dispatch, a completion and a stop do to a `MonitorState` is
`monitoring/transitions.py`: pure functions over the state, with no lock, store,
timer or loop object. `apply_monitor_probe` and `run_shadow_probe` both call
`record_probe` (the verdict, the reading, the provider-error accounting and the
re-alert stamp of a decided wake); the monitor loop's wake claim, verdict and budget
stops, dispatch, completion charge, approval-stall stop and completion-evidence stop
call the rest. Each driver keeps its own store, deadline, timer and notice. The
shadow path keeps its own stop, which names the decision rather than
`monitor_blocked` and maps a stop through `_terminal_outcome`.

Consolidation therefore merges two halves with different testability. It does not
lift one already-pure function into place.

### 5. Persistence

The target is one versioned document per watch, written atomically at mode 0600,
filed under a digest of (kind, subject identity, watch id). Two state records
exist today, and each holds part of it:

- **The kernel's watch file** (`irq.state_path`, `irq.load_state`,
  `irq.save_state`): one JSON file per watch at
  `<data home>/watch/<kind>/<subject>-<digest>.json`, the digest taken over
  (kind, subject id, job id), written by `atomic_write` at mode 0600. It is
  unversioned: `load_state` coerces each field and turns a malformed file into
  fresh state, which costs one duplicate wake, rather than quarantining it.
- **The structured `MonitorState`**: versioned (`version`,
  `MONITOR_STATE_VERSION`), but stored on its loop's row in the shared
  `autonudge.json` store rather than in a file of its own. A current-version
  record that does not parse is quarantined (`quarantine_monitor_state`); a
  version this build does not implement is kept inert with its raw payload and
  stopped as `unsupported_monitor_version` (`autonudge_service/store_loader.py`).

What the target requires, and where each record keeps it:

| Field | Why | `irq` watch file | `MonitorState` |
|---|---|---|---|
| version | an unrecognized version is never guessed at | none | `version` |
| revision | what `resets_on: REVISION` is measured against | `epoch`; a new epoch drops the revision-scoped keys | no field: the head arrives on the observation, and `head_changed` drops revision-scoped keys from both maps below |
| alerted | per-key alert timestamps -- the level-triggered state. Records that a wake was DECIDED, not that one was delivered: the persistence-only shadow path stamps a wake it deliberately refuses to deliver, so this is not delivery history and a report must not read it as such | `alerted` | `coalesce_alerted` |
| coalescing | the open window: which keys joined and when each opened | `coalescing` (key to `brief` and `opened_at`) | `coalesce_windows` (key to open time) |
| errors | keeps a retryable failure bounded | `errors`, one consecutive count | `consecutive_provider_errors`, `provider_error_count`, `last_provider_error` |
| budgets spent | turns, tokens and provider errors already charged | none | `agent_turns`, `input_tokens`, `output_tokens`, `consecutive_provider_errors`, against `budgets` |
| stall | the verdict digest, its consecutive-match count, and when that streak opened | none | `stall_digest`, `stall_streak`, `stall_started_at` |

**The kernel's watch file holds delivery bookkeeping only. It never holds
subject state.** A reader who assumes it does will try to read the subject out
of it and find only alert timestamps. `MonitorState` does not keep that
boundary yet: `last_observation` holds the subject's latest canonical reading,
which `format_monitor_wake` renders into the wake.

Both records are rewritten whole and atomically, so each is a snapshot rather
than a log. Anything that needs a history needs its own append-only file.

The subject's own history has one: the owner session's crew log. When the service
publishes an observation whose fingerprint differs from the one it held, the
delivery controller appends one `object/observed` entry -- producer `probe`, the
kind, the subject's full URL, the fingerprint and the canonical snapshot verbatim --
into the log of the session the monitor was armed from
(`crew-log-core.md`, `docs/reference/crew-log/session-types.md`). Once per change
of fingerprint, never per poll, and independent of the wake decision, because the
record is about the subject rather than about what the engine chose to do about it.
A failed read, an observation taken under a superseded configuration generation,
and a slot with no live session each append nothing; the persistence-only shadow
path has no owner session and appends nothing either. The state document is
unchanged by this: the history lives in the log, not beside the bookkeeping.

### 6. Driver

A driver decides when a tick happens. Two are supported, and the difference
between them is a **capability**, not a configuration preference:

| Driver | Owns a chat slot | Can inject a turn | Runs with session trust |
|---|---|---|---|
| In-session timer | yes | yes | yes |
| Out-of-session poller | no | no, notification only | no, deny-by-default |

The rule that follows is absolute: **an out-of-session driver is a detector,
never a reactor.** A cron turn has no owning slot, so its tool calls land on a
deny-by-default approval path and time out -- while a denied tool inside a
completed turn still records the job as healthy. A design in which a cron fixes
something reports success and does nothing.

Both drivers are needed. Out-of-session detection reaches subjects with no live
session, and in-session injection is the only path that can act.

The in-session timer counts its interval from the end of its own last cycle
toward a fixed deadline, so a user message defers a due fire without restarting
the countdown. The real cadence is therefore the interval plus each cycle's own
duration, which callers must size for. An ungated loop naming one pull request
can run sooner: a head that newly needs a re-sync ends its sleep early (see
*A monitor is a field, not a system*).

The countdown is slept on the event loop's clock, `time.monotonic()`, which
stands still while the host is suspended on Linux and macOS, while the deadline
it counts toward is a wall-clock time. There the sleep is taken in stretches of
at most `_WALL_CHECK_SECS` (`subject_reads._nap`), each ending on a look at the
wall clock, and it ends once that clock has passed both the armed delay and the
loop's deadline: a loop or monitor whose time passed while the host was
suspended ends its sleep within one stretch of the resume instead of waiting
out the rest of its interval. A sleep armed short of the deadline, such as a
runtime budget's wake, keeps counting awake time until the deadline, so a
suspend does not end it while the budget is unspent and the cycle is not due.
A monitor waiting on its dispatched turn's completion evidence also counts that
wait awake: the turn does no work while the host is suspended.
The stretches add up to the armed delay, so a host that stays awake sleeps
exactly that and a wall clock stepped back never lengthens a sleep; one stepped
forward past the delay and the deadline ends it. Windows keeps the one sleep: on
its coarser loop clock each sleep can end a little early, which many stretches
would add up.
`test_autonudge_subject_reads.py::test_a_loop_due_while_the_host_slept_fires_soon_after_it_wakes`
and
`test_autonudge_subject_reads.py::test_a_sleep_armed_short_of_the_deadline_is_not_ended_ahead_of_it`
pin both.

When the gateway starts, every loop whose deadline passed while the gateway was
down, and every work-ledger loop's boot replay (a tick at delay zero), is queued
in boot order on one `BootPacer` (`autonudge_service/boot_pacer.py`), so the
sessions they wake cold-start one at a time instead of together. Each loop's
timer waits its turn there ahead of its own countdown, because the countdown can
end early on a subject read. The gap after each release follows the memory
`decision_posture` of a fresh `resource_status.probe`, never the advisory
`unknown` reported while a container limit is out of view (memory, not disk: a woken
session costs memory, and waiting frees no disk): `BOOT_WAKE_GAP_SECS` (2 s)
while the host is `ample`, so two dozen loops are all released within about a
minute; up to `BOOT_WAKE_TIGHT_GAP_SECS` (30 s) while it is `tight` or
unreadable, released sooner once it recovers; and no release from a `critical`
reading until the host reads `ample` again. Whatever the posture, the loop at the
head is released once it has waited `BOOT_WAKE_MAX_HOLD_SECS` (300 s), so a host
that stays critical slows the boot wakes down but never stops them. Each loop
still ticks once; only its start moves, and a held loop only waits. A conductor's
replay is paced because each one can wake a conductor that dispatches workers: a
restart that replayed every conductor at once started some 30 sessions and their
MCP servers together and stalled an 8-core host. A timer cancelled while it waits
(a user turn, a stop, a replacing arm) leaves the queue, so the loops behind it
move up. Its re-arm does not come back through the pacer, and an ordinary re-arm
would go to the hours-long deadline and lose a conductor's replay, so a loop
whose replay has not ticked yet is listed in `AutoNudgeService._boot_replays` and
`_arm_from_deadline` re-arms it at delay zero instead, whichever path re-arms it
(a turn's end, a settings update, a reconciler rescue); the first tick that
starts drops it, and so do a pause, a removal and the service stopping, so a revive
starts a fresh countdown. With the runtime fabric on, the end of a turn that
refused a fire lists its loop there too. An overdue loop re-armed after a
turn is overdue again and fires on the overdue beat. A host short of memory
otherwise starts every woken session and its MCP servers in the same few seconds
and crash-loops.

After boot, every prompt loop's tick first asks `resource_status.admission_check`
(`autonudge_service/memory_hold.py`), the check scheduled cron firings and
TaskRunner steps pass. While it refuses (memory `critical`), an active loop's
scheduled tick fires nothing and spends no cycle: it re-arms
`CRITICAL_HOLD_RECHECK_SECS` (30 s) out and asks again. The first tick after
memory leaves `critical` runs as usual. The held time counts toward
`max_runtime_secs`, which bounds wall time, as the boot pacer's wait does, so a
loop whose budget ran out while held stops as `runtime_budget` on that tick.
`tight`, an unreadable probe and `agent.admission_gate: false` admit, so the gate
setting turns the hold off. The hold covers prompt loops, gated work-ledger
watches included; a structured monitor (`is_structured_monitor_loop`) is never
held, because its tick runs the typed controller, which mostly reads a provider
and settles claims. Only scheduled ticks are held. A pushed tick (a
worker's report, or the posture-change wake of §5.2 of rfc-host-memory-guard,
marked in `AutoNudgeService._pushed_ticks`) runs, so a conductor can act at
critical; the hold reads that mark and leaves it for the callback. Any tick of a
loop that owes a wake (an entry in `AutoNudgeService._pending_monitor_wake`, such
as the retry of a pushed report whose delivery was refused) runs as well: that
wake already saw news, and the hold only reads the entry. A tick a
person's Fire now press armed runs too: `fire_now` marks it in
`AutoNudgeService._manual_ticks`, any other arm drops the mark, and the tick
consumes it. Unlike the boot pacer the hold has no longest wait: a scheduled tick
only starts a turn, and on a host that stays critical that turn is what the hold
exists to stop.

### 7. Delivery and turn injection

A verdict becomes at most one agent turn, through a fixed sequence:

1. Spill the evidence to a file.
2. Inject **one** turn carrying a summary and the path to that evidence -- never
   the raw payload. A wake that inlines its evidence pays for it in the session's
   context on every subsequent turn, because history is replayed.
3. Charge the wake **after** the turn completes and its usage is known.

Degradation is a ladder, and each rung is a different outcome rather than a
retry of the one above: a live slot takes the turn; a busy slot queues it; a slot
that is gone gets a notification instead. Headless delivery cannot start a
session, so a watch whose session is gone must not claim it woke anyone.

Deduplication is per (subject, key, revision): one wake per condition per
revision, and a re-alert only through the window. Transport is the session
directive selected by the digest of the call's own input, which both arming paths
already share.

## Rules the engine enforces, not the prose

An operational rule that lives only in an instruction can be violated silently.
These are code, or say in their own text where an implementation still diverges
-- deleting the instruction before the engine enforces the rule would leave it
enforced nowhere:

- An unclassified provider state is `unknown` and counts as **not passing**.
- Superseded attempts are DECLASSIFIED, not deleted. A host leaves a replaced round's
  completed rows in its rollup, and counting them reports a failure that is not live.
  A row a newer run of its own identity replaced is marked with the terminal,
  non-blocking `superseded` state: it is excluded from BOTH actionable and pending, so
  it neither wakes the session nor holds it open, and it is still listed -- under the
  canonical `superseded` bucket -- so the report names the row a suppressed wake was
  suppressed for. Deleting it instead leaves nothing behind to explain the silence, and
  because the fold re-runs identically on every poll that silence never self-corrects.
  The bucket is written only when it holds something, so a subject with no displaced
  rows keeps the exact canonical shape every provider shares. Its size is not a
  completeness claim: exceeding the per-bucket bound does NOT set `checks_complete`
  false, because a displaced row carries no verdict and every live row is still
  measured. The bound is spent in exactly ONE place, the canonical projection, and the
  cut announces itself there: the last entry becomes `superseded:incomplete`, the same
  sentinel idiom the live buckets use. Cutting the bucket twice would spend the bound
  before the projection could announce anything, leaving a saturated list -- and the
  count derived from its length -- reading like the whole list. The compact inspection
  carries the announcement through as a field, `superseded_incomplete`, and takes its
  `superseded_count` off the sentinel: a compact reader gets the count and not the
  list, so a bare length there would report one entry that is not a check and would
  still read as an exact total at exactly the bound. The live buckets need no such
  field, because they are listed and their own sentinel travels with them.
  The structured provider marks in
  `_mark_superseded_rows`, which runs before `_normalize_checks` groups rows and before
  the row cap is spent -- capping first can cut a successor while keeping the row it
  replaced, and that kept row then wins its own key and is reported live. The
  skill's status tool applies the same rule in `collapse_superseded`, by removal rather
  than by flag, and reads the rollup through the same GraphQL selection for the same
  reason: `gh pr view --json statusCheckRollup` exposes only the workflow's display name,
  none of the run fields the rule keys on. It differs in one bound only: a board past
  its page cap reads UNKNOWN rather than incomplete, because a partial read could keep a
  displaced row whose successor sits on the page never fetched. A label-keyed, `startedAt`-ordered collapse is not used, because it would
  overwrite a live row of the same run.
  Identity is the workflow DEFINITION plus the check name
  (`checkSuite.workflowRun.workflow.databaseId`) and the RUN's triggering
  `checkSuite.workflowRun.event`, because one workflow file can declare several
  triggers and a file on `push` and `pull_request` produces two runs of itself on one
  commit; those are concurrent dispatches, so only a later run of the SAME trigger
  replaces an earlier one. Ordering is the monotonic
  `checkSuite.workflowRun.databaseId`, which also groups the rows. Not a timestamp: a
  check row's `startedAt` is when its JOB got a runner, so a queue can invert it, and
  `WorkflowRun.createdAt` resolves only to the second, which two runs of one workflow on
  one head routinely share -- `synchronize` and `edited` are both `pull_request`, so such
  a pair shares this identity, and a tie leaves both rows live so the fold reports the
  replaced one. `pr-readiness.yml` reached the same conclusion for the required
  aggregate and records the reasoning there. Two rules about `cancelled` point in opposite directions and must not be
  conflated. A row is marked ONLY when its own RUN concluded `CANCELLED` AND that row
  itself is `COMPLETED`+`CANCELLED` AND a newer run of its identity exists: the rollup
  carries no lineage edge, so recency alone does not
  license declassifying a row, while a cancellation by the concurrency group does establish
  displacement. Displacement is a property of the RUN and is read from the run, never
  inferred from the row: a row reaches `CANCELLED` inside runs that were never
  displaced -- `fail-fast` cancelling a matrix job's siblings, a job cancelled because
  something in its `needs` failed, an operator cancelling one job -- and in each the
  run concluded `FAILURE` and is live, so reading the row's own cancellation as
  displacement declassifies a row out of a live run and reports it ready. The row's own
  cancellation is required in addition, because a cancelled run can still hold a row
  that reached a real verdict before the cancel landed. The run's conclusion is read
  from `CheckSuite.conclusion`, the run's own status container, because `WorkflowRun`
  exposes no `conclusion` and `CheckSuite.workflowRun` is the inverse of the edge the
  selection follows. Separately, the NEWEST run being
  cancelled is never a reason to mark it, because that would revive the verdict of the
  run it superseded. Consequence, stated rather than hidden: a replaced round that
  COMPLETED is not marked, so a phantom survives that case. Two rows of ONE run are **not** a retry
  and both stay live: a workflow can publish a check run through the Checks API under
  its own job's display name, so both are live at once and collapsing them by start
  time would let the later row erase the earlier row's failure.
  `CANCELLED` is one instance rather than the mechanism -- any completed row of a
  replaced round reads as live, and keying on the run instead of on the row's
  conclusion is
  what covers all of them. A row is never marked on an id the response withheld:
  both ids are nullable `Int` on the wire even though the objects carrying them are
  not, so either absence exempts the row, which also leaves it out of the
  comparison that picks the newest run. An absent run conclusion exempts the row from
  the mark too, but not from that comparison: such a row can still be the newest run,
  and so still drop an older cancelled row. `CheckSuite.conclusion` is null while a
  run is still going, and evidence the host withheld is not evidence a row was
  replaced. Over-reporting costs a turn; hiding a
  live failure costs the watch.
- A published aggregate is one signal in the worst-wins fold, never an override
  of the rows. It is read like any other row: a `PR Readiness` StatusContext with
  state FAILURE is a failing row and makes the verdict red, and one with state
  PENDING keeps the monitor waiting instead of concluding early. What it cannot
  do is subtract information -- a green aggregate does not clear an observed
  failing row, because the aggregate is identified by its context name, a display
  string any status publisher on the pull request can set, and a name anyone can
  write must not be able to remove a failure. The fold keeps the aggregate's
  failure and its pending while granting its green no authority over the rows.
  The problem aggregate authority was reaching for is real and still answered:
  green rows sitting under a still-pending aggregate must not conclude the round
  early. Worst-wins pending already answers it -- a pending aggregate is a
  pending row, so the monitor waits -- without letting a green one subtract a
  failure. Both implementations follow this rule: the structured provider reads
  the aggregate as an ordinary worst-wins row, and the skill's status tool applies
  the same rule.
- A stale reviewer stamp is an entry (`stale:<name>`), not a paragraph.
- An un-dispositioned finding is an entry, so readiness cannot be declared over
  one.
- The stall streak is engine state, so a stuck watch stops itself. `MonitorState`
  carries `stall_digest`, `stall_streak` and `stall_started_at`; `decide_monitor`
  folds them and `monitor_stall_reason` names the stop `verdict_stall`.
- A retained stop is evidence, and an arming tool must not acknowledge an arm it
  cannot apply. Only a SYSTEM-imposed outcome is displaceable by a re-arm; a
  consumer-recorded one (`USER_STOP`, `SESSION_CLOSE`, a quarantined record, an
  outcome this version does not recognise) is preserved, and clearing it is an
  owner-only dashboard action because it destroys audit evidence.
  `monitoring.models.retained_outcome_blocks_rearm` is the one predicate that
  answers this, consumed both by `autonudge._stopped_row_is_replaceable` (defined in
  `autonudge_service/model.py`) at the
  enforcement point and by the `mcp_tools.control` preflight that refuses in band
  before the model ends its turn. What that shared predicate buys is that the
  RULE cannot drift between the two sites; the preflight remains advisory, since
  it fails open on an unreadable record and the turn boundary is what enforces.
  Two copies of the rule is what lets the ack and the applier disagree on the
  classification itself, which is the false-acknowledgement class of bug.

## Adding a new monitored kind

The extensibility test is mechanical: adding a kind must not touch layers 4
through 7.

**What this looks like before consolidation.** On the kernel path,
subclass `irq.Probe`, implement its two required hooks, and add a branch for the
kind to `build` in `probes/__init__.py`. On the structured path, register a
`MonitorKind`, implement the plural `MonitorProbe` contract, and wire that
provider into the controller and/or shadow caller whose capability the registry
declares. A kind that must reach both drivers still pays for both integrations.
The numbered steps that follow describe the unified target, not the current
tree.

**From a downstream edition, without editing core.** A review system the public
core does not know about registers a `MonitorKindPlugin` (its `MonitorKind`
entry, a provider factory and a strict target parser) through
`monitoring.plugins.register_monitor_kind`, from the edition's platform-context
builder so it runs in every process that boots the platform. From then on the
`monitor_watch` validator, target inference and normalization, the persisted
objective check and the controller's default provider table accept the kind.
The limits a registrant must design for:

- The kind is pull-request shaped: its provider returns a
  `PullRequestProbeResult`, and its only objective is `review_ready`.
- Registration must precede controller construction, and must be unconditional:
  a persisted monitor whose kind is absent on a later boot stops as blocked.
- Built-in parsers run first during inference, so a contributed parser cannot
  claim a built-in host's URL; a built-in or duplicate name is refused.
- Transport safety is mostly the registrant's: the core refuses a parsed target
  that is not `https` with a host, and refuses one carrying credentials, but
  applies no host backstop. The built-in `_parts()` checks (pinned host, no
  port, query or fragment) do not run for a contributed parser, so it must pin
  its own host or the core will probe whatever address it returns.
- Owner credentials follow the fail-closed built-in rule by default: never from
  a channel-created monitor, and from a dashboard one only through the recorded
  grant. A registration may set `channel_owner_credentials=True` to take the
  GitHub/GitLab rule instead (owner credentials on every creation surface); the
  controller reads it from the registered plugin on each probe. A registrant may
  set it only when the provider's reads use the owner's own local sign-in, never a
  token or service identity held for anyone else. A kind that sets it must have
  a `parse_target` that pins its own host, as the GitHub and GitLab parsers do:
  that pin is what keeps a chat-armed watch from probing an arbitrary host with
  the owner's sign-in. The shadow path, which has no
  owner-credential gate, is refused to a contributed kind either way.
- The dashboard prefers the gateway's runtime kind vocabulary over the
  checked-in contract snapshot. `monitor_frontend_contract()` lists the live
  kinds -- built-ins plus every contributed one -- and the gateway serves it at
  the cookie-authed read `GET /api/monitor-contract`; the dashboard fetches it
  once and installs its kind list, falling back to the bundled snapshot on a 404
  (an older gateway) or any fetch error. So a contributed-kind monitor shows its
  real state with save and restart enabled under the built-in rules. Before this,
  the dashboard read only the snapshot, which lists the built-ins alone, and a
  contributed-kind monitor was shown as blocked even while it probed.
- A provider factory that raises is logged and fails only its own kind, whose
  monitors then stop as blocked on their first tick.

1. Define the subject type with a stable `identity()`.
2. Register the kind as data in the registry.
3. Implement the plural probe. Emit **named entries**. Do not emit a fingerprint;
   the shared layer derives one.
4. Add nothing to the decision engine. If a new kind seems to need a change
   there, the entry vocabulary is wrong -- express the condition as a key and a
   severity instead.
5. Ship fixtures and a golden entry table: for each fixture, the exact entries
   expected.
6. Prove it: the decision engine's own tests pass **unchanged**. That is what
   demonstrates the kind is pluggable rather than special-cased.

A kind that cannot be added without editing layer 4 is a design defect in this
spec, and should be reported as one rather than worked around with a branch.

#### Reported: the second kernel-path kind could not be added without a shared edit

`work-ledger` was added under the current-tree procedure above and did NOT satisfy
criterion 1 of the acceptance test, so it is reported here rather than worked
around. The shared rule that had to change is how a terminal watch records its
outcome. It read success as `"merged" in verdict.keys` -- the pull-request
probe's own vocabulary -- so any kind that finishes some other way was persisted
as blocked. That is not a work-ledger quirk: it is layer 4 holding one kind's
terminal word as though it were every kind's.

The fix keeps the decision engine free of kind names by moving the vocabulary to
the probes: `probes.terminal_succeeded` tests a verdict's keys against the set of
terminal keys that mean "finished well", and each probe contributes its own. The
engine still asks one question and no kind appears in it. Two details sit beside
that rule in `autonudge_service/gate.py`. A watch is terminal when its observation
says so OR when the kernel's verdict is `irq.Outcome.TERMINAL` (the work-ledger
probe exposes no observation; its only terminal is the kernel's own, for a subject
it cannot name), both in the tick and in `_terminal_still_holds`. And success reads
`observation.merged` first: a pull request's terminal verdict keys are empty, so
`gh-pr` success still comes from the observation, while `probes.terminal_succeeded`
decides keyed kinds. The work ledger contributes `all-accepted`: a board whose every
item is closed ends the watch terminal, and only that key is a success.

Two lessons for the consolidation target. A terminal key is part of a kind's
vocabulary and belongs in the registry row beside its objective, not in a shared
set that every new kind must be added to by hand (today `_TERMINAL_SUCCESS_KEYS`
in `probes/__init__.py`, holding only the pull-request probe's `merged`). And
membership is per OUTCOME, not per kind: this kind's every-item-closed wake is
keyed `all-accepted` when every work item's bar was met and `all-closed` when at
least one was rejected or abandoned, and only the first means finishing well --
so a kind may own several end keys that do not agree with each other.

### The acceptance test

**Structured-path status: implemented.** `github_workflow_run` is registered as
non-public with its own `run_complete` objective; its provider returns the shared
`MonitorProbeResult`, and `run_shadow_probe` consumes it without a
GitHub-workflow branch in the decision layer. `test_github_workflow_run_monitor.py`
and `test_monitor_kind_registry.py` pin the result boundary, objective scoping,
and capability declaration. This proves the three prerequisites above for the
structured path. It does not yet prove driver consolidation, because the `irq`
path remains separate.

The six steps above are a procedure, and a procedure cannot fail. This is the
test, stated so that it can:

**Add a GitHub Actions workflow run as a second kind, and change nothing in the
shared layers.**

That is the right second kind because it shares the credential and the CLI, so it
adds no authentication work, while still being a genuinely different subject: a
different set of terminal states, and an objective that is not `review_ready`.

It passes only if all four hold:

1. No shared decision code changed.
2. No shared result type changed.
3. No shared protocol changed.
4. The decision engine's existing tests pass **unchanged**.

If it cannot pass, the prerequisites were wrong and they get fixed there. A branch
added for the new kind at that moment is not a shortcut -- it is the whole
substrate failing quietly, because the kind after it adds the next branch and the
shared layers become the dispatch table this spec exists to remove.

## What this does not cover

The substrate covers loops with an **external subject to probe**. That is the
whole boundary, and it is deliberate.

A conductor patrolling its own session has no external subject. There is nothing
to fingerprint, no revision that advances, and no host to ask for a verdict, so it
stays on the timer path. That is not a gap to close later. Every guarantee here --
identity, revision, level triggering, per-condition dedupe -- is stated in terms
of a subject, and a substrate whose subject is optional has no subject.

## Anti-patterns

| Pattern | Why it fails |
|---|---|
| One fingerprint per subject | cannot say which of several simultaneous conditions changed, and cannot fold sibling conditions into one wake. Both drivers now carry named conditions instead; the fingerprint survives only as the subject-level comparable a record holds |
| Per-subject probe signature | cannot be batched later without changing every caller |
| Subject knowledge in the decision layer | every new kind then needs a branch there, and the layer stops being testable in isolation |
| Subject state in the state document | the document is a snapshot of delivery bookkeeping; a reader looking for subject state finds timestamps |
| A cron that reacts | no owning slot means deny-by-default tool calls that time out while reporting healthy |
| Conflating a throttle with a fault | a secondary rate limit can be refused while the primary counters read full, so a loop driven off an exit code escalates a transient throttle or treats it as terminal |
| Treating a cycle cap as a finish line | a loop that stops at its cap is indistinguishable from one that converged early, and bills for the difference |

## Known deviation

Every wake re-injects into the **same** session, so its context grows for the
life of the watch. The prevailing pattern elsewhere is a fresh context per wake,
and a durable-execution engine names the timer loop accumulating one history as
an anti-pattern outright. Both current implementations share this deviation, and
it is not resolved here: the change is larger than this consolidation and belongs
in its own proposal. It is recorded so a reader does not mistake the omission for
an argument that same-session wakes are correct.

## The two arming tools read in the wrong order, and the names stay

`monitor_start` arms the in-session timer. `monitor_watch` arms the observation-gated
probe. Read cold, that is backwards: `start` is the generic primary verb, so the older
timer reads as the default way to arm a monitor and the newer, cheaper, zero-token
probe reads as a variant of it. A reader picking by name picks the expensive one.
`patrol` would say what the timer actually does -- a watch waits and reports when a
fact changes, a patrol walks the route every interval whether or not anything did --
and the shipped conductor prompts already use that word for it.

The names stay anyway, and the reason is worth more than the fix would have been.

**A published tool name is a key that other people's persisted records were written
against, and every one of those records is a decision that silently changes meaning
when the key changes.** Restrictions are the dangerous half: a persisted rule naming
a tool that no longer exists does not fail loudly, it stops matching. The capability
the operator switched off comes back on, and nothing at the call site says so.

Kiro Crew resolves tool restrictions at several name-keyed surfaces, at different
lifecycle stages, in different shapes:

| Site | Lifecycle stage | Shape | Reachable from code |
|---|---|---|---|
| `mcp_shared_policy._resolve_tool_policy` | per call, cached per session | `ToolPolicy(excluded, unresolved, detail, included)` from `managedToolPolicy.exclude` (plus the spec's `excludedTools` entries that start with `@`, `*` or `?`; any `excluded` entry so starting, from either source, is matched against `@<server>/<tool>`) and the gateway's `include` (per-server tool sets, present only for a spec that opts in with `managedToolPolicy.honourToolRefs`, or empty for a server the spec names in `managedToolPolicy.excludeServers`) | yes |
| the same function's unresolved returns | before the exclude list is parsed | empty set plus the reason it could not be read; `tools/call` refuses, `tools/list` still lists | nothing to migrate; the refusal is audited per call |
| `acp/kas_agents.to_client_custom_agent` | startup projection, before the session exists | `excludedTools` list relayed to the agent host | yes |
| `acp/session_mcp.session_mcp_disabled_tools` | session projection: Claude `permissions.deny`, codex `rawInput.server`/`tool` | `(server, tool)` pairs, unioned from the agent spec AND the dashboard-written global `mcp.json` | yes |
| `agent_materialization/worker_agent._WORKER_MIRRORED_SHAPES` | derive-time copy | copies the persisted key | copies rather than resolves, so a rewrite here would alter a user's stored value |
| `GET /api/session-tool-policy` | on request | the raw persisted rule | deliberately raw, so an operator can see a stale spelling and re-key it |
| a hand-written block in an on-disk profile | the backend reads the file itself | unknown to this repo | **no** |

The last row is what settles it. `acp/kas_agents.py` projects an on-disk
`permissions` block onto the wire through `kas_permissions.merge_user_permissions`,
which relays the author's rules verbatim or not at all -- it intersects them with the
governance ceiling and never rewrites one. No code here composes that file either, so
no migration can expand a retired name in it and nothing can warn the operator holding
one.

So the best achievable end state for renaming a published tool is a known silent
fail-open that cannot be closed -- not a step on the way to a complete job, but the
complete job's residue. A rename of a published name is therefore a policy migration
with a permanent remainder, not a legibility change, and it should be priced that way
before it is approved rather than discovered one surface at a time.

Weighed against that: the mispick this rename would prevent has not been observed.

What remains available, because none of it is name-keyed: the tool descriptions, this
spec, and the prompts that choose between the two. A caller reading `monitor_start`'s
description learns it is the timer without the name having to carry it.

### Which of the two is the default is an installation's choice

Both arming tools are reachable on a stock install and neither is gated. `GET
/api/monitors` answers its `enabled` field from whether the service object exists
(`handlers/autonudge.py`), not from a key, so there has never been a switch that
turns the structured engine on or off. What was unsettable is which of the two an
arming takes, and the reason follows from the section above: no code chooses, so
the choice is made by the model reading the two descriptions.

`monitoring.prefer_structured_arming` (boolean, default `false`) decides which
side has to justify itself. Off, the structured path is admissible only once the
caller has satisfied itself the objective is fully determined by typed provider
facts. On, a supported pull request is enough and the prompt loop becomes the
exception that needs its own reason, and `monitor_watch`'s own description says
so too. That is the whole extent of the key: it refuses neither tool, moves no
argument in either `inputSchema`, and cannot guarantee which path the agent then
arms -- the text is what it changes, and the text is what its tests measure.

The two positions are NOT two routes, and reading them as a swap of defaults is
the error to avoid: both send evidence the typed provider cannot observe --
comments, advisory review findings -- to the prompt loop. What moves is the
burden of proof. Off leans to the loop whenever the caller is unsure whether the
objective is fully typed-decidable, because that judgement is the precondition;
on, being a supported pull request is the precondition and the loop needs a
positive reason. An installation that wants the cheap path for a few days is
asking for exactly that shift, which is why the key is worth a row in the schema
even though it changes no code path.

It is read in `mcp_tools/control_parts/schemas.py::schemas()`, which is the only place it is
read, and read afresh on every build: `mcp_tools.build_tool_list` rebuilds
descriptors per call rather than caching them, so a Settings write needs no
gateway restart. It does not reach a session already open, because kiro-cli
caches a session's tool list for that session's life. A config read
that raises resolves to the off position, since off is what ships.

The key deliberately does not make `monitor_start` REFUSE a target the structured
engine supports. `monitor_start` takes a free-text message and no typed target,
so a refusal would have to guess from prose which armings were structured-capable;
and `goal-conductor` and `pipeline-conductor` patrol their own session with it as
their primary use, which a prose-matching refusal would break. A preference that
cannot misfire is worth more here than an enforcement that can.

The descriptor is not the only prose that states the choice, and the key moves
only the descriptor. The `kirocrew-dev/babysit` skill, which `config/prompt.md`
points every monitoring request at, carries the same rule in its own words ("Use a
structured monitor only when its typed provider observes every fact needed to
decide the objective"), and that sentence is true in both positions, so it is left
alone rather than made flag-aware. The reason is reach, not effort: a skill is read
only by the agents that load it, while the descriptor is assembled for every session
whatever prompt it runs, so the descriptor is the only copy a single read can
move for all of them. An installation that turns the key on therefore gets the
default restated on the tool list, not rewritten in every prompt.

#### Two costs of making the structured path the default

Both are properties of the engine rather than of the key, and both are what an
operator is actually buying, so the key's help text names them.

**Half of a review-ready objective is invisible to the typed provider.** A
structured observation carries lifecycle, checks, mergeability, review decision,
review-thread counts, a digest over the PR-level comment bodies and, on GitHub,
one over what a person other than the author wrote, and nothing else; `docs/architecture/mcp.md` states the same boundary from the tool's side
("requests that need comments or advisory findings route directly to the finite
legacy tool whose agent turn can inspect them"). On this repository that is not a
corner case: a pull request reaches `readiness: passed` only once every non-PASS
whole-design verdict carries a disposition, and those verdicts live in comment
bodies. The digest wakes the owner when such a body changes, but a green typed
board with an unanswered advisory finding whose text never changed is still
indistinguishable to a probe, which is why that evidence stays on the prompt loop,
whose agent turn reads the bodies, in both positions of this key. The comment-aware
recipes arm that loop gated with `judge: false`: a finding's arrival changes its
reading (a body digest, or the lane's check run finishing) and wakes it, and the
quiet floor re-delivers a turn for one the woken turn left unanswered.

The PR-level comment-body digest is carried as one condition,
`review_comment_bodies:<digest>`, with severity `WAKE` and `resets_on` `NEVER`:
a comment belongs to the conversation, not to the commit under review, so a
force-push must not replay it. The digest is inside the KEY rather than only the
brief, because the engine dedupes per condition key and a stable key with a
changing brief would be masked and never wake again -- a bot rewrites its verdict
in place, so `created_at` does not move and only a digest over the bodies sees the
change. An empty digest carries no condition, and the provider emits an empty
digest on an incomplete comment read, so a page that keeps failing cannot wake the
owner forever. Each comment body is reduced to a fixed-width fingerprint at the
point of retention, so what the probe keeps does not scale with how much a
reviewer wrote and no body text survives into the condition key.

**An armed structured monitor is not freely swappable, though the key is.**
Flipping the key back restores the previous wording on the next tool-list build
and needs nothing else. An already-armed monitor is different:
`monitor_stop` records `MonitorOutcome.USER_STOP`
(`autonudge_service.monitor_records._apply_monitor_user_stop`), and `_stopped_row_is_replaceable` admits
only `BUDGET`, `SUCCESS`, `BLOCKED` and `TARGET_UNAVAILABLE` -- the
system-imposed outcomes. A consumer-recorded stop is retained evidence, and an
unknown outcome fails closed the same way, so the next arm on that session is
refused with "its owner must clear it first from the dashboard's goal popover".
A stop the session's own agent makes on a live watch carries the stop reason
`agent_stop` (a dashboard stop keeps `user_stop`). It does not hold the session:
that session's own `monitor_watch` or `monitor_start` may arm again, for any
target (`monitoring.models.agent_stop_admits_rearm`, read by both service add
paths, the stale-wake check and the tool preflight).
`_stopped_row_is_replaceable` does not read it, so the work-ledger patrol still
answers `user-stopped` over such a record. Before a re-arm replaces such a
record, both add paths make sure its stop record is in
`logs/autonudge_stops.jsonl`. A stop record names its loop id, reason and
`stopped_at`, and only a complete line with all three counts: the line the stop
wrote is reused, and a missing one is written on a line of its own and read
back, and the file holding it is synced to disk. When it is not on file, the
re-arm is refused and the record stays. The gateway's default patrol is not the
session's own re-arm and never replaces such a record. A re-arm over it creates
a new monitor with its own id, its own `created_ts` and fresh budgets, whatever
its target.
The consequence for an operator who turns this key on and then wants one session
back on the prompt loop: the session's agent can make that swap itself, with
`monitor_stop` and then `monitor_start`. After a person's dashboard stop it
cannot, and the remedy is the owner's clear or restart action, never a retry.

## Migration guard rails: characterization and replay

Before any trigger path moves onto a shared event router or scheduler, two
pieces hold today's behaviour in place. Neither changes what runs.

- **Characterization tests** pin what `main` does now, including where it
  differs from a design note: `test/test_char_cron_interval_anchor.py` (an
  `every` job's next run counts from its run's start, `close_run`),
  `test/test_char_cron_timer_poll.py` (the 30 s re-read of `crons.json`),
  `test/test_char_goal_checkin_outcomes.py` (a check-in skips a busy Bot, reports
  `started` whatever `dispatch_hidden_turn` returned, and its prompt goldens under
  `test/fixtures/char_goal_checkin/`), `test/test_char_autonudge_defer_timeline.py`
  (a prompt loop defers and keeps its deadline), `test/test_char_stores_read_in_place.py`
  (loading each trigger store leaves its bytes unchanged),
  `test/test_char_register_hook_answers.py` and
  `test/test_char_work_report_wake_at.py` (`wake_at` defers the stale flag and
  wakes nobody).
- **Replay** (`test/automation_replay.py`, tests only): runs the real
  `CronService` timer on a copy of a fixture `crons.json` over simulated days, on
  a virtual clock, and lists every fire; its load, due test, run claim and result
  merge are the service's. It never writes the copy; a store the service refuses,
  or a window past the fire cap, is refused rather than answered in part. AutoNudge
  restart and cycle rules are pinned on the real service by the characterization
  tests above.
- **Case tests** (`test/test_char_cron_*_cases.py`, `test/test_char_loops_*_cases.py`,
  `test/test_char_inbound_*_cases.py`) cover the edge cases no older test pinned:
  cron Run Now, claims, resume and restart; check-in DST and pause races;
  HEARTBEAT.md; patrol pushes; MCP events and channel-host held pages; webhooks;
  `register_hook` callbacks. Each test names its case in its docstring. Where
  `main` differs from the routing design, the docstring says `Finding:` and the
  test pins what `main` does.
