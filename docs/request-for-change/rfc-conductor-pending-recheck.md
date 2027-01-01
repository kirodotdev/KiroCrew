---
title: Conductor pending recheck -- a pending acceptance says when to look again, and the patrol wakes then
summary: "Accepted 2026-11-28 by maintainer bolichen97 in [the decision on #44149](https://github.com/kirodotdev/KiroCrew/issues/44149#issuecomment-7247443479). Built by the pull request that closes [#44149](https://github.com/kirodotdev/KiroCrew/issues/44149): `work_ledger_record` takes an optional `pending_wake_at` on a `pending` verdict (the record schema refuses it anywhere else, the store applies `wake_at`'s time rules), the item, the `work/recorded` entry and the work fold carry it, and the work-ledger probe raises one `recheck:<time>` wake once `is_recheck_due` holds."
status: implemented
author: kirocrew agent session, directed by bolichen97
created: 2026-11-28
last-audited: 2026-11-28
audited-at: 8c8a2d7d3e
doc-pr: null
implementation-prs: []
tracking-issues: [44149]
supersedes: []
superseded-by: []
---

# RFC: Conductor pending recheck

- Status: implemented. Maintainer bolichen97 chose this design on 2026-11-28, over the alternatives in section 6, in [the decision on #44149](https://github.com/kirodotdev/KiroCrew/issues/44149#issuecomment-7247443479). This document landed on its own first, as GOVERNANCE.md asks of an RFC, because it adds a field to the conductor's `work_ledger_record` contract and to a crew-log entry. The pull request that closes #44149 builds sections 3.1 to 3.4: the due check is `is_recheck_due` in `src/kiro_crew/work_ledger_rules.py`, and the pairing refusal is the record schema's own check.
- Amends [rfc-conductor-work-ledger.md](rfc-conductor-work-ledger.md) in the two places section 3 names: the item gains one conductor-owned field, and its "Wake gate and liveness" section gains one wake that a conductor's own write schedules.
- Related: [rfc-work-report-wake-at.md](rfc-work-report-wake-at.md) gave the WORKER a declared time on `progress`; this gives the CONDUCTOR one on a `pending` verdict, with the same rules. That document is not changed.
- Measured at `8c8a2d7d3e`.

## 1. Problem

A worker reports `done` on an item whose acceptance is `pr_checks` or `pr_merged`. The conductor runs `accept_eval`, the checks are still running, and the answer is `pending`. The conductor records `work_ledger_record` `action=verdict` `verdict=pending` and ends its turn, as `references/verify-done.md` in the goal-conductor skill says.

Nothing then wakes it until the patrol's floor turn:

1. The work-ledger probe raises nothing a `pending` verdict produces. Its item wakes are a worker's report (`is_actionable_event` in `src/kiro_crew/ledger_wake.py`), a report that never arrived, and a stall; its other wakes are about the host and a finished board. A verdict is the conductor's own write, and after `done` with a non-`fail` verdict the item is not stale.
2. The probe's `revision` counts only worker-owned fields, so the board reads unchanged and the gate skips each tick until the quiet floor: `_IDLE_LEDGER_QUIET_FLOOR`, which equals `_MAX_QUIET_STREAK` (10 ticks) in `src/kiro_crew/autonudge_service/gate.py`. At the 300 s `PATROL_INTERVAL_SECS` in `src/kiro_crew/conductor_patrol.py` that is about 50 minutes, idle or not.

The reporter measured the recheck at 48.9 and 50.0 minutes after the pending turn, while the merge gate cleared in minutes. Work that waits on the item waits too. A chat holds one automation, so the conductor cannot arm a second, shorter loop beside its patrol, and `gate=false` costs a turn every five minutes for the life of the project.

## 2. Goals and non-goals

Goals:

- A conductor that records `pending` can say, as data, when the condition should have settled.
- The patrol wakes the conductor once when that time comes, with no model turn and no network call before it.
- A patrol that never sets the field behaves exactly as today.

Non-goals:

- **Event waits** ("when CI finishes"). The gateway does not poll GitHub for an acceptance, for the reason in rfc-work-report-wake-at.md section 5; the conductor picks a recheck time instead.
- Any change to the gate, `_quiet_floor`, the idle floor, which worker statuses wake the conductor, the stall token, or the worker's `wake_at`.
- Building the worker-side `wait_due` wake of rfc-work-report-wake-at.md section 3.3.

## 3. Design

### 3.1 The field

`work_ledger_record` takes an optional `pending_wake_at`: an ISO-8601 instant with a zone.

| Rule | Refusal |
|---|---|
| Legal only with `action=verdict` and `verdict=pending` | `invalid_value`, field `pending_wake_at` |
| Must parse as an ISO-8601 instant with a zone | `wake_at_invalid` |
| Must be in the future | `wake_at_in_past` |
| At most 24 h ahead | `wake_at_too_far` |

The time rules and codes are `work_report`'s (`_require_wake_time` in `src/kiro_crew/work_ledger_rules.py`, which `_require_wake_at` calls after its `progress` check, the worker's alone). A refusal writes nothing, like every other `work_ledger_record` refusal. The 24 h cap matches `PENDING_BUDGET_SECS`: past it the item is `pending_overdue`, and the conductor re-arms it once, then closes it, without asking (`is_pending_overdue`).

