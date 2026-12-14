# Work ledger (conductors and workers)

The work ledger is the shared record between a **conductor** session and the
**worker** sessions it dispatched. The conductor breaks a goal into items, stands
up one session per item, and then learns what each worker did by reading a
record — not by reading the worker's transcript.

That is the whole point. A transcript has to be interpreted, it grows without
bound, and it can carry an instruction. The ledger carries schema-bounded fields
instead: a worker writes a status, a summary, and pointers to what it produced,
and the conductor reads them as data.

## When you want a conductor

Use one when a goal is too large for a single session and splits into pieces
that can run at the same time — "clear the flaky-test backlog", "push these six
pull requests green". Each piece gets its own session, its own context, and its
own tab you can open and steer.

The conductor first counts the independent lines of work: two pieces are two
lines when neither needs the other's result and they do not change the same
file. Each line becomes one work item, with its own worker, when all three
hold:

1. **Independent** — it does not consume another item's output. Two pieces that
   hand off to each other are one item.
2. **Assertable** — you can name its completion condition before it starts.
3. **Long-running** — judged for each line: long enough that you would
   plausibly want to watch it.

A goal of one line is one item, so one long session is the better shape, and
a conductor would only add overhead.

To start one, open a session on the **`kirocrew-conductor`** agent (see
[Agents](agents.md) for the per-session, per-thread and per-cron selectors), which
is what a conductor mode chat runs on, and give it the goal. Its operating procedure ships as the `goal-conductor` skill.
`kirocrew-ledger-conductor` is a deprecated alias of the same spec, kept for one
release so an existing session or cron that names the old string keeps resolving.

## The item

An item is the unit of dispatch. It holds:

| Field | Written by | What it is |
|---|---|---|
| `title` | conductor | what the item is, up to 200 chars |
| `acceptance` | conductor | the completion condition, stored verbatim |
| `round` | conductor | which dispatch round the item belongs to |
| `decision` | conductor | what the conductor decided and why |
| `verdict` | conductor | the acceptance evaluator's answer |
| `fails` | conductor | how many acceptance attempts came back `fail` |
| `pending_wake_at` | conductor | on a `pending` verdict, when to recheck the acceptance: an ISO-8601 time with a zone, at most 24 hours ahead |
| `state` | conductor | `open`, or terminal: `accepted` / `rejected` / `abandoned` |
| `status` | worker | `progress` / `done` / `blocked` / `question`, and `reply` while `work_ledger.remote_dispatch` is on |
| `reason` | worker | on `blocked` / `question`, when only a person can move it: `approval` / `needs_human` |
| `wake_at` | worker | on `progress`, when the worker will resume: an ISO-8601 time with a zone, at most 24 hours ahead |
| `summary` | worker | the worker's own account, up to 500 chars |
| `artifacts` | worker | pointers to what it produced |
| `pr` | worker | a pull-request number it produced |
| `discussion` | worker | only when it hosts a discussion: where it stands, shown on the goal board as a discussing row |

The conductor writes its half with `work_ledger_record` (one action per call:
`goal`, `create`, `bind`, `decide`, `verdict`, `accept`, `close`) and reads the
ledger back with `work_ledger_read`. When it relays an item's question to the
person, it records what the item needs, why, each option with what it leads to,
and its pick with `work_ask_record`, a deferred tool it loads first; the
person's welcome shows that record, and `decide` or `close` clears it. A patrol
cycle reads it with `compact=true`
(status columns and derived flags only), or, with the Runtime Fabric feature preview
on, with `summary=true` past about 30
items or once a compact read comes back truncated; `item_id`, `state`, `since` and
`events` narrow a full read. A compact or `item_id` read carries only the goal's
first line, at most 200 characters and ending in `…` when cut; a read without
either carries the whole goal, and `goal_id` / `goal_version` say whether it
changed. A reply over the tool-result limit comes back as
valid JSON marked `truncated`: event tails go first, then oversized acceptances
are elided, then rows are dropped (closed first, then open oldest-created), and
the newest open item is always kept. With the Runtime Fabric feature preview on, a
large board is read with `summary=true` instead, whose size does not grow with the board: counts by
state, open status and flag; a `reconcile` block (closed, open and working,
open and queued to start, open and listed, open with no worker, open and
silent, and `balanced`, false when an item was created but is no longer on the
board; `on_board`, `not_on_board` and `balanced` always cover the whole board,
while `state`, `item_id` and `since` narrow the counts and the page); and one
page of only the open items whose next move is the conductor's, each naming its
`needs` (question, blocked, a person's steer newer than the last decision, an
undelivered report, orphaned, no worker, a worker that never reported and has no
turn running, stale, done, pending overdue, a bar that is not concrete). `limit`
(default 50, at most 200) sizes a page and `after=<next_after>` reads the next.
A worker writes its half with `work_report` and reads its own item with
`work_brief`. A conductor whose ledger files read as damaged or missing rewrites
them from the crew log with `work_ledger_rebuild`: every accepted write was
recorded there, so the files are a cache of that record. It takes no arguments,
acts only on the caller's own ledger, and is refused when the crew log is off.

