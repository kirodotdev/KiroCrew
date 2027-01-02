# Member Event Log

Owners: `kiro_crew.eventlog`, `kiro_crew.eventlog_hooks`,
`kiro_crew.dashboard.handlers.members` (served from its `members_<role>` owners),
`kiro_crew.dashboard.websocket_hub`,
`website/src/state/memberProjectionStore.ts`, `website/src/state/useMemberProjection.ts`,
`website/src/api/membersQuery.ts`

## 1. Purpose

`kiro_crew.eventlog` gives every crew member one append-only log and derives the Members page's state from it. It replaces assembling each roster row at request time from many sources (the agents config, a binding file, a rules file, an activity file, the in-memory slot table, the auto-nudge registry, client caches), none of which recorded *what changed*.

The log is the record; every view is a fold of it. A change appends one event,
the event folds into projections, and changed projected values are pushed to
connected dashboards as whole values. Projection-backed fields update without a
roster refetch. `GET /api/members` remains the cold-start baseline and a
finite-stale registry read, and the activity query remains the source of
loading/error state and its `capped` flag.

The roster read is a **pure read**. It creates no log for any member: a member
with no log is served from live config with an empty baseline, because opening a
page is not an event in that member's life and a create per row is a directory, a
header write and an fsync each. Each roster row also carries the `roster` view
ALONE, the one view a list row paints; the activity timeline, the patrol state and
the driven-slot list belong to the detail drawer, which is open for one member at a
time and reads them from `GET /api/members/{slug}/projections`. The cost of a view
is the fold it walks, so carrying four per row made the roster scale with every
member's event count rather than with the number of members.

## 2. Storage and the envelope

Each member's log is a `member`-kind **crew log**, so it lives at `<data_home>/crew-log/members/<store name>/log.jsonl`, where `<store name>` is the readable-plus-digest fold of the slug that every crew log uses. `kiro_crew.eventlog.log` is an adapter over `kiro_crew.crew_log.store`; the bytes, the locking, the durability, the torn-tail repair and retention all belong to that store, which already owns them for the `crew` and `session` kinds.

A third kind rather than a second mechanism, because the protection is named at the root: `crew-log` is masked from a sandboxed process (`sandbox._CREW_HIDDEN_LEAVES`) and refused to the agent's own file tools (`security.paths._CREW_SECRET_LEAVES`), so a kind placed under it inherits both. Dispatch trust reads this log, and an append-only record an agent can rewrite is not an append-only record — that property has to hold by where the file lives, not by someone remembering to add a second fence entry when a new log appears.

**One door removes a member's whole unit, and the roster is what opens it.** `MemberEventLogService.remove_unit` calls the store's `remove_unit` and drops this service's cached log and name for that slug in the same step, and the dashboard's crew-delete route is its only caller: the member whose config record has gone has no reader left for its history, and nothing else collects it, because the retention sweep ages a `session` unit from its `session/closed` and a member log has no such entry. Other member-delete paths do not reach this door; `crew-log-core.md` names them and says why widening the reach is a separate decision. The caller's reason arrives as a predicate the store calls as its `guard`, so it is re-asked under the removal's own lease hold — a same-name member created between the delete and the removal derives the same slug, and that unit is then its history. The predicate takes no argument deliberately: whether a member is still in the roster is a property of the config, not of the file, so re-reading the log there would answer a question nobody asked. The caller holds `memory_store_namespace_lock` across both the predicate and the unlink, because the predicate reads config and another process allocating the same member id would otherwise land inside that gap. `crew-log-core.md` states the authorization and its fail-closed direction in full.

**A removal takes the member's pre-log activity source too, and that is what makes it mean anything.** Those rows are the member's own history from before the log existed. They live OUTSIDE the unit under `members/<slug>/`, while the marker recording that they were folded lives INSIDE it -- so a removal that took only the unit would leave the history on disk AND re-arm the fold, because the next fresh `ensure` finds no marker and reads the source again. That next `ensure` is not hypothetical: appends are queued on an ordered executor, so one submitted before the removal runs on a worker after it, and the store does not stop a second process from appending. Removing the source settles it for every writer at once, where a process-local bar could not: a later append then recreates at most an empty header, which carries nothing. Every name the fold reads is covered -- the live file, its one rotation, and the retired names the fold renames them to. **A unit the store does not find leaves that source behind too, so the cleanup runs for an absent unit as well, and there it re-asks the roster itself.** A member whose log was never written, or whose fold has not run, has its history ONLY in that source, so skipping it there would leave the delete having removed nothing at all. The store calls the predicate as its guard only when there is a unit to hold, so for an absent one there is no answer to inherit; the predicate raising rather than answering keeps the source, which is the direction every other decision here takes.

**The directory is PINNED to a descriptor and the leaves are unlinked by BASENAME against it.** `members.member_dir` resolves and then only containment-checks the result, so `members/<slug>` swapped for a link to a PEER's directory resolves inside the members root, passes that check, and returns the peer's real directory -- where these four names are ordinary files, so a link test on the leaves is false and the unlink destroys a live member's history. For a member whose own fold has not run, that file is the sole copy. `members/<slug>` is deliberately agent-writable, which is what makes the swap reachable. A test on the NAME cannot close that, whatever it tests for: the test and the unlink are separate syscalls, and whoever can plant the link chooses when. `platform_compat.pin_directory` refuses a link AS IT OPENS -- POSIX through `O_DIRECTORY | O_NOFOLLOW`, Windows by opening a reparse point as itself, so it answers for a junction as well as a symlink -- and every unlink then names a basename against that descriptor, so a later swap of the name reaches nothing. Windows has no `dir_fd`; there the same handle is what closes the window, because a directory held open without `FILE_SHARE_DELETE` can be neither renamed nor deleted, nor can any directory above it. **`O_NOFOLLOW` binds the FINAL component only, so the members ROOT is pinned first and the slug is opened relative to it**: `members_root()` is an unresolved path under the data home and nothing seals the `members` component, so a link planted there redirects an open of `members/<slug>` however carefully that leaf is no-followed, and the unlinks land outside the member area entirely. Two pins settle it -- the root refuses a link as it opens, and the slug is opened THROUGH that descriptor, so neither name is re-resolved from a string afterwards. The leaf test is kept as well, and it is not a second guess at the directory: it covers a single file swapped inside a directory that is genuinely this member's, where the worst case is removing a link rather than the file it names. The step REPORTS rather than shrugging: every name is attempted even after one refuses, and the answer is true only when none of the four is left -- including one left deliberately, because a name that is a link is a name the fold can still read through. A false answer keeps the unit, and with it the marker that stops the fold reading whatever survived.

**The companion cleanup runs INSIDE the unit's cross-process lease.** `store.remove_unit` acquires that lease `sole` and cannot share it, so a caller that removed the legacy source after the function RETURNED would do it in the window between the release and its own next line -- where another process's `ensure` creates the unit afresh and folds the source back, because the fold's completion marker died with the unit. The source removal is therefore handed to `remove_unit` as its `in_hold` action, which runs FIRST -- before the unit's own contents, because the fold's completion marker is part of that unit, so destroying it while the source survives arms the fold instead of finishing the job. A false answer from the step keeps the unit, its marker and the source, and reports `failed`. The parameter is optional, so the session delete funnel and the retention sweep pass nothing and are unaffected.

**The absent-unit branch takes that lease itself.** The race it has to win is a peer creating the very unit the store just failed to find and folding this source into it, and the lease is a file beside the unit's segments -- so the directory is created to carry it, the lease is taken, the source goes, and the directory goes again. That directory holds no segment, and `unit_ids` proves identity from a segment header and skips a directory with none, so it is not a unit to any reader while it exists; a lease that cannot be had answers false with the source untouched. **One residual remains, stated rather than implied.** A contending writer still makes the removal answer `owned`, in which case nothing is removed at all -- which is honest rather than a half-done delete, and is why no retry is added: `REMOVE_OWNED` does not distinguish a contending lease holder from the guard finding the slug claimed again by a recreated namesake, and that second case is a correct refusal a retry would hammer.

