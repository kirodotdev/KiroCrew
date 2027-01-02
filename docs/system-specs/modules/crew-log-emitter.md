# Session Crew log Emitter

`crew_log/emit.py` turns the gateway's ACP turn lifecycle into the append-only
per-session crew log `kiro_crew.crew_log` keeps for each ACP session id. It is a **writer
only**: it owns which facts matter and where they are known, not storage or its layout.

## Who owns what

The emitter is three parts, and the line between them is where new work goes:

| Module | Owns | New work that belongs there |
|---|---|---|
| `crew_log/emit.py` and its `crew_log/emit_*.py` owners | every `on_*` entry point and what each fact records; the open-handle cache that is the writer's `open_unit` adapter; the child-origin pins; the supersede repair, and the settlement of a job the writer rejected at its ceiling; `reset_caches`, `flush`, `drain_for_shutdown`, `live_turn` and the loss counters as the public surface | a new lifecycle fact, field or emitter, in the owner the table below names |
| `crew_log/writer.py` | `CrewLogWriter`: the per-unit buffer and its order, retention and backoff, the refusal rule and the failure given up alone (`crew_log/writer_failures.py`), the memory ceilings, the `write/dropped` loss marker, the inline path, stall reporting and the shutdown drain, all paced by one frozen `WriterLimits` (defined in `crew_log/writer_limits.py` and re-exported here); `WriteJob`, whose named constructors (`append`, `opening`, `follow_on`) select a row of the writer's policy table; the writer lanes that drain different units side by side, one unit per lane at a time; and `WarningBudget`, the one rate-limited failure report the writer and the emitter share, defined in `crew_log/writer_warnings.py` and re-exported here | how an append reaches the file |
| `crew_log/turn_tracker.py` | `TurnTracker`: each live turn's record (its step and call ordinals, whether its closer is owed), the settle-once tool registry, the attempt counts, the supersede repair's debt, and the never-evict-a-live-turn rule the emitter's own caches are trimmed by | per-turn bookkeeping |

`crew_log/emit.py` is the emitter's import path and patch surface: a `kiro_crew._facade_mirror`
facade over the owners below, lowest layer first. It binds every name they define and serves the
nine module globals they rebind with `global`, so `kiro_crew.crew_log.emit.<name>` is the object
the code reads and a patch through it reaches every owner holding the name
(`test/test_emit_facade.py`). A function that rebinds or reads the installed writer, tracker or
warning budget (`_writer_instance`, `_tracker_instance`, `_warnings_instance`, `_next_limits`),
the child-origin loss counters or `_child_liveness` belongs in `emit_runtime`, because a
`global` write lands in one module's namespace.