The two sets are disjoint, and that is enforced by the tools rather than by a
rule: the reporting tool takes no parameter that names a conductor field, so a
worker cannot write a verdict, a state, or its own acceptance condition.

## The crew log must be on

Every write here is recorded in the crew log, so the whole board depends on it.
The crew log is on by default. With `KIROCREW_CREW_LOG` set to a falsy value (`0`,
`false`, `no`, `off`) or to any value it does not recognise at gateway start, `work_ledger_record` and `work_report` both
answer `409 crew_log_off`, and `work_ledger_rebuild` is refused for the same reason.
Reads are unaffected. To switch it back on, unset the variable (or remove it from
`~/.kiro/crew/.env`) and restart the gateway.

A deployment that sets the flag off has no board writes at all, so leave it on
wherever a conductor runs, rather than discovering the refusal from a worker that
cannot report.

**The acceptance condition is named before dispatch, not after.** It is one of
six kinds: `pr_checks` (a pull request's checks are all green), `pr_merged` (a
pull request has merged), `edition_check` (a check an installed edition
provides through `kirocrew acceptance-check`, for work that lands where the
evaluator cannot read it itself), `git_commit` (a local branch, named by an
absolute repository path, has a commit past a base sha), `file` (a path
exists), or `human_approval`
(you accept it — legitimate for a design review,
and never machine-evaluated). There is deliberately no "run this command" kind,
so "the tests pass" is expressed as `pr_checks` on the pull request that carries
the work, and CI's verdict is the one that counts.

A condition may name a value that only exists once the item starts — a pull
request number is the common case. The conductor stores it as `TBD`, the worker
reports the real number, and the conductor promotes it into the condition by
hand after looking at it. A worker's claimed `pr` is never read as the bar,
because a worker that could fill in its own bar could point it at somebody
else's already-green pull request.