Line 1 is a header, not an event:

```
{"type":"member","version":1,"id":"<slug>","name":"<name>","createdAt":<epoch ms>}
```

Every later line is a crew log entry, which this module presents as the envelope `{"type", "seq", "time", "data"}`. Two translations live in the adapter and nowhere else, so nothing above it changes:

- **`seq`.** This module's `seq` IS the crew log's entry number: the header is 0 and the first event is 1, on the wire exactly as in the file. No offset is applied at the boundary, so the wire number always agrees with the stored one. `last_seq` is read off the newest event rather than counted from the list, because a damaged committed line is skipped on load and a counted cursor would then hand a subscriber a position that re-delivers an event it already folded.
- **Contributed types.** A crew log keeps one guest type namespace, `app:<name>/<action>`, and grants it to the `member` kind; the contribution protocol spells the same thing `<app>/<action>`. The stored form carries the `app:` prefix so the log's own ownership rule decides the write, and the emitter is derived from the type so a caller cannot attribute an entry to a different app. Reads give the protocol spelling back.

Damage is answered at three grains. A torn trailing line — trailing bytes that are not a complete line — is repaired by truncating to the last committed byte, and load then returns normally. A damaged line *inside* the committed region costs a reader that line and nothing else: refusing the whole file would turn one unreadable entry into a member whose entire history is unopenable, and the entry is unrecoverable either way. An unreadable **header** is fatal and raises `LogCorrupt`, because without it nothing in the file is attributable to this member; `members.record_activity` reports that as `False` and `members.read_activity` as `[]` rather than raising.

Writes are serialized per member in-process and across processes by the store's own lock, which re-reads committed state under the lock so a second writer takes the next `seq` rather than duplicating one.

Discovering member logs through `MemberEventLogService.slugs()` reads only each
log's header line, so that directory scan follows the number of members rather
than the size of their logs. This is service-level log discovery, and it is also
what the roster read enumerates with: one pass answers which members have a log at
all, so a row whose member has none is served an empty baseline without probing,
and without creating, per row. A slug comes from the
header rather than the directory name, and only when it folds back to the directory
it was found in — the fold is not reversible, and a directory carrying another
unit's id must not be enumerated as that other unit.

**Service retirement.** `MemberEventLogService.close()` releases every cached `MemberLog`'s write lease at once, drops the caches and clears the projection registry's back-reference to the service. The service sits in a reference cycle, so leaving the release to the cyclic collector would strand an open descriptor under a torn-down directory on Windows. `set_service` closes the service it replaces, and `get_service` closes the outgoing one when a data-home change forces a rebuild. Afterwards the service answers reads as empty and re-opens on demand.

**The pending-append ceiling is RESERVED, not merely checked.** The future a caller
adds to the outstanding set does not exist until the pool accepts the work, so the
set cannot be added to while the decision is being made. A check alone therefore lets
several callers each pass a count that was true for all of them and then each add,
putting the set past the ceiling by one per caller. Reservations are counted
alongside the set and released the moment the future joins it, which makes the
decision and the claim one step.

**Queue acceptance is not a completed write, and only a caller that keeps a
RECORD of the write has to care.** `submit` answers whether the append was
queued; the append itself runs later on the ordered worker and can still fail
there. A caller that keeps no record loses exactly the event it handed over,
which the queue's ceiling already documents. A caller that keeps a CHECKPOINT
loses every later retry too, because its next pass compares against a checkpoint
claiming the event was written -- so the worker reports a failed append back and
the next pass recomputes exactly those transitions. The report carries a
CORRECTION rather than a key, because the two directions need opposite ones: a
failed open is retried by leaving the key absent from the checkpoint, while a
failed close has to put it BACK, since the checkpoint has already moved past that
key and removing it again computes nothing. That is the rule the slot
open/close path follows, and it is why the message and patrol paths correctly do
not read the answer.

Queued appends are drained before every HARD exit. `os._exit` skips `atexit`, so
the module's own hook does not run on the gateway's shutdown paths; both of them
drain explicitly, beside the sibling drain the session log already does there, and
a test asserts no hard exit in that module is left without one.

The drain waits for RESERVATIONS as well as registered futures. `submit` takes its
reservation, releases the lock to call `pool.submit`, and only then registers the
future, so for the length of that call an append is counted in the reservation count
and absent from the outstanding set. A drain that reads only the set sees nothing
there, answers that the log is complete, and the force-exit path that asked goes
straight to `os._exit` -- losing an append with no replay to recover it. There is
nothing to wait on inside that window, because the future does not exist yet, so a
reservation is polled at a short interval until it becomes one. The poll is bounded
by the drain's existing deadline rather than added to it, and a drain with nothing
outstanding still returns immediately.

## 3. Event vocabulary

`kiro_crew.eventlog.types` is the built-in vocabulary; `MemberLog.append()` rejects any other type except a contributed `<app>/<action>` whose namespace is not one of the reserved `member`, `activity`, `slot` and `patrol`.

| event | data | appended by |
|---|---|---|
| `member/config` | the roster's config-derived fields plus `changed: [field, ...]` | `dashboard.agent_admin.crew_update` (reached through the `handlers.agents` facade) after a save that changed at least one roster field; `handlers.members.api_members` when the folded roster disagrees with the agents config (hand-edited config) |
| `member/binding` | `{slot_key}` | `handlers.members.api_member_thread` after the DM binding is written |
| `member/rules` | `{text}` | `handlers.members.api_member_rules_put` after the rules file is written |
| `member/reset` | `{reset_at}` — ISO-8601, the server's clear time; the chat pane folds every row written before it | `handlers.members.api_member_fresh_start`, on a `cleared` outcome only; a queued clear appends nothing |
| `member/message` | `{ts, preview?}` — `preview` only for a SPEECH row (`user` / `assistant` with visible text); a machinery row (tool call, auto-nudge turn, envelope, say-nothing reply) carries `ts` alone, so the roster's `last_message` keeps the last thing said while `last_active_ts` still bumps. The payload is built by `eventlog_hooks.member_message_payload`, whose preview is `preview_text.speech_preview` (strip markdown → redact → cap at 120 with `…`) — the same function the cold roster read uses through `last_speech_info`, so the fold and the read agree byte for byte | `DashboardState._record_member_row`, wired as `Slot._on_row`, for every LIVE appended row on a member DM slot except a boot's row about the thread's Trust (`system_notices.is_restart_notice`), which nobody wrote and so moves no recency; the cold floor (`last_speech_info`'s tail walk) and the history list's preview walk (`last_message_info`) skip the same row, for recency, preview and the stop chip alike |
| `activity/record` | the participation record, including `ts` and `via` | `members.record_activity` (replaces the former `activity.jsonl`): `via="chat"` from the chat runner when a session opens on the member, `via="select_crew"` from `POST /api/member-routing/decision` on a crew bind, `via="auto-improvement"` from the Auto-Improvement app's crew runner when it opens a crew session, `via="spawn"` from the sub-agent run turn when a `spawn_run(crew=...)` run's session opens; a respawn of the run adds none, and a continuation records nothing |
| `slot/opened` · `slot/closed` | `{slot_key}` · `{slot_key, reason}` | the `slots` broadcast, diffing member-driven slots against the previous set |
| `patrol/started` · `patrol/stopped` | `{slot_key}` · `{slot_key, reason}` | the auto-nudge state callback in `slack.gateway` |