| Owner | Owns |
|---|---|
| `crew_log/emit_state.py` | `enabled`; the boot-path import gates `_crew_log` (storage) and `_note_eager` (the eager fold's wake); the session kind and the two sources; `session_id_of`; the process-wide maps and `_lock`, which guards them |
| `crew_log/emit_tree.py` | a slot's lineage (`slot_previous_store`, `_durable_previous`, `_candidate_is_same_slot`, `_parent_citation`); the `_record_session_tree_*` folds that advance the in-memory session tree after a commit (the fold of an adoption or a release also flags every pending scratch mount admission, `agent_scratch_trees.lineage_moved`, so a spawn mounting a shared work directory weighs its owners again); the settled signal `_TreeSettle` and `awaiting_commit` |
| `crew_log/emit_runtime.py` | the installed writer, turn tracker and warning budget and every function that rebinds or reads them: `reset_caches`; the handle cache that is the writer's `open_unit` adapter; `_write`, `_submit`, `_hand_over` and the settlement of a job the writer rejected at its ceiling; the supersede repair; `flush`, `drain_for_shutdown` and the loss counters; `live_turn` and `asking_turn`; the child-origin pins and `child_origin_attempt`; `on_session_closed`; `_release_landed_handle`, which lets a cached handle go once an entry has landed |
| `crew_log/emit_text.py` | `_safe_text` and `safe_work_fields` (redaction), `_clip`, the one-line fit checks, `_append_body_entry`'s `message/chunk` slicing, `_payload_digest` |
| `crew_log/late_writes.py` | where a write of a carried fold (the ledger, the work board, its relay, the crew panel, the dashboard's values, records, refusals, goal and waiting snapshots) lands once its slot may have moved on: the carriers this process committed (`note_carried`), whether a later unit carried one of the writer's folds, the named unit is closed `superseded`, or a later unit's log holds a carry an earlier process wrote, read once per unit per process (`carrier_after`, `_read_carries`), the folds an entry type feeds (`folds_fed_by`), the hand-over of the writer job to the slot's newest unit, and its requeue onto the slot's lane for a unit claimed with no slot key (`hand_to_carrier`), and the ledger job's `Receipt` (the unit and seq the entry landed at); its docstring lists which entry types hand over and which stay in their own unit |
| `crew_log/emit_session.py` | `on_session_opened`, `on_session_adopted`, `on_session_released`, `on_session_spawned`, `on_class_observed` and `on_open_tab_unrestored` |
| `crew_log/emit_carry.py` | the slot carry that follows a create (`set_session_key_probe`, `_queue_slot_carry` through `_close_superseded`), its stand-down for a slot holding a session-tree or creation record (`_holds_tree_record`) and its keep of an older unit holding an entry no carry holds (`_uncarried_holders`) |
| `crew_log/emit_turn.py` | a turn's start and end; messages, request configuration, the composed context, steps, tool calls, approvals, the plan, model selection and compaction; `close_open_tool_calls`; `background/completed` |
| `crew_log/emit_children.py` | `subagent/*` entries on the dispatching session's log, and `dismiss_child` |
| `crew_log/emit_surfaces.py` | ledger, object, work, panel and dashboard entries, change cards and guides, an app's own guest entries (`on_app_recorded`, `app_entry_fits`), and their `*_entry_fits` checks |
| `crew_log/emit_crew.py` | the crew kind: `on_crew_dispatch` and `on_crew_report` |

Both collaborators are built on first use and never at import, for the boot-path rule
under "Storage runs off the event loop"; `reset_caches()` retires both -- the writer through
`CrewLogWriter.close`, which waits a bounded moment and then discards what it could not
write -- so the next use builds fresh ones, with test `WriterLimits` when the reset is given
them. The writer's two seams each have two adapters: its executor is the one-worker-per-lane
crew-log pool in production and none in a test, where every pass runs on the caller's
thread paced by an injected clock; its `open_unit` is the emitter's handle cache in
production and a fault-injecting opener over a real temporary data home in a test.

The loss counters (`dropped_writes()`, `overflow_writes()`, `buffered_writes()`,
`peak_buffered_writes()`) are O(1) reads of counters the writer keeps, because producers
read them around each record on the event loop while a backlog may be large. How many
sessions are still owed a `write/dropped` marker scans the backlog, so only the shutdown
drain's report reads it.

The emitter defaults **ON** and is switched off by `KIROCREW_CREW_LOG=0`
(`constants.crew_log_enabled`, read per call, case- and space-insensitive: unset,
empty or a truthy value `{1, true, yes, on}` leaves it on; `{0, false, no, off}` turns it
off, and so does any other value, which is logged once as unrecognised). With the flag
off no per-session crew-log unit is created and no emitter call reaches the storage library. The shared `crew-log` root is still
pre-created by `ensure_data_home()` as a security boundary, and member-kind logs are governed
independently by [member-event-log.md](member-event-log.md).

There is ONE flag. There is no streamed-delta emitter for a second one to gate, for the
reason "Bodies, and the flag" gives below.

**Off is free, not merely silent.** Every entry point that hashes a payload or redacts a
body checks the flag ITSELF, before doing that work -- `on_tool_called`,
`on_tool_completed`, `on_message_received`, `on_message_sent`,
`on_request_configured`, `on_approval_requested`, `on_plan_updated`. Hashing is proportional to payload size and
redaction walks the whole body, both once per frame on the event loop, so leaving the check
to the writer would charge a user who switched the log off for work it then discards.

## Identity

The crew log key is the **ACP session id**, not the slot key. A slot outlives its ACP
session: an agent switch, a model switch, or a project change calls
`SessionLifecycleService.reset`, which pops the live session and lets the next turn cold-start a
fresh one. When that reset cleared the conversation the successor has a new id and a new
crew log; when it did not, the next cold start resumes the same id via `session/load`, so
`CrewLog.exists` decides between create and open and a resumed session never truncates it.

A create that a slot's PREVIOUS crew log already exists behind is the supersede case, and
the successor records it: `session/opened.data.previous = {sid}`. Three sources answer it, in
order, and each covers a window the next cannot.

FIRST, the store the slot last handed to a `session/opened`, recorded on the slot as that
entry's edge is spent. It is first because it is the only source that can name a crew log whose
unit is not on disk yet: `on_session_opened` hands the create to the writer thread, so between
an allocation and that job running there is no unit for any reader to find, and a slot's second
allocation inside that window would otherwise name the crew log before the first one and leave
it cited by nobody.

SECOND, the slot's own newest unit IN THE STORE: the units whose header names this slot,
ordered by the `previous` edges those units already recorded, with the crew log nothing cites
being the one the slot is on (`session_tree.slot_chain_head`). This is the DURABLE source, and
it is what a gateway that restarted has: the record above died with the process that held it.
This read has THREE answers, and the third is the load-bearing one. A unit naming this slot is
the answer when exactly one unit of the slot is uncited, or when exactly one uncited unit
records an edge. "No crew log" covers a slot with no unit, a store that is not at the name --
nothing is held by a directory that is not there, and that is the ordinary launch of a crew log
switched off -- a slot whose uncited units all STATE they have no predecessor, and a slot with an
uncited unit whose announce was read and says NOTHING about a predecessor either way, which is
the state every store written before these keys existed is in. Anything else is
UNDECIDED: a listing that could not be made, a unit that would not read, an uncited unit whose
announce was never read at all, an uncited unit whose announce RECORDS an undetermined
predecessor, more than one uncited unit recording an edge, a cycle. The
listing is taken STRICTLY for that reason: an ordinary one silently omits
a unit whose header will not prove while it already holds entries, and omitting the newest one
makes the unit before it look uncited.

Those five states are what the fold branches on, and they are exhaustive over what an announce
can say: it NAMES a predecessor, STATES there is none, STATES one it could not determine, was
not read at all, or was read and said nothing. The last two are both silences and they get
OPPOSITE answers, which is the distinction this read turns on. An unread announce refuses,
because it becomes readable later and the refusal costs one citation. A silence the announce
itself carries never becomes anything else, so refusing on it would be permanent -- no edge
would ever be written, each create would add one more unrankable unit, and the caller's next
source would stay suppressed for the life of the slot; it hands over instead, which is also how
such a store starts describing itself, with nothing rewriting the units already on disk.

UNDECIDED writes NO edge -- but it DOES write
`previous_undecided` on the announce, and a store the read proves is the slot's first writes
`previous_none`. Neither is decoration, and neither meaning may rest on a key being ABSENT: the
two silences above are byte-identical without them, so the state that must refuse would read as
the state that may be passed over, and a later fold would elect the unit before it, writing by
another route the citation this read declined to guess. It must not fall through to
the mapping, which is the source this read was preferred over, and it must not be broken by
`header.createdAt`, a wall
clock that hands the newer crew log the earlier stamp after a backward step. One citation lost
while a record is incomplete is recoverable by the next allocation; a wrong one in an append-only
entry is not -- but UNDECIDED must not be answered where it would be PERMANENT either, which is
why a store recording no succession hands over rather than refusing. Nothing latches a refusal:
the listing re-checks a child it could not prove on
every call, so the read answers again as soon as the bytes do. The read is BLOCKING (a listing
cached against the root's identity, plus a line pair per unit of the slot) so the turn coroutine
hops a thread for it, and it is keyed by the
SLOT rather than the session key, which is what a unit's header records.

THIRD, `SessionManager.mapped_sid`, the slot's session mapping read without pruning, for a slot
the store says has NO unit at all -- its first crew log, or a launch with the crew log off. An
UNDECIDED store read does not reach it, and neither does a decided-empty one whose edge is TAKEN
inside that pending window: allocation holds the prior
resumable id in the mapping deliberately, so that a restart can still resume it, and the mapping
is then a generation behind. Latching it would make two successive crew logs cite one
predecessor while the crew log between them is cited by nobody -- the one chain gap a walker
steps over with no signal, since both neighbours are well formed. That combination is reachable
on an upgraded slot whose crew logs all predate this edge: the store has no succession to order
them by, so it answers "no succession", and the mapping is the only source left -- which is
exactly why it must not be cited while it is knowingly holding the older generation. The log
records a break for that one create instead, and only when the mapping names an id at all, since
a break claims a predecessor EXISTS.

The window is asked about at the TAKE and not at the read, and the placement is the whole
correctness of it. The marker saying replay is owed is an attribute of a live session, and this
read runs before the turn's session is allocated -- so asked from there it answers "no replay
owed" both when none is owed and when there is no session to ask, and the second is a COLD
START, which is the restart the durable tier exists to survive and the state in which the
mapping is most likely to be holding the older generation. So a mapped id comes back flagged
provisional, and the slot downgrades it to a break as the edge is handed to an entry, where a
session exists and the answer means what it says. The flag rides with the id and not beside it:
the slot's own record outranks a mapped id, and a latch whose record wins drops the flag with
it, because what is latched is then this process's own statement rather than the mapping's.

The DECIDED empty splits in two, and flattening them writes a false statement. Either the store
holds no unit of this slot at all, so the absence of a predecessor is the whole truth and the
entry may STATE it; or it holds units it could not rank -- units written before these keys
existed, several each stating they start the chain -- where the mapping coming back empty says
only that the mapping had nothing to give. The second is no finding about the slot, so that
create writes NO predecessor key and reads as the legacy silence it is. Reported as a finding it
would have a log with earlier siblings declare itself their chain start, which a later fold is
then entitled to pass over. Only the COMPLETE absence reaches `previous_none`.

The reason travelling with the id carries the same three values for the same purpose: a
determination either way, or nothing determined. A latch that could not read the store carries no
information about its CONTENTS, so a later latch that read it successfully supersedes that
refusal -- left standing, the entry reports a predecessor as existing-but-unnameable for a slot
the gateway determined has none. A later latch that determined nothing may erase a refusal, which
loses one break and writes nothing false, and may never manufacture the statement neither latch
made.

The Discord and Telegram dispatchers open their
OWN sessions' crew logs (`messaging.dispatch_crew_log.open_turn_crew_log`) and hold no slot record to
prefer, so they take the ALLOCATION's own capture of the mapping: `SessionAllocationService`
reads `mapped_sid` inside the registration's critical section -- under its lock, before the
new sid is mapped -- and stamps it on the registered session, exposed as
`SessionManager.allocation_predecessor(key)` for the caller to consume after the claim. A
read taken before `get_or_create` could be staled by a concurrent turn on the same key that
allocates an intermediate session and has it recycled while the reader waits inside the
allocation for the turn permit; the boundary's own capture cannot be. The capture stands where
the dashboard's slot record does, AHEAD of the store, because it too names a store whose create
is still queued to the writer. It is still a read of the mapping, so the two limits of this
fallback apply to it, and the store tier answers them for a key with no registered session
(`messaging.dispatch_crew_log.predecessor_edge`). The store is read BEFORE the claim, off the loop, and
only when no session is registered for the key (`store_predecessor`): the opener must not
suspend between the claim and the create, and a warm turn must not pay a store listing. After
the claim a non-empty capture is cited unless the live session owes a history replay -- asked
there, where the session exists -- and otherwise the store's answer becomes the edge with the
same three determinations the latch carries: a named unit is cited, a store with no unit of the
slot states there is none, an undecided read or a mapped id inside the replay window records a
break, and units the store cannot rank state nothing. So a restart whose mapping entry is gone
cites the unit the slot was on instead of writing the legacy silence, and a channel slot's
first store says so. What the store tier does not reach: a successor started behind a
registered session (a recycle, a dead provider), which reads no store and hands over the
capture alone as before, and a successor a concurrent claim registers between the store read
and this claim, which that answer predates.
`mapped_sid` rather
than `resumable_sid`: the latter asks "can this id still be resumed", so it stats the ACP
transcript on the calling thread (a sync store read the turn coroutine must not make) and
PRUNES the entry when that file is gone or empty, which erases the id exactly when the two
stores disagree -- and a crew log unit outliving a truncated ACP transcript is the unit whose
tail most needs closing. A successful resume answers the same id, so the emitter compares and
writes no self-edge. This is the read side's only way to join one slot's crew logs in order;
`resumed` cannot, since a superseded session has a different id and therefore a different
unit.

`owner` and `agent` are header fields, written once at create time. There is no turn id in
the repo, so a turn is identified by its message boundary, `len(slot.messages)` at turn
start, and every entry of that turn carries it as `data.turn`. That ordinal, plus
`data.step` on a tool call, is the grouping identity: both are known at emit time, so an
entry answers what happened in its turn on its own. The envelope's `thread` field is left
unset here -- see "Reconnect is not resume" below for what it is for.

## Emitted facts

| Fact | Site | Data |
|---|---|---|
| `session/opened` | after `get_or_create`, on create or re-attach only -- the dashboard runner on every turn, and the Discord and Telegram dispatchers for their OWN sessions (`messaging.dispatch_crew_log.open_turn_crew_log`, before `TurnDriver.run`; a dashboard session resumed into a chat is left to the runner that holds its lineage), and both message cron dispatch sites for a persistent job's session and each sequence step's (the same `open_turn_crew_log`, after the claim and before the prompt; slot = `cron_tab_name` of the key, `cron-<id>` (what a dashboard turn in the job's tab records) or a step's `cron-<id>-<agent>`, and what `session_ledger.canonical_slot` folds a session-less read of the `cron:` key to, so the post-compaction reinjection's snapshot finds the run's ledger; a root, no `previous` and no class; a stateless run, keyed anew on every fire, opens none) | agent, slot key, model, `model_requested` when a tier resolved one, cwd, `resumed`; `session_key`, the key the session's turns run under (the dashboard runner's: the key its turn acquired the session under, the slot's effective session key; the channel dispatchers' and the cron dispatch sites': the conversation's or job's own key), which the slot carry joins for the ledger; `minted: true` only when the opener's live provider handle (`provider._client._handle`) got this id from its own `session/new` (`kas_record_retirement.minted_session`; the dashboard runner and the channel/cron opener pass it, a `session/load` handle never records a mint), which a chat delete reads back (`store_units.unit_opened_minted`) as the proof that the KAS record is the chat's own to delete; `previous {sid}` on a CREATE whose slot already wrote a different crew log, resolved in three tiers -- the store the slot last handed to a `session/opened` (recorded on the slot as that edge is spent, and the only source that can name a crew log whose create is still queued to the writer thread), then the slot's own newest unit IN THE STORE (the unit no other unit of that slot cites as `previous`, read off the event loop and keyed by the slot rather than the session key, which is the DURABLE answer a restart has), then `mapped_sid` (in-memory, non-pruning) for a slot with no unit at all; the mapping cannot be higher because a replay-pending allocation holds the prior resumable id there on purpose, which would name a generation behind and leave the crew log between cited by nobody, and inside that window it is not cited -- the log records `previous_undecided` instead, and a store the read proves is the slot's first records `previous_none`, because a silence the announce carries and a silence that is merely the absence of every key demand opposite treatment from a later fold. The window is asked about where a SESSION EXISTS to answer, as the edge is taken, not where the id is read: the marker is an attribute of a live session and the read runs before this turn's session is allocated, so asking there answers "no replay owed" both when none is owed and when there is nobody to ask -- and the second is a cold start, the restart this whole read exists to survive. So the mapped id is latched PROVISIONAL and downgraded to a break at the take; the slot's own record is never provisional, and a latch whose record wins over a mapped id drops the flag with it. `previous_none` is the LOOKER's statement, written only for a caller that passed a determination, and only when the store's answer is COMPLETE -- no unit of the slot at all. A store holding units it could not rank hands the question on WITHOUT a determination, so an empty mapping there is no finding about the slot and the create writes no key, which reads as the legacy silence it is rather than declaring a slot with units to be its own first store; the channel dispatchers' opener takes the same determinations from the store behind its capture (`messaging.dispatch_crew_log.predecessor_edge`); latched on the slot by whichever allocation observes it FIRST -- the eager prefetch maps its own session over the key before the first turn runs, so a turn reading the mapping for itself would answer the successor and write no edge; the latch is write-once and is spent on one entry; the channel dispatchers, which hold no slot record, consume the ALLOCATION's own capture instead (`SessionManager.allocation_predecessor`, read by `SessionAllocationService` inside the registration's critical section from `mapped_sid` -- live id or the `discarded_sid` stash a recycle leaves -- and handed over through `messaging.dispatch_crew_log.predecessor_sid` after the claim), so no read of the mapping around `get_or_create` remains to be staled by a concurrent turn's allocate-and-recycle; recorded only when the named crew log's own header names this slot, read at emit time, so a stale or recycled mapping entry yields no edge; `parent {slot, sid?}` when `session_create` made the session IN THIS GATEWAY PROCESS (`_lineage_minted`) -- the creator's key from the slot's `_created_by`, and the creator's ACP session id FROZEN at mint (`_created_by_sid`) from the live caller handle, present when the caller had a session at that moment. A slot restored from transcript metadata, with no in-process mint witness, writes a `parent` only when the seeded session tree's fold names the same creator as the restored `_created_by` (`_crew_log_inherited_parent`); transcript metadata alone is never promoted to lineage |
| `turn/started` | after every dispatch gate, immediately before the stream opens | turn ordinal, actor, prompt depth |
| `turn/refused` | each gate that refuses the dispatch | turn ordinal, actor, `reason`, prompt depth |
| `turn/completed` | `_turn_close_crew_log` (`chat_turn/crew_log_attribution.py`), from the turn's `finally`: the payload the `EVENT_COMPLETE` arm stashed, or `on_turn_failed` when no terminal event arrived | the four `TurnUsage` token counts (only when some count is above zero, then all four), credits (only when positive and finite), `duration_ms`, `stop_reason`, model, provider, and `context {used, window}` (the provider's context occupancy, only when either is above zero) -- or `stop_reason: "failed"` with `error` and no usage |
| `tool/called` | `EVENT_TOOL_CALL` | `call_id`, trusted `name`, `server`, and `kind`; optional `step`, `call_index`, and argument digest/size |
| `tool/completed` | `EVENT_TOOL_RESULT` when `tool_final` | `call_id`, remembered `name` and `server`, `status`; optional `elapsed_ms`, `is_error`, `step`, `call_index`, and result digest/size |
| `model/selected` | the fallback swap's notice, `_announce_fallback_swap` (`chat_turn/acp_recovery.py`), called by both swap arms (`_on_acp_transient_exhausted` before the first token, `_on_acp_posttoken_transient` after output), after the pick lock is released | model id, source, turn |
| `compaction/applied` | `_settle_compact_cooldown` when the after-reading is confirmed; `_compaction_gate_decision` when a deferred verdict settles | `pct_before`, `pct_after`, freed |
| `session/closed` | `SessionLifecycleService.reset` and `SessionLifecycleService.destroy`; `chat_api.slot_lifecycle._close_slot` for a deliberate tab close, awaited to commit (`awaiting_commit`) before the conductor is woken | the gateway's own teardown reason (`reset`, `destroyed`, `destroyed_sid_retained`, or `removed` for the tab close) |
| `message/received` | `_turn_dispatch_gates` (`chat_turn/turn_dispatch_gates.py`), before the dispatch gates; `_turn_admit` (`chat_turn/turn_admission.py`) for a refused `@prompt` expansion | turn, role, redacted text, surface, attachment ids |
| `message/sent` | `_flush_segment`, beside the assistant `slot.append`; `_persist_partial_reply` on a recovery path; `_log_given_back` for the last run of text a tool call or approval prompt held off its row and later gave back (same turn and step as that row's entry) | turn, step, redacted text or cited `chunks`, `interrupted` |
| `message/chunk` | the overflow split ONLY | turn, step, one slice of an already-redacted body |
| `request/configured` | `_turn_dispatch_gates` (`chat_turn/turn_dispatch_gates.py`), on change only | turn, model, provider, `context_window` |
| `context/composed` | `_turn_dispatch_gates` (`chat_turn/turn_dispatch_gates.py`), from `slot_ctx_blocks` | turn, per-block `sources`, chars, estimated tokens, `phase` (`session_start` or `per_turn`) when known, and `omitted` (the budget cuts `context_omissions.collect` gathered around the build) when anything was cut |
| `context/measured` | `_turn_close_crew_log` (`chat_turn/crew_log_attribution.py`), from `AcpPromptStats.kas_profile`, taken once and only when the per-turn stats object is not the one the turn started with (so a turn that sent no prompt never takes an earlier turn's), just before the turn's closers; nothing is written when the engine measured nothing | turn, the engine's `turn_id`, `breakdown` (`schema`, category -> characters for the turn's LAST model request, `model_calls`, `total_chars`, `compacted`, the `history` split), `ttft` (`total_ms`, `setup_ms`, `model_ms`) |
| `step/started` | the stream opening, and each tool-group-to-text transition | turn, step |
| `step/completed` | the next transition, and the turn's close (`_turn_close_crew_log`) | turn, step, ms |
| `message/queued` | `chat_delivery.queue_for_next_turn` | source, bytes, queue id -- no turn |
| `approval/requested` | `_on_permission_prompt` (`chat_turn/permission_prompt.py`), one statement before the try whose `finally` records the decision | turn, request id, tool name and the redacted title the human is shown, each omitted when the frame named neither |
| `approval/decided` | the same prompt's `finally`, where every exit converges | turn, request id, decision, `by: host` and the host's `cause` for an auto-decline |
| `approval/bridged` | `notifications/bridge_action_audit.audit_action`, for each action a chat app takes on a bridged approval (from `slack/interactions_approvals.py` and `notifications/bridge_reply.py`) | turn when known, request id, transport, the outcome in the RFC's words (`approved`, `denied`, `expired`, `refused`) with the `ActionOutcome` value as `reason` when not admitted, source channel, the acting identity and the bound owner when known |
| `approval/requested` / `approval/decided` (subagent spawn gate) | `_spawn_with_approval_impl` in `subagent_manager/admission/pump.py`, when a spawn needs approval, through the writer in `subagent_manager/admission/gate_reporting.py`; decided in a `finally`, including a host-attributed cancel | in the PARENT's log under the turn that asked (`dispatch_origin`): approval id `spawn:<agent_id>`, tool `spawn_run`; `by: host` (and its `cause`) when the callback answered with nobody asked, by returning a `HostSpawnDecision` |
| `approval/requested` / `approval/decided` (a running child's tool prompt) | `subagent_manager/run.py`, when a child asks for a tool | in the PARENT's log under the turn that asked (`child_origin`): approval id `<child_id>:<request_id>`; `by: host` (and its `cause`) when the gateway callback answered with nobody asked, by returning a `HostSpawnDecision` |
| `plan/updated` | `EVENT_TODO_UPDATE`, inside `slot.set_todo`'s own change gate | turn, the whole task list as `{id, text, state}` |
| `background/completed` | `run_bg_oneliner` and `background_turn`, at the point they record usage, against the slot's newest unit: the owner is pinned BEFORE the call, and when the slot moved to another unit during the call the entry goes to that newest unit (held in `pending-open` until its crew log exists) | kind, served model, provider, the billed token dimensions, credits, ms -- no turn |
| `subagent/spawned` | `_log_spawned`, the one site every started run passes and no rejection does | the turn that ASKED and its attempt when observed, read from the pin taken at acceptance; child id, agent, model, the task text redacted and clipped, the three context-scope flags |
| `subagent/steered` | `steer_run` after the provider accepted, `follow_up_run` after the queue accepted | child id, `interrupt` or `follow_up` |
| `subagent/completed` | the exclusive terminal report, for outcome `completed` | child id, elapsed ms, credits when billed |
| `subagent/failed` | the same report, for outcome `failed` or `stopped` | child id, reason, which outcome it was, elapsed ms, credits when billed |
| `subagent/dismissed` | three writers: the dismiss route arm in `messaging_api/run_control.py` for a run the live manager no longer holds; `SubagentManager.settle_before_delete` for a run it still holds (awaited, and it gates the pop); and `ws.backfill_legacy_panel_dismissals` on reconnect replay, correcting the legacy registry (not awaited) | child id |
| `write/dropped` | writer recovery, before that session's next ordinary append | dropped count and bytes |
| `session/adopted` | `on_session_adopted`, when a session is adopted under a new parent | the new `parent`, and `previous_parent` when there was one |
| `session/released` | `on_session_released`, when a session is released from its parent | `previous_parent` when there was one |
| `session/spawned` | `on_session_spawned`, from `_record_spawn` (`dashboard/session_control_parts/session_create.py`) when a minted create or fork commits, into the CREATOR's log (its slot's newest unit once a carry moved past the one the caller named, as an adoption or release is); nothing when the creator has no ACP session yet | the child's slot |
| `panel/published` | `on_panel_published`, from `panel_publish`, into the member's own DM session log | the published panel |
| `crew/dispatch` / `crew/report` | `on_crew_dispatch` / `on_crew_report`, into the crew kind's log; a report's `thread` is the newest dispatch for its item over the whole file, which `emit_crew` keeps per crew in process (at most 64 crews and 1,024 items each; seeded by one walk from seq 1, then resumed at its `ResumePoint` so each report decodes only the entries appended since; walked whole again after a cut, a refused point or a kept dispatch that no longer names its item, and for a miss once items were dropped) | the dispatch and the child's report |
| `object/observed` | `monitoring.controller.MonitorController.tick`, after the service has published a probe's observation whose fingerprint differs from the one it held, into the log of the monitor's OWNER session, named by the host's resolver; and `warm_task_brief_inputs.read_live_prs`, once per pull request whose fresh read changed, into the conductor slot's own session (`producer: warm_brief`). No extra GitHub call: each records a read it already made | `producer` (closed: `probe`, `warm_brief`), the monitored `kind`, the subject's full `target` URL, the probe's `fingerprint`, the canonical `facts` snapshot verbatim (short by named members in `facts_omitted` only when the line would not fit), `observed_at` -- no turn |
| `card/proposed` | `dashboard.chat_cards.record_change_proposed`, called by `POST /api/cards/agent/propose` after the store accepted the card and beside the append of its `card` transcript row | slot, `card_id`, kind, redacted title, revision, risk, the live turn when one is, the row's `mid` -- never a parameter |
| `card/finished` | `dashboard.chat_cards.record_change_status`, from the card routes' one `_broadcast`, when the store publishes a card ENTERING a finished status this process has not logged for it | `card_id`, `status` (closed: the store's finished statuses), revision -- no turn |
| `guide/offered` | `dashboard.chat_cards.record_guide_offered`, called by `POST /api/guide/agent/start` beside the append of the offer's `card` row | slot, `guide_id`, the action ids, the live turn, the row's `mid` |
| `guide/started` | `dashboard.chat_cards.record_guide_status`, from the guide routes' `_broadcast`, the first time the guide is published `active` | `guide_id` |
| `guide/finished` | the same, when the guide is published terminal | `guide_id`, `status` (closed) |

The four `card/*` / `guide/*` closers are written into the log of the session that
PROPOSED, remembered in process at proposal time; the slot's live session is the
fallback after a restart. The id is never read back from the transcript row, whose
meta lives in an agent-writable file -- a session id taken from there would aim a
gateway-authored entry at another conversation's log.

`tool/called` and `tool/completed` gained payload accounting: `args_hash` and
`args_bytes` on the call, `result_hash`, `result_bytes` and `is_error` on the
completion. The digest stands IN PLACE OF the payload, never beside it -- arguments
and results are the likeliest fields to carry a credential or someone's data, and
this log is meant to be safe to surface. What a digest still answers is whether two
calls were made with the same arguments and whether a retry returned the same
bytes, which is what a cost or loop investigation actually asks. Keys are sorted
before hashing, so the same arguments hash the same however the dict was built.
`result_bytes` and `result_hash` describe the full redacted output, not its displayed prefix.

`is_error` is passed in rather than derived. The stream carries no error boolean:
a refusal is the PRESENCE of `event.refusal`, so the site that can see that object
computes the flag and the emitter records what it was told.

### The model recorded is the one the session runs on

`slot.model` is the CONFIGURED pin, and it can name a model the session never ran. A
pin this account cannot run is withheld at spawn and the session runs on the backend
default, while the pin is deliberately KEPT -- the composer chip still shows it, and
clearing it would delete an explicit user setting on the evidence of one session's
advertised list. An unpinned slot is the mirror case: it names no model of its own,
and the model it runs on is known only after the handle exists (a Bot thread with
no pick of its own is one too: it asks for the Bot's model, and `slot.model` stays
empty).

So `session/opened` and `request/configured` read `served_model`, the session fact,
through one helper. It is empty when the backend serves its own default, and the entry
records that emptiness rather than naming a model -- the same rule that omits an
unmeasured token count. `session/opened` is therefore written after the withhold
verdict rather than at acquisition, which is still ahead of every turn entry.

That emptiness has two causes, and the field alone cannot separate them. No tier
resolved anything above the backend's own default, or a tier resolved a concrete
model that never took effect: a model this account cannot run is withheld before it
is sent, and a `set_model` that raises is logged and the session left on the
backend's choice.
Both write a warning to the server log and nothing to the record, so a dispatched
worker running on a model nobody chose looks identical to one deliberately on auto.

`session/opened` therefore also carries `model_requested`, the model the gateway
SELECTED through the slot pin, the crew pin, the resolved default, and the
allocation's own resolution. The value is bound once at allocation, handed to the
provider, and retained with the live slot so
the first turn cannot replace it with a newer config resolution when it claims a
pre-warmed session. It is written whenever that allocation resolved a tier, and its
presence is NOT conditioned on `model`. When this process did not observe the
allocation -- for example, on re-attach -- the field is absent rather than inferred
from the observing turn. Selection is not transmission: the provider withholds a
model this account cannot run rather than sending it, so the field names the choice,
not a message the backend received.

The fourth tier is read rather than resolved. A caller whose own three tiers all
defer passes no model, and `get_or_create` then resolves one from config inside a
call that returns the provider, `is_new` and `resumed` -- so the caller has no
selection of its own to record while the session runs on a concrete id. The
allocation stamps the id it hands the provider on the live session, and the caller
reads that stamp FIRST (`SessionManager.allocation_requested_model`), falling back to
its own selection only when nothing was stamped.

That order is what the consumed observation forces. `is_new` with `resumed` false
says the caller consumed a fresh first-turn observation, NOT that the caller
allocated the session: a prewarmed session that started fresh arms exactly that
observation, so a claim of one is indistinguishable from a cold start in the return
value. The stamp is the allocation's own selection by construction and is therefore
right for both. The caller's own resolution is right only for the cold start -- on a
prewarmed claim it re-resolves a config that may have moved since, which would name a
model the session never ran on in an entry nothing rewrites. One string therefore
reaches both the provider and this entry.

That unconditional rule is the point, because both ways of conditioning it lose
the record. Suppressing it when it DIFFERS from `model` reports an honoured request
as unconfirmed, since the backend serves the spelling it resolved
(`resolve_pin_spelling` at send, `resolve_usable_model` inside `set_model`).
Suppressing it when `model` is KNOWN drops the request whenever a refused pin
leaves the session on a concrete backend default instead of the auto sentinel,
which is ordinary operation -- and the entry is append-only, so that pair is gone
with no recovery. Recording the request outright costs one short string.

So the entry states two facts and infers nothing: `model` is what serves the
session, `model_requested` is what was asked for. Whether the request was APPLIED
is deliberately not a field here. Deriving it would mean either comparing model
spellings, which is what the two failed guards did, or teaching the record writer
to resolve models, which a spelling the registry cannot map defeats anyway. A
consumer that needs the outcome reads the provider's own, and the served id a fold
can trust arrives on `turn/completed`.

The absence of `model_requested` carries its meaning only forward. Entries written
before the field existed have none regardless of what was asked for, so a fold
spanning the upgrade reads an absent field on an older entry as unknown rather
than as "no tier resolved one" -- the reference page states the same boundary beside
the field.

### A closer states only the outcome its site observed

`close_open_tool_calls` defaults to `status: "unknown"`, not `"completed"`. The two
callers know different things. At a tool-group boundary the inference is grounded --
the model went on to produce text, so the tools it was waiting on finished -- and that
caller passes `"completed"` explicitly. At turn end nothing of the kind is known: the
stream may have raised or the process may have died, and a call still open there has an
outcome no site saw. `"unknown"` is the word `repair_interrupted_turn` already writes
for an unmatched `tool/called`, which is the identical claim reached from the file
instead of from memory, so the log has one vocabulary for it.

`is_error` stays absent on an unknown close rather than being taken from the turn's own
failure: a turn that raised says so in its own terminal, and marking the TOOL as errored
would be a second, unobserved claim.

### Writer loss is admitted before appending resumes

Every writer loss creates one per-session pending-loss record:
`{dropped_count, dropped_bytes}`. Retry exhaustion, a hard buffer-ceiling rejection and a permanent
refusal all feed the same record. `dropped_bytes` is the size hint the producer supplied for the
rejected jobs.

A refusal on the inline path owes its marker like one on the batch path: it starts a pass when none
is coming, as a queued entry does, and with no executor the next `flush()` runs that pass.
Debt whose marker the log refused as well (a log another process owns, or one whose creation
failed, refuses every append) has no pass that could write it, and the writer PARKS it. Parked
debt is still owed and counts in `loss_markers_owed`. The session's next entry takes it back and queues
behind it, as an entry for a session that owes a marker always does, so the marker is written
ahead of that entry and a synchronous caller's next entry lands through a pass rather than inline.
Parked debt holds neither `flush()` nor the shutdown drain, which no pass could satisfy, is not
retried in the background, so a log another process owns is not reopened for it, and does not
count in `owes()`, which reports what a pass will still write and which the child-repair probe
reads. A marker the log refused is not itself counted in `dropped_writes()`, since its debt is
carried, so each later entry on a refusing log adds only itself. The loss was already named
when it happened, so a parked marker left at exit is counted in the shutdown report but does not
make the drain incomplete. A marker that FAILS (an error that may clear) is not parked and still
holds `flush()`. When the log refuses a marker and the session's next job is its opening (the
session was opened again after the cause was repaired), the opening is tried first and the marker
right behind it, because only the opening can create a log whose creation failed. If the opening
is refused too, its loss merges into the marker's debt, which parks as before.

The record carries no reason code, deliberately. The only site that knows a cause cannot separate
the ones that matter: the writer's refusal check collapses a malformed entry and a well-formed entry refused
because another process owns the log into a single boolean, and it is the second that is a genuine
hole. Marking every loss makes the distinction unnecessary, and a reason a reader cannot trust is
worse than none. What a reader acts on is that facts are missing and how many.

The pending record is outside the bounded ordinary buffer, so memory pressure cannot reject the
account of that same pressure. The writer inserts `write/dropped` at the head of that session's
next claimed batch. If more loss arrives while the marker is queued or retained, the counts and
bytes merge into it. If the marker itself reaches the write-attempt ceiling, its payload is folded
back into the next marker along with ordinary jobs that could not pass it. The session is not
poisoned: a later append retries the marker and can resume once it lands.

The ordering invariant is: **no entry is ever appended after a loss until a marker naming that
loss has been appended**, with one exception: an opening goes ahead of a marker the log refused,
because only it can create a log whose creation failed, so that file reads header,
`session/opened`, `write/dropped`. On a log another process owns, that opening is refused too or
writes nothing. Jobs emitted before a concurrent loss may already be in flight; every ordinary
job still waiting behind that observation is requeued behind the marker without spending its retry
budget. `seq` remains contiguous because lost jobs never acquired a seq. A reader detects the hole
from `write/dropped`, not from a numeric gap, and can fold later entries normally after admitting the
loss.

### A bounded shutdown clamps the retry backoff instead of waiting it out

A failed append parks its batch in a backoff. Honouring that schedule during shutdown
does not defer the write -- the process is leaving, so nothing retries it later and the
entries are gone, and these are the last entries each session produced.

The backoff is therefore CLAMPED to just inside the drain's deadline, never collapsed.
Collapsing it would spend every remaining attempt in microseconds against a filesystem
that needed a moment, turning a delay into a guaranteed drop at the worst possible
time; clamping gives the filesystem the most time the budget contains and then makes one
attempt. Only what still fails at the deadline is counted in `dropped_writes()`.

The writer's inter-pass pause is interruptible for the same reason. It is computed
before the shutdown is requested, so a thread parked for the length of a backoff would
never see the clamped deadline -- a shutdown sets an event that makes it recompute.

### The input is recorded before what was derived from it

A turn writes `message/received`, then `request/configured`, then `context/composed`,
at one site. The last two describe a request assembled FROM the accepted message, so
writing either first puts a derived fact at a lower seq than its cause -- context
composed for a message the log has not yet admitted arrived. Only `message/received`
precedes the dispatch gates, so a refused turn shows what was asked; `request/configured`
and `context/composed` are written after every gate, just before `turn/started`.

`context/composed` carries no `step` at this site. It is written before the turn's
first `step/started`, so no model call has been announced yet, and giving it one
would mean either emitting it after that opener -- which drops it below
`message/received`, the very inversion this ordering rule forbids -- or minting a
step before the first call really opened. So the entry stays step-less, and the
join is a READER rule rather than a field: **a `context/composed` with no `step`
belongs to its turn's first model call.** A turn composes its context once, in
front of the call that `step/started` then opens as step 1, so the first call is the
only one a step-less composition can name. A later composition, if one is ever
emitted per call, would carry its own `step`; the step-less form is specifically the
turn-opening one.

The refusal gates keep the front half of this order and drop the derived half. A
turn a gate refuses -- an unauthorized dispatch, a gateway closing, a stop before
dispatch, a crew pause, a superseded replay, or a **blocked, oversized or UTF-16/UTF-32 `@prompt` expansion** --
writes `message/received` for the accepted input and then `turn/refused` naming the
reason, and writes NEITHER `request/configured` NOR `context/composed`: those are
derived from a request that a refused turn never assembled. The `@prompt` expansion
gate returns before the request is composed, the same as every other refusal gate,
so it records the same pair rather than nothing -- the accepted input a reader most
needs to see beside the refusal is still there.

### The engine's measurement lands inside its turn

`context/measured` is written after `turn/started` (so after every `context/composed`
of the turn) and before the turn's `tool/completed` sweep, `step/completed` and
`turn/completed`. The `usage` fold attaches it to the TAIL row of its context window
and nowhere else, and a closer seals the rows it closes, so written after
`turn/completed` it would find its row sealed and attach to nothing. It is written on
both closer paths, measured and failed: a cancelled or failed turn whose engine footer
arrived still has a real measurement.

### `session/closed` is a teardown, not the end of the file

A forced reset -- the model-switch route called with `skip_running` false -- tears a
session down while a turn is still running. That turn's tool, step and turn closers
are written later, by its own `finally`, in another task, and a steer already inside
its RPC lands later still. So entries belonging to turns that were ALREADY IN FLIGHT
may follow this one, and the entry means "the gateway stopped serving this session for
reason R" rather than "nothing further appears". A reader folds the whole file; it does
not stop here.

The entry is not held until the session goes quiet, because nothing in the gateway defines quiescence and each approximation loses the
terminal outright, which is the worse failure -- an absent terminal cannot be told
apart from a crash. A turn is pinned only once `turn/started` is written, so the
authorization await ahead of it is unpinned and a reset landing there would still be
followed by `turn/started` or `turn/refused`. Eviction under the tracker's live-turn ceiling removes
the pin without consuming a held reason, stranding it forever. And a resume that
re-claims the same ACP session id would have to decide whether the predecessor's
teardown still happened.

What the teardown must not do is erase state its live turns still need. The cleanup
drops the config echo baseline and the attempt counts -- what a successor must not
inherit -- and, of the open tool calls, only those whose turn is already gone. Dropping
all of them left a live turn's calls open for the life of the file, because its own
`close_open_tool_calls` then found nothing to close. The settle-once markers a call
leaves behind are swept on that same rule -- only for turns already gone -- so a closed
session leaves neither the open-call registry nor its settle markers behind, while a
turn still running keeps its own markers to suppress its own late duplicate frames.

The cached HANDLE follows the same rule, and with write ownership bound to it the rule
is load-bearing rather than tidy: a forced reset tears the session down mid-turn, so
dropping its handle there releases the unit's ownership while the turn is still
producing entries, and a second gateway's resume then repairs a turn that completes for
real a moment later -- the exact two-outcome record ownership exists to prevent. So the
handle is dropped only when no turn of that session is live; one left behind belongs to
a live turn and the capacity rule reclaims it once that turn is gone.

A landed `session/unrestored` releases the handle the same way
(`_release_landed_handle`). No session serves a tab the restore did not bring back, so
no `session/closed` follows it, and the handle its write opened would hold the unit's
lease until the capacity rule or the process's exit let it go. History's permanent
delete would meanwhile answer `owned` and leave the deleted conversation's log on disk.
The handle is kept while a turn of the session is live or when the entry did not land,
as for `session/closed`. A later write to the unit opens a handle and takes the lease again.

Dropping the handle is what releases ownership, so nothing may keep a dropped handle
alive. The one thing that did was the writer's own failure path: a job's exception came
back to the pass with its traceback, the traceback's frames held the handle the job was
appending through, and the pass's own frame -- reachable from that traceback through the
callee's `f_back` -- held the exception while it decided. That is a reference cycle through
the handle, and a handle in a cycle is released by the cyclic collector at some later pass
rather than by the drop, so the lease outlived the drop by an unbounded interval and
`test_eventlog_hooks.py`'s "this process retains no lease" pin read a lease from another
test on the same worker. Stripping the outer `__traceback__` is not enough: an error
raised inside an `except` block carries the first exception as `__context__` (or
`__cause__`), whose own traceback holds the same job frames. So the job's failure comes
back as its TYPE, which no frame can be reached from, and both lines the report leaves
behind -- the rate-limited warning and the per-failure debug line -- carry the failure as
text, never the exception object or an `exc_info` triple: the debug line renders the
traceback to a string while the exception is live, so the diagnostics stay whole while a
log handler that keeps records (a `MemoryHandler`, a test harness) keeps no frames. The
store's own once-per-directory warning for a filesystem that refuses `chmod` -- raised
inside `CrewLog.append`, so its frames hold the handle too -- carries its traceback the
same way, as text, through `store.log_exception_text`; so do the store's prefix readers
and the checkpoint module's savepoint paths, every `exc_info` site in the package whose
frame holds a `CrewLog` handle. The `exc_info` sites that remain there hold no handle,
and `test_crew_log_exc_info_sites.py` pins both halves by reading the package's source:
no `exc_info` call inside a `CrewLog` method or in any function under `kiro_crew` that
names a handle (a parameter, a local bound from an opener, an `isinstance`), and the
sites remaining in this package exactly the vetted list. A frame with no handle of its
own is not safe on that basis alone: a callee's `exc_info` retains its CALLERS' frames
through `tb_frame.f_back`, so no `exc_info` may be used in any frame reachable from a
handle-holding caller. The static pin cannot see that case; a retention test covers it.

### A dying turn still records what it produced

The recovery handlers -- cancellation, a signed-out CLI, a dead backend process, an
exhausted prompt-busy retry, branches of the generic `AcpError` arm, the generic
`Exception` arm, and the four arms that complete a turn and return before the
end-of-turn flush to queue a recovery (a stale turn, a tool stall, a failed
compaction, a retryable `error:` failure) -- persist the turn's partial reply
straight through `slot.append` rather than `_flush_segment`, because they purge the
chunk rows first and must not broadcast a segment. They go through one helper,
`_persist_partial_reply`, which writes the body to the log as well, marked
`interrupted`, BEFORE the turn's closers run, then gives the reply its footer, and
then writes the turn's abnormal-end usage row (`_record_abnormal_turn_usage`)
whether or not there was partial text. One helper rather than the block inline in each handler, for the reason
redaction lives at the emitter's boundary: a new handler cannot forget it, and a test asserts that structurally
rather than per branch, since each branch needs its own error class, retry counter and
depth to reach. Without the log copy the transcript holds text the user
watched stream while the record carries a closer asserting the turn ended and nothing
saying what it had produced.

### Why `compaction/applied` may precede the turn whose growth it includes

A deferred verdict settles inside `check_context_usage`, which the runner calls before
the turn's closers are written -- so this entry can carry a lower seq than the
`turn/completed` whose growth its `pct_after` includes. That is not an inversion to
fix, and moving the closers earlier would introduce a real one: the recovery paths
above persist their body AFTER that point, so the turn's closer would then precede its
own output.

The entry's position records when the COMPACTION happened, which genuinely is before
this turn. Only the measurement is later, and the entry already says so without being
read in order: it carries no `turn`, and `freed_pct` goes negative exactly when the
reading includes a later turn's growth. A reader folding on seq is told the truth by
the fields rather than by the position.

### A steer has no entry of its own, and its position is why

The vocabulary carries no steer type, and the reason is ordering rather than access.
The fact is knowable from exactly one place -- the `steering_consumed` echo, the only
positive evidence that a turn received the text, and the only site that knows which
turn did. The delivery cannot write it: its RPC returning proves the bytes left, not
that any turn received them, and a steer still pending when the turn ends is requeued
to a LATER turn, so a delivery-time entry names a turn that never saw it.

But the assistant text the steer INTERRUPTED reaches the log from the handler's
segment cut, which runs when `client.steer()` returns. Under stdin backpressure that
RPC is still in `drain()` when the echo arrives, so an entry written from the echo
takes a LOWER seq than the text it cut, and a fold reads that text as the reply TO the
steer rather than the reply it interrupted. Cutting the segment from the echo instead
only moves the damage: post-steer text arriving in the same window is then flushed
above the steer row in the transcript.

One resolver would have to own both facts before either site could write such an
entry, and no site can name one whose seq it can defend -- which is why the type is
not in the vocabulary at all rather than sitting in it unwritten.

What the cut site CAN prove is recorded. It is cutting the segment because a steer
arrived, so the flush marks that `message/sent` `interrupted` -- a fact needing no
agreement with the echo, which is exactly why it is recordable where a steer entry is
not. Without it an interrupted reply and a finished one are the same line.

The rest is not lost either. The steer's TEXT reaches the log as the `message/received`
of the turn that runs it, which is what the transcript shows too. And the requeue path
keeps its own entry: `message/queued` is written from `chat_delivery`, from the one site
that has SEEN the queue entry and records that entry's own id -- never from a site that
merely expects a requeue, because a pending steer whose stop race is unresolved can be
discarded by a hard kill before its teardown runs, and an append-only entry cannot be
taken back.

## Which try this is: `attempt`

A regenerate and a rewind both rerun a turn at an ordinal the log already used, so
two `turn/started` lines at one ordinal are otherwise identical and a fold cannot
tell a retry from a duplicate write. `(turn, attempt)` is the identity it groups on.

`attempt` is DERIVED by the emitter, not asked of the call sites. It keeps a
per-session map of ordinal to highest attempt opened, and increments when
`on_turn_started` sees an ordinal it has already opened. The alternative -- each
rerun path passing its own count -- leaves the field unreliable:
`chat_regenerate` and `chat_rewind` are two of several paths that rerun a turn, and
a field only the audited ones supply is a field a reader cannot trust. A positive
`attempt` argument still overrides, for a caller that genuinely knows better.

The increment runs on the WRITER thread, inside the queued job, not on the caller's.
Resume seeding is an earlier job on the same session and the writer executes one
session's jobs in submission order, so deriving inside the job is ordered behind the
seed by construction. Deriving on the caller's thread reads the map while the seed is
still queued, and the first rerun after a resume then writes an attempt the file
already holds -- which is the exact collision the field exists to prevent. The other
way out, making the caller wait on a seeded event, puts a filesystem read in front of
the turn on the event loop.

## The turn's closer is written last

`turn/completed` is the one entry whose POSITION carries meaning: a reader folding
entries in order treats it as the turn's boundary, so anything after it belongs to a
turn the file has already closed. The runner's terminal stream event is therefore NOT
where it is emitted -- that point is still inside the stream loop, and the turn's last
assistant message is flushed after the loop breaks. Emitting there put `turn/completed`
ahead of a `message/sent` belonging to the turn it closes.

The terminal event stashes the payload instead, and the turn's `finally` emits the
three closers in order once every path has flushed: the outputless-tool closer, the
last step's completion, then the turn's own. The `finally` rather than the normal exit,
because several recovery paths return before the terminal event is reached, and a
stash that never runs leaves a turn open in the file forever.

The map is SEEDED from the file when a claim re-attaches to an existing crew log,
because the in-memory map cannot survive the restart that makes a collision
possible: without seeding, a rerun after a restart writes attempt 1 at an ordinal
whose file already has an attempt 1. Seeding reads that session's `turn/started`
entries once, on the writer thread, on the resume path only, and a file it cannot
read leaves the map empty rather than failing the resume. `attempt` is omitted at 1,
which is every turn that was never rerun.

## Every tool call gets its closer

A tool that produces NO OUTPUT still reports a status, and both update parsers emit a
status-only result event for a TERMINAL one -- `completed`, `failed`, `cancelled`,
`refused`, plus the `canceled` spelling (`acp/types.py` `TERMINAL_TOOL_STATUSES`) -- carrying that status and no output it did not
see. Dropping such a frame is what left the observed outcome unrecorded: the call's
`tool/called` stayed open and the sweep below closed it as `unknown`, which is a
weaker claim than the one the stream had already made.

What the sweep is still for is a call whose terminal frame never arrives at all, or
arrives only as a non-terminal update. Its `tool/called` would otherwise stay open for
the life of the file, and a fold counting open calls would report a turn that never
finished with a tool it had in fact finished with -- the same shape the
interrupted-turn repair exists to fix, which a live turn must not produce.

`close_open_tool_calls()` closes whatever is still open, and it is called at the two
points where the runner already makes this inference for the transcript: the
tool-group-to-text transition, where text after a group means every tool in it is
done, and the turn's close. The closer carries `result_bytes: 0` and no
`result_hash`, because the tool genuinely produced no bytes -- a different claim from
"the payload was not recorded", which is an absent field.

A call settles exactly ONCE, and the guard is in the emitter's lifecycle rather than
at a call site. The two update parsers feed ONE consumer, so either can produce the
terminal frame and both can produce one for the same `tool_call_id`; a duplicate is
therefore ordinary rather than exceptional. `on_tool_completed` records each
`(session, call_id)` it closes in a settled set and writes at most one
`tool/completed` for it: the FIRST terminal frame writes the closer, and a LATER
frame for a call this emitter already settled adds nothing. The absence of an open
`tool/called` record is NOT the same signal -- the first frame pops that record, so a
missing record cannot distinguish "already settled by us" from "never opened". A
frame for a call whose `tool/called` was never seen -- neither open nor settled --
still gets its closer, with empty name and server and no elapsed, because a call the
stream reports finishing is a fact even when its opener was missed. `close_open_tool_calls`
marks the calls it sweeps settled too, so a terminal frame arriving after the sweep
closed a call does not double-write. The settled set is pruned on the same lifecycle as
the open-call registry: a turn's markers are dropped when its live record is released.

Its CAP, though, is its own rather than the module's shared never-evict-a-live-turn
rule, and the reason is the same one that separates the child pins from turn liveness.
Every other map holds state a later event of the SAME turn reads back -- a handle, a
step ordinal, an open call's start time -- so evicting one mid-turn corrupts that turn's
record, and the shared rule lets a store overshoot instead. A settle marker carries only
"a closer for this id is already written", and one accumulates per call COMPLETED where
an open-call record is popped by its own completion, so under the shared rule a turn that
makes more calls than the cap would grow the map for as long as it runs. So this map
trims its OLDEST entries at the cap and COUNTS what it dropped in the log. The frames a
marker suppresses are two parsers reading one terminal frame, so a duplicate arrives
beside its original: the youngest markers are the ones doing the work and the oldest are
the ones worth spending. The residual is bounded and visible -- it takes the cap's worth
of later calls settling before a duplicate arrives, and it reports itself when it
happens.

## Shutdown reports what landed, and names what did not

`drain_for_shutdown()` returns True only when the buffer is empty AND no batch is in
flight. Both, because the writer takes a batch OUT of the buffer before writing it:
an empty buffer alone says nothing about whether those entries reached the file, and
reporting drained there is the worst answer available -- the caller exits believing
the record is complete, and that batch is the last thing each session did.

The inline fallback runs at most ONE pass. Reaching it means the timed wait already
failed, so the writer is wedged rather than slow, and looping would spend an
unbounded part of the exit on a filesystem that has stopped answering.

The fallback also refuses to write while a writer batch is CLAIMED, and so does the
inline path a synchronous caller takes when no event loop is running. `flock` keeps two
appends from interleaving but does not decide which lands first, so a second thread
writing beside a claimed batch can put its entry at a lower seq than one emitted before
it. A log whose seq disagrees with causality is worse than a short one, because a fold
cannot detect it: a short tail is visible, a reordered one reads as fact. A synchronous
caller therefore waits a bounded time for the batch to finish and then hands its job to
the writer rather than racing it.

The same rule binds the other way: while the shutdown thread drains inline, it holds the
claim a pass would. It takes it in the lock hold that found no batch claimed and releases
it in the hold that takes its last look at the buffers. A producer arriving meanwhile
queues behind the drain instead of starting a pass that would take the session's newer
entries and write them ahead of the batch the shutdown thread is still writing; one
arriving after that last look starts a pass of its own.

**The residual:** a batch a wedged writer still holds cannot be finished from the
shutdown thread, and the entries buffered behind it are left alone rather than written
out of order. A False return means exactly that -- some entries did not land and the
log's tail is short by them -- and the warning names the buffered count, how many
entries the batch in flight claimed and had not attempted, how many sessions are still
owed a `write/dropped` marker, and whether a batch was in flight, so the gap is
attributable rather than silent. The claimed count is the one an `os._exit` right after the
drain loses: those entries are out of the buffer, so a buffered count alone reads zero
while every one of them is still unwritten. It is exact only up to the one write each
batch in flight has under way. A group commit stays claimed while its one `commit` runs,
and its bytes may already be written (a commit stuck in its `fsync`) and still reach the
file after the exit, so the count can exceed the loss by that group. A single entry's
claim is released as its attempt starts, so one stuck before its `write()` is lost without
being counted. `dropped_writes()` does not count the claimed entries: the writer has not
given up on them, and they still land when their write completes before the process exits.

The owed-marker count reads every place a session's loss debt lives. It sits in the
pending-loss map, or parked, while no marker job exists for that session; once one is built the debt
travels INSIDE the job, because building the marker takes the debt out of the map to
serialize it and a failed append hands the job back to the retained batch. A marker
waiting to be retried is therefore owed while the map is empty, and that is a state a
bounded shutdown reaches on its own schedule: the retry budget is spent only if enough
paced attempts fit inside the caller's timeout, which is a property of the host. Counting
the map alone reports nothing owed at exactly the moment a marker is owed.

The drain runs on EVERY gateway mode, not only where a dashboard exists. The dashboard
registers a cleanup hook, but a mode that builds no dashboard app never runs one and the
gateway's hard exit skips `atexit`, so the drain also sits on the exit path itself --
before the log queue is flushed, so its own warning about an incomplete drain still
reaches the log. Calling it twice is a no-op. aiohttp stops at the first cleanup hook that
raises, so every gateway cleanup step registered ahead of the drain (the Kiro services, the
speech and decision models, the config watcher, the remote puller, the instance tunnels)
logs its own failure instead of raising
(`test_a_raising_cleanup_step_does_not_skip_the_crew_log_drain`).

## A step is one model call; a call index orders the tools

`step` has the meaning the design defines -- one model call -- and the ordinal of a
tool call within the turn has its own name, `call_index`. Both are on a tool
entry and they answer different questions: `step` says which model call issued
this tool call, `call_index` says where it sat among the turn's calls. One model
call can issue several tools at once, so the step alone cannot order them, and the
pair is not redundant.

The boundary is DERIVED, and that is a property of the stream rather than a
choice. The ACP event stream has no per-model-call event -- `EVENT_COMPLETE` is the
turn's terminal, one per turn -- so the only observable transition is a tool group
followed by fresh assistant text, which means the model was called again with the
tools' results. `step/started` fires immediately after `turn/started`, once the turn is
AUTHORIZED, and again at each such transition; `step/completed` fires at the next
transition and, for the turn's last call, at the turn's close. An entry produced when
no step has been announced omits `step` rather than claiming a model call nobody observed.

Deriving the boundary from text-after-tools has a limit that is a property of the
stream, and the format states it rather than pretending otherwise: **a single step
MAY cover consecutive tool-only model calls.** When the model calls tools, is called
again with their results and calls MORE tools, and only speaks at the end -- read,
then edit, then read again, summarising once -- the stream shows one tool group
followed by one run of text, so the only observable transition fires once and the two
model calls collapse into one step. Separating them would take a per-call boundary
REPORTED on the stream -- an attempt id beside each opened call -- which the ACP
surface does not carry today; adding it is an adapter-surface change held for a later
pass rather than landed here. Until then a reader MUST NOT read the step count as a
count of model calls: it is a lower bound. The tools of such a run still order
correctly by `call_index`, which counts every tool call regardless of how the steps
fell, so no tool is lost -- only the model-call boundary between two tool-only calls
is not observable.

Written any earlier, the first step would land on refused turns too. `turn/started` waits
for the permit, shutdown and stop-before-dispatch gates for exactly that reason, and a
`step/started` in front of them would record a model call for a turn the model was never
invoked for -- with no `step/completed` ever following, since the refusal path returns. It
would also charge the gates' own time to the model call.

## Bodies, and the flag

Message bodies live in the log, and the transcript file is still written
-- a dual write, with the file still authoritative. The log's copy
is read by folds that need a line of it (`projection_workers` for a worker's task and
last reply, `projection_internal` for the outline), never as the transcript.

Every text field is redacted BY THE EMITTER, with the same two helpers the
transcript store applies and in the same order: `redact_exfiltration_urls`, then
`redact_credentials`. Some sites hand over text that is already clean and some
hand over raw input a person just typed; a rule enforced at this boundary cannot
be forgotten by the next site added. A redaction failure yields the empty string
and never the input, because this module's promise is that `data` carries no
secrets and a body is the one field that could.

`message/chunk` has ONE producer: the overflow split, which cuts a body too large
for a single line into slices whose seqs the following entry cites in `chunks`.

A chunk group is written as ONE batch -- `CrewLog.append_many`, one lock, one write,
one fsync -- with the citing entry last. Entry by entry, a hard kill between the
chunks and the entry naming them leaves the body on disk with nothing pointing at it:
stored, unreachable, and with no record that the message existed. What a torn write
can still leave is chunks with no citing entry, which the repair truncates with a
warning naming the seq range; that costs the one message mid-write, the same residual
as any single entry lost the same way.

The split decision measures the body AND the entry's other fields, on the escaped
form, because both ride on the same line. The envelope headroom is a fixed allowance
for the envelope's own keys, not a slack fund for caller fields: a message carrying
many attachment ids can exceed it on its own, and an entry the decision said would
fit is then refused by the append -- dropping the whole message and counting it,
which is the one outcome the split exists to prevent.

There is NO streaming emitter, and this is a security boundary rather than a
scoping choice. Redaction runs per entry, so a streamed delta can only be redacted
against itself -- and a credential split across two deltas matches neither of them.
Token-by-token streaming makes that split the COMMON case, not an edge one, so the
pieces would land in an append-only file that any reader can concatenate back into
the secret. The full body on `message/sent` carries the same content, redacted once
over text where the credential is still intact and therefore still matchable.

The overflow split is safe for exactly that reason: it slices text that has ALREADY
been redacted whole, so no slice boundary can cut a credential into two unmatched
halves. A test walks a credential across a slice boundary byte by byte and asserts
neither the file nor the reassembled chunks contain it.

Shipping a streaming emitter requires a redactor that holds back a tail at least as
long as the longest pattern it knows and re-examines it against each new delta.
That is not a small change, and the patterns it would have to bound are not all
bounded -- a private key block and a URL are both arbitrarily long -- so the held-back
tail has no safe fixed size. It is out of scope here.

Each slice is MEASURED, not assumed. No character count can be turned into a byte budget
in advance, because `ensure_ascii` escapes per code UNIT: a BMP character costs six bytes
as `\uXXXX`, one outside the BMP costs twelve as a surrogate pair. So a slice starts at
`_CHUNK_TEXT_CHARS` and halves until it actually fits, which terminates because a single
character always does. Getting this wrong loses the whole body rather than cutting it
badly -- a refused chunk aborts the job, so no `message/sent` follows it either.

## What the gateway cannot say

`request/configured` carries no `tools` list. The design asks for one; the backend
serves tool specs with tool search on and the gateway never receives the resolved
set. The only inventory this process holds is the MCP gateway's per-stub
`_served_tool_surfaces`, which is keyed by stub rather than by session and carries
names without spec sizes. An empty list every turn would read as "no tools", which
is false, so the field is absent.

It also carries no `system`. There is no separate system prompt on the ACP path --
the assembled prompt IS the request -- and that prompt changes every turn by
construction, so a digest of it would make a change-only entry fire every turn and
mean nothing. The parameter exists and is tested for a caller that has a real
system prompt; no ACP site supplies one.

`context/composed` reports CHARACTERS as measured and tokens as an ESTIMATE, at
four characters per token (`emit_turn._EST_CHARS_PER_TOKEN`), the figure the usage fold
reuses as `projection_usage_measured.CHARS_PER_TOKEN`. The
entry says so in `tokens_estimated`. The only exact tokenizer available is the
wrong one for the served model, and a fabricated exact count would be worse than
an admitted estimate. Three blocks the design names -- steering, tool specs and
injected crew log context -- have no opening marker for `split_blocks` to classify, so
their characters land in its unclassified bucket. That bucket keeps its own label;
only an empty label is reported as the `other` source. Three zeroed sources would claim a measurement nobody took.

## The resolver: which unit is this slot's work landing in

Several sites that produce facts about a session do not hold an ACP client. `kiro_crew.crew_log.resolve`
is the one place that gap is closed, and its contract is narrower than it looks.

A slot owns exactly one ACP session id **at a time**, not for its whole life. A plain resume
replays the persisted id into `session/load`, but a reset, an agent/model/effort switch, a
compaction that recycles the session, and a provider swap all tear the session down and the
successor cold-starts a new id. So the resolver answers "which unit is this session's work landing in
*now*", valid at the moment it is asked. That is exactly what an emit site needs, because every
entry records what was observed at that site when it was observed. It is NOT enough to reconstruct
which unit some earlier fact went to; a caller writing a later fact about a child into the unit that
recorded it asks `unit_holding_child(slot_key, agent_id)` instead, which reads the slot's `subagents`
fold.

The one lineage edge this log DOES carry is the `session_create` one, and it is
written from the side that escapes the problem above. A created session's
`session/opened` carries `parent {slot, sid?}`: the creator's key is stamped on
the slot at mint (`_created_by`, `session_create`'s own attribution), so it is
settled before the child's first turn, and the creator's ACP session id is
FROZEN at that same mint (`_created_by_sid`), read off the live caller handle
`session_create` just authorized -- NOT re-read at the child's first turn. A
creator slot can be closed and replaced between mint and that turn, and a
replacement is a distinct handle with its own session id; reading the id live at
emit would then cite the replacement's crew log and corrupt this child's immutable
`session/opened` lineage with no recovery. Freezing at mint captures the id that
was live when the child was made. Both halves are used only when the slot carries
the process-local witness `session_create` sets at mint (`_lineage_minted`,
never persisted): `_created_by` is also restored from transcript metadata for the
ownership boundary, and that file is editable by an agent's file tools, so a
restored value must never become the gateway-authored lineage this fenced log
exists to protect -- a child whose gateway restarted between mint and its first
turn writes no `parent`. A
person's own tab and a fork carry no `parent`, so a fold distinguishes "nobody
created this" from "creator unknown" only for sessions minted in the live process. The tree of sessions is therefore a fold
over each session crew log's `session/opened`, keyed by SLOT (the creator's `sid`
changes when its slot recycles, so it is a citation of the unit that was live,
not the tree key).

The resolver has one level, and it is a synchronous registry read: `unit_for_session_key(sessions, key)` asks the
session registry for that key's provider and reads the id off it. Every production caller holds a
session KEY rather than a slot -- the subagent manager is handed `info.parent_session_key`, and the
background helpers are handed the key the site was called with -- so a key is the only input the
resolver needs.

There is no second, slot-keyed level that reads the slot's live `_acp_client` first and falls back
to the registry, because the registry's
provider IS the object the runner reads its own `_crew_log_sid` from, so it answers the same id during
a turn as between turns. The extra level asked no question the one level cannot, and no caller ever
reached for it.

The persisted `SessionMap` is deliberately not consulted. Its `get` repairs or removes an entry it
finds stale, which makes describing a session mutate it, and it answers only for ids that reached
disk -- missing exactly the live session being asked about. There is no reverse function either:
`find_key_by_sid` is a scan over persisted ids and cannot answer for a live one, so it is not the
cheap lookup a reverse direction would have to be.

`unit_for_session_key` allows one retry, under a premise that makes it a lookup rather than a
guess: a key containing no colon cannot already be namespaced (`dashboard:`, `slack:`, `subagent:`
all carry one), so a bare slot name is retried in its dashboard form. A key that already carries a
namespace is never rewritten -- that is how `slack:<ts>` would become the nonexistent
`dashboard:slack:<ts>`.

Unknown is an answer. `unit_for_session_key` returns the empty string when the key has no live ACP session,
and the emitter's own no-op guard turns that into "do not write". A crew log that omits a fact is
behind; one that files a fact under the wrong session is wrong, and nothing downstream can tell.

### Approvals were never a resolver problem

`ApprovalCoordinator` carries a slot key, not a session id, but that is not the site that
raises the prompt: the permission-request arm's prompt phase,
`_on_permission_prompt` (`chat_turn/permission_prompt.py`), reads `_crew_log_sid` and
`_crew_log_turn_no` off the turn, set since the turn began. No resolver is involved.

The request is recorded ONE STATEMENT before the `try` whose `finally` records the decision, and
deliberately not at the future's registration further up. Everything between those two points is
cancellable: the Slack mirror awaits a network post, and its `except Exception` cannot catch the
CancelledError that slot deletion raises. A request written at registration could therefore escape
that `try` entirely and stand forever undecided, in a file nothing rewrites. Written where it is, the
pair is bound by control flow -- either both halves land or neither does. The cost is that a prompt
cancelled during its Slack delivery goes unrecorded, which is a fact the log is missing rather than a
pair it gets wrong.

It is still recorded before the decision on every surviving path, including the delivery failure that
auto-decides the approval: that branch only resolves the future, and nothing writes a decision until
the `finally`. And that `finally` is the single point every exit converges on -- the human's answer,
the window expiring, the no-budget decline, a failed Slack delivery, and a cancelled wait. One
request, one decision, whichever path won.

`by` is written only for a decision the host made, because that is the one attribution the site can
prove: `_host_deny_cause` is set exactly by the gateway's own auto-declines. A decision that arrived
through the future was made by a person at the dashboard or in Slack and the runner cannot see
which, so it names nobody rather than asserting `user`. The host's reason code rides in its own
`cause` field instead of replacing `decision`, so a reader still learns what was decided without
knowing the reason vocabulary.

### A child is pinned when accepted and written when it starts

Two different moments, and conflating them produces two different defects.

The **asking turn** is knowable only at acceptance: a spawn arrives as a tool call inside the
parent's turn, while the child's own entries are produced long afterwards, usually while the parent
is on a different turn. So `(session id, turn)` is pinned there and every later entry about that
child reads it back. The pin also carries that turn's **attempt**, because a regenerate or rewind
reruns the same ordinal and `turn/started` is identified by `(turn, attempt)`. The attempt is
derived on the writer thread by the start's own job and stamped on the record that start opened,
so a child dispatched before that job runs is pinned with the attempt unobserved, and the entry
omits it rather than claiming attempt 1. The asking turn is read with `asking_turn`, not
`live_turn`: a turn whose closer is already handed to the writer has ended and asks for nothing,
though the tail repair still counts it as running.

The **entry** may not be written there, because acceptance is not a start. Registration is followed
by the spawn approval gate, and a decline returns through the finalize claim and the announce
without ever reaching `_run` -- so an entry written at acceptance would be an opener nothing closes,
for a run that never existed. `_log_spawned` is the codebase's own "this run is really starting"
funnel: every auto-approve branch reaches it, and the approval branch reaches it only after a human
said yes. That is where `subagent/spawned` is written, from the pin.

The pin therefore carries an `opened` flag, which makes the ordering rule structural rather than a
convention. Until the run starts the pin is invisible: a steer reads nothing, and a terminal report
closes nothing while still dropping the pin. A declined, undeliverable or cancelled spawn prompt
leaves an `approval/requested` + `approval/decided` pair in the parent's log (`dispatch_origin` reads the
pin before it is opened) and no `subagent/*` entry, rather than an outcome with no cause.

