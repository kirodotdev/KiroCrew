---
title: Schedule workspace redesign — Operations Inbox, time runway, and Run Ledger
summary: "Nothing built; it changes no code. Verified at `c1740eb61f`: `SchedulePage` still owns List, Calendar, and Executions; List is the six-column, `948px`-minimum table from [#53053](https://github.com/kirodotdev/KiroCrew/pull/53053), whose `JobWhen` cell puts next timing or current state above the last run; `WeekGrid` expands forecast dots locally; `ExecutionsView` pages completed runs through `api_cron_history_all`; and `CronRunRecord` stores no owner, Bot, app, session, or route snapshot. Proposes Operations Inbox, a fixed NOW-centered runway backed by an authorization-scoped server preview, Run Ledger, and detail-only redacted route labels. The owner chose one atomic implementation PR; maintainer acceptance is still required. Tracks [#52885](https://github.com/kirodotdev/KiroCrew/issues/52885)."
status: draft
author: LundyLife
created: 2026-12-14
last-audited: 2026-12-15
audited-at: c1740eb61f6e29f8dfce0945fdc861e6eb55eb6e
doc-pr: null
implementation-prs: []
tracking-issues: [52885]
supersedes: []
superseded-by: []
---

# RFC: Schedule workspace redesign — Operations Inbox, time runway, and Run Ledger

