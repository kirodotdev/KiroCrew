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
3. **Long-running** — judged for each line: long enough that a worker of
   its own pays off.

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
| `status` | worker | `progress` / `done` / `blocked` / `question`, and `reply` while `work_ledger.remote_dispatch` is on. Binding the item to a new worker clears it and `reason`, so once the item has a new worker `accept_eval` does not judge an earlier worker's `done` |
| `reason` | worker | on `blocked` / `question`, when only a person can move it: `approval` / `needs_human`. A bind to a new worker clears it with `status` |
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
person's welcome shows that record, and `decide` or `close` clears it. With
Smart notification on, the bell lists it too, for a conductor and for a Bot, and
an answer given there is sent to that chat. A
person's hold ("wait for my next instruction") is not an answer: the conductor
leaves the ask standing and the item open, records no `decide` and sends the
worker nothing until the person gives that instruction. A patrol
cycle reads it with `compact=true`
(status columns and derived flags only). Among the flags, `awaits_person` is the
Board's own "needs you" test: the conductor's `ask` still stands (no report and
no person's `steer` after it) and the worker's turn is not running, so a patrol
tells an ask it passed to a person from a report nobody answered; `item_id`, `state`, `since` and
`events` narrow a full read. A compact or `item_id` read carries only the goal's
first line, at most 200 characters and ending in `…` when cut; a read without
either carries the whole goal, and `goal_id` / `goal_version` say whether it
changed. A reply over the tool-result limit comes back as
valid JSON marked `truncated`: event tails go first, then oversized acceptances
are elided, then rows are dropped (closed first, then open oldest-created), and
the newest open item is always kept. A worker writes its half with
`work_report` and reads its own item with `work_brief`. A conductor whose ledger
files read as damaged or missing rewrites them from the crew log with
`work_ledger_rebuild`: every accepted write was recorded there, so the files are a
cache of that record. It takes no arguments, acts only on the caller's own ledger,
and is refused when the crew log is off.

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

Limits: 32 open items per conductor (an item in a terminal state -- accepted,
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
65 seconds, so the call ends well inside the harness's 120-second limit.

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

A binding alone does not make a session an item's worker: the item must name
that session back. A bind that is cut off between its two writes can leave a
binding to an item that later names another worker, a peer crew's session or
nobody. Such a session gets `not_bound` from `work_brief` and `work_report`,
as a session with no binding does, and nothing is written. A board whose cache
is flagged dirty still answers `cache_dirty`.

The seed is the worker's whole contract. A worker session inherits no context
from the conductor beyond it.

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

**`deliverables` hands a file over the moment it exists.** It is a list of up
to 10 absolute paths or http(s) URLs (each up to 1024 chars) of files the person
asked for: a screenshot, a video, a report. A report that names any wakes the
conductor whatever its status, `progress` included, and the worker keeps
working. Such a push always waits the 10-second batch window, so files saved back
to back cost one wake. The wake names counts and numbers, never the paths:
`[work-ledger wake] item=it_1a2b3c4d deliverable new=2 seq=4-5 status=progress`.
The rows are on the item as `deliverables` (`{seq, ref, at}`, newest first, at most
10) in `work_ledger_read` with `item_id=<id>` (not in `compact`); a row whose `seq`
is in the wake's range is new, and a lower one was named by an earlier wake. A
`not_held=<n>` on the line counts new numbers missing from the item's rows: a path
reported again under a newer `seq`, or rows past the 10-row cap. A
report adds rows and never clears them; a path reported again moves to the front
under a new `seq`. More than 10 entries, an empty one, or one that is neither an
absolute path nor a URL is refused whole (`field_too_long` or `invalid_value`),
with `field` naming it. With `work_ledger.remote_dispatch` on, the hub's item takes
a peer worker's new rows on the pull that files its report, numbered on from the
rows the item already holds, and they wake the hub's conductor the same way. A new
row is one numbered above the rows the hub already took from that worker, so a path
a later filed report names again is a new row even at the same stamp (a report
with the stamp, status and summary of the one filed shares its event id, so a row
that is all it adds waits for the next report that files). A row the hub
takes from a remote worker names that worker's crew (`worker_instance_id`). A path
reported again replaces a row only when the same crew saved it, so a local report
never replaces a remote worker's row. The list is sized
as a local report is, with every field a local worker cannot shorten (its session
key, the round, `pr`, `wake_at`, the stamps and the event text) at its widest, so a
later local report with a short summary and nothing else new can carry it. Past one
crew-log line the oldest rows fall off, as they do past the 10-row cap; when not
even the newest row fits, the report is filed without its new rows and the hub
logs a warning.

**A report is the only thing that wakes a conductor.** `blocked`, `question`
and `done` (and `reply`, while `work_ledger.remote_dispatch` is on) pull its
`work-ledger` loop forward to within seconds, and so does any report with
`deliverables`. A plain `progress`
does not, which is what makes a pause cheap: a worker that stops to wait reports
`progress` and its conductor spends no turn hearing it. A worker turn that ends
having reported nothing wakes nobody, and neither does a worker's session
closing. What covers a worker that crashed or went silent is the item's own
`stale` and `orphaned` flags, which the patrol reads, and a `reason=stall`
wake, about 15 minutes after the worker went quiet; those also cover a worker whose process died with its session still open.
A person's Stop or close and a worker that never started are the exceptions, below.
A wake names only the item it is about, so the conductor reads its whole open
board in every turn it gets, and acts on each stale row and each report it has
not answered in that turn.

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

**A worker that you stop or close is told at once.** When a person presses Stop on
a worker, or closes it, the item reads `stale` without the wait and the conductor's
watch is pulled forward with
`[work-ledger wake] item=it_1a2b3c4d reason=stall last_status=(none yet) worker=idle stopped_by=person (ask that person before you send this work again)`,
or `worker=closed closed_by=person` after a close. The conductor asks you first, because
the same work done twice can push, send or pay twice. This lasts until the worker's
next turn, and `work_ledger_read` shows it as `ended_by_person` (`stopped` or `closed`).
A stop or close by an agent or an app does not do this, and after a gateway
restart the item waits the usual time again.

**A worker that never started is told at once.** When a worker's turn ends in an
error before its prompt reached the agent (its agent file could not be read, its
session could not start), the worker can report nothing. The gateway records it
beside the item, the item reads `stale` without the wait, and the conductor's watch
is pulled forward with
`[work-ledger wake] item=it_1a2b3c4d reason=stall last_status=(none yet) worker=not_started`.
The error itself is in the worker's chat. Each failed start wakes the conductor once,
and the worker's next `work_brief` or `work_report` clears the record.

**What still waits on the conductor comes back every turn.** Each report and
each stall wakes the conductor once, so a conductor busy with other work when
one landed hears of the item again while it waits. Every patrol turn on a dashboard thread, and
every heartbeat of a Bot with a work ledger, carries a `[needs you]` list:
each open item that is `stale` or has a `blocked`, `question` or `done` report
the conductor has not answered (no `decide` or person's steer after it, as on
the Board; no verdict on a `done`;
no `ask` relayed to you since that report), oldest first, eight rows at most:
`- it_1a2b3c4d stale 3h status=progress worker=idle pr=#123`, with `stopped_by=person` or
`closed_by=person` after the worker's state when you ended its work. The patrol's
rows carry no titles; the heartbeat's do. A `done` whose worker still watches
its pull request is the ordinary wait for the merge and is not listed; one whose
worker's loop only holds for a person is listed. A thread whose loop skips its
heartbeat gets the list on that loop's turns.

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
A `done` from a session whose KAS background job still runs is refused
`background_jobs_running` (409): the job is live work, and closing the item would
close the session and stop it. Report `progress` instead; the turn the job's end
starts sends the next report. A report from such a turn on an item already
accepted or closed is dropped and logged (`dropped: true`), not refused.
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
copies no document; an item that is not `done` is never evaluated, nor is one whose
`done` the conductor ruled `fail` until its worker's next `done`. An item bound
to a crew, or unbound with a last report a crew filed (`received_at`) and a crew
as its newest retired binding, whose bar is `file` or `git_commit`, is listed
under `skipped`, with a reason naming that crew, instead of judged: its path may
be on the crew's machine, not this one. Each answer
carries what the worker reported (`reported`: its summary and claimed `pr`), the
`fails` so far and the worker's session key; an item that has read `pending` past
its budget also carries `pending_overdue`, the conductor's last `decision` and its
stored `acceptance`, and a bar that is not concrete yet comes back with its stored
`acceptance` too. A reply too large for the tool-result limit leaves those fields
out, stored bars first, and says so (`truncated`); if it is still too large it
names the last items under `omitted` for a call of their own. A `pass` is
then recorded and closed by one write, a `close` that carries the `verdict`.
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
a bound the user set is `concurrency_cap`, written by a `goal` write (1 to 32).
With none set it is 32, the store's own open bound, which refuses first with
`item_cap_exceeded`. A `create` past a lower cap is refused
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

A conductor names `kirocrew-worker` for a leaf item, and for a line whose
independent parts all land in one pull request (the worker runs those parts
on sub-agents side by side). Independent read-only parts are lines of their
own, one worker each. That spec is a **superset**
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

## Worker tools for a dispatched agent

A conductor can dispatch any agent, but only an
agent whose own spec mounts `kirocrew-work` can call `work_brief` and
`work_report`. With `work_ledger.mount_worker_tools` on (default `false`), Kiro
Crew mounts that server for one session, without editing the agent file, when
the session is bound to a work item or was created by a session that held a
work ledger:

- Only `work_brief` and `work_report` are listed and run there, on every
  harness. Every conductor route (`work_ledger_record`, `work_ledger_read`,
  `work_ledger_rebuild`, `work_ask_record`, `accept_eval`) answers
  `worker_tools_only`.
- A spec that declares `kirocrew-work` in any shape keeps its own entry and
  grants; a spec that withholds it whole, a `disabled` server or a
  `disabledTools` entry on it gets no mount.
- A Bot's thread and a channel session never get it.
- While the session is bound, its session-start context carries a `[WORK ITEM]`
  note: call `work_brief` first, report at milestones and before stopping.
- On KAS the two tools are granted under the governance ceiling: an authored
  `allowedTools` list is widened, and a spec without one gets an `allow` rule
  in its `permissions` block. Where that block cannot carry the rule (beside a
  `policies` bundle, or a block KAS refuses whole), the spec gets an
  `allowedTools` list of the two refs instead. When that list would drop grants
  the spec already holds (its `toolsSettings`, or allows its block relays), no
  grant is added: the tools are mounted and ask on each call. On the other hosts that take the mount (Claude Code, Codex,
  OpenCode, MiMo Code, Goose, DeepSeek, Pi) a call is asked as any mounted tool
  is, under the session's approval mode.
- strands, Copilot and Antigravity take no session-level mount; a worker there
  keeps the transcript fallback.

The design and its decisions are in
[rfc-dispatched-agent-worker-tools](../../../docs/request-for-change/rfc-dispatched-agent-worker-tools.md).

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