Pinning is idempotent, and that is load-bearing twice over. A member held behind the stagger or
concurrency gate is accepted, returned as queued, and re-enters the spawn path under the same id
when the queue drains -- one dispatch, two passes -- and a second `_log_spawned` cannot produce a
second opener.

One caller cannot use the live reading at all. A queued **follow-up** is dispatched by its watcher
after the run it continues has finished, so no turn is asking at that moment and the parent may be
on an unrelated one. Its asking ordinal is pinned where the follow-up was REQUESTED -- `spawn_steer`
is itself a tool call inside the asking turn -- and carried to the dispatch on the run record, the
same way `_preassigned_id` and the inherited context groups already ride that call. Without it the
continuation would be filed under a turn that did not ask for it.

Every other spawn reads its origin, `(unit, turn, attempt)`, once on its first pass and carries it
on the queued row as `_crew_log_asked`. A row the durable queue replays after a restart has no pin
in the new process and the parent has moved to a new unit, so the replay pins to the unit that
asked, from the row. A unit id over the emitter's session-id cap is left off the row. A row written
before the origin was stored falls back to the parent's current unit with the turn unobserved.

Several follow-ups queued across several turns are delivered as ONE continuation, so that entry can
name only one turn, and the pin it carries is the most recent ask's. That is a choice rather than a
measurement, and it is the honest one available: the dispatch is a single child, the last ask is the
one it was waiting on, and each individual ask is separately recorded as its own
`subagent/steered` at the turn that made it.