Limits: 32 open items per conductor; with the Runtime Fabric feature preview on,
no cap on open items per conductor by default (256 with
`KIROCREW_MEMORY_GUARDS=1`, 32 where chats do not share processes) (an item in a terminal state -- accepted,
rejected, abandoned -- does not count toward the open cap). There is no limit on
how many items a board creates over its life. Every item stays on the board, listed
and readable. In a conductor mode chat's Milestones list you can hide a milestone
that was not done (the Hide button on its row): that hides its row in your browser
only, the list's count and Recap still count it, "Show again" under the list brings
it back, and the board itself keeps the item. The crew log's fold, which feeds a crew's status and the pipeline
board, keeps open items and
the 32 most recently closed items whole and only counts older closed ones, so it is
bounded by what is open, not by history. Those counts (the conductor header's
`created_total`, and "N of M items accepted" in a crew's status) still cover every
item the board ever created. A conductor may dispatch a
conductor only once by default — depth is capped at 2, so a second-level
conductor's own children are workers. An operator who runs a deeper
organization raises the cap with `work_ledger.max_depth` (2 to 10); `work_ledger_read`
reports the cap in force as `max_depth`, and a `depth_exceeded` refusal names
the setting. Lowering the cap does not close ledgers that are already open: it
refuses new ledgers and new items at the levels it removes. A bound team lead's or
goal conductor's `work_report` runs without an approval prompt: their allowed
tools include `@kirocrew-work/work_report`, as every worker's do, so a deeper run
that nobody watches still wakes its parent. The pipeline and security conductors
keep it gated. A worker holds one open item at a time.

## Other refusals

With the crew log on, a write can still be refused. Each answer carries a `code`:

| Code | What happened | What to do |
|---|---|---|
| `503 crew_log_unrecorded` | The store took the write but the crew log did not confirm it, so the write is undone and counts as not done. If the undo itself fails, the board turns `cache_dirty`. | When the message says the write has been undone, retry it; that holds for a `create` too, whose item was removed. When it says the write could not be undone, read the board before retrying (a `cache_dirty` refusal: see the next row). |
| `409 cache_dirty` | An undo failed, so the board's files may not match the record. Reads and writes of the board (`work_ledger_read`, `work_ledger_record`, `work_brief`, `work_report`) are refused until it is repaired. | Run `work_ledger_rebuild`. To keep the files as they stand instead, remove the marker file the message names. |
| `400 work_entry_too_large` | The write does not fit one crew-log line. | Shorten the fields you sent. |
| `400 work_item_too_large` | The item predates the record and, written whole, does not fit one line; usually its acceptance is too large. | The conductor shrinks it with `work_ledger_record action=accept` and a smaller acceptance. |
| `409 crew_log_incomplete` | `work_ledger_rebuild` refused: the crew log cannot rebuild this board completely (an unreadable unit, or a goal the log never recorded). | Follow the message: repair those units, or record the goal again, then rebuild. |

**A write whose reply is lost lands once.** Each post waits 30 seconds for the
gateway's reply. When a slower write ahead of it holds the board, the reply can
miss that window while the gateway goes on and records the write. So every
`work_report`, `work_ledger_record` and `work_ask_record` write carries one
request id, and the tool sends it again under that id while the reply is lost.
The gateway answers the repeat with the first post's reply instead of recording
the write twice, and the tool answers `Recorded.` as usual. A close that carries a
verdict is two writes, each with its own id. All the posts of one tool call share
65 seconds (55 with the Runtime Fabric preview on), so the call ends well inside the
harness's 120-second limit.

When no reply comes back in that time, the tool answers `Error: no reply from the
gateway after N tries (...)` and says the write may still be recorded, never that
it failed. Before sending it again, a worker reads `work_brief` and a conductor
reads `work_ledger_read item_id=<id>`. For a close with a verdict, the reply names
the write whose answer was lost. The gateway keeps the first reply in memory, so a
gateway restart between two posts runs the repeat as a new write. The tool then
adds a warning that the write may be recorded twice. `work_ledger_rebuild` carries
no id: running it again rebuilds the board from the same crew log.

## Dispatch order: create, bind, seed

The conductor mints the item, attaches the session, and only then sends the seed
prompt. That order is not cosmetic. Binding before seeding means a worker's
first `work_brief` always finds its item; the other order leaves a running
worker with no binding, which is neither visible in the ledger nor recoverable.
A bound item with no seed is visible, and gets seeded on the next cycle.

The seed is the worker's whole contract. A worker session inherits no context
from the conductor beyond it.

With the Runtime Fabric feature preview on, many items go in one `@kirocrew-dashboard/work_dispatch` call with `items`: the title, acceptance
and seed are templates whose `{{name}}` placeholders each item's values fill;
`agent`, `model`, `reasoning_effort` and `skills` reach every item's session as a
one-item dispatch hands them on, and `guidance` (or the chat's default) is checked once
for the whole call, so a refused one creates no item. The gateway (`POST /api/work-ledger/dispatch`) creates every item and answers at
once, then opens, binds and seeds the sessions in the same order, one at a time.
At most 1,000 items go in one call, each value at most 2,000 characters. Each
item's rendered fields are sized from the template and the values before any is
built: an item whose title would pass 200 characters, whose acceptance would pass
65,536 (one crew-log line, which the create counts in bytes), whose seed would pass
50,000 (what a send takes) or whose session title would pass 50,000 is refused on
its own, and the rest go on. A call that would render more than 16,000,000
characters over all its items is refused whole: split it into smaller calls. An
item missing a value for a placeholder is refused on its own before any field is
built, and an acceptance nested too deeply to read refuses the whole call. At
that bound one call's measured peak is about 0.45 GB with characters outside the
Basic Multilingual Plane, most of it the stored copy of the batch, whose JSON
writes each such character as 12 bytes.
A start that fails is written on its item: a failed open or bind as a decision
naming the step and the error (the item stays open with no worker), a failed
seed as a `blocked` report on the bound item. `retry_unbound=true` starts again
every open item of an earlier batch that has no worker and no start queued.
A batch's stored specs are removed by that read, and by the start pass after a
restart, once every item of the batch is closed.
The tool gate refuses a call whose arguments name 256 paths or more (every
`path`, `file_path`, `filePath` or `targetFile` value at any depth, the
acceptance template's included), so the `items` description states that bound
and a larger batch goes in several calls.
A gateway that stops starts no more of a batch, and after the restart it starts
those items again by itself, by the same rule, while your session is open; close
an item you do not want started.

## `work_brief` — what a worker reads

A dispatched worker calls `work_brief` first. It takes no arguments: which item
you are bound to is resolved from your own session, never supplied. It returns
the item's `title` and `acceptance` — together, the definition of done — plus
the round, the conductor's latest `decision`, your own last reported status, and
your own `session_key`: the key your item is bound to, which session tools such
as `session_rename` take as a target on an agent that mounts them. It is never
another session's key. A dashboard conductor reads its own key as
`conductor.slot_key` in `work_ledger_read`.

**`decision` is the only field to read as an instruction.** Everything else it
returns is state. It does not return the conductor's goal or any sibling item: a
worker has neither.

A session that is not a dispatched worker gets `not_bound`, which is also how a
root conductor learns it has no parent, and how a `kirocrew-worker` started with
`spawn_run` learns that its task message is the whole task. A worker calls
`work_brief` first whatever its first message says, so it never works out for
itself whether it is bound, and one that is bound cannot skip its brief. Only
`work_brief`'s refusal names the message as the task: a refused `work_report`
may come from a worker whose item moved to another session.

## `work_report` — what a worker writes

One call, four statuses, and a fifth under a Feature Preview:

| `status` | Meaning | Who acts next |
|---|---|---|
| `progress` | moving, nothing needed from anyone | nobody |
| `blocked` | an external dependency stopped the work | the conductor clears or re-plans around it |
| `question` | a decision the conductor owns is needed | the conductor answers |
| `done` | the worker claims acceptance is met | the conductor verifies |
| `reply` | the worker's answer to a follow-up the conductor sent it; needs no evidence and claims nothing finished. Accepted only while `work_ledger.remote_dispatch` is `true` (default `false`, read on every call); with it off, `reply` is refused as an unknown status. Like any report it replaces the item's last status, and like `done` it leaves the next move with the conductor, so it is never flagged `stale` | the conductor relays it |

**`blocked` and `question` differ by who must act.** That is why they are
separate values and not one "stuck". A build the worker does not control is
`blocked`; a choice only the conductor can make is `question`.

**`reason` says when a `blocked` or `question` report waits on a person.**
`approval` means a tool approval timed out or is waiting, and `needs_human`
means the worker says only a person can unblock it: credentials or a
permission, spend, an irreversible step or deleting someone else's work, a
costly preference nobody can infer, or a choice the person asked to make. It
is the worker's claim; the conductor checks it against those five and decides
any choice that fits none, so a worker with a recommendation reports
`question` without it. A wait on a build, service or other item
carries no reason. It is refused on `progress` and `done`, and every report
replaces it. When every open item waits on a person (`approval` or
`needs_human`, or a `human_approval` bar whose worker is done or that has no
worker), the conductor relayed each with a current `ask` record
(`work_ask_record`), and nothing on the ledger changed since the conductor's
last turn, the conductor's `work-ledger` watch holds: no turns, no extension,
and the goal popover says it is waiting on you. A worker's new report releases
it, and so does a `decide` or `close` (both clear the `ask`); the conductor's
other writes do not.

**`wake_at` says a `progress` report is a wait until a known time.** The item is
not flagged `stale` before that time, so the conductor mode sidebar does not call the
worker stalled; once it passes, the staleness window runs from it. The exception is
a worker whose own loop is active but cannot fire (held on an unanswered approval,
or past its budget or cycle cap): its `wake_at` is ignored and the normal window
runs, because the wait it declared leans on a loop that wakes nobody. A `wake_at`
that does not parse with a zone, is in the past or is more than a day ahead is
refused (`wake_at_invalid`, `wake_at_in_past`, `wake_at_too_far`), and so is one
on any other status (`wake_at_requires_progress`): a longer wait is a `blocked`
report. Every report replaces it, and binding the item to a new worker clears it. Nothing wakes the conductor at that time yet; a
worker still idle one window after it is flagged `stale` like any other. A
remote-dispatch report does not carry it to the hub's board yet.

**`discussion` is where a discussion the worker hosts stands.** It is an object: `phase` (`talking`, `checking`, `asking` or `done`), `round`, `minutes`, `direction` (up to 200 chars), `agreed` (up to 8 lines), `disputed` (up to 5 `{point, sides}`), `checking` (up to 3 lines), `recent` (up to 6 `{who, text}`), `rounds` (up to 6 `{round, lines}`, `round` 1 to 99, `lines` up to 4 `{who, text}` with `who` up to 20 chars and `text` up to 120: the talk so far, one short line a participant each round) and `thread` (up to 512 chars), an http(s) URL or an `/artifacts`, `/chat`, `/schedule`, `/capabilities` or `/settings` path to the full back-and-forth. The worker sends the whole object every time; each report replaces it, and one without it clears it. A part over its cap, malformed or unknown is refused whole (`field_too_long` or `invalid_value`), and the refusal's `field` names the part, such as `discussion.agreed[3]`: nothing is cut. It rides the `work/recorded` entry and the work fold, so `work_ledger_read` and the goal board read it. The goal board shows an open item that carries one as "Discussing", with its counts on the row and the rest behind a toggle; the conductor mode Board draws `rounds` there as the talk, round by round, and marks the row live while `phase` is `talking` or `checking` and the host's turn runs. A question for the person still goes through `status: question` and the board's needs-you band.

**A report is the only thing that wakes a conductor.** `blocked`, `question`
and `done` (and `reply`, while `work_ledger.remote_dispatch` is on) pull its
`work-ledger` loop forward to within seconds. `progress`
does not, which is what makes a pause cheap: a worker that stops to wait reports
`progress` and its conductor spends no turn hearing it. A worker turn that ends
having reported nothing wakes nobody, and neither does a worker's session
closing. What covers a worker that crashed or went silent is the item's own
`stale` and `orphaned` flags, read on the conductor's ordinary patrol tick;
those also cover a worker whose process died with its session still open, which
no wake ever did.

**A report the harness never delivered is not silence.** When a worker's
`work_report` or `work_brief` call fails before it reaches the ledger (KAS
answers a tool name it cannot resolve with `Tool "work_report" is not
available.` and never calls the server), the gateway sees the failed call in
the worker's own turn and records it beside the item. The item then reads
`report_undelivered: {tool, at}` on `work_ledger_read` (full and compact) and on
the Crew board ("couldn't send its report", or "couldn't read its brief" for a
failed `work_brief`), the conductor's watch is pulled forward, and the wake it
delivers names the item with `reason=report_undelivered`. The flag is not a
ledger write: the next `work_brief` or `work_report` call that gets through
clears it. A conductor that sees it checks the worker's session and pull request
and tells you what it finds, rather than calling the worker stalled.

**A change of the host's posture wakes it too.** The host posture is the worse
of memory (`ample`, `tight`, `critical`, as `resource_status` reads it) and disk
(a temp root low on space or inodes is `tight`, under 3% space or 200 inodes
`critical`). When it changes, every conductor with an active `work-ledger`
patrol is woken once, with the reading:
`[work-ledger wake] host posture is tight (memory 3.1 GB free; /tmp LOW on space, 6% space free, 40% inodes free (90000 inodes))`.
When the agents' own memory ceiling is the tighter figure, the reading says so, as
`resource_status` does: `memory ~0.4 GB left under the 48 GB agent memory ceiling, ~16 GB free on the host`.
A patrol held because every open item waits on a person is released by a
posture change too, so the wake still reaches the conductor.
The same posture again wakes nobody, and `ample` wakes nobody until a worse
posture was seen. While it stays `tight`, one more wake comes each time free
memory falls another 1 GB, or the worst temp root another 2 points of free space
(of free inodes, named "inodes free", when roots are short of inodes alone),
below the reading at the last posture wake (under `critical`, 0.5 GB and 1 point);
a recovery wakes nobody and leaves that reading where it is, so memory that
recovers and falls back wakes it at most once while disk space holds, not on
every fall:
`[work-ledger wake] host posture still tight and worse (memory 2.9 GB free, was 4.0 GB at the last wake)`.
These share the posture's hourly wake budget of 12, one per 300-second patrol
tick. A worker bound to an open item also wakes it when its process tree
first holds a quarter of host memory (again only after it drops below a fifth),
or, while the host is `tight` or `critical`, grows 2 GB since the last wake about it:
`[work-ledger wake] worker it_1a2b3c4d grew to 16.2 GB (27% of RAM; +3.1 GB since the last wake)`.
That wake is charged to the item's own budget. It reads the sizes the session
watchdog already measures, and never names a worker the same watchdog pass has
just recycled. It is off when `session.watchdog_rss_max_mb` is 0,
and `resource_status` then says so. For a conductor, `resource_status` also lists each worker
bound to an open item on its own board, by item id: its memory, process count,
largest test run, whether a turn is running, and the free space of its working
volume. No other session is shown.

Reports belong at real milestones, not on a timer.
`summary` is capped at 500 characters.
A longer one is **cut to the cap, not refused**: the stored value carries a note
saying how many characters were dropped, and `work_report`'s reply repeats it
with the length the caller sent, so a worker learns it overran in the same
round-trip that accepted the report instead of spending another one rewriting
it. Evidence goes in `artifacts` as pointers — a branch, a commit, a path, a
pull request number. A `done` with no `artifacts` and no `pr` is refused
`done_without_evidence`; a check that could not run is still an artifact when
it says so, e.g. `{"tests": "not run: harness unavailable"}`.
`artifacts`, `pr` and `status` are still refused when they
are wrong or oversized: a truncated pointer is a broken pointer, while prose cut
at the cap still reads.

## A person's steer

An item can carry a `steer` event: the time, actor `person`, and the person's own
text, redacted and cut to 500 characters. It records that the person typed into
the crew member (the worker session) that holds the item, from a conductor mode chat.
It is also written, with fixed text and nothing from the tool call, when the
person answers a tool approval in that crew member's chat while the item's last
report is `blocked` or `question` with reason `approval` and nobody has answered
it yet (`work_ledger_worker.record_approval_answered`). One is written per such
report, so the Board, the sidebar count and goal-board stop showing the item as
needing you once the approval it asked for is answered.
`work_ledger_read` shows it in the item's events. A steer moves no field: status,
acceptance and verdict stay where they were, and acceptance stays the evaluator's.
A person's steer outranks the conductor's decision. It is written when your
message reaches the crew member, whether you typed it in the side panel's steer
box or in the crew member's own chat.

## Why `done` is a claim

A worker's `done` never closes an item. The conductor runs the acceptance
evaluator against the item's own condition and records the answer with
`work_ledger_record` as a `verdict`.
The evaluator is the `accept_eval` tool on `kirocrew-work`. Called with no
arguments it reads the stored condition of every item whose worker reported
`done` from the conductor's own ledger, so the conductor reads nothing first and
copies no document; an item that is not `done` is never evaluated. Each answer
carries what the worker reported (`reported`: its summary and claimed `pr`), the
`fails` so far and the worker's session key; an item that has read `pending` past
its budget also carries `pending_overdue`, the conductor's last `decision` and its
stored `acceptance`, and a bar that is not concrete yet comes back with its stored
`acceptance` too. A reply too large for the tool-result limit leaves those fields
out, stored bars first, and says so (`truncated`); if it is still too large it
names the last items under `omitted` for a call of their own, and past that drops
the last skip reasons, counted under `skipped_omitted`. A `pass` is
then recorded and closed by one write, a `close` that carries the `verdict`.
With the Runtime Fabric feature preview on, with `settle=true` the tool makes those writes itself, from the evaluator's
answers only: it records each verdict (a `fail` counts one more in `fails`),
closes each `pass` `accepted` (both writes carry the `acceptance` it evaluated, as
stored, and the ledger refuses either one, under `write_failed` with nothing closed,
when the item's bar was replaced meanwhile; with the preview on, any `verdict` or
`close` that carries `acceptance` is checked against the stored bar, not only
settle's, and one without it is not checked), leaves a `fail` it already recorded alone until
the worker reports `done` again (a `done` report after that verdict in the item's
event list, by position, not by time stamp), and answers with counts and only the items that
did not close (too large, it drops rows from the end of `skipped`, `not_settled`,
`worker_open` and `write_failed`, in that order: cut `not_settled` ids are named under
`omitted`, other cut rows are counted under `<list>_omitted`); `close_workers=true` also closes each accepted item's worker
chat, and names under `worker_open` a chat it could not close (the item is still
closed; `session_close` can close the chat). A ledger-fed call evaluates its items a few at a time without holding the
server's other calls (a worker's `work_report` included), reads the items
without their event tails, evaluates an item already recorded `pending`, `fail`,
`refused` or `error` (a check that timed out) after the ones not judged yet, and
stops after 2 minutes, well inside the time a
caller waits for a tool call: it counts what it did not reach under `left` and
names the first 50 under `not_evaluated`, so the conductor calls again until
`left` is 0.
The tool runs the
goal-conductor skill's bundled script in-process with typed arguments, takes no
command or path to run, and is auto-approved for the conductor and the team
lead, so an unattended verify cycle waits on no click. The script still runs by
shell for an older spec. The verdicts are:

- `pass` / `fail` — final for that cycle.
- `pending` — the condition is not true yet; keep waiting, for at most 24 hours on
  end. Past that the item reads `pending_overdue`. The conductor does not ask:
  the first time it keeps waiting, which starts a fresh 24 hours, and says so;
  the second time it drops the item and reports it. A `human_approval` bar is
  never overdue: it waits for your answer.
  A `pending` verdict may carry `pending_wake_at`, when the conductor expects the
  condition to have settled. Its `work-ledger` patrol then wakes it once, at the
  first tick at or after that time, while the item is still `done` and `pending`,
  rather than at the patrol's next floor turn. The wake names the
  item with `reason=recheck_due`. Every verdict replaces the field and `accept`
  clears it; it follows `wake_at`'s time rules and refusal codes, and on any other
  action or verdict it is refused `invalid_value`.
- `refused` — the evaluator will not answer the condition as written, and no
  amount of waiting changes that. A **draft** pull request whose checks have not
  finished lands here, because a draft is the author's own "not ready" and a
  readiness gate on the draft flag never resolves — so a `pr_checks` item is
  opened non-draft, or marked ready before the worker reports. A condition that
  names a command to run lands here too, and so does an `edition_check` whose
  check says a person must decide.
- `error` — a broken condition or environment, including a bar still set to `TBD`.

Only a `pass` lets an item close `accepted`. A `close` with `state: accepted` on
an item with no verdict, or whose latest verdict is anything else, is refused
(`invalid_value` on `state`) and the item stays open; close it `rejected` or
`abandoned` instead. A `human_approval` item gets its `pass` from your answer.

So the strongest true thing a worker can say is that it believes the bar is met.
The conductor's own read is also filtered: only items currently reporting `done`
are evaluated, because a world-state check can return a genuine `pass` on
unfinished work — a stub written before the real content, a pull request green
before the last commit.

A conductor stops patrolling only when every item is terminal (accepted,
rejected or abandoned) and nothing is queued (a queued item has no ledger row
yet), or when the user says stop, in words or through a round
or time budget they set. An item that fails acceptance three times is closed
`rejected` and the rest keep going. A decision that needs a person parks only
that item: the conductor asks about it and keeps patrolling the others. The
conductor and the team lead carry one rule in their own agent prompts: act on a
clear recommendation and report it; ask only for credentials or a permission,
spend, an irreversible step or deleting someone's work, a costly preference
they cannot infer, or a choice the person said they want to make.

Parallel work is bounded in code, not only in the prompt. Each goal may hold at
most `concurrency_cap` items open at once. `resource_status` decides the wave;
a bound the user set is `concurrency_cap`, written by a `goal` write (1 to
1,000,000). With none set it is 256, the store's own open bound, which refuses
first with `item_cap_exceeded`. Where that bound is lifted (the default on a
gateway whose chats share an engine), a goal whose cap is a shipped default (256,
or 32 from an earlier version) has no cap, and any other number holds, larger or
smaller. A `create` past a lower cap is refused
`goal_concurrency_cap_reached`, and the board writes nothing. That is not a
stop: the next item that lands frees a seat, and the conductor waits for it
(or merges two lines that stopped being two) rather than asking to raise the
cap; both refusals say so. Closed items never count toward it.

The total has no cap. The read returns the goal's item count, closed items and
every round's re-plans included, as `goal_items_used` on the `conductor` block,
compact reads included. Only a goal write with `new_goal=true` (a goal the user
replaced) starts a new count; rewording the goal, moving the round or changing
the cap keeps it. A board that never records a goal, such as a pipeline or
security conductor's queue, has no concurrency cap. After two rounds in a row with
nothing accepted the conductor tells the user and re-plans the failing items
once; a third stops new dispatches until the user answers.

## Not the same as the session ledger, or subagents

Two records carry the word, and a third mechanism gets reached for instead of
either. Confusing them is the common mistake:

| | Work ledger | [Session ledger](session-ledger.md) | [Subagents](subagents.md) |
|---|---|---|---|
| Holds | work items shared by two sessions | one session's own goal, phase, next step | a task plus a retained transcript/result, but no shared acceptance ledger |
| Who writes | a conductor and its workers, disjoint field sets | the session itself | n/a |
| Survives | compaction, restart, and the worker's own session ending | compaction and restart | the retained conversation/result for its bounded grace window |
| Unit | an item with an acceptance condition | a phase and a next step | a task string |
| Completion | settled by the acceptance evaluator | the session marks its ledger finished | the parent reads the result |
| Steerable | yes — each worker is its own session you can open | n/a | yes while running via `spawn_steer`; follow-ups use `spawn_continue` while retained |

Reach for subagents for bounded background fan-out that needs no visible,
long-lived workstream or shared acceptance record. Reach for a conductor when
each piece needs its own long-lived session, its own acceptance bar, and a
record that outlives any one transcript.

A conductor keeps both ledgers: the work ledger for the items, and its own
session ledger for its goal, its current round, and the approaches it already
rejected. Items never go in the session ledger — two records that can disagree
is the failure that avoids.

## The `kirocrew-worker` agent

A conductor names `kirocrew-worker` for a leaf item. That spec is a **superset**
of your default agent, not a narrowed one: everything your default agent grants,
plus the two reporting tools. A worker writes files, runs builds and drives git,
so anything a narrowed spec withheld would be something some item needs.

Two things are subtracted. Cron **scheduling** grants, because a recurring job
would outlive the item, the session and the dispatch — the tools stay mounted,
they just no longer run unattended. And opt-in tool sets nobody assigned to the
worker itself, so a server you mounted on your own agent is not thereby handed
to every worker you dispatch.

Because the spec is derived from the default agent on disk, a server you mount,
a grant you add and the model you pick reach the worker at its next refresh. It
is re-derived every gateway start and re-checked before every worker session.
An explicit model pick on the worker file is the one thing carried across.

`work_brief` and `work_report` are auto-approved: a worker that must ask
permission to say it is blocked will not say it, and an unattended dispatch is
exactly the case the ledger exists for.

**With the Runtime Fabric feature preview on, its MCP servers are named per item.** The spec on disk keeps every server, but
a worker a conductor dispatches on claude, codex, KAS or pi starts with only
`kirocrew-core` and `kirocrew-work`, plus the servers the conductor names in
`mcp_servers` when it dispatches (elsewhere it starts with every server, and the
reply says so). A worker that finds one missing reports `question` with
`artifacts` `mcp_request`; its conductor grants the server to the same session at
its next turn boundary ([session-control](session-control.md)), and closing the
item (or binding a new one) takes it back. This saves memory and start time; it is not
a permission fence, and every call still meets the permission gate.

## Crew board

The work ledger is storage the agents read and write, and the dashboard shows it
read-only. A session that owns a work ledger has **Crew board** in its session
actions menu; other sessions do not show the entry. It opens
`/crew-board?conductor=<session key>`, which lists the goal, the round and the
items: those needing your decision first, then open work, then finished items.
Each row shows what the worker reported and how the conductor ruled.

An item whose conductor session is gone is marked orphaned, because nothing reads
its reports any more. For such an item the board offers **Stop current turn**,
which cancels the worker's running turn and keeps its session, branch and
reports. There is no take-over. To ask where a goal stands, you can still ask the
conductor session — it answers from the record.

### When a run is done

A conductor ends its run by sending you one final report in the turn that
closes its last item. Once that turn is over and no item is open, the gateway
stops the conductor's patrol loop itself. The board reads that: once it has items and no loop is active on the
conductor's session, the run is **done** when every item is closed and **stopped**
when some are still open. A rejected or abandoned item counts as closed but not
done. Nothing is stored for this, so a new goal, a re-armed patrol or a new item
puts the run back to working on the next read; the board read also waits for a
new goal's first item before it calls anything settled. The board read
(`GET /api/crew-board`) and the conductor mode chat's Sessions row both carry this
as `run` (`settled`, `open`, `accepted`, `not_done`, `at_limit`, `patrol_on`; the row only once
the board has an item); the code is `dashboard/conductor_mode_run.py`. A stop the
conductor made and one you made look the same to the board, so it never says who
stopped the run. `at_limit` marks a patrol that ended at its time or budget bound,
and `patrol_on` whether the loop is on: a new goal that waits on its first item with
no loop on is not shown as working.

## Cleaning up finished ledgers

Nothing reclaims the ledger store automatically — not on tab close, not at
gateway start, and no agent-reachable tool can delete it. Cleanup is one
operator command:

```bash
kirocrew ledger-sweep
```

That is a **dry run**: it lists the session and conductor-work ledgers that look
finished, with each one's kind, store directory, age, and why it qualified, and
deletes nothing. It prints the purge spelling for the window the report was
built with; running it is a second, explicit invocation.

Flags: `--purge` (irreversible), `--older-than-days N` (default 30) and
`--purge-unreadable`, which also removes records the sweep could not parse —
they are listed but kept without it. `--purge-unreadable` only works with
`--purge`; alone it is refused. A purge exits 1 when any delete failed, after
finishing the rest and naming each store it could not delete.

The sweep is conservative by design. A conductor holding an open item is never a
candidate at any age, neither is one with no items at all, and each delete is
re-decided under the store's own lock, so a ledger that came back to life
between the report and the purge is refused rather than erased.

## Related docs

- [Agents](agents.md): the conductor and worker specs, and how to switch agents per session
- [Session ledger](session-ledger.md): one session's own durable record — a different ledger
- [Subagents](subagents.md): in-turn fan-out, for work that needs no supervision
- [Monitor loops](monitor-loops.md): the repeated-wake mechanism a conductor patrols with
- [Agent questions](agent-questions.md): how a conductor puts a decision that is not its own to you