Live presence is deliberately not in the log. A slot's `running` flag and its approval prompts keep riding the `slots` frame; the log holds facts a person may later ask "when did that change, and why" about.

The binding and rules files remain. They are the trust subsystem's fail-closed fences, read on paths that never consult the log; the events beside them are the page's record of the same facts.

## 4. Projections

`kiro_crew.projection.ProjectionRegistry` folds events through registered units. A unit is `{key, state_version, init(), apply(state, event), view(state)}`. `apply` returns the **same object** for an event it does not care about; the registry treats identity as "no change" and emits nothing for it. Folds are incremental — each new event passes through every unit once — and folded state is cached per `(key, slug)` with the `seq` it has observed. A unit sees a member's full history once, lazily, the first time that member is touched.

The registry is a shared kernel rather than this module's own: it owns no event type and no path, and reads an event's `seq` through a reader its client supplies, so the member log's `Event` TypedDict stays in `kiro_crew.eventlog.types`. This module imports those names from `kiro_crew.projection` directly and keeps no projection module of its own.

A fold resumes from a **savepoint** instead of replaying the whole log. One JSON file per unit holds `{state, watermark}` beside an identity block — the log's `origin` and its first retained `seq` — and a **witness**, the digest of the raw records the state was folded from. It lives under the member's own log directory, at `<store dir>/projections/<slug>/<key>.json`, so it inherits that directory's fences and is removed with the member. A savepoint is a shortcut and never an authority: the identity block is compared **verbatim** and never interpreted, and a mismatch there, a changed `state_version`, a payload naming another fold, or a file that is unreadable, oversized or malformed all collapse to the same answer — fold from the start, which reaches the same value at more cost.

Two conditions decide that, not one, because equality cannot reach the second. The identity block covers what is fixed once a fold is done. The **prefix digest** covers whether the bytes the state was folded from are still the bytes in the file, and this log needs it on its own terms: a damaged committed line is skipped on load, so a cold fold omits what it contributed while a savepoint written before the damage keeps it, and a resumed fold never revisits the region below its watermark. Without the digest those two reads disagree for the life of the member, which is the one thing a savepoint may not do — lagging is allowed, holding a value no later read reproduces is not. The predicate is `kiro_crew.crew_log.checkpoint.prefix_admit`, the same one the crew log calls, over the `raw_prefix_digest` and `raw_records_through` helpers that sit on `CrewLog` precisely so one mechanism serves both clients. A payload carrying no witness says nothing about its own bytes and is refused, which retires every file written before the witness existed at the cost of one cold fold. Growth above the boundary is not a change: the walk stops at the record count the witness names.

The digest is read **before** the fold consumes the file and re-checked after the pass, because one read afterwards can certify bytes the pass never saw — a consumed record that changed in between would be hashed together with state folded from its earlier value, and every later resume would recompute those same changed bytes, match, and serve that state for good. Resolving the record boundary decodes one record at a time, so it runs only where the threshold below could earn a write, or where a resume has a prefix to answer for; a load that resumed nothing and can write nothing pays nothing for it. A witness certifies one boundary, so a unit standing at another seq is skipped and waits for a pass whose witness covers it. The reader side has a residual: a savepoint whose witness names a seq below its own watermark is still admitted, because the kernel hands `admit` the identity and the witness but not the watermark it restores, so entries between the two are covered by neither check. This writer cannot produce such a file (it stamps one witness per pass); it takes an edit inside the member's fenced log directory. `test_member_savepoint_prefix.py::test_a_witness_below_its_own_watermark_is_still_admitted` pins today's answer.

That recheck governs the restored **state** and not only the write. The identity block and the digest are both read while the savepoints load, so a change below the watermark inside the same pass is admitted on bytes that were still intact, and a resumed fold never returns to that region to notice. Refusing the write is not enough there: the state is already in the registry and would be served for the life of the instance while disagreeing with every cold fold. So a resume whose prefix stopped holding — and one that produced no witness to check, which leaves nothing to compare — is discarded and the pass folds from the start instead. A pass that resumed nothing skips the recheck, having already folded the whole file through its own tail.

`_get_log` restores every unit it can and then folds the tail past the **lowest** watermark of the set: units save independently, a unit already past an event drops it on its own watermark, so one shared pass cannot double-count and costs the newer units nothing. That tail fold announces nothing, exactly as a fold from the start does not: its events are history the store already holds, and a `member_projection` frame per historical transition would republish a member's whole log to every already-connected socket as live change. A write is spent only once the folded tail passes 256 events, matching the crew log's own `MIN_ADVANCE_ENTRIES`, because a lagging savepoint is still correct and rewriting every unit's file on every load is the cost savepoints exist to remove rather than relocate; the write goes through `atomic_write`, so a failure leaves the in-memory state authoritative and the previous file intact. `ensure` reads through `_get_log`, so it takes the same resume: it is called once per member on every roster read and once per message, and a fold from the start there puts each member's whole history on the request. A log `ensure` publishes itself is folded from the start, which costs nothing because that log holds no events yet. A savepoint written by the pass just before the migration appends its events lags by them, which is what a savepoint is allowed to do -- the next load folds that tail. What this removes is the fold, not the read: `MemberLog` materialises its event list on load either way, so the saving is one `apply` per unit per skipped event.

A held instance can be arbitrarily behind the file, because the store does not stop another process from appending, so a read that finds the file changed folds what another process committed before serving anything. That catch-up drives the range above the lowest watermark of the set — except when nothing is folded yet, where it primes over the same range instead. A log with no events leaves every unit's cell at the empty watermark, and a cell still holding `init()` cannot take a range: driving one event at it would fold that event alone and stamp its `seq`, after which the entries before it are below the watermark and dropped for good. Priming reaches the state a cold fold reaches, and the append path bounds the range below its own event so its `drive` remains the call that announces the change, which priming deliberately does not do.

One unit's state blocks the shortcut today: `DrivingProjection` holds its open slots as a `frozenset`, which the kernel store cannot serialize, so its file never reaches disk — and a set missing one unit drops the floor to empty, so every load folds cold. The guard above is therefore in place ahead of the shortcut it protects; making that state serializable is what turns the shortcut on, and doing it without the guard is what would make the disagreement live.

`kiro_crew.eventlog.members_projections` registers four units:

| key | view | fold |
|---|---|---|
| `roster` | the roster row minus `running`, with `name` and `slug` overlaid from the header | last-wins over `member/config`, `member/binding`, `member/reset` (→ `reset_at`), `member/message` — except `last_active_ts`, which is MONOTONE (see below) |
| `activity` | `{recent: [record...] (≤50, newest first), today, week}` | ring buffer of `activity/record`; counts derived from each record's `ts` at view time |
| `wake` | `{patrol: armed \| stopped \| none, slot_key?, stopped_reason?, since?}` | `patrol/started` / `patrol/stopped` last-wins |
| `driving` | `{open: [slot_key...]}` | set add on `slot/opened`, remove on `slot/closed` |

**`last_active_ts` is the one monotone field in the `roster` fold, and it is what the Bots roster's Recent sort orders by.** "When was this member last active" is an answer time only ever moves forward, so a fold that took each `member/message`'s `ts` last-wins could only ever be wrong when it moved DOWN — and one writer moves it down by design: `reconcile_member_preview` corrects a stale quote by appending a `member/message` carrying the TRANSCRIPT's epoch, which is the last thing SAID and is therefore older than any machinery turn since. Under last-wins that correction reset recency to the last speech on every roster read, in an append-only log with no compaction and nothing to reopen it, so a Bot the user had just messaged sank back to where its quote was from. Taking the greater keeps both writers honest: the correction still lands its quote, and no writer has to know what the recency was before it. `_parse_ts` normalises the event's value first, so an ISO string folds to epoch seconds and a `None`, a bool or a non-number leaves the held value alone rather than becoming an ordering key.