Some dispatches have no asking turn at all -- a slash command, a cron, a hook -- and those record
the child with `turn` ABSENT rather than zero. Turns are numbered from one, so a literal `0` would
name a turn that never existed. The child is still recorded, because it is a real child of that
session and dropping it to keep a field populated would be the worse trade.

The map holding the pins is bounded rather than tied to turn liveness, because its entries
deliberately outlive the turn that created them, and a pin is released by the child's own terminal
entry. A pin still held while its neighbours have gone therefore belongs to a child that never
reported one -- a run lost to a crash, a member cancelled before it started -- and those collect at
the old end, which is what would make the cap reachable by accumulation across long uptime rather
than only by that many children genuinely running at once. So the cap asks the liveness probe over
a bounded window of the oldest pins and drops a finished child's pin in preference: the entries that
pin could still carry are never coming, so dropping it costs nothing. The window is bounded because
answering takes a call into the subagent side per pin, and the probe is asked with the module's lock
released, since holding a non-reentrant lock across a foreign call is how a deadlock is built.

Only when every candidate is still running does the oldest go, and then the drop is COUNTED in
`lost_child_origins()` and named in the log once. That child's opener or outcome will be absent, and
an absence a reader cannot tell apart from a child that never existed is the one loss this module
refuses to allow silently. Nothing is WRITTEN for it: no declared type describes a lost pin, and
adding one would be a shape change made to record a bug rather than a fact of the session. The
residual is bounded and visible: it takes the cap's worth of children running at once, and it
reports itself when it happens. Admission is NOT gated on the cap -- this is a record of the
session, and a log that refuses a real spawn to protect its own bookkeeping has become the more
expensive failure.

