# Crew Log Projections

<!-- docs-lint: defines prHolders -->

## 1. Purpose

A session's crew log is an append-only file (`crew-log-core.md`). Every view of it
is a FOLD: `status`, `usage`, `timeline`, `tools`, `approvals`, `subagents` and
`class` -- the session side panel of the RFC's section 5 table, plus the one fold a
READER of another unit's log consults rather than a panel. This module is those six
advertised folds, the internal session folds `class`, `outline`, `otel_usage` and
`otel_session_tree`, the slot-keyed `ledger`,
`work`, `panel`, `agentic`, `mistakes`, `workstreams`, `goal`, `waiting`, `custom`, `objects` and `workers` folds (with `worker`, the internal part `workers` merges), the tree-keyed `worktree` fold, the two read routes that serve them, and the frame that pushes a fold
when the file grows.

The split it implements is RFC NFR-2: the backend folds and cuts pages, the
frontend renders and pages and never folds. A client that folded the log would
need the whole file to show one number.

The six panel folds each read ONE session unit and are the set the growth push
sends, so `PROJECTION_NAMES` holds those six. A fold in `SLOT_PROJECTION_NAMES` is
keyed by a SLOT rather than by one unit: a slot owns one ACP session id at a time,
so the state it accrues over its life is spread across a unit per id it ran under,
and answering for it means joining them. `SLOT_PROJECTION_NAMES` holds `ledger`,
`work`, `panel`, `agentic`, `mistakes`, `workstreams`, `goal`, `waiting`, `custom`, `objects` and `workers`, and those names are kept OUT of
`PROJECTION_NAMES` for that reason -- the growth push and the side panel address a
session, and pushing a slot-wide value under one session's id would report a partial
answer as the whole one. `FOLD_NAMES` is the union of those two with
`INTERNAL_PROJECTION_NAMES`, `INTERNAL_SLOT_PROJECTION_NAMES` and
`TREE_PROJECTION_NAMES`, in registry order; an import-time check refuses a registry
(`_FOLDS`) that disagrees with it, and `require_name` refuses a requested name outside it.

Scope: the SESSION kind. The crew-kind projections (`roster`, `activity`,
`board`, `budget`, ...) are out of scope here because no crew-kind fold exists yet;
the crew kind does have writers (`on_crew_dispatch`, `on_crew_report`).

### 1.1 Where the code lives

`crew_log/projection.py` is the module every caller imports, and every name it bound
before its owners moved out is still reached there. It is a mirror facade
(`kiro_crew._facade_mirror`): a read of a moved name is served by the owner that binds
it, and a patch through the facade reaches every owner holding the name, so the moved
code reads its names as plain module globals. Owners never import the facade, and new
work goes to the owner of its responsibility rather than back into the facade.
A new fold goes in its own `projection_<fold>.py`, or in its family's owner, and adds
only its registry entry (`_FOLDS`, in `crew_log/projection_registry.py`) beside the others.

| Owner | Holds |
|---|---|
| `crew_log/projection_catalogue.py` | every registered fold name by key kind, the `_Fold` record, `Projection`, and the folds' one logger |
| `crew_log/projection_session_log.py` | `open_session_log`, and the identity a fold reads a log under (`log_origin`) |
| `crew_log/projection_values.py` | the bounded coercions every fold applies to entry data (`_as_str`, `_as_id`, `_keyable`, `TEXT_LIMIT`, `ID_LIMIT`) and `_rows_in` |
| `crew_log/projection_side_panel.py` | the `status`, `timeline`, `tools` and `approvals` folds and their caps |
| `crew_log/projection_usage.py` | the `usage` fold, its caps, and the credit table (`CREDIT_SOURCES`) every billing fold charges by |
| `crew_log/projection_usage_measured.py` | the context part of the `usage` fold: one fixed-size state and its `context_render` |
| `crew_log/projection_subagents.py` | the `subagents` fold |
| `crew_log/projection_ledger.py` | the `ledger` slot fold |
| `crew_log/projection_internal.py` | the internal `class` and `outline` folds |
| `crew_log/projection_otel_usage.py` | the internal `otel_usage` fold the OTel export reads |
| `crew_log/projection_otel_session_tree.py` | the internal `otel_session_tree` fold the OTel export reads |
| `crew_log/projection_objects.py` | the `objects` slot fold: the newest `object/observed` record per subject and producer |
| `crew_log/projection_dashboard.py` | the `panel`, `agentic`, `mistakes` and `custom` slot folds |
| `crew_log/projection_crewmate.py` | the `goal` and `waiting` slot folds, a Bot's own record |
| `crew_log/projection_workers.py` | the `workers` slot fold (the worker sessions a Bot created) and its internal per-worker part `worker` (what one worker is doing), merged at read |
| `crew_log/projection_work.py` | the `work` slot fold and the rebuild's `work_slots_naming_board` |
| `crew_log/work_relay.py` | copies a bound worker's charges, and a sub-board's records, into the parent board's own log |
| `crew_log/work_relay_feed.py` | the relay's consumer thread: decides each copy off the writer, on the board fixed when the entry committed |
| `crew_log/projection_workstreams.py` | the `workstreams` slot fold and the own-units selection both board folds read (`_own_board_units`) |
| `crew_log/projection_worktree.py` | the `worktree` tree fold |
| `crew_log/projection_registry.py` | `_FOLDS`: what each fold touches, copies and retains, its eager or lazy posture, and the import-time checks over the registry |
| `crew_log/projection_kernel.py` | `Checkpoint` and the pure fold API (`require_name`, `fold_state_version`, `initial`, `advance`, `projection_of`, `fold`) |
| `crew_log/projection_budget.py` | the warm memo's byte budget: each fold's measured row cost and the operator ceiling |
| `crew_log/projection_session.py` | folding one session's log on the projection kernel (`SessionProjections`, `fold_session`) and its savepoint |
| `crew_log/projection_unit_mark_cache.py` | a quiet unit's `_UnitMark`, the newest included, reused while one `lstat` of its directory and of each segment still match |
| `crew_log/projection_slot_memo.py` | a slot's folds kept warm: the memo, its locks, the revision counter, resume and persist |
| `crew_log/projection_slot_share.py` | one walk of a slot's units for every cold or stale cell the prime has queued for that slot (`prime_slot_projections`) |
| `crew_log/projection_readers.py` | reading a slot's and a tree's folds (`fold_slot_checkpoint`, `read_slot_projection`, `units_in_succession`, `read_tree_projection`) |
| `crew_log/projection_session_memo.py` | a session's folds kept warm, and `read_projection` |

## 2. The fold contract

A projection is a value plus the `seq` it was folded through (FR-5). Two
projections of one unit are therefore comparable, and a client reconnecting
truncates against that number rather than guessing.

A fold is three pure pieces:

| piece | what it is |
|---|---|
| start | the state before any entry |
| step | one entry applied to the state, in place |
| render | the state as the value a reader is served |

and two declarations about itself:

| declaration | what it decides |
|---|---|
| `state_version` | the version of what THIS fold stores, and what its savepoint files carry (section 7) |
| `mode` | `eager` (the DEFAULT) -- folded when the entry lands; `lazy` -- folded when a reader asks (section 5.1) |
| `lazy_reason` | the one line a lazy fold owes, refused on an eager one |

**Eager is the default, and lazy is the exception a fold has to justify.** `mode`
defaults to `"eager"`, and `_Fold.__post_init__` refuses a lazy fold that declares no
`lazy_reason` -- so a fold added without anyone deciding its posture is eager, and one
that stays lazy has said why in its own declaration, so an omission is never read as a
decision. `__post_init__` also refuses a `lazy_reason` on an eager fold.

`mode = "eager"` requires `affects`, and `_Fold.__post_init__` refuses that pair at
import too, spelled out even when it is every type: the kernel skips the copy and the
step for an entry a fold does not name, and `None` would leave a reader unable to tell
"all of them" from "not decided".

**Every fold but two is eager, and `LAZY_FOLD_REASONS` names those two.** The two families each
have their own warm path (section 5.1): the eleven SLOT folds -- `ledger`, `work`,
`panel`, `agentic`, `mistakes`, `workstreams`, `goal`, `waiting`, `custom`, `objects` and `workers` -- are continued in the slot memo, and the ten SESSION folds -- the six the
crew-log panel draws plus the internal `class`, `outline`, `otel_usage` and `otel_session_tree` -- in the session memo. The tree-keyed `worktree` fold is LAZY (a tree's value goes stale when any member's log grows, and no publisher raises that), and the internal slot
fold `worker` is LAZY with its reason: it is a part of `workers`, folded
only when `workers` is read, in a slot-memo cell of its own per worker.
`EAGER_SLOT_FOLD_NAMES` and `EAGER_SESSION_FOLD_NAMES` name the two halves, and an eager
fold in neither is refused at import, because it would be woken for and then have
nothing to continue. `timeline` is eager like the rest: the panel's feed section reads
it, and its value is bounded by `TIMELINE_LIMIT` whatever the session's length.

`status` and `class` declare `affects = KNOWN_TYPES` rather than `None`, because both
are moved by every entry. That is also why EVERY committed entry wakes the eager worker
(section 5.1).

`KNOWN_TYPES` is the declared session vocabulary, the retired types
(`entry_types.RETIRED_SESSION_ENTRY_TYPES`: types no writer appends any more and logs an
earlier build wrote still hold, today `radar/recorded`, which the deleted Issue Radar copy
appended; an unknown one would stop every later fold of such a log), plus every well-formed
app guest type, `app:<name>/<action>` (`schema.GuestAwareTypes`, whose membership test
answers all three while its members, its length and its set algebra stay the declared and
retired types). A guest's entry
lands in a session log only through the chat-slot crew-log seam (app-kit-platform.md
§41, "Crew log"), is a fact of the app that wrote it, and is never one a fold here
interprets, so nothing after it depends on it being read. Known, it reaches every fold
whose `affects` is the whole vocabulary: `status` counts it and `class` sees its seq.
Unknown, it would be skipped as ignorable, and the skip is a seq gap the `class` fold
reads as damage, so `recorded_class` would refuse a session an app wrote into. The
seam still writes it `ignorable`, for an older build whose vocabulary has no guests.

`fold(name, entries)` is those pieces run over every entry. The INCREMENTAL form
is the primitive and the whole-file form is one line on top of it, so a resumed
answer and a from-scratch answer come out of one implementation. Two
implementations would be free to disagree about the same bytes, with nothing in
the file to say which is right.

`Checkpoint` is `(name, last_seq, state)` and is JSON-serializable, so a caller
may store it and continue later. The state is deliberately NOT the rendered
value: a fold keeps bookkeeping a reader has no use for -- the open tool calls it
is matching by `call_id`, the attempt an open turn is on -- and keeping the two
apart is what lets the value stay the surface the dashboard reads. Writing that
state to disk is section 7.

`advance(checkpoint, entries)` does not touch its input. It copies the state
first, because these are frozen records and a returned one sharing a mutable dict
with its input would leave that input claiming a seq its state has moved past.

**A replayed entry is refused, not skipped.** Every entry must have a seq
strictly above the last one consumed. The two plausible causes want opposite
handling and `advance` cannot tell them apart: a caller re-reading a page it
already folded would have its totals counted twice, and a caller holding a
checkpoint for a unit that was removed and recreated would have the whole new log
swallowed as already-folded. So it refuses with `bad_data` and naming the
collision, and `fold_session` handles the recreated-unit case itself by
discarding a bundle whose seq is ahead of the file. It also carries the log
file's creation identity (`SessionProjections.origin`, the header's `createdAt`)
and reuses a bundle only when that identity still matches: a log removed and
recreated that has already grown PAST the cached seq passes the seq guard, so
without the identity check its stale state would be folded onto a different
file's bytes. An unknown identity never matches, so an older bundle without the
field falls back to a full rebuild.

**Absent is never read as zero.** `turn/completed` carries `credits` and `tokens`
only when the provider reported them, so a synthesized closer omits both and a
measured one omits whichever the provider did not report. A total that counted
those turns as costing nothing would state a measurement nobody made, so every total
in `usage` rides beside the count of turns that contributed to it
(`turns.credits_reported`, `turns.tokens_reported`), and a caller comparing the two
learns what the total covers. `tokens_reported` counts a block only when some
dimension is above zero: logs on disk carry four zeros on closers whose provider
sent no counts, and a completed turn cannot have cost zero tokens, so an all-zero
block is read as the absence it is. `credits_reported` does not get the same rule --
a recorded `0.0` cannot be told from a turn genuinely billed at nothing, and the
writer omits an unbilled charge instead.

**A session's bill is not only its turns.** Three entry types carry a `credits`
charge -- `turn/completed`, the two subagent closers, and `background/completed` --
and `usage.credits` is the sum of all three. Billing turns alone would make a session
that spent most of its budget on a wave of children read as cheap, and would leave the
credits `background/completed` carries unfolded. The split beside the total,
`credits_by_source`, keeps it readable: buckets `turn`, `subagent` and `background`,
each with its own `credits` and the `reported` count of charges it covers. The set
of buckets is CLOSED and every bucket is present from the start, so a source that
spent nothing reads as zero-with-nothing-reported rather than leaving the reader to
guess whether the split is partial. One function bills the total and the bucket
together, so the two cannot drift apart. `turns.credits_reported` stays
turn-scoped: it answers how many of the session's TURNS reported a cost, which a
whole-session count could not. `by_model` stays turn-scoped for the same reason --
a child's closer names no model, so charging the parent turn's model for it would
attribute one model's spend to another.

**Nothing is synthesized.** An interrupted turn and an unmatched tool call are
reported OPEN. Closing them is `CrewLog.open(repair=True)`, which appends real
deterministic closers under write ownership; a reader inventing the same fact in
memory would make two readers of one file disagree about one turn.

**An unpairable id is counted, never paired.** `tool/*.call_id` and
`approval/*.approval_id` may be empty, and an empty id identifies nothing --
keying a map by it would make every such call the same call, so one completion
would close a different call's frame. An id longer than `ID_LIMIT` takes the same
path for the same reason: it is retained, so its size is part of the bound, and it
cannot be shortened to fit because two distinct ids sharing a head would collapse
into one identity. Both sides of a pair coerce the id identically, so the call and
its completion always agree on what an identity is. Those are counted
(`tools.unidentified_calls`, `approvals.unidentified_requests`) and left unpaired.

**Every value is bounded, in count and in size.** A projection is pushed over a
socket on each growth, so its size cannot depend on how long the session ran:
`timeline` keeps the newest `TIMELINE_LIMIT` moments and reports how many it
dropped, `tools` details `TOOL_NAME_LIMIT` names while keeping the totals exact
and counting the rest in `names_omitted`, and the open-call and pending-approval
lists are capped with their own omitted counts. The bound is on the RETAINED
checkpoint state, not only the rendered value: a session that leaks never-matched
`call_id`s or `approval_id`s stops retaining them past `OPEN_RETAIN_LIMIT`
(counted in `open_dropped`/`pending_dropped`), a single tool called through many
servers caps its retained server names at `SERVERS_PER_TOOL_LIMIT` and counts the
DISTINCT omitted ones in `servers_omitted`, and `usage` details at most
`MODEL_LIMIT` models while keeping the whole-session totals exact and counting
the rest in `models_omitted` -- so the deep-copied, cached checkpoint cannot
grow without bound over a long-lived session.

A cap on HOW MANY values are retained bounds nothing on its own, because every
one of those values is a string off the wire. Every retained string is cut to
`TEXT_LIMIT` at the point the fold coerces it -- an approval's tool and reason, a
decision, a server, a tool or model name, and the `status` echoes of agent, owner,
slot, cwd, model, provider, stop reason and error -- so a handful of near-64-KiB
strings cannot outweigh the entry budget they are counted against. A field whose
ABSENCE is meaningful keeps it: a close reason, a stop reason and an error read as
`null` when unset rather than as a reason of no characters.

Cutting is safe only for a label that never distinguishes one thing from another.
A string used as a KEY is refused instead of cut: a label sitting exactly at
`TEXT_LIMIT` cannot be told apart from one that was cut, so keying on it would put
two unrelated tools (or models) in one row reporting each other's totals, which is
a wrong answer rather than a big value. `tools.by_name` and `usage.by_model`
therefore give no detail row to a label at that length, and it goes where a label
past the COUNT budget goes: the whole-session totals stay exact, and the label is
reported as omitted detail. An IDENTITY is refused for the same reason at
`ID_LIMIT`, and both sides of a pair coerce it identically so a call and its
completion never disagree about what an identity is.

A count of omitted detail is a count of THINGS, not of the events that mentioned
them: a tool name reaches that path from its call and again from its completion,
and a model reaches it once per turn it ran. Both counts are therefore
deduplicated against a list, that list is itself capped like everything else
retained here, and with the cap reached a label cannot be recognised as one
already counted. `names_omitted`, `models_omitted` and each tool row's
`servers_omitted` stop at the budget rather than climbing past the number of
labels that exist, and `names_omitted_saturated`, `models_omitted_saturated` and
`servers_omitted_saturated` say the figure has become a floor rather than a total.

**A cold fold holds one entry, not the file.** A cold fold is the ordinary first
read for any session -- with no reusable bundle the range starts at seq 1 -- so what
that pass holds is what bounds the read. The projection kernel takes the tail as a
STREAM and folds each entry through every registered fold as it arrives, so one pass
over the file serves all of them and nothing is materialized. Folding the entries one
at a time is the same value as folding the span whole, because each fold drops an
entry at or below its own watermark inside the kernel's fold step -- which is what
lets one pass serve folds sitting at different seqs.

## 3. The projections

### The panel folds, and `class` beside them

Each reads ONE session unit, and these SIX are what the growth push sends. ``class``
is registered alongside them but is not advertised and is not pushed: no panel draws it
and its one caller asks the registry for it by name.

| projection | what it answers |
|---|---|
| `status` | Is this session open, and what is it doing: lifecycle, the open turn and its attempt, agent/owner/slot/cwd, current model and provider, turns completed and refused, the last stop reason, dropped writes. |
| `usage` | What it spent: credits from all three spenders, split by which spent what in `credits_by_source`; the four token dimensions, per model; the context bill summed from `context/composed` (`context.tokens`, `chars`, `blocks`, `estimated_turns`), plus the context part, one fixed-size state that does not grow with the session (`projection_usage_measured`): Crew's five running sums since the engine's context last restarted (a new unit or an engine compaction restarts them, and a `compaction/applied` keeps only what was composed after the newest turn closed with an occupancy reading), the newest `context/measured` breakdown and time to first output (last-wins; a `compaction/applied` withdraws the breakdown of the turn closed before it), the newest occupancy reading from `turn/completed` (reset by a new unit; a `compaction/applied` replaces it with its `pct_after` of the same window, or with unknown when the reading had no window), a 30-row trend ring whose rows each hold one turn whole (its ordinal, its Kiro Crew blocks by name up to 64, its own engine measurement and occupancy reading), the newest session-start row kept apart, and the newest 200 dated occupancy readings plus the configured window, for the fullest-turn peak the context trace reports. It renders slim, so a push stays a few KB: `context.latest` (the newest turn whole), `trend` (each row its ordinal, five sums, `loop` and its own reading `used` only), `start` (the same plus `figure`), `earlier` (the turns before the ring, exact), `turns` (the turn counter) and `chars_per_token`; a kept row's whole turn is read from the state on demand (`context_turn`, `GET /api/telemetry/context-trace?turn=`); the turn number the composer stamped behind an ordinal, for the newest unit only, is `context_turn_number`, read by `GET /api/telemetry/prompt-as-sent`; compaction count and the context they freed; step count and time. The context-trace routes also read it per SLOT (`read_slot_state(slot, "usage")` in `dashboard/handlers/usage_context.py`), with the slot's units ordered by `previous` succession (`units_in_succession`) rather than by `createdAt`. |
| `timeline` | The newest turn, lifecycle and cost MOMENTS, oldest first. Message, step and tool entries are deliberately absent: they are the bulk of a log, the page route and `tools` already serve them, and including them would make the timeline a second copy of the file. |
| `tools` | Calls matched to completions by `call_id`: totals, per name, open calls, unmatched completions. An error is `status` in `refused`/`error`/`failed` OR `is_error` true -- two independent signals, and an absent `is_error` is not a claim that the call worked. |
| `approvals` | Requests matched to decisions by `approval_id`: pending, decided, the decision tally, the last decision. The native permission path writes both types (`on_approval_requested` / `on_approval_decided`, called from `dashboard/chat_turn/permission_prompt.py`), and so do a child's tool approvals and a spawn's admission approval, filed in the dispatching session's log (`subagent_manager/run.py`, `subagent_manager/admission/gate_reporting.py`, `subagent_manager/_component.py`); coordinator approvals and question cards are not recorded. |
| `subagents` | The children this session dispatched, matched to their closers by `agent_id`: per child its agent, model, the task it was asked to do, outcome, duration, credits and a failure reason; plus whole-session totals, how many are still running, and how many dispatches were not retained. See below for the rules a reader has to know. |
| `class` (INTERNAL -- not advertised, not pushed) | What KIND of session this log belongs to, over the log's WHOLE LIFE: the memory mode, the owning app, and whether the conversation was ever published to a channel. Each of those three is held at the most RESTRICTIVE value the log ever recorded, from the `class` object on the log's first `session/opened` plus every later `session/class` move, so a session published to a channel for one turn keeps reading as channel-published after the link is dropped -- that turn's content is still in this log. It also carries `workspace`, which folds differently because it is an IDENTITY rather than a restriction: there is no more-restrictive workspace to keep, so the FIRST one stated is held and a later different one sets `workspace_moved`, which is itself the restrictive fact -- a log whose content spans two workspaces is owned by neither. `recorded` says a class was stated at all and `complete` says the history has a beginning, and a reader deciding an authorization question refuses on either being false. The only fold whose consumer is a READER of another unit rather than a panel, which is why it is held restrictive rather than current: a fold that reported the present value would answer a question nobody asks of a log. |

#### `subagents` -- the two rules a reader has to know

The state holds `by_id` (one row per RETAINED child), `omitted`, and `totals`. `by_id` is
capped at `OPEN_RETAIN_LIMIT` rows, which is what keeps the savepoint bounded for a session
that dispatches without limit. The render sorts the rows by the seq their `subagent/spawned`
landed at, and adds `totals`, `running`, `running_exact`, `omitted` and `dismissed`.

It deliberately does NOT emit an id list of the children still open, nor the cap itself. A
surface listing the open children filters `by_id` for an absent `outcome` -- which is the
same filter the list was built from, so shipping both is one fact spelled twice, and the
copy that can go stale is the one nothing checks.

Two row fields exist for the surface that rebuilds a child's CARD out of this fold after
the dispatching process is gone, and neither is derivable from anything else in it.
`task` is what the child was asked to do, `""` when the dispatch recorded none -- which is
also how every log written before the field reads, so a surface draws no task line for it
rather than an empty one. `started_ms` is the `subagent/spawned` entry's own envelope
stamp, kept because a reader assembling ONE list out of several sessions' folds cannot
order it by `seq_spawned` (seqs are per log) and because an age window needs a row to be
dated. Neither is a second clock or a second record: the stamp is the log's own, and the
task text lives nowhere else.

A DISMISSED row is kept in the state and left out of the render. `subagent/dismissed` is
neither an opener nor a closer -- it is the user clearing a card -- but this fold is what
the panel draws, so it is the fold that has to stop offering the row; it is in `affects`
for that reason alone. The row has to stay in the state, because a dismissal is an act the
log does not un-record and a later closer still lands on it, and because the flag latches.
`totals` never moves for a dismissal: what the session dispatched and what it spent are
facts about the session, so a spend figure that fell when someone tidied the panel would be
wrong. That makes the render's identity `spawned == len(by_id) + omitted + dismissed`, and
`dismissed` is published for exactly that reason -- without it a reader checking the
two-term form sees it fail the moment anyone clears a card, with no way to tell a tidied
panel from arithmetic the fold got wrong. A dismissal naming no retained row -- the dispatch
was omitted past the cap, or its opener never reached the file -- moves nothing: that child is
not drawn either way, so there is nothing to stop drawing and no counter for it.

A row retains only what something reads: `seq_spawned` (the render orders by it),
`started_ms`, `agent`, `model`, `task`, `outcome`, `ms`, `credits`, `reason` and the latched
`dismissed` flag (state only). The child's inherited `scope`, the turn that asked and a steer
count are deliberately not retained -- nothing draws
any of them, and a field kept against a reader that does not exist is state this module pays
for on every copy and every savepoint write.

`subagent/steered` is declared in the session vocabulary and deliberately NOT read: a steer
is an event about a child rather than a state of one, so it is also left out of `affects`,
since a type the step ignores would cost a copy per entry for a value that never changes.

**`running_exact` says whether `running` is the answer or a floor under it.** It is a floor
exactly when both truncations are in play at once: a dispatch this fold omitted past the cap,
AND a closer that matched no row. Every unmatched closer is subtracted from the count, but the
fold cannot tell whether it closed one of the omitted dispatches or a child whose
`subagent/spawned` never reached the readable file -- and only the first of those should reduce
the count. So a session at 513 dispatches with one orphan closer reports 512 while 513 are in
flight, and the true value lies between `running` and `running + closed_unmatched`.

Rows are never evicted, so on a long session the still-open children ARE the omitted ones,
which is why this pairing is ordinary operation rather than a damaged log. A surface stating
the count says "at least" when the flag is false. Reporting a number that can be short by an
unknown amount as if it were exact is the same class of lie as drawing a truncated list as if
it were whole, which is the failure `omitted` exists to prevent.

**`running` has TWO floors, because neither alone is right.** The totals give
`spawned - closed`, which retention never touches, so it stays exact once the cap has dropped
a dispatch -- counting only the retained rows without a closer would report a session with
600 children in flight as 512 or fewer.

