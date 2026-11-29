---
title: Pending-verdict wake time -- a conductor whose acceptance check reads pending says when to look again
status: draft
author: leonlaiyc, with Claude Code
created: 2026-11-29
last-audited: 2026-11-29
audited-at: 1df12af510
doc-pr: null
implementation-prs: []
tracking-issues: [44149]
supersedes: []
superseded-by: []
---

# RFC: Pending-verdict `pending_wake_at`

- Status: draft. The maintainer Bolin Chen (@bolichen97) chose this design on [#44149](https://github.com/kirodotdev/KiroCrew/issues/44149) on 2026-11-28: a `pending` verdict may carry an optional `pending_wake_at`, with the same rules as `work_report`'s `wake_at`, and the work-ledger patrol wakes once at the first tick at or after that time while the item is still `done` and `pending`. That decision also asks for this short design note to land first as its own pull request, with the implementation following it. Sections 3.1 to 3.4 fill in what the decision leaves open (refusal codes, the clearing rules, the wake token and brief, the text changes); acceptance of those details is requested on this document's pull request. Nothing is built.
- Amends [rfc-conductor-work-ledger.md](rfc-conductor-work-ledger.md) (the `work_ledger_record` `verdict` action) in the one place section 3 names.
- Related: [rfc-work-report-wake-at.md](rfc-work-report-wake-at.md) is the worker-side twin this mirrors: the same rules, the same one-shot token shape, the same reason a time wait is data and not a model turn. [rfc-conductor-default-patrol.md](rfc-conductor-default-patrol.md) owns the patrol text this changes.
- Measured at `1df12af510`.

## 1. Problem

When the conductor's `accept_eval` answers `pending` on a `done` item (a pull request whose checks are still running), the conductor records `work_ledger_record action=verdict verdict=pending` and ends its turn. Nothing then wakes it before the floor turn:

1. A `done` item with a recorded verdict is not stale. `is_stale` in `src/kiro_crew/work_ledger_rules.py` only flags an item whose last word leaves the move with the worker, and `done` leaves it with the conductor. So the probe raises no stall wake.
2. A verdict moves no revision the gate reads. `worker_report_revision` in `src/kiro_crew/probes/work_ledger.py` digests worker reports only, on purpose: the conductor's own writes are things it already knows. So after the pending turn the ledger reads idle (`_ledger_is_idle` in `src/kiro_crew/autonudge_service/gate.py`).
3. An idle work-ledger watch waits `_IDLE_LEDGER_QUIET_FLOOR` quiet ticks (10) before its floor turn. At `PATROL_INTERVAL_SECS` (300 s, `src/kiro_crew/conductor_patrol.py`) that is about 50 minutes.

The issue measured it twice: the re-check came 48.9 and 50.0 minutes after the pending turn. Real merge gates usually clear in minutes, so a finished item sits unaccepted, and everything that depends on it waits, for most of an hour. A chat holds one automation, so the conductor cannot arm a second, shorter loop beside its patrol.

## 2. Goals and non-goals

Goals:

- A conductor that records `pending` can say, as data, when the check is worth reading again.
- The patrol wakes the conductor once at that time, with no model turn and no network call before it.

Non-goals:

- Changing the quiet floor, `_IDLE_LEDGER_QUIET_FLOOR`, or the floor turn of any watch that does not set the field. A shorter floor for every pending item would spend turns on every slow check; that is the alternative the decision rejected.
- Polling the check itself from the gateway. `accept_eval` still runs only in a conductor turn, for the reason [rfc-work-report-wake-at.md](rfc-work-report-wake-at.md) section 5 gives: a gateway poll spends the same API budget the wait is often about.
- Changing `pending_since`, `PENDING_BUDGET_SECS` or `is_pending_overdue`.
- Any change to the worker's `wake_at`, the `wait_due` wake that RFC still owes, or `monitor_start`.

## 3. Design

### 3.1 The field

`work_ledger_record` with `action=verdict` takes an optional `pending_wake_at`: an ISO-8601 instant with a zone. The rules are `wake_at`'s (`_require_wake_at` in `work_ledger_rules.py`), read against the verdict instead of the report status:

| Rule | Refusal |
|---|---|
| Legal only with `action=verdict` and `verdict=pending` | `pending_wake_at_requires_pending` |
| Must parse as an ISO-8601 instant with a zone | `pending_wake_at_invalid` |
| Must be in the future | `pending_wake_at_in_past` |
| At most 24 h ahead (`MAX_WAKE_AT_SECS`) | `pending_wake_at_too_far` |

A refusal writes nothing, like every other `work_ledger_record` refusal. The 24 h cap equals `PENDING_BUDGET_SECS`, so a wake time can never point past the moment the item would read `pending_overdue` anyway. The implementation shares one checker between the two fields rather than copying `_require_wake_at`: the rules are the same rules, and two copies would drift.

The field is accepted on every pending verdict, `human_approval` bars included; the decision names no extra rule, and on a `human_approval` item a wake only re-runs `accept_eval`, which reads the person's answer or the same `pending`. The goal-conductor text (section 3.4) tells the conductor to set it for bars that move on their own, such as `pr_checks` and `pr_merged`.

### 3.2 Lifetime

`pending_wake_at` is conductor-owned and lives beside `pending_since` on the item:

- Every `verdict` write replaces it, so a later `pending` without it clears it and a later `pending` with a new time replaces it.
- Any verdict other than `pending` clears it, in the same branch of `_write_item_action` (`src/kiro_crew/work_ledger_writes.py`) that clears `pending_since`.
- `accept` (a new bar) clears it with `pending_since`, because the wake belonged to the bar that read pending.
- A worker report does not touch it. `apply_worker_report` reaches only worker-owned fields, and section 3.3's `done` condition already stops a wake once the worker's status moves.

### 3.3 The wake

The work-ledger probe (`_item_observations` in `src/kiro_crew/probes/work_ledger.py`) does one more check per open item per tick: if `status == "done"`, `verdict == "pending"`, `pending_wake_at` is set and `now >= pending_wake_at`, it raises one `WAKE` observation.

- It spends the token `pending_due:<pending_wake_at>` through the existing `_spend`, with `replaces="pending_due:"`. So one time wakes once, a re-read never wakes twice, a new time can wake again, and the per-item budget (`MAX_WAKES_PER_ITEM_PER_HOUR`) still applies.
- It is a timestamp compare on fields the probe already reads. No network call and no model turn until the time comes; the ticks before it stay quiet and cost nothing.
- A `WAKE` is delivered at once, like a stall wake, so the idle floor does not hold it back. Granularity is the patrol interval: the wake lands on the first tick at or after the time.
- A new `pending_due_brief` in `src/kiro_crew/ledger_wake.py`, beside `stall_brief`, writes structural text only, for the reason `wake_brief` gives: `[work-ledger wake] item=<id> reason=pending_due status=done`. Naming `status=done` matters: the patrol text already skips `work_ledger_read` for a wake that names a done item and goes straight to `accept_eval`.

### 3.4 Storage, readers and text

- `WorkItem` in `src/kiro_crew/work_ledger_records.py` gains `pending_wake_at: str | None`, serialized only when set, so an item that never set it is stored exactly as before.
- The crew-log verdict entry (`src/kiro_crew/crew_log/entry_types_ledgers.py`) gains an optional `pending_wake_at` string beside `pending_since`, and the work fold (`src/kiro_crew/crew_log/projection_work.py`) carries it in its `verdict` and `accept` branches, so `work_ledger_rebuild` restores it. An old entry without it folds to `None`. The recording and conductor handlers (`src/kiro_crew/dashboard/handlers/work_ledger_recording.py`, `work_ledger_conductor.py`) carry it wherever they carry `pending_since`.
- `work_ledger_read` returns it on the item.
- The `work_ledger_record` schema (`src/kiro_crew/validation_parts/opt_in_server_schemas.py`) and tool description (`src/kiro_crew/mcp_work.py`) gain the field and its rules.
- `PATROL_MESSAGE` in `conductor_patrol.py`: "record any other answer with work_ledger_record action=verdict" gains "; on a pending answer whose check moves on its own, set pending_wake_at to when it is worth reading again". The previous text joins `SHIPPED_PATROL_MESSAGES`, so a loop armed with it is still recognised as the patrol.
- goal-conductor `SKILL.md`, step 3: the same sentence beside "any other answer `action=verdict`".
- `src/kiro_crew/docs/work-ledger.md`: the field, its rules and its wake, under the `pending` verdict.

## 4. Behaviour on the issue's case

| Time | Today | With `pending_wake_at` |
|---|---|---|
| t | `accept_eval` reads `pending`; verdict recorded; turn ends | the same, with `pending_wake_at = t + 10 min` |
| t + 5 min | quiet tick | quiet tick |
| t + 10 min | quiet tick | one `pending_due` wake; `accept_eval` reads `pass`; item closes |
| t + ~50 min | floor turn; `accept_eval` reads `pass` | (closed long ago) |

A conductor that guesses too early pays one turn that reads `pending` again and may set a later time. One that sets no time behaves exactly as today.

## 5. Alternatives considered

| Option | Why not chosen |
|---|---|
| A shorter idle floor while any item reads `pending` | Spends a conductor turn every few ticks on every slow check, including the ones that take hours, and undoes the cost the floor exists to save. |
| A second, short `monitor_start` loop beside the patrol | A chat holds one automation, so the conductor cannot arm it. |
| Poll the pull request's checks from the gateway | Moves `accept_eval` out of the conductor turn and spends the API budget the wait may be about (section 2). |

## 6. Size and files

About 60 to 100 lines of non-test code, plus tests.

| File | Change |
|---|---|
| `src/kiro_crew/work_ledger_rules.py` | the shared time checker and the four refusals |
| `src/kiro_crew/work_ledger_records.py` | `WorkItem.pending_wake_at`, the refusal codes, serialise and load |
| `src/kiro_crew/work_ledger_writes.py` | write and clear it in `_write_item_action` and `accept` |
| `src/kiro_crew/validation_parts/opt_in_server_schemas.py`, `src/kiro_crew/mcp_work.py` | schema field and tool description |
| `src/kiro_crew/dashboard/handlers/work_ledger_conductor.py`, `work_ledger_recording.py` | carry it to the crew log and the reply |
| `src/kiro_crew/crew_log/entry_types_ledgers.py`, `projection_work.py` | entry field and fold |
| `src/kiro_crew/probes/work_ledger.py`, `src/kiro_crew/ledger_wake.py` | `pending_due` wake and its brief |
| `src/kiro_crew/conductor_patrol.py`, `builtin_skills/goal-conductor/SKILL.md`, `src/kiro_crew/docs/work-ledger.md` | text |

## 7. Tests the implementation must carry

- Each refusal in section 3.1, and that a refused verdict writes nothing.
- A `pending` without the field clears an earlier one; a new time replaces it; a non-pending verdict and an `accept` clear it.
- The probe raises exactly one `pending_due` wake when `now >= pending_wake_at`, none before, none on a re-read, and none once the item is no longer `done` or no longer `pending`.
- A new `pending_wake_at` can wake again.
- A ledger with no `pending_wake_at` gets the same ticks and the same floor turn as today.
- A crew-log rebuild restores the field; an old verdict entry without it folds to `None`.
