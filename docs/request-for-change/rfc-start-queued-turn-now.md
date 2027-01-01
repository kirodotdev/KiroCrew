---
title: Start now — the owner starts one queued chat turn ahead of fair admission
summary: "Accepted 2026-12-22 by maintainer bolichen97 in [the ruling on #55507](https://github.com/kirodotdev/KiroCrew/pull/55507#issuecomment-7965724821). Phase 1 (scheduler, service, route, audit, metric) shipped in [#57218](https://github.com/kirodotdev/KiroCrew/pull/57218), with a `{work_id}` body and an `OWNER_RULES` row. Phase 3 (App SDK) shipped in [#60040](https://github.com/kirodotdev/KiroCrew/pull/60040). Phase 2 (dashboard) shipped in [#60042](https://github.com/kirodotdev/KiroCrew/pull/60042), with follow-ups in [#61013](https://github.com/kirodotdev/KiroCrew/pull/61013); re-read at `e7fa7fcfab`. Answers [#55496](https://github.com/kirodotdev/KiroCrew/issues/55496). Verified at `3b6a41bc3d2`: a chat turn queues only in fair admission (`FairScheduler._submit_root`), and the adaptive execution cap (`SubagentManager.set_effective_cap`) bounds subagents and the runner lane, never a chat turn. Proposes an owner-only `POST /api/chat/slots/{slot}/start-now` that admits one queued turn over its limit through a new `FairScheduler.force_admit`, at most 2 such turns at once (apps at most 1), charged back to the scope it went over, with the memory floor, session start gate and MCP spawn gate kept."
status: implemented
author: rnoack1
created: 2026-12-18
last-audited: 2026-12-28
audited-at: e7fa7fcfab
doc-pr: 55507
implementation-prs: [57218, 60040, 60042, 60185, 61013]
tracking-issues: [55496]
supersedes: []
superseded-by: []
---

# RFC: Start now for a queued chat turn