One name end to end (the tool, the item, the crew-log entry, `work_ledger_read`), beside `pending_since`, so it never reads as the worker's `wake_at` on the same item.

### 3.2 Where it is stored

- The ledger item (`WorkItem` in `src/kiro_crew/work_ledger_records.py`) gains `pending_wake_at: str | None`, conductor-owned. The `verdict` branch of the conductor write in `src/kiro_crew/work_ledger_writes.py` sets it from the call and REPLACES it on every verdict: a `pending` verdict without the field clears it, and so does any other verdict. `accept` (a new bar) clears it, as it clears `pending_since`, and a closed item never wakes.
- The crew-log `work` entry (`src/kiro_crew/crew_log/entry_types_ledgers.py`) declares it as an optional string, and the work fold (`src/kiro_crew/crew_log/projection_work.py`) carries it, so a rebuild restores it; the projection's state version moves as it did for `pending_since`. An old entry folds to `None`. A build reverted past this change folds such an entry and drops the key, because the fold reads the keys it knows and append-time validation does not run on read. So this is not a one-way door.
- `work_ledger_read` returns it.

### 3.3 The wake

The work-ledger probe (`_item_observations` in `src/kiro_crew/probes/work_ledger.py`) does one more check per open item per tick: `status == "done"`, `verdict == "pending"`, `pending_wake_at` set, and `now >= pending_wake_at`. Then it raises one WAKE.

- It spends the token `recheck:<pending_wake_at>` through the existing `_spend`, with `replaces="recheck:"`. A re-read never wakes twice; a later `pending` record with a new time can wake again; the item's hourly wake budget applies.
- Nothing else cancels it. A `decide`, an `ask`, a person's steer or a forwarded remote decision does not change what `accept_eval` will read, so none of them puts the item back on the floor. A worker report that is not `done` takes the item off `done`, and a fresh `done` wakes the conductor by itself.
- A WAKE is delivered as a report or stall wake is, so the idle floor does not hold it back. The wake arrives at the first patrol tick at or after the time.
- A new brief in `src/kiro_crew/ledger_wake.py`, next to `stall_brief`, says which item's acceptance recheck is due and to run `accept_eval` for it.

This is the amendment to rfc-conductor-work-ledger.md's "a gate that wakes on its owner's writes never sleeps". The verdict write still wakes nobody. It records a time, and the wake comes at that time, once.

### 3.4 Conductor text

- `work_ledger_record`'s tool description in `src/kiro_crew/mcp_work.py` names the field and its rules.
- The goal-conductor skill, `references/verify-done.md`, where a `pending` answer is recorded: set `pending_wake_at` to when the condition should have settled (a check run: a few minutes). If it reads `pending` again, set a later time, doubling the wait. After about an hour, leave the field off so the patrol's floor turn rechecks. Never set it on a `human_approval` item, which reads `pending` until a person answers.
- `src/kiro_crew/docs/work-ledger.md` gains the field row and one paragraph; [monitor-architecture](../system-specs/modules/monitor-architecture.md) gains the wake next to its report and stall wakes.