A cap on the NUMBER of pins bounds memory only when each pin's own fields are bounded, and the
session id a pin carries is authored by the provider. So a pin whose session id is longer than the
declared maximum is refused at the point of retention and counted the same way, rather than stored
or shortened: an identity that has been cut down names a different unit or none at all, so a
truncated copy would file that child's entries against the wrong crew log. The maximum sits far above
any id this codebase produces, so it rejects nothing legitimate and exists only so a broken or
hostile provider cannot make the count cap meaningless.
### `subagent/spawned` carries no `ref`, and that is not a deferral

The schema describes a `ref` into the child's log, and a child that had a crew log would deserve one.
No subagent code path opens one: the only site that creates a session's crew log is the dashboard turn
path, and a subagent run does not go through it. A `ref` written now would cite a file that does not
exist, which a reader cannot distinguish from one that was deleted. It becomes writable, unchanged,
the day subagent sessions get crew logs of their own.

### A child's spend is recorded; a child's tokens are not

`subagent/completed` and `subagent/failed` carry no `tokens`, and the absence is the record: the
schema has the field, nothing in the subagent runtime measures it, and a zero there would present
the absence of a measurement as a measurement of zero.

`credits` is the case where that stopped being true. `SubagentInfo.credits` accumulates a run's
charge across every attempted turn, including billed retries that failed before the last one, so
the number exists and both closers carry it. It is written only when POSITIVE. A provider that does
not bill in credits reports zero through the shared `TurnUsage` contract, which is indistinguishable
at this seam from a run that was genuinely free, so the zero is dropped and absent keeps meaning
unmetered -- the same posture `background/completed` takes. The value is clamped where it is read
rather than trusted: it arrives from provider usage reports, and a negative or non-finite one would
be folded into a session total nothing rewrites. The crash-repair closer passes none, which is
correct: it knows only that the writer is gone.

The non-success closer carries it for the same reason it carries `ms`. A run the user stopped still
billed for the turns it attempted, and that closer is the one place the charge would otherwise be
lost.

### A stopped child is not a completion and not a failure

The runtime's canonical outcome is three-way -- `completed`, `failed`, `stopped` -- and its own
docstring warns that the legacy `error ? failed : completed` idiom misreports a user-stopped agent
as completed. The schema offers two closers. So `completed` closes as a completion, and `failed` and
`stopped` both close through `subagent/failed` carrying which one it was in an additive `outcome`
field. That keeps the two distinguishable without renaming a frozen type and without leaving the
`subagent/spawned` entry open forever.

### Background spend is recorded where it is already being counted

Both background entry points -- the one-liner and the shared-session context manager -- already
snapshot the turn's `TurnUsage` and its wall clock in their teardown, behind the same
`usage_has_billing` gate the usage store uses. The crew log entry is written from that exact point, so
a background call appears in a session's log precisely when it appears in the account's bill and the
two cannot disagree about whether it happened.

These calls are measured; what each needs is an OWNER, because a helper knows what the call cost and
not which session it was for. Both take a kind and an owning session key (`crew_log_kind`,
`crew_log_session_key`), and write nothing unless given both -- because
a background call is shared infrastructure by default. Titling is charged to the session it titles;
a tip, a folder icon or a cron label is charged to nobody, and picking a session for one of those
would put someone else's cost in a user's log. Four kinds are emitted: `title`, `summary`,
`memory_consolidation`, and `dynamic_card` for an automatic Dynamic Dashboard card (the Slack
code-channel router passes `code_channel_route` with no owner, so it writes nothing).

`background/completed` names no turn. The call runs after a turn ends, on a separate session, and
naming the turn that happened to be last would attribute the cost to work that did not cause it.

The OWNER is pinned before the call, and the entry is written to the slot's NEWEST unit. When the
call ends, the background helper resolves the slot's session key again. If the slot still points at
the pinned unit, or the key no longer resolves, the entry goes to the pinned unit. If a reset, switch
or compaction moved the slot to another unit while the call ran, the entry goes to that newest unit.

The reason is that a crew log is append-only and a unit the slot has moved past must not grow.
Growing the older unit retires the slot's savepoints beside the newest one, and a restart would then
read that older unit again. So a call that ends after a reset counts in the
successor unit's `usage`. The slot total is unchanged, because the slot's spend rows key by slot, not
by unit. The successor session's root card shows that one call's credits, since the card folds only
the current unit. Crediting it back to the older unit would need a cross-unit read on the card.

**The newest unit may have no crew log yet.** After a reset the successor's crew log is created by
its first turn, which alone knows the header and the link back to the older unit. Until then the
entry waits in an owner-only file, `crew-log/pending-open/<unit>.jsonl`, written on the crew-log
writer thread. The writer thread checks whether the log exists; the caller only queues the job. Each
held record is one binary `os.write` on an owner-only append file, and a failed or short write cuts
the file back to its earlier size, so a torn line never survives into the next write.

Every successful opening append drains the file into the new unit, right after that append, in
order, whether or not that open created the header. Before the first record is appended, the drain
writes a `.draining` marker that records where the log ended. The marker is written atomically: a
temp file, length-checked and fsynced, then renamed into place, so a failed marker write leaves no
marker. A drain cut short by a crash leaves both files, and the next drain reads the log from the
marker's position and skips the records already appended, so the spend counts once. The held file
is removed first and the marker after it, only once the whole drain has landed. The skip counts
only the unbroken run of matching entries right after the marker, and stops at the first one that
differs.

Every `background/completed` write, with or without a reset, goes through the same writer job. When
a held file exists for the unit, the job replays it first; a failed replay raises, so the writer
retries the whole job and the new entry never lands ahead of a held one. Two calls with identical
payloads are therefore both counted.

A unit holds at most `PER_UNIT_LIMIT` (32) records. Past that the entry is dropped, counted in
`dropped_writes`, and one WARNING is logged per unit. A record too large for the crew log's line
ceiling is dropped the same way, both when it is held and when a held file is drained, so it never
blocks later writes. The pending directory is fsynced after the held file is written, after the
marker is renamed into place, and after the drain removes both files. The crew-log retention sweep removes the held
files and markers of units it retires, and any held file older than its cutoff, so a unit that never
opens does not keep its file forever.

**What this misses.** A background call charged to a session whose ACP session is already GONE --
idle-expired, reset, or a consolidation scheduled long after the tab closed -- resolves to no unit,
so its spend reaches the usage store and never reaches the log. The crew log FILE still exists on
disk; what is missing is any live thing that names its id, and finding one would take a persisted
key-to-id index that is not kept.

### The plan records two states because the stream carries two

`plan/updated` is written inside `slot.set_todo`'s own change gate, which is what keeps a turn that
echoes an identical snapshot on several tool results from writing the same list repeatedly.

Each task arrives with a plain `completed` boolean and no in-progress state, as the slot's own
snapshot code documents, so `state` is `done` or `open`. A three-state vocabulary would read better
and would be invented here. An update is a WHOLE list, not a delta, so the entry is the list as of
this update and a reader diffs consecutive entries. An event carrying no task list writes nothing --
that is absent data, not a plan of zero tasks -- while an event carrying an empty list is a cleared
plan and is recorded as one. The entry is `ignorable`: the agent overwrites its plan freely and
nothing later in the file depends on any single update having been read.

## Removed types, and why each is gone

Nine types the design named are gone from the session vocabulary: `session/seeded`,
`message/steered`, `tool/searched`, `tool/loaded`, `skill/searched`, `skill/loaded`,
`summary/written`, `remote/placed`, `remote/lost`, along with `digest` as a
`background/completed.kind`. Each either has no site that could honestly produce it --
tool search runs inside the backend CLI, so its query and loaded specs never enter this
process; the skills loader takes only a `project_dir`; a steer's consumption is provable
only from an echo that races the entry it would have to be ordered against -- or would
record a second time a fact another entry already carries. Removing them keeps the
vocabulary a statement about what the log contains rather than a wish list, which is what
makes a reader's `known=` set worth declaring.

Any of them may come back when a real source exists: the format is past its freeze point
(`crew-log-core.md` section 5), so that is an additive change, since re-adding a type is
exactly the case the `ignorable` marker and the unknown-type refusal already handle.

Nothing the vocabulary still declares is left waiting for a site: `approval/*`,
`background/completed`, `subagent/*` and `plan/updated` are all written here.

Every compaction reaches the crew log on exactly one of those two paths. A reading kiro-cli
reset to unknown mid-turn defers its verdict to the next confirmed reading, and that
settlement is the first measurement the compaction has; recording it there is what keeps
the hardest-to-measure compactions from being the ones missing from the log. On that path
`pct_after` can exceed `pct_before`, because a deferred reading includes a later turn's
growth -- `freed_pct` is then negative rather than absent, which says plainly that the pair is
not a clean before/after.

### Actor is structural, never read off the message

A turn's `actor` is a claim a reader takes as fact, so it comes only from a source the user
cannot write:

* `autonudge` -- `_directive_self_wake`, set by `_fire_dashboard_nudge` alone.
* `cron`, `subagent` -- the consumed queue entry's enqueue-time `kind`
  (`CRON_NOTIFICATION_KIND`, `SUBAGENT_COMPLETION_KIND`), stamped by the producer at
  `queue_append`; or, for an injector that dispatches `_run_chat` itself rather than
  queueing, the `_turn_actor` argument that injector passes.
* `app` -- the app-token auth middleware's `request.app`, stamped from the token that
  authenticated the request rather than read from its body, so a person cannot write it.
* `user` -- **no dispatch claimed the turn.** This is the fallback for every other entry
  point, not a positive identification.

The message text is never consulted. `CRON_NOTIFY_PREFIX` and
`SUBAGENT_COMPLETION_PREFIXES` are strings a user can type into the composer, so deriving
the actor from them let a user attribute their own turn to automation. This is the same
source, and the same reason, as `is_system_injection_item`
(`dashboard/chat_utils_injected_rows.py`), which has no content fallback either. A turn whose actor is not in `ACTORS` records
`other` rather than a guess.

Every dispatch that reaches `_run_chat` is listed, because the default is what made
the finding: an unnamed site records `user`.