**The monotone rule has a ceiling.** Before the compare, `RosterProjection.apply` clamps the candidate `ts` to the fold's own wall clock plus `_FUTURE_TS_SKEW` (300 s). Monotone-greatest has no upper bound and the log is append-only, so a `ts` from a jumped-forward clock (VM resume, NTP step, hand-edited ISO string) would otherwise latch for the life of the store and pin the member atop Recent. A clamped future `ts` still advances a staler recency, but never past the present plus that tolerance; skew inside the tolerance passes unchanged.

**The roster read takes its `last_active_ts` from this fold, floored by the transcript.** `handlers/members_roster.py` `_recency_for_row` reads the response's own `roster` projection block and returns `max(folded, transcript)`. The fold is the authority because it sees what the transcript cannot: a machinery turn that carries no speech, and a row appended but not yet flushed to disk. The transcript's speech-only epoch stays as a FLOOR, not a rival — these events ride a best-effort hook a queue ceiling may drop, and a member whose log cannot answer at all (no log yet, a slug shared by two members, a read the store will not prove — every one of which answers an empty `values`) has only the transcript. Because the row and the projection block it ships now carry the ONE value, the client's higher-seq-wins merge has one reading to reconcile rather than two: `MembersPage` merges `last_active_ts` as the GREATER of row and pushed frame, which is what lets a live `member_projection` frame reorder the roster with no refetch. `last_message` keeps the opposite rule for the reason given under the reconcile below.

**`reset_at` keeps only the latest reset.** It is last-wins like every other field here, so a second fresh start overwrites the first and the pane folds everything above the newest boundary after a reload — including rows an earlier boundary had already unfolded. The earlier `member/reset` events stay in the log as the record of when each clear happened, and no read consults them: the pane draws one divider, so the fold needs one boundary.

`MemberEventLogService.snapshot(slug)` returns `{asOfSeq, values}` for all four. `history(slug, before, limit)` returns a newest-first page of envelopes.

## 5. Load-time closers

An open span whose owner is gone is closed by the reader, not by a bystander writing live. `eventlog_hooks.reconcile_members_at_startup()` runs once the auto-nudge service and the slot table have been restored, in its turn of the quiet queue ([slack-gateway](slack-gateway.md)), at most a minute after the last saved chat is back; it decides from the live slots and loops of that moment. It first resolves every configured name that can claim a slug, including malformed legacy names, so a filtered name cannot make another claimant appear unique. It reconciles only members with dispatchable display names, a resolved unique slug, and either no log header or a header holding that exact member name. A header equal to the slug (the nameless-writer placeholder) is ambiguous, not owned: a retired member without a `member_id` whose name folded onto itself leaves nothing reserving the slug once pruned, so a recreated display-name member can be allocated the identical identity; the sweep skips such a log rather than write one member's state into another's, and the roster read (`handlers/members_roster.py`) serves that log's projection but never reconciles config or preview into it. Skipped non-dispatchable names and unresolved slugs are reported as aggregate counts. Ambiguous slugs, placeholder and foreign headers, and per-slug failures report only the path-safe slug, never the display name, header value, or exception text. For every admitted member whose `wake` says `armed` while the service holds no loop for that slot, reconciliation appends `patrol/stopped {reason: "interrupted"}`; for every `driving.open` slot absent from the slot table it appends `slot/closed {reason: "interrupted"}`. The closer is written, so the next reader does not recompute it, and a second run appends nothing. A patrol killed by a gateway restart therefore renders as "Patrol stopped — interrupted" instead of "no patrol scheduled".

A boot CLOSER is re-validated under the lock that writes it. The startup reconcile
decides each closer from a snapshot and appends it afterwards, and it runs as a
background task concurrent with the gateway going live -- so a slot it read as
durably open can legitimately be reopened, or a patrol re-armed, before the closer
lands. The log is append-only with no compaction, so a closer written after a live
open is a permanent regression of the projection, and not a self-correcting one: a
later restart's reconcile reads the state as closed and has no reason to reopen it.
The closer therefore goes through an append that re-asks whether the state it closes
is still there, handed the CURRENT projection rather than the caller's snapshot, and
writes nothing when it is not. Declining is a normal outcome, not a failure: it means
the state closed itself while the reconcile was deciding.

Coming back unplaced is the outcome that is neither a write nor a decline, and it
has two forms. Foreign writes can keep moving the tail out from under every attempt,
and the append then raises `CloserTailContention`; or write ownership can stay held
elsewhere for the whole contention budget, and the store refuses the append instead.
Both report the same three facts -- the closer is unplaced, nothing was learned about
whether it applied, and the closers below it are unaffected -- so the sweep treats
them as one; a refusal also carries the store's guarantee that nothing was written,
which is what makes another attempt safe. It answers them in two ways. Within one
member, each closer's contention is contained and re-raised only after its siblings
have been attempted, so one unlucky closer cannot suppress the rest -- without that, a
contended patrol closer would leave the same member's interrupted slots untouched.
Across members, the contended ones are collected and swept a second time, because each
step re-decides from a fresh snapshot under its own predicate and so is safe to run
twice. A member still contended after that pass keeps its interrupted state until the
next boot re-decides, and the warning above says so.

`emit` never PROPAGATES a failure, because a caller recording a transition must
not be brought down by its own bookkeeping, but it does not discard the outcome
either.
It answers whether the event landed, so a caller whose only record is this event can
tell an omitted transition from one that never happened, and it reports a failure
rather than logging it at debug, because that distinction is the one a projection
built from this log exists to make. The two boundary writers do not need the answer:
each fences its change through an authoritative store first and answers 500 when the
fence itself fails, so their event is a second copy rather than the record.

A placeholder therefore survives only where resolution comes up empty: a member the
config does not carry at the moment their first event is written. Should that member
later appear in the roster under a name the slug does not equal, the comparison must
not read the placeholder as a second member -- a slug is a lossy fold, so it differs
from almost every real name, and blanking the member's own state over a value that
was never a name is the wrong answer. `logged_name` reports what the header holds,
and the roster read is where the placeholder is recognised. The same holds for the
activity view, which keeps only the owner's records: for a placeholder header the
roster and drawer reads hand the service the slug's only member name
(`adopt_roster_name`), and an `ensure` with an exact name the config holds as the
slug's sole member does the same, so the member's own records are not scoped out. A
nameless writer keeps the name already adopted unless the config's sole member is now
the slug itself, and a header holding any name other than the slug is never replaced.
Until an owner is known, a pushed `activity` frame that would drop records is
withheld, because the client keeps one view per sequence and an empty one would
outrank the full view a later read serves at that sequence.

## 6. Transport

`GET /api/members` rows carry `projections: {asOfSeq, values}` — the baseline,
narrowed to the `roster` view. `asOfSeq` is carried through that narrowing
UNCHANGED, because it is a property of the log rather than of the subset: the client
seeds each key at that sequence under higher-seq-wins, so a live frame that already
moved a row past it keeps winning, and a key absent from the narrowed block leaves
whatever the client holds for it untouched.