**Status:** draft. Nothing is built. Verified against `main` at
`c1740eb61f6e29f8dfce0945fdc861e6eb55eb6e`. This document answers
[#52885](https://github.com/kirodotdev/KiroCrew/issues/52885), a `tier:T3`
request that maintainer bolichen97 asked to take through design review before
implementation.

**Owner decisions (2026.12.14):** the implementation is one atomic PR;
Calendar opens on a fixed window around NOW; occurrences come from a bounded,
authorization-scoped server preview that reuses scheduler logic; and Run detail
shows redacted route labels while collection rows carry none.

**Decision requested:** a maintainer accepts, changes, or declines the complete
design below before implementation starts.

## Summary

Replace the Schedule page's three dense views with one coordinated workspace:

- **List becomes Operations Inbox:** a scope rail, a compact health-first job
  collection, and a persistent job inspector on wide screens. Narrow screens
  use job cards and a focus-trapped detail sheet.
- **Calendar becomes a time runway:** expected occurrences are named cards on a
  fixed window around NOW, grouped by Bot or folder. A bounded server preview
  reuses scheduler logic. Narrow screens use a complete linear agenda rather
  than a horizontally scrolling plot.
- **Executions becomes Run Ledger:** live Running and Waiting jobs sit above a
  grouped record of completed runs. A persistent run inspector separates
  Summary, Error, and Logs/Trace.

The three views share one object grammar:

- A **Job** is saved work with an owner and cadence.
- An **Occurrence** is a job's expected place in time. It is a forecast, not a
  reservation or a persisted run.
- A **Run** is one actual attempt with a start, finish, trigger, outcome,
  result, error, and trace.

The history endpoint gains authorization-scoped search, filters, stable paging,
accurate retained-result counts, and server-derived outcomes. New run records
snapshot the server-known Job name, timezone, schedule precision, owner, Bot,
app, immutable app-installation and app-Job incarnations, and session needed to
render and filter retained automated one-shot Runs without trusting request data,
plus configured routes for Run detail. A closed server-only marker
distinguishes history retained by successful automated `delete_after_run`
settlement from history left by every other removal. Collection rows omit route data; an authorized Run detail projects
redacted route labels. Existing request and response shapes, owner reads, and
member rules remain compatible. Pre-migration app rows without an immutable
continuity proof deliberately fail closed, as specified below.

### Mockups

These are static mockups with sample data, not shipped UI. They show the proposed
information shape; the contract in this RFC wins over any stale pixel.

#### List — Operations Inbox

![Mockup with sample data, not shipped UI: List Operations Inbox at 1440px in light mode, with scope rail, grouped Jobs, six-run strips, and Job inspector](assets/schedule-workspace-redesign/schedule-list-wide-1440-light-mockup.png)

![Mockup with sample data, not shipped UI: List Operations Inbox at 1440px in dark mode](assets/schedule-workspace-redesign/schedule-list-wide-1440-dark-mockup.png)

![Mockup with sample data, not shipped UI: List Operations Inbox at 390px in light mode, with stacked Job cards](assets/schedule-workspace-redesign/schedule-list-narrow-390-light-mockup.png)

![Mockup with sample data, not shipped UI: List Operations Inbox at 390px in dark mode](assets/schedule-workspace-redesign/schedule-list-narrow-390-dark-mockup.png)

#### Calendar — time runway and agenda

![Mockup with sample data, not shipped UI: Calendar time runway at 1440px in light mode, centered on NOW with owner lanes and selected occurrence detail](assets/schedule-workspace-redesign/schedule-calendar-wide-1440-light-mockup.png)

![Mockup with sample data, not shipped UI: Calendar time runway at 1440px in dark mode](assets/schedule-workspace-redesign/schedule-calendar-wide-1440-dark-mockup.png)

![Mockup with sample data, not shipped UI: Calendar agenda at 390px in light mode, grouped into Now, Later today, and Tomorrow](assets/schedule-workspace-redesign/schedule-calendar-narrow-390-light-mockup.png)

![Mockup with sample data, not shipped UI: Calendar agenda at 390px in dark mode](assets/schedule-workspace-redesign/schedule-calendar-narrow-390-dark-mockup.png)

#### Executions — Run Ledger

![Mockup with sample data, not shipped UI: Executions Run Ledger at 1440px in light mode, with Live now, completed Runs, and selected Run inspector](assets/schedule-workspace-redesign/schedule-executions-wide-1440-light-mockup.png)

![Mockup with sample data, not shipped UI: Executions Run Ledger at 1440px in dark mode](assets/schedule-workspace-redesign/schedule-executions-wide-1440-dark-mockup.png)

![Mockup with sample data, not shipped UI: Executions Run Ledger at 390px in light mode, with filters and stacked Run cards](assets/schedule-workspace-redesign/schedule-executions-narrow-390-light-mockup.png)

![Mockup with sample data, not shipped UI: Executions Run Ledger at 390px in dark mode](assets/schedule-workspace-redesign/schedule-executions-narrow-390-dark-mockup.png)

## Motivation

### Current state

The following reading is against the audited commit named above.

- `SchedulePage` (`website/src/pages/SchedulePage.tsx`) owns List, Calendar, and
  Executions, the selected job, the job-detail dialog, job search, grouping,
  selection, and actions. Closing the dialog deliberately keeps `selected`, so
  Calendar highlighting and the Executions job filter remain active.
- List is a six-column, `948px`-minimum table since
  [#53053](https://github.com/kirodotdev/KiroCrew/pull/53053): a selection
  checkbox, Name, Schedule, Message, Next Run, and Actions. A job opens through
  the `TableRow` click, while selection and actions are separate controls. The
  runner and owning session are the Name hover text. The Next Run cell,
  `JobWhen` (`website/src/pages/ScheduleJobWhen.tsx`), shows the next run on its
  first line, or a Waiting, Running, Paused, or Never runs badge in its place.
  Its second line shows the last run, except while a run waits or runs or the
  schedule never runs, when it shows a start time or a note instead.
- `WeekGrid` (`website/src/components/WeekGrid.tsx`) renders a Monday-to-Sunday,
  24-hour grid. `parseCronSlots` expands cron and interval schedules locally.
  Every occurrence is a small dot, `COLORS` repeats after eight jobs, and a
  separate button per job forms the legend. The grid has a `600px` minimum.
- `ExecutionsView` (`website/src/components/ExecutionsView.tsx`) reads completed
  history in pages of twenty. `selectedJobId` silently narrows the query. Each
  run is shown in a six-column table; selecting the job-name button expands one
  raw trace row. The view does not show live Running or Waiting jobs.
- `createCronEndpoints` (`website/src/api/client/cron.ts`) gives
  `cronHistoryAll` only `offset`, `limit`, and `jobId`. A browser-side filter
  could therefore search only the loaded page while looking like a complete
  history search.
- `CronRunRecord` (`src/kiro_crew/cron_history.py`) stores the run id, job id and
  name, trigger, actual times, status, summary, trace, error, error kind, and
  idle flag. Its summary uses the operator-configurable
  `cron_history.cron_summary_cap`, which can exceed a collection response, and
  its error has no fixed write-time byte bound. It stores no Bot, app, session,
  person-owner, or delivery-route snapshot.
- `CronHistoryStore.get_all_history` reads the capped global index. A job-filtered
  read merges that job's own capped file back into the result before paging.
  Reads are newest-first and eventually consistent; a partial final JSONL line
  is skipped. The global index keeps up to 2,000 rows while each per-Job file
  keeps 100, and current trimming is independent, so an indexed row can outlive
  the detail record that supplies its trace and routes.
- `api_cron_history_all` (`src/kiro_crew/dashboard/handlers/cron_runs.py`) enriches
  each row with `history_job_name`, redacts free text, and returns `runs` plus
  `total`. An app caller is first reduced to current jobs whose host-written
  `created_by` stamp resolves to that app, then the store filters those job ids
  before paging. When an automated one-shot removes its live Job, the retained
  record has no authoritative app snapshot that can preserve that scope.
- `_member_own_job_guard` admits a member session only to its own per-job run or
  history route. The all-history route remains an owner surface. This RFC does
  not widen either rule.
- `_run_job_isolated`, `_force_reap`, and `cancel` create terminal history rows.
  Quiet successful runs and quiet runs that never started can create no row, so
  an empty Run Ledger does not prove that no attempt occurred.

### Problems

1. **The views blur three objects.** A job row shows a prior run's outcome;
   Calendar dots hide the expected occurrence they represent; a completed run
   looks like another job row.
2. **State has no stable question.** `JobWhen` keeps the last run off its
   first line, but that line still answers a different question per job: next
   timing, or a badge for configuration (Paused), current work (Waiting,
   Running), or schedule validity (Never runs) in its place. The last outcome
   disappears while a run waits or runs, and health has no field of its own.
3. **Calendar does not scale.** Identity lives in a distant legend, colors
   collide, frequent schedules become visual mass, and narrow screens pan a
   dense chart with small targets.
4. **Executions hides scope and live work.** A job filter can remain active after
   the detail dialog closes, but the view does not show it. Running and Waiting
   are available on the job list and absent from history until work ends.
5. **The API cannot support truthful controls.** Search, owner, time, outcome,
   trigger, grouping, and stable paging must run over the authorized Run Ledger
   global-index set before pagination. Applying them to twenty browser rows
   would overstate what was searched.
6. **Retained one-shots lose useful scope.** Their stored job name survives the
   automated deletion, but owner, Bot, app, session, timezone, schedule
   precision, and delivery-route context does not. Joining a live Job cannot
   recover it.
7. **The wide forms do not reflow.** List and Executions use horizontal tables.
   Job details use a long modal instead of preserving collection context on a
   wide screen.
8. **Core keyboard and reading tasks are incomplete.** A List row has no
   semantic keyboard entry to job details. Loading has no named status. A
   screen-reader user reaches Calendar dots before receiving a useful summary.
9. **The global list can outlive Run detail.** Independent retention caps can
   leave an indexed Run after its per-Job detail row is gone. That row remains
   countable and selectable but cannot supply trace or route labels.

## Goals

- Make large job sets scannable by health, owner, and time.
- Keep Job, Occurrence, live work, and Run names consistent across all views.
- Separate current state, last outcome, health, cadence, and next timing.
- Keep every current job field, action, deep link, empty state, and failure
  surface reachable.
- Make search and filters describe the full authorized Run Ledger global-index
  set.
- Preserve Job name, timezone, schedule precision, owner, Bot, app, session,
  and route context for new retained automated one-shot Runs without exposing
  caller-supplied identity.
- Keep fast wide-screen work while making every core task usable at `390px` and
  at 200% browser zoom without horizontal scrolling.
- Make every core task keyboard-accessible. Use words and shapes with color.
- Make expected occurrences come from bounded scheduler logic after Job
  authorization, never from browser cron parsing.
- Keep route data out of Run collections and show only redacted labels in
  authorized Run detail.
- Keep dates, times, durations, numbers, labels, and sort order locale-aware.
- Keep existing authorization, redaction, confirmation, focus-return, and
  partial-data rules at least as strict as they are now.

## Non-goals

- Changing cron parsing, due-time calculation, jitter, retries, backoff,
  auto-pause, retention caps, or execution semantics.
- Persisting occurrences or promising that a forecasted occurrence will start at
  that instant.
- Turning Schedule into a general analytics or alerting product.
- Adding drag-to-reschedule. A recurring job remains configuration, not a
  movable event instance.
- Searching trace text in the collection query. Trace stays available in the
  selected Run inspector; indexed trace search needs its own storage and size
  design.
- Widening any owner, member, teammate, or app caller's access.
- Rewriting old history files solely to backfill ownership. Unknown old scope
  stays unknown rather than being guessed.
- Taking over the narrower work in #52665, #20906, #21046, or #49439. Their
  fixes may land first and the implementation must preserve them.
- Removing List, Calendar, Executions, the job detail form, or Logs.

## Design

### Shared workspace and object grammar

`SchedulePage` remains the route owner. Its header keeps one Add Job entry and a
named `Schedule view` radio group for List, Calendar, and Executions. The subtitle
that restates the page is removed. Page and content use one responsive gutter.

Stable URL query state names the active view, visible filters, grouping, selected
job, selected occurrence, or selected run. Job detail keeps the existing
`?job=<id>&tab=logs` deep-link behavior. A selected job passed into Executions is
rendered as a removable `Job: <name>` filter; it is never silent.

The shared model uses these shapes:

```text
Job
  saved identity + owner + cadence + enabled/schedule state

Occurrence
  job_id + expected_at_ms + precision + display timezone
  ephemeral forecast or retained scheduled-run anchor; never a Run

Live work
  job_id + Running or Waiting + running_since or waiting_until
  + scheduled_for_ms when the scheduler can name the expected instant
  sourced from GET /api/crons; not yet terminal history

Run
  run_id + job snapshot + actual times + trigger + normalized outcome
  + scheduled_for_ms for a scheduled attempt + summary + error + on-demand trace
```

`precision` is `exact`, `expected`, or `approximate`. A fixed one-shot and
a strict cron are exact. A normal cron is expected because jitter may move its
start. An interval or dense summary is approximate. The server preview applies
these labels beside the scheduler's own instants.

The visual vocabulary keeps three layers separate:

| Layer | States shown | Source |
|---|---|---|
| Forecast precision | Exact, Expected, About, Paused | Occurrence plus Job |
| Current work | Waiting, Running | Live work |
| Terminal outcome | OK, No work found, Partial, Error, Timed out, Cancelled | Run |

A live or terminal overlay attaches to an occurrence only when its server-derived
integer `scheduled_for_ms` exactly equals that occurrence's `expected_at_ms`. A
manual Run has no `scheduled_for_ms` and never attaches. Retries remain one Run
and one link; overlapping scheduled attempts each carry their own value. Legacy
rows without it remain unlinked. `GET /api/crons` adds optional
`current_scheduled_for_ms` for a live claim; terminal `CronRunRecord` uses the
same claim value.

Late is a conservative forecast annotation, not a Run outcome. Only the next
occurrence can be Late: its `expected_at_ms` is past the documented grace period,
the current Job still reports that same instant as due, and no live claim names
it. Once `next_run_ts` advances, an unmatched past occurrence becomes
Unconfirmed, not Failed or Late. Calendar never infers failure from a missing
history row, because quiet runs may leave no row.

Partial remains a server-derived interpretation of a stored failure. It does not
replace or rewrite the stored `status`.

### List: Operations Inbox

Wide layout has three regions:

1. **Scope rail:** the initial smart views All and Needs attention, then the
   host owner, Bots, folders, and pinned views. Bot stays the first grouping
   axis for Bot jobs. Folder controls do not imply a folder hierarchy where the
   current product has none.
2. **Job collection:** compact, grouped rows. Each row has one semantic job-name
   button or link, one primary Run/Cancel action, and an overflow menu for the
   remaining actions. Selection remains a separate checkbox.
3. **Job inspector:** the selected job's Details and Logs, current state, last
   outcome, cadence, next run, recent six-run strip, payload, owner, and safe
   actions. The full edit form opens from this inspector and keeps current
   unsaved-work protection.

Each row is at most two scan lines:

- Line one: job name, owner, current state, primary action.
- Line two: cadence and timezone, last outcome/time, next run, six-run strip.

The inspector keeps job id, session, model, agent or Bot, script/command source,
payload, strict timing, retries, backoff, errors, output, secrets review, and
route details. Moving detail out of the row does not delete it.

Visible controls are Search jobs, scope, health, and current state. Search keeps
the current match set: name, payload, agent, Bot display name, model, and owning
session. Selection opens a stable command band; failed batch targets remain
selected. Pause is easier to reach than Delete, and destructive actions stay at
the end of a named menu with current confirmations.

At compact widths the scope rail becomes a scope control, each row becomes a
stacked job card, and job detail opens in a focus-trapped sheet. No core field or
action requires horizontal scrolling.

### Calendar: time runway and agenda

Calendar gets occurrences only from the server preview below. The preview reads
the same authorized Jobs as List and reuses scheduler logic; the browser does not
parse cron expressions. It does not mint history rows or claim execution occurred.

Calendar opens in Day mode on a fixed twelve-hour window: three hours before the
server's NOW and nine hours after it. Week mode uses one day before NOW and six
days after it. Both windows keep a moving NOW line and stay fixed until the
person navigates or chooses Recenter on NOW.

The wide view uses the full content width:

- A labeled time axis spans a Day or Week window around NOW.
- Collapsible Bot and folder lanes group occurrences.
- Cards show job name plus forecast time and precision; overlaps stack within
  their lane.
- A linked live state or terminal outcome appears as a separate overlay, only
  under the `scheduled_for_ms` rule above. Manual and unlinked Runs stay in Run
  Ledger rather than changing an occurrence.
- Exact, expected, approximate, late, paused, live, and outcome marks use a word
  and shape as well as color.
- Selecting one card selects one `job_id + expected_at_ms`, not every occurrence
  of that job.
- Selected occurrence detail sits below the runway in document flow. It shows
  cadence, timezone, expected time, live or last run context, recent runs, and
  existing Run/Cancel, Pause/Resume, Edit, Logs, and overflow actions.

The display timezone remains explicit. Changing it keeps the same real instant
selected and moves the card. Day and Week are one named radio group.

The compact form is a complete agenda grouped by Now, Later today, Tomorrow,
and later dates. Each card names time, precision, job, owner, and state. It is
not a reduced legend for the runway. Selection opens a focus-trapped detail
sheet.

Calendar opens with a text summary before the chart, for example the counts of
Running, needing attention, and expected in the visible window. The runway has a
programmatic title, range, timezone, and linear agenda equivalent. Arrow keys
move between visible occurrences and lanes; Enter opens detail; Escape returns
focus. Lane controls expose `aria-expanded`.

#### Server occurrence preview

`POST /api/crons/occurrences/preview` is the only occurrence source. It is
registered before `/api/crons/{job_id}`, receives an `unstable` `crons.preview`
route label, and is added to the remote-pane policy as one exact relayed
read-like POST. That classification grants no authentication, Origin, CSRF, or
app-scope exception. The route writes no state and reads no run trace.

The request body is a closed schema. Its only keys are `window`, `start_ms`,
`end_ms`, `display_timezone`, and `job_ids`; an unknown key is
`400 invalid_occurrence_request`. It has one of these shapes:

```json
{"window": "day", "display_timezone": "America/New_York", "job_ids": []}
```

```json
{"start_ms": 1797249600000, "end_ms": 1797292800000, "display_timezone": "America/New_York", "job_ids": []}
```

Exactly one window selector is required. `window` is `day` or `week` and cannot
appear with either bound. Without `window`, both bounds are required. Bounds are
JSON integers in Unix milliseconds: strings, booleans, floats, and non-finite
numbers are invalid. The server uses its own current time for a named window:
Day is NOW minus three hours through NOW plus nine; Week is NOW minus one day
through NOW plus six. Explicit bounds are for Previous, Next, shared links, and
all refetches after the first response. They define one half-open
`[start_ms, end_ms)` interval.

Only the initial Calendar load and the explicit **Recenter on NOW** action send
`window`. The client pins the returned integer bounds in URL/view state.
Automatic refetch, retry, focus refresh, WebSocket refresh, and display-timezone
changes send those same explicit bounds, so the window never drifts with the
server clock. Previous and Next replace the pinned bounds deliberately.

`display_timezone` is required and is validated directly with `ZoneInfo`.
Empty, `local`, malformed, and path-like values are rejected; the Job's own
`local` alias remains valid only inside scheduler state. Display timezone changes
labels only. The server computes in each Job's `effective_tz`, returns integer
UTC milliseconds and the effective Job zone, then echoes the display zone.
Changing the display zone never changes an occurrence key or instant.

One helper floors a scheduler instant to integer Unix milliseconds once. The
preview's `expected_at_ms`, the live claim's `current_scheduled_for_ms`, and the
terminal record's `scheduled_for_ms` all use that helper. Exact linking compares
integers, never floats.

DST gaps, repeated wall times, `skip_dates`, pinned random cron fields,
one-shots, and interval anchors use the same functions in
`cron_service.schedule` that arm the scheduler. The implementation adds one
bounded pure iterator there rather than copying `parseCronSlots`. A shared
preview budget is passed through every next-occurrence seam. It charges each
`croniter.get_next`, skip-date advance, repeated-wall-time attempt, and emitted
occurrence. Expansion runs in `asyncio.to_thread`, never on the gateway loop.

Future occurrences come from current scheduler state. The first future
occurrence reflects a current failure backoff. Later ones show saved cadence and
are `expected` because a future outcome may move backoff again. Precision is:

| Schedule | Precision |
|---|---|
| One-shot at a fixed instant | `exact` |
| Strict cron | `exact` |
| Cron with normal jitter | `expected` |
| Interval, or a dense summary | `approximate` |

The past half does not reverse mutable scheduler state. It contains only retained,
authorized, preview-eligible scheduled Runs whose `scheduled_for_ms` is in the
window, plus a live claim carrying that same field. Each becomes an occurrence
with `source: "retained_run"` or `source: "live"`; a retained row also carries
its redacted name and owner display snapshots and may add `run_id` and normalized
`outcome`, but no summary, error, result, or trace. Manual and legacy Runs
without `scheduled_for_ms` never become occurrences. A legacy row retained
after automated `delete_after_run` removal whose live Job disappeared and that
lacks name, owner, timezone, or precision snapshots is not preview-eligible. The
server omits it rather than guessing.

The response names `past_mode: "retained_runs_only"` and the oldest eligible
`oldest_retained_scheduled_for_ms`, or `null` when none exists. Global-index
eviction can remove an older past occurrence, so Calendar labels the past band
Recorded runs and never treats a gap as a miss or failure. A forecast card that
was already selected and then ages into an unmatched past instant remains in
client view state as Unconfirmed; a fresh load invents no card for that gap.

A paused Job has no expected occurrence. It appears in `paused_jobs` as
`{job_id, precision}` and Calendar labels the lane Paused without placing a card
on the time axis. The server does not compute a hypothetical resume time.

The route first builds the caller's authorized Job and retained-Run sets with
the same caller and host-written ownership rules as their existing list routes.
The POST keeps the normal authentication, Origin, and CSRF checks; it creates no
unauthenticated exception.
An owner dashboard sees its Schedule inventory and retained local Run anchors.
An app sees only directly app-owned Jobs. It sees a retained Run only when
`auth_app` equals the authenticated app, the current authoritative enabled app
installation has the same `auth_app_installation_id`, and either a current
Job for that `job_id` has the same `auth_app`, immutable
`auth_app_installation_id`, and immutable `auth_job_instance_id`, or
`app_history_retention` is the closed `automated_delete_after_run` value. The
marker permits a missing Job, never a missing or different app installation.
Missing or malformed authorization fields deny. Disable makes the installation
ineligible while disabled; uninstall removes it; a later same-name installation
receives a new id and cannot reopen marked or unmarked history. The own-session
per-Job history admission defined under Run snapshot never applies here: as on
`GET /api/crons` and `GET /api/crons/history`, a Job or Run that only an
app-owned session's `session_key` connects to the app contributes no Job,
occurrence, count, error, or `oldest_retained_scheduled_for_ms`. A member session
gets the existing owner-surface `403` and keeps only its per-Job run/history
routes.

Each app call that reaches the scope decision writes exactly one SEL row under
`app:<name>` with operation `crons.preview`, through the same `_audit_app_cron`
seam that `crons.list` and `crons.history_all` use. It is written once, after
the authorized Job and retained-Run sets are built and `job_ids` has narrowed
them, and before any schedule expansion:

| Case | Outcome | `resources` | Response |
|---|---|---|---|
| Scoped result, including an empty set or a later `422` cap | `allowed` | `jobs=<n>,runs=<m>`: authorized, narrowed Job and retained-Run counts | `200`, or the `422` above |
| The app has no current enabled installation receipt, or it is malformed | `denied` | `installation` | the owner gate's `403 owner_only`, with no Job or Run data |
| The store cannot prove scope (`CronStoreBusy`, `CronStoreUnreadable`) | `error` | `store` | the current busy or unreadable refusal |

The row never names a requested, missing, or foreign `job_id`, so the audit
does not record which unauthorized ids the app guessed. Requests rejected by
media, size, JSON, schema, window, timezone, or id validation fail before any
scope decision and write no scope row. Owner, dashboard, and internal-secret
callers with `app == ""` write none, exactly as on the two list routes, so the
owner's Calendar refreshes stay unaudited. The member denial keeps the owner
gate's existing audit.

`job_ids` only narrows the authorized sets; omitted or empty means all authorized
Jobs, while a nonempty list intersects them. Missing and foreign ids are both
omitted and change no count, error, or timing. Goal-reminder Jobs excluded from
`GET /api/crons` stay excluded here.

The request and computation are bounded:

- raw body: at most 1 MiB (1,048,576 bytes), counted while reading and before
  JSON parsing, top-level object only;
- explicit span: greater than zero and at most seven days;
- explicit bounds: integer Unix milliseconds within 366 days of server NOW;
- `display_timezone`: decodes to at most 128 UTF-8 bytes;
- `job_ids`: at most 500 distinct strings. Each decodes to at most 256 UTF-8
  bytes, and its JSON string token, re-encoded by the production encoder
  including quotes and escapes, is at most 1,538 bytes;
- authorized Jobs expanded: at most 500; a wider all-Jobs request gets
  `422 occurrence_preview_too_large`;
- concrete occurrences: at most 256 per Job and 2,000 total;
- scheduler steps: at most 10,000 for the whole request;
- per-Job errors: at most 50, after which the request gets the same `422`.

The raw-body ceiling is derived from those encoded-token bounds, so every
request whose values are legal fits. The longest JSON form of any code point,
per UTF-8 byte it occupies, is a six-byte `\u00XX` escape of a one-byte code
point; a `\uXXXX` escape of a multi-byte code point and a surrogate pair cost
less per byte. A 256-byte id therefore takes at most 2 + 256 × 6 = 1,538
encoded bytes, whether the client or the production encoder wrote it. The
maximum legal shape escapes every key and string character that way and writes
each bound as 16 characters, more than any legal bound needs: 500 such ids, the 128-byte display zone at 770
bytes, both bounds, keys, and punctuation. In compact form it is 770,542 bytes
(about 752.5 KiB), leaving 278,034 bytes under 1 MiB for insignificant
whitespace. A body over 1 MiB is `413 payload_too_large` whatever it contains,
and the parser never sees it. A contract test builds that maximum shape, and
the same shape with `window` in place of both bounds, through the production
route, asserts that both are accepted, and pins the 770,542-byte length. It
also asserts that one more id,
one more byte in any id or the zone, and a body one byte over 1 MiB each fail
with their stated code.

A frequent Job that crosses its per-Job cap emits no concrete cards. It becomes
one `dense_jobs` row with the first instant, precision, and `at_least: 257`;
Calendar renders one labeled frequency band. The server never returns a partial
list that looks complete. Crossing the Job, total occurrence, step, or error cap
returns `422 occurrence_preview_too_large`, so the user narrows scope or window.

A successful response is:

```json
{
  "generated_at_ms": 1797260400000,
  "start_ms": 1797249600000,
  "end_ms": 1797292800000,
  "display_timezone": "America/New_York",
  "past_mode": "retained_runs_only",
  "oldest_retained_scheduled_for_ms": 1797253200000,
  "occurrences": [
    {
      "job_id": "daily-brief",
      "expected_at_ms": 1797271200000,
      "precision": "expected",
      "job_timezone": "America/New_York",
      "source": "forecast",
      "paused": false,
      "backoff": false
    },
    {
      "job_id": "nightly-check",
      "job_name": "Nightly check",
      "owner_kind": "host",
      "expected_at_ms": 1797256800000,
      "precision": "exact",
      "job_timezone": "UTC",
      "source": "retained_run",
      "paused": false,
      "backoff": false,
      "run_id": "a1b2c3d4e5f6",
      "outcome": "ok"
    }
  ],
  "dense_jobs": [
    {
      "job_id": "minute-check",
      "first_at_ms": 1797260460000,
      "precision": "approximate",
      "source": "forecast",
      "at_least": 257
    }
  ],
  "paused_jobs": [
    {"job_id": "paused-job", "precision": "expected"}
  ],
  "partial": false,
  "errors": []
}
```

The response schema is closed; no row accepts extra keys.

| Top-level key | Type | Rule |
|---|---|---|
| `generated_at_ms` | integer | Server NOW, Unix milliseconds |
| `start_ms`, `end_ms` | integer | Echoed half-open bounds, Unix milliseconds |
| `display_timezone` | string | The validated IANA input |
| `past_mode` | string | Always `retained_runs_only` |
| `oldest_retained_scheduled_for_ms` | integer or null | Oldest eligible authorized anchor in the global index, even outside the window |
| `occurrences` | array | At most 2,000 occurrence rows |
| `dense_jobs` | array | At most one dense row per authorized Job |
| `paused_jobs` | array | At most one paused row per authorized Job |
| `partial` | boolean | True only when `errors` is nonempty |
| `errors` | array | At most 50 closed error rows |

An occurrence row has these fields:

| Key | Type | Rule |
|---|---|---|
| `job_id` | string | Required, authorized Job id |
| `job_name` | string | Retained Run only; required redacted snapshot, at most 256 encoded JSON bytes including quotes and escapes |
| `owner_kind` | string | Retained Run only; required `host`, `person`, `bot`, or `app` display value |
| `owner_id` | string | Retained Run only; required for `bot` or `app`, absent for `host` or `person`, at most 256 encoded JSON bytes including quotes and escapes |
| `expected_at_ms` | integer | Required, Unix milliseconds |
| `precision` | string | `exact`, `expected`, or `approximate` |
| `job_timezone` | string | Required effective IANA zone |
| `source` | string | `forecast`, `live`, or `retained_run` |
| `paused`, `backoff` | boolean | Required |
| `run_id` | string | Optional; retained Run only |
| `outcome` | string | Optional; retained Run only, normalized Run outcome |

A dense row is exactly `{job_id: string, first_at_ms: integer,
precision: "approximate", source: "forecast", at_least: 257}`. A paused row is
exactly `{job_id: string, precision: "exact"|"expected"|"approximate"}`. An
error row is exactly `{job_id: string, code:
"invalid_schedule"|"timezone_unavailable"|"occurrence_unavailable"}`. Every
`*_ms` value is a JSON integer in Unix milliseconds.

Forecast and live rows carry no Job name, payload, owner, session, route, result,
summary, error text, or trace; the browser joins those ids only to the
already-authorized Job list. A retained-run row requires the bounded redacted
`job_name`, `owner_kind`, `job_timezone`, and schedule-derived `precision`
snapshots, includes bounded `owner_id` exactly for `bot` or `app`, and may add
only `run_id` and normalized `outcome` beyond those display fields. It still
carries no payload, session, route, result, summary, error text, or trace. For an
owner read, a current authoritative Job may enrich a legacy row; app reads never
use display enrichment as authorization. If required retained-run display
snapshots remain absent, that row is ineligible for preview and does not affect
`oldest_retained_scheduled_for_ms`.

One malformed authorized Job does not hide the rest: `partial` is true and
`errors` carries at most 50 rows. Its closed codes are `invalid_schedule`,
`timezone_unavailable`, and `occurrence_unavailable`; each row is exactly
`{job_id, code}` with no schedule or exception text. A cap failure is not
partial; the whole request fails.

A non-JSON media type is `415 unsupported_media_type`; a raw body over 1 MiB is
`413 payload_too_large`; invalid JSON is `400 invalid_json`; a non-object body
is `400 body_not_object`; an unknown key, missing selector, wrong JSON type, or
bad selector combination is `400 invalid_occurrence_request`; invalid or
conflicting integer bounds are `400 invalid_occurrence_window`; an empty,
`local`, malformed, path-like, or over-128-byte display zone is
`400 invalid_display_timezone`; too many, duplicate, non-string, or oversized
ids, by decoded or encoded-token length, are `400 invalid_job_ids`; an app
without a current enabled installation receipt gets the owner gate's `403`; a
store that cannot prove scope keeps the current busy or unreadable refusal; and
a computation cap is the `422` above. Errors are bounded and reveal only Jobs already authorized for that
caller.

Contract tests cover fixed initial windows against a frozen server clock and a
delayed automatic refetch that keeps the returned bounds; exact parity with
scheduler results for cron, interval, at, jitter, backoff, random fields,
`skip_dates`, host-zone changes, and DST gaps/repeats; completed interval and
prior-backoff Runs from `scheduled_for_ms`; retained automated one-shots after
the live Job disappears; required redacted name, owner, timezone, and precision
snapshots; owner-only legacy enrichment; global-index eviction; paused Jobs;
past terminal overlay linking; integer-millisecond round trips; half-open
boundaries; dense conversion; an all-skipped sub-minute cron exhausting exactly
the shared 10,000-operation budget off-loop; every key, type, media, size, bound,
and error code; direct `ZoneInfo` rejection of empty, `local`, malformed, and
path-like zones; current-installation and current-Job success, marked
same-installation automated-retention success, marked and unmarked same-name
reinstall omission, foreign-app omission; omission of an app-owned session's
unstamped `session_key` Jobs and their Runs; member denial; one `crons.preview`
SEL row per app scope decision with `allowed` counts, `denied` for a missing or
disabled installation receipt, and `error` for a busy store, never naming a
requested id, and no row for owner or validation-failed calls; the
maximum-shape body and its one-over boundaries above; hidden Goal reminders;
partial per-Job failure; remote-pane read-like route
classification without an auth/CSRF exemption; and absence of every sensitive
Job and route field in the response.

### Executions: Run Ledger

Executions uses two sources without pretending they are one:

- **Live now** reads `is_running`, `running_since`, and `waiting_until` from
  `GET /api/crons`. Cards say Running job or Waiting job and open job/live
  detail.
- **Completed runs** read the history endpoint. Each returned row is backed by
  its matching per-Job detail record and opens run detail.

The wide view is a one-column ledger with a persistent run inspector. Completed
runs group by day by default; Group by Job is optional and never merges attempts.
Each row uses:

- outcome shape and word, then job name;
- actual start, duration, and trigger;
- an optional short summary only when it helps choose the next action.

The inspector names the short run id, parent job, retained one-shot's deleted-Job
state, owner, actual start and finish, duration, trigger, and normalized outcome. Summary,
Error, and Logs/Trace are separate sections. Trace loads only for the selected
run, keeps current redaction, and gains Copy with local success or failure
feedback. A parent-job link is separate from run selection. Run detail also
shows localized, redacted route labels from the projection below. Collection
rows, search, filters, groups, counts, and cursors carry no route data.

Search runs covers job name, run id, redacted summary, and redacted error. Visible
filters cover owner, time, outcome, trigger, job, and grouping. Help text states
that trace is excluded. Paging says `1–20 of N` or Load older runs and preserves
the existing pager focus rule.

At compact widths, filter controls reflow after a full-width search, runs become
cards, and detail opens in a focus-trapped sheet. No horizontal table remains.

### History record and API model

#### Run snapshot

`CronRunRecord` keeps and bounds its existing `job_name` field. It gains the
remaining optional, bounded snapshot fields below, all written from the
server-held `CronJob` at terminal record creation.

The history store enforces collection-safe encoded JSON ceilings before writing
either the per-Job row or global-index row: the serialized JSON string token for
`summary` is at most 64 KiB and the token for `error` is at most 64 KiB. An
encoded JSON byte is measured with the exact production response encoder after
escaping and UTF-8 encoding, including the token's opening and closing quotes;
the persistence and response paths share that measurement. The existing
configurable summary cap and link/outcome-preserving truncation still apply, but
cannot raise the fixed encoded ceiling. The clamp preserves whole code points
and reserves its fixed `...[truncated]` marker inside the encoded token budget.
Error uses the same clamp. Every other collection string that is not a closed
enum has an encoded JSON string token of at most 256 bytes. The one store fitting
path applies these bounds to every terminal writer and every newly written
collection-facing snapshot.

Legacy rows are not rewritten. Cursor mode constructs each collection row from
its closed field allowlist, so unknown legacy keys cannot enter the response.
Projection applies the same encoded-token clamps to legacy strings on a copy
before redaction to bound work, then measures and clamps every redacted or
derived collection and group string again before search, filtering, grouping,
or serialization. Thus control-character escaping, serializer ASCII escaping,
and redaction expansion all remain inside the same budgets. Detail keeps its
separate trace contract.

The fields are:

| Field | Source and use |
|---|---|
| `job_name` | Existing field: current Job name, capped at a 256-byte encoded JSON string token; redacted before any response |
| `job_timezone` | Effective validated IANA zone used by the scheduler |
| `schedule_precision` | Server-derived `exact`, `expected`, or `approximate` from the frozen schedule |
| `execution_member_id` | `member_id`; the Bot that executes the Job, used for Bot grouping, never ownership |
| `creator_member_id` | `owner_member_id`; the Bot that created the Job through `cron_add`, when present |
| `auth_app` | `app_owner_name(job.created_by)`; required app name, never sufficient without the installation and continuity proofs below |
| `auth_app_installation_id` | Current app installation's server-minted 128-bit id, copied from the authoritative protected installation receipt into the app-owned Job and Run |
| `auth_job_instance_id` | Immutable server-minted Job incarnation id; required to match the current Job for direct app access and for own-session per-Job history admission |
| `app_history_retention` | Absent normally; closed value `automated_delete_after_run` only after successful automated settlement removes that same Job incarnation |
| `origin_app` | `released_app_origin`; provenance after release, never an authorization anchor |
| `session_key` | The Job's owning session at run time; display and filter only, never an authorization anchor (own-session admission reads the current Job's `session_key`, not this snapshot) |
| `owner_principal_kind` | Server-derived `host`, `person`, `bot`, `app`, or `unresolved` |
| `owner_principal_id` | App name or creator Bot id; empty for host/person, never a raw person session key |
| `scheduled_for_ms` | Integer Unix milliseconds for the scheduler's expected instant; absent for manual or unknown |
| `routes` | At most six server-derived route descriptors from the frozen Job configuration |

Ownership classification is deterministic and separate from execution identity:

| Job shape | `owner_principal_kind` / id | Other snapshot |
|---|---|---|
| Direct app Job (`created_by` resolves to an app) | `app` / app name | `auth_app` and `auth_app_installation_id` identify the app installation; `auth_job_instance_id` identifies this Job incarnation; `execution_member_id` may still name a Bot |
| Person-owned live tab (`person_owner_key`) | `person` / empty | `session_key` is retained for owner display and filtering |
| Bot-created Job (`owner_member_id`) | `bot` / Bot id | `creator_member_id` is the same id; the execution Bot may differ |
| Direct owner or CLI Job with none of the above | `host` / empty | execution and session fields remain independent |
| Released app origin | classified by the remaining current owner fields | `origin_app` records provenance only and grants the app nothing |
| Adopted Job | `host` / empty | adoption clears released-app provenance as current code does |
| Legacy row missing an app-installation or Job-incarnation proof | `unresolved` / empty | owner-visible only; no app or member authorization |

Precedence is direct app, person-owned tab, Bot creator, then host. The table is a
display and filter model. An app reaches a Run through exactly one of two
admissions, never a blend of them. The direct-app admission covers every app
history surface. The own-session per-Job history admission below covers only
`GET /api/crons/{id}/history` for an internal-secret call from an app-owned
session. Every direct-app authorization first requires the authenticated
app name and the current authoritative enabled installation receipt to match the
row's `auth_app` and `auth_app_installation_id`. It then requires one Job
continuity proof: either the current authoritative Job has the same `job_id`,
`auth_app`, `auth_app_installation_id`, and `auth_job_instance_id`, or the row
carries the valid `automated_delete_after_run` marker. The marker waives only the
current-Job requirement. Member authorization continues through the existing
per-job resource guard. No owner display field authorizes access.

Every successful fresh app installation, including local, registry, external,
and first built-in registration, receives a random 128-bit
`auth_app_installation_id`, encoded as 32 lowercase hexadecimal characters. The
gateway writes it to a host-protected installation receipt outside the
app-writable tree. The fresh-install transaction writes this receipt only after
host admission and before app tokens, Jobs, or history reads can succeed; a
receipt-write failure leaves the app disabled/ineligible and fails closed. The
authoritative registry read returns the id only while that
same installation is installed and enabled, including the protected owner-disable
check; a disabled installation is not current for app history authorization.
Update and disable/enable preserve the receipt id. Successful uninstall retires
the receipt before the name can be installed again, and every reinstall mints a
new id. The existing telemetry `install_receipt` token is name-derived and is not
this authority.

When an app-owned Job is created or registered, the server copies the current
receipt id into the Job's immutable `auth_app_installation_id`; the field is
persisted through Job edits and is never accepted from create, update, MCP, CLI,
manifest, or App SDK input. Every newly created Job also receives a random
128-bit `auth_job_instance_id`, encoded as 32 lowercase hexadecimal characters.
The server persists it unchanged through edits and never accepts it through
request input. A replacement or recreated Job always receives a new value even
when its app name and `job_id` are reused. Before new history writers or app
history reads are enabled, one idempotent migration mints a protected
installation receipt for every installed app that lacks one and a Job
incarnation id for every live Job that lacks one.

The migration does not backfill existing history rows. Those rows contain no
immutable value that can prove which app installation or Job incarnation produced
them. Matching `job_id`, `auth_app`, the current Job, installation name, or
wall-clock timestamps would also match or misclassify history from an earlier
same-name or same-id installation. No bounded migration can restore that app
access without guessing ownership. Therefore every pre-migration app row without
both `auth_app_installation_id` and `auth_job_instance_id` fails closed for app
collection, per-Job history, detail, and occurrence preview, even while a
same-named current app Job exists. The row remains intact and owner-readable;
member rules remain unchanged.

**Own-session per-Job history admission.** At the audited commit,
`_refuse_foreign_app_job` (`src/kiro_crew/dashboard/handlers/cron_shared.py`)
has two app paths. An app owns a Job whose host-written `created_by` resolves
to it. An internal-secret call from an app-owned session, whose app claim is
derived from the `X-Session-Key` session it names, also owns a Job whose current
`session_key` is that session, but only on `crons.run` and `crons.history`
(`_OWN_SESSION_OPERATIONS`), and only after a strict store read. Run detail
(`crons.history_detail`), the list routes, and every other operation use the
stamp alone. The second path stays, as a separate admission under the
record-aware check. A Job that the cron MCP server's `cron_add` created from an
app-owned session has no `created_by` stamp, so its Runs carry no `auth_app` or
`auth_app_installation_id` and can never pass the direct-app admission. Folding
that Job into the installation path would drop its existing per-Job history;
admitting it by `job_id` or by the Run's `session_key` snapshot would reopen
stale and reused history. The admission therefore has its own fail-closed
rules:

1. **Reach.** It applies only to `GET /api/crons/{id}/history`
   (`crons.history`). The caller must be an internal-secret request
   (`internal_auth`) whose app claim was derived from the `X-Session-Key`
   session it names, under the existing unattested-key policy. An app token,
   every other route, and every other operation never reach it. The direct-app
   admission runs first and unchanged; this one is consulted only when that
   admission did not admit, and a Job any app stamp owns is judged by the
   direct-app admission alone.
2. **Current Job.** Read the current authoritative Job for `job_id` with a strict
   store read, never the cache. `CronStoreBusy` keeps the retryable `409`
   `cron_store_busy` answer and `CronStoreUnreadable` keeps the unreadable
   answer, each with an `error` SEL row; neither admits.
3. **Current session.** Admit the Job only when it exists, has no app
   `created_by` stamp, carries a well-formed `auth_job_instance_id`, and its
   current `session_key` equals the named session. A removed Job, a Job without
   an incarnation id, a Job adopted or transferred to another session, and a
   stale, foreign, empty, or unattested-and-enforced key all return the owner
   gate's `403 owner_only`, the same shape as a missing Job.
4. **Row continuity.** For an admitted Job, return a Run only when its stored
   `auth_job_instance_id` is well-formed and equals the current Job's, and the
   row carries no `auth_app`, `auth_app_installation_id`, or
   `app_history_retention`. Every other row is omitted before `total`,
   `idle_hidden`, and paging are computed. This omits Runs from an earlier
   incarnation of a reused `job_id`, a row left after removal and recreation,
   marker-only rows, direct-app rows, and pre-migration rows without
   `auth_job_instance_id`. The stored `session_key` snapshot is never compared or
   trusted.
5. **No widening.** The admission never reaches Run detail
   (`crons.history_detail`), which base admits by stamp alone and this RFC keeps
   that way. It never reaches the Run Ledger collection in legacy or cursor
   mode, occurrence preview, or any total, group, facet, or cursor. The
   `automated_delete_after_run` marker never substitutes for the current Job
   here, so a removed one-shot's Runs are owner-only on this path.
6. **Audit.** Each decision writes the existing single `crons.history` SEL row
   under `app:<name>`: `allowed` with the `job_id`, `denied` with the `job_id`,
   or `error` with the `job_id` when the store is busy or unreadable.

Before the migration has given the current Job an `auth_job_instance_id`, the
admission denies with the `403` and a `denied` row; it never falls back to the
base session-only check. New history writers and app history reads stay
disabled until the migration completes, so that state exists only when the
migration failed. After migration, the Job keeps working on this path, but its
pre-migration Runs lack an incarnation id and stay omitted. That is an intentional compatibility tightening: those rows remain
intact and owner-readable, and `crons.run`'s own-session admission is unchanged.

`routes` describes configured destinations, not proof that delivery succeeded.
It may contain these descriptor kinds:

| Kind | Stored fields |
|---|---|
| `slack` | `channel` and optional `thread_ts` |
| `channel` | `channel_type` and `target_id` |
| `target_session` | `target_session_key` |
| `job_tab` | label only, derived from `persistent_session`, `new_chat_per_run`, and `hide_in_chat` |
| `notification` | label only, derived from delivery configuration |
| `direct_fallback` | label only; never raw `created_by` |

A Job may carry several descriptors. The write path makes no audience decision.
Every stored target is capped at 256 UTF-8 bytes. The per-Job history file keeps
`routes`; the `_index.jsonl` writer removes it structurally, just as it removes
`trace`, so route data never enters the Run Ledger's backing index. A test reads
the on-disk index and per-Job row to pin both halves.

The detail decoder allowlists the six descriptor kinds above and each kind's
exact fields and string types. It drops malformed or unknown descriptors rather
than coercing or echoing them. The Run Ledger collection serializer also drops
`routes` defensively before search, filtering, groups, totals, cursors, and
response encoding. Route data cannot affect a collection result and never
appears on a collection row.

The detail route replaces its live-Job-only app check with a record-aware check:

1. Keep the operation-level owner/app gate and the current member denial.
2. Load at most one bounded per-Job record by `job_id + run_id`; for an app, load
   the current authoritative enabled installation receipt and at most the current
   authoritative Job with that `job_id`.
3. Admit an owner-class dashboard caller without requiring an app installation or
   live Job. For an app, require the stored `auth_app` to equal the authenticated
   app and the record's `auth_app_installation_id` to equal the current receipt.
   Missing, disabled, uninstalled, malformed, and mismatched receipts deny.
4. Then require either a current Job whose `job_id`, direct `auth_app`,
   `auth_app_installation_id`, and `auth_job_instance_id` all equal the record, or
   the record's exact `app_history_retention: automated_delete_after_run` marker.
   The marker permits the current Job to be absent; it never waives the current
   installation match. Missing, malformed, unknown, and mismatched values deny;
   there is no legacy fallback. As in base, detail has no own-session
   admission: an app-owned session's unstamped Job is denied here.
5. Return the same `403 owner_only` shape for an app's missing and foreign Run.
   The owner keeps the existing `404 run not found`.
6. Build labels from stored `routes` only. A legacy row with no routes gets none;
   the route never synthesizes them from a current Job.

After that check, the route may project at most six `route_labels` entries. The
static matrix is: owner-class dashboard callers receive every allowlisted
stored descriptor; an app that passed the app-name, current-installation, and Job
continuity-or-marker checks receives descriptors from that Run; member and every
other caller receive none or the refusal above. Each entry
is `{kind, target?}`. `kind` is a closed id the browser localizes. `target` is
capped at 256 UTF-8 bytes and passes credential and exfiltration-URL redaction.
When redaction removes the target, the response keeps a kind-only label such as
Slack route. When an automated one-shot removes its live Job, the same matrix
applies to its retained Run and never consults the now-missing live Job.

`app_history_retention` is absent when the terminal row is first written. Only
the automated `delete_after_run` consume/settlement seam may set it, after that
seam proves it successfully persisted removal of the same
`auth_job_instance_id`. Under the history lock it updates the exact
`(job_id, run_id)` in both the per-Job file and global index to the sole closed
value `automated_delete_after_run`. A missing row or failed marker write leaves
the Run owner-visible but unavailable to apps; absence never becomes permission.
App disable, uninstall, owner-removal, generic `remove_jobs_by_owner`, and every
caller-requested single or batch deletion cannot call this marker writer and
never mint the value. An ordinary path racing settlement cannot be mistaken for
an automated consume: settlement must prove that it removed the same persisted
Job incarnation, not merely observe that the Job is absent. The marker never
changes `auth_app_installation_id` and never authorizes without a matching current
enabled installation receipt.

The record does not expose raw `created_by`, `person_owner_key`,
`auth_app_installation_id`, `auth_job_instance_id`, `app_history_retention`, or a
direct fallback id. The gateway derives the installation id from the protected
receipt, copies it into each app-owned Job, and snapshots it with the other
initial fields at the Run write boundary. The retention marker is derived only at
the later automated settlement boundary described above. `schedule_precision`
uses the same fixed one-shot, strict-cron, jitter, interval, and dense classification as
preview;
`job_timezone` is the scheduler's effective validated zone. None is accepted on
create, update, MCP, CLI, or App SDK calls. Later Job edits do not rewrite the
run.

Legacy rows decode with every newly introduced snapshot field absent; they may
already contain the existing `job_name`. For an owner-dashboard read, a missing
display snapshot may be enriched from a current Job. A legacy row retained after
automated `delete_after_run` removal whose live Job disappeared remains
`unresolved` and its Run detail shows no route label. It also cannot become a
retained-run occurrence without a usable `job_name`, `job_timezone`, and
`schedule_precision`; preview omits it rather than guessing. For a direct-app
read, `auth_app` and `auth_app_installation_id` must match the authenticated app and its
current enabled installation receipt. An unmarked row additionally requires the
record, current authoritative Job, and receipt to share
`auth_job_instance_id`/`auth_app_installation_id`; a marked row may omit the Job
but must still match the receipt. Legacy absence, unknown marker values, and every
mismatch deny without fallback. An own-session per-Job history read instead
requires the current session-owned Job and a matching `auth_job_instance_id` on
the row, as defined above; a legacy row without that id is omitted.

#### Query and response

The new Run Ledger collection has one authoritative retention universe: rows in
the capped global `_index.jsonl` that still have their matching bounded per-Job
detail row. Search, totals, ranges, groups, cursor pages, and retained automated
one-shot visibility all mean this intersection only. On every future append,
per-Job trimming removes each evicted `(job_id, run_id)` key from the global
index under the same history lock before the global cap is applied. Cursor-mode
reads also discard legacy stale index keys before authorization, filtering,
totals, grouping, anchors, and paging; they read at most the 2,000 indexed keys
and at most one capped file for each distinct indexed Job, off the event loop.
Rows retained in a per-Job file after global-index eviction do not appear in Run
Ledger. Caller-requested ordinary deletion keeps current semantics: it removes
the Job's per-Job file and all matching global-index rows, so no deleted-Job
collection or detail row remains. App disable makes its protected installation
receipt ineligible for app reads; uninstall retires it; reinstall mints a new
`auth_app_installation_id`. Those paths may leave history for the owner, but no
current matching installation can authorize it. Owner removal may leave
unmarked history, but its missing Job continuity proof denies app access.
Automated `delete_after_run` settlement keeps the completed Run written by the
run path and marks only that exact Run after successful removal; the marked row
still requires the same current enabled app installation. This keeps every
selectable collection row backed by detail storage, preserves Delete's current privacy behavior, and keeps
the collection bounded by `cron_max_index_records` and the unchanged per-Job
cap.

`GET /api/crons/history` keeps legacy `offset`, `limit`, and `job_id` behavior.
The redesigned client sends `paging=cursor`, including on its first page, to
select the global-index collection contract. Cursor mode accepts:

```text
q
owner_kind, owner_id
execution_member_id
app
session_key
started_from_ms, started_to_ms
outcome
trigger
job_id
cursor
group=day|job
limit
```

Cursor mode never merges rows or fields from a per-Job file; it consults those
files only for matching key availability. Legacy mode keeps the current merge
for an app's current owned Job ids and for a `job_id` filter, so existing callers
do not lose rows.

The contract limits are:

- `limit` is 1–200, preserving `_HISTORY_PAGE_MAX`;
- `q` is at most 512 UTF-8 bytes and is a normalized literal substring, never a
  regular expression;
- a cursor is at most 4,096 UTF-8 bytes. A server-issued cursor always fits,
  because it embeds only fixed-size fields and two bounded sort keys, never the
  filters (see the cursor format below); a longer received cursor is
  `invalid_cursor` before decoding;
- each list filter has at most 20 values; each identifier is at most 256 UTF-8
  bytes;
- `started_from_ms` and `started_to_ms` are optional base-10 Unix-millisecond
  query strings. The lower bound is inclusive, the upper bound exclusive, and
  equal bounds produce an empty set; when both exist, lower cannot exceed upper;
- at most 500 groups are returned; more matching groups get
  `422 too_many_history_groups` rather than a partial summary;
- collection payloads are capped at 1 MiB after final JSON serialization. The
  closed group schema, with every string bounded by its encoded token, keeps the
  entire `groups` field including its key, array punctuation, commas, and all
  500 maximum groups at or below 512 KiB. The closed collection-row schema keeps
  one maximum row at or below 192 KiB. The encoded `next_cursor` field and the
  remaining fixed envelope each stay at or below 8 KiB. Their 720 KiB combined
  maximum leaves headroom under 1 MiB for serializer punctuation. A contract
  test computes these maxima with the production encoder, so adding a field or
  changing encoder settings cannot silently spend the headroom.
- the paginator measures the final encoded response and appends whole rows until
  the next would cross 1 MiB. It then sets `byte_limited: true` and returns a
  cursor after the last returned row. Because the maximum groups, envelope,
  cursor, and first row fit together, a non-empty page always returns and
  advances past at least one row; it never cuts, skips, or stalls on a row.
  Legacy and post-redaction projections obey the same encoded-token bounds.

Malformed values return `400 invalid_history_query`; malformed, tampered,
cross-principal, stale, or expired cursors all return the same bounded
`400 invalid_cursor`. Conflicting `offset` and cursor mode is
`400 invalid_history_query`. No invalid cursor restarts at page one.

The server applies work in this order:

1. Parse and bound every parameter.
2. Intersect the capped global index with available per-Job detail keys, dropping
   every stale legacy index row before it can affect any response fact.
3. Build the caller's authorized set from trusted request identity. For an app,
   require matching stored `auth_app` and `auth_app_installation_id` against the
   current enabled protected installation receipt. Then require either the
   matching current Job incarnation or the closed automated-retention marker;
   the marker waives only the Job. The own-session per-Job history admission
   contributes nothing to this set, in either paging mode.
4. Drop route snapshots from collection rows, then apply caller-specific field
   projection and redact display/search text.
5. Apply search and filters to that authorized, projected, redacted set.
6. Derive normalized outcomes and full-filtered-set group summaries.
7. Apply the cursor and page the filtered result.

This order prevents a count, facet, group, cursor verdict, or search match from
revealing another caller's row. It also prevents matching a credential that
redaction removes.

The additive cursor-mode response is:

```json
{
  "runs": [],
  "total": 0,
  "range": {"start": 0, "end": 0},
  "next_cursor": null,
  "byte_limited": false,
  "groups": []
}
```

`total` is the number of matching rows in the authorized global-index/per-Job
intersection, not a lifetime, raw-index, or per-Job-file count. `range` is
one-based when rows exist. `groups` contains full-filtered-set counts and labels,
never traces, and is returned only when requested.

The cursor is a versioned payload authenticated with HMAC-SHA256 under a
gateway-held signing key. It binds the query-contract version, caller class and
stable principal, or for an app both its name and current
`auth_app_installation_id`, normalized filters, grouping, sort order, page size,
a 15-minute expiry, the first page's newest sort key, and the last returned
`(finished_at, run_id)` key.

The cursor binds the principal and query by a fixed digest; it does not embed
them. The server computes `query_digest`, a SHA-256 over a domain-separated,
length-prefixed canonical encoding of the contract version, caller class,
stable principal (for an app, its name and `auth_app_installation_id`),
normalized `q`, every normalized list filter with values deduplicated and
sorted, both time bounds, grouping, sort order, and page size. The payload holds
only a one-byte version, the 32-byte `query_digest`, an 8-byte expiry, the
anchor and last keys as an 8-byte `finished_at` plus a length-prefixed `run_id`
of at most 256 bytes each, and the 32-byte HMAC tag. That is at most 605 bytes,
or 807 base64url characters, whatever the filters hold: a 512-byte `q` and 20
values of 256 bytes in every list filter produce the same cursor length as no
filter. Each later page request repeats its query parameters with `cursor`. The
server normalizes them, recomputes the digest for the current caller, and
compares it in constant time after the HMAC check; any difference is
`invalid_cursor`. Every page rebuilds the authorized set and current
installation match before applying it. A disabled or uninstalled app, and a
same-name reinstall with a different id, gets `invalid_cursor` rather than
replaying the prior installation's cursor. Later pages stay below the first-page
anchor, so newly appended runs neither repeat nor shift rows. A byte-limited page binds its next
cursor to the last row it returned; the one-row size invariant guarantees
progress. If either retention cap removed the last key, the cursor is invalid
rather than silently skipping forward.

The existing per-Job detail route keeps its shape and redaction.

#### Authorization and redaction

- The all-history route remains an owner surface. This RFC does not give a
  member session cross-job history.
- App callers remain confined to rows whose `auth_app` equals the authenticated
  app and whose `auth_app_installation_id` equals the current authoritative
  enabled installation receipt. After that match, Job continuity is proven by
  either the matching current `auth_job_instance_id` or the exact
  `automated_delete_after_run` marker. The marker waives only the live Job. There
  is no legacy fallback. Disable and uninstall leave no current eligible
  installation, and a later same-name installation has a different id, so it
  cannot reopen marked or unmarked rows. `origin_app`, ownership labels,
  execution Bot, and session filters never authorize an app.
- The own-session per-Job history admission is the only other app path. It
  reaches only `GET /api/crons/{id}/history` for an internal-secret call from
  the app-owned session that currently owns the Job, and returns only Runs
  whose `auth_job_instance_id` equals that current Job's. It grants no Run
  Ledger row, preview occurrence, Run detail, count, or cursor.
- Member authorization remains the current per-Job resource guard. The member
  caller receives no Run Ledger collection and no route snapshot.
- Job id, owner, execution Bot, app, and session filters only narrow the
  already-authorized set. They never select first and authorize later.
- Search runs against redacted job name, summary, and error. Trace remains an
  on-demand detail read and is redacted before response as it is now.
- Totals, ranges, facets, groups, and cursor validity are calculated after
  authorization, projection, and redaction. A denied row affects none of them.
- Route snapshots never enter the collection pipeline. Only an authorized Run
  detail projects bounded redacted labels, and those labels never authorize a
  row.
- Unknown ownership fails closed for app and member callers. The owner dashboard
  may see an `Unresolved` label because it already owns the local history.

### Responsive, accessibility, and internationalization

The implementation follows container width, not device names.

- At `390px`, List, Calendar, and Executions have one-column forms with no core
  horizontal scroll. At 200% zoom every label and action remains reachable.
- Every Job, occurrence, live-work item, and Run has one semantic,
  keyboard-focusable detail entry. Whole-row pointer activation may remain only
  as a redundant convenience.
- The Schedule view switch, Day/Week, and run-inspector tabs are named groups
  with standard arrow, Home, End, Enter, and Space behavior.
- Loading is announced once per scope: Loading scheduled jobs, Loading expected
  runs, or Loading run history. Background refreshes do not repeat it.
- Color is never the only state signal. Forced colors, increased contrast,
  light, dark, and custom themes preserve words, shapes, borders, and focus.
- Detail sheets trap focus, close with Escape, and return focus to the item that
  opened them. Wide inspectors do not steal focus when data refreshes.
- Desktop targets are at least 28px; touch-form targets are at least 44px.
- Motion uses the existing animation seam and disappears under reduced motion
  without losing state continuity.
- Every new visible string uses the i18n catalog. Dates, times, numbers,
  durations, and sorting use the locale-aware formatting seam. Layouts allow
  longer labels and do not use uppercase as the only hierarchy cue.
- The runway exposes its title, range, timezone, summary, selected item, and a
  linear agenda. Its marks remain understandable without hover.

## Migration plan

Blake chose **one atomic implementation pull request after this RFC is
accepted**. The UI and server contract must not diverge: visible filters cannot
ship before server-side filtering, and Calendar cannot ship before its bounded
preview operation. The larger review is accepted so frontend layout, occurrence
preview, history storage, route behavior, authorization, redaction, and migration
share one acceptance bar.

Each phase below is an internal, review-sized checkpoint on one branch. No phase
is a separate merge. **Every implementation phase is blocked until a maintainer
accepts this RFC.**

### Phase 1 — shared model and contract tests

Define Job, Occurrence, live-work, and Run view models; normalized outcomes; URL
state; and API request/response contract tests. No visible control changes yet.

**Exit criteria**

- Contract tests pin old `offset`, `limit`, `job_id`, and response fields.
- Tests pin every new parameter's bounds and invalid-combination response.
- Partial, Idle, Cancelled, Timeout, and Error map from stored rows without
  changing stored `status`.
- The UI cannot construct a visible advanced filter without the new response
  contract type.

### Phase 2 — history snapshots, authorization, and stable paging

Add bounded snapshot fields at every `CronRunRecord` writer, the authorized
query pipeline, cursor paging, totals, ranges, and group summaries.

**Exit criteria**

- Success, failure, timeout, cancellation, reap, and interrupted-run writers all
  produce the same snapshot shape, including bounded Job name, effective
  timezone, schedule precision, `auth_app`, immutable
  `auth_app_installation_id`, and immutable `auth_job_instance_id`. The shared
  store fitting path enforces the fixed 64 KiB encoded JSON string-token ceilings
  for summary and error, independently of
  operator configuration, before either history file is written.
- Per-Job files store bounded allowlisted routes; the global index never stores
  `routes` or `trace`.
- When per-Job trimming evicts a Run, the same history-lock transaction removes
  its key from the global index. Cursor reads omit any stale legacy index key
  before authorization, totals, groups, anchors, filters, or paging, so every
  returned row has detail.
- Before new history writers or app history reads are enabled, the idempotent
  migration writes a protected `auth_app_installation_id` receipt for every
  installed app lacking one, then gives every live Job without them the receipt
  id and a server-minted `auth_job_instance_id`. It rewrites no history row
  because no old row contains immutable installation or Job continuity proof.
- Receipt lifecycle tests pin the 32-lowercase-hex server-only format; reject
  absent, malformed, app-writable, or caller-supplied ids; preserve the id across
  update and disable/enable; make it ineligible while disabled; retire it on
  successful uninstall; mint a different id on same-name reinstall; and prove
  the telemetry `install_receipt` token cannot satisfy the check.
- An entitled app sees a Run only while the current authoritative enabled
  installation receipt matches the row's `auth_app_installation_id`. For an
  unmarked Run, the current Job must also have the same `auth_app`,
  `auth_app_installation_id`, and `auth_job_instance_id`. For a marked automated
  one-shot, the Job may be absent, but the installation match remains mandatory.
  A different or reinstalled app sees no row, count, group, cursor verdict,
  preview occurrence, or search match from it.
- Missing, malformed, or mismatched `auth_app`, `auth_app_installation_id`, or
  `auth_job_instance_id` denies. Disable makes the installation ineligible;
  uninstall retires its receipt; a later installation reusing the same app name
  or `job_id` has a new installation id and cannot reopen a marked or unmarked
  row. There is no absent-field fallback.
- A member still reaches only its own per-Job history and cannot call Run Ledger.
- Own-session per-Job history tests use an internal-secret call from an
  app-owned session on a Job that `cron_add` created without a stamp. They pin
  success for a post-migration Run whose `auth_job_instance_id` equals the
  current Job's, with one `allowed` `crons.history` SEL row. They pin `403`
  with a `denied` row for a removed Job, including one whose Run carries the
  automated-retention marker; a Job adopted or transferred to another session;
  a stale, foreign, or empty session key; an app token naming the session; and a
  current Job with no incarnation id. They pin omission from `runs`, `total`,
  and `idle_hidden` for a marker-only row, a row from an earlier incarnation of
  a reused `job_id`, a row with any direct-app field, and a pre-migration row
  without `auth_job_instance_id`, which stays owner-readable. A matching stored
  `session_key` snapshot under a different current owner never admits. A busy
  or unreadable store gets the `409` and an `error` row, never an admit. The same
  session gets the `403` on Run detail and nothing from Run Ledger in either
  paging mode or from preview. `crons.run`'s own-session admission and the
  direct-app installation path keep their existing tests unchanged.
- A pre-migration app row missing either `auth_app_installation_id` or
  `auth_job_instance_id` is denied on collection, per-Job history, detail, and
  preview even when `auth_app`, `job_id`, and the current authoritative Job
  match. The row remains owner-readable, and member access remains the existing
  per-Job rule. Tests pin this intentional compatibility tightening rather than
  treating it as a regression.
- Conflicting execution Bot, creator Bot, person, app, and released-app fields
  follow the classification table without changing authorization.
- Search matches redacted job name, summary, and error and never trace.
- A row retained only in a per-Job file after global-index eviction affects no
  cursor-mode search, total, or group, but remains on the per-Job route. The
  reverse cannot occur after a new write: a per-Job-evicted row is removed from
  the index. A seeded legacy stale index row is omitted from every collection
  fact and cursor anchor.
- Automated one-shot removal retains the completed Run and its snapshots. Only
  after the same Job incarnation is successfully removed does settlement mark
  the exact Run in both history copies. A failed marker write fails closed. The
  marker never changes or bypasses `auth_app_installation_id`; marked-row tests
  require the same current enabled installation and deny after uninstall plus
  same-name reinstall. Caller-requested ordinary deletion still purges the
  per-Job history file and
  every matching global-index row, including when the Job is running; no Run
  Ledger or preview row survives that deletion.
- App disable, uninstall, owner removal, generic owner sweeps, and
  caller-requested deletion never mint the marker. Disable makes the installation
  receipt ineligible while preserving its id for a later enable; uninstall
  retires it, and reinstall mints a new id. Retained rows remain owner-visible;
  neither a disabled app nor a same-name reinstall can read them.
- Appending runs between page reads causes no duplicate or skipped row in the
  cursor walk. Tampered, cross-app, cross-installation, disabled-app,
  same-name-reinstall, owner-to-app, malformed, and expired cursor replays all
  return `invalid_cursor`.
- Cursor digest tests issue a cursor under the maximum query: a 512-byte `q`, 20
  maximum-length values in every list filter, both time bounds, grouping, and a
  256-byte `run_id` in both keys. They pin its length at or below 807 bytes,
  equal to the length under no filter, and below the 4,096-byte cap. Replaying it
  with any changed, added, or removed filter value, time bound, grouping, sort,
  page size, principal, or installation id returns `invalid_cursor`. Replaying
  it with the same list values reordered or duplicated is accepted, because
  normalization yields the same digest. A crafted pair of filter sets that would
  collide under naive concatenation yields different digests, and a received
  cursor over 4,096 bytes is refused before decoding.
- Writer, legacy-projection, and post-redaction tests measure encoded JSON string
  tokens with the production encoder. Boundary cases include control characters,
  newlines, quotes, backslashes, and non-BMP text, and pin whole-code-point
  truncation with the marker inside the encoded budget. Seeded oversized legacy
  rows are clamped without an on-disk rewrite.
- A production-serializer test constructs one maximum-shape row, 500
  maximum-shape groups using worst-case escaping, a maximum cursor, and the
  envelope, and pins the result below 1 MiB and each 512/192/8 KiB sub-budget. A
  page whose next row crosses the cap returns at least one row, sets
  `byte_limited`, and advances its cursor by exactly the rows returned; walking
  all pages neither skips nor repeats a key.
- Existing owner offset/detail callers keep passing unchanged, and existing
  member-own per-Job tests keep their current results. App callers keep the same
  parameters, response fields, paging modes, and missing/foreign refusal shape;
  tests expect pre-migration rows without continuity proof to disappear or deny
  as described above.

### Phase 3 — unified shell and Operations Inbox

Build the shared header, scope/filter state, compact job collection, six-run
strip, wide inspector, compact cards, and detail sheet. Preserve every current
job action and error surface.

**Exit criteria**

- Every current field and action is reachable in both wide and compact forms.
- Search, grouping, collapse, selection, batch retry, deep links, late-save
  failures, partial reads, and all destructive confirmations keep their tests.
- A keyboard user can open every job's detail without entering another control.
- At `390px` and 200% zoom no core List task needs horizontal scrolling.
- The first six-run strip uses retained run outcomes and says when history is
  partial or unavailable.

### Phase 4 — Calendar runway and agenda

Replace `WeekGrid` with the server preview operation, occurrence projection,
wide runway, fixed Day/Week windows, summary, lanes, selected-occurrence detail,
and compact agenda. Keep timezone and week rollover.

**Exit criteria**

- Day opens at server NOW minus three hours through plus nine; Week opens at
  minus one day through plus six. The client pins returned millisecond bounds,
  and automatic refetch under a later server clock keeps them unchanged.
- The route and pure schedule iterator pass every schema, media, bound,
  authorization, timezone, precision, dense, past-coverage, partial, and error
  test named above.
- Preview instants match scheduler results for cron, interval, at, jitter,
  backoff, random fields, `skip_dates`, host-zone changes, and DST transitions.
- A shared 10,000-operation budget charges the scheduler's inner loops off the
  event loop and fails the whole request when exhausted.
- No browser code parses cron or invents an occurrence.
- A completed interval Run and a prior backoff link from retained
  `scheduled_for_ms`; an evicted row becomes unavailable, never guessed.
- A retained automated one-shot remains a named occurrence after its live Job
  disappears by using its redacted `job_name`, owner, `job_timezone`, and
  `schedule_precision` snapshots. App visibility also requires both its closed
  automated-retention marker and a current enabled app installation whose
  receipt id matches `auth_app_installation_id`; the marker permits only the
  missing Job. A legacy row missing any required display or authorization
  snapshot is unavailable to an app; only the owner may use a current Job to
  enrich display fields.
- Paused Jobs produce lane markers, not hypothetical occurrence cards.
- A live or terminal overlay links only by equal integer
  `scheduled_for_ms` and `expected_at_ms`; manual and legacy Runs stay unlinked.
- Overlaps keep every Job name and are keyboard reachable.
- The agenda exposes the same authorized preview as the runway.
- At `390px`, forced colors, increased contrast, and reduced motion, every
  occurrence and action remains usable.

### Phase 5 — Run Ledger and inspector

Build visible filters, Live now, day/job grouping, completed-run cards, wide
inspector, compact sheet, truthful range labels, redacted detail-only route
labels, and trace copy feedback.

**Exit criteria**

- Every visible search and filter is applied before pagination on the server.
- A passed Job filter is visible and removable.
- Live cards never claim to be terminal Run records.
- Every completed card and row has a matching per-Job detail key. Selecting any
  returned Run opens detail rather than an eviction-shaped 404.
- Retained automated one-shot Runs keep their stored names and new records keep
  authorized owner scope. Ordinary deletion keeps no history row.
- Collection responses contain no route snapshot, label, target, or route-based
  search/count effect.
- Authorized Run detail returns at most six localized label descriptors, with
  every stored target allowlisted, capped, projected, and redacted; legacy detail
  safely shows none and never synthesizes from a current Job.
- Detail tests cover current-installation and current-Job success for an
  unmarked post-migration row; same-installation marked retained one-shot success
  after the live Job disappears; marked-row denial while disabled and after
  uninstall plus same-name reinstall; explicit pre-migration-row denial under the
  same current app Job; foreign-app denial; app-installation mismatch denial;
  present Job mismatch denial; absent-legacy denial; unknown-marker denial;
  own-session denial for an app-owned session's unstamped Job, as in base;
  member denial; and identical app responses for missing and foreign Runs.
- Summary, Error, and Logs/Trace remain separate, and trace loads only for the
  selected Run. Collection Summary and Error each obey a fixed 64 KiB encoded
  JSON string-token ceiling for new, legacy, and post-redaction values.
- Byte-limited pages always return a whole first row and advance the cursor;
  loading older runs cannot skip or stall on an oversized legacy row.
- Pager focus, partial outcome, cancellation, timeout duration, empty, loading,
  partial-data, and error tests pass.

### Phase 6 — integrated acceptance and proof

Update the owning system spec, finish i18n, accessibility, visual, migration,
and cross-surface tests, then remove the old components only after the new three
views pass together.

**Exit criteria**

- The full implementation diff contains no client-only history filter.
- Authorization tests cover owner success independent of live-Job or app-install
  presence, unchanged member-own per-Job access, matching current installation
  plus current Job success for unmarked rows, matching current installation plus
  marker success without a Job, marked-row denial while disabled and after
  uninstall plus same-name reinstall, explicit denial of a pre-migration app row
  under the same current app name and `job_id`, foreign-app denial,
  disable/uninstall/owner-removal marker absence, cross-job denial,
  unknown-snapshot denial, and every own-session per-Job history success,
  denial, omission, and no-widening case listed in Phase 2.
- Redaction tests cover Job name, summary, error, trace, occurrence preview
  omissions, retained one-shot name and owner projection, and each authorized
  Run-detail route label.
- Existing Schedule action, focus-return, partial-data, late-save,
  authorization, redaction, and destructive-confirmation tests pass.
- English and every shipped locale contain the same key set. No new visible
  string, date, number, duration, or sort bypasses the i18n seams.
- Wide, `390px`, 200% zoom, keyboard-only, screen-reader, forced-colors,
  increased-contrast, light, dark, and reduced-motion proof is attached.
- The old `WeekGrid` and six-column `ExecutionsView` have no caller.
- One revert restores the prior UI and API behavior without rewriting history.

## Backward compatibility

- Existing jobs, schedules, folders, actions, deep links, and job forms keep
  their stored shape and meaning.
- `CronRunRecord` reuses and bounds the existing `job_name` field, then gains
  optional snapshot fields, including `auth_app`, `auth_app_installation_id`,
  `auth_job_instance_id`, and the closed `app_history_retention` marker. Both ids
  are fixed 32-character lowercase hexadecimal strings (128 bits); the marker is
  the sole closed string above. New writes cap each summary and error serialized
  JSON string token at 64 KiB, including quotes and escapes;
  `cron_history.cron_summary_cap` remains effective below that ceiling but
  cannot raise it. Old JSONL rows remain decodable and owner-readable and are
  not rewritten. Cursor-mode readers apply the same encoded-token limits to
  legacy and post-redaction strings, while absent added fields remain
  unresolved.
- Existing `GET /api/crons/history` callers keep offset paging, request
  parameters, response fields, and the per-Job merge shape. `paging=cursor`
  selects the additive Run Ledger contract. Authorization results intentionally
  narrow for pre-migration app rows without an incarnation proof; owner results
  do not.
- `GET /api/crons/{id}/history` and
  `GET /api/crons/{id}/history/{run_id}` keep their paths and current fields.
  Run detail adds optional `route_labels`; collection history never adds route
  data. Owner reads retain their current legacy rows. Member-own reads retain
  their existing per-Job rule. An app receives the existing missing/foreign
  refusal for a pre-migration row that lacks `auth_app_installation_id` or
  `auth_job_instance_id`, including when the current Job has the same app name
  and `job_id`. An internal-secret call from an app-owned session keeps
  `GET /api/crons/{id}/history` for the unstamped Jobs its session currently
  owns, with the same response shape and SEL row. It now also needs the Job's
  incarnation id, sees only Runs written for that incarnation, and loses its
  pre-migration Runs, which stay owner-readable. It no longer reaches a Job that
  another app's `created_by` stamp owns, which base admitted when the
  `session_key` matched. Its Run detail refusal and `crons.run` admission are
  unchanged.
- `POST /api/crons/occurrences/preview` is additive, read-only, and unused by
  old clients. Its exact remote-pane read-like classification lets relayed
  Schedule use it without changing authentication, Origin, or CSRF. It changes
  no Job, scheduler, run, or history record. Its 1 MiB raw-body ceiling is its
  own route limit, below the dashboard's app-wide `client_max_size`. An app
  call adds one `crons.preview` SEL scope row; owner calls add none.
- `GET /api/crons` adds only the optional `current_scheduled_for_ms` live-claim
  field; old clients ignore it.
- Stored `status` values stay `success`, `failure`, `timeout`, or `cancelled`.
  Normalized `outcome` is additive and derived.
- Retention caps remain. Cursor-mode `total` means matching rows in the
  authorized global-index/per-Job intersection. Per-Job routes may retain more
  rows and say so by their separate total. New per-Job eviction removes the same
  global key; cursor reads omit legacy stale keys without rewriting old files.
  Caller-requested ordinary deletion still purges both stores and leaves no
  collection or detail row; automated one-shot removal still retains its
  completed Run and marks it only after successful settlement.
- App history access intentionally tightens for old rows; it does not widen. No
  pre-migration app row lacking `auth_app_installation_id` or
  `auth_job_instance_id` remains app-readable, even while a same-named current
  app Job exists. Direct-app rows written after migration require the current
  authoritative enabled installation receipt to match
  `auth_app_installation_id`. Unmarked rows additionally require the same
  current Job incarnation; a removed automated one-shot uses the marker only in
  place of that Job. Disable makes the receipt ineligible until the same
  installation is re-enabled. Uninstall retires it, so a later same-name
  installation cannot read marked or unmarked rows from the prior install. An
  own-session per-Job history read requires the current session-owned Job and
  its incarnation id on the row, and never uses the marker. All denied rows remain owner-readable and are
  neither deleted nor rewritten.
- Existing owner, member, and teammate route gates remain. Filters cannot widen
  them.
- A browser with saved List column widths can ignore those values after the
  table retires. Before new history writes or app history reads, one idempotent
  migration creates a protected `auth_app_installation_id` receipt for every
  installed app lacking one and gives each live Job the matching receipt id plus
  an `auth_job_instance_id` when absent. It does not rewrite history: no old row
  has immutable app-installation or Job-incarnation proof, and matching by app
  name, `job_id`, current Job, installation name, or timestamp could transfer an
  earlier installation's row. Existing rows without both snapshots remain
  owner-visible and fail closed for apps.
- The change is reversible by code revert. Additive Job and history fields remain
  harmless to the old decoder.

## Security considerations

The main risk is an authorization or inference bug in the richer history query.
A filter is not an authorization check.

1. **Authorize before filtering.** Build the caller's allowed row set from the
   authenticated app name, a current authoritative enabled installation receipt
   with matching `auth_app_installation_id`, and then either the same current Job
   incarnation or the closed automated-retention marker. The marker substitutes
   only for the Job. Apply Job, owner, execution Bot, app, session, time, outcome,
   and trigger filters only inside that set. The own-session per-Job history
   admission builds no set: it admits one current session-owned Job on one route
   and returns only that Job incarnation's Runs.
2. **Keep display and authorization separate.** `job_name`, `job_timezone`,
   `schedule_precision`, `execution_member_id`, `creator_member_id`,
   `origin_app`, owner labels, session, and routes may filter or explain a row.
   None authorize it. App access requires matching `auth_app` and current
   `auth_app_installation_id` before the independent Job-incarnation-or-marker
   proof. Own-session per-Job history admission compares the current Job's
   `session_key` from a strict store read, never the Run's `session_key`
   snapshot. Member access remains the per-Job resource check.
3. **Use independent server ownership sources.** The gateway mints
   `auth_app_installation_id` into a protected installation receipt and copies it
   into each app-owned Job; `auth_app`, that id, and `auth_job_instance_id` are
   snapshotted when the Run is written and are never request fields. The
   retention marker is absent then and can be minted only after the automated
   settlement seam proves it removed that same Job incarnation. It cannot replace
   the app-installation check. Owner or Bot filters cannot prove ownership.
4. **Fail closed on old, removed, or missing scope.** Every direct-app read
   requires a matching `auth_app` and current enabled installation receipt with the same
   `auth_app_installation_id`. An unmarked row additionally requires the same
   current Job incarnation; an exact automated-retention marker is the only
   exception to the Job requirement. Missing, disabled, uninstalled, malformed,
   unknown, and mismatched values deny without legacy fallback. Disable,
   uninstall, owner removal, caller deletion, and generic owner sweeps cannot
   mint the marker. Uninstall retires the installation id, so reinstalling the
   same app name cannot read prior marked or unmarked rows. The own-session
   per-Job history admission is the only other app path. It fails closed on a
   missing or transferred Job, a stale or foreign session, a missing or
   different Job incarnation, a marker-only row, and a busy or unreadable store;
   it never reaches Run detail, Run Ledger, or preview. This intentionally
   removes app access to every pre-migration row without the proofs its path
   requires; the owner still sees it and member rules do not change.
5. **Prevent count and search side channels.** Drop stale global keys by exact
   per-Job detail-key presence before any response set is built. Then compute
   totals, ranges, group counts, facet counts, empty states, and cursor verdicts
   only after authorization, field projection, and redaction. A foreign or
   detail-evicted row changes none.
6. **Authenticate cursor state.** HMAC covers the caller identity; for an app
   that identity includes both app name and `auth_app_installation_id`, plus the
   contract version, filters, grouping, sort, page size, expiry, anchor, and last
   key. Identity, filters, grouping, sort, and page size enter only through the
   fixed 32-byte `query_digest`, which the server recomputes from the repeated
   request. A server-issued cursor therefore stays at most 807 bytes, under the
   4,096-byte cap, and carries no filter value. Every page rebuilds authorization and the current enabled installation
   match. All malformed, stale, tampered, cross-principal, disabled-app, and
   cross-installation cursors share one bounded refusal.
7. **Redact before searchable display.** Job name, summary, error, and trace use
   existing credential and exfiltration-URL redaction. Collection search matches
   only redacted fields. Routes never enter collection search. An authorized
   detail projects and redacts route labels after its resource check.
8. **Bound every input and output.** The numeric and byte caps in Query and
   response are contract values. Summary and error each have an
   operator-independent 64 KiB encoded JSON string-token ceiling at write time,
   including quotes and every escape. Cursor projection applies the same limit
   to legacy values and remeasures every post-redaction string. With all other
   strings bounded by their encoded tokens, the production encoder keeps 500
   maximum groups, the envelope, cursor, and one maximum row below 1 MiB, so
   byte paging always advances without cutting a row or omitting it from the
   cursor walk. Literal search admits no regular expression; history time
   filters are base-10 integer milliseconds with `[from, to)` bounds; malformed
   input gets deterministic `400` codes.
9. **Keep rendered text inert.** Job names, summaries, errors, route labels, and
   traces render as text. No run field reaches an HTML, style, script, or URL
   sink without the existing context-specific safety check.
10. **Do not expose raw creator or route data.** Collection rows return neither.
    Run detail returns only bounded, localized label descriptors after caller
    projection and redaction, never raw `created_by`, `person_owner_key`, or a
    fallback address.
11. **Keep detail authorization.** Selecting a row does not authorize its trace.
    The detail route repeats the resource check and redaction.
12. **Audit scoped app reads.** App history reads continue recording the app-name
    and installation-id scope decision after the new query pipeline applies it.
    Own-session per-Job history keeps its one `crons.history` row per decision.
    Each app occurrence preview writes one `crons.preview` row: `allowed` with
    authorized counts, `denied` without a current installation receipt, or
    `error` when the store cannot prove scope. It never names a requested id.
13. **Scope and bound preview before expansion.** The occurrence route
    authorizes Jobs and retained Runs before schedule iteration. Foreign and
    missing ids are indistinguishable, and response counts, errors, dense rows,
    and timing include authorized resources only. One shared budget reaches
    every scheduler inner loop, and expansion runs off the event loop. The
    1 MiB raw-body ceiling is enforced before parsing and is proven to admit the
    maximum legal request with worst-case escaping.

The implementation's negative tests are release gates, not optional coverage:
foreign app, present `auth_app` mismatch, missing or mismatched app-installation
id, disabled or uninstalled app, marked row after same-name reinstall, missing or
mismatched Job incarnation, pre-migration row under the same current app name and
`job_id`, same-name reinstall against unmarked history, cross-member,
caller-supplied owner spoof, foreign preview id, same-installation marked
automated `delete_after_run` retention success, unmarked disable/uninstall/owner-removal denial, unknown marker denial, legacy
row without a continuity proof, missing retained-run display snapshot,
ordinary-deletion purge, per-Job-evicted index cleanup, seeded legacy
stale-index omission, detail missing/foreign equivalence, filtered-count
inference, redaction-before-search, oversized new and legacy summary/error
projection, control/newline/quote/backslash/non-BMP escaping, post-redaction
expansion, maximum-shape 500-group one-row progress, on-disk index route
omission, invalid-cursor and cursor-digest replay cases, own-session denial for a
removed, transferred, stale-session, or reincarnated Job, own-session
marker-only and pre-migration row omission, own-session no-widening to detail,
Run Ledger, and preview, `crons.preview` SEL rows, and the maximum-shape preview
body with its one-over boundaries must all deny, purge, clamp, advance, accept,
or omit as specified.

## Alternatives considered

### Keep the current tables and only reduce columns

This lowers density but keeps the core ambiguity: jobs, expected occurrences,
and completed runs still share row grammar. It also leaves Calendar and history
search unchanged.

### Add browser-only Executions filters

Rejected. Filtering one loaded page would look like a complete search and make
counts, groups, and paging false. Authorization-scoped server filtering is the
minimum truthful contract.

### Keep the dot calendar and improve its legend

Rejected. A larger legend does not fix color collisions, tiny targets, frequent
job visual mass, occurrence selection, or the narrow-screen chart.

### Make List, Calendar, and Executions separate routes

Rejected. They share scope, selected objects, Add Job, state words, and actions.
Separate routes would duplicate the shell and make cross-view context harder to
see. URL state still makes each view linkable.

### Rewrite all history into a database before redesigning the UI

Rejected for this change. The capped global index, intersected with bounded
per-Job detail keys, can support the Run Ledger query and stable anchored cursor
defined here. Future evictions clean the index; reads omit legacy stale keys
without rewriting files. A database migration would add a one-way change
unrelated to the product decision. If measured intersection cost misses the exit
bar, that evidence should trigger a separate storage RFC.

### Backfill owner snapshots into old rows

Rejected. A live Job can safely enrich display fields for its old rows for the
owner, but a legacy row cannot prove the app installation or Job incarnation that
produced it, and a retained automated one-shot's owner cannot be reconstructed
reliably after its live Job disappears. Guessing would turn missing data into an
access decision. Unknown is safer and honest.

### Ship the API and each view in separate pull requests

Rejected by the owner. Smaller reviews would create mixed states: visible
controls before complete server scope, an unused API contract that may drift, or
one view using new object words while the others keep old meanings. One atomic
PR costs reviewers a larger diff, so its internal phases, contract tests, and
single acceptance bar make that cost explicit.

## Resolved decisions

Blake resolved the four product choices on 2026.12.14:

1. **Atomic boundary:** one implementation PR carries the server contracts and
   all three views. Internal phases are review checkpoints, not merge units.
2. **Runway default:** Day opens three hours before NOW through nine hours after
   it. Week opens one day before NOW through six days after it.
3. **Occurrence source:** the bounded, authorization-scoped server preview is
   the only source. It reuses scheduler logic; the browser parses no cron.
4. **Route display:** authorized Run detail shows localized, redacted route
   labels. Collection rows, search, filters, groups, totals, and cursors carry no
   route data.

These owner decisions settle product shape. The RFC remains `draft` until a
maintainer accepts it.