| dispatch site | what produces the message | actor |
|---|---|---|
| `chat_handlers.api_chat` | dashboard composer, or an app backend under its own token | `user`, or `app` when the request carries one |
| `slack/handler` linked-thread router | a channel message | `user` |
| `openai_compat.api_completions` | API request body | `user`, or `app` when the request carries one |
| `chat_regenerate` (regenerate, edit-resend) | the user's own message, re-run; for Regenerate, the gateway prompt row its reply answers (a workflow follow-up, a heartbeat prompt, the sub-agent synthesis) when there is one | `user`, or `app` when the request carries one |
| `chat_rewind` | the user's own message, rewound | `user`, or `app` when the request carries one |
| queue drain (`_finish_queue_cycle`) | the consumed entry's enqueue-time `kind` or automation-steer mark, else an actor stamped on the entry | `cron`, `subagent`, `app` (an MCP app message), `resource` (a resource wake), `autonudge` (a re-routed automation notice, or a requeued work-ledger wake), the stamped actor, else `user` |
| queue drain, a synthetic recovery | the original turn's actor, stamped at requeue (`meta.turnActor`); a restored turn's retry also keeps `_turn_provenance_restored` | whatever that turn's was |
| `handlers/messaging` cron branch | a cron notification | `cron` |
| `slack/gateway` cron branch | a cron notification | `cron` |
| `_fire_dashboard_nudge` (`slack/gateway_runtime/nudge_dashboard_fire.py`) | a nudge/monitor wake (`_directive_self_wake`) | `autonudge` |
| `slack/gateway` sub-agent injection | a sub-agent completion | `subagent` |
| `chat_runner` synthesis dispatch | the sub-agent synthesis prompt | `subagent` |
| `handlers/taskrunner` (plan, result) | a task-runner summary | `gateway` |
| `mate_welcome.dispatch_hidden_turn` | a hidden gateway-composed prompt | `gateway`, or `app` from `app_bot_wake` |
| `apps/chat_slot_sdk` | an app's own chat-slot turn | `app` |
| `chat_turn/agent_started._spawn_agent_turn` | a turn the backend agent started on its own | `agent` |
| `chat_turn/slash_commands` prompt expansion | the expanded `@prompt` re-entry | the carrying turn's actor |

`api_chat` serves an app backend as well as a person and can tell them apart without
asking its caller, because the auth middleware has already stamped the token's app on the
request -- so it names the actor itself. A site that holds the fact and stays silent does not record a missing detail; the
fallback fills it in, and the log states a person typed a message no person touched.

`approval/requested` and `approval/decided` ARE emitted, and no plumbing was needed for
them -- see "Approvals were never a resolver problem" above. `ApprovalCoordinator` does
carry only a slot key, but it is not the site that raises the prompt: that site is
`_on_permission_prompt` (`chat_turn/permission_prompt.py`), which reads the session id and
the turn ordinal off the turn, set since the turn began.

## What is deliberately not recorded

Tool arguments and tool results are recorded as a DIGEST and a byte count, never as
bytes; message bodies ARE recorded, redacted, and split when they exceed the line cap.
A tool call is identified by
its `call_id` inside `data`, not by `ref`: a `Ref` cites lines of another crew log, and
an ACP frame is not a crew log unit. That id is the join key the transcript already uses.

A tool's `name` and `server` carry ONLY the trusted `_meta.kiro` identity, so both are
empty when the backend supplies none, and the call id still joins the entry to the
transcript. Neither `title` nor `wire_title` is used as a fallback: for a shell tool those
are model-authored, and a log whose record of what ran can be written by the model is
worth less than one that admits it does not know.

`compaction/applied` carries **percentages, not token counts**: that boundary measures
`provider.context_usage_pct()`, never raw tokens. The session's STARTING model is not a
`model/selected` entry: it resolves before the session id exists, so it rides on
`session/opened`, while the model a turn served rides on `turn/completed`.