`GET /api/members/{slug}/projections?member=<name>` serves ONE member's whole
snapshot, which is what the detail drawer mounts on. It serves the whole snapshot
rather than a named subset: the drawer reads three views today, the projection set
is extensible (an app contributes its own `<app>/<name>` key), and a per-key
allowlist would silently withhold a view the moment one is added. `member` is
required for the same reason the activity read requires it — a slug is a lossy fold,
two names can share one log, and a whole-member projection served on the wrong name
renders one member's work as another's. The route proves the member OWNS the slug
before reading: the name derives this slug, the name exists in config, and it is the
only name that derives it. Without the first of those, `member` could name a second
member while the path names a log, so the answer would be one member's whole folded
state served under another's name. The route writes NOTHING -- not even a config
correction. That comparison needs a config loaded earlier in the request, so an append
carrying it can undo a save that landed since; the roster read owns it, running for
every logged member on every poll, and its correcting append raises the log's sequence
so the corrected value outranks an uncorrected one under the client's higher-seq-wins
rule. Like the roster read, it also creates nothing.

This tree currently exposes no raw-envelope HTTP read for member logs;
`MemberEventLogService.history()` is an internal page API.

Raw envelopes therefore stay in-process. At the network boundaries,
`GET /api/members/{slug}/activity` emits an allowlisted record and redacts its
operator-supplied `project`, while roster baselines and WebSocket projection values
run through the shared recursive exfiltration-URL and credential chain. The
projection pass covers dict KEYS as well as values, so a future nested writer cannot
leak operator-supplied text through a key. Two keys whose redaction collides merge,
which requires both to have carried a credential, so what is lost is already-redacted
content.