## 4. Behaviour on the reported case

| Time | Today | With `pending_wake_at` |
|---|---|---|
| t | `done`; `accept_eval` says `pending`; verdict recorded | the same, with `pending_wake_at = t + 5 min` |
| t + 5 min | quiet tick | one recheck wake; `accept_eval` says `pass`; item closed `accepted` |
| t + 50 min | floor turn; `accept_eval` says `pass` | (long since closed) |

## 5. Cost

Each recheck is one conductor turn. A conductor that sets the field on every `pending` pays for the turns it asked for; the backoff text in section 3.4 keeps that to a handful per item, and the 24 h pending budget ends it. The per-item budget (`MAX_WAKES_PER_ITEM_PER_HOUR`, 12) is one wake per patrol tick, so it is no bound by itself, and a recheck spends it like a report does. A patrol that never sets the field spends nothing more. The field is opt-in per call; once the skill text asks for it, it is the usual path for a `pending` check run.

The 2026-11-04 decision that conductors stay simple is about the MCP servers and skills a conductor mounts. An optional field on Crew's own ledger tool is neither, so that decision is unchanged.

## 6. Alternatives considered

| Option | Why not chosen |
|---|---|
| A shorter floor (for example 2 ticks) while any open `done` item reads `pending` | No new field, but every gated patrol with a pending item spends about five times the turns for up to a day, with no way to opt out. Turns are spent on a timer rather than at a declared time, the cost for which rfc-work-report-wake-at.md section 6 declined a time-bucketed re-wake in the worker case. |
| Treat a `done` item with no final verdict as not idle | Changes nothing alone: the idle floor and the shipped floor are both 10 ticks. |
| Let a work-ledger watch also wake on the item's pull request | An event wait that polls the forge (out of scope, as above); `also_wake_on` is a pull-request-watch field and wakes on a merge or close, not on checks finishing. |
| A second, short loop beside the patrol, `wait`, or a different patrol interval | A chat holds one automation; conductors patrol with `monitor_start`, never `wait`, and a `wait` holds the chat; the work-ledger interval is fixed. |
| Reuse the worker's `wake_at` on the item | One field with two writers: every worker report clears it, and the board and crew log describe it as the worker's. |

## 7. Size and files

About 80 to 150 lines of non-test code, plus tests.

| File | Change |
|---|---|
| `src/kiro_crew/validation_parts/opt_in_server_schemas.py`, `src/kiro_crew/mcp_work.py` | schema field, tool description, pass-through |
| `src/kiro_crew/dashboard/handlers/work_ledger_conductor.py`, `work_ledger_recording.py`, `work_ledger_read.py` | carry it on the record route, the crew-log entry and the read |
| `src/kiro_crew/work_ledger_writes.py`, `work_ledger_records.py`, `work_ledger_rules.py`, `work_vocab.py` | write, store and check it |
| `src/kiro_crew/crew_log/entry_types_ledgers.py`, `projection_work.py`, `projection_registry.py`; the generated `docs/reference/crew-log/session-types.md` | entry field, fold, state version |
| `src/kiro_crew/probes/work_ledger.py`, `src/kiro_crew/ledger_wake.py` | the wake and its brief |
| `src/kiro_crew/builtin_skills/goal-conductor/references/verify-done.md`, `src/kiro_crew/docs/work-ledger.md`, `docs/system-specs/modules/monitor-architecture.md` | text |

## 8. Tests the implementation must carry

- A gated work-ledger loop whose only open item is `done` with a `pending` verdict carrying `pending_wake_at` T gets its next turn at the first tick at or after T: one wake, none before T, none on a re-read.
- A later `pending` record with a new time wakes again; one without the field, any other verdict and `accept` clear it; a closed item never wakes.
- Each refusal in section 3.1, and that a refused call writes nothing.
- A crew-log rebuild restores the field; an old entry folds to `None`.