A turn that ends WITHOUT its terminal event still gets its closers, written by the
turn's `finally` through `on_turn_failed`: `turn/completed` with `stop_reason:
"failed"` and, when an exception was caught, `error` naming its CLASS -- never its
message, which can carry a path or a credential. `tokens` and `credits` are ABSENT
rather than zeroed, because no usage event arrived and a turn that streamed real
text must not carry a durable line claiming it cost nothing. The measured closer
takes the same posture one field at a time -- it omits a token block the provider
left at four zeros and a charge that is not positive -- so absence alone does not
tell a synthesized closer from a provider-reported one; `stop_reason: "failed"`
does. `duration_ms` is measured from the turn's own start.

Leaving the `turn/started` open instead would be the wrong record, not the honest
one. This process OBSERVED the end -- the stream raised, or a recovery path
returned before the terminal event -- while an open start says the opposite, that
the writer died mid-turn. And nothing here would ever correct it: the
interrupted-turn repair is opt-in and only a RESUME asks for it, so the turn would
sit open until some later resume closed it as an interruption that never happened,
stamped at the last real entry's time. A turn left open is therefore only ever the
record of a writer that is GONE, which is exactly what the repair is for.

Which is exactly why `turn/started` is written only once the turn is AUTHORIZED -- after the
permit check, the shutdown check and the stop-before-dispatch check, immediately before the
stream opens. A start means the turn ran. Written any earlier, every refused dispatch would
leave a start with no completion, indistinguishable from a turn that died mid-flight, and
the interrupted-turn repair would later close it as though it had. Each refusing gate
records its own `turn/refused` naming which gate refused it (`not_authorized`,
`gateway_closing`, `stopped_before_dispatch`, `crew_paused`,
`replay_superseded_before_dispatch`, or the `@prompt` expansion's status), so a refusal is visible without being
disguised as a run. The emit adds no suspension point between the stop-generation read and
the stream's turn registration -- it hands the write to its own thread and returns -- so the
atomic span those gates depend on is unchanged.

A recovery re-entry writes its own pair rather than folding into the original turn, and
`depth` tells them apart. It is a second turn of the SAME actor: a stall or watchdog
re-entry does not change who caused the work, so the requeue stamps the original turn's
actor on the entry (`meta.turnActor`) and the drain reads it back. Without that the
recovery would arrive with a fresh queue id and a kind that names no producer, and fall
back to `user` -- recording an autonudge's or a cron's retry as a person's message.
Tombstones, projections, a reader, and any UI are out of scope.

## Failure policy

Every entry point is fail-soft and returns `None`. A storage error is caught, reported
at warning level once per KIND of failure (the operation, the exception class and its
error code -- never the unit) per window, and demoted to debug inside the window, so a
broken crew log cannot flood the log; one `WarningBudget` governs the writer's reports and
the emitter's alike. This matters at three sites: the approval decision resolves on the
websocket handler task, so an exception there would break the click handler and hang the
waiting turn; `_inherited_default_model` runs the session resolver inside
`asyncio.to_thread`, behind that resolver's swallow-all `except`; and `_fallback_swap_for_turn` holds `slot._model_pick_lock`. The
emitter is called from the callers of the last two, never inside them.

### Retention: a failed append is retried, a refused one is not

Fail-soft governs what reaches the CALLER. It does not license losing the entry: a drain
pass that cleared the buffer before it wrote, with a per-job `except` that reported the
exception and moved on, would let one `ENOSPC` take that entry out of the log for good. In an append-only file that is unrecoverable and
invisible, which is the failure this module exists to prevent.

So a failed append is RETAINED. The batch -- the failed entry and every entry behind it --
goes back to the FRONT of its session's bucket, and the writer retries it after
`WriterLimits.retry_backoff_seconds`, doubling to `retry_backoff_max_seconds`. The front, and the whole
remainder rather than just the entry that failed, because the entries behind it belong AFTER
it in the file: writing them while it waits would put that log on disk in an order that never
happened, which a fold reads as fact and cannot detect. Producers append to the same bucket,
so a later write queues behind the retained batch by construction, and the inline fast path
is off for a session that owes anything -- a synchronous caller queues too rather than
overtaking its own earlier entry. The backoff is per session, so one wedged crew log paces only
itself.

It is BOUNDED, and that bound is the honest half. Entries live in memory until they are
written, so a filesystem that never answers would hold them forever and turn every bounded
caller into a timeout -- `flush()` and `drain_for_shutdown()` would both report failure while
the writer retried a batch nothing could ever accept. Past `WriterLimits.max_write_attempts` consecutive
failed passes the batch is dropped, counted in `dropped_writes()`, and named once per session
at warning level, with the recovery its own single line when a write for that session lands
again. A wedged disk therefore becomes a reported loss, never a hang. Attempts are counted
CONSECUTIVELY and any append that lands resets them, which is also what makes the retry
terminate: a reset costs a real append, so the buffer strictly shrinks between resets.

A REFUSAL is not retried at all. A `CrewLogError` is the storage layer declining the entry
against the format -- an over-cap line, an unowned type -- decided before a byte is written, so
the file is byte-identical and the same entry is declined identically every time. Retaining
one would spend the whole attempt budget on a verdict that cannot change and hold that
session's whole log behind an entry that can never land, so it is dropped and counted at
once, and the pass continues past it: the entries behind a refused one are not waiting for
anything.

`already_owned` is a refusal on the same terms, and it is the one that is not about the
entry. Another PROCESS holds that unit's write ownership, so this gateway appends nothing --
see "Write ownership" in the crew-log core spec. Ownership lasts as long as the owning process,
which no attempt budget outlasts, so retrying is the same waste with a worse consequence:
every later entry for that session would queue behind one waiting for a process to exit. The
degradation is therefore that a second gateway claiming a live session LOSES ITS OWN ENTRIES,
counted in `dropped_writes()` and named once per session, while the file keeps one writer's
account of the turn. That is the trade being made deliberately. The alternative -- writing
into a log another process is repairing and appending to -- produces a turn with two
outcomes, which no reader can resolve and no later pass can undo, and it costs the owner's
history rather than the intruder's.

Shutdown does not collapse the backoff. Burning the budget in no time at all against a
filesystem that only needed a moment converts a delay into a guaranteed loss, at the one
point where the entries matter most -- the last thing each session did. `drain_for_shutdown`'s
own timeout is what bounds that path instead.

## Storage runs off the event loop

The storage call takes the unit's lock, reads a bounded tail to assign `seq`, and `fsync`s
the appended line -- a `flock` that waits and a kernel `fsync`, once per tool frame and once
per turn. Every call site is inside the async chat path, so running it inline blocked the
one loop that also drives the liveness heartbeat: `no-blocking-call-on-event-loop`, not a
latency preference.

So an entry point does only what must be measured where it is called, builds the storage
call as a `WriteJob`, and submits it to the installed `CrewLogWriter`, whose executor is
`executors.crew_log_executor()` -- one worker per writer lane (`WriterLimits.lanes`, 4).
The order entries reach a unit's file is part of the format, so a lane HOLDS a unit while
it writes it and no other lane or inline write touches a held unit: each unit still has one
writer. The call sites stay synchronous
and gain no suspension point; in particular `_compaction_gate_decision` and
`_settle_compact_cooldown` are synchronous methods called from async code, which an
`await`-based emitter could not have served without changing their signatures.

Which turn an entry belongs to is CARRIED IN the entry, not looked up. Every entry that
belongs to a turn names it in `data.turn` -- the runner's own ordinal, which the call site
already holds -- and a tool call also carries `data.call_index`, its position among that
turn's calls, and `data.step`, the model call that issued it, both reused by the completion
that closes it. So an entry is self-describing the moment
it is built: nothing has to be cached, read back from a line written earlier, or kept
alive across the queue, and no eviction or loss of in-process state can make an entry name
the WRONG turn. `session/opened`, `session/closed` and `compaction/applied` carry no
`turn`, and the absence is the record: the first two are not turn-scoped, and a
compaction's deferred verdict can settle turns after the compaction it measures, so any
ordinal stamped on it would name a turn that did not cause it.

The envelope's `thread` field is left UNSET on every session entry. `thread` points at
another LINE's `seq`, which is only knowable for a unit whose anchor line is written
before the entries that cite it; that is the crew's log's shape, not this one's.

## Reconnect is not resume

Open handles are cached with a bound, so a handle can go missing and the next emit
reopens the crew log. That reopen is a RECONNECT and it never asks for the interrupted-turn
repair: a handle absent from the cache says nothing about the writer's health, and the
turn is typically still running, so closing it would append a `turn/completed
{interrupted}` mid-turn and then keep writing past it.

The one caller that DOES repair is the resume: `on_session_opened(..., resumed=True)`,
which means this claim re-attached to a conversation a different gateway process was
writing. A turn left open in that file belongs to a writer that is gone, so closing it
records what happened. A warm reuse inside this process passes `resumed=False` and repairs
nothing.

A create that SUPERSEDES a crew log only NAMES it. The entry records which crew log this slot was
writing before, and the emitter opens no crew log for writing but this session's own, so no outcome
for another unit is ever authored here. The candidate is verified before it is named: the emitter
reads that crew log's own header -- written once at create, never rewritten -- and records the edge
only when the header's slot equals this slot, because the id arrives from a source that can name a
crew log the slot never wrote -- a persisted mapping entry can be stale or recycled -- and comparing
that source against itself would prove nothing. The
open is a read; `CrewLog.open` claims write ownership only when asked to repair, and nothing here
asks. A candidate whose header cannot be read gets no edge, since unverifiable is not verified.
Closing that crew log's dangling turn and tool calls is a SEPARATE job rather than part of this
entry, and the separation is the deferral: the repair is queued under the PREDECESSOR's id, and
the writer runs a session's jobs in submission order, so it cannot run until everything that crew
log already owes has been attempted. A real `turn/completed` still queued or retrying at supersede
time is therefore written first; one abandoned after its attempt budget is spent is dropped and
admitted in a `write/dropped` marker first. Either way the tail is closed exactly once and the file
never carries two outcomes for one turn, and nothing has to decide at create time whether to wait.
Deciding it once at create time instead stands the repair down permanently, because a
superseded id is never resumed and nothing maps to it once the successor takes over.

Waiting in that bucket is also how this job is LOST. A batch the filesystem refuses is retained
with everything behind it, and once the attempt budget is spent the WHOLE retained batch is
dropped -- the owed append and this job with it. So the job is a writer FOLLOW-ON
(`WriteJob.follow_on`), and the writer's policy for that kind submits it once more, which is what makes the paragraph above hold in the dropped case rather than
merely intend it. The re-submission lands behind the `write/dropped` marker, so the file states both
that entries are missing and that the turn did not finish, and goes back at the FRONT of the bucket
in batch order, ahead of every job queued after the one it copies: a job retained behind it (the
rest of a batch whose failed lookup is given up on alone, `_given_up_alone`, or of a pass that
refused it) waits for it, so two follow-ons never land in the opposite order. A follow-on built with an `on_drop` (a
late write handed to its slot's newest unit, `late_writes`) hands that hook to the re-submission,
which runs it once, on that final drop; the drop that re-submits runs nothing. It carries NO hook of its own, and that
is what bounds this at one extra attempt: the order the first submission was waiting for is gone,
since nothing ahead of it will be written now, and a hook that re-armed itself would follow a wedged
disk around its retry budget for as long as the disk stayed wedged. The drop counted this job as one
missing append before the hook ran, and it is not missing, so the count is taken back out before any
marker is authored -- a marker is written by a LATER pass over that unit, and the lane that dropped
the batch still holds the unit while it takes the count back, so no reader can have seen it. Only the count moves: a job re-submitted this way carries no body, so the
marker's byte total was already exact. Debt that falls to nothing is removed rather than left at
zero, so a session whose only dropped entry is coming back appends no marker announcing that nothing
is missing.

The repair asks `_candidate_is_same_slot` again before writing, against the same immutable header
the edge reads: this is the one place an outcome is authored into a unit that is not the session's
own, and the same branch answers for a crew log retention collected inside the deferral window,
which would otherwise raise `no_ledger` and be counted as a lost append. It passes no `child_gone`
predicate, so an unmatched `subagent/spawned` stays OPEN -- the children were dispatched by a
session that is gone, and a synthesised `unknown` ahead of a child's own real terminal would leave
two outcomes for one `agent_id`. A turn still running in this process stands the repair down, and
its live record is read AS IT STANDS rather than released first. `closer_owed` is set where a
terminal is handed over, so a turn still running is indistinguishable from a leaked record by that
field alone; releasing on it would drop the record of a turn a forced reset tore down mid-flight --
the one case whose closer arrives later, from its own `finally` -- and the repair would then write
`interrupted` ahead of a real `turn/completed`. `on_session_closed` preserves live records for
exactly this reason and the repair must not undo it.

Standing down is right only while that terminal is still COMING, so the stand-down records the debt
and the TERMINAL carries the trigger that settles it. A terminal that spends its attempt budget is
dropped, and then no outcome is coming at all; the queue cannot cover that, because it orders this
job behind entries ALREADY queued rather than behind one handed over after it drained. So every
terminal handover carries a permanent-drop hook, and a drop re-queues the repair that stood down for
it. `after` cannot serve: it runs when the append RESOLVES, written or given up on alike, so it
cannot tell the two apart, while a permanent-drop hook fires only on the giving up. The hook runs
before the `after` that releases the live pin, so by the time the re-queued repair runs `live_turn`
answers 0 and it closes the tail. A terminal that LANDS clears the debt instead, in the release
`TurnTracker.closing` hands the terminal:
the tail closed truthfully, and a debt never cleared would grow the record once per supersede for
the life of the process. In-memory state is enough, because a restart is covered by the re-attach
recovery below.

A terminal can also be lost WITHOUT being dropped: refused at the writer's memory ceiling. The
writer hands a rejected job back unsettled (`submit` answers `False`) and the emitter settles it, in
an order neither hook alone can give: it reads the repair debt FIRST, then runs the terminal's
release -- which frees the pin and, with no live turn left, clears that debt -- and only then
re-queues the repair from what it read. Read after the release, the debt is gone and nothing is
re-queued; re-queued before it, the repair can run against the still-live pin, stand down again, and
have its renewed debt erased by the release.

All three entry points -- the supersede, that re-attach, and a dropped terminal -- go through ONE
submission site, so the guards, the bucket and the ceiling exemption cannot drift apart between
them; they differ only in what brought them there.

The repair JOB rides the in-memory buffer while the opening entry carrying `previous.sid` is a
durable append, so a crash between the two loses the job and a superseded id is never resumed to
re-queue it. A RE-ATTACH recovers it. That is the one moment a later process holds the crew log
again, so it reads its OWN `previous.sid` back through `unit_opened_previous` -- a read-only
accessor that proves the header folds back to its directory, takes no lease, and reads the oldest
segment's second line, which is where `session/opened` is, so the read is O(1) whatever the file
has grown to -- and queues the repair through the SAME submission site, so the guards, the bucket
and the ceiling exemption cannot differ between a first pass and a recovery. The recovered value is
latched like every other decision in that job, so a retry acts on the first attempt's reading. It is
never the caller's `previous_sid`, which the latch refuses on a re-attach because the unit it names
may be this same one or an unrelated one still running; the file's value was written by an earlier
attempt of that session's own opening entry, which verified it against the slot first. Gated on the
slot being known, which loses nothing, since an edge is only written for two crew logs KNOWN to be
one slot's and a session with no slot therefore has no durable edge to recover. Gated on `resumed`
too, because a warm turn owes no opening entry and so queues no repair: reading the edge there, or
logging the recovery, would announce a repair that never runs. The predecessor walk records True in
`_repair_walked` once that log's own tail scan succeeds (it closed the tail or found nothing open),
and False when the scan refused a record it could not trust. Only True skips the rescan, so a
refused repair is retried by the next resumed re-attach, as before; either value still stops later
walks from traversing the slot's whole history again. A successful predecessor is not rescanned:
an in-process `session/load` would otherwise rescan that whole file to close nothing (about 37 ms
per MB on the writer thread). Only the walk on from it is queued (`_queue_predecessor_walk`, in its
bucket), exactly as its repair would walk, so a lost hop further back is still retried. The mark is
in memory only, so it needs no durable state: a restart starts with nothing marked and its first
re-attach repairs. The recovery line is logged only where a repair is queued, after the append, so
it is logged once.

`resumed=True` is a BELIEF about a writer this process cannot see, and two things check it,
because they see different populations. A live turn of OUR OWN contradicts the flag directly
-- the writer it claims is gone is us -- so `on_session_opened` reads the live-turn record
before the claim clears it and degrades to a reconnect when one is running, saying so at
warning level. That is the case a cache eviction produces, and no kernel lock can see it:
both handles belong to this process. A writer in ANOTHER process is caught one layer down
instead, by the write ownership the repair takes as an append, and this claim then writes
nothing at all rather than a repair.

A turn in flight OWNS a record, from `turn/started` to `turn/completed`, and that record
holds its step counter. One record rather than a map per concern, because two maps can be
evicted separately: losing a live turn's step counter restarts the numbering so two of its
calls claim one ordinal, and pinning the handle while keeping the ordinals elsewhere
leaves exactly that gap once the pin map itself sheds its oldest entry under pressure. The record is released by an event of the turn's own -- `turn/completed`, a
`turn/refused`, or its session closing -- and by nothing else.

So the live-turn map is not trimmed by pressure at all. It is bounded by the number of
turns actually running, and each of those releases itself. The handle cache and the pending
tool calls still have caps, and they skip any entry belonging to a live turn, which is why
they may sit above their cap while many turns run at once. The tracker's live-turn ceiling
(`turn_tracker.MAX_LIVE_TURNS`) is a leak
alarm rather than a cache policy: reaching it means turns are ending without a terminal
event, so the oldest records are shed and the leak is reported at error level, because past
that point unbounded growth is the worse failure.

The writer holds two rules at once, and neither may be traded for the other.

Crossing `WriterLimits.pending_high_water` alone never drops a lifecycle record; it reports
backpressure while producers continue to enqueue without waiting. The buffer is
nevertheless bounded by the hard `max_pending_count` and `max_pending_bytes`
ceilings. Once either ceiling is reached, the newest tail entry is refused, counted
by `overflow_writes()`, and folded into the session's pending `write/dropped`
account. The create job, a follow-on and the loss marker are ceiling-exempt -- rows of
the writer's policy table -- so the log can still exist and record that loss. This is the smaller, explicit failure than an OOM that
would lose every session's unwritten tail without an account.

A storage append that raises is governed separately by `max_write_attempts`; the
retained batch preserves order until it lands or exhausts that retry budget. These
two bounds cover different failures: hard ceilings bound producer-side memory,
while the attempt ceiling bounds a storage call that returns an error.

The event loop is never BLOCKED. A producer appends its entry to an in-memory buffer and
returns -- it never writes, and never waits for the writer. So a filesystem that has stopped
keeping up costs memory rather than turn latency. A saturated producer neither waits for
queue room nor, past a deadline, appends for itself; both would put a turn behind the disk,
which is the thing this path exists to prevent.

The buffer is keyed per session, because each session is a separate file and one slow crew log
must not reorder another's entries.

**Lanes give latency isolation up to their count.** Up to `WriterLimits.lanes` drain loops
share the buffer. A pass claims one session at a time and HOLDS it until its batch is
written, retained or dropped; a held session is claimed by no other lane and written inline
by no caller, so concurrent appends to one file from several threads never happen -- `flock`
would serialize them without ordering, which would cost the seq-follows-causality property
this log is for. So a write that hangs or crawls holds one lane and its own session, and the
other lanes keep draining every other session. The units of ONE slot are held together
(`crew_log/writer_groups.py`, keyed by the slot the unit's header records): a work entry's
append and its publish to the slot's `work-unit-order` file are two steps, and the `work`
and `workstreams` folds read that file as "which unit holds the newest record", so two units
of one slot on two lanes could publish in the reverse of their append order. The key is
noted when a unit's opening entry is handed over and when the board relay resolves a
target (on the relay's own thread, `crew_log/work_relay_feed.py`), never read under the
writer's lock; a unit with no key is held alone. A lane stops when every owed session is held
by another lane; that lane looks again after it lets its session go. A producer starts
another lane while fewer than `lanes` run and more sessions are owed or held than lanes run.
More lanes than `lanes` stuck at once is single-worker behaviour again: the rest
wait. In a bench of 20 sessions at 5 Hz, one session's fsync slowed to 500 ms and
no busy threads, the other sessions' append p50 went from 574 ms on one worker to 12 ms,
and p99 from 1060 ms to 25 ms. The backlog behind a hang is bounded by the hard count and byte ceilings;
the in-flight storage call itself has no retry bound until it returns.

**A write that HANGS is the one failure no attempt counter bounds.** A call that
never returns cannot advance `max_write_attempts`, and its lane cannot drain another
session meanwhile. Producers continue until the hard count or byte ceiling is reached;
later tail entries are then refused and counted as overflow. The memory backlog is
bounded, but the in-flight filesystem call itself cannot be cancelled safely from this
thread. `CrewLogWriter.close` leaves a stuck lane's session held, so nothing writes beside
that call when it returns.

Visibility is therefore still required. A job past `WriterLimits.write_stall_secs` is reported
once as a stall by a producer -- the thread that could report from the write is the
one blocked in it -- while `buffered_writes()`, `peak_buffered_writes()`, and the
high-water warning expose the queued backlog. A stalled job may still land and has
not spent a retry attempt until it returns.

Each lane drains it in batches. It pauses `WriterLimits.batch_deadline_seconds` before each pass, so a
turn's burst of entries becomes one pass rather than a wake per entry; the deadline is fixed
rather than adaptive so the worst case a producer can impose on the file is a constant.
A `flush()` waiter, a shutdown drain, and a bucket that already holds
`WriterLimits.group_max_entries` jobs skip it.

**Group commit.** The pause is also the group-commit window. A longer one buys nothing
under load (a busy writer's next pass already finds a full bucket) and costs latency when
idle: in the same bench a 100 ms window raised the idle append p50 from 21 ms to 94 ms
and left the loaded numbers unchanged, so it stays 20 ms. Every plain `_write` entry
carries a `GroupPart`, and a pass writes a session's consecutive run of them with ONE
`CrewLog.append_many`: one lock, one tail read, one `write()` and one `fsync` for up to
`group_max_entries` entries, each with its own seq in order (they share one `time`). It
exists because on a loaded host every syscall of an append re-takes the GIL, so the writer
thread would pay the whole lock/stat/open/fsync sequence per entry. The contract an
acknowledgement gives does not change: a member's post-append step (`on_settled`'s "wrote",
the eager wake, the board relay's queue put) and its `after` run only once the whole run's
`append_many` returned, so nothing is reported recorded before it is durable. Neither
post-append step lists the store on the lane: the eager wake is one `put_nowait`, and the
relay's newest-unit lookup runs on its own consumer thread, which hands the copies back
as one follow-on per board unit (`crew-log-projection.md`). A run fails, is retained
and is dropped as a whole, with the usual `write/dropped` marker. A run that is REFUSED
(decided before any byte, e.g. one oversize or malformed entry) is retried one job at a
time, so the bad entry stays the only casualty. A job without a part (a lifecycle record
with its own post-append logic, a loss marker, a follow-on) is a barrier: the run before it
is durable before it runs. The inline path writes one entry at a time. A crash
between the write and the fsync can leave part of an unacknowledged run on disk; the
torn-tail repair drops a partial last line, and no caller was told any of it was recorded.

A synchronous caller (no event loop) whose writer thread is already in a pass or its pause
hands its job to the writer at once instead of waiting up to
`WriterLimits.inline_order_seconds` for it to go idle: under steady load the writer never
goes idle, and a bounded waiter such as `on_work_recorded` spent its whole timeout there.

With no event loop running the write happens inline on the calling thread. That is not the
fallback described above: there is no loop to protect, the caller is a thread that asked for
this, and it is what makes a synchronous caller and the test suite deterministic. `flush()`
exists for a caller that must read the file it just wrote; the turn path never calls it.

Because entries live in memory until the writer takes them, shutdown needs a quiescence
barrier, and `drain_for_shutdown()` is it: a process that exits without draining loses the
last thing each session did, which is exactly what a reader goes looking for after a
restart. Blocking is correct here where it is wrong for a producer -- the shutdown path has
nothing left to keep responsive -- and it is bounded (`_SHUTDOWN_DRAIN_SECONDS`), so a
wedged filesystem delays the exit rather than hanging it. If the writer pool is already gone
by then, the drain finishes the work in its own thread instead of losing it. Two
registrations cover the two ways a gateway ends: the dashboard's `on_cleanup` hook for a
graceful stop, which runs the drain off the loop, and an `atexit` handler for every other
exit -- a CLI run, a cron subprocess, a signal the server never sees. The gateway's exit
path, its in-place restart and the owner's `/kirocrew restart` end in `os._exit` or an exec,
which run neither, so each calls the drain itself through
`pre_exec_stops.drain_queued_writes()`, and the second-signal force exit through its
blocking twin, `drain_queued_writes_blocking()`.

The `atexit` handler is registered on the FIRST drain pass, not at import: the emitter's
executor adapter registers it immediately before the writer pool is first asked for work.
This module is reachable from the gateway boot path, and AUTOSDE's
`no-new-work-on-gateway-boot-path` rule asks for an optional subsystem's import to be gated
rather than only its calls, so a launch with the flag unset must register nothing and load
nothing -- the writer and turn-tracker modules included, which the emitter imports on first
use. Registering on first use also keeps the ordering the drain depends on: `atexit` runs
handlers last-registered-first, and the registration happens immediately before the pool is
built, so the pool's own handler still runs ahead of this one.

There is no second stream to reconcile with. The parallel lifecycle-event package this
module was designed alongside is retired, so `kiro_crew.crew_log` is the only structured
record of a session's history and this module is its only writer;
`docs/request-for-change/rfc-append-only-ledger.md` is the decision of record.

## The slot carry: a new unit takes over its slot, then the old ones are closed

A slot-keyed fold reads every unit its slot ran under, and the `worktree` tree fold reads the units
of the board at its root, so a unit the slot moved past is still part of the slot's answer and
retention cannot take it on age (crew-log-core.md, "A slot's units are carried, then closed
`superseded`"). The emitter makes it collectable in four steps, each a job of the writer's or a
read off it, and each refusing rather than guessing:

1. **Start.** A `session/opened` that CREATES a unit for a slot queues the carry once, latched with the
   supersede edge so a retried opening job cannot queue it twice or lose it. With a predecessor named,
   it is queued as a follow-on in the PREDECESSOR's bucket, behind the tail repair queued just before
   it, so that unit's last closers and its repaired tail are attempted before its state is read.
2. **Fold, off the writer.** The fold reads every unit of the slot, which for a long-lived slot is most
   of its history, so it runs on the maintenance pool (`_submit_carry_fold`, which a test replaces to
   run inline), never on a writer lane where it would hold the new unit's appends behind it. Each
   carried fold (`projection_catalogue.CARRIED_FOLD_NAMES`: every slot fold, the `worktree` tree
   fold for the tree the slot roots, and the `status` session fold a gone row reads over the slot)
   is read over the units its reader folds, in the reader's own order
   (`projection_readers._carried_units`: the slot fold's owner, or `tree_fold_units` for the
   tree fold), from a warm cell or a savepoint, which reads only the entries above its watermark
   (`projection_readers.carried_fold_states`). A fold with neither continues from the slot's previous
   carry (`projection_readers._continue_from_carry`): the group of `session/carried` entries in the
   nearest unit before the new one (looked for in at most `CARRY_BASE_PROBES` units), read from its
   first entry (the seq its successor's `superseded` close records as `carried_at`), then each later unit
   from its first record. A fold with no group in reach is not folded there, however short its list
   (a slot's first rollover included): it goes to the budgeted prime below. A fold the group does not carry starts
   blank: the writer leaves a blank fold out and names it in the `blank` field of every entry. A group
   that neither carries a fold nor names it blank (a fold a later build added, or a group written
   before the `blank` field existed) gives no state to continue from; the other folds of the same group still continue from it.
   With no group in reach, or no state for a fold, the carry folds ONLY those folds right there
   (`emit_carry._prime_lacking_folds`), over the exact unit lists it asked for, and goes on in the
   same job: it runs on the carry worker, never on a writer lane or the append path, and it is the one
   read from the first record the carry makes. It happens once per slot and process: the group the
   carry writes names every fold, so the next carry continues from it. A slot whose longest list
   passes `session.crew_log_carry_prime_max_units` (default 4096, `0` never primes), a fold a prime
   already tried without giving the carry a state, and folds past a 60 s cap are logged and left; the
   older units stay open until a later unit finds a warm cell, a savepoint or a group to continue
   from. No other path folds a slot's units from the first record. This is what lets a slot with more than the 512 units its
   capped folds read carry: the capped list loses its oldest unit on each rollover, which no warm cell or
   savepoint can follow. A carry records a watermark (`watermark`: its predecessor) and, in `open_units` (at most 32), every unit it queues a close for or could not read the close of; the next carry drops one only after it has seen that unit's durable `superseded` close, so a close that was declined or lost is asked again. When more than 32 are pending the watermark stops at the newest that fits. The next carry looks only at the units after the watermark, back to that carry (at most 32, following each unit's `previous` link, or the slot's succession order where a unit records none, as a persistent cron job's turn does not; `emit_carry._unit_before`), and at the retry list; it never reads a unit behind the watermark, closed or kept open for an entry no carry holds. With no watermark in reach (a carry written before it, or a watermark unit retention removed), or more than 32 units after it, a carry examines only the oldest 32 of those units beside the `previous` chain and the retry list, leaves the rest open with no close read and no close job, and records the newest unit it examined as its watermark; each later carry takes the next 32. A unit left past the batch that the fold read is still tail-checked on the writer's lane, so an entry it gains before the write folds the carry again. The previous carry's group is found where its successor's close records it (`carried_at`), so a group that landed after a long run of records is found. A unit closed `destroyed` is neither closed again nor put in `open_units`. Only when the carry will be written: a carry that stands down (not ready, over the prime budget) reads no close. A unit whose log cannot be read for an entry no carry holds is kept open and put in `open_units`, so the next carry examines it again. The writer's commit reads only the NEW unit's own log for what it gained since the fold (nothing when its tail has not moved), because its first turn lands right after the rollover, opening the file at a resume point the fold found off the writer (`emit_carry._resume_point`), and advances each lagging fold over those entries in one call, one state copy per fold. A unit already closed `superseded` is not closed again, and its
   tail is not re-checked on the writer's lane (`emit_carry._settled_units`). That
   order must END with the new unit, or nothing is carried: it is never moved there, since a reader
   would still fold the units in its own order and read twice whatever the move put before the
   carry. It is never the header clock's either: an owner with a recorded order places a unit the
   record does not name by succession, and every other fold reads `units_in_succession`
   (crew-log-projection.md, "Unit selection belongs to the fold"), so a backward clock step that
   listed a carrying unit before the unit it carries cannot have a later carry fold that unit again
   after it. Before anything is read, an older unit with a live turn of this process, or a child
   this process dispatched from it whose origin pin is still held (`emit_runtime.child_pinned_to`,
   opened or not: its closers are written into the unit it was dispatched from) or whose closer is
   still owed there (`emit_runtime.owe_child_closer`, counted from the closer's hand-over, when the
   pin is released, until the closer's `after` runs: landed, dropped or rejected), stands the carry
   down, because that turn or child is still writing what the carry would replace. Any other job
   the writer owes the unit, the predecessor walk's next hop for one, does not. The tail of
   every unit the folds read but the new one is taken (`emit_carry._unit_tail`, the segments'
   identity, size and mtime from stat calls alone, over each fold's unit list as
   `projection_readers.carried_fold_units` computes it, once: the slot's own units, the tree's, and
   the ledger join's units of other spellings; the fold then reads exactly those lists). Right after
   those tails and before any fold state is computed, the carry stands down for the whole slot,
   carrying nothing and closing nothing, when any older unit of the slot (every one
   `session_units_for_slot` lists, newest first, the openings first) holds a session-tree or
   creation record: a `session/opened` naming a parent on its head, or anywhere in its whole log
   (every segment, a first-match scan, `store.first_entry_of_types`) a `session/spawned`, a
   `session/adopted` or a `session/released` the tree would read; a unit that cannot be read for
   this stands it down too (`emit_carry._holds_tree_record`). The session tree, the
   created-session roster, revive's ownership check, the restart fence and the workers fold read
   those units, so such a slot keeps every one as before. A record landing after that read moves
   a tail, which step 3 answers. The units holding an entry no carry holds, a retired type's or an
   app's own guest entry (`store.uncarried_entry_types`), are found the same way
   (`_uncarried_holders`) and kept open in step 4. The
   ledger is read over the join its readers make: the units headed with every spelling the slot's
   ledger is reached under, then the slot's own (`session_ledger.ledger_carry_units(slot, newest)`),
   since a read under a caller's spelling folds those first and the carry replaces what they gave
   it. The first spelling is the ledger spelling of the `session_key` the new unit's own
   `session/opened` records, read back off its second line (`store.unit_opened_session_key`); a
   spelling the gateway names the slot from is found on the unit headers, whatever build wrote
   them, and any other in the slot's `aliases` record (crew-log-core.md, "A slot's units are
   carried, then closed `superseded`"). A new unit whose opening states no `session_key`, or cannot
   be read, carries nothing and closes nothing. Nor does a slot whose join lists a unit headed with
   neither the slot nor a raw caller key the gateway names it from, another conversation's unit
   (`emit_carry._joins_another_conversation`, `session_ledger.other_conversations_units`): a
   workflow's fallback tab and its chat. When a unit headed with another spelling may hold
   a carry of that spelling's own (its opening states a session key), the ledger is folded cold
   by `projection_readers.fold_joined_checkpoint`, which applies the leading spelling's own carry
   inside its units and stands the whole carry down when a unit of a later spelling holds one
   (crew-log-core.md, "A joined spelling with carries of its own"). A fold whose state is its
   empty start, and which the new unit alone leaves empty too, has nothing to carry. A slot's
   first unit carries only the ledger, and only when its ledger readers join units headed with
   a raw caller key it is named from (`projection_readers.ledger_units_of_other_spellings`); it
   has no older unit, so nothing is closed. Nothing runs when an owner does not read the new unit last, or when the
   new unit is no longer the slot's newest by succession (`emit_carry._still_slots_newest`,
   over `newest_unit_in_succession`): a slot that moved again before this fold ran, a reset and
   then a model switch for one, has a later unit whose own carry folds this one, and a carry from
   here would fold that later unit first and be published after it. Every fact this step and
   step 3's checks rest on is read from ONE strict listing of the store each (`store.held_listing`,
   held from the newest check through the fold, and again across step 3's checks): the slot's
   units, their order, each fold's unit list, every unit's log and tail, and each listed unit's
   header and opening, read once. So the carry stands down, writing nothing and closing nothing,
   when the session root cannot be listed, a crew log in it holds entries whose header could not
   be read (one whose header read and does not prove is no reader's, and stops nothing), a listed
   unit's header, opening or log will not read again, a fold's recorded-order file
   will not stat or read (only an absent one reads as no order), or a tail will not stat (step 3
   counts such a tail as moved, and step 4 keeps such a unit open); the slot's next unit carries
   instead.
3. **Write, in the new unit's bucket.** Nothing else appends to the unit while this job runs, so each
   state is continued over the entries the unit gained since the fold read it and the carry lands
   exactly where that state stands. Every fold's `session/carried` goes in ONE group commit. A state
   too large for one entry, an older unit with a live turn or a pinned child of this process or a
   child closer still owed to it, a later unit the slot
   opened while the fold ran (the newest-unit check of step 2, asked again here), or a unit the
   fold read that a `deleted-units` list names, or a list that will not read
   (`session-work-ledger.md`: a carry of it would serve a deleted conversation's state to whoever
   holds the slot key next) stands the whole carry down: nothing is written and nothing is closed.
   The list asked is the slot's and that of every spelling whose units the fold read, because a
   delete excludes a unit under the slot its header names (`emit_carry._deleted_since_the_fold`);
   the fold itself leaves out a unit excluded before it read.
   Every tail step 2 took is asked again too:
   a unit whose tail moved gained an entry the fold may not have read (a turn that started and
   ended in between, a late closer, a record), and a carry of the state read before it would
   replace that entry and let the unit's close hand it to retention. So the carry folds again from
   step 2, at most `emit_carry._CARRY_REFOLDS` times, and then stands down. What this relies on:
   the writer writes one slot's units on one lane at a time (`writer_groups`, keyed by each unit's
   header slot as this process notes it), so between these checks and the append no unit of the slot
   gains an entry and no later unit of it opens. The job asks the writer's hold for that lane first
   (`writer_groups.held_on_slot_lane`): the new unit's key can go while the fold runs off the writer
   (its session closes and `_forget_session` drops it, or the bounded map evicts it), and once its
   queue drains the writer keeps no frozen key, so the job is claimed alone, beside the slot's older
   units. It then notes the key again and queues itself again, where it was in its bucket,
   claimed on the slot's lane;
   a key that will not take (over `writer_groups.MAX_KEY_CHARS`) or a requeued job still claimed
   alone stands the carry down. A unit this process never noted (one an earlier
   process left) is written alone, and here only its own bucket's jobs reach it: its tail repair,
   which runs before the fold starts, and its close. The only other units a carry that gets this
   far folds are headed with a raw caller key the slot is named from (another conversation's unit
   stood it down in step 2), and only the ledger reads them: every ledger write into one is
   decided on this slot's lane too (`late_writes._joining_slot`, below), so none lands in that
   gap, and one decided after the carry is handed to the carrier. A carry of the ledger, the work board or the panel also
   publishes the new unit in that fold's recorded-order file, as that fold's newest record, so a unit
   that records after it follows it there. A unit the file does not name is placed by succession,
   after the recorded units before it (`session_ledger_control._succession_placed_units`), so an
   unpublished carried unit still folds after the units it carries, once the slot opens a later
   unit as well. The work tree reads the work board's file, so a carry of either one publishes it.
   An adopted Issue Radar 0.1.2 still calls `session_ledger_control._causal_units` by name, so that
   function keeps its rule (an unrecorded unit first, the slot's newest by succession last).
4. **Close, in each older unit's bucket.** `session/closed {superseded, successor}` goes on each older
   unit unless a live turn or a pinned child of this process still writes it, a child closer is
   still owed to it, its tail differs from the one step 3
   checked (a job already queued in its bucket appended first, after the carry read it), its header
   names another slot, it is already closed for good, it holds an entry no carry holds or cannot
   be read for that (`_uncarried_holders`, a first-match scan of its whole log taken after step 2's
   tails, so an entry landing later moves its tail), or the session-key probe finds a key that maps its id or
   cannot say. The
   unit's cached handle is then dropped the way `on_session_closed` drops a closed session's, because
   it holds the lease the sweep's removal needs SOLE.

**The probe is the gateway's, registered after readiness** (`set_session_key_probe`, from
`gateway_runtime/admission.py`), for the reason `set_child_liveness` is: the emitter has no route to
the session map and must not grow one. It is read only to WITHHOLD a close, the read `destroy` makes
before it claims `destroyed`. It raises, which reads as "cannot say", while the session map's file
could not be read (`writes_refused`), since a map that did not load holds none of its keys. Unset --
a CLI run, a test, an embedder -- no step runs at all, since no unit could be closed and a carry
would buy nothing.

**What a carry costs a reader is one replaced state.** The drivers that fold a slot's units, not the
folds, apply it (`projection_kernel.carried_state`, from `_SlotFold`, `fold_slot_checkpoints` and
`advance` given a slot; the tree reads are `_SlotFold` keyed by the root and `fold_tree_checkpoint`
passing the root), because only the driver knows which slot it folds: a unit of another slot joined
into a fold through `also_slots` carries THAT slot's state and must not replace this one's. An entry
that lands in an older unit after its successor's carry -- a forced reset's late closer -- no longer
reaches the slot's folds; the live turn and tail checks above keep the carry from being written
while such a turn is known to this process or such an entry lands during the fold, and keep the
unit open when one lands before its close. The writers that resolve a unit before their job runs
do not leave such an entry to those checks: the ledger (`emit_surfaces.on_ledger_recorded`,
through `_record_on_slot_lane`, for an update and for the one-time legacy
migration alike, which commits its marker only once each entry reads back at the unit and seq its
receipt names), the work board (`on_work_recorded`, whose
unit the report route resolves through `_conductor_unit`), its relay (`work_relay._queue_run`,
whose unit the relay's consumer resolves), the crew panel (`on_panel_published`) and the
dashboard (`_append_dashboard`: the agentic and custom writes, their refusals and failed runs, the
stale wake, and the crewmate feed's goal and waiting snapshots through `on_goal_recorded` and
`on_waiting_changed`, whose units the record and write routes resolve through `_newest_unit` and
the feed through its session, and a monitor's or the warm brief's `on_object_observed`, which
feeds the carried `objects` fold). The session tree's writers (`on_session_adopted`,
`on_session_released`, `on_session_spawned`) do not hand over: a tree record is appended under the
unit its writer named, and one that lands in an older unit after its `superseded` close keeps that
unit through the sweep (`store_retention._still_expired`, crew-log-core.md). For each, the decision, the append and the unit-order publication
(where the fold keeps an order; the dashboard folds read the succession) are ONE writer job in the
named unit's bucket, on the slot's lane, where the carry is committed too, so the carry lands
wholly before the job or wholly after it. A unit's key is its header's slot, never a caller's
spelling of it, except that a unit headed with a raw caller key an older build wrote
(`slack:<ts>`, `cron:<id>`) is decided on the lane of the slot whose ledger carry joins it: the
last slot `session_ledger._slots_named_for` names from that key, a `cron:<id>` key's `cron-<id>`
tab (its filename fold `cron_<id>` names no slot) and any other key's filename fold
(`late_writes._joining_slot`). Its ledger write is also looked up in that slot's units, which all
fold after it, and handed to that slot's newest unit once one of them carried the ledger, so a
write captured before that slot's carry is never replaced by it. A report, steer or relay destination
is never chosen from the slot index's unconfirmed no-wait map: the two lookups that name one
(`session_ledger.newest_work_unit`, `work_crew_log_units`) read inside
`store_units.destination_reads`, and every module that files a work record picks its unit through
them, so the work folds that read through them wait as on main. The work-ledger rebuild
(`work_ledger.rebuild_from_projection`) reads inside it too; other projection and prompt
reads keep the no-wait path. A unit the writer has no
slot key for (closed, which drops its key, or not opened
by this process) is claimed alone, so its writer notes the key first, a header read before the
job, and for a raw-key header that key is the joining slot's (`late_writes.note_writer_slot`): the
writer keeps the key a queued job was admitted under while the unit owes work, so a raw key would
keep the job, and the copy it queues onto the joining lane, off that lane. The job asks the writer's own hold, never the key map (`writer_groups.held_on_slot_lane`):
a job the writer did not hold on its slot's lane (the feed and the monitor tick's object
observation submit from the serving loop with no key, the warm brief's observation takes the
same path though it runs off the loop, and a key can go between the note and the claim and be
noted again by another write before the job asks) notes the slot whose lane decides it (the one
the store's listing files the unit under, or the one joining a raw-key unit), in the job on the
writer, and queues itself again on that slot's lane
(`late_writes.hand_to_carrier`), where it was in its bucket: the writer puts a follow-on a job
queues for its own unit ahead of every job queued after that job and ends the pass
(`CrewLogWriter._run_continuing`), so a later write of the unit never lands first. A requeued job still not held there raises
`late_writes.CarrierUnreadable`, retried and then reported not landed below; a slot whose key will
not take (over `writer_groups.MAX_KEY_CHARS`) has no lane and no carry (`_write_carries` stands
down on the same check), so its job decides where it is. Before it, the job finds the carry and hands itself to the slot's newest unit,
which asks again (`late_writes.hand_to_carrier`): `late_writes.carrier_after` answers that unit
when a later unit's carry of a fold the entry feeds landed in this process (`late_writes.note_carried`,
which `_write_carries` calls on the lane before it publishes the carrier's order; the folds an
entry feeds are the carried folds whose `affects` names its type, `late_writes.folds_fed_by`), when the named unit is closed `superseded`, or when a later unit's log holds a carry an
earlier process wrote (`late_writes._read_carries`: a `session/carried` for the slot naming one of
those folds). A restart
forgets this process's notes, and a unit a key still maps is never closed, so that read is what
finds such a carry then. It reads each later unit once per process, oldest segment first, skipping
a record without the carry's marker unparsed and stopping at the end of the carry's one group
commit; what it finds is noted, so the next write opens no log, and the slot's newest unit, the
ordinary writer, never reads one. A lookup that cannot be proven is never "no carry".
`carrier_after` reads the store once and strictly, inside one held listing
(`store.held_listing`): the slot the listing files the named unit under (whatever spelling the
caller passed), that slot's units, their succession and the carriers are all one store's, and each
listed unit's header and opening is read once. It raises `late_writes.CarrierUnreadable`, an
`OSError`, when the session root cannot be listed, when any crew log in it holds entries whose header
could not be read (it may be this slot's carrier), or when a read the answer rests on fails: a listed
unit's header or opening, a later unit's carry, the named unit's close. The writer retries the job
(the unit read again) and, given up on, drops it alone through its drop hooks
(`writer_failures._given_up_alone`), which report it as not landed: the ledger's receipt, and the
board's, panel's and dashboard's answers. The board relay's `work/charged` copies carry no drop
hook, so one given up on is counted lost by the writer and is not relayed again. It never lands in
a unit the carry may have replaced, and the entries queued behind it for the same unit land,
delayed by its retries. The cost is store-wide for as long as such a crew log exists, or the root
will not list: every slot's hand-over writes are retried (about 1.55 s) and then reported not
landed, no carry is written and nothing is closed, while transcripts and every entry that does not
hand over land as before. Core's other validating writers refuse in that state too: the child
closer's unit search (`resolve.unit_holding_child`), the work-board rebuild and the delete claim
(`delete_claim`). A stray file beside the units, a unit whose opening never landed, or a crew log
whose header read and does not prove (a copied or renamed directory, a link: no listing ever names
it, so it is no slot's carrier; `store.held_listing` omits it, `omit_disproved`), refuses nothing
here. After it, the carry finds
the older unit's tail moved and folds again, so it reads the entry. The job publishes the order for
the unit the entry landed in, after the append and only then. A ledger job settles a
`late_writes.Receipt` with that unit and the entry's seq, which is what the caller's durability
answer reads; no clock and no sampled seq decides any of it (`session_ledger.record_update`).
An app's own guest entry (`on_app_recorded`) is appended where its caller named, and nothing
carries it, so no unit holding one is closed, and the sweep keeps a `superseded` unit that gains
one after its close. The board, panel and dashboard writers wait for their answer
instead, and the feed is told it once through `on_settled`: it is released by the job that
appended (or found no log to append into) or by the writer's permanent drop of the first job or
of the follow-on it handed the entry to (a dashboard entry also by a refusal in the unit it was
handed to), or by the first job's `after` when it did not hand the entry on (a job rejected at
the writer's ceiling while a tail repair is owed skips its drop hook, `_settle_rejected`; a ledger
receipt is settled not landed the same way), never by a job that handed the entry on, and a waiter that gives up marks the entry
abandoned, so a handed-on or retried job that runs after it appends nothing. The hand-over
(`hand_to_carrier`) takes the caller's drop answer and gives it to the
follow-on as its `on_drop`, so an entry lost after it was handed on answers false like one lost
before, and a ledger receipt is settled not landed. A carry
does not keep four things, which are lost once
the older units are collected: a worker's legacy reports for the operator's work-board rebuild, a
board's count of units left out past its limit, the context panel's history of past turns (the
`usage` session fold read over the slot) and the root card's tool tally (the `tools` session fold over the slot's succession chain).
crew-log-core.md lists them, with what each reader then shows, under "A slot's units are carried, then
closed `superseded`".