Two WebSocket frames, both `{type, data}` like every other broadcast and both classified owner-only in `ws_event_scope` (`MEMBER_LOG_EVENTS`). Owner-only here means the owner's dashboard socket alone, not every dashboard user: `WebSocketHub._ws_client_allowed` also refuses them to a non-owner dashboard session (a Telegram, Teams or Webex allowlist link), audited `owner_only`, and `ws.py` sends the `members_subscribed` baseline only on an owner connect. The REST reads that carry the same data, `GET /api/members`, `GET /api/members/{slug}/projections` and `GET /api/members/{slug}/activity`, apply the same boundary: after the app-caller guard and before any config or log read, `require_owner_dashboard_request` answers a non-owner 403 `owner_only`, and a granted read leaves an `allowed` SEL record (`members.list.read`, `members.projections.read`, `members.activity.read`), as the briefing and rules reads do. A Shared Crew teammate passes the owner gate (`shared_crew.teammate_access`), so they read the owner's roster and reach every Bot route, and their dashboard socket is an owner socket that gets these frames and the baseline; a relay teammate's granted read is filed under their relay label (`resources="relay_teammate"`, `members_access._audit_owner_read`). Thread opens seed the Bot's configured approval mode for either caller, and unset modes use `MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE` (trust). A teammate creates, edits, exports and deletes Bots, reads and writes their rules, goals and briefing, and stages, keeps or discards a Dashboard page, as the owner does. The Bots page hides Import from file for a teammate (and with it the Profile card's Make a copy, which lands through the import card), and words a thread open's `owner_only` refusal as who may chat rather than as a failure:

| frame | data | client rule |
|---|---|---|
| `members_subscribed` | `{lastSeqs: {slug: seq}}`, sent once to a new owner socket after the connect snapshot, from a task of its own | drop held rows whose `seq` exceeds `lastSeq`, plus cached slugs omitted from the readable baseline; if anything was dropped, repair BOTH reads that own those values, because the truncation drops every key a slug holds while a roster row carries the `roster` view alone. Each is RESET rather than invalidated: invalidating a query with no enabled observer only marks it stale, so its pre-rollback block stays cached and the next mount seeds the store at the sequence the server just rolled back, after which higher-seq-wins rejects the authoritative lower-seq baseline and the rolled-back value repaints as live. Neither read is exempt — the per-member one is disabled while no member is open, and the roster's only observer away from the members page is the Bots gate, which holds it enabled only while eligible |
| `member_projection` | `{slug, key, value, seq}` — a whole projected value, emitted only when a unit's view changed | higher `seq` wins; a replay or a stale frame is dropped without checking contiguity |

The two rules are deliberately different. A whole-value frame needs no gap detection because a stale frame is simply lost to a newer one; only a delta channel would need a contiguity check, and this transport carries none.

The baseline closes a race that reading it would otherwise open. Reading `lastSeqs` offloads to a thread, because on a first dashboard connect it parses every uncached member log and would otherwise stall the serving loop. That can take seconds on a home with many Bots, so `ws.py` sends the baseline from a task beside the connect: the socket marks itself, starts the task, and goes on to its other connect frames and to what the tab sends. The socket is already registered for owner broadcasts by then, so a `member_projection` append landing in that window would be delivered ahead of a baseline computed before it, and the prune rule would delete the newer row with no correction until that slug next changes.

Sending the baseline before registration does not fix it: the connect snapshot is the first frame a socket receives by contract, and `test_chat_send_echo_scope` reads that frame and treats its arrival as proof the socket is registered for echoes, so a baseline ahead of it would break that ordering. The remedy is per-socket suppression rather than reordering. The socket is marked pending before that task starts; `client_allowed`, the predicate the fan-out already consults per socket, refuses `member_projection` to a marked socket and records the slug; once the baseline is sent the mark is cleared and each recorded slug's current projection is replayed. The mark is released on the read's failure path too, because a socket left marked would be suppressed for the rest of its life. The replay goes through the service's `redacted_snapshot`, so it runs the same network-boundary redaction as the broadcast instead of becoming a second egress path, and whole-value frames plus higher-seq-wins make replaying a value newer than the suppressed one harmless.

**A projection frame whose redaction fails is DROPPED, never published raw.** The
redaction on the WebSocket egress exists because a folded view carries operator free
text -- an activity record's `project` can embed a credential or a presigned URL.
Falling back to the unredacted value would publish exactly what the redaction was
added to withhold, and would do it on the one input redaction could not handle, so
the failure mode would leak more reliably than the success path protects. A dropped
frame costs one projection update that the next change to that projection re-sends.

## 7. Client

`website/src/state/memberProjectionStore.ts` holds `Map<slug, Map<key, {value, seq}>>` under those two rules; `seed()` applies an ATTRIBUTABLE baseline through the same higher-seq-wins path and never truncates, so a live frame that raced ahead of the baseline keeps winning. A member with NO log yet is one of those attributable baselines: it answers `asOfSeq` 0, the log's own empty position (`last_seq` answers 0 for an empty log and a recorded event starts at 1), so the row clears cleanly and every real frame outranks it. An UNATTRIBUTABLE one is the exception, and the distinction is the sequence: `asOfSeq < 0` is not a position but the sentinel `api_members` emits when it will not attribute the slug — a shared slug, a header naming another member, or a failed read. Every real row's seq is above it, so comparing them would keep the whole cache, which for a collision is the OTHER member's projection. That block therefore clears the slug unconditionally and marks it refused, which also drops the live frames `apply()` would otherwise take: the roster is the only surface that checks attribution, while the publish and the on-connect replay both read a snapshot straight out of the service. The mark lifts on the next baseline carrying a real sequence. Since every member begins without a log, reporting that state as a refusal would mute every row on a fresh install and drop the first frame written about each member, which is why the two cases are named constants in the handler rather than one repeated literal. The empty baseline is served only for an absence the filesystem CONFIRMS, because `unit_ids` omits a unit whose header it cannot read, parse, or fold back to its own directory, and answers the empty list for a root it refuses — so an absence from that listing is not by itself evidence of absence, and the baseline is the wrong guess: it preserves every cached row above it, which for a log that exists is exactly the stale state the read failed to see. `api_members` therefore checks the unit directory (`crew_log_dir`, which treats an absent root as the ordinary fresh-install case and raises on a linked or off-tree one) and, for a directory the listing did not account for, RE-ASKS the listing before answering. That second question is the one that matters: such a directory is either a log created SINCE the listing was taken -- this member's first event, whose own frame is already travelling to the client -- or a log the store will not prove, and the two need opposite answers. A snapshot cannot separate them, because a damaged header line is skipped on load and the surviving events still fold to a real sequence; only the listing answers whether the store will stand behind the log. One it now proves reads like any other; one it still omits takes the refusal sentinel. `GET /api/members/{slug}/projections` follows the same two steps and answers 500 for the unprovable case rather than an empty block: the whole request is one member, and an empty answer there paints an affirmative "no patrol scheduled" over a state the read could not reach. `useMemberProjection(slug, key)` binds a component through `useSyncExternalStore`; `useMemberRosterViews(slugs)` gives the page one referentially stable map for derived values — the starred count and filter, search and sort — so a pushed frame moves the row, the chip and the filter together.

`MembersPage` overlays projected roster fields on the `GET /api/members` query,
whose 30-second stale floor still provides cold-start and focus refresh. An overlaid
row keeps its object identity while its server row and its pushed `roster` view are
the same objects, and `MemberRow` is memoized, so one member's `roster` frame
re-renders that member's row only. A row also takes its place in the drawn list as a
prop, so a row that moves still renders and its `layout` animation still runs. The open
member's other three views arrive from its own `GET /api/members/{slug}/projections`
read, into the same store, so the drawer's consumers read the store and which request
filled it is not theirs to know. The two reads enter it differently, though, and the
difference is authority: the roster read `seed()`s, which is what lifts an
unattributable mark; the per-member read applies its values key by key through
`apply()`, which respects that mark and never clears it. React Query re-runs a select
over whatever block is cached, so a block held from before a refusal would otherwise
be replayed after it, restoring the pre-failure values and re-admitting live frames
while the query's data stays defined and no error state shows. Contributing through
`apply()` is idempotent under higher-seq-wins, so the replay changes nothing, and
attribution stays the roster's to decide. Recent
activity comes from the pushed projection when present, while the per-member
activity query remains for loading/error state, its `capped` flag, and older-gateway
fallback. The patrol block has two sources with two roles: the live auto-nudge
registry is presence (a loop it holds as active is active), while the `wake`
projection is the durable record, so a stop the registry has forgotten still
renders with its reason. The registry query remains only for detail fields the
projection does not carry (interval, cycle counts, next wake) and no longer polls.

Because `wake` is durable and the registry is only presence, the patrol tile must
not form a verdict before the drawer's own read lands: a verdict formed early reads
`none` — "nothing scheduled" — for a member the log records as stopped, which is the
reading the durable record exists to prevent. The tile therefore waits on that read
having ANSWERED, not on a request being in flight. Those are different tests: a
failed read is also not in flight, and a background revalidation is in flight while a
good answer is already held. A failed first read renders the shared error notice
instead of a verdict.

## 8. Migration

**A folded activity row is MARKED as unverified.** The log is fenced, ordered and
append-only, and a reader is entitled to treat what is in it as having been written
through those guarantees. Legacy rows were not: `activity.jsonl` is agent-writable
and is read during `ensure` until the fenced completion marker exists, so whoever
can write it before that completed fold chooses what the fold imports. Each imported
row therefore carries
`legacy_unverified: true`, which records that its provenance is the file rather than
this log. The rows are not dropped -- they are that member's real history as far as
anything can tell, and discarding them would lose activity the dashboard has always
shown. `_activity_key` strips the marker before hashing, so the marker changes no
row's migration identity: a stored row without it, such as a live `record_activity`
entry, has the same identity as that row with the marker added, so a stored row of
either shape is one match for the same legacy row.

**The legacy file is decoded with replacement, not strictly.** The fold already skips
a line it cannot parse as JSON, but that guard sits on the parse, and a strict decode
raises from the READ instead -- one frame further out, where nothing catches it. One
malformed byte in an agent-writable file would then propagate out of the migration
and make every later activity write fail, losing those records permanently.
Replacement turns the byte into U+FFFD, which makes the line invalid JSON and sends
it down the skip path that already exists.

The first `ensure(slug, name)` for a member with no log creates the header. The
legacy fold then resumes under the member unit's cross-process lease,
in order: the DM binding, the rules text, then every line of `activity.jsonl.1` and
`activity.jsonl`. Each item is deduplicated independently, so a crash can resume
without replaying completed work. One pass that read every legacy source to its end
settles the member for the life of the process and every later `ensure` skips the
fold, the lease included; a pass refused the lease, one that dies part-way, one whose
activity read came back short of the file — an unreachable path, a file over the byte
budget, an `OSError` mid-read — and one whose binding read answered "not bound" while
a binding file is present all record nothing, so a later call folds again. That last
case exists because `read_dm_binding` is total by contract: an unreadable file, a
`slot_key` that is not canonical, and a `member` that slugifies to another slug all come
back as "not bound", exactly as an absent file does. So any of them with the file present
holds that member open until the file is repaired, and that member alone keeps paying the
lease and the legacy reads -- which is what every member pays without the memo.
`read_member_rules` raises on a file it cannot use, so the rules item needs no such check.

The fold carries a second duty, and the memo narrows it deliberately. A binding is written
twice: the trust file first, then a best-effort event emit that never fails a binding the
fence already persisted. A fold on every `ensure` therefore repaired a member whose emit was
lost, seconds later. With one settled pass remembered per process, that repair becomes
restart-scoped: the next process folds again and picks it up. This is the accepted scope for
the memo rather than an oversight. Invalidating the memo for a slug from the emit's own
failure branch is the alternative, and it belongs with the writer that knows the emit
failed -- the handler performing the dual-write -- not with a reader guessing from presence.
Once the activity read completes, the service
durably creates `.legacy-activity-folded` inside the fenced unit directory before
retiring the source files by rename; the binding and rules sources remain because
their own events gate re-import. `api_members` reconciles the folded roster against
the agents config, so a hand edit becomes one `member/config` event with the
fields that differed. That reconcile runs on every read, for every member whose log
exists: `reconcile_member_config` compares the folded roster against the live config
and returns before writing when the two agree, so an unchanged config costs one field
comparison per member and nothing is remembered between requests. A member with no
log has no folded state to be stale, so neither reconcile runs for one, which is what
keeps the roster read free of writes.

That comparison is between two things of different ages, and each side has its own
guard. The config side is older: `api_members` loads it once and reaches the row loop
several reads later, so a save landing in between writes `config.json` AND appends its
own `member/config`, leaving the fold carrying the NEW values while the request still
holds the old ones — and the comparison then reads the save as drift and appends the
pre-save snapshot over it, durably, because the fold is last-wins per field. So the
request loads through `load_config_with_content_stamp`, which returns the config
together with a digest bound INSIDE the load: the cache entry carries the digest of the
bytes it was parsed from, so a hit reports its own provenance and a miss reports what
it just read. A digest read around the load instead is defeated by a replacement
presenting the same stat fingerprint, because the load then answers from cache while
those reads hash the new bytes. `reconcile_member_config` takes the digest as a
REQUIRED argument and refuses unless the live config is still those bytes.

A digest names BYTES, so it is available whenever both files were read whole or were
absent — "neither file exists" is a valid state with a digest of its own, and a document
that read whole but would not parse still has bytes to name. Only a read that never
completed leaves nothing to name, and that load binds no digest.

Currency is therefore not the whole condition. The roster corrects the log FROM the
config, so it reconciles only while that config is both current AND faithful: a file
that would not parse leaves field DEFAULTS standing in for what the operator wrote, and
correcting the log from those defaults would overwrite good values because of a typo —
the same projection regression the currency check exists to prevent. `degraded_sections`
is what reports faithfulness, and the roster folds both conditions into the stamp it
passes, so no row can reach the reconcile without them. The rows still render either
way; only the correcting write is withheld. The log side is younger
but can still move: the correcting append goes through
`append_closer_if_still_applies` with `_config_is_still_at`, so a writer committing
between the comparison and the write keeps its newer word. All of these refusals are
ordinary — the next roster read compares afresh.

The startup sweep reconciles through the same single entry, under the same two
conditions. It cannot meet them from the config object the gateway hands it: that was
loaded when the gateway was constructed, and the sweep runs later as a background task
with the HTTP port already listening, so a dashboard save can have landed in between
and those values are no longer the operator's word. The sweep therefore loads config
itself, in its own worker thread, and passes that load's digest — so a save that landed
while the sweep was queued is what reaches the log, rather than being overwritten by
it. Absent or degraded provenance withholds the member/config write and nothing else:
the closers below are decided from live process state against the log, never from config
content, so they still land. There is deliberately no second, exempt entry point — a
caller that cannot name its bytes must not reconcile, and an exemption reachable by
passing an empty stamp is one a caller reaches by accident.

It reconciles the roster's `last_message` the same way
(`eventlog_hooks.reconcile_member_preview`): the transcript's speech-only read is the
authority, so a fold still quoting a machinery preview written before the preview
became speech-only gets one correcting `member/message` — carrying the empty string
when the member has never spoken, so the stale line does not stand beside an empty
chat — and a second read appends nothing. The correction is written through
`append_closer_if_still_applies` with `_preview_is_still_at`: the roster's
`last_message` and `last_active_ts` must still read as they did when `api_members`
observed them BEFORE its transcript read, re-asked under the per-slug lock against
the newest state the fold has made visible, and the append is then admitted only
while the log's tail is still the seq that fold reached, so a `member/message` the
Bot speaks while the read is in flight refuses the older answer instead of
being overwritten by it (the fold is last-wins by append order, so a stale append
would otherwise regress both fields durably).

That recheck is ordered by the store's own hold, not by the per-slug lock alone.
The per-slug lock orders this process's writers, and for them it settles the
question: a concurrent in-process append queues behind the hold and lands after,
which is the winning order. It says nothing about another process, and the member
log has more than one writer, so an entry committed elsewhere between the fold and
the write lands FIRST and a last-wins projection then reads the closer as the newer
word for a state that had already moved. `CrewLog.append_if` therefore takes
`max_tail_seq` and writes only while the tail read under write ownership is still at
or below it; a decline appends nothing, though a torn trailing record seen by that
tail read is still repaired, which is the store's own debt to the file rather than
part of the append.

What the hold carries is ONE comparison, and deliberately not the decision. The fold
parses the log, and a parse under a cross-process lock is a hold nothing bounds: a
peer append gives up after `APPEND_CONTENTION_SECONDS` and its event is then lost for
good, so the expensive half stays outside -- which is why the store is handed a seq
rather than a callback, since an int cannot parse or write.
`append_closer_if_still_applies` folds and asks the caller's predicate first, then
passes the seq that fold reached. A foreign commit makes the tail exceed it, the
append declines without writing, and the loop folds that entry and asks the predicate
again, up to `_CLOSER_TAIL_ATTEMPTS` times. Losing the tail on every attempt is NOT a
decline: the helper logs at warning and raises `CloserTailContention`, which is a third
outcome distinct from the `None` a live state returns. The two must not be conflated,
because a `None` means the state closed itself and needs nothing further, while an
exhaustion means the closer is still owed and the caller has to come back for it --
which is what the startup sweep's retry pass over the contended members does. Declining
itself is the safe direction, because a closer not written is re-decided by the next
read while one written against a state that moved is permanent, and the warning is what
keeps a floor that never reaches the tail from silently declining every closer for that
member. Seqs only increase, so the comparison cannot be fooled
by a tail that moved and came back.
The correction is also gated on the read being TRUSTWORTHY: `last_speech_info`
returns a fourth value, `exhaustive`, true only when the tail walk reached the
start of the transcript. A patroller that has written more than the widest tail
window of machinery since it last spoke reads as `""` without it, and that `""`
is "spoke further back than the read reaches", not "never spoke" — `api_members`
leaves the row's own `last_message` empty (the client falls back to the folded
quote) and appends nothing, so the quote the transcript still holds is never
erased. The correction is also skipped for a member whose live slot holds rows
the last flush has not persisted (`_slot_has_unflushed_rows`, the same three
gates `_reconcile_slot_window` checks): the live `member/message` fires at
in-memory append time while the transcript copy lands at flush, so in that
window the disk read returns the PREVIOUS speech while the roster already holds
the new one, and a correction would append the older quote on top.
Content is normalised through `_content_text` before `is_speech_row`
judges it, so a legacy structured (list-of-blocks) speech row is quoted, not
mistaken for machinery.