**Status:** `accepted` on 2026-12-22 by maintainer bolichen97, in
[the ruling on #55507](https://github.com/kirodotdev/KiroCrew/pull/55507#issuecomment-7965724821)
(see section 11). Phase 1 shipped in
[#57218](https://github.com/kirodotdev/KiroCrew/pull/57218) and Phase 3 (App SDK,
`ChatSlotSDK.start_now` at level 116) in
[#60040](https://github.com/kirodotdev/KiroCrew/pull/60040), and Phase 2 (dashboard UI) in
[#60042](https://github.com/kirodotdev/KiroCrew/pull/60042).
Phase 1 differs from this text in the places the 2026-12-26 notes in sections 5.2, 5.5,
5.6 and 5.7 name. It answers
[#55496](https://github.com/kirodotdev/KiroCrew/issues/55496). Every claim about the code
was checked at `origin/main` `3b6a41bc3d2`. Citations name a file and a symbol.

## 1. Summary

Fair admission can accept a chat turn and hold it before it starts. The tab then reads
queued (`admission_queued` on the slot row), and nobody can make it go. This RFC adds an
owner-only **Start now**: it takes that one turn out of the fair queue and admits it at
once on one slot above the limit that held it.

The proposal in one table:

| Question (issue)                          | Answer here                                                         |
| ----------------------------------------- | ------------------------------------------------------------------- |
| Where it acts (Q1)                        | Fair admission only. The execution cap does not gate chat turns.    |
| Hard limits it keeps                      | Memory floor, session start gate, MCP spawn gate, a tab mid-turn    |
| Host-wide cap on forced extras            | 2 running at once, a constant                                       |
| Charged back (Q2)                         | Yes. The next normal admission waits until the scope is back under  |
| Who may use it                            | The machine owner only. Not a teammate, an agent or an app token    |
| What a jumped member sees (Q3)            | Their tab stays queued, with one generic line; no chat is named     |
| API                                       | `POST /api/chat/slots/{slot}/start-now`, safe to repeat             |
| App access                                | `ChatSlotSDK.start_now` on the app's own slots; apps hold at most 1 |

## 2. Motivation

### 2.1 Current state

- **What queues a chat turn.** Every chat turn goes through one admission check:
  `POST /api/chat` calls `admit_chat_turn` (`shared_crew/admission_entry.py`), and every
  other producer reaches `gate_turn` (`shared_crew/turn_gate.py`). The scheduler
  (`FairScheduler._submit_root`, `shared_crew/scheduler.py`) admits a root ticket when the
  person's own root slots (`principal_active`) and the Crew's (`crew_active`) both have
  room, and otherwise queues it in that person's FIFO. `_dispatch` admits queued tickets
  in deficit-round-robin order as slots free.
- **Default limits.** `principal_concurrency` defaults to 4 and `crew_concurrency` to 0,
  which `effective_limits` (`config/sections_shared_crew.py`) resolves to `NO_CREW_LIMIT`,
  the knob's ceiling of 1024. So on a default host a turn queues only behind its own
  person's other root work (turns, tasks, workflows, cron runs). A Crew-wide wait exists
  only where the owner set `crew_concurrency`.
- **Feature gate.** `load_shared_crew_config` returns every default unless the Shared Crew
  preview is on, and with admission off `admit_chat_turn` answers `passthrough`. No turn
  is ever queued then, so Start now has nothing to act on.
- **What the tab shows.** `admitted_chat_turn` marks the slot with
  `mark_admission_pending` while the turn waits. `_admission_queued`
  (`dashboard/slot_projection.py`) reads that into the row as `admission_queued`, next to
  `running: true`. The sidebar (`queuedForAdmission` in `SessionRow.tsx`), the chat footer
  (`admissionQueued` in `ChatFooter.tsx`), `ChatEmbed.tsx` and an app's
  `ChatSlotSDK.status` (`STATUS_ROW_FIELDS` in `apps/chat_slot_status.py`) all read it.
- **What a person can do today.** Stop. `cancel_waiting_send` ends a dashboard send that
  still waits; `POST /api/shared-crew/work/{work_id}/cancel` (`api_work_cancel`,
  `shared_crew/routes_admission.py`) ends any accepted work. Nothing promotes one.

### 2.2 Problems

1. An urgent turn waits behind the owner's own long tasks or cron runs, and the only way
   to start it is to stop one of them.
2. An app that shows queued work next to queued chat turns can start its own work early
   but not the chat turns.

## 3. Goals

- One owner action that starts one specific queued chat turn now.
- Every hard limit that protects the host still applies.
- A bounded number of forced turns at once, whatever is clicked or called.
- Every attempt, granted or refused, is audited with who asked and which limit it passed.

## 4. Non-goals

- No priority classes, no reorder UI, no "start all".
- No change to how the scheduler orders normal work.
- Turns waiting for a background-turn permit (`background_queued`, set by
  `run_background_turn` in `dashboard/state_parts/dashboard_services.py` against
  `dashboard.max_background_turns`) are a different gate. They are out of scope,
  and that gate stays strict (decision 7).
- No change to subagents, tasks or workflows.

## 5. Design

### 5.1 Where Start now acts (Q1)

**In fair admission only.** The adaptive controller's execution cap does not gate chat
turns. `AdaptiveController._apply_exec` (`adaptive/controller.py`) moves
`SubagentManager.set_effective_cap` (`subagent_parts/config_surface.py`), and that cap
bounds subagent starts and the `RunnerLane` (`taskq/adapters/runner_lane.py`), which
meters task runner steps and workflow agent calls. No chat-turn path reads it. A Start
now that raised the execution cap would therefore not start the chat turn, and it would
let one more subagent or task step in.

A reorder alone does not help either. With the defaults, the turn waits because its own
person's root slots are full, so moving it to the head of that person's FIFO still leaves
it waiting for a slot to free. Start now has to admit it over the limit.

### 5.2 The mechanism

1. **Scheduler.** A new `FairScheduler.force_admit(work_id) -> SubmitResult`, under the
   scheduler lock:
   - The ticket must be in `_queued`. A parked ticket (`park`, a message waiting behind
     its own session's running turn) or an unknown id answers `REJECTED` with
     `NOT_QUEUED`.
   - It must be a `ROOT` ticket.
   - If `START_NOW_EXTRA_MAX` forced tickets already hold slots, it answers `REJECTED`
     with `START_NOW_LIMIT`.
   - Otherwise it removes the ticket from its person's FIFO (leaving the ring if that
     FIFO empties, exactly as `cancel_queued` does), marks `ticket.forced = True`, and
     activates it with `_activate`. `_activate` already counts the ticket in
     `root_active` and `_crew_root_active` with no limit check, as `hold` does for
     reconciled work.
   - The result names which limits the admission went past: `principal`, `crew`, both,
     or none (a slot freed just before the call).
2. **Service.** A new `AdmissionService.start_now(work_id, *, actor)` in
   `shared_crew/admission_gate.py`:
   - reads the memory floor first, off the loop (section 5.3);
   - calls `force_admit`;
   - runs the existing `_promote(work_id)`, which writes `ADMITTED` with the normal root
     run deadline and sets the waiter's event. `admitted_chat_turn` then revalidates and
     runs the turn exactly as for a normal admission. `QUEUED -> ADMITTED` is already a
     legal move in `TRANSITIONS` (`shared_crew/admission.py`), so no state is added;
   - stores `forced: true` and the passed limits in the work record's `extra`, so a
     restart and the audit both see it.

   _2026-12-26, as shipped in #57218:_ there is no `AdmissionService.start_now` method.
   The service step is the module function
   `start_now(service, work_id, *, memory_reader=None)` in
   `shared_crew/admission_start_now.py`, which the route calls with the service from
   `admission_gate.current_service()`. It takes no actor: the route calls
   `record_attempt` in the same module. The audit row names the actor. The counter
   names no actor: it reports the outcome, reason, passed limits and caller category.
3. **Finding the turn from a tab.** `_PENDING_SLOTS` in `admission_entry.py` is a set,
   and `_WAITING_SENDS` holds only stoppable dashboard sends. `mark_admission_pending`
   grows to keep the slot's admission too, so any pending turn (queue drain, regenerate,
   an app turn) maps to its work id. This is the only lookup Start now adds.

### 5.3 Hard limits it keeps

| Limit                            | How Start now keeps it                                                                                                                                                                                     |
| -------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Memory floor                     | Reads `_host_memory_reading_off_loop` against `spawn_min_memory_gb` (`_spawn_memory_floor_and_cost`, `subagent_parts/start_pricing.py`). Below the floor it refuses with `MEMORY_FLOOR` and the turn stays queued. |
| Session start gate               | Untouched. The turn's runtime start still waits in `SessionStartGate` (`acp/runtime_start.py`, `agent.session_start_concurrency`).                                                                             |
| MCP spawn gate and its ceiling   | Untouched. Start now never calls `set_spawn_capacity` (`mcp_gateway/manager.py`), and `SpawnGate` (`mcp_gateway/admission.py`) clamps to its own floor and ceiling as before.                                  |
| A tab already mid-turn           | Refused. That message is a parked ticket, not a queued one, so `force_admit` answers `NOT_QUEUED`. Starting it would mean steering into the running turn.                                                   |
| Containment                      | Unchanged. `run` still places the turn in its person's slice, and an unavailable slice fails as it does today.                                                                                             |
| Run deadline                     | The forced turn gets the same `root_deadline_seconds` as any root.                                                                                                                                          |

The floor is read only for a forced start, because a forced turn is the one start that
goes past the sized limit. Normal admissions keep their current checks.

**Host-wide cap.** `START_NOW_EXTRA_MAX = 2` in `config/sections_shared_crew.py`, beside
the other fixed limits such as `PRINCIPAL_QUEUE_DEPTH`. It counts forced tickets that
still hold a slot, so a forced turn that ends frees its share. It is a constant, not a
setting, so no config edit can remove the bound (decision 4). Forced tickets an app
started may hold at most 1 of the 2 (`START_NOW_APP_EXTRA_MAX = 1`, decision 5), so an
app can never take both and leave the owner none.

### 5.4 Charge-back (Q2)

**Yes, and it needs no new code.** A forced ticket counts in `root_active` and
`_crew_root_active` like any other. `_dispatch` admits only while
`_crew_root_active < crew_active` and the person has `root_active < principal_active`. So
after a forced start puts a scope at limit + 1, the next slot that frees only brings it
back to the limit, and the next queued turn in that scope waits for the one after.

Example, owner limit 4, four tasks running, turn T queued:

| Moment                 | Owner running | Admitted next      |
| ---------------------- | ------------- | ------------------ |
| Start now on T         | 5             | T, forced          |
| One task ends          | 4             | nothing            |
| Another task ends      | 3             | the next queued turn |

The cost lands on the scope that went over. With the defaults that is the owner's own
queue, so nobody else waits longer. This matches what `hold` already does for reconciled
work ("Nothing new is admitted into a scope until it is back under").

Without charge-back the host would run up to two turns over its sized limits for as long
as they last, and the scheduler would need a second counter that its own limit checks
skip. Section 10 has the trade.

### 5.5 Who may use it, and what others see (Q3)

Permission table. The teammate row is the one exception to the recorded rule that every
admitted person has the owner's rights (decision 1).

| Caller                               | Start now                                         |
| ------------------------------------ | ------------------------------------------------- |
| Machine owner, dashboard             | Yes, on any queued chat turn on the host          |
| Shared Crew teammate                 | No: 403 `owner_only`; the button is not shown     |
| Agent (internal caller)              | No: 403                                           |
| App token on the HTTP route          | No: 403 `app_token_not_allowed`                   |
| App through `ChatSlotSDK.start_now`  | Its own slots only; apps hold at most 1 extra     |
| App on the owner's own chats         | No: no Crew API scope reaches them (decision 6)   |

- **The machine owner only.** In Shared Crew a teammate passes every owner gate
  (`teammate_passes_owner_gate`, `shared_crew/teammate_access.py`), and
  `is_owner_dashboard_request` (`dashboard/handlers/source_providers.py`) answers True for
  one. That follows the recorded decision that each admitted person has the owner's
  rights. Start now is the one control whose whole effect is to trade someone else's wait
  for your own, so this RFC makes its path owner-only for teammates. The maintainers
  accepted this exception (decision 1). _2026-12-26, as shipped in #57218:_ the path is
  the `start_now.use` row in `shared_crew/teammate_rules.py::OWNER_RULES`, which the
  owner gate reads, and the handler adds no second check: teammate rules live in that
  one table. Phase 1 also adds the route to the list of owner-only routes in
  the Shared Crew spec's "What a teammate may do" (`docs/system-specs/modules/shared-crew.md`).
- **Not an agent.** An internal caller (an agent acting through the gateway) is refused,
  so no agent can raise its own priority.
- **Not an app token over HTTP.** The route refuses an app token with
  `app_token_not_allowed`, as `_app_refusal` does for cancel. Apps use the SDK method in
  section 5.6.
- **Any queued chat turn on the host.** The owner may start a member's queued turn too.
  That only helps the member, and the extra is charged to that turn's own person.
- **What a member whose turn was jumped sees.** This happens only when `crew_concurrency`
  is set, because only then do people share a limit. Their tab stays queued. Its queued
  line adds one generic sentence: "The host owner started a turn ahead of the queue." No
  chat title, session or person is named. `GET /api/shared-crew/capacity` gains a
  `start_now` object (`{"in_use": int, "max": int}`) so the capacity panel can say why
  `crew.active` reads above `crew.active_limit`. The owner sees the full audit row; a
  member does not.

### 5.6 API and UI

**Route:** `POST /api/chat/slots/{slot}/start-now`, body `{work_id}`.

_2026-12-26, as shipped in #57218:_ the body names the turn the client showed. With
body `{}`, a retry that lands after that turn finished would force its successor. A
`work_id` that is not the tab's waiting or running turn, or a missing body, answers
409 `not_queued` and forces nothing.

| Case                                                  | Status | Body                                                                                    |
| ----------------------------------------------------- | ------ | --------------------------------------------------------------------------------------- |
| Started by this call                                  | 200    | `{"started": true, "forced": true, "over": ["principal"], "start_now": {"in_use": 1, "max": 2}, "work": {...}}` |
| Already admitted or running (normal admission or an earlier call) | 200 | `{"started": true, "forced": false, "work": {...}}`                          |
| No turn waits on the slot, or it waits behind a running turn | 409 | `code: not_queued`                                                                |
| Two forced turns already run                          | 429    | `code: start_now_limit`, with `start_now`                                               |
| Host memory below the floor or unreadable             | 503    | `code: memory_floor`                                                                    |
| Admission could not load, or the start's write failed | 500    | `code: runtime_error`                                                                   |
| Not the machine owner                                 | 403    | `code: owner_only`                                                                      |
| App token                                             | 403    | `code: app_token_not_allowed`                                                           |
| Unknown slot                                          | 404    | the uniform slot-not-found answer                                                       |

`work` is `AcceptedWork.to_public_dict()`. The call is **safe to repeat without a key**:
the turn can leave `queued` only once, so a second click, a retry after a dropped
response, or a race with a normal admission never forces a second turn. While the named
turn is admitted or running, the repeat answers 200 with `forced: false`. Once that turn
has finished, the repeat answers 409 `not_queued`, because its work id is no longer the
tab's waiting or running turn; a 409 then does not mean the first call failed. No
`Idempotency-Key` is needed. _2026-12-26, as shipped in #57218:_ the 500 row is new; the
route answers `runtime_error` when `admission_gate.current_service()` raises, or when a
failed admission write ended the turn. `NOT_QUEUED`,
`START_NOW_LIMIT` and `MEMORY_FLOOR` join `ReasonCode` and `REASON_HTTP_STATUS` in
`shared_crew/admission.py`.

**UI.** A **Start now** button where the tab already says it is queued: the sidebar row's
queued state and the chat footer's queued line. It shows only when the row reads
`admission_queued` and the viewer is the machine owner. On 200 the row's next push clears
`admission_queued`. On 429 or 503 the button stays and a short line says why ("Two turns
are already started early" / "The host is low on memory"). A teammate never sees the
button.

**Apps.** `ChatSlotSDK.start_now(state, slot) -> dict` (`apps/chat_slot_sdk.py`), behind a
new App SDK level. It applies the same ownership check as `stop_turn`, so an app may start
only its own slots, and it returns the route's body. It shares the host-wide cap of 2,
and apps together hold at most 1 of it (decision 5); a second app start while one
app-forced turn holds a slot answers 429 `START_NOW_LIMIT`. An
app's own slots run as the automation person, so the extra is charged there. An app's
board that lists the owner's own chats links the owner to that tab, where the owner
clicks Start now; this RFC adds no Crew API scope that reaches the owner's chats
(`INSTALLED_SCOPES` in `apps/crew_api_grant.py` leaves the chat list out for that reason).
That line was accepted (decision 6).

### 5.7 Logging and metrics

- **Audit.** A new `ActionType.START_NOW` (`shared_crew/contracts.py`), written with
  `schedule_action_audit` (`shared_crew/audit.py`) for every attempt: initiator, session,
  target work id, outcome (`applied`, `rejected`), and in `extra` the passed limits, the
  extras in use, and the refusal code. No prompt text.
- **Log.** One `info` line per granted start: work id, slot, passed limits, extras in use.
  One `info` line per refusal with its code.
- **Metric.** A counter `kirocrew.shared_crew.start_now` through `emit_counter`
  (`metrics/events.py`), with closed-enum attributes only: `outcome` (`started`,
  `already_started`, `refused`), `reason` (`none`, `not_queued`, `start_now_limit`,
  `memory_floor`, `owner_only`, `app_token`), `over` (`none`, `principal`, `crew`,
  `both`), `caller` (`dashboard`, `app`).

_2026-12-26, as shipped in #57218:_ a `runtime_error` attempt (the 500 row in section
5.6) writes audit outcome `failed`. The counter's `outcome` adds `failed`, its `reason`
adds `runtime_error`, and its `caller` adds `internal` for a refused agent caller. These
values are `OUTCOME_FAILED`, `ReasonCode.RUNTIME_ERROR` and `CALLER_INTERNAL` in
`shared_crew/admission_start_now.py`.

### 5.8 Restart

A forced ticket's `forced` mark lives in the record's `extra`. Reconciliation
(`_reconcile_one`) already keeps running work's slot through `hold`, even over a limit.
The new code counts a held ticket whose record says `forced` toward
`START_NOW_EXTRA_MAX`, so a restart cannot reset the cap to zero while two forced turns
still run.

## 6. Migration plan

Each phase is one PR and can be dropped on its own.

**Phase 1: scheduler, service, route, audit, metric.** Exit criteria:
- `force_admit` admits a queued root over `principal_active` and over `crew_active`, and
  refuses a parked ticket, a child ticket, an unknown id, and a third forced ticket while
  two hold slots.
- After a forced start, one release admits nothing in that scope and the next release
  admits the queue head.
- DRR order of every other person's queue is unchanged by a forced start.
- The route answers each row of the table in section 5.6, including 403 for a teammate,
  an internal caller and an app token.
- Two concurrent calls on one slot produce exactly one `forced: true`.
- A restart with one forced turn running leaves `in_use` at 1.

**Phase 2: dashboard UI.** Depends on phase 1. Exit criteria: the button renders only for
`admission_queued` plus the machine owner; it is absent for a teammate; 429 and 503 show
their line and keep the button; the member's queued line shows the generic sentence when
`start_now.in_use > 0` and `crew_concurrency` is set.

**Phase 3: App SDK.** Depends on phase 1. Exit criteria:
`ChatSlotSDK.start_now` starts the app's own queued slot; a foreign or owner slot gets the
uniform not-found answer; a second app start while one app-forced turn holds a slot is
refused with `START_NOW_LIMIT`; the new level is listed in `apps/app_sdk_level.py`.

## 7. Test plan

- **Scheduler unit tests** (`FairScheduler`, injected clock): every `force_admit` case
  above; charge-back over both scopes; ring and deficit state after a forced removal
  matches `cancel_queued`; `snapshot` reports forced tickets.
- **Service tests:** `start_now` writes `ADMITTED` and the waiter runs; memory floor below,
  at and above the reading, and an unreadable reading, with the reader injected;
  `extra.forced` written; restart reconcile counts it.
- **Route tests:** each status in section 5.6; owner, teammate (SSM guest, relay,
  tailnet), app token, internal caller, Unknown actor; admission off answers
  `not_queued`.
- **Mutation checks** the PR description should show: dropping the extras check, skipping
  the memory read, or letting `force_admit` accept a parked ticket each fails a test;
  changing `START_NOW_EXTRA_MAX` from 2 to 3 fails only the test that names the constant.
- **Frontend tests:** the button's visibility, its states and the member's line.
- **Audit and metric tests:** one audit row per attempt with no prompt text; every metric
  attribute value is in its closed set.
- **Pod check:** with `principal_concurrency` 1, a running turn in tab A and a queued turn
  in tab B, Start now on B runs both, and a queued turn in tab C waits until both end.

## 8. Backward compatibility

Everything is additive: a new route, a new field on the capacity answer, new reason
codes, a new audit type and a new SDK level. With fair admission off nothing is ever
queued and the route answers `not_queued`. An app that does not check the new level never
calls the method.

## 9. Security considerations

- Owner-only is the `start_now.use` row in `OWNER_RULES`, which the owner gate reads; the
  handler refuses an app token and an internal caller itself. A teammate, an agent and
  an app token are each refused.
- The cap of 2 is a constant, so repeated clicks or a looping app cannot push the host
  further over its limits.
- The memory floor fails closed: an unreadable reading refuses the forced start and the
  turn keeps waiting.
- The member notice names nothing, so it reveals no chat or person.
- Audit rows carry ids, codes and counts, never prompt text.

## 10. Alternatives considered

| Alternative                                   | Why not                                                                                               |
| --------------------------------------------- | ----------------------------------------------------------------------------------------------------- |
| Raise the execution cap                       | It gates subagents and runner-lane steps, not chat turns (section 5.1).                              |
| Reorder only                                  | With the defaults the turn waits for its own person's slot; moving it up starts nothing.             |
| Raise `principal_concurrency` for a while     | Adds room that `_dispatch` fills in queue order, so the owner cannot choose which turn starts, and it must be put back by hand. |
| No charge-back                                | The host runs over its sized limits for the forced turns' whole life, and the scheduler needs a second counter its checks skip. |
| A work-id route beside cancel                 | The tab knows its slot, not the work id, for every turn not sent from the composer.                   |
| Let teammates use it (follow the role rule)   | Any admitted person could then jump any other person, which removes what fair admission is for.      |

## 11. Decisions

Maintainer bolichen97 accepted the design on 2026-12-22, in
[the ruling on #55507](https://github.com/kirodotdev/KiroCrew/pull/55507#issuecomment-7965724821),
and answered each open question as this RFC recommended:

1. **Teammates.** Start now is machine-owner only. Its route joins
   `is_owner_only_for_teammates`; the permission table in section 5.5 records the exception.
2. **Charge-back.** On. A forced turn is paid back from the next normal admission in its
   scope (section 5.4).
3. **Member notice.** A member whose turn is jumped sees the one generic sentence only.
4. **The cap.** 2 forced turns host-wide, a constant, not a setting.
5. **Apps' share.** Apps together hold at most 1 of the 2.
6. **The owner's chats on an app's board.** No Crew API scope lets an app start the
   owner's chats; the board links the owner to the tab.
7. **Background-turn waits.** Out of scope; that gate stays strict for now.
8. **Unreadable memory.** Fail closed: Start now is refused with `MEMORY_FLOOR`.