But that difference can fall BELOW what the fold can still point at. A closer whose
`subagent/spawned` never reached the readable file -- an append dropped once its attempt
budget was spent, or a damaged record `_iter_segments` skips -- bills into the closers having
never bumped `spawned`. With one other child still in flight the arithmetic answers 0 while a
retained row is drawn as running, and clamping at 0 hides that rather than fixing it. So the
count of retained rows with no closer is the other floor, and `running` is the larger of the
two. It never reads below what the rows themselves show, and in the retain-cap case the
omitted dispatch was counted in `spawned`, so the totals figure wins and stays exact.

**`totals.spawned` and `by_id` are allowed to disagree, and `omitted` reconciles them.**
`totals.spawned` counts every `subagent/spawned` entry in the log. `by_id` holds only what
was retained, and `omitted` counts every dispatch that got no row of its own: one past the
cap, one whose `agent_id` was empty or over `ID_LIMIT`, and one repeating an id a row already
has. So `spawned == len(by_id) + omitted` holds, and a reader is told by a non-zero `omitted`
that its rows are a window rather than the whole list. Reporting only the retained count would
silently shrink a long session's history to the cap and still look exact -- which is the
failure this split exists to prevent.

The cap REFUSES a new dispatch rather than evicting an old row, so past it the retained rows
are the EARLIEST dispatches and the omitted ones are the newest. That is why the still-open
children on a long session are the omitted ones, and why a surface saying which rows it has
must say the first ones, not the most recent. Evicting a closed row to admit a new dispatch
would keep the table nearer the children a reader can still act on; it is deliberately not
done here, because it changes what the stored state means.

**A closer with no row still bills into the totals.** `subagent/completed` and
`subagent/failed` move `totals.<outcome>` whether or not a row exists for their `agent_id`,
and `totals.closed_unmatched` counts the ones that found none.

**There is deliberately no cost or duration aggregate here.** `usage` already folds the
credits one from these same closers: `CREDIT_SOURCES` carries `subagent`, so
`credits_by_source.subagent` is `{credits, reported}` over exactly this population, and two
spellings of one number computed from one source are two things to keep in step. A summed
duration had no such owner, but it had no reader either, and the rule stated for a row holds
for the totals: a field kept against a reader that does not exist is state paid for on every
copy and every savepoint write. Both figures ride per child on the row that closed, which
answers the question a surface asks -- whose, not how much altogether. The cost of that is
narrow and real: for a child whose dispatch left no row, the outcome counters and
`closed_unmatched` record that it ran and how it ended, and how long it took is kept
nowhere. This is not a tolerance for damaged input: crash-repair closes a child
by matching `agent_id` across the WHOLE file, so a closer routinely names a dispatch
this fold omitted, and dropping it would under-report what the session actually ran and
spent. `closed_unmatched` is what stops the result reading as an arithmetic bug when the
totals exceed what the rows account for.

Two smaller rules follow the module's existing postures. A credit charge is `None` when
the closer reported none, never `0` -- absent is not a measurement of zero, and a row
drawing it has three states rather than two. `bool` is
excluded explicitly, since it is an `int` in Python, and so is an integer too large to be a
`float`, because Python's `int` has no magnitude limit while `float()` raises `OverflowError`
past about 1.8e308 -- a line carrying one stays on disk, so letting that raise through would
turn every later read of the session's fold into a crash. And `subagent/failed` carries an
OPEN outcome enum, so a value outside `completed`/`failed`/`stopped`/`unknown` is counted
under `unknown` while the row keeps the literal string, which loses nothing at the level
that can hold it.

The fold is EAGER and session-keyed, so it rides the session memo (section 5.1): the
panel's subagent section is current when its entry lands rather than when the tab is
reopened.

### The slot-keyed folds