A slug is LOSSY: `slug_for_name` says so in its own docstring, and `Review_Agent`
and `review-agent` both fold to `review-agent`. Colliding names are SUPPORTED, and
attribution survives them because every activity entry stores the exact name. What
cannot be shared is a whole-member PROJECTION: one log folds one member's roster,
activity, wake and driving state, so serving it on a second member's row renders
the first member's work as the second's. The log header carries the name the log
was created for, so the roster read compares it against the row's own name and,
where they differ, logs a warning naming the remedy and serves that row an empty
projection -- visibly blank rather than quietly wrong.

A header whose name IS the slug is exempt from that comparison, because it names
nobody. `ensure` writes the header only while the log is fresh, so a writer with no
name in hand -- the message path passes `None`, and `emit` turns that into `name or
slug` -- would otherwise decide what the log claims for life. On the fresh path
`ensure` resolves that placeholder against the roster and writes the exact name
instead, using it for the migration below too, whose rules and binding reads are
name-scoped. Resolution runs only when the supplied name IS the slug and only when
the log is being created, so a member's config is read once ever rather than on
every message.

The in-memory owner the activity scoping reads is taken from the loaded HEADER on
every `ensure`, not from that call's argument. The header is the authority because
it is written once, so on an existing log the argument is only whatever that writer
happened to hold, and a nameless writer holds the slug. Taking it would set the
owner to the slug and scope the member's own entries -- recorded under their real
name -- out of their own drawer. The read path answers the same way, so the write
and read paths cannot disagree about one slug, and the migration takes the header
name too because its rules and binding reads are scoped by that name.

The log has ONE ordinary writer, the gateway: `select_crew` no longer writes it
from `kirocrew-core`, it posts to the gateway route `POST /api/member-routing/decision`.
The write lease is still taken non-blocking, so a second
writer arriving at the same instant does not serialize behind the per-append lock
-- it is refused and writes nothing. An
append therefore WAITS OUT that refusal, briefly and boundedly, rather than losing
the event. Waiting works because the holder is momentary: the lease is released
within the append that took it, since the reload at the end of that call replaces
the handle the claim was bound to, and a test asserts this process holds no lease
after `ensure`, after two appends or after a read. An append the store REFUSES after
claiming the lease (an entry over the size ceiling, a payload that cannot be
serialized) leaves by the exception with no reload, so it releases the handle's lease
itself before re-raising; a test asserts no lease is held after either refusal. An
append whose write fails (`IndeterminateAppend`, an `OSError`) releases it the same
way. The file may then hold bytes no entry claims, and that is safe to hand on: every
append scans the tail under the log's lock and truncates a torn one, and this
process's own retry first undoes its leftover bytes. Retrying is safe because the
store refuses before it writes, so no attempt can double-write, and exhausting the
budget re-raises so the callers' reporting still runs.

**The legacy activity file is folded in ONCE and then retired.** The fold dedupes by
counting matching rows, which cannot tell a row it has not reached from a row written
after it finished -- so counting alone would leave that agent-writable file a way to
enter the fenced ledger as trusted activity indefinitely. Completion is recorded by
the fenced `.legacy-activity-folded` sidecar, written and directory-synced only after
all rows are appended and before the live names are freed. The sources are then
renamed to `activity.jsonl.migrated[.1]` as hygiene. A crash before the marker leaves
the fold resumable; a crash after it cannot reopen the legacy name as a trusted input.
The read itself is streamed under a byte budget because it runs from `ensure`.

**This log has no rotation and accumulates over a member's lifetime.** Rotation
renames a file out from under its readers and drops its oldest rows, which a reader
folding by sequence cannot survive: the projection would silently lose rows it had
already folded. So the bounds here are per append and per value, and the growth bound
over a lifetime is the member's own activity rate. Stated rather than implied, because
the file-backed writer this replaced did rotate, and a reader who remembers that would
otherwise assume it still does. `MemberLog` nevertheless retains only the newest
`MAX_RETAINED_EVENTS` (5,000) envelopes in memory. `history()` pages older rows from
the crew-log store and projection priming streams the full history, so the memory
bound does not silently shorten either read.

**What that costs, measured.** The bounds above are per append and per value, so they
say nothing about the cost of reading a log that has grown, and it is the read that
grows. A changed file is reloaded WHOLE, and that reload is a parse of every event.
Measured on `MemberLog` against a real log, median of fifty appends that each
reloaded:

| events in the log | one append with a reload | of which the parse |
|---|---|---|
| 0 | 3.0 ms | -- |
| 1,000 | 9.1 ms | |
| 2,000 | 15.1 ms | |
| 4,000 | 27.5 ms | |
| 8,000 | 52.0 ms | 50.1 ms |

So a reload is linear in the file and the parse is essentially all of it. For scale, a
patrol waking every thirty minutes writes about 17,500 events a year.

**With the runtime fabric on, the activity dedupe reads an index, not the whole log** (off, it scans the whole log as before the fabric, and `eventlog/activity_index.py` is not imported). `members.record_activity(dedupe_session=True)` asks whether a member's log already holds an `activity/record` entry whose `session` and `member` both match. A scan of the whole log for every new session would make the Nth session of a member read N entries under the member's slug lock. `MemberEventLogService.session_recorded` answers from a per-slug `ActivityIndex` (`eventlog/activity_index.py`): the `(session, member)` pair of every participation entry (a `decided_in` routing entry has no `session` and is never in it) up to a sequence number. The index is built on the first such call for the slug, from the same read the scan made, and is then brought up to date from the events the `MemberLog` holds past that number, so after the first call the lock is held for the entries appended since the last one. It is filled from the log only, never from a caller, so an append that was refused or raised adds nothing. Entries it did not see written reach it through the log: the legacy fold appends through the log, and another process's or another service instance's appends arrive when `refresh_if_changed` reloads the file. A reload advances `MemberLog.load_generation`, and the index is then rebuilt from the whole log. Every entry's `data` is an object: the store skips a line whose `data` is not one on read and refuses it on write. Over `MAX_RETAINED_EVENTS` (5000) entries, a same-tick in-place rewrite of an old entry, which a whole-log scan read from the file would see, is not seen; the log is append-only, so nothing rewrites it in normal operation. Measured on the dev machine: one call at 20,000 entries 165 ms before and 5 ms after; 26 new sessions at once, slowest call 5.05 s before and 0.15 s after.

An append therefore reloads only when it has to. `MemberLog.append` adds the event it
wrote to the events it holds (`_adopt_own_append`) when the file proves it is those
events followed by that one event, on four facts read from the file itself:

- the stat sampled just before the write equals the stamp the events were loaded at
  (size, modification time, change time, inode);
- the newest record on disk is the event;
- that record begins at the byte where the loaded file ended;
- the record before it is the newest event held.

`CrewLog.tail_records` answers the last three from one bounded read of the file's end,
under the append lock. The new stamp is sampled before that read, so a record that
lands after it leaves the file unequal to the stamp and the next read reloads. Any
other case reloads the whole log: another process wrote ahead of the append, the file
was rewritten or swapped, or the tail is not settled. The proof does not use the
unit's cut counter, because a member log has no counter file. The fold that follows an
append reads its gap from the events held (`MemberLog.iter_held_events_after`), and
streams from the store only when the floor is below the retained window.

Measured through `MemberEventLogService` (the append and its fold) on copies of real
member logs, median of thirty appends, six rounds:

| events in the log | one append, reloading every time | one append, adopted |
|---|---|---|
| 37 | 8.4 ms | 5.9 ms |
| 140 | 9.3 ms | 6.2 ms |
| 1,058 | 25.5 ms | 5.8 ms |
| 3,323 | 64.0 ms | 6.8 ms |
| 7,682 | 135.5 ms | 5.7 ms |
| 19,930 | 334.7 ms | 6.2 ms |

What still parses the whole log: the first load of a member in a process, a reload
after the file changed under the instance, and the first fold of a member after boot.
A closer (`append_if`) takes the same proof as `append`, and the gap fold before any
write reads the events the instance holds, since every caller has just loaded,
refreshed or appended. Not seen by the proof, or by a
read: an older record rewritten in place to the same length within the clock tick of
the load stamp. On Windows the stat's change time is the file's creation time, so a
same-length rewrite whose modification time is put back is not seen there either.

The migration is resumable, per item. `ensure` returning early on `log.exists()`
meant a process that died between `create` and the end of the migration left that
member's bindings, rules and activity unmigrated on every later call, because
nothing deletes the legacy files and so their presence cannot say whether the pass
ran. It runs from every `ensure` until one pass completes, and each of the three
items is skipped once the log carries that item's event -- so whatever a dead run got
through stays done and the rest is picked up next time. A completed pass is
remembered per PROCESS, which takes the lease acquire and the legacy path reads off
every later call for that member; the fold itself answers whether it read every
source to the end, because a short read RETURNS rather than raises, so a pass that
saw less than the file holds is not recorded and a later call re-reads it. The
retirement answers too: the memo waits until the fenced marker is durably recorded,
so a failed marker sync leaves the member unsettled and a later `ensure` in the same
process retries it rather than suppressing the retry for the life of the process. An
entry a failed sync leaves behind is KEPT. A member already retired reads as a
complete fold with no rows, so a later process retires it again and meets the marker
an earlier one recorded; removing that entry on a sync failure would free the live
legacy name with nothing recorded against it, which is the forgery the marker closes.
A rename that fails after the marker is recorded still settles the member, because
the marker alone closes that path and the rows were appended before it ran. The memo
is not a file, so a run that dies mid-fold leaves the next process to fold again.
A completion-marker EVENT is deliberately not used:
it would sit in every member's sequence forever. The fenced sidecar file records only
the activity fold's one-time completion without shifting later event numbers.

**Only a regular file is read at the legacy path.** That path is agent-writable --
which is the whole reason the completion marker lives in the fenced log root -- so
the party the marker defends against also chooses what KIND of thing sits there. A
plain `open` trusts that choice: a FIFO blocks until a writer appears, and no writer
ever has to. The read runs inside `ensure` under the per-slug lock its caller holds,
and the hang happens BEFORE the marker can be written, so the FIFO
survives a restart and the marker never lands. The service therefore calls
`platform_compat.open_file_no_reparse(..., nonblocking=True)`: POSIX adds
`O_NONBLOCK` and `O_NOFOLLOW`, while Windows opens the reparse point itself with
`FILE_FLAG_OPEN_REPARSE_POINT`. An `fstat` then rejects anything that is not a
regular file. A non-regular entry contributes no rows; a genuine I/O failure keeps
the migration incomplete so a later `ensure` retries instead of retiring unread data.