| projection | what it answers |
|---|---|
| `ledger` | The session work ledger's state record: goal, phase, resumable next step, rejected approaches, artifact pointers, and a bounded event tail. It interprets only `ledger/recorded` and renders the ten fields every reader of that record expects (`session-work-ledger.md`). |
| `work` | The conductor work board: its header, items, bindings, worker reports and bounded per-item event tails. It interprets only `work/recorded`; entries naming another board are excluded. The header carries `last_entry_at`, the greatest accepted entry time in the current generation, which is where board age comes from; a checkpoint without it is discarded and cold-folded. |
| `panel` | The crew's published webview, folded from `panel/published` entries in the member's own DM session log. |
| `agentic` | The Bot's own dynamic-dashboard values, the latest per field, folded from `dashboard/agentic_value` entries in the member's own DM session log. It keeps up to `DASHBOARD_VALUE_LIMIT` fields, re-checks each value's declared type and byte size against the template manifest, and evicts the least recently written field past the cap. |
| `mistakes` | The Bot's mistake book: refused dashboard writes grouped by `(code, field)` from `dashboard/agentic_refused` entries, worst group first, carrying the correction a later accepted write recorded. A correction lands only on a group it answers: a page group (`MISTAKE_PAGE_CODES`) by any accepted write, a name group (`MISTAKE_NAME_CODES`) by a write to another field, a value group by a write to the same field. A new page refusal reopens its group. It keeps up to `MISTAKE_GROUP_LIMIT` groups. |
| `custom` | The latest record per type a script cron bound to the Bot, or an installed app holding the `/api/member-records/*` grant, appended through the record door (`dashboard/handlers/agent_panel_record.py` for the cron's `ctx.crew_log_append`, `agent_panel_record_app.py` for the app's `POST /api/member-records/{slug}`; both call `record_through_door`), from `dashboard/custom_value` entries: `latest` keyed by the record `type` the writer named (an app's is stored as `<app id with - as _>__<type>`, one bindable path segment that splits one way, so two apps never share a key and `__` is refused in every caller's type), each row `{data, at, seq, writer, member, crew_key}` where `data` is the writer's object (at most `CUSTOM_RECORD_BYTES` serialized, `CUSTOM_RECORD_DEPTH` deep) and `writer` (`cron:<job id>` or `app:<app id>`) and `member` are what the gateway stamped, never the body; `types_omitted` (types evicted past `CUSTOM_TYPE_LIMIT`, least recently written first) and `wrote` (accepted records over the slot's life). Every cap is re-applied on read, and a line naming no type or no writer is skipped, so a planted line is never keyed. Read over the slot's units in succession, like `agentic`, because the latest record per type is what it keeps. A row also carries `max_age_s` and `stale_after` (the entry's own `time` plus the writer's declared `max_age_s`, never a body-supplied time) when the writer declared one, and `failed_at` / `last_error` once a `dashboard/custom_failed` entry for the same writer folds after it; `failures` lists each writer's latest failed run (at most `CUSTOM_FAILURE_LIMIT`, evictions counted in `failures_omitted`), newest first, so a cron that never landed a record is still visible. Lives in `crew_log/projection_dashboard.py` beside `agentic`. |
| `goal` | A Bot's goal record, from the newest `dashboard/goal_recorded` snapshot: `goal` (the first goal's text), `goals`, `goals_total`, `goals_omitted`, `milestones` (each with its target and the reading the Bot last recorded, as text, and its time; whether a milestone is reached is the Bot's own word in that reading, never judged here), `milestones_total`, `milestones_omitted` and `changes`. It keeps up to `CREWMATE_ROW_LIMIT` rows per list and `CREWMATE_TEXT_LIMIT` characters per cell; every count covers the whole snapshot, and `*_omitted` says how many rows a list cut. |
| `objects` | The newest `object/observed` record per subject and producer, so the conductor Board draws a pull request's state with its read time and no network read: `latest` (`{target: {producer: {kind, facts, observed_at}}}`) and `omitted` (subjects evicted). It keeps up to `OBJECTS_TARGET_LIMIT` subjects, the least recently observed evicted first, re-clamps every cell, and drops facts wider than `OBJECTS_FACTS_BYTES` whole (`crew_log/projection_objects.py`). Read over the slot's units in succession, like `goal`. |
| `worker` | INTERNAL, bound by no page and served by no route: one worker's `row` and the `parent` its first opener named, folded over that worker's own units (`worker_units`); the per-worker part `workers` merges. Lazy. |
| `waiting` | What a Bot waits on the person for, from the newest `dashboard/waiting_changed` snapshot: `items` (newest first), `count` (how many wait in all, from the snapshot's `total`), `omitted` (how many the list cut; each item's `options_omitted` likewise for its choices), `newest` (the newest item's text, `""` when nothing waits) and `changes`. It keeps up to `CREWMATE_WAITING_LIMIT` items, the same bound the producer cuts at, and `CREWMATE_OPTION_LIMIT` choices each. |
| `workers` | The worker sessions a Bot created with `session_create`, newest first: `items` (each with `slot`, `task` -- from the FIRST user message only, `""` when that message carries `chunks` instead of `text`; the line of what it was given that names the ask: a `TASK:` or `GOAL:` heading, else the first line past the relay's provenance line and a leading `You are ...` role preamble --, `state`, `agent`, `started_at`, `last_activity_at`, `last_said` -- the last line of its newest reply, `""` when that reply was too long for one entry and carries `chunks` instead of `text` --, `report` and `report_status` from its own work report, `turns`, `stop_reason`, `closed_reason`), `counts` per state, `total` and `omitted`. Two folds merged at read (`read_slot_projection` → `_read_workers` → `merge_render`): `workers` reads `session/spawned` in the Bot's OWN units (its creates, under the cap; with the runtime fabric on, one marked `withdrawn` removes the row its failed create made), and the internal `worker`, one slot-memo cell per child, reads that child's own units in `previous_sid` succession order (`units_in_succession`), its first unit (which holds the task) and its newest `WORKERS_UNITS_PER_CHILD` while its creator still holds it and every unit once the session tree's current parent is not its creator -- released, or released and then adopted (`worker_units`, `_let_go`) -- so one worker writing continues its own cell, the others answer warm, and a released worker stays `released`. The merged revision is minted fresh whenever any part's moves, and one Bot's whole merged read, parts and revision, runs under its own lock (`_WORKERS_READ_LOCKS`), so a read that captured older parts never gets the higher revision. Until the session tree is seeded for the current store (`tree_seeded`), it names no children and no creator, and the read is served at revision 0, so the provisional value never outranks the one read after the seed. A worker's own `progress` report after a `done` or `blocked` one puts the row back to what its turns say. The children are the newest `2 * WORKERS_LIMIT` the session tree's creation records name, and a worker is drawn when the Bot's log holds its create or its own `session/opened` names the Bot as `parent`. From the worker's log: `turn/started`, `turn/completed`, `message/received`, `message/sent`, `work/recorded` (actor `worker`), `session/closed`, `session/released` and `session/adopted` (one naming a parent other than the worker's creator reads `released`, released first or not). A `session/closed` with reason `reset` between turns is the process recycle `SessionManager.reset` makes while the session goes on (the idle sweep, a provider reload, a model switch), so it leaves the row, and its `last_activity_at`, as its turns and reports put it; one that cuts a running turn short, and every other reason, reads `closed`. Task, reply, report and close lines keep up to `WORKERS_TEXT_LIMIT` characters and end in "…" when cut. States: `starting`, `running`, `idle` (between turns), `done` and `blocked` (only from the worker's own report), `failed` (a `stop_reason` that `metrics.turns.turn_outcome` classifies as anything but `ok`, `cancelled`, `tool_stall` or `stale_recover` -- a timeout, an error, an interrupt; those four leave it `idle`), `closed`, `released`. Whether a worker FINISHED its task is not in the log without a `done` report, so such a worker reads `idle`. The eager path routes a worker's entry to its creator's cell (`eager._creator_slot`). It keeps up to `WORKERS_LIMIT` rows and `WORKERS_TEXT_LIMIT` characters per cell. |
| `workstreams` | The project report: every board this slot's own log holds (its own and the sub-boards relayed into it), keyed by `(slot, generation)`, each task costed by the credits of the worker session bound to it. It reads `work/recorded`, `work/charged`, `session/opened` and the three turn closers, and counts board, task and spender overflow rather than dropping it silently. At `WORKSTREAMS_SPENDER_LIMIT` spend rows, a newly bound worker takes the place of the first-stored row no held task is bound to; a worker no task is bound to, or one that finds every row bound, is refused. Each dropped row and each refused charge adds one to `spenders_omitted`. At `WORKSTREAMS_TASK_LIMIT` tasks, a board's new task takes the place of its oldest closed task (a closed task whose worker is a board the fold holds goes last), and a board with every task open refuses it; each task let go or refused adds one to that board's `tasks_omitted`, and a later entry for one is dropped. A board's `needs_you` and each task row's `awaits_person` use the Board's own rule (`awaits_person`): an open item the conductor asked the person about after its last report (the fold's `asked`; a baseline reads it from the record's `written_at`), with no `decide` or `steer` after that `ask`, whatever the report said. The fold has no live session state, so a worker mid-turn still counts here. Apart from the boards it keeps, by the ref of the owner's wake (`wake_ref` on `work/recorded` and `work/charged`), what the workers used: credits, closers without a figure and the open items of the slot's own board. It keeps the `WORKSTREAMS_WAKE_LIMIT` (200) refs that had work last and any ref with an open item; a ref let go adds one to `wakes_omitted` and its credits to `no_wake_credits`, where the charges of no wake are too. These are in the state only, never in the render, because pages any dashboard caller reads are minted from it; `member_goals` reads them through `read_slot_state`. |

A worker's newest reply, in the `workers` row's `last_said`, is one model call's reply:
the `message/sent` parts of that call (same turn, same step above 0) joined in order,
as `outline` rule 2a joins them, since the runner gives a run the redactor held at a
tool call back as a second part. `last_said` is the last line of that joined text, and
`""` when any part of the call carries `chunks` instead of `text`.

No fold interprets `card/*` or `guide/*`. They are declared in the type registry, so
every fold's `known=` vocabulary includes them and a log holding them folds as
before; the conversation they describe is drawn from the transcript's `card` rows,
and a reader rebuilding it from the log alone pairs each opener with the newest
closer of the same id (`crew-log-core.md` section 5, "Cards and guides").

A slot-keyed fold is the module's stated exception to "one fold, one unit", and it
is stated rather than assumed, because a reader has to know which kind of fold it
holds. A slot owns one ACP session id at a time rather than for its whole life, so
the record it answers for is spread over a unit per id the slot ran under.
`fold_slot_checkpoint` folds those units oldest first, RE-BASING the position at
each one: a seq is comparable only within one file, so the second unit's entries all
sit at or below the first unit's seq, and one `advance` across them would refuse the
whole file as a re-fold. The state carries forward across the boundary while the seq
restarts. `fold_slot_checkpoints` is the same fold for several folds over the same
units in one pass, and the single-fold form is that with one name. This
is not general: `timeline` is a single-succession-unit fold, and a multi-unit slot fold
of it is refused with `CrewLogError` `bad_data` at the seq that went backwards.
`fold_slot` renders the result for the ledger's and the work board's routes. The
returned `last_seq` belongs to the newest unit folded.

**A carried state replaces the fold's.** Every fold in `CARRIED_FOLD_NAMES` (the slot-keyed
folds above, `worker` included, the `worktree` tree fold, and the `status` session fold the gone
rows of `session_status` read over a slot, `CARRIED_SESSION_FOLD_NAMES`) is moved by
`session/carried` as well as by its own types: the entry the emitter writes into a slot's newest unit with that fold's
state over every unit the slot ran under before it (crew-log-emitter.md, "The slot carry"). The
tree fold is carried under its ROOT's slot, because it reads the root board's own units, the ones
the root's carry replaces. A driver that meets one for the fold AND the slot it is folding replaces
its state with the carried one (`projection_kernel.carried_state`), so the units before it stop
changing the answer and retention may collect them once they are closed `superseded`
(crew-log-core.md). A write its writer resolved to one of those units before the carry landed is
filed under the slot's newest unit instead, decided on the slot's writer lane
(`late_writes.hand_to_carrier`): the ledger, the work board and its relay, the panel, and the
dashboard's `agentic`, `custom`, `mistakes`, `goal` and `waiting` writes (crew-log-emitter.md,
"The slot carry"), so a carried fold does not drop an entry written behind its carry. The session
tree's own writers do not hand over: a `session/adopted`, `session/released` or `session/spawned`
filed behind the carry, in a unit closed `superseded`, stays there, and the sweep keeps that unit
(crew-log-core.md). The session tree itself is not carried:
a slot whose older units hold a session-tree or creation record stands its carry down and keeps
them all (crew-log-emitter.md, "The slot carry"). Nor is an app's own guest entry or a retired
entry (section 2, `KNOWN_TYPES`): no fold here reads either, so a unit holding one is never closed
`superseded` and the sweep keeps it (crew-log-core.md, "What the sweep selects"). A carry an earlier process wrote is read off the later unit's log, so a restart
in between changes none of this. The drivers apply it, not a fold's `step`: the slot-memo adapter `_SlotFold`
(which `read_tree_projection`'s cell is, keyed by the root), `fold_slot_checkpoints`, and
`advance` when its caller names a slot (`fold_tree_checkpoint` names the root). Only a driver knows which slot it folds, and a unit of
another slot joined through `also_slots` carries that slot's own state. The ledger also applies a carry
for another slot: over a unit list that leads with units headed with another spelling of the slot,
that spelling's own ledger carry applies inside the leading run of its units, where the state holds
nothing but those units, and a carry of a later spelling never does. The slot-memo drivers take the
run from the whole list (`projection_slot_memo._leading_run`) and tag each streamed entry of it
(`_Ordinal.also`), on every stream of a pass, a warm tail and a savepoint resume included; the
ledger's savepoint version moved with the rule. `fold_joined_checkpoint`, the ledger carry's cold
fold over such a join, applies the same run and answers `None` when a unit of a later spelling holds
one (crew-log-core.md, "A joined spelling with carries of its own"). An entry carried for
another fold or slot, one that does not decode to an object of this fold's shape
(`_state_matches_fold`), and any carry met by a caller that names no slot change nothing, so a
read of `status` for one unit still answers for that unit alone. The `usage` and `tools` session
folds are read over a slot too and are not carried (crew-log-core.md, "A slot's units are
carried"). The version the state was written under is recorded and NOT compared: a savepoint is a cache a
version move retires to a cold fold, but a carried state is the only record left of the units it
came from once they are collected, so a fold that changes what it stores owes a reader for its
older carried states rather than a refusal that would drop them. That reader is the fold's
`_Fold.carried_defaults`, filled before the shape check for keys a carry lacks: `status` reads
a carry written before it stored `close_by_self` with the flag `false`, and the check still
refuses any other shape. It works forward only: a build without the key refuses a carry
that has it, so a downgrade drops the history such a carry held. `_Fold.carried_apart` works both
ways: its keys go in the entry's `state_added`, beside `state`, so a build from before them
reads `state` as it knows it and loses only what those keys held. `workstreams` keeps the
spending of each wake there, and `work` the wake each held item is for (`wake_refs`, apart from the
item rows, because an older build renders every item field it does not know).

How far a fold reaches differs by fold, and only the `work` board reaches past one
slot. The `ledger` fold joins exactly one slot's own units. A board's writes are made
by the conductor AND by each worker bound to it, each into its own log, so the `work`
fold answers whole only when those units are folded together; which units those are is
decided from the board's own recorded bindings rather than from the reader's request.

Unit selection belongs to the fold: `read_slot_projection` asks `_slot_units_for_fold`
for the list before folding. The store's listing, `session_units_for_slot`, names the
units whose HEADER can be PROVED to belong to the store holding it, ordered by the
header's `createdAt` and then by unit id so a tie is stable, and no fold reads it in
that order: a backward clock step between two units of one slot lists the newer one
first, which applies a retired session's update over a later one's, and once the slot
carries (above) it folds a unit again after the carry that already holds it, which a
later carry would keep for good. So a fold whose owner records the order its units were
written in reads that order: the ledger's `crew_log_units` applies its append-order log
and drops the units a permanent delete excluded (`session-work-ledger.md`), the work
board, the project report, the work tree and the panel read their own order logs. The
core folds place a unit their log does not name by the slot's `previous_sid` succession,
after the recorded units before it there (`session_ledger_control._succession_placed_units`),
so the newest unit, which the slot carry writes into before it records, folds after the
units its carry holds. Every other fold
(`status`, `mistakes`, `workers`, `worker` and the rest) reads `units_in_succession`,
the same chain. The carry is folded over exactly the list the fold's reader folds,
which must end with the carrying unit (crew-log-emitter.md, "The slot carry").
`read_slot_projection`
is the slot-keyed read the `ledger` and `work` routes use (the per-slot `usage` read takes
the state beneath it, `read_slot_state`), and `slot_of_session` resolves a
session-addressed request to the slot recorded in that session's header: the header
rather than a session mapping, because it is written once inside the fenced tree and
cannot be made to name another conversation's slot.

A reader that folds on every loop wake would re-walk the whole log each time, since
the fold interprets only its own entry type but still reads every line to find it.
So the ledger reads through a shared memo, `fold_slot_warm`,
kept per data home, slot and fold. Like a session pass, one slot pass resolves each crew
log path once (`resolved_home_for_pass`): the data home, the kind root's check and each
unit directory's check run on a pass's first use and are reused for the rest of that
pass, so 20 sessions reading their ledgers at once do not each pay a realpath for every
file the pass touches. A ledger read or record is one such pass from start to end
(`kiro_crew.resolved_pass`, which also holds the ledger's own directory checks). A
directory swapped for a link between two passes is refused by the next pass's first
check. A swap inside one pass (one call; a ledger record can wait up to its flush
timeout inside it) is seen by the next one: the crew log and ledger roots are hidden
from sandboxed processes, so only a writer that could already write the log can make
it. A pass that ended is closed, so a context copied during it starts a fresh one.
With the runtime fabric on, one job of the crew-log writer is one pass as well, a pass
holds a directory's check only once the directory exists and answers only on the thread
that opened it, and no coroutine opens one, so none stays open while the event loop runs
other work (`test_resolved_pass_one_thread_fabric.py`). A
warm read reads ONE file -- the newest unit, from
its remembered position -- after checking each unit's `_UnitMark` fingerprint and
proving the newest unit's already-folded prefix intact, which it needs because the store
can rewrite a committed prefix on its recovery paths. The proof is the unit's CUT COUNT
(`CrewLog.cuts`, section 7.2), read in a few bytes; hashing that prefix is the fallback
for a log that states no count. An OLDER unit's mark is reused while
an `lstat` of its directory and of each segment match the ones taken before that mark was
read, so an idle older unit costs two calls rather than an open, a realpath, two header
reads and a listing; a unit touched within the last 2 s is never reused, and any
difference, a missing file or a link reads the full mark again
(`projection_unit_mark_cache.py`). The NEWEST unit's mark is reused the same way, but it
is stamped only when a full read shows its newest segment unmoved for longer than those
2 s, so an idle slot costs two calls per unit while a unit being written costs its full
mark and no stamp pass, and a cached mark the unit has outgrown is dropped on the read
that finds it changed. A unit list that only GAINED units at its end -- a
session rollover -- is continued too: the held newest unit is read from above what the
cell folded and each new unit from its first record, in the order a cold fold reads
them, with the same ordinal bases, so a long-lived slot does not refold its whole
history on every rollover. With no warm cell, the savepoint beside the newest unit is
tried first, then the one beside the newest OLDER unit that has one (a restart after a
rollover): it is admitted on the unit list it was written for and carried over the
later units the same way. Only the `OLDER_SAVEPOINT_PROBES` (8) units before the newest
are looked beside, by this read and by the shared prime's start: every unit keeps its own
savepoint, and when none admits (a fold whose stored shape changed refuses them all) a
slot that ran under 115 sessions read 115 files per fold per pass. That was most of a
24 s cold Dashboard read of such a slot on a gateway; with the bound the read took 4 s. Any other change to the unit list, a unit whose seq went
backwards, growth in any unit but the held newest, a cut count that moved, a prefix that
hashes differently, or a cold memo each force a full refold, because each would
otherwise be a wrong answer rather than a slow one.

The `work` and `workstreams` folds read the board's OWN units only
(`session_ledger.work_crew_log_units(slot)`; `_own_board_units` caps the project
report's at `WORKSTREAMS_UNIT_LIMIT`, newest kept). Nothing walks a bind to find a
worker's log. What the board needs from other sessions is written into its log by the
gateway, the one writer of every log:

- `api_work_report` writes a bound worker's report twice: the worker's own copy, and
  the board's copy in the conductor's unit (`_conductor_unit`), which is the one the
  fold reads. The writer job decides on the board slot's lane whether a newer unit
  carried the board since that unit was resolved, and if so lands the copy there
  (`emit_surfaces.on_work_recorded`). The route reports success once the board's copy
  lands; a mirror that fails is logged and the report stands.
- `work_relay` copies each charge-bearing closer (`turn/completed`,
  `subagent/completed`, `subagent/failed`, `background/completed`) of a bound session
  into the binding board's newest unit as `work/charged`, and relays a board's own
  `work/recorded` and `work/charged` up into its parent board's unit when that board's
  conductor is itself bound (`relay` names the origin). Copies are deduplicated per
  (origin, board) in memory and per `closer` in the fold.
- The relay DECIDES off the writer (`work_relay_feed`). The append job reads only what
  fixes the board when the entry committed: the unit's slot (noted by the writer when it
  opened the unit; one header read, cached, for a unit it did not open) and the binding
  (one `stat`, a read only when the file changed). It queues that and returns. The
  relay's consumer thread finds the board's newest unit (a whole-store listing on a cold
  start), builds the copy and hands it back to the writer: one follow-on per board unit
  and run of up to 64 copies, written with one `append_many` and one `work-unit-order`
  publish. The follow-on decides its unit again on the board slot's writer lane, as the
  board's copy of a report does (`late_writes.hand_to_carrier`): a unit the board's
  newest unit carried past since the consumer resolved it hands the run to that newest
  unit, and the order is published for the unit the run landed in, so a late copy never
  makes the work fold replay a carried unit's history over its carry. A run the store
  refuses whole is written one copy at a time, so only the refused copy is lost. Past
  4096 queued wakes the writer decides inline, after every wake queued before it (one
  decider at a time), so a copy is never dropped or written
  ahead of an earlier one. `emit.flush()` returns True only after one round finds the
  writer quiet, the relay idle and no wake noted since the round began (`timeout=None`
  waits with no deadline). Both look the relay module up only once a job has loaded it,
  and through `importlib.import_module` (`emit_runtime._relay_feed`), so a lookup that
  lands while another thread is still importing it waits for that import rather than
  reading a module whose functions are not defined yet. The eager barrier
  (`eager.drain`) reads `slot_prime`, which its worker imports lazily, the same way.
  `drain_for_shutdown` alternates the relay's decisions and the
  writer's shutdown drain, so a copy a nested board's drained copy relays up is written
  too; it stops when a round queues nothing new, and answers False with a WARNING naming
  what is left when its budget or its 16 rounds run out. With no consumer thread to start
  (interpreter exit), a wake is decided on the caller. The queue is
  in memory: a crash between an entry's commit
  and its copy landing loses the copy.

There is no migration: a bound open item whose report has not reached the conductor's
log renders `summary: "waiting for next report"` (`WORK_AWAITING_REPORT`) until the
worker reports again, and a closed item renders its own state with no worker summary.
`_work_step` filters every entry by the bound board slot, so a relayed
sub-board entry folds only into the sub-board's own row of the project report. The
`worktree` tree fold reads the same units (`tree_fold_units` returns
`_own_board_units(root)`): each nested board reaches it as the copies relayed into
the root's log, so no bind is walked and no other board's log is opened.
`read_tree_projection` folds them in the root's warm slot cell, so a read with no new
entry reads none and a restart resumes from the savepoint. The root's newest unit carries the
tree (`session/carried`, above), so the root's older units may be collected without the tree
losing a board.

`_Fold.bind_slot` is the optional fourth fold operation. The `work` fold registers
`_work_bind_slot`, and `fold_slot_checkpoint` invokes it before the first entry.
The board identity therefore comes from the reader's slot rather than from the
first entry, which may be a nested conductor's report to its parent board. The
`ledger` fold does not require a slot binding in its retained state.

`also_slots` is a reader-supplied supplement to the fold-owned unit set. Each
supplemental slot's proved units is appended after the owned units, with the same
unit-id de-duplication. The work-ledger rebuild supplies cached worker bindings and
slots whose own logs already carry entries naming the board; these sources recover
a worker bound before the board's recorded `bind` entry existed. Supplemental
slots never replace or reorder the fold-owned units. A supplement that adds units folds
them in a throwaway cell (`read_slot_state`): a plain fold of the longer list, with no
warm memo and no savepoint. The warm cell is keyed by slot and fold, not by list, so
sharing it would leave every other reader a memo it cannot continue, and would write the
savepoint beside the list's newest unit, which belongs to another slot. That would
overwrite that slot's own file. On the request path (`cold=False`) such a read answers
`SlotFoldNotReady`.

## 4. Reads

| route | answers |
|---|---|
| `GET /api/sessions/{id}/crew-log?from=&to=` | The entries in a seq range, oldest first, with every `ref` on the page resolved (FR-4). |
| `GET /api/sessions/{id}/crew-log/projection/{name}` | One fold's `value` and the `seq` it folded through. A slot-keyed name (any of `SLOT_PROJECTION_NAMES`) is resolved to the slot recorded in that session's own header first, and the fold then joins every unit the slot ran under; a session whose slot cannot be proved gets the empty fold, never another slot's. When no header names a slot -- the slot's ACP session is not live (an idle timeout, a gateway restart before its next turn) or has not run a turn yet -- the route reads the slot the key names if that slot is open in the dashboard (`_open_slot_key`); a header that names a slot wins, and an id naming no open slot gets the empty fold. A tree-keyed fold (`worktree`) is refused here (400 `unknown_projection`, the answer an unregistered name gets): folding the one unit this route addresses would serve a part of the record as the whole. |
| `GET /api/sessions/{id}/crew-log/projections` | Every ADVERTISED fold (`PROJECTION_NAMES`), keyed by name, from ONE resolution and ONE warm read of the unit (`fold_session_warm`), so a caller showing them together cannot be handed a mix from two units; `unit` names the unit they came from. Each fold keeps its own `seq`, which differs by design: an entry advances the folds it belongs to and leaves the rest. |

**The BATCH read answers two things the folds cannot.** A fold says what it holds;
it cannot say why it holds nothing, nor whether it was read mid-write. Both fields
are on `/crew-log/projections` alone, because both exist for a surface showing folds
TOGETHER and no caller of the per-name route reads either -- and the settle one
of them needs is a wait charged to every request that carries it. The per-name and
page reads resolve their id the same way; they simply do not report these:

`resolved` -- whether a unit was NAMED for the id sent. An empty fold has two
causes that a reader must not be shown interchangeably: a session with no unit yet --
one that has not run a turn -- and one whose ACP session was torn down (an idle reset,
a model or agent switch, a compaction that recycles it) and whose entries are still on
disk under the retired id. Both arrive as `seq: 0`, so without this flag a surface
reporting "nothing recorded" states a cause as fact about the reader's own data. The
panel says the record is not addressable instead, and names both possibilities rather
than asserting the retired one.

This deliberately does NOT fall back to the persisted session map to find that
retired id. `SessionMap.get` repairs or removes an entry it judges stale, so
consulting it would make a panel READ mutate session state, which is the reason
`crew_log/resolve.py` documents for never touching it. And a retired unit belongs
to a session this slot no longer is: presenting its totals here would imply a
whole-life figure. Both halves a whole-life figure needs exist -- the lineage
pointer `session/opened.data.previous`, and `session_tree.fold_slot_chain`, which
walks it newest unit first, bounded, cycle-guarded and held to one slot -- but this
route calls neither, so what it reports is still what is addressable. Joining the
folds those ids name is the remaining step, and it must read the walk's own `ended`
reason: only `first` means the chain reached the slot's first unit, so any other
reason totals PART of a life and must not be presented as the whole of one (section 6.1).

`recording` -- false when `KIROCREW_CREW_LOG` has switched the crew log off. Only then
does the read add `flag_value`: that one variable's value, stripped, printable
characters only and cut at 40, so the panel can quote the typo that switched it off,
and `flag_recognised`, whether that value is one of the switch-off spellings, so the
panel words any other value as unrecognised, and `env_file`, the `.env` path the
gateway reads (`constants.env_file_display()`, which follows `KIROCREW_HOME`), so the
panel names the file to edit. Apart from that variable's value and that path, no
environment value is sent.

`writes_drained` -- whether the emitter owed nothing when the fold was taken. An
append is handed to a queue and the entry point returns, so a turn can END with its
last entries unwritten, and the refresh that turn's end triggers would fold a file
the turn has not finished writing. The batch read waits for `emit.flush` up to
`_SETTLE_SECONDS` first and reports which happened; false means the value may be
behind, which the footer says rather than presenting it as current. The wait is
global rather than per session because a batch the writer has already CLAIMED is
absent from the per-session queue and invisible there, so a session-scoped
predicate would report quiet in exactly the case that matters.

**`{id}` is a unit id OR a session key, and both reads resolve it the same way.**
A session's crew log is keyed by the ACP session id the turn path holds, and a
dashboard caller has no way to learn one: it is on no payload the client reads, and
putting it on the wire to let a client rewrite it into a path would widen what a
client is trusted with. So a key that the session registry recognises is resolved
to the unit it is serving through `crew_log.resolve.unit_for_session_key`, and an
id the registry does not recognise -- which is what an ACP id is, since it is not a
session key -- is used VERBATIM. That ordering is what keeps a unit-id-addressed
read working, and two callers address by unit id: the
`kirocrew-crew-log` MCP server reads a unit by id through the unit-keyed door
described below, and the `session_projection` frame carries the unit it folded as
`session_id`, so anything taking an id out of a frame addresses by unit id too.
Both responses echo the id the CALLER sent, never the resolved one: a client polling
by key matches the answer to its request, and the internal identity stays off the wire.

**A slot key is resolved to the session its turns RUN on, not to itself.** A
channel-born slot runs its turns on the channel's own session and carries that key
in `linked_session_key` (`slack:<ts>`), so the ACP provider is registered under THAT
key. The resolver is an exact registry lookup whose one retry is the `dashboard:`
form, so a read that passed the bare slot key would miss the provider and fold an
empty record for every channel-linked session -- and never recover, because that
mapping is stable rather than racy. The read therefore asks
`chat_utils.effective_session_key`, the function that owns the mapping, before it
asks the resolver. That stays inside the invariant this path depends on: it is a pure
attribute read, with no disk and no session-state mutation. An id naming no live slot
passes through untouched, which is what an ACP unit id is.

Nothing enforces that a provider's session id can never equal a live session key --
the two are minted by different code -- so the ORDER is what decides a collision,
and it decides it in favour of the registry: an id the registry recognises is
resolved. That is the branch every chat read depends on, and a test pins it, so the
precedence is a decision rather than a side effect of the lookup's fallback.

The resolution is POINT-IN-TIME, and inherits exactly the guarantee
`crew_log/resolve.py` states: it answers which unit a key's work is landing in
*now*. A reset, an agent/model/effort switch, a compaction that recycles the ACP
session and a provider swap all start a new unit, so a key-addressed read after one
of those folds the CURRENT record and not the retired one -- totals drop, and
nothing in the answer says why. A key whose session was torn down and not
re-created resolves to nothing and reads back the empty fold at seq 0, which is the
same answer a session with no entries gets; the difference is not observable from
here. A reader that must span a slot's retired units has the lineage pointer
(`session/opened.data.previous`) and the fold that follows it
(`session_tree.fold_slot_chain`); this module calls neither, and folding one unit
and reading nothing else is the property FR-4 pins on it, so the join belongs to a
caller above it rather than here. The dashboard panel states the limit in its own
footer rather than implying a whole-life total.

Those two are the BROWSER's door: cookie auth, keyed on a session id the dashboard
already holds. A second, unit-keyed door serves the `kirocrew-crew-log` MCP server
over the same `read_page` and projection reads, on the strict internal transport
only: `GET /api/crew-log/sessions` lists units, `GET /api/crew-log/resolve` answers
which unit a caller's key lands in, and `GET /api/crew-log/units/{unit}/page` and
`/projection/{name}` are the unit-keyed forms of the two above.

That second door asks for a valid strict session identity and then a SCOPE: a
session reads its own unit, the unit of any session it dispatched -- transitively,
from the creator edge recorded on the dispatched session's own `session/opened`
entry -- and, when it is the owner at a dashboard tab whose own caller class allows
it, any unit. The listing carries
the same scope as a filter, because an unscoped listing would name every session on
the host and a per-unit gate cannot refuse that after the fact. A conductor reading
the crew logs of the sub-sessions it dispatched is the ordinary shape of the work,
and the lineage record already says which session created which, so the entitlement
comes from a recorded fact.

The lineage is not the whole entitlement, because it OUTLIVES a workspace switch: the
creator edge is written on the dispatched session and nothing rewrites it, so a
conductor that dispatched a child and then moved workspace still names that child in
its tree. Both doors therefore compare the caller's workspace against the one the
target's class recorded. The per-unit door refuses the read; the listing drops the row,
so a boundary the read door enforces for content cannot be walked around by reading
the enumeration instead. A row admitted as the caller's OWN, and an owner's unscoped
view, are not asked -- the same two cases the per-unit door answers before any target
test.

The maintainer decision this implements is the DISPATCH fence, not an unrestricted
read. The wider premise -- that
sessions on one gateway belong to one operator, so any may read any other -- was
put forward and does not hold, because it does
not reach a channel-linked session, whose conversation is a Slack or Telegram thread
several allow-listed people read and prompt-injectable content enters. Nor does
parity with `session_read_message` support it: that tool's own gate
(`session_control.authorize_target`) refuses precisely those caller classes, so it is
narrower than an unrestricted read rather than an example of one. So the CALLER
classes it refuses -- unattended, app-scoped,
incognito, channel-linked or mirrored -- are mirrored here from that module's own
constants, and each of those callers keeps its own unit while being refused another
session's. The owner's dashboard arm is held to the same caller classes, because a
dashboard session mirrored to a channel republishes every turn and would otherwise be
the one caller entitled to read every log and publish it. The door also refuses a
caller off the internal transport, a request
naming another component, and a session the gateway cannot name -- that last one is
what keeps the audit record of WHICH session read a log worth having.

The fence keys on SLOTS. A slot outlives its ACP session, so a gateway restart gives
the same tab a new session id and a new unit; keying on `parent.sid` would hand a
re-attached conductor a chain naming the unit it used to write to and lock it out of
children it had dispatched minutes earlier. The transitive walk is section 6's own
fold rather than a second slot map, so the fence and the tree cannot disagree.

The target side is mirrored in TWO tests, because the question is asked about
sessions that no longer exist. The first reads the class recorded on the target's own
`session/opened` entry -- the memory mode, the owning app, whether its conversation
is published to a channel -- which is what makes a CLOSED child decidable; a log
carrying no such record is REFUSED rather than assumed unrestricted, so every unit
opened before the field existed is outside a cross-session read. The second reads the
target's live slot, which is the only thing that can see a class the session acquired
after it opened. Either refuses. A CLOSED session is otherwise admitted: reading a
finished child's recorded work is what this door is for, and `authorize_target`
answers 404 for it.

Both the CALLER's class and the TARGET's are asked again after the entries are read. A
read of another session's log is decided on the loop and then performed off it, and
that offload is a suspension point: the caller can acquire a channel link or a mirror
while the entries are being gathered, and so can the target. The caller half stops one
act exactly, and claims no more than it: the route does not hand another session's
content to a caller that is publishing AT THE HANDOFF. That is the scenario of a prompt
to paste a dispatched child's log, a mirror bound while the read is suspended, and a
reply that publishes the private log. The target's RECORDED class
is folded again, and for its own reason
rather than as belt and braces: that fold reads the log's WHOLE life, so a
``session/class`` move appended while the payload was being gathered makes it answer
more restrictively than it did at the grant, and the words of a channel turn the
target took during the read would otherwise come back. What makes the re-fold exact is
where the class is RECORDED: every surface that commits a change to it records the
change at the moment it commits, not at the next sample, so a class that governs any
content in the log is already stated in the log ahead of that content. A record is
therefore never later than what it governs -- which is the property the re-fold needs,
and one no amount of sampling supplies. Because each member is held at the most
restrictive value ever recorded, a
re-fold can only withdraw a grant, never widen one. It is incremental, so a log that
did not move costs nothing.

One residual is KNOWN and stated rather than papered over: a caller entitled at the
handoff that acquires a channel link AFTERWARDS holds the payload in context and can
publish it on a later turn. Nothing at turn emission inspects a turn for another
session's log content -- the gateway has no provenance tracking on delivered content --
so no refusal in this route can claw that back. The two cases differ in kind rather than
in timing: the first is the gateway delivering content INTO a published session, which
this route performs and therefore controls; the second is a session becoming published
while holding content it was entitled to receive. Closing the second needs provenance on
delivered content and is not in this module's scope. A LISTING is re-checked by
recomputing its scope and comparing, since its rows were gathered under the scope the
caller held at the gate. The CREATOR EDGE is the one input not asked again: it
comes from an entry that cannot be rewritten, and an append-only store can only gain
descendants, never take back a unit the caller was already placed above. What the
grant leaves on the request is therefore a MARK naming which arm granted, never data:
the re-check can re-derive every value, but not which target test it owes, since the
owner arm owes none. A read of the caller's own unit is exempt on the
same ground the first arm is: the classes govern reading past one's own record. The
denial is audited under the operation name the grant was, so the audit log carries the
true sequence rather than a grant quietly withdrawn. The argument in full, including
why the fence's integrity guarantee is untouched, is in
`docs/reference/crew-log/reading-from-an-agent.md`.

A page reports the tail it OBSERVED, not the one its handle remembers. `last_seq`
on a store handle is that handle's own cached figure -- authoritative only for its
own appends -- and a reader never appends, so a writer growing the file after the
handle opened is invisible to it. The pass over the file is live and walks the
whole tail from `from`, discarding what is past `to` rather than never seeing it,
so the real end is observable at no extra cost and both `last_seq` and `next_from`
come from it. Taking them from the cached figure instead would let a page return
rows up to `to` and still report that nothing follows, and a client that believes
it stops paging with entries left unread.

**A seq is only comparable within one file.** The push skips a projection whose
checkpoint has not moved, and a seq alone does not establish that: `fold_session`
refuses a bundle whose origin does not match the file and rebuilds from the start,
so a log removed and recreated can come back at the same terminal seq carrying
different values. The push compares the bundle's ORIGIN first and treats every
projection of a rebuilt bundle as new; comparing seqs alone would suppress every
frame and leave each client holding the retired file's projection, with no later
growth able to dislodge it.

**The push is a per-process singleton, so a restart rebinds it.** A second install
returns the same publisher, and rebinding only the event loop would leave it
holding the retired dashboard state: `_watchers` would count the old hub's sockets
and every frame would go to a room nobody is in, which reads exactly like a session
that quietly stopped updating. The rebind repoints both the loop and the state, and
clears the scheduling flags, which belong to the loop going away -- a timer armed
there never fires and a flush marked in flight there never finishes, so a stale
flag would silence the publisher permanently. The dirty set is kept: those sessions
did grow, the entries are on disk, and the next pass folds them forward.

The RFC spells the range route `/sessions/<id>/ledger`. The feature is named crew
log, and the dashboard mounts its API under `/api`, so the served path is
`/api/sessions/{id}/crew-log`.

A range wider than the store's page cap is CLAMPED rather than refused, and
`next_from` carries the rest: asking for a whole log is a reasonable question and
the answer is pages. `from` defaults to 1 and `to` to one default page.

A resolved ref carries the citation's VERDICT and span -- `{status, entries,
first_seq, last_seq}` -- and never the cited bytes. Those lines are a page of
their own unit, which this same route serves, and inlining them would let one
page carry up to `MAX_REF_SPAN` lines per entry. Identical refs on one page are
resolved once, and a page resolves at most `MAX_PAGE_REFS` distinct refs, past
which the entry keeps its `ref` with no resolution and the page reports
`refs_unresolved`.

**A page and a fold take opposite postures on a type they do not know**, and the
difference is deliberate. A fold passes its vocabulary to `iter_from`, so a
required unknown type raises `unknown_entry_type` (served as 409) rather than
letting the fold answer with a total that line may have changed. A page passes no
vocabulary: it renders history for a person, where an unfamiliar line is a
missing detail rather than a wrong answer, and refusing the page would hide the
history in front of it. That is the posture `crew-log-core.md` section 6 states for
`page` and `resolve`, applied to a range read.

A session with no crew log is not an error: the page reads as empty with
`exists: false`, and each projection is the empty one at seq 0. A session that
ran with `KIROCREW_CREW_LOG=0` has none, and the panel renders without
first asking whether the file exists.

Both routes are gated on the DASHBOARD OWNER. `resolve` makes no authorization
claim, because the storage layer has no caller identity to derive one from, and
says the first caller with a permission model owns the question; these routes are
that caller. A crew log holds the session's message bodies, redacted but whole,
so the audience is the person the conversation belongs to.

### 4.1 Read budget

**The rule.** The crew log is append-only, so a saved state plus a watermark always
lets a read cost only what was appended since. Every fold, carry, projection and
maintenance read MUST continue from its saved state and watermark and read only the
entries appended after it. A read, or a writer job a read queues, whose count grows
with the history a slot has kept (the units or entries it holds) is NOT allowed on any
path. That includes:

- the slot carry: what it reads and what it hands the writer is bounded by what was
  appended since the carry before it, never by the number of units the slot ran under;
- maintenance and sweep passes, and the writer jobs they queue (closing a unit, for
  example): the number of jobs follows the delta, so a unit already closed queues
  nothing;
- every fallback and cold path: a fold with no usable savepoint (missing, damaged, or
  invalidated by a `state_version` change) MUST NOT walk the slot from its first record
  on a read. It does less instead: it keeps serving the last good value, or skips, or
  carries nothing, and logs why. A rebuild from the newest savepoint may run off the
  read path.

The rule binds every change that adds or touches such a read. The paths that
already read from the first record (a session's first cold fold, the restart refold in
7.1, a fold pass "0 when cold" in the table below) are known gaps tracked in #58388,
not precedent. When state is missing the code does less; it never reads more to make up
for it. A
change that adds a read or a writer job whose count grows with retained units or
entries is a defect, however correct its result and however small the store it was
tested on; the review lanes block it. The test for it is the same slot at N units and
at 4N units with the same delta: entries read and writer jobs queued must be equal
(that test is not in the tree yet; it ships with the carry fix tracked in #58388).

`crew_log/read_budget.py` counts what a read on the gateway really decodes, so a read
that walks a unit from its first record shows up. It counts decoded records per read at
a call site; it does not count the writer jobs a read queues, so those are held to the
rule by review and by that test, not by the budget. Only the gateway process counts: `gateway_entry.start` calls
`mark_gateway_process()`, and a child process (a fresh interpreter) or another
subcommand never does.

One call is one fold pass (`fold_slot_warm_revised` for a slot, `fold_session` for a
session) or, outside a pass, one read: an `iter_from` walk, a `get`, a `page` /
`thread_page`, or a raw prefix walk (`raw_prefix_digest`, `raw_records_through`). Each
read names its own fold in the warning (`iter_from`, `get`, `page`, `digest`,
`records_through`) with the unit in the line, so one call site warns once however many
units it reads. Its budget is `delta + K`, where `delta` is what the read answers:

| read | delta |
|---|---|
| `iter_from(seq)` | the records at or above `seq` |
| `iter_from` from the top of the unit with no resume point, outside a pass | 0: it read the whole unit |
| `get(seq)` | 1 (0 on a miss) |
| `page` / `thread_page` | the entries the page kept |
| raw prefix walk | 0: it re-reads records a fold already consumed |
| a fold pass | the records above its position; 0 when cold |

Inside a pass, every read adds to the pass, so a digest check during a session resume is
counted against that session fold. `resolve` stops reading at the last cited seq, so it
costs the span. `get`, `page` and a `strict_seq=False` `iter_from` (`read_page`) start in
the segment whose first seq is at or below the seq asked for, without opening the earlier
segments, and bisect its bytes by seq, so they cost about one 16 KiB span plus their
answer; a seek that cannot prove its window reads from the top as before.

`K` is 256, the same number as `checkpoint.MIN_ADVANCE_ENTRIES`, from the busy host's numbers: session
savepoints there never lagged their unit by more than 255 entries (16,372 files), a
healthy resume re-reads 1 record per unit, units per slot is 3 at p99, and records per
unit is 194 at p50. So a cold fold of a small slot stays under K and the reported
calls are the costly ones (records per slot is 1,168 at p90).

A call over budget bumps the counters in the diag recorder's `gateway` row
(`crew_log_reads`: `over_budget`, `cold_over_budget`, `max_records`, `mode`, `k`) and
logs one WARNING per call site:

```
crew log read over budget: slot=<slot> fold=<fold> unit=<unit> records=<n> delta=<d> k=256 cold=<bool> caller=<file:line func> < ...
```

`KIROCREW_CREW_LOG_READ_BUDGET` picks the mode, read per call: `report` (the default,
and any unknown value) counts and warns and changes no read; `off` counts nothing. `raise`
is the CI mode: the gateway still reads it as `report`, and the Linux `Backend Tests` job
sets it so the test suite counts every test as the gateway (except a test module that
resets the budget in its own fixture, as the budget's own tests do) and fails a test whose
reads went over budget at a site not on the list in `test/conftest_floor_read_budget.py`;
a test's own reads are not checked, and a fixed site leaves the list. A
mode that answers "not ready" instead of folding cold comes with the first change that
opts a real caller into it. `test_crew_log_read_budget.py` pins today's gateway callers
of the cold-fold API per file, and `test_crew_log_read_budget_gaps.py` pins the callers
of the whole-unit reads (`.page(`, `.thread_page(`, `.get(<seq>)` on a log handle,
`iter_from(1`); each count may only go down.

`list_session_units` builds a row from the unit's `status` fold when the fold's count
covers every seq; the first listing of a unit folds it from the top and writes its
`status` savepoint, so later listings read only the records since.

## 5. The push

A `session_projection` frame carries `{session_id, slot, name, seq, value, revision}`
and is sent to OWNER sockets, matching the read gate: an app token is an authorized
socket and is not the conversation's owner. `session_id` is the UNIT the fold read and
`slot` the slot its header names, which is the key the crew-log panel caches its read
under. `revision` orders two frames for one (unit, fold); `seq` cannot, because it
restarts when a unit is recreated under the same id (section 5.2).

TWO SOURCES feed one exporter, `CrewLogPublisher`, and both end in the same frames:

- **The crew-log bus** (`crew_log.bus`), which hands the publisher every fold the eager
  worker advanced (section 5.1). This is the normal path: the value is already folded
  and only needs sending.
- **The emitter's growth signal** (`add_growth_listener`), which is the BACKSTOP for a
  wake the eager queue dropped. A coalesced pass reads the same warm session memo
  (`fold_session_warm`), which is a lookup when the worker got there first and a short
  continuation when it did not.

A session frame is sent only for a fold whose revision is ABOVE the last one this
publisher sent for that (unit, fold), so the two sources never send one value twice
and an idle session sends nothing. Session values arriving from the bus are COALESCED
for `COALESCE_SECONDS`, newest revision per (unit, fold): a session fold moves on every
entry -- `status` counts them all, each streamed `message/chunk` included -- and the
worker folds as fast as entries land, so a frame per value would be a frame per chunk
on every owner socket. The fold is not delayed, only the frame. `class` is never sent:
its one reader asks for it by name, and a browser cannot draw it.

The listener and the subscriber are REGISTERED rather than imported: the emitter and
the crew log are imported by the dashboard, so calling a dashboard publisher from them
would close an import cycle and put a reader's name in the writer's code.

The growth pass runs on the event loop, never on the writer thread: `notify` hands the
id to the loop and returns. A flush pass runs to completion before the next one starts,
so a growth arriving during a slow fold does not launch an overlapping pass. When a pass
finishes with more work marked, it schedules the next pass itself.

A growth pass also sends one `slot_projection` frame, `{slot}`, for each distinct slot
whose units had a session fold move in it, naming the slot the unit's header records:
several units of one slot growing in one pass are one frame. It carries no value. The
unit-to-slot answer comes from the header, which is written once and never rewritten, so
it is cached for at most `MAX_CACHED_SLOT_OWNERS` units; a unit whose header names no
slot yet sends no slot frame and is asked again on its next growth. When the eager
worker already sent a pass's values, that pass moves nothing and sends no bare frame --
the valued slot frames of section 5.2 already told the dashboard.

What was sent is remembered for at most `MAX_CACHED_SESSIONS` units. When no dashboard
user has a socket open the growth pass folds nothing; the eager worker still does,
because a reader arriving later is served from the memo.

The panel's REST read (`GET /api/sessions/{id}/crew-log/projections`) answers from the
same warm memo, so a read after a wake is a lookup and each fold carries the revision a
frame for it carries. It also answers `unit`, the unit the folds came from: the panel
applies a frame only when it names that unit, so after a slot moves to a new ACP
session a late frame from the old one prompts a re-read instead of landing in the new
one's panel. A frame arriving while the panel's read is in flight is not seeded either
-- the response would land over it with an older value -- and prompts one read after
that response settles (`website/src/hooks/websocket/sessionProjection.ts`).

The storage package is imported LAZILY by the handler module, never at import
time. The crew log can be switched off with `KIROCREW_CREW_LOG=0`, this module sits
on the dashboard's boot path, and a gateway launched with the flag off must not
pay to load a store it will not read -- the same split the emitter keeps, pinned
by a test that imports the module in a clean interpreter.

Installing the push is gated on the same flag, and gated BEFORE the emitter is
imported. `start_dashboard` calls the installer unconditionally, so asking the
emitter whether it is enabled would import it on every disabled launch -- which is
the cost the flag exists to avoid, not a check of it. The variable's name is
therefore spelled in this module and a test pins that spelling against the
emitter's own constant, so the duplication cannot drift unnoticed. With the flag
off the installer builds no publisher and registers no listener.

### 5.1 Eager folds

A fold marked `eager` -- every fold but `worker` and `worktree` (`LAZY_FOLD_REASONS`) -- is folded when its entry lands, not when a
reader asks. The two families get there differently. A SLOT fold interprets one entry
type, and its reader has to walk every line of every unit the slot ran under to find it,
so a cell with no savepoint behind it is O(the slot's whole history) for a value that is a
function of entries this process just wrote. A SESSION fold reads one unit's own file, so
its cold read is cheaper -- but the panel that draws it re-read it on every turn edge and
every tab reopen, which a push removes. Both families resume from a savepoint on disk
(section 7), so what a restart or an eviction costs either of them is the tail rather than
the history.

**One worker, one wake, both families.** The wake names the unit. A slot fold is
advanced for the slot that unit's entry belongs to (`read_slot_projection`); the unit's
session folds are advanced for the unit itself (`fold_session_warm`), all ten in one
pass over its one file. Slot folds go first and drop before they advance on a closer;
session folds advance first and drop after, because they READ the closer -- `status`
reports the session closed -- so the closing value is one a dashboard must be handed.
The session cell is dropped only when no entry of that unit in the batch came after the
closer. A reader that runs on every growth of a unit and needs no revision (a root card's
numbers) continues from the cell without storing into it (`fold_session_from_memo`): a
store or a mint there would leave the worker's pass with nothing moved to publish. With no
cell held it resumes from the savepoint, as any other read does, and leaves no cell.

**The session memo keeps the slot memo's discipline.** A cell is continued only from a
bundle `fold_session` itself accepts as `since=` (same file, same origin, not ahead of the
log, and not cut since the bundle was folded), so the memo cannot hold a value a cold fold
would not reach. A revision is minted
from the one counter the slot memo uses, and a fold whose state the pass did not move --
the same object, or an equal one after a resume from disk -- keeps its number, so it
costs no frame. And the disk savepoint is still brought forward: `fold_session` writes
nothing on a read that reused `since=`, so a pass whose bundle is far enough past its
savepoint to earn a write (`checkpoint.write_is_earned`) folds from the DISK savepoint
instead, replaying at most `MIN_ADVANCE_ENTRIES` entries and writing it back.

**What the append path pays is one `queue.Queue.put_nowait`.** Not the slot lookup,
not the fold, and not the frame. `emit`'s append job calls
`crew_log.eager.note_commit(unit_id, entry_type, seq, board)` (through
`emit_state._note_eager`) after the append
returns, and EVERY committed type wakes: `status` and `class` read the whole
vocabulary, so a type filter would pass everything and cost a lookup to say so. One
daemon thread drains the queue and coalesces a burst to one fold per (unit, fold). With
the runtime fabric on it sleeps until an append or a stop puts something on the queue, and
wakes on no timer.
`_WAKE_TYPES` is the set of the slot folds' types plus the closer, and
`test_the_slot_wake_types_cover_every_eager_slot_folds_types` derives it from the
registry so a slot fold's type is named where a reader finds it.

The hook sits in the emitter's generic `_write` job, which every ordinary entry type
takes, so a fold marked eager later needs no second edit; the emitters that build
their own append job (`work/recorded`, `panel/published` and the other surface writers in
`emit_surfaces.py`, `session/spawned`, `session/released` and `session/adopted` in
`emit_session.py`, `turn/started` and `message/received` in `emit_turn.py`) call
`_note_eager` themselves.

**The wake carries the BOARD, and that is a correctness requirement.** A unit's header
names the slot that unit ran under, which is the board for a conductor's own entry. A
worker's `work/recorded` names the CONDUCTOR's board in its own `slot` field, while the
board's own copy of it lands in the conductor's unit. So resolving the header for the
worker's copy would advance the worker's own board -- which nothing reads. The emitter holds the entry, so it reads the board there; an empty
board means the header names it, which is true of every type that carries none.

With the runtime fabric on, the folder takes the slot a unit's header names, and the units
that slot has, from the slot index once a listing has proved that header
(`fabric_store_units.listed_unit`). It reads the header, and lists the root, only for a
unit no listing has seen yet. A header is written once, so the index's answer stands for
as long as the unit does, and the next listing drops the row of a unit that is gone.

**The wake carries the HOME too.** `note_commit` records the data home the committing
thread resolved (`data_home()`, a memo hit right after the append; a wake whose home
cannot be resolved carries none, and the worker folds it under the home its own thread
resolves), the coalesced key leads with it,
and `_fold_coalesced` folds each home's share through `config.paths.run_with_data_home`.
So nothing the fold calls reads `KIROCREW_HOME` on the worker's thread, which a test body
that clears the variable would otherwise send to the default home (#41332). A cold cell's
background prime (`slot_prime.schedule`) folds under the home its key names, pinned on the
prime thread the same way. The pin is per thread: a bus subscriber called on the fold
thread reads the wake's home, and work it schedules on a loop runs on the loop's thread,
which the pin does not reach. The home rides each wake rather than the thread because the
worker outlives any one caller. A real gateway has one home, so a batch is one pass.

**The wake is enqueued AFTER the causal order is recorded.** Both eager entry types are
folded over units ordered by a record the emitter writes beside the append
(`note_work_unit_recorded`, `note_panel_unit_recorded`), and the fold reads that order to
decide which unit applies last. A wake enqueued first can be folded on the other thread
while this unit is still unordered -- and the `panel` fold takes the newest entry whole, so
it would serve a retired session's panel as the current one.

**A full queue DROPS and counts (`dropped_wakes`), and never waits.** Same posture the
emitter takes about its own buffer: a slow consumer must cost currency, not turn
latency. Dropping is safe because the fold is not the record -- the log is -- so a
dropped wake leaves the memo behind the file and the next READ carries it forward,
which is the lazy behaviour.

**The worker runs the read path, not a second folding path.** It calls
`read_slot_projection`, which is what the dashboard route calls: the rules about
continuing a warm cell -- a changed unit list, a recreated unit, an earlier unit that
grew, a rewritten prefix -- are stated once, and a rule missing from a copy here would
be a wrong record rather than a slow one. A batch is coalesced first, newest wake per
(unit, board, type), because a turn writes several entries and folding per wake would pay
the same continuation repeatedly to reach the value the last one reaches. Keyed by the
BOARD and not by the unit: one unit can append to two boards -- a worker bound to two
conductors -- and collapsing those onto the unit would fold one and drop the other. Keyed
by the TYPE too, because the type decides which slot folds a wake moves: a `ledger/recorded`
followed by a `panel/published` would otherwise keep only the panel's wake and leave the
ledger fold stale. A unit writes a fixed vocabulary, so the batch stays bounded.

**One pass per (slot, fold) at a time.** `fold_slot_warm` holds a per-key lock for its
whole body, and the reason is a race eager folding makes possible rather than a tidiness rule.
Two warm passes on one key SHARE the cell: the continuation drives `memo.registry`, and
`_slot_checkpoint` then reads that live cell and pairs it with the CALLER's own `reached`.
So a pass whose stream ended earlier could return the other pass's newer state labelled
with its own older seq -- and `seq` is what a reader truncates against, so the value is
newer than the number describing it. The kernel's watermark repairs the cell on a later
read; nothing repairs a value already returned.

Two readers on one slot is the NORMAL mode here, because the append-driven wake folds the
same board a dashboard poll is reading -- which is what eager folding is for. The lock is
held across the pass rather than around the drive, because the state and the seq are read
at different moments and it is their PAIRING that has to be atomic. A caller that
waits is waiting for a fold it would otherwise have duplicated, and finds the cell warm
when it arrives. `test_two_concurrent_folds_never_pair_one_passs_seq_with_anothers_state`
forces the interleaving rather than racing for it, and reports the mismatch as "3 items at
seq 2" when the lock is removed.

**A closed session seals, then drops, its slot's memos.** `session/closed` wakes the worker
like any other type. For each eager slot fold it first calls `seal_slot_fold`, which
brings a held cell up to the log and writes its savepoint whatever the advance (a closed
unit will not earn the usual threshold again), then `forget_slot_folds(slot=...)`: a unit
that will never append again has no value being held warm for it. The next read of that
slot, after a restart or a reopen in a new unit, resumes from that savepoint. A slot with
no held cell is not sealed, so the worker never folds cold here.

**The warm slot memos are bounded by RESIDENT BYTES, and each cell is charged what it
retains.** `slot_fold_cache_bytes()` is the one ceiling for every slot cell together,
across every data home, slot and fold. It defaults to 256 MiB and an operator lowers it
with `KIROCREW_SLOT_FOLD_CACHE_BYTES`; an unparseable or non-positive value leaves the
default standing, because a typo'd ceiling must not silently cost every read a cold fold.

A cell is charged `(rows + 1) x` its fold's ROW cost, where `rows` is the fold's own
`count_rows` over the state -- every container it keeps, INCLUDING a list nested inside
each item -- and the `+ 1` covers the flat header fields. Per row and not per cell,
because two of the three folds nest a capped list inside each capped item, so a cell's
cap-state is the PRODUCT of two caps and no figure measured once per cell bounds it.

The row cost is the marginal bytes of one more row of the fold's WIDEST kind, with every
free-text field at the clamp the fold applies, weighed as
`len(json.dumps(state, ensure_ascii=False).encode("utf-8"))`. The text is 4-byte UTF-8
characters, because the clamps count characters and an ASCII row is a quarter of the
bytes the same clamp admits. One exception. `panel` is driven in ASCII: its row
is one entry's document kept whole, the entry's byte cap binds, and an entry stores a
non-ASCII character in more bytes than the state does.

| fold | bytes per row | widest row | cap-state rows | cap-state charge |
|---|---|---|---|---|
| `panel` | 52,000 | an owner's published document, filling one entry (51,655 measured) | `PANEL_OWNER_LIMIT` x `PANEL_HISTORY_LIMIT` | 10.1 MiB |
| `ledger` | 16,100 | a tried row, two fields at `LEDGER_TEXT_LIMIT` (16,065 measured) | flat | 2.8 MiB |
| `work` | 2,705 | an item with title, summary and decision at their clamps | `WORK_ITEM_LIMIT` x `WORK_EVENT_LIMIT`, plus each item's `acceptance` and `artifacts` at 64 KiB | 165.6 MiB |

The other slot folds carry measured row costs in the same table
(`_SLOT_FOLD_ROW_BYTES`, `crew_log/projection_budget.py`): `agentic` 8,400, `mistakes`
1,100, `workstreams` 1,150, `goal` 1,700, `waiting` 11,000, `objects` 9,200, `custom`
8,900, `workers` 2,100 and `worker` 7,700 bytes per row. A fold with no figure is charged
`_UNMEASURED_ROW_BYTES` (64 KiB, `MAX_ENTRY_BYTES`) a row, and the tree fold's figure
lives apart in `_TREE_FOLD_ROW_BYTES` because it has no warm cell.

The `work` row is the fold's own ceiling, not what a board the store admits reaches. The
fold forgets a closed item once `WORK_CLOSED_WINDOW` (32) newer closed items sit behind
it, keeping only its id (`WORK_TOMBSTONE_LIMIT`, 4,096 ids) and its closing state in
`forgotten`, so a board folds to its open items (at most 32) plus that window: 64 items,
about a quarter of the ceiling, however many items it ever created
([rfc-work-fold-forget-closed](../../request-for-change/rfc-work-fold-forget-closed.md)).

A fold may also keep a value WHOLE, with no clamp of its own. `work` keeps three: an
item's `acceptance` (the one field the store does not cap), its `artifacts` map, and each
parked entry. A row cost cannot bound those, so each one present is charged
`MAX_ENTRY_BYTES` (64 KiB), the entry that carried it (`_Fold.count_opaque`). That is
counting, not serializing. A board holding the full parked set (256 x 64 entries) is
charged about 1 GiB, over the ceiling, so it is skipped on wake.

With the runtime fabric on, a `work` board's slot cell runs the same fold on a state that
shares every item an entry leaves alone with the state before it
(`crew_log/work_board_fabric.py`): an entry copies the one item it names. Each whole-kept
value is charged by its own serialized size, and the state carries both totals its charge
is made of, so a report on a board of thousands costs what it costs on a board of ten.

With the runtime fabric on, a state is rendered once per publish. A pass that continues a
cell renders each state it moved, so that one no reader can render is refused before the
cell is stored, and the folder publishes that same render
(`projection/checked_view_fabric.py`). Only the folding thread keeps a render, only until
the publish that follows, and it goes to one reader: everyone else renders their own, so
no two readers share a value.

One figure per fold covers its widest row kind, so a `work` event row is charged as a
whole item. That over-charges every cell but one made of full items, which is the safe
direction: the table then holds fewer cells than its bytes allow, never more.
`test_every_slot_folds_row_cost_is_derived_from_its_own_rows` re-derives each and
also checks that a driven cell weighs no more than it is charged, so a clamp raised
without re-measuring fails CI.

A count ceiling cannot bound the resident total. A ceiling of 64 cells treats cells as
comparable, and they are not: a `panel` cell is a few hundred KiB and a `work` board
holding its full parked set about 1 GiB, so a cell-count ceiling would price a resident
total across orders of magnitude. Eager folding makes the high end reachable,
because the worker stores a cell for every board this process WRITES. A single figure
per fold measured at its caps would miss the nested lists.

Counting is affordable where weighing is not: the count is a handful of `len` calls and
one pass over the items, bounded by the fold's own item cap, where serializing a
1 GiB state on every store would cost more than the fold that produced it. And it is
still an upper bound, because each row's own text is clamped by the fold.

**A cell that cannot fit the whole ceiling is not stored.** A `work` board holding its
full parked set is charged more than the default ceiling, and both alternatives are
worse: parking it would hold about 1 GiB until the next store, and evicting everything
else first would empty the table for one cell that still does not fit. So it is refused, the read still answers,
and that slot folds cold next time -- time, never an answer. An operator's answer to a
deployment that needs it warm is a higher ceiling.

**And the eager worker stops advancing it.** A refused cell is logged at WARNING once and
recorded with its charge (`slot_fold_over_ceiling`), in a record bounded at
`OVERSIZE_SLOT_CELL_LIMIT` cells, least recently refused first (an evicted entry costs
one more fold, refused and recorded again). A later wake for that (slot, fold) is
skipped: folding a cell it cannot keep is a fold of every entry above that slot's
savepoint, thrown away, once per wake. The read path still folds it when asked, which is
the lazy behaviour. A pass that can store the cell -- a raised ceiling, a state that
shrank -- clears the record. At the declared caps and the default ceiling, every fold's
rows fit with room to spare; a `work` board holding its full parked set is the one cell
that lands here, because each parked entry is charged a whole entry.
Session cells are not skipped: a session fold's savepoint is per unit and its tail is one
file's, so a pass there costs less than a slot's does across the units it joins.

Below the worst case, eviction order does mean "whoever has the biggest board loses".
That is the POINT -- one 2 GiB cell should lose to four hundred small ones -- because
what is being bounded is resident bytes and not cell count.

**The warm SESSION memos have a ceiling of their own**, `session_fold_cache_bytes()`,
64 MiB by default, lowered with `KIROCREW_SESSION_FOLD_CACHE_BYTES`. A session cell is
charged its SERIALIZED size, summed over its ten folds and weighed only for the folds
a pass changed. That is affordable here for a reason the slot table does not have: a
session fold's state is flat and small, and the fold already copies it for every entry
that moves it (`copy_state`), so weighing it once per pass is the same order of work.
Measured with 1,200 turns over 150 distinct models and tool names, each name past its
clamp: `status` 633 bytes, `usage` 21,035, `timeline` 44,730, `tools` 20,641;
`approvals` and `subagents` are bounded by `OPEN_RETAIN_LIMIT` ids at `ID_LIMIT`, about
100 KB each. So 64 MiB keeps several hundred busy sessions warm. Eviction is least
recently advanced; a cell above the whole ceiling is served and not kept, as above; and
an evicted session resumes from its disk savepoint on its next wake.

Eviction order is least recently STORED OR ADVANCED, not least recently read: a read that
finds the cell already at the file's position returns it without storing, so it does not
move towards the back. A frequently-read cell can therefore be evicted and refold cold.
That is the price of not taking the guard on a read that had nothing to record. A cell that
IS stored again -- by a read that carried it forward, or by an eager fold -- moves to the
back, so the order tracks stores rather than arrival.

With the runtime fabric on, a store keeps each table's weight as a running total
(`crew_log/warm_weight_fabric.py`) instead of adding up every held cell. Cells enter a
table only through that store, so a table with as many cells as the last store left still
has the weight it left. One that lost cells since, to a closed session or a forgotten
slot, is added up once more.

More boards being WRITTEN at once than the budget's cells is the one regime where that
order stops helping: every eager fold stores a cell, each store evicts the cell furthest
from the back, and the next wake for the evicted board folds it cold. The worker degrades
to bounded churn -- one cold fold per wake, on one thread, at the cap -- and the queue's own
limit absorbs the rest by dropping wakes and counting them, which costs a reader a cold
fold and never an answer. So passing the budget makes eager folding stop paying without
making anything slower than the lazy path.

How many boards that is depends on what each board holds, which is the behaviour a
count ceiling could not express. A deployment whose boards are larger than the default
leaves room for raises `KIROCREW_SLOT_FOLD_CACHE_BYTES`, which is why the ceiling is a
variable rather than a constant.

The per-key fold locks are a second table, and what bounds it is the passes in flight: an
entry exists while some pass holds or waits for that key's lock, and the last holder to
leave drops it. Dropping one any earlier would hand the next caller a different lock object,
which serializes nothing.

**Unit discovery is a listing, not a walk.** A slot read has two halves -- finding which
units name this board, then folding them. For `work` and `workstreams` the first is the
board's own unit listing: no entry is parsed to find a worker, because a worker's report
and charges are written into the board's own log (see the `work` fold above).
`test_an_eager_advance_with_no_new_entry_reads_no_old_entry` pins that an idle advance of
either fold walks no entry.

Which half dominates is measured, not assumed. On a board with four bound workers -- each
with its own message-heavy log -- and a message-heavy conductor log, 1,813 entries total:
a cold `read_slot_projection(slot, "work")` parses 2,422 entries, 609 of them discovery and
1,813 the fold. The warm read parses 609. So a warm cell saves 74% of a cold read's parse
work, and what remains is discovery, on every read.

The fold measurement is therefore taken at `fold_slot_warm` with the unit list handed in:
`test_a_fold_after_an_eager_fold_parses_no_entries` reads 0 entries parsed warm against 41
cold. Caching the unit list is a separate change and a harder one -- the resolved list
depends on each bound worker's own unit tuple, so a worker slot gaining a unit on a
session reset changes it while no conductor mark moves.

**What it does not warm: a slot this process never wrote to.** A cell exists because an
entry landed here, so a restart, or a dashboard reading a board another process writes,
still pays the cold fold once. The win is on the repeat read of a board this gateway is
writing, which is the case the dashboard timer is in while a fleet runs.

**A close does not close a turn.** A session cut off mid-turn writes
`session/closed` with no `turn/completed`, and the `status` fold leaves the open
turn standing. Clearing it would assert the turn finished when nothing recorded it
doing so, and would erase the one fact a reader wants from that log: this session
died with work in flight. A reader sees `closed_at` and the open turn together and
can tell exactly what happened. Only `turn/completed` closes a turn.


### 5.2 The push, and the revision that makes it orderable

**An advanced fold is published on the crew-log bus with its value.** The worker
publishes `FoldAdvanced(scope, key, fold, revision, value, seq)` on `crew_log.bus` --
`scope` is `slot` or `session`, `key` the slot or the unit -- once per coalesced batch
per fold it moved. The session tree publishes `TREE_ADVANCED` (no value) on every tree change and when its
seed lands (section 6). The bus fans out synchronously on the worker's own thread, in
registration order, logs and skips a subscriber that raises, and retains nothing: an
event with no subscriber is dropped, which is safe for the same reason a dropped wake is.
The dashboard's `CrewLogPublisher` subscribes once per process, at the one place the
dashboard state exists, so the crew log names no dashboard symbol. The conductor
pull-forward (`conductor_wake`) is a second subscriber: it holds one keyed
`(slot, <board>, work)` `FOLD_ADVANCED` subscription per board with an active work-ledger
loop, joined with `baseline=True`, kept in step with the loop table (`install`,
`sync_subscriptions`) and disposed when the loop ends or the service stops. On a board's event it diffs each item's `last_report_at` against the
board it last saw and pulls the conductor's armed work-ledger loop forward for an item
that moved AND whose status is in `work_vocab.wake_statuses` (`done`, `blocked`,
`question`, and `reply` while `work_ledger.remote_dispatch` is on) -- the event's `key` is the conductor's board, so it reads no binding, and a
`progress` report advances the board without buying a tick the conductor's own gate
would answer quiet. The first waking report arms the tick one batch window ahead
(`conductor_wake.DEFAULT_WAKE_BATCH_SECS`) so reports that land together share one
turn; a report from the only open item bound to a worker arms it at once, since no
second report can join it. Which items those are is read off the same rendered board
(`state`, `worker_session_key`), so the subscriber still reads no store. It is the only wake: a worker's slot closing and a worker's turn
ending reach none, and a crashed worker is surfaced by the item's `stale` / `orphaned`
flags on the loop's scheduled tick.
A conductor turn that ends inside the batch window keeps the pushed tick, armed or already
reading the ledger, and one that a person's message or a settings update retired before it
delivered (`_cancel_timer(owe_push=...)`, on an active loop only) is owed as a boot replay
is (`_boot_replays`) and runs at the next arm rather than at the patrol's deadline; a
replacing arm owes nothing. A pause, a removal or the service stopping drops
the owed tick, so a revive starts a fresh countdown.
Other subscribers take the same door: the dynamic dashboard's data channel
(`dashboard_feed.DashboardFeed`, one `baseline=True` subscription per manifest cell), the
crew page's followed `work` boards (`dashboard/crew_work.py`; the conductor row's `crew_work`
`slot_patch` is coalesced in `CrewLogPublisher._schedule_crew_work`, one per row per
`CREW_WORK_COALESCE_SECONDS` (1 s) with the summary read at the window's end, so its rate
does not grow with the worker report rate; that window holds only with the runtime fabric
on, and off, as on main, each move sends the row its patch at once), the code channel's board
watcher (`slack/code_channels/board`), and the OTel export
(`metrics/crew_log_export.py`, every `session`-scoped `FOLD_ADVANCED`).

**Subscribing: keys, disposers and a baseline.** `subscribe(kind, callback, *, scope=,
key=, fold=, baseline=False)` returns a disposer. Calling it removes the subscription; a
second call does nothing, and calling it from inside the callback is safe, because no
registry lock is held while a callback runs and a publish skips a subscriber disposed
after it was collected. The filters are the index: subscribers are stored by
(kind, scope, key, fold) with `None` as a wildcard, so a publish looks up the at most
eight buckets its event can match and never walks a subscriber keyed to another cell.
An unfiltered subscription receives every event of its kind, which is how the WS
exporter takes `TREE_ADVANCED`.

`baseline=True` (with all three filters set) is for a consumer that joins after a fold
already advanced. The subscription is registered FIRST, then the current value is read
through the same read path a route serves (`read_slot_projection` or `read_projection`),
delivered as a `FoldAdvanced`, and from then on only events with a HIGHER revision reach
it -- the client rule, applied once in the bus. Events published during the read are
held and replayed through that floor, so the join loses nothing and repeats nothing.
The read runs on the subscriber's own thread: never the append path and never the fold
worker, so a caller on an event loop calls it through `asyncio.to_thread`. A read that
raises removes the subscription and propagates.

A slot baseline NEVER folds cold. It reads with `read_slot_projection(..., cold=False)`,
which continues a warm cell or resumes a savepoint (O(entries since the
savepoint)) and raises `SlotFoldNotReady` where it would otherwise stream every unit of
the slot. The subscriber then gets no baseline -- the same shape as a fold with no
revision yet -- and `crew_log/slot_prime.py` schedules one background prime for that
(home, slot, fold): one worker thread, one fold per cell at a time however many
subscribers and wakes ask, published on the bus as an ordinary `FoldAdvanced` when it
ends. A subscriber registered before that publish receives it through the hold-and-replay
above; one registered after reads the now-warm cell. A prime that cannot be queued is
logged and forgotten, so the next request asks again. A failed prime is logged; the next
request retries once, and after two failures in a row the cell waits 60 s before another
attempt. The eager worker's `_advance` takes the same path, so a cold cell never stalls
the fold worker either, and `eager.drain` (the shutdown barrier) also waits for primes.

When a prime starts, it also takes every other cell of the same slot that is queued
behind it and folds them over one shared walk (`projection_slot_share.prime_slot_projections`):
the cold cells read every unit once, and the cells resumed from a savepoint beside the
newest unit read that unit's tail once, from the lowest savepoint. Each cell is then built by its
own pass's steps, so its state, savepoint and watermark are the per-cell pass's. A
cell whose lock another pass holds is left out (the lock is tried, never waited for). A
cell that is warm, resumed beside an older unit, or alone in its group takes its own
pass, and its lock is released before the walk. Every cell the walk holds is marked cold
while held, so a `cold=False` read of it answers "not ready" at once. If the shared walk
raises, nothing is installed and each cell folds alone. While the backfill child is
usable (the gateway default), the resumed cells share that walk in the gateway, and the
cells still cold after it go to ONE child together (`slot_backfill_child.backfill_group`),
which folds them over one walk and stages a savepoint for each. A cell is handed to a
shared child once per prime run; a cell whose file that child did not stage takes its own
child, as a lone cold cell does.

Siblings are queued in time for this because one reader's subscriptions are scheduled as
one batch: `DashboardFeed.subscribe` runs its baseline subscriptions inside
`slot_prime.batched()`, which marks each cold cell running at once and submits the primes
only when the block ends. Without it the prime thread started the first cell while the page
was still subscribing the rest, so a page binding `work`, `workstreams` and `agentic` paid
three walks (and, in the gateway, two children and a third cold fold on the request thread).
`member_dashboard.read_fields` subscribes the `agentic` fold with the rest when the page has
agentic fields, so it is primed in the same batch.

The dashboard's `CrewLogPublisher` holds `FOLD_ADVANCED` scoped to `session`, an
unfiltered `TREE_ADVANCED`, and its slot subscriptions (`sync_slot_subscriptions`): one
`FOLD_ADVANCED` scoped to `slot` with no key while any open owner tab does not route by
watch set, otherwise one keyed `(board, work)` subscription per watched board, added
before the old ones are removed. It keeps their disposers so a second install in one
process swaps them instead of doubling them. The conductor wake subscribes the same way, keyed to its board with a
baseline: [`rfc-crew-log-wake`, amendment 2026-10-02](../../request-for-change/rfc-crew-log-wake.md)
records the decision that the eager folder only folds and publishes, and consumers
subscribe.

With the runtime fabric on, the publisher holds no slot subscription while no owner tab is
open, because a pushed board would reach nobody; every other subscriber keeps its own. The
folder then skips each slot cell nobody subscribes to, as it does beside tabs that route by
watch set. A tab that opens is subscribed as above and reads each fold from where it
stands.

While no open tab watches a board, the folder folds some of the cells nobody subscribes to
all the same, for a later reader and for the next process
(`crew_log/unwatched_folds_fabric.py`; beside a tab that watches one, such a cell is left to
its reader):

- with nothing to go on from, at the first entry that moves it. A first fold reads the
  whole log, and a gateway starts a child process for it once the log has
  `checkpoint.MIN_ADVANCE_ENTRIES` records. `workstreams` and a worker's own cell, which
  every session's opener moves, wait in a session that another one created, so a short one
  costs neither: no entry folds them before the slot's one log has K/2 records
  (`read_budget.K`), any entry does from there to K, and one that moves them after that. A
  closer, which drops the slot's boards, does not ask for `workstreams`. A chat nobody
  created does not wait. A Bot's own chat is one, and its Credits used line and its Usage
  card answer `pending` when nothing is held;
- held, at an entry that moves it once its next savepoint is due, so such entries leave
  fewer than K records of one log to go through, and at the first one in every later log of
  the slot, so what a reader decodes does not grow with the logs the slot has had.

Entries that do not move a held cell are its next reader's to go through, as with a tab
open.

A worker's own cell is folded for itself, never through its creator's `workers` board. One
cold part makes that whole board cold, and a cold `workers` goes to a child process by the
length of the creator's log.

**The `work` fold also publishes a delta.**
[`rfc-fold-delta-push`](../../request-for-change/rfc-fold-delta-push.md) section 4
splits the work. A `work` `FoldAdvanced` carries `kind` (`delta` or `snapshot_needed`),
`base_revision` and `delta`, and `value=None`: the whole render does not ride on the
event. A receiver rebuilds it with `fold_delta.value_after` on the value it holds, with
`eager.published_value` / `eager.try_published_value` (the render recorded for that
exact revision, inside or right after the publish), or with a snapshot read
(`conductor_wake._read_board`, `DashboardFeed._resync_soon`). The delta
base is a RENDER DIFF: eager holds the last published render per board (at most 64,
narrowed to the boards delta-capable tabs watch while the dashboard exporter runs) and `fold_delta.diff_work` compares the new
render with it item by item. The fold step and the memo cell are untouched. With no
base held, or a revision that does not rise, the event is `snapshot_needed`.
`fold_delta.apply_work` is the one apply rule; `website/src/hooks/websocket/workDelta.ts`
is its TypeScript twin, and both run `website/src/test/fixtures/work-delta-cases.json`.
`eager.read_labelled` labels a snapshot with the base its next delta applies on: it
folds OUTSIDE `_published_lock`, then compares the value's revision with the recorded
base under the lock. The receivers on this path are the bus (each keyed subscriber
gets a delta only on the revision it took last; any other is relabelled
`snapshot_needed`), `conductor_wake` (restamps only the items a delta changed), the WS
exporter (a `slot_fold` frame to a tab that declared `fold_delta.2` and watches the
board, instead of its `slot_projection` frame; every other tab gets the whole value from
`eager.published_value`, serialized only when such a tab is a target), `DashboardFeed`
(applies the delta on its cell, else takes the recorded render, else re-reads on its
own thread), the browser, and the REST board read (`published_revision`). Change marks
in the fold step and the memo cell in place of the held render (RFC section 2.1) are
not built; eager still renders the board once per publish to diff it.

**Why that needed a revision, and why `seq` could not be it.** A slot fold's `last_seq` is
the NEWEST unit's own seq by contract, and conductor units are folded before worker units.
So a conductor-side change on a board with any worker bound leaves that number unmoved, and
adding a unit to a board can move the folded value while moving the seq DOWN -- a fresh unit
starts at 1. A client ordering frames by seq discards the newer value in both cases, so
a push needs a number the read path and the frame share.

**The contract.** For a session fold it is `fold_session_warm(unit)`, which returns the
bundle, each fold's revision and the folds it minted for, inside the session's own lock.
For a slot fold, `fold_slot_warm_revised(name, units, slot=...)` returns the checkpoint
AND the revision of the cell it answered from, inside the pass's own lock -- two returns
rather than a second lookup, because a frame carrying a newer revision beside an older
value makes the client discard the newer value when it arrives, which is the one failure
the revision exists to prevent. `read_slot_projection` carries it onto `Projection.revision`.
Three properties:

- **Minted, never derived.** One process-wide counter (`_next_slot_revision`), guarded by
  `_slot_memo_guard`, strictly increasing for every key at once -- so it is monotonic per
  key as a consequence rather than as a thing to maintain. It is never read off a seq, a
  time or a file, because every one of those repeats or steps backwards across the three
  rollover cases a continuation already has to handle: a new unit, a unit recreated under
  the same id, a rewritten prefix.
- **Per key and not per key.** A per-key counter would have to live in the memo table, and
  that table is evicted -- an evicted key's next cell would restart at 1 and a client
  holding the earlier number would discard every value after it. One shared counter costs
  nothing to evict.
- **A cell that folded nothing keeps its number.** A read that finds the cell already at
  the file's position returns it unchanged, so an idle board produces no new revision and
  therefore no frame. Minting on every read would push the same value to every client on
  every dashboard poll -- the cost eager folding removes from the read, re-added on the
  socket.

**A revision orders frames within ONE gateway process**, and is not comparable across
processes: a restarted gateway numbers from 1 again, below every number a tab kept. So
every (re)connect re-bases the tab. It clears its own ledger when the socket opens
(`resetSlotProjectionRevisions`) and re-reads the crew-log panel once, so the session
folds' cached revisions come from the process now serving. The counter is not
persisted, because nothing outside one process orders by it.

**The slot frame.** One kind, `slot_projection`, in two shapes. `{slot}` alone is the
growth signal and means "re-read this slot". `{slot, fold, revision, value}` is what
an eager advance of the `work` fold sends. Every other slot fold's advance is sent as
`{slot, fold, revision}` with no value: the client caches only `work` by fold, so it
would drop any other value and re-read the board either way, and a frame with no value
takes that same path as the growth signal. A `work` frame for a tab that does not apply
deltas carries the render recorded for that revision; when none is recorded (an older or
repeated revision) the frame is bare `{slot, fold, revision}` and the tab re-reads the
board. On the bus, every fold but `work` keeps its whole value; a `work` event carries
none (above). For a valued frame the client keeps the
highest revision per (slot, fold), discards anything lower OR equal, and seeds its own
cache from the value -- so the read is removed
rather than made cheaper. The seed never moves a cached value backwards: a REST read
records no revision in the client's frame ledger, so a delayed frame can pass that
ledger and still be older than what the cache holds, and then the held value stays --
the check is against the CACHED value, which is the only thing that knows. A fold the
client caches under no key of its own falls through to the invalidate path, so its
reader still learns the board moved.

**A dropped push is safe**, which is the property the dropped WAKE already had and the one
this must not spend. A listener that raises, a closed loop, a client that reconnects: each
leaves the memo ahead of the client, and the next lazy read serves the current value. The
push is currency, never the record. For a SLOT fold a `session/closed` publishes nothing,
because it DROPS a cell -- a frame carrying the pre-drop value would say the board changed
to what the client already holds, and one carrying an empty value would claim the record is
empty. For a SESSION fold it publishes the closing value first, because those folds read it.

**THE REVISION ORDERS FRAMES AND NEVER READS.** The client keeps the highest revision
per (slot, fold) that a FRAME actually delivered to it, and drops a frame at or below
it. A REST response is applied whatever revision it carries: the newest read always
wins. The reason is what the two failures cost. A read gated against a revision the
socket announced can refuse the server's own current answer, and then nothing is left
to correct the board -- a panel showing 4 items against a ledger of 5 stays there, and
a client that can be stuck indefinitely is not acceptable. A board that is briefly
behind is: the reader notices, and the panel's own pull re-reads. So the dashboard's
work board also PULLS on a clock (`WORK_BOARD_PULL_MS`, the same cadence the Crew Board
page re-reads the same board at), and the push is the fast path rather than the only
channel. A socket that opens is still sent `slot_projection/subscribed`,
`{revisions: {slot: {fold: revision}}}`: the newest revision this process has published
per cell, carrying no values. The client acts on none of it -- a revision it has not
received the value for is not something it may judge a read or a frame by -- and its
catch-up comes from the reconnect's own invalidate of the whole `command-center` prefix
plus the pull.

Nothing is added to the append path: the event is built on the worker thread, and
`on_fold_advanced` hands it to the loop that owns the sockets exactly as `notify` does.
A slot value is not coalesced a second time -- the worker already folds each (slot,
fold) once per batch. A session value is, for the reason section 5 gives.


## 6. The session tree -- the one fold across logs

Every fold above reads its own unit's file and nothing else (FR-4). Two readers
look across logs for the PARENT edge, and they read the SAME recorded edge for
different questions: the session tree here, and the dispatch fence in section 4.
The `session_create` edge is recorded on the CHILD (`crew-log-core.md` section 5),
so "which session opened which" is not in any one log. A SECOND edge, on a
different axis, is recorded on the same entry and walked by the same module --
subsection 6.1.

The tree (`crew_log/session_tree.py`) folds EVERY log and keys the result by
SLOT, because it answers "what does the whole tree look like" for a display, and
the live row a child nests under is the slot's -- a slot outlives its ACP
session. The fence (`crew_log/read.py`, `dispatch_view`) keys on SLOT for the
same reason, and folds with the same `session_tree.fold_tree` over the head
records only (no adoption, release or spawn decisions), adding only the
unit-to-slot map a read needs, because a request names a unit while the lineage
is recorded between slots. Its records come from one of two places. The fast path
folds the in-memory session tree projection's records once per projection state
and serves later requests from that fold while the projection hands out the same
`nodes` object. A request that finds the projection unseeded seeds it first
(`ensure_seeded`, idempotent), so the store is scanned once per process rather than
once per request. Before a grant from the cached fold, the named unit and every held
record citing the creator its slot chain was placed under are re-read by name and
must still read cleanly with the same slot and creator; otherwise the request takes
the scan, so a held record whose bytes are gone (a checkpoint written before a partial
removal) cannot grant. The fast path is taken only when the projection is seeded for this
store, not a failed seed's stand-in (`seed_given_up`), and COMPLETE (no head fault at seed,
nothing past the cap, no open decision or spawn re-read fault in `_fault_sids`;
a later clean re-read of the unit clears its fault and a forgotten or evicted unit
takes its fault with it); and only when every unit the request names is held, or
has no log on disk (one by-name probe each), and no held named unit's creator chain
cites a slot the projection holds no log for. Anything else takes the
`SessionTree.reading` scan, so the scan's own answer and `incomplete` flag decide.
The scoped listing (`list_session_units`) always takes the scan: it walks the root
anyway, and the projection may lack a child log another process wrote. So the two readers share one fold and cannot disagree
about who dispatched whom -- a sid-keyed walk could not, since a
restart gives a tab a new session id and the recorded `parent.sid` then named a
unit the re-attached creator no longer writes to. `sid` stays on the entry as the
audit citation for which log held the creating call, which is what the module
docstring means by a reader of the logs themselves; neither reader keys on it.

The tree is a different kind of thing from a fold in the sections above on purpose.
It is a fold over the collection, the shape dsh's `flattenLineage` takes over its
per-session `parentSession` header field: the record lives on the child, the tree is
a pure function over all the records, and an orphan or a cycle degrades to root
rather than to an error.

**What is read.** For every unit directory under the session root
(`store.unit_dirs`), the HEADER and the FIRST ENTRY of the oldest surviving
segment (`store.oldest_segment`, `store.read_head`) -- one bounded read per log
however long the session ran. That is enough for the `session/opened` edge: the emitter
writes `parent` from a process-local mint witness, or, for a restored slot whose seeded
fold and restored `_created_by` agree, re-cites the same creator on every new log, so the
entry that created a log carries the parent whenever any entry does. A unit is refused the way
`unit_header_slot` refuses one -- a linked entry, a non-session header, a header
whose id does not fold back to its directory name -- and a header with no entry
behind it yet (the create landed, the announce has not) yields nothing and is
read again next scan rather than cached.

**The fold** (`fold_tree`, pure; input order does not matter):

| Case | Node |
|---|---|
| no record of the slot carries `parent` | root, `parent: None` |
| some record carries `parent` and a log with that slot exists | the edge is followed: the child nests under the creator |
| the cited slot has no log of its own (orphan) | root; `parent` kept as the citation |
| the edges close a cycle, or a slot cites itself | every member is marked `cycle: True` and nests nowhere; a slot hanging off a member keeps its edge to it |
| two records of one slot disagree | the OLDEST log's word stands, ordered by `log_rank_of` (durable succession) rather than `createdAt`; a `session/adopted` or `session/released` decision overrides the creating citation; a slot that carries a `parent` at all is one `session_create` minted (`chat-<N>-<ts>`: a monotonic counter plus the unix second, the counter reseeded past every restored key at boot), so such a key is never a dead session's recycled one, and the oldest word is the creation's own |
| a record with no slot in its header | dropped -- it has no place in a slot-keyed tree |

A record without `parent` never retracts one: a slot whose later logs were opened
without a `parent` folds to the parent its earlier log recorded. Only
`session/released` retracts an edge. A `session/spawned` on a CREATOR's log fills a
child's creating edge only when none of the child's own records names a parent, and
gives a child with no log yet a node of its own, so a restart between `session_create`
and the child's first turn keeps the child under its creator.

A creator unit contributes at most `SPAWNED_PER_UNIT_CAP` spare spawns (children whose
own record names a parent: the fold and `created()` answer for them without the spawn),
and every load-bearing one (a child with no log, or one whose logs name no parent), the
only source of that child's edge, whatever their number (`store_retention.SpawnWindow`).
So a conductor that dispatched more workers than the per-unit cap before they ran keeps
every one of them under it across a restart, as the running gateway did. That is the
rule with the runtime fabric on. With it off the read is main's (`SpawnWindow.add`): it
holds the newest `SPAWNED_PER_UNIT_CAP` spawns of every child whatever *parented* says,
`hit_cap` is set when one is evicted, and `cut` when an evicted child is not in
*parented*; `TREE_UNIT_CAP` plays no part. A cut read makes the reading `incomplete`,
and a capped replay is not cached as the unit's whole answer. With it on, the read holds
at most `TREE_UNIT_CAP` load-bearing spawns of a unit, the most the projection keeps:
past it the oldest goes and the read is `cut` (100,000 of them: about 6 MiB and 3.7 s,
measured). The projection then holds at most `TREE_UNIT_CAP` spawns in all
(`_evict_spawned_to_cap_locked`), spare ones first; with the runtime fabric off it is
main's: oldest first by `(at, slot, sid)` whoever the child is, and any eviction marks the
reading `incomplete` and sets `over_cap`. That total cap is shared: past it one
creator's children that never ran push out another creator's oldest ones, which then lose
their creator, on a running gateway and now after a restart too. Only dropping a
load-bearing spawn, by the read's `cut` or by that eviction, marks the reading
`incomplete` and sets `over_cap` (the dashboard's `lineage_over_cap`), and then
`spawns_only` says that is its only cause. It hides logless children the fold then holds no node for, and a
logless child can be a parent (a handoff can name a receiver that never ran), so
`_slot_tree_parent` (adopt, release, handoff) answers only for a chain whose start
slots and every parent up them are nodes, and refuses the rest; every other reader
keeps reading `incomplete`. A spare spawn the held set dropped (the total cap, a
capped seed read, a capped re-read) is remembered until the next seed, and
forgetting a record that names a parent then marks the spawns hidden
(`TreeReading.spawns_hidden`): the whole read would cite that child from the spawn
still on its creator's log. That mark is not `incomplete`, so depth, the roots gauge
and the session roster keep answering; only `_slot_tree_parent` reads it, and sends
the answer down the same chain check `spawns_only` does. A conductor
unit is never aged out while it lives, so the cap is met by what it keeps, not by
waiting for retention. The tree is keyed by slot and reads `parent.slot` only:
`parent.sid` on the entry is the creator's ACP session id at the moment of
creation, an audit citation for a reader of the logs themselves (`crew-log-core.md`
section 5), and a slot outlives its ACP session, so it is not what a live row
nests on. No reader keys on it.

**The cache, and its bound.** `SessionTree` keeps one head per unit directory,
validated per scan against the segment path and its `(st_dev, st_ino)`. No mtime:
the store never rewrites a written line, so the two lines a scan reads are
immutable for as long as the segment exists, and an mtime key would re-read a live
session's log on every append. An untouched unit costs one `stat`; a segment that
is gone (retention, removal) or replaced (a new inode under the same name) is
re-read; a unit that yields nothing is dropped from the cache. A read that fails
outright (an `OSError` after the `stat` succeeded: a moment's I/O fault, or a unit
retention removed between the two calls) is no verdict on the bytes, so nothing is
cached for it: the next scan reads the unit again, or finds it gone and evicts it.
A cached failure would hide that session's creator until the segment rolled or
the process restarted.

A scan ADMITS at most `TREE_UNIT_CAP` (4096) units, and the cap cuts EVERY loop
of the scan, not only what it retains: the live sessions' logs are probed first
(the sampler names them by ACP session id, `store.unit_dir_for`, one `stat`
each, through `islice(preferred, cap)` so absent ids cost no more than the cap
in probes); the store's listing (`store.unit_dirs`, in the directory's own
order, excluding what is already admitted) fills the rest of the cap and stops
one candidate past it; the cache holds one head per admitted unit; and every
string a head retains is bounded at admission (`MAX_ACP_SESSION_ID_LEN` for the
id, `MAX_SHORT_STRING` for the slot keys; an oversize value refuses the unit
rather than truncating to a key that matches nothing). What lies past the cap is
neither walked, read, cached nor counted -- counting it would mean walking the
population, which is the cost the bound refuses -- and THAT something lies past
it lands in `SessionTree.over_cap`, reported on every payload as
`totals.lineage_over_cap` beside `totals.lineage_cap` (the constant, so the
page can say "4,096+"). The Sessions table's footer shows that as an ordinary
stat, "Stored session logs", not in the page's warn colour, only while it is
true: it removes no row from the page, so it is information about the store, and
its label names logs on disk because the strip already counts sessions, task
sessions and session procs, and a fifth "session" figure would read as a fifth
live count. Its hint names the cap itself ("more than 4,096 exist", the value
interpolated from `totals.lineage_cap`), since the bubble opens away from the
stat it explains, and leads with what it means (old logs are piling up), says
what it can cost the page (below), names where its remedy is typed ("in a
terminal run:"),
and what to do (the `kirocrew config set` command for the retention setting,
named as the one switch that also expires the transcripts the Archive page
lists, since `store.sweep_expired` runs off the same value), stating no default,
since the default lives in `config/sections_session.py` and prose restating it would go
stale silently. Because the live logs go first, what the cap leaves unread is
closed sessions' logs, and a live row nests on one of those in exactly one
case: a slot that outlived a gateway restart, whose current log was opened
without a `parent` because the creator could not be re-cited, and whose creator is
named only by its older, closed log -- a unit that competes in directory order like any other and
can fall past the cap. Such a row folds as a root while the store is over the
cap, which is why the hint says a session restarted since it was opened may show
as top-level instead of under its opener, rather than that nothing on the page is
affected. The hint also says what the retention command removes and keeps, since
a reader who fears losing transcripts will not run it: only closed sessions' logs
and the old saved transcripts (the rotated archives) older than the days set go; running sessions
and anything newer stay (`store.sweep_expired` removes only a unit whose close is
terminal; `history._cleanup_old_archives` deletes only rotated archive files). The
Storage screen's age sweep is not the remedy for this pile: it moves transcripts
and kiro-cli replay logs to the Trash and never touches a crew-log unit, so a hint
that sent the reader there would promise a shrink that does not happen. Every
other live row folds, over the cap or not -- with one bound: the preferred set
is capped too, so a gateway running more live logged sessions than the cap
loses lineage on the rows past it. A unit that fell past the cap because the
population changed is evicted like a removed one. What a poll costs at the cap,
measured on a local disk with 4,096 units: the cold first scan (one root
listing, one listing and one head read per unit) took 376 ms; a warm scan (the
root listing, one listing and one `stat` per unit, every head from the cache)
took 90-120 ms, and the fold on top of it is within that. The cold seed runs on the
executor beside the sampler's other filesystem work, once; a poll reads the resident
projection. The cap is far above any population retention leaves; a
store that reaches it usually has retention disabled, though a store with more
than that many unexpired logs reaches it too. `test_crew_log_session_tree.py` measures
the invariant rather than reading it off the code: a scan handed ten times the
cap in absent ids makes exactly the cap's worth of probes, a store three times
the cap is examined for cap + 1 candidates, and the cache never exceeds the cap.

**The live projection.** `crew_log/session_tree_projection.py` keeps the tree
resident (`SessionTreeProjection`), so a poll does not scan. The per-poll lineage read
of `GET /api/sessions/memory` is `ensure_seeded(live_sids)` then `nodes()`, an in-memory
read; the `SessionTree` scan above runs only as the cold seed when no checkpoint can be
used. The projection is checkpointed in `session-tree.json` under the store's
`projections` directory (`CHECKPOINT_VERSION` 6: edges, spawns, a per-unit mark, and a root binding; a
version or root mismatch discards the file and re-seeds). The mark is the `ResumePoint` the last boot's
`CrewLog.iter_from` walk of that unit reached, so a boot reads each unit through `iter_from`
from that point; a unit with no mark, or whose segments changed under it, is read in full. It is kept current by hooks
rather than by rescans: the emitter's `record_opened` on every `session/opened`, the
`session/adopted` / `session/released` edge records (`reconcile_edge`), the
`session/spawned` records (`record_spawned`, re-read by `reconcile_edge` too), and
`store.remove_unit`'s `forget_unit` / `retract_unit_parent`. It holds at most
`TREE_UNIT_CAP` units and evicts past it. A seed that raises serves an empty tree,
fail-soft, and is retried after `SEED_RETRY_COOLDOWN_SECS` (30 s) rather than latched
for the life of the process. The poll costs above (376 ms cold, 90-120 ms warm at the
cap) are the cold seed's, not a poll's.

With the runtime fabric on (`crew_log/tree_checkpoint_fabric.py`), a boot searches the
bytes behind a unit's mark, or its whole log without one, for the tree's three entry types.
It opens and decodes the unit only where one may be there, where the last line is torn or a
line is over the store's limit. The folding thread moves a unit's mark to the end of the
unit's log when it has written the unit's savepoint and when the unit closes, so the boot
after a run finds a mark for every unit that run finished. It reads what is behind the mark,
at most four savepoints' worth of entries, and leaves the mark where it is when an entry of
the tree may be there or the files are not the ones the mark was taken from. The whole file
is written at each save, so it is saved at most once in 15 seconds (`SAVE_EVERY_SECS`), and
once more when a clean stop has drained the emitter. A process that dies, or that stops with
writes left over, leaves a file that lacks its last seconds, and the next boot reads the units
it does not find there.

**The checkpoint's own size ceiling.** The tree checkpoint is measured against
`MAX_SESSION_TREE_CHECKPOINT_BYTES` (32 MiB), on the write and on the read, and not against
`MAX_CHECKPOINT_BYTES` (the 2 MiB crew-log payload ceiling every other savepoint keeps). The caps
hold at most `TREE_UNIT_CAP` records, decisions and spawns; a row at its string bounds is about
1.3 KB, so the largest file they admit is about 16 MiB and the ceiling is twice that. A save that is
refused for size, or that fails, logs a WARNING and writes `session-tree.refused.json` beside the
checkpoint (`reason` `over_ceiling` or `write_failed`, with `bytes` for the first); the save that
next lands removes it. `kirocrew doctor` reads that marker in its Session Tree Checkpoint section
and counts it as an issue, since a gateway that cannot save the checkpoint replays the crew log
from an older one at the next start.

**Where the projection's code lives.** `crew_log/session_tree_projection.py` is the module
every caller imports and patches. It keeps `SessionTreeProjection`'s state, its reads,
every delta (`apply`, `apply_edge`, `apply_spawned`, `retract_parent`, `reconcile_edge`,
`forget`), the change announcement, the process-wide `projection()` and the emitter's doors
(`record_opened` and its siblings). Two owners hold the rest, and new work goes to the owner
of its responsibility:

| Owner | Holds |
|---|---|
| `crew_log/session_tree_projection_checkpoint.py` | the checkpoint: `CHECKPOINT_NAME`, `CHECKPOINT_VERSION`, the store identity a payload is bound to (`_current_root`), the row codec with the string bounds every door into the state applies (`_within_bounds`, `_edge_within_bounds`), `_load_checkpoint`, `_save_checkpoint` with its refusal marker (`checkpoint_refusal`), the ceiling (`MAX_SESSION_TREE_CHECKPOINT_BYTES`), and the debounced write (`_schedule_checkpoint`, `flush_checkpoint`, `cancel_pending_checkpoint`) |
| `crew_log/session_tree_projection_seed.py` | the cold start: `ensure_seeded`, the tail replay (`_replay_tail`), the install over commits made while the scan ran, and the timed re-attempt of a seed that raised (`SEED_RETRY_COOLDOWN_SECS`) |

The module is a mirror facade (`kiro_crew._facade_mirror`). An owner function whose first
parameter is `self` is bound as the `SessionTreeProjection` attribute of the same name, so
its `__module__` and `__qualname__` name the owner. Their annotations resolve for type
checkers only: both owners import `SessionTreeProjection`, and the seed owner
`ScanIdentity` and `_ReplayResult`, under `TYPE_CHECKING`, so `typing.get_type_hints` or
`inspect.signature(..., eval_str=True)` on any of the 14 bound members raises `NameError`
at run time. A moved name the facade's own code reads (`_current_root`, `_within_bounds`,
`_edge_within_bounds`, `ScanIdentity`) is bound in the facade by import, and every other
one is served by the owner that binds it; a patch through the facade reaches every owner
holding the name. Owners log under the facade's logger name and never import the facade.

**The sidebar lineage push.** The dashboard's slot rows carry `parent` (in the bare slot
key space) and `lineage_pending: true` while the projection is unseeded. The projection
announces `TREE_ADVANCED` on every tree change and when its seed lands, and
`DashboardState.push_lineage_patch` answers it with one coalesced `slot_patch` carrying
`parent` and `lineage_pending` per row, so nesting appears without a full slot reload. A child dispatched but not yet run has no fold node of its own -- its crew log opens only with its first turn -- so each slot row also carries `created_by` and `lineage_minted`, and `lineage_parents` nests such a row under its creator from `created_by` alone, but only when `lineage_minted` vouches that this gateway process stamped the pair at mint (a `created_by` rehydrated from an agent-editable transcript is a claim, not a witness, and nests nothing). A node, once it exists, wins over the row's own `created_by`, including a node whose `parent_slot` is `None` (a `session/released` that let the edge go). This fallback is the slots payload's only: the Sessions table's runtime-map rows carry neither field and keep the folded answer.

**The owner-named nest parent.** `POST /api/chat/slots` takes an optional `parent`, the key of an open tab, from the machine owner alone (`is_host_owner_dashboard_request`): a Shared Crew teammate, an app token, an internal-secret caller (an agent, a Bot, a cron script), an attested cron and a relayed pane get `403 owner_only`. An unknown or closed key, the new tab's own key, a non-string, and a tab a cron, a workflow run, a Bot thread or an app holds get `400 invalid_parent`. Nothing is created on either refusal, and a request that addresses an open slot changes nothing on it. The mint sets `_nest_parent` and its in-process witness `_nest_minted`, kept apart from `_created_by`; the metadata line keeps `nest_parent`, and a startup restore reads it back as a claim with `_nest_minted` false. A slot row carries `nest_parent` only while it is witnessed (`nest_parent.witnessed_nest_parent`). `lineage_parents` gives a row with no creator edge (no fold node with a `parent_slot`, no witnessed `created_by`) that parent through `parent_payload`, plus `via: "nest"`; a creator edge always wins. The rule runs before the join's empty-fold return, so a nested tab with no crew-log record still nests, and a closed nest parent's own creator chain still places the row (`ancestor: true`). With the crew log off every row stays `parent: null`. The edge grants nothing: Crew Mode's tree and the Crew API's `parent_id` read a `via: "nest"` edge as no edge, and no reader of `_created_by` sees it, so a parent fenced to the sessions it created (an agent-made session, a Bot thread) gets `not_creator` on the nested tab. A restored tab does not nest (Phase 2 of `rfc-owner-named-tab-parent.md`), and the Sessions table, whose rows carry no slot fields, does not nest it either.

**The wire.** Each session row of `GET /api/sessions/memory` carries `parent`:
`null` for a session nobody created, otherwise `{slot, key}` -- the cited creator
slot, and `key` the creator's LIVE session key when the creator is running and the
edge can be followed (`null` for a node on a cycle, a citation pointing at the row
itself, and a creator that is not running with no open session anywhere above it).
When the creator is not running but an ANCESTOR is, `key` is that ancestor's live
session key and the row carries a third field, `ancestor: true`. That is the one
case where `key` and `slot` name different sessions: the row nests where the run is
owned -- the nearest open ancestor, not the root, so `lead -> A -> B -> worker` with
`B` closed nests the worker under `A` -- while `slot` still cites the creator that is
gone, and a surface reads the closed-creator cue off that pair. The walk up the chain
is cycle-guarded by the slots it has visited and by the fold's own `cycle` mark, and
bounded by `TREE_UNIT_CAP`, already the most records a scan holds and so the most
slots any chain can run through. `ancestor` is omitted, never `false`, so an
ordinary edge is the two-key payload it has always been. The join from a log's slot
to a live row is by slot key alone: a dashboard row's key is `dashboard:{slot.key}`
and its log -- and any child citing it -- carries the bare `slot.key`. `totals` carries
`lineage_over_cap` and `lineage_cap` (above); the sampler hands the tree the live
rows' ACP session ids (`runtime_pids` carries each as `sid`, bounded by
`MAX_ACP_SESSION_ID_LEN` at retention) so those logs are read first. The Memory column's hint says each row is its own runtime's figure, a parent's figure does not include the rows nested under it, and a group's header row under Group by is the one row that does total, so the reader is not left to guess which bold rows sum. That header's Memory, CPU, Turns, Host share, Procs and MCP add every session row the group shows, a created session nested at any depth included, as its Credits does: TanStack hands a group's aggregate only its top-level rows, so these columns walk the nested sessions themselves, and Procs and MCP still add a shared runtime once. A nested task row adds nothing to them, as the payload's `totals.rss_mb` leaves tasks out, because its figure can be a share of a runtime a session row already reports; a task row whose session is not running is a top-level row, so its group's header adds its figure like any other top-level row. A task row carries a muted "task" marker before its name: once created sessions nest too, indent alone no longer says which kind an indented row is, and the kind otherwise showed only on hover (a session's name underlines, a task's does not). A folded session's count is the visible text "M MB in N hidden rows", unit included and the memory bound to the rows in the words (beside the parent's own Memory cell a bare "N rows, M MB" left the reader unsure which figure was whose): it counts sessions and tasks, where the footer's "nested" counts sessions only, and a bare numeral beside that reads as either; the memory is the hidden rows' own figures summed, carried on the badge because a folded parent's figure is its own and without the roll-up beside it the fold reads as a family total (a row with no memory data contributes nothing, and a fold with none shows the count alone). The
System page's Sessions table nests a session under `parent.key` exactly as it
nests a task under its `parent`, to whatever depth the creating went, with a task
under whichever session spawned it wherever that session sits; a created session
with nothing open above it is a top-level row that still carries its citation.
A row nested under its creator needs no further citation: its place in the tree
is one, and the creator's expander names the relation ("Collapse sessions under
{name}"). A row placed on an `ancestor` edge is nested under a session that did not
create it, so the citation it shows names `slot` rather than `key` -- crediting the
creating to the ancestor would name a session that did not do it. A created row that
could NOT be nested (nothing open above it, a cycle)
says who opened it as VISIBLE text under its name, and the text names the
creator by its display name, never by a raw slot id. A creator that still has a
live row reads "Created by {name}, shown at the top level while it is not running"; the
trailing clause names the one reason a created row is top-level that real creation
order can produce (a cycle is the other, and cannot arise from ``session_create``,
which never lets a child create its own ancestor). A creator that has closed is
named by its LAST-KNOWN title when the payload carries one: "Created by {title}
(closed)". `lineage_parents` adds `parent.title` only for a creator with no live
row in that payload (checked under both spellings of `slot`, so a cycle or
self-citation on a live creator never gets one), read from
`dashboard/creator_titles.py` -- a bounded in-memory LRU (1024 spellings) that
every live row's already-redacted title is written to by the same join (slots
rows), by the sampler before it (Sessions-table rows), and by `push_slot_patch`
for a title published as a patch (a rename, via
`session_memory.remember_slot_title`), so neither payload
reads history metadata from disk. The not-yet-generated placeholder title is
never stored. A creator the process never saw live (closed before a restart,
or evicted from the LRU) carries no `title`, and the row reads the fixed
"Created by a closed session" -- the user-facing fact is that the creator
closed, and the slot id nobody can read adds nothing. The sidebar's orphan glyph
reads the same way: "Opened by {title} (closed)" with `parent.title`, "Opened by
a closed session" without. The slot the log cited is kept only on the `data-orphan-of` attribute,
for the sidebar glyph, not in this visible text. The line is VISIBLE text, never
a native `title`: a keyboard or touch reader sees no tooltip, and this row has
nothing else that says it. The table re-checks the edge it is handed --
a key naming no row in the payload, or a chain returning to its own start --
because a table must never fail to paint on a payload it did not produce.

Credits nest on a narrower rule. A row's Credits figure (`creditsTotal`) is its own
measured spend plus that of every subagent task nested under it, at any depth: a
task row carries `credits` from its live run, so a subagent's spend is charged to
the session that spawned it while it runs (an ended task leaves the table, and its
spend leaves the figure with it). A nested created SESSION is never folded into its
creator, because it is a different conversation with its own row. Under that
figure the cell draws a bar whose length is that figure's share of every row's
own credits in the payload. A task row under another row draws no bar, because
its spend is already in that row's figure and bar. The Credits header sorts on
the figure, most first on the first click. A group header under Group by adds the
figure of every session row it still shows, a created session nested at any depth
included, so each task counts once and a row the filter hides counts not at all.
It draws its bar only while folded, because an open group's rows draw their own.

### 6.1 The succession walk -- one slot's own chain of logs

The same first entry carries a second edge, and the two are on different axes.
`parent {slot, sid?}` is PARENTHOOD between two slots, above. `previous {sid}` is
SUCCESSION between two logs of ONE slot: a slot owns one ACP session id at a time
rather than for its whole life, so a supersede -- a restart whose `session/load`
does not re-attach, a reset, an agent, model or effort switch, a compaction, a
provider swap -- gives that slot a new log under a new id, and the new log names the
one it replaced (`crew-log-emitter.md`, `docs/reference/crew-log/session-types.md`).

Parenthood is keyed by slot and folded over the whole collection. Succession is
keyed by ACP session id and WALKED from one log backwards, because what it answers
is the ORDER a slot's logs came in, which a slot-keyed fold cannot express: every
log of one slot folds to the same key.

`session_tree.fold_slot_chain(records, head_sid)` is that walk, pure over the same
`OpenedRecord`s the tree folds, and `SessionTree.chain` is the scanner entry point
(a `ChainReading`: the `SlotChain` plus whether a predecessor's bytes faulted,
`incomplete`). The walk answers a `SlotChain`: the slot, its logs newest first starting with `head_sid`,
the reason it stopped, and the id it could not follow.

**Three constraints, each of which can end the walk.** It visits at most
`SLOT_CHAIN_CAP` logs; it never visits an id twice; and it steps only onto a log
whose immutable header slot equals the slot it started on. That last one is the
reader's own enforcement of what the edge means, not a re-check of the emitter's.
The id reaches the emitter from an agent-writable mapping, and logs written before
that check existed are still on disk, so a walk that followed a foreign edge would
join another slot's turns, costs and approvals into this slot's whole-life figure --
a wrong answer presenting itself as a complete one.

**The end reason is the load-bearing field**, because the ids alone cannot say
whether they are a slot's whole life: a chain cut short looks exactly like a
complete one. Exactly one reason holds, which is why it is one field and not a set
of flags. `first` reached the slot's first log and is the ONLY complete answer.
`missing` means the cited log answered no record -- retention took it, or its header
was refused -- which is the ordinary way an old chain ends. `foreign` means the
cited log exists and names another slot, so the step was refused; it is the one
reason that reports damage rather than age. `cycle` means the cited log is already
on the walk, reachable only through forged or damaged records. `cap` means the bound
was reached. `unknown` means the log the walk was ASKED to start from answered no
usable record, so there is no slot to walk.

**Completeness travels with the answer.** `SessionTree.chain` reads the chain's own
units by name (`_chain_records`: the head, then each cited `previous_sid` while the
walk stays on the head's slot, at most `SLOT_CHAIN_CAP` units), never listing the
root, and returns a `ChainReading` pairing the walk with whether any of those reads
FAULTED, for the reason `TreeReading` is a pair: a predecessor whose bytes faulted is
absent from the records, so the walk reports `missing` for a log that is on disk.
The walk cannot tell those apart; only the read can. Because every cited predecessor
is probed by name, `missing` without `incomplete` means the log is gone, never that a
cap hid it.

**Order comes from the edges, never from a timestamp.** `header.createdAt` is wall
clock, so a backward step across a restart gives the newer log the earlier stamp and
two creates inside one millisecond tie. The edge inverts in neither case, which is
why it was recorded.

**The head the walk starts from comes from the edges too.** `fold_slot_head` answers a
slot's newest log as the log no other log of that slot cites as `previous`, and
`slot_chain_head` reads that from the units on disk for a caller holding only the slot
key. That is the DURABLE half of what the emitter's `previous` edge is taken from: an id
held only in the process that wrote it would leave a restart inside a replay-pending
allocation with the mapping's behind-by-one answer, two successive logs citing one
predecessor, and the log between them cited by nobody. The slot's own record still sits AHEAD of this read and
is not replaced by it -- a create is queued to the writer thread, so a log whose unit has
not landed yet is nameable only there.

Exactly one uncited log IS the answer, and no clock takes part. SEVERAL uncited logs mean
the record is already incomplete -- an announce that has not landed or cannot be read, an
edge that was never recorded, a predecessor retention has removed -- and the answer there
depends on WHY, which needs distinctions `previous.sid` being absent cannot make on its
own. There are five, and they are exhaustive over what an announce can say. It NAMES a
predecessor. It STATES the slot had no earlier store, which the gateway writes as
`previous_none`, so this log starts its chain and a ranking fold may pass over it. It
STATES a predecessor exists that the store read could not determine, written as
`previous_undecided`, which a fold may NOT pass over, because passing over it elects the
log before it and freezes the citation the gateway declined to guess. It was never read at
all -- retention took the creating segment, a process died between create and announce, the
log is admitted on its header alone. Or it was read and says NOTHING either way, which is
every log written before these two keys existed, and also a log whose named predecessor was
rejected for belonging to another slot.

Both fields exist because neither meaning may rest on a key being absent. The last two
states are both silences, they demand OPPOSITE answers, and without the fields they are
byte-identical -- so the omission is the defect rather than a smaller version of it.

`previous_none` is the LOOKER's statement and is written only for a create whose caller
determined something. An opener that hands over one captured id and no finding either way
-- a channel dispatcher, which holds no slot record and makes no store read -- writes no
predecessor key at all, and its log is read as the legacy silence it is. The captured id is
empty whenever the mapping entry is gone while the slot's units remain, so reading that
emptiness as a finding would have the entry declare a slot with earlier stores to be its own
first: the same conflation as reading an absent key as a conclusion, arriving from the write
side.

The same rule binds THIS fold's own answer, which is why "no log" carries a second bit. Two
different facts reach it: the store holds no unit of the slot, or it holds units this fold
could not rank. Both license the caller's next source; only the first licenses a STATEMENT.
An empty answer from that next source is a finding about the slot when nothing of the slot
is on disk, and is merely "I had nothing to give" when its units are sitting there. A caller
that flattens the two records `previous_none` on a log whose siblings are uncited beside it,
and every later fold passes over it, which is this section's defect written from the other
end.

An uncited log whose announce was not read, or which states an undetermined predecessor,
settles the answer to UNDECIDED by itself, however many stated ones sit beside it: passing
over it is what orphans a store the slot has certainly opened. Both refusals are also
RECOVERABLE -- the unread one answers as soon as the announce lands, the undecided one costs
one citation rather than a wrong one.

A silence the announce ITSELF carries is "no log", NOT UNDECIDED, and the difference is
permanence. An unread announce becomes readable; a log that was read and said nothing never
becomes anything else, so refusing on it would suppress the caller's next source for the
life of the slot, no edge would ever be written, and every create would add one more
unrankable log. Handing over instead is also how such a store starts describing itself,
with nothing rewriting the logs already on disk: the edge the next create records is the
first thing a later read can rank by. This is the state every store written before the edge
existed is in, so it is the ordinary case on an upgraded gateway rather than an exotic one.

Among logs that all STATE their situation, what ranks is the edges -- exactly one uncited
log carrying an edge is the answer, several are UNDECIDED, and every one of them stating it
has no predecessor is "no log" for the same reason as above.

`created_at` must not break a tie:
it is wall clock, so a backward step across a restart hands the newer log the earlier
stamp and the pick inverts, permanently, because the id goes into an append-only entry.
Succession DEPTH cannot stand in either, and the reason is worth stating because the
opposite reading is intuitive: depth orders logs inside ONE chain, so a freshly created
log with no edge yet (depth 0) would lose to the head of a long chain (depth 5) although
it is the newer store by every other reading.

One unit the reader cannot read is UNDECIDED for the same reason, not a head folded from
the units that did read, and a transient `OSError` there is ordinary operation rather than
an exotic combination. The distinction between the two empties is what a caller acts on:
"no log" is a fact it may answer from another source, UNDECIDED means it writes no edge
at all -- one citation lost while the fault lasts, rather than a wrong one forever.

The LISTING that names the slot's units is under the same rule, and is read STRICTLY.
An ordinary listing is a read and answers the shorter truth: a unit whose header cannot
be proved while it already holds entries is left out of it silently. The unit likeliest
to be in that state is the newest one, and left out it makes the unit BEFORE it look
uncited -- so the fold would elect a head a generation back and freeze it. A listing that
cannot be made is therefore UNDECIDED, not a short listing.

Exactly one strict refusal is "no log" instead: the store is not at the name at all.
Nothing is held by a directory that is not there, so "no unit" is complete rather than
short, and that is the ordinary launch -- a crew log switched off, or one whose first unit
has yet to be created. Answering UNDECIDED there would leave the mapping, the only source
such a launch has, unreachable for every slot for good.

One reader calls this walk: the card lifecycle's `tools` read
(`dashboard/card_lifecycle.py`, through `crew_log.read.slot_chain`) folds `tools` over
the chain oldest first, so a resumed slot's earlier unit is included and a reset's is
not. Closing a superseded log's own interrupted turn
and tool calls is a WRITE into another log; that supersede tail repair is specified in
[crew-log-emitter.md](crew-log-emitter.md).

## 7. Savepoints on disk

A fold is cheap per entry and unbounded in total, so folding from seq 1 makes the
projection route cost what the session's whole history costs. The push avoids that
with the in-memory bundle above, but that cache dies with the process and holds
`MAX_CACHED_SESSIONS` sessions, so a restart and an eviction each pay for the file
again. `crew_log/checkpoint.py` is RFC NFR-1's answer: each fold's state written
beside the log it came from and resumed on the next read. Measured on a
10,001-entry (1.48 MB) log, all FIVE session projections as they stood when it was
run, best of five runs on one host:
184.4 ms to fold cold, 44.8 ms to resume with nothing new to fold, 105.5 ms to
resume with a short tail, 197.1 ms on the read that also earns a new savepoint,
and 24 KB of files. Read those as ratios on one host rather than as portable
constants. They do not cover the `subagents` fold or the internal session folds: each
adds its own savepoint file, so the 24 KB total and the cold-fold time are both floors
under what the ten session folds cost. Re-measuring on a different host would replace a
self-consistent set of ratios with two hosts' numbers mixed together, which is the reading
this paragraph warns against.

The resume cost is dominated by the prefix digest: it is verified on the way in
and rechecked after the pass, and those two hashes are essentially the whole of
the 44.8 ms. The prefix-digest paragraphs below give the attribution.

One file per fold, inside the unit's own directory, which the RFC's section 3
already names:

```
<store dir>/projections/<fold>.json
{"v", "key", "state_version", "watermark",
 "identity": {"unit", "origin", "first_seq"},
 "witness": {"seq", "prefix_cuts"} or {"seq", "prefix_sha", "prefix_records"},
             plus optional "resume" and "prefix_extent",
 "state"}
```

**What a resume costs.** A unit with a cut counter is written with a `prefix_cuts`
witness, settled by one small read; a unit without one gets the digest. Every witness
also carries two ADDITIVE keys: `resume`, the byte position
(segment, offset, seq, cuts) of the record at the savepoint's seq, which the tail read
seeks to instead of decoding every record below it (`CrewLog.iter_from(resume=)`
re-checks it against the live file first); and `prefix_extent`
(`crew_log/prefix_extent.py`): device, inode, size and mtime of the segment the prefix
ends in, the name, size and mtime of every older segment, and a SHA-256 of the last
16 KiB of the prefix (and device and inode for every segment). A unit with a cut
counter is admitted when the count matches and the files are untouched or only appended
to. A unit without one is admitted on the extent only while EVERY segment is untouched
(same file, size and mtime); any change, an append included, costs one full re-hash,
after which the extent is re-taken. When the extent does not hold, a digest witness
falls back to the full re-hash and a count witness is refused, so a segment rewritten in
place, truncated or replaced is still caught. A payload written
before these keys lacks them and is checked as it always was; a build that predates
them ignores them. A digest-witnessed file is rewritten once, on its first resume,
with a count witness (unit has a counter) or with an extent (unit has none and the
file stored a position). The append-tolerant form of the extent, used only beside a cut
count, does not see an outside edit deep inside the newest segment followed by an
append; the count still covers every rewrite the store itself makes.

A bundle CACHED in this process (`fold_session(since=)`) carries the same position and
extent, plus the cut count it was folded under (`SessionProjections.cuts`). While the
extent holds and the count reads the same, that bundle has custody of its prefix, so
an advance that earns a savepoint write persists the state it already holds instead of
folding from disk; the eager warm path then costs the new entries alone.

The same count decides whether the bundle is CONTINUED at all
(`projection_session._fold_attempt`, the slot memo's rule in section 7.2). A cut
reuses the seqs it frees, so a log cut back and grown past the bundle's seq looks
appended to while holding other entries below that seq. Two settled counts that read the
same continue the bundle; two that differ refuse it. Where either reading is missing -- a
unit with no counter, a cut in flight, a bundle that lost custody -- nothing is proven,
and the bundle is continued only over files nothing has touched (the extent, growth not
allowed).
The count is read before every pass and again after it, warm or cold, so a cut that
lands while a pass reads is folded again from empty rather than served. A refused bundle
costs the read a resume from the disk savepoint, or a cold fold, and never an answer. So
a unit with no settled count resumes from disk on every read after an append, until a
writer gives it a counter (section 7.2).

The envelope is the projection kernel's (`kiro_crew.projection.checkpoint`), and this
package supplies the two blocks inside it. The `identity` block holds the facts a
savepoint must MATCH to describe this log, compared verbatim by the kernel and never
interpreted by it. The `witness` holds the evidence a LIVE check needs, which cannot
be equality: a reader cannot state a record count before opening the file that states
it, so a digest placed in the identity block would refuse every savepoint carrying
one. The kernel hands the witness to the adapter's `admit` once every equality check
has passed. `v` is the kernel's envelope version; `state_version` is the version of
the ONE fold this file holds (`fold_state_version(name)`), which is why a bump retires
that fold's files alone.

A savepoint written before the witness existed carries none, `admit` refuses an empty
one, and the payload is DISCARDED and cold-folded rather than migrated -- and since
the file name did not change, the cold fold's own write replaces it instead of leaving
it for a collector that does not exist.

One file per fold rather than one for all of them, so a payload this build cannot
read costs that fold its savepoint instead of costing all of them, and so a caller
asking for one projection writes one file. The name is a fold name that passed
`require_name`, so it can only ever be one of the session fold names this package
declares (`SESSION_FOLD_NAMES`). The store reads its segments by name (`log.jsonl`, `log.<first_seq>.jsonl`)
and ignores every other neighbour, and removal deletes the unit's whole directory,
so the files need no registration on either side.

**Disposable, and that is the property to keep.** Every failure -- no file, a
truncated one, a payload from a build this one does not understand, a store the
file no longer describes -- is answered by folding from seq 1, which reaches the
same value at more cost. `load` and `save` therefore never raise: nothing a reader
is served depends on a savepoint existing or being current, and the tests state
each rejection as "the fold still lands on the cold answer".

**An append-only prefix never invalidates one.** The entries a savepoint consumed
cannot change, so folding what came after reaches what a cold fold reaches -- the
section 2 equality, now with a file behind it. Four things break it, and each is
checked before a file is used. The first two are equality on the identity block; the
last two read the live log against the witness:

| check | where | what it catches |
|---|---|---|
| `origin` | identity | a unit removed and recreated under the same id. Its seqs start again, so once the new file grows past the stored seq a seq check alone passes. It is the same value `SessionProjections.origin` compares, spelled once in `log_origin`, because two spellings of "same log" could disagree and the lenient one would fold a retired file's state onto a live file's bytes. |
| `first_seq` | identity | the log lost its FRONT. Retention deletes whole segments off the oldest end, so a cold fold now folds a window while the savepoint still counts entries that are gone. The savepoint's answer is the one no reader can reproduce, so it is the one that is retired. |
| `seq` vs the log's end | witness | a store SHORTER than the savepoint. Mostly caught by the two above, and checked on its own because a fold resumed past the end of a file is the one state no later read recovers from. The witness seq must also equal the `watermark` the state resumes at: a payload that disagrees with itself about its own boundary cannot say which is right. |
| `prefix_sha` | witness | an entry BELOW the savepoint's seq that changed after it was folded. The three checks above read the log's identity, its front and its length, and none of them reads the consumed prefix -- so without this one a savepoint and a cold fold disagree in exactly one case, and the savepoint is the answer that looks clean. `store._iter_entries` documents that a damaged interior line is SKIPPED on purpose, so a cold fold silently omits that entry while the savepoint keeps the value it folded. The digest is over the RAW RECORD BYTES of the consumed prefix, so it catches a rewritten line, a newly damaged one, and a newly readable one alike. It is checked TWICE on a read that resumes: once before the pass, and again after it, because the pass consumes entries above the prefix and damage landing in between would otherwise leave the served state carrying a record the file no longer yields. The second check is the same one -- `checkpoint.resumed_prefix_still_verifies` re-runs the load rather than re-implementing the comparison -- and a mismatch retries cold through the same path an identity change uses. |

**The identity is also read AFTER the pass, and a change discards the fold.**
`iter_from` opens the log by NAME, so a unit removed and recreated between the
identity read and the read of the entries hands the fold a different file's
entries while it holds the first file's state -- and the seqs do not say so,
because a recreated log starts its own again. `fold_session` therefore folds once
more from scratch, and on a second change reports `origin: None`, which is
"unknown identity": it is what stops a caller reusing the bundle and stops it
being written, since both compare against that field and neither accepts `None`.
The value is still served, because refusing to render a session that exists is the
worse answer.

That after-check is only as good as the identity it compares, so `log_origin` reads
BOTH signals from the file on disk: the oldest segment's device and inode (stable across rollover), and its `createdAt`
through `store.unit_header_created_at`, which parses the header line itself. Neither
comes from the handle's own parsed header. That header is read once when the handle
is opened, so a handle held across a recreation would keep reporting the retired
file's stamp -- leaving device and inode as the only live signal, and those agree
whenever the new file lands on the freed inode, which is the common case rather than
a rare one. The savepoint files are not exempt: `load` and `save` take the handle
their caller passes, which is the handle `fold_session` folds with, so the disk read
is what protects them too.

**The prefix digest is what makes "a consumed entry cannot change" checkable rather
than assumed, and it is affordable because folding is not the same work as reading.**
`CrewLog.raw_prefix_digest` walks the unit's segments in the order
`segment_paths` gives them, skips each segment's header record, and hashes the next
`prefix_records` raw records. Three things follow from doing it that way. It decodes
no JSON, which is the point: on the log section 7 measures, hashing the whole prefix
is 20.6 ms against a 184.4 ms cold fold of the five projections section 7 measured.
That ratio is the
weaker of the two honest readings, though, because a cold fold is not the read the
guard runs on. On a RESUME it is not a rounding error: the digest is verified on the
way in and rechecked after the pass, which is why an otherwise idle resume spends
44.8 ms almost entirely on two hashes, and a resume that also earns a write resolves
the record count and hashes again -- 66.6 ms for `prefix_witness`, 20.6 ms for the
recheck -- and lands at 197.1 ms, about what folding cold costs. The savepoint still
wins on the reads that dominate, the ones with nothing or little to fold, but by
roughly 1.7x to 4x rather than by an order of magnitude. The boundary it is handed is a RECORD count,
and the FOLD resolves that count, from the last seq it read before its pass, through
`CrewLog.raw_records_through`, which is the one place a seq is read. And the framing is
the store's own rather than a second copy in the savepoint module, because this is the
path that decides whether damaged bytes are trusted.

**The digest is read BEFORE the pass, and the write persists that reading instead of
taking one of its own.** A digest read at write time covers whatever the file holds
THEN, which need not be what the fold consumed: a consumed record that changed in
between would be hashed together with state folded from its earlier value, and because
the recorded digest and the recorded state would then agree with EACH OTHER, every
later resume would recompute those same changed bytes, match, and serve state a cold
fold disagrees with -- for the life of the unit, since nothing rechecks a digest that
verifies. So `_fold_attempt` reads it through `checkpoint.prefix_witness` before it
consumes anything, `held_still` asks `checkpoint.prefix_unchanged` once the pass is
done, and `save` writes the value it was handed. A pass that ends at some other
boundary, because the file grew under it or because the handle's own seq was stale,
matches no fold in the bundle and writes nothing: that costs the savepoint, never the
answer the read serves.

**Only a read that folded the prefix ITSELF may write a savepoint, so an incremental
read serves from its caller's bundle and persists nothing.** The custody the paragraph
above describes has to reach across calls as well as across a pass. A read that resumed
from DISK carries it transitively: the savepoint records the digest its own writer read
before folding, and `checkpoint.resumed_prefix_still_verifies` checks that recording
again, so the digest on disk is still evidence about the bytes the state came from. A
`since=` bundle carries no digest -- `SessionProjections` has no such field -- and the
bytes below its seq were consumed by a call that has already returned, so nothing the
new pass can read is evidence about them. A digest taken then would be honest about the
file and wrong about the state beside it, which is exactly the pairing that makes a
wrong answer permanent. So `_fold_attempt` takes no witness on that path, and `save`
writes nothing without one. The cost is that a hot incremental reader -- the dashboard
push loop in `dashboard/handlers/crew_log.py`, whose `MAX_CACHED_SESSIONS` bundles are
folded with `since=` on every publish -- brings its savepoint forward on the next read
that folds the prefix instead of on every read, which is the lag the section below
already allows for.

The boundary is a RECORD count, not the entry span `last_seq - first_seq + 1`: a
count of entries would assume a damaged line still occupies its slot, and that does
not hold. A SUBSTITUTED damaged line does occupy its slot, but a blank
or unparseable line that the entry reader skips is still a record to the raw walk, so
the entry span and the record count diverge by one per such line. Handed the entry
span, the walk stopped that many records short, and the trailing records the fold HAD
consumed fell outside the digest -- where damage to them passed every guard, since
identity, first seq and length all still matched. `raw_records_through` decodes a
record per line, so only a fold that owes a write calls it; a savepoint is written
rarely, and the reader is handed the resolved count, which keeps verification
decode-free.

The honest cost of this: a savepoint saves the FOLD work, not the parse. `iter_from`
walks `_iter_segments` and drops entries below the requested seq AFTER constructing
them, so a resumed read that has anything to fold still decodes the prefix it skips
folding. What the digest adds on top is a second pass over the same bytes, hashing
only, which is why it is cheap next to folding and not free. The header record is
excluded because `origin` already compares creation identity and including it would
blur which guard fired. The three cheap checks stay in front of the digest even though
it would catch their cases too: they are O(1) comparisons, and a rejection should not
pay a pass over the whole file.

**A savepoint is allowed to LAG, and that is what keeps the write off the hot
path.** One is written only once the bundle has advanced `MIN_ADVANCE_ENTRIES`
past what is on disk; resuming from an older one replays the tail and reaches the
same value. Without the threshold the push would rewrite every session fold's file each time a
session grew by one entry, which is the cost this removes rather than relocates.
It also means a short session leaves no file at all: folding it from the start is
already cheap. `SessionProjections.saved_seq` carries what is on disk, so a caller
reusing a bundle decides from what it holds instead of reading the files to find
out.

**The payload is ASCII-only.** A crew log's own JSON admits a lone surrogate, so a
fold can retain one in a label -- and a serializer that passes it through makes the
UTF-8 encode raise out of a function that promises never to. Escaping every
non-ASCII character round-trips the surrogate and cannot fail, which is what the
store's own serializer does.

**No fsync.** A savepoint a crash leaves unpersisted is an older savepoint or no
savepoint, and both are answered by folding further, so a flush per write would
buy nothing the cold fold does not give for free. The rename is still atomic,
which is what keeps a reader from seeing half a payload.

**The write goes through the unit's lease, non-sole.** Nothing here needs
ownership to be correct against another READER: each file names the log and the
seq it describes, so any writer's version is a valid savepoint of the same
append-only bytes. Removal is the different case. It takes the lease `sole`, which
`acquire` refuses while any other hold exists, so holding a shared one across the
create, the write and the final check is what stops a removal starting in the
middle of them -- and a removal already in progress refuses the reader instead,
which is the answer that leaves the removal whole. Contention is a reason to skip,
never to wait: the read the fold was for is already served.

Two more rules close the ends the lease cannot. Establishing the identity stats
the newest segment, so a removed unit fails there -- BEFORE the lease, which would
otherwise create a lease file inside a directory removal has already emptied. And
after the write, a unit with no segment has everything just written deleted again,
the unit directory included: `atomic_write` creates its target's parents, so a
write that landed after a removal emptied the tree rebuilt that directory too, and
nothing else collects an empty one, because the retention sweep decides from a
unit's own entries and a unit with no segments has none.

The size cap is a BACKSTOP on section 2's bounds, not a bound itself: a fold that
grew unbounded state loses its savepoint instead of writing an unbounded file on
every read.

**Changing what a fold stores moves THAT FOLD's `state_version`, and a test
enforces it.** The number lives on the fold's own `_FOLDS` entry, the entry that
names the `start` and `step` whose stored shape it describes (section 1.1 says where
each fold's code lives), and the projection kernel reads it off each definition. It and `_state_matches_fold` both check the payload's SHAPE, so
the case neither sees is a fold whose MEANING changes while its keys do not -- a
counting fix in `usage` or `status` being the likely one. The old build's savepoint
then resumes onto the new logic, and the long sessions this exists to speed up are
the ones that keep serving pre-fix numbers for the life of the unit, with no
in-product way to retire the file because the tree is fenced from the agent. So the
rule is: any change to what a fold's `start` or `step` stores moves that fold's
version, which retires that fold's savepoints to a cold fold at one refold each and
leaves every other fold's standing. The rule is not left as this paragraph --
`test_changing_what_a_fold_stores_forces_the_savepoint_version_to_move` digests each
fold's stored state over a fixed script with the clock frozen and pins the digest
against that fold's own version, so a changed fold reddens CI with the bump named in
the failure.

There is ONE number per fold and no module-wide one beside it. A savepoint is written
with, and demanded back at, `fold_state_version(name)`, which is the only spelling either
side of the round trip uses; `checkpoint.py` publishes no `CHECKPOINT_VERSION` (the one
in `session_tree_projection_checkpoint.py` versions the session tree's own file), so a
fold's version is unreachable except through its own fold.

A single shared version number is the rejected alternative, and the reason it is
tempting is worth keeping. One shared number OVER-retires, and
over-retiring costs a refold while under-retiring serves a wrong number. That
argument holds only while nothing proves the bump happened for the fold that needed
it: a per-fold number with a global pin can be forgotten for one fold. The digest pin
is per fold and names the fold whose version it wants moved, so under-retiring fails
CI rather than shipping, and a shared number's only remaining effect would be its
cost: a counting fix in one fold would retire every fold's savepoints, and the units
paying those refolds are the long-lived ones savepoints exist for.

### 7.1 The SLOT fold's savepoint

A slot fold has the same problem the session folds had and a worse version of it: the
warm cell above is per process and bounded by resident bytes, so a gateway restart and a
ceiling eviction would each otherwise re-fold every unit the slot ran under from
its first record. Measured on a 644 MB single-segment log of 310,000 `ledger/recorded` entries, one
host, a fresh process per read and the file warm in the page cache: 70.2 s with no
savepoint and all 310,000 entries parsed, 21.2 s resuming from one with nothing parsed
below it. The read that pays this is `session_ledger.read_state`, which is how an agent
recovers what it was working on, so without a savepoint a restart makes the first ledger
read of each slot the slowest one, and a large ledger can hit the read's timeout.

The one cold fold that WRITES the savepoint costs 74.5 s on the same log, about four
seconds over the fold that writes nothing, when the witness is a digest: that write
re-reads the prefix it is about to certify. That is paid once and buys every later restart
the 70 s. A unit that states a cut count pays none of those four seconds, because its
witness is the count rather than a walk (section 7.2).

Same store, same kernel envelope, same `prefix_admit`, in a leaf of its own:

```
<newest unit's store dir>/slot-projections/<fold>.json
{"v", "key", "state_version", "watermark",
 "identity": {"slot", "units", "marks", "unit", "origin", "first_seq"},
 "witness": {"seq", "prefix_cuts"} or {"seq", "prefix_sha", "prefix_records"},
             plus optional "resume" and "prefix_extent" (as for a session fold),
 "state"}
```

**A backfill child stages here first.** The background prime (`slot_prime.py`) folds a
cell with nothing to resume in a child process (`slot_backfill_child.py`) when the gateway
enabled it, and reads `cold=False` before and after. The child runs the same
`read_slot_projection`, but `checkpoint.slot_save_dir` points `save_slot` at
`<home>/crew-log/slot-staging/<newest unit's store dir>/<fold>.json` and it takes no lease:
the gateway's writers hold it. The staging tree is outside every unit's directory, so a
unit removal never races a file the child writes. When neither savepoint resume worked,
`_fold_slot_warm_locked` (fold lock held) moves a staged file into the newest unit's
`slot-projections/` under that unit's lease (`slot_backfill_child.admit`) and resumes from it,
so `load_slot` checks the identity block and the witness against the files as they are
now, exactly as for a savepoint the gateway wrote. A refused file is a refused savepoint:
the read goes on as before. A unit being removed refuses the lease and the staged file is
deleted; a staged file never admitted is deleted after `STALE_STAGED_SECS` (1 h) by the
next backfill. At most one child runs per process; three failures in a row turn it off for
the process with one WARNING; `KIROCREW_SLOT_BACKFILL_CHILD=0` keeps it off. The request on
the child's stdin is `{"home", "slot", "folds"}`: with more than one fold the child primes
them together (`prime_slot_projections`) before reading each, so one child start, one
listing of the session units and one walk serve every fold it was asked for.

**Beside the session folds' `projections/`, never inside it.** The kernel store derives a
file name from the fold name alone, and `tools` is read both as a session fold and as a
slot fold, so one directory would have the two overwrite each other -- each then refused
by the other's identity block for the life of the unit, which is correct and leaves
neither fold a savepoint it ever gets to use.

**At the NEWEST unit**, which is the only unit a continuation lets grow and the one whose
bytes the witness stands for. The file therefore inherits the `crew-log` fence and is
removed with the unit, and a slot that gains a unit -- a session reset -- finds no
savepoint at its new newest unit. A warm cell in the same process carries over that
rollover; a new process with no warm cell folds cold once.

**The identity block carries the whole unit vector**, because the state was folded over
all of it: the slot key, the units in fold order, and every EARLIER unit's whole mark
(`origin`, height, `size`, `mtime_ns`, `cuts`) as `_folded_marks` recorded it, every field
of it because the comparison below is whole-mark. That is the same
comparison `_continuable` makes before carrying a warm cell forward, so the savepoint is
admitted on exactly the shapes the warm cell is. An added or removed unit, an earlier unit
that grew, an earlier unit rewritten in place, and a unit recreated under the same id each
refuse the file; the newest unit is held to its `origin` and its witness instead.

**Two positions, and the tie between them is checked on both sides.** The kernel orders a
slot stream by an ORDINAL -- a unit's base plus an entry's seq -- while the checkpoint
`_slot_checkpoint` answers with reports the newest unit's OWN seq. So `watermark` is the
ordinal the cell resumes at, the witness's `seq` is the unit seq the tail stream resumes
from, and the two differ by the newest unit's ordinal base. That base is reproducible
across processes only BECAUSE every earlier mark is in the identity block: a vector that
compares equal yields the same base. Nothing is written or resumed whose `watermark` is
not `base + witness.seq`, since an ordinal off by a unit's height would resume the cell
past entries the tail then folds again, or short of ones it never folds.

**A warm continuation writes too**, which is where this departs from the session half. A
session pass standing on a cached bundle writes nothing, because a bundle records no
evidence and nothing a later pass can read says anything about the bytes below its seq. A
slot cell CARRIES its evidence -- the newest unit's cut count in `_SlotMemo.marks`, or its
digest in `_SlotMemo.prefix` on a unit that states no count -- and `_folded_prefix_holds`
re-checks it before carrying the cell forward, so custody of the already-folded prefix
survives from the pass that folded it to this one. Without this a gateway that stays up
would leave the savepoint wherever the process first folded, and the restart it exists for
would replay the whole gap.

**Nothing writes without re-reading the evidence its state came from.** `_slot_witness`
confirms it at the moment of the write, which is the "after" half of the rule the rest of
this section states, and `_persist_slot_fold` refuses a pass whose `reached` is not the
height it sampled before folding -- a file that grew underneath it leaves the evidence
covering fewer bytes than the state was folded from. Both cost the savepoint and never the
read, which is already served. The counter is the stronger of the two here as well as the
cheaper: a cut during the pass RAISES it, where a digest read before the pass is
recomputed from the changed bytes by every later resume and agrees with itself.

**A resumed read renders the state before trusting it.** The admission conditions read a
state's top level, so a payload malformed BELOW it survives a tail that touches nothing
and raises in the render its caller performs afterwards -- and the ledger's reader answers
that by logging and serving the EMPTY record, so such a file would empty a live slot's
ledger on every read for the life of the unit. `_resume_slot_fold` renders once inside its
own guard, discards the file on any failure, and folds cold.

The cadence is `MIN_ADVANCE_ENTRIES`, the one this section already names, so a short slot
leaves no file: folding it from the start is already cheap. `test_crew_log_slot_fold_savepoint.py`
pins one case per refused shape above, each asserting the resumed value equals the
from-empty value AND that the read really walked the log -- without the second assertion
two cold folds agree trivially.

**EVERY pass reads its own evidence before folding, the resumed one included.** A cell's
evidence has to cover the bytes that cell's own pass consumed. The savepoint's stored
witness looks like a free substitute on the resumed path, since `prefix_admit` has just
verified it against the live file -- but it ends at the seq the savepoint was WRITTEN at,
and a resumed pass folds the tail above that. Carrying it breaks both halves of this
section at once, silently. The next continuation asks `_prefix_holds` about the saved
boundary only, so the tail repair named above -- the one this digest exists for --
compares equal while the file is taller, growth is admitted, and the cell keeps state
folded from bytes the file has replaced. And `_persist_slot_fold` writes a witness whose
`seq` sits above its own `prefix_records`, which `prefix_admit` refuses on the next read,
so every OTHER restart cold-folds behind a savepoint that looks healthy on disk. So
`_resume_slot_fold` reads `_digest_to_carry(units, marks)` before its pass and `_vouched`
after it -- the cut count where the unit states one, in which case nothing is hashed on
this path either, and a full digest where it does not -- and `save_slot` refuses a digest
witness whose `records` is below `seq - first_seq + 1`, `prefix_admit`'s own inequality,
asked at the write so a payload that could only ever be refused is never written. A cut
witness has no span to fall short of: it says the records this unit holds are the ones they
were, and retention taking the front off is caught by `first_seq` in the identity block.
`SlotSavepoint` hands back no witness at all for the same reason the digest is re-read: a
field whose only use was that substitution is a field that invites it again.

**And the savepoint is RE-ADMITTED after the pass.** `load_slot` admits it against the
file as it is then, and the window to the pass's own evidence capture is not empty: the
store's supersede repair replaces orphan chunk records at seqs the savepoint already
consumed. The tail starts above those seqs so the fold never reads the replacement, and
evidence captured after the repair describes the repaired file, so `_vouched` accepts it
-- every check on the resuming side passes while the state came from bytes the repair
removed. `checkpoint.slot_resume_still_verifies` asks `load_slot` again once the fold is
done, which is the same admission rather than a second routine that would have to
agree with it, and a mismatch costs a cold fold. It is
`resumed_prefix_still_verifies` for the slot half, separate only because the identity it
re-compares is the unit vector rather than one log's.

**THE ORDER OF A STATE'S KEYS IS PART OF THE STATE.** `DirectoryCheckpointStore.save`
serializes with `sort_keys=True`, which is right for an envelope a person greps and
wrong for these folds: `ledger`'s artifact map is ordered by
INSERTION and ages out `next(iter(...))`. A state handed to the kernel as an object comes
back alphabetical, so on a map whose keys are not already in alphabetical order the
resumed read evicts whichever key sorts first instead of the oldest one -- which can be
the artifact recorded LAST, and the record served then disagrees with a cold fold for the
life of the unit. So `save_slot` encodes the state itself without `sort_keys` and
`load_slot` decodes it, under `_SLOT_STATE_JSON`. The kernel keeps sorting the envelope
around it and nothing changes for its other clients, whose folds would each need their
own audit before that sort could be called safe to drop. A payload from before this
framing decodes to a state with none of the fold's keys, which `Checkpoint.from_dict`
refuses, so it is retired to one cold fold rather than misread. The escaping costs about
1 KB on a 207 KB `ledger` savepoint, against the 2 MiB cap.

**A large state is stored compressed, and the cap does not move.** The kernel refuses a
file over `MAX_PAYLOAD_BYTES` (2 MiB) on write and on read, and the two must stay one
number: a file written under a larger cap is ignored by a build with the smaller one, and
the slot then resumes from an older, staler savepoint. A bounded state can still encode
past it (a busy board's `work` state is about 2.4 MB of JSON), and such a cell would
have no loadable savepoint at all, so every restart would re-read its unit's tail since
the last file that fit. So once the encoded state passes half the cap, counted as the kernel
writes it (escaped to ASCII, where a Cyrillic or Greek letter takes six bytes), `save_slot`
stores it zlib-compressed and base64-encoded under `state_zlib` instead of `state_json`
(`crew_log/slot_state_codec.py`). The same JSON string is compressed, so its key order is
kept. A read inflates at most `MAX_DECODED_BYTES` and refuses a stream that goes past it.
A build that predates `state_zlib` refuses the file and falls back, which is slower and
never wrong. A cell over the warm-memory ceiling is still never serialized
(`_persist_slot_fold`), so no giant string is built to measure it.

The remaining linear cost of a resumed read is not the fold. On a log settled by the
digest it is the prefix digests (about 4.9 s each of the 21.2 s above -- one read before
the pass, one confirming it held across it, one re-admitting the savepoint after it) and
`iter_from`'s scan to reach the resume seq (6.7 s), all of which walk the file without
decoding it. Section 7.2 removes the three digests on a unit that states a cut count,
which leaves the `iter_from` scan as the one remaining linear term. The fold
itself -- the 60 s the cold read spends -- is gone, and it is where the cost was: a
`ledger` state holding its full event tail is copied once per entry that moves the fold.

### 7.2 The cut counter -- the evidence both halves read

`<unit's store dir>/.cuts`, a decimal count, seeded `0` at `create`. Not named like a
history segment, so every segment walk and retention ignore it, and it goes with the unit.

A unit that states no count (made before the counter existed, or retired by a failed raise)
gets one from the next handle that appends (`store_cuts._adopt_cuts`): a fresh even value,
written under the append lock that every cut also holds, so no cut is in flight and the value
can equal no count the unit issued before. Without it a busy unit, which is never cut, would
stay on the digest path for good: its slot savepoints refused or never written, and every
resume walking it from its first record.

**What question it answers.** A warm continuation and a savepoint resume both have to prove
the same thing before standing on state folded earlier: that the records that fold consumed
are still the same bytes. The store's rule is that a committed line is never rewritten and
two recovery paths bend it -- an unreachable chunk group is dropped and closers are appended
from the cut, and a failed append is removed after its bytes reached the disk. Both leave a
file that is longer with a higher newest seq, which every stat and every seq comparison
reads as a plain append, while a record an earlier read folded now carries other bytes.

**Why a count is the right evidence.** A truncation is the only thing in this store that can
change a committed record, so counting truncations is exactly the signal. `store._truncate`
and `store._rollback_append` -- the two functions that perform the store's only mutations,
so no call site can forget -- bracket their bytes with it.

**A SEQLOCK, so the value counts cut PHASES rather than cuts.** `_open_cut` raises it to an
ODD number and fsyncs before the truncation; `_close_cut` raises it back to EVEN once the
bytes have settled. `read_cuts` reports nothing at all for an odd value, so a reader that
samples the counter anywhere inside a cut is told "not proven" instead of being handed a
value it could match again afterwards. Two equal readings therefore bracket a window in
which no cut COMPLETED, and a reading costs a few bytes whatever the log's size.

One raise would not be enough, and this is the subtle part. It brackets "a cut STARTED since
you last looked", which is not the question a reader is asking. A reader holds no lock, so it
can sample the raised value between the raise and the truncation, fold the records that cut is
about to remove, and find the SAME value again on its next read -- nothing raises it a third
time. It would compare equal and continue over bytes the cut replaced, and
`_persist_slot_fold` would persist that state, so the wrong fold would survive restarts.

**NO VALUE IS EVER ISSUED TWICE**, which is what every reading of this counter rests on: a
held count is believed because it could only have come from the state it was taken in. So
`_open_cut` advances from the number ON DISK (`_read_cuts_raw`, which reports an odd value
where `read_cuts` refuses to) rather than from what a reader would be told. An odd reading is
a cut that was opened and never closed -- a crash, or a close whose write failed -- and it
advances by TWO, staying odd and never landing on the even value readers held before that
cut. Where the file says nothing at all there is no number to advance from, so the count
starts again at an odd `time.time_ns()` (`_fresh_phase`), past any count a log reaches by
being cut. Counting up from one instead would close on `2`, which is the second cut of every
log and the value a savepoint written before the lost cut is most likely to hold.

**The old value is retired BEFORE the new one is published, in place, and that ordering is
what makes the counter durable on any filesystem.** `atomic_write` forces the counter's bytes
and renames it into place, but the NAME lives in the parent directory, and a directory sync
is not available everywhere: `fsync_dir` returns QUIETLY where the platform cannot express
one (Windows has no directory descriptor; some filesystems reject `fsync` on a directory).
That is the right contract for it and the wrong evidence for a cut -- a rename there is as
durable as the filesystem feels like being, so a power loss can keep the log's truncation and
lose the counter's new name, leaving the name pointing at the OLD inode and a reader coming
back to the PRE-CUT count beside repaired history.

So `_retire_cuts_inode` empties the existing counter in place first -- `truncate(0)` plus an
`fsync` of the DESCRIPTOR, which changes contents rather than any directory entry, so it is
as real as the device is and owes the directory nothing. An empty file is not a decimal
number, so `read_cuts` answers nothing for it. Both `_write_cuts` and `_unprove_cuts` go
through it, which means a lost rename and a lost unlink both come back to a counter that
proves nothing instead of one that proves the wrong thing. `_sync_cuts_dir` still runs and is
still required not to ERROR -- an `EIO` says the device refused a write, and refusing the cut
over that is cheap -- but its SILENCE is no longer load-bearing and nothing reads it as
proof. A cut therefore SURVIVES a directory that cannot be synced at all, rather than being
refused over it.

**One caller has nothing else holding it up, and it uses the strict spelling.** When the
emptying itself FAILS, `_unprove_cuts` has only an unlink left -- a directory change, and the
sole thing between the cut and a reader holding the count it removes. There the answer comes
from `_cuts_dir_forced`, which performs the directory sync itself and reports only a sync it
actually did, so a filesystem that cannot express one refuses the cut instead of passing it.
The lenient spelling stays everywhere else, because a cut refused for a missing directory
sync would refuse every cut such a platform ever makes.

The two ends are deliberately asymmetric. `_open_cut` must not be skipped: if it can neither
raise the counter nor retire it (`_unprove_cuts`, which unlinks the file or empties it in
place, needing no space on a full disk), it RAISES `CutUnaccounted` (`cut_unaccounted`)
and the cut does not happen -- leaving the file as it was, which the next open repairs
again. `_unprove_cuts`
reports success only for a retirement it PERFORMED and made durable, never from reading the
counter afterwards: `read_cuts` answers nothing for an UNREADABLE counter as readily as for
an absent one, so a counter another process holds open -- a Windows sharing lock denies the
replace, the unlink and the open together -- would certify its own retirement with its old
value still on disk, and come back the moment the handle closed. Cutting while a
reader can still read a count that certifies the removed bytes is a wrong answer that
persists; an uncut file is recoverable. `_close_cut` is best-effort and silent, because
failing is already safe: a counter left odd reads as a cut in flight forever, which every
reader answers with the digest or a fold from empty. That is also what a crash between the
truncation and the close leaves behind, so the failure and the crash get one answer.

**A refused cut is RETRYABLE, on every path, which is why `CutUnaccounted` is an `OSError`
and not a `CrewLogError`.** Every cut here is a recovery the caller is doing on its way to
something else -- the torn-tail truncation an `append` performs before it writes, the same
truncation in `CrewLog.open`, the unreachable-group drop in the interrupted-turn repair --
so the refusal surfaces as that caller's failure, carrying that caller's entry with it.
`writer._is_refusal` reads a `CrewLogError` as "declined on its own merits, retrying is
pointless" and the write-behind drops the entry; the causes that refuse a cut are storage
faults that CLEAR (a full disk, a read-only remount, another process holding `.cuts` open),
so reporting one that way would permanently lose a valid event a later retry would have
written. The truncation is refused either way; what changes is only what the caller is told
about trying again.

**The ROLLBACK path says something stronger: an unknown outcome.** The rollback's own bytes
are already in the file when `_open_cut` declines, so `_write_then_sync` reports
`IndeterminateAppend` -- not "nothing happened" but "something may have". The residue is an
unterminated tail the next `open` truncates, and the entry is still worth writing again.

Counting the cuts was chosen over never reusing a seq. A highest-ever-issued number stops a
reused seq being misread as new, but it does not tell the reader that records it already
folded were REMOVED: after the group-drop repair the reader resumes above a chunk the file no
longer holds and keeps serving it, so a continued fold stops equalling a fold from empty. The
property needed is not "seqs are unique" but "nothing I folded has changed".

**Three outcomes, on both halves.** `_folded_prefix_holds` for the warm cell and
`checkpoint._cuts_admit` for the savepoint read it the same way. Equal counts continue with
nothing hashed. A moved count folds cold. An absent, unreadable or ODD count is NOT PROVEN
rather than zero, and falls back to the digest -- reading absent as zero would be the
dangerous shortcut, because a counter deleted after a cut would then compare equal across it.

"Unreadable" includes TOO LONG TO CONVERT. The counter is a plain file anything on the host
can write, and CPython refuses to turn a decimal string past its integer-conversion limit
(4300 digits by default) into an `int` -- while `str.isdecimal` says yes to every one of
those digits, so the guard in front of the conversion passes it through. `read_cuts` catches
that and answers nothing, because a `ValueError` would surface in a reader whose only
question was whether a cut had happened and fail the whole fold.

**Upgrade story.** Nothing migrates and nothing is rewritten. A log from before the counter
carries none, which reads as not proven, so it keeps being settled by the digest exactly as
section 7 describes; its first cut creates the counter and every read after that is cheap. A
log created by a build with the counter is cheap from its first entry.

**What it narrows, accepted.** For a unit with a counter the proof is "nothing the store does
changed these records", not "these records hash the same". So a same-length in-place rewrite
that is not a cut -- a hand-edit, a file-sync tool, corruption -- keeps the count and is
served warm, where the digest would have caught it. The store performs no such mutation and
nothing else in it defends against one; the alternative is paying the digest on every read.
`test_crew_log_cut_counter.py` asserts that divergence directly, so a build that reinstates
the hash fails there rather than changing the trade silently. Away from a cut the counter is
an optimisation token and a write fault costs only speed -- `_seed_cuts` at `create` is silent
for that reason, since there is nothing to protect yet and a create that refused over it would
refuse a good log.

**What it does not fix on the cold path.** A warm continuation carries a resume point
(`ResumePoint`, held as `_SlotMemo.resume`) naming the byte offset in the newest unit's
segment where its fold stopped, vouched by that unit's cut count and the seq at that
offset. `CrewLog.iter_from`, given a point it can confirm, opens the segment at that
record and decodes only what follows, so a warm continuation does not walk the prefix
below its resume seq. The point is dropped and the full walk restored when the cut count
moved, the segment was retention-dropped, the offset no longer frames the expected seq, or
the point's seq disagrees with the one reached. So `CrewLog.iter_from` decodes every
record of the segment and discards those below the seq it was asked for -- a read of a
20,000-entry log decoding 20,020 records to yield one -- only on the cold or
first-continuation path, not on a steady-state warm poll.

## 8. The pull-request holders -- the second fold across logs

`crew_log/holders.py`. The session tree above answers "who created whom". This
answers "which session is holding pull request X", and it is a separate reader
because neither the tree nor a single log's fold can answer it alone: the
question needs the references (a scan of prose) AND the lineage (the tree's
fold), combined under one rule.

**Why recency alone is wrong, and why the rule lives here.** A reader that takes
the session with the newest mention gets the wrong answer whenever a conductor is
involved: a conductor names the pull request every time it checks on the worker it
dispatched through `session_create`, so by recency it owns every row it supervises
and the worker actually holding the work is never named. Mention count does not
rescue it -- a conductor patrolling on a timer out-mentions a worker that pushed
twice. So the lineage is applied BEFORE the ranking (`fold_holders`, pure):

1. The candidates for a reference are the sessions whose text NAMED it.
2. Any candidate that is an ANCESTOR of another candidate is dropped. A conductor
   supervising a worker that named the same pull request is that worker's
   ancestor, so it leaves the running. A conductor that named a pull request NO
   descendant of its own named is NOT dropped: it is then the only session that
   knows about it, and reporting nobody would be worse than reporting the session
   that actually spoke.
3. The newest mention among the survivors wins, ties falling to the larger count
   and then to the slot key, so two scans of the same files agree.

Ancestry is the TREE's relation and not a second opinion about it: an edge is
followed only where `fold_tree` followed it -- onto a slot with a log of its own
-- and a slot the fold marked as lying on a cycle is never walked through. That is
why this module imports the tree instead of re-reading `session/opened`: two
readers with two folds would disagree about who created whom, and a person moving
between the pages that use them would see two answers. The answer carries the
owner's CITED creator even where the tree could not follow that citation, for the
same reason `TreeNode` retains it -- the citation is the child's own record, not
the fold's verdict on it.

**What counts as a reference.** Text entries only: `message/received.text`,
`message/sent.text` and `message/chunk.delta`. Tool arguments are hashed in this
store (section 2), so a pull request named only inside a tool call is not
recoverable from the log and is deliberately not guessed at. ONE spelling is read:
the full pull-request URL, whose `/pull/<number>` path says the number is a pull
request. The short forms are both refused. A bare `#number` names no repository,
and numbers are per-repository, so it would join a session to whichever repository
happened to share it. `owner/repo#number` names a repository and still does not
say what the number IS: the forge spells an issue and a pull request identically
in that form, and only an API call it cannot make could tell them apart, so
reading it would attribute a holder to an issue -- a reference to a pull request
that does not exist. A wrong kind, like a wrong owner, is worse than no answer.

The number must END its own path token, and the scheme must BEGIN one. The pattern
is applied to arbitrary prose and matches anywhere in it, so each end needs the
same boundary: without the trailing one, `/pull/123abc` -- which addresses no pull
request -- reads as a reference to 123, and without the leading one
`xhttps://github.com/o/r/pull/42`, an ordinary typo, matches one character in and
names a pull request the text does not address. One refused class covers both: the
characters that CONTINUE a token, being letters, digits, `_`, `-`, `~` and the `%`
of an escape. Everything else ends or leads a token and is not read, which keeps
`/pull/123/files`, `/pull/123#discussion_r1`, `/pull/123.diff`, a link at the end of
a sentence, and one led by a space, a bracket or a quote. The trailing refusal
includes a following DIGIT, so a run longer than the number bound cannot be re-cut
into a shorter valid number to satisfy the boundary: it arrives whole at the bound
that refuses it.

A repository's identity is CASE-INSENSITIVE at the forge, so owner and repository
are lowercased where a reference is constructed. That is one place rather than
two: normalising in the parser and again in each lookup lets a later call site
forget, and the failure is silent both ways -- two casings of one pull request fold
as two references, and a caller spelling it differently finds no holder for a
reference that was found.

A reference is stitched across an oversize body's slices. A body too large for one
line is written as a run of `message/chunk` entries (section 2), and a URL can
straddle any two of them, so scanning each slice alone loses it while reporting a
complete answer. Each slice therefore carries forward the tail of the slice before
it, `REFERENCE_STITCH_CHARS` of it, which is longer than the longest reference the
bounds below admit. The carry is kept with the segment's read position, so a scan
that stopped on its byte budget resumes the stitch rather than dropping the pair it
stopped between. It is reset at every record that does not continue the same run --
a different `turn` or `step`, an entry of another type, the citing entry itself --
because two unrelated bodies joined end to end could spell a reference that
neither of them contains, and a fabricated holder is the same defect as a lost one
wearing the other sign.

A run of slices with NOTHING after it is held rather than folded. The store writes a
body's slices and the entry citing their seqs as one group, so a run with anything
after it was completed, and a TRAILING run is a group whose citing entry never
landed -- `store._orphan_chunk_offset` calls exactly that run unreachable and drops
it, because no entry names those seqs and the message the body belongs to has no
record at all. Folding it would report a holder for a message with no record, and
report it complete. The run is HELD and not discarded: its references accumulate
apart from the segment, and they are kept ACROSS scans rather than for the duration
of one read, so a scan that caught a group mid-write folds it on the next call.
Discarding would lose an ordinary oversize body's references for good, which is a
worse answer than the one the hold prevents; rewinding the read position to the
run's first slice instead would stall the scan outright, because a body can be
larger than a whole scan's byte budget and every later scan would re-read the same
bytes without ever reaching the citing entry. The position advances past a held
run; what is held is what it contributed.

A record this reader SKIPPED does not close a run. A damaged but terminated line
carries no type, so it says nothing about whether the citing entry landed, and
treating it as the end of the group commits exactly the unreachable slices the hold
is for.

Each name is bounded too, at the forge's own limits (39 characters for an
owner, 100 for a repository), and that bound is a RETENTION bound rather than a
parsing nicety: a reference is cached for as long as its segment exists and the
cache bounds only the COUNT per segment, so without it one entry of untrusted
prose is a single 60 KiB reference and a segment's worth would pin tens of
megabytes in a scanner every reader shares.

**Bounds.** Unlike the tree, this reader cannot answer from a log's head, because
a reference can be named on any line. It is bounded by RESUMING instead. Each
segment's read position is cached with that segment's identity, so an untouched
segment costs one `stat` and a live session's appends cost only the bytes
appended -- `SCAN_BYTES_PER_SEGMENT` of them per scan, so a cold log of any size
is absorbed over several scans rather than blocking one. A scan that left bytes
unread says so, so a partial answer never reads as a complete one, and the unit
listing is the tree's own capped listing, so the two readers admit the same
population. That completeness flag travels IN the reading the scan returns
(`ReferenceReading`, `HolderReading`) and is computed under the same lock that
produced the data. It is deliberately not a property of the scanner: one scanner
instance serves every reader in the process, so a flag read in a second, unlocked
call could be another reader's, and a truncated answer would then be handed over
labelled complete. Over the unit cap counts as incomplete for the same reason a
byte budget does -- a truncated set of units and a truncated set of bytes both
mean the answer is not the whole store. A store fault is reported as an empty
answer that is incomplete, because "nothing was readable" and "nobody holds
anything" are different facts and only the second is safe to render. The same rule
runs one level down: a unit whose segments could not be listed, a segment whose
bytes could not be read, and a header that could not be read all make the reading
incomplete, while a header that WAS read and refused does not, and neither does a
segment retention deleted off the front -- its entries are gone from the store, so
an answer without them is complete.

A fault must never arrive as an ABSENCE, and the store's own helpers are where that
happens. A segment whose `stat` FAILS is the same rule at file level: the listing
just returned it, so the file is there and could not be read. Only
`FileNotFoundError` is the absence -- retention took the entries with it -- and every
other error is a fault. Asking `exists()` instead answers False for both, reporting a
readable-but-unread segment as one retention removed.

An announce record that is THERE and unreadable is the same rule in the lineage
fold: what it said about the session's creator is unknown rather than absent, and a
missing creator edge is the one shape that stops the ancestor rule dropping a
supervising conductor. The verdict is CACHED -- the log is append-only, so those
bytes cannot become readable and re-reading them every scan buys nothing -- and it is
served as a fault every time, which a cached absence would not be.

The store REFUSING to name a unit is the same fault, and it costs that unit alone.
The refusal is not an `OSError`, so it left the reference fold entirely and the outer
guard answered with no holders at all -- one unreadable unit throwing away every
healthy unit's work. It is reachable two ways. A header can hold an id the store will
not address, since a unit directory is named with a readable fold of the id plus a
digest of the whole of it and the fold turns a path separator into `_`, so a
hand-written directory and header can agree on the name while the id stays unusable.
And the root itself can be refused, for a data home this process may not read, which
has nothing to do with the id.

EVERY segment's own header is checked against the unit holding it, not just the
oldest. A segment's session is otherwise taken from the DIRECTORY, so a file whose
header names another session has its entries folded into this one's mentions while the
reading calls itself complete -- a holder for work the session never touched. The
oldest segment is already refused that way when its id does not fold back to its
directory, which is what leaving the rest unchecked made uneven. The check reads the
header from the same open file as the records rather than from a second look at the
path, since a separate read leaves a window in which the file the header vouched for
is not the file whose records are folded. A refusal is permanent, like a record that
could not be delivered: the answer is a property of the bytes, so re-reading reaches
the same one. A first record still being WRITTEN never reaches the check -- it has no
terminator, so the read stops on it as an append in flight.

Ancestry is walked to a bound of the NUMBER OF NODES, which is the longest simple
path there can be, and repeats are refused separately. A fixed floor is wrong in the
one direction that matters: a chain deeper than it stops the walk, the candidate is
not recognised as an ancestor, and it survives the descendant filter to win on
recency -- a wrong holder on an answer that still calls itself complete.

A fault is reported by the read that FAILED, never by a second look. `unit_dirs`
returns whether its listing failed alongside what it listed, and both folds take that
flag: a reader of its own cannot stand in for it, because `iterdir` yields as it goes,
so an error surfacing after the first entry escapes any probe that draws one entry and
stops, and even a full re-listing answers for a different moment than the listing did.
Whatever the listing had in hand is returned WITH the fault rather than discarded:
those directories were read, and the flag says the answer is short.

An ABSENT root is not a fault: a store with no sessions directory holds no sessions,
and an answer without them is the whole truth. A root the store REFUSES is one,
because resolving it is itself a read, and the refusal happens inside the listing
call, so it arrives as that call's own fault.

The same rule holds one level down, where `oldest_segment` answers an unreadable unit
directory with the value it gives a unit that has no segment. Both folds probe there,
on the empty path only so the ordinary case pays nothing, through one shared helper --
two copies of that judgement would be the two folds disagreeing again.

A header that could not be READ is the same rule one layer in, and the cache is
what gives it teeth. `read_head` answers an over-cap or unparseable line 1 with the
same "no header" it gives a file whose header has not been written yet, and that
second case is an ordinary transient: the emitter creates the file and appends the
opening record in two writes, so a read can land between them. The tree CACHES its
per-unit verdict, so blurring the two turns one damaged header into a silent
omission re-served on every later scan for as long as the file's identity holds.
The two are told apart by asking whether the file holds any BYTES, and a faulted
header is not cached at all. A header that parsed and was then refused is neither
case: it was read, and the refusal is the answer it gave.

Segments missing off the FRONT and missing from the MIDDLE are different facts.
Retention deletes whole segments off the front, and those entries are gone from
the store, so an answer without them is the whole truth available and is complete.
A segment gone from the middle is damage: the entries around it are still here, so
the sequence itself says some are absent, and the store puts each segment's
first-seq in its NAME so a reader can tell the two apart from the listing alone.
Seq runs contiguously inside one segment, so the segment following one whose
highest entry is `max_seq` must start at `max_seq + 1`; a higher start is the
hole, and the reading says incomplete. The number is read from the entries this
scan already framed rather than derived from a count of them, because only the
records know how the writer numbers a segment's header -- a count-based rule
reported an ordinary rollover as damage, which is worse than the hole it finds.
A segment this scan did not finish is not judged at all: its highest seq is short
by whatever went unread, and not finishing already makes the reading incomplete.

This reader asks the framing layer for records INTACT, and stops a segment at the
first one that cannot be delivered. The alternative -- a reader that skips such a
record -- drops it in full, terminator included, so its bytes never reach the scan
and cannot appear in what the scan counts as consumed. Any position cached past it
is short of the record, and every later scan reads the records after it again and
adds their mentions a second time, inflating the very count the fold breaks ties
on. There is no trustworthy position to cache past a record the reader never saw,
so the segment contributes nothing, the reading says incomplete, and the segment is
not read again: the abort repeats identically, and the log is append-only, so
nothing ahead of that record will ever be rewritten. The writer refuses to produce
an over-cap record, so reaching this at all means the file was written by something
else.

The question "was this unit retired between the scans" is asked of the UNIT, never
of its slot. A slot present in the lineage says only that SOME unit holds it now,
and a slot is reused the moment a new session takes the vacancy, so a probe keyed
on the slot skips exactly the retirement it is looking for whenever the vacancy was
filled -- which in conductor mode is the normal case rather than the exception.

The window is applied on the way OUT and never while caching. A read position
advances on the bytes CONSUMED, not on the records kept, so filtering while
caching would step past a record without storing it and no later scan could
recover it -- one windowed call would permanently hide those references from every
unwindowed reader sharing the scanner, and report the result as complete.

For the same reason there is NO per-call narrowing of which entry types are
scanned. `since` needs no extra cache key, because a moment is already stored per
reference, so it can be applied on the way out. An entry-type filter cannot: the
cache stores a reference, not the type that produced it, so narrowing on the way
out would need the cache keyed by type and triple what it retains, and narrowing
the SCAN instead would poison the shared cache exactly as a cached window would.
`TEXT_TYPES` is always what is read.

A unit RETIRED between the two scans is the one race the flags above do not cover,
because neither half faults. Its mention is captured by the reference scan while
its lineage node is missed by the later one, and a mention with no node is the one
shape that defeats the ancestor rule -- the candidate cannot be dropped as anyone's
descendant, so a supervising conductor survives the filter and wins on recency.
A missing node alone does not establish it, since the ordinary cause is a log with
no `session/opened` record at all; what separates them is whether the unit is still
there. So the probe is one existence check per mentioning slot that has no node,
usually none at all. Reordering the two scans is not the fix it appears to be:
taking the lineage first trades a retirement for a unit ADDED in the same window,
which leaves the same shape, and a session appearing is constant while a retention
deletion is rare.

The cache is validated exactly as the tree's
head cache is and for the same reasons: the store never rewrites a written line,
so bytes already read are immutable while the segment exists, and `(st_dev,
st_ino)` alone is not an identity because a filesystem hands a freed inode number
to the next file it creates. A segment SHORTER than the position we read to is not
the file we read, whatever its inode says. A frame with no terminator is the tail
of an append in flight: it is neither parsed nor counted, so the next scan reads
those bytes again once they are complete.

The completeness a holder answer carries is BOTH scans': this section's references
and section 6's lineage. The lineage half matters more here than anywhere else the
tree is read. A lineage read that faulted drops one unit's creator record silently,
so a conductor stops being recognised as its worker's ancestor, the ancestor rule
stops dropping it, and the conductor -- which by recency almost always wins -- is
reported as the holder. That is a confident WRONG owner rather than a missing one,
and it is why the tree reports the completeness of its own scan
(`SessionTree.reading`) rather than only its nodes. `snapshot` keeps returning the
nodes alone for the pages that render lineage as decoration, where a missing edge
reads as "no creator known" and costs nothing.

**The readers.** Both are synchronous and blocking by construction: they list
directories and read files. A caller on an event loop hands the scan to a worker
thread. The scanner guards its own state with a lock, so nothing further is needed
to share one instance between callers.

## 9. Deliberately not here

- **An app-facing grant for the holder projection.** A `permissions.prHolders`
  key and an `AppContext` reach would be public app-kit schema: once released a
  third-party manifest may declare it, so the payload shape is fixed from that
  moment and a first consumer wanting a different one gets a version rather than a
  fix. No in-tree consumer exists yet, so nothing would exercise the shape it
  committed to. The grant lands with the first consumer that reads through it,
  where the shape is answerable rather than guessed.
- **A savepoint on disk for THIS fold.** Section 7's savepoints carry a fold's
  state beside the log it came from; this scan's state is a per-segment read
  position and reference set held in memory and keyed by session, which is
  already the shape such a file would carry, so persistence stays additive.
- **Crew-kind folds.** The crew kind has writers (`on_crew_dispatch`,
  `on_crew_report`), but no crew-kind fold reads their entries yet.
- **Subagent lineage and fork pointers.** A `subagent/spawned` entry's `ref` is
  resolved on the page like any other citation. The session tree (section 6)
  folds the `session_create` edge only: a `spawn_run` subagent has no session
  log of its own to record a parent on, and a fork stamps no creator.
- **SPA rendering.** The client lives under `website/src` (`hooks/websocket/sessionProjection.ts`, `slotProjection.ts`); this module specifies only the frame shape it reads.
- **`turn/completed` carrying `attempt`.** It does not, so a fold cannot pair a
  completion with its start by field. The pairing is positional: a `turn/started`
  opens the current attempt at that ordinal and the next `turn/completed` for it
  closes whatever is open, which is what the file supports.
