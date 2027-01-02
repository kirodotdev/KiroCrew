# Crew log Core

Owners: `kiro_crew.crew_log` (`schema.py`, `store.py` with its owners `store_paths.py`, `store_segment_reads.py`, `store_cuts.py`, `store_segment_writes.py`, `store_tail_repair.py`, `store_results.py`, `store_units.py`, `store_removal.py`, `store_retention.py` and `store_handle.py`, `retention_joins.py`, `errors.py`, `lease.py`, `entry_types.py` with the field leaf `entry_types_fields.py` and the family owners `entry_types_lifecycle.py`, `entry_types_exchange.py`, `entry_types_delegated.py`, `entry_types_ledgers.py`, `entry_types_surfaces.py`)

## 1. Purpose

`kiro_crew.crew_log` gives a crew, a session, or a member one durable, ordered, citable record of what happened. It is the storage layer: it defines a file format, enforces who may write what into it, and reads it back. The storage layer itself carries no routes, no MCP tools, no dashboard surface and no migration; the read routes live in `dashboard/handlers/crew_log.py` and the agent-facing reads in the `kirocrew-crew-log` MCP server (`mcp_crew_log.py`).

The problem it answers is that long-horizon work keeps its state in a context window, which harness-owned compaction summarizes lossily. Transcripts are not a substitute: rotation, compaction and consolidation rewrite the whole file, the grain is a message rather than an operation, and no field defines an order a consumer can fold on. An append-only file with a writer-assigned sequence inverts that -- the record is the authority, the context is a cache -- and lets one unit cite a segment of another's history instead of copying it.

## 2. One stream, not two

There is one structured record of what happened, and it is this one. There is no parallel global lifecycle stream (a day-sharded `events/` tree joined by a correlation `key`): each of its kinds would name a fact this format already owns as a `type`. Two vocabularies for one fact is a choice every future emitter would have had to make, and the answer would have been "this one" every time.

`seq`, `thread` (a grouping key naming an earlier seq in the SAME file) and `ref` (a pointer into another file) are why. All three are defined relative to a single unit's crew log, so the scope question a global stream cannot answer for itself -- per writer? per key? global? -- is answered by the file. A day-sharded, multi-domain shard would need either a per-key sequencer inside a shared file or a `seq` whose meaning varies by kind.

A fact with no unit to belong to still has a home: a script cron, or gateway lifecycle, gets a `gateway`-kind crew log when something needs to record one. That kind does not exist yet, and adding it is a change to `KINDS` and `TYPE_OWNERSHIP` rather than to the wire format.

## 3. Storage and identity

```
<data home>/crew-log/crews/<store name>/log.jsonl
<data home>/crew-log/sessions/<store name>/log.jsonl
<data home>/crew-log/members/<store name>/log.jsonl
.lock                                                # sibling, per crew log
.lease                                               # sibling, per crew log
```

`<store name>` is `session_ledger._store_name()` -- a readable fold plus a digest of the exact id -- and the raw id lives in the header. The id is deliberately not the directory name: a channel session key legitimately carries a colon (`slack:1712793600.123`), which POSIX accepts and Windows refuses, so the raw id as a filename turns a sanctioned id into an `OSError` on a supported platform. Identity is the digest, so `Foo` and `foo` get distinct directories on a case-insensitive filesystem. `store.crew_log_dir()` refuses a separator or NUL in the raw id and requires the resolved path to stay below the root, so a folded name cannot traverse. `CrewLog.open()` proves it reached the right unit by checking the id the header stores.

Every segment repeats that header. Before `CrewLog._iter_segments()` yields any entry from a segment, it requires the header's unit id, kind and schema version to match the opened crew log, and requires the filename's first sequence to match the physical first entry when that record is readable. A provenance failure refuses the segment and names it; an unreadable record retains the per-record skip behavior.

Every kind lives under ONE `crew-log` leaf, and that leaf is what carries the protection. It is an entry in `security.paths._CREW_SECRET_LEAVES`, so the agent's own file tools are refused, and an entry in `sandbox._CREW_HIDDEN_LEAVES`, so the OS hides it from every sandboxed spawn. Both are needed and neither substitutes for the other: the write-side rules below bind only callers who go through the library, the file-tool floor answers only the agent's tools, and a spawned subprocess that calls `open()` is answered by neither. Without all three an agent could forge an entry attributed to `src:"gateway"` or rewrite the history a conductor is designed to trust.

Session crew logs do **not** live under the flat `sessions/<key>.jsonl` transcript root, which they could otherwise share without shadowing. That root carries neither fence -- it is not in `_CREW_HIDDEN_LEAVES` (the `sessions` deny that exists is the private-member view's, which covers one narrow population) -- so a session's log there was write-protected by the tool gate alone. Naming the shared root instead of one leaf per kind also means a third unit kind inherits both fences rather than needing a reviewer to notice it was left out.

The `crew-log` root is established EAGERLY, and that is what makes the mask non-vacuous. Both fences are stated per PATH, and the Linux bind-mask loop skips a leaf that does not exist -- so a root created lazily on the first write is unmasked in every sandbox spawned before it, one of which can then create the directory itself and fill it with entries a reader would take as the gateway's. Two mechanisms close that: `ensure_data_home()` creates it `0700` at startup, and `chmod`s it too, since `mkdir`'s mode is umask-masked on creation and a no-op on a directory that already exists; and `sandbox._CREW_PRECREATE_HIDDEN_DIR_LEAVES` materialises it empty before every namespace spawn so the bind always has a name to cover. macOS needs neither: a Seatbelt deny is a path rule that holds for a name that does not exist yet.

### 3a. Where the store's code lives

`crew_log/store.py` is the module every caller imports, and every name it bound before its owners moved out is still reached there. It is a mirror facade (`kiro_crew._facade_mirror`): it binds each name an owner defines, so its namespace holds the definitions the unsplit module held, and it serves the names the owners import from the owner holding them. A patch through the facade reaches every owner holding the name, so the moved code reads its names as plain module globals. Owners never import the facade, each imports only the owners listed before it below, and new work goes to the owner of its responsibility rather than back into the facade. The store logs under the facade's name, `kiro_crew.crew_log.store`, whichever owner writes the record. `_slot_index` is the one owner name the facade serves instead of binding: `session_units_by_slot` rebinds it, so it lives in `crew_log/store_units.py` alone, where a copy on the facade would go stale.

| Owner | Holds |
|---|---|
| `crew_log/store_paths.py` | the data-home root of each kind and its checked form, a unit's directory and file, segment naming and ordering (`segment_paths`, `oldest_segment`, `newest_segment`), the lock beside the log, the data home, the kind root's check and each unit directory's check resolved once per pass (`resolved_home_for_pass`, over `kiro_crew.resolved_pass`; with the runtime fabric on, a kind root is settled by two `lstat`s, because every folder above `crew-log` belongs to the data home itself: when neither `crew-log` nor the kind's folder is a link, the root lies in the data home, and a link, an absent root and Windows take the full check; a unit's directory is checked through the work ledger's memo, "A settled folder is not resolved again" in [session-work-ledger](session-work-ledger.md)), `_mkdir_private`, `now_ms`, and the store's one logger with `log_exception_text` |
| `crew_log/store_segment_reads.py` | reading one segment: the bounded tail window (`_scan_tail`, `_TAIL_WINDOW`), entry iteration, the digest of the records a walk framed that the savepoint write re-checks (`ConsumedSpan`), the header line, `read_head`, and `_anchor_exists`. With the runtime fabric on, a look at a segment's first lines reads the file in blocks of 4 KiB instead of the framer's mebibyte (`crew_log/segment_head_fabric.py`): a header and most first entries are in the first block, a longer line takes the blocks it needs, and the framing and the size cap are the framer's own |
| `crew_log/store_cuts.py` | the `.cuts` seqlock (`read_cuts`, `_open_cut`, `_close_cut`) and its durable writes |
| `crew_log/store_segment_writes.py` | one durable append (`_append_line`, `_append_lines`), its rollback, and the one allowed truncation (`_truncate`) |
| `crew_log/store_tail_repair.py` | the closers `open(repair=True)` appends to an interrupted tail (`_close_interrupted_tail`, `_open_tail`, `_closer_entries`) and the orphan chunk group it drops |
| `crew_log/store_results.py` | what a read returns: `Page`, `Resolution` and its `STATUS_*` outcomes, `ReadCursor`, `ResumePoint`, and the page limits |
| `crew_log/store_units.py` | proving a unit's header, the unit listings (`unit_ids`, `unit_dirs`, `unit_dir_for`), the header reads, and the slot index (`session_units_by_slot`, `session_units_for_slot`) |
| `crew_log/slot_index_file.py` | runtime fabric only (called from `crew_log/fabric_store_units.py`, the shared listing a slot-map miss takes with the fabric on; off, a miss lists the root under `_SLOT_INDEX_BUILD`, one caller at a time, and no file is read or written): the slot index's proved header rows kept across restarts, in `.<kind>.slot-index.json` beside the unit root inside the fenced crew-log tree: a new process reads it once and proves only units new since, because the first scan of a 20,000-session home read every header on a pool thread and stalled the event loop 8.1 s; one JSON value a line, and the proved rows it lacks are appended once they are `WRITE_AFTER_READS` (256), counted across scans so units added one at a time are kept too (a failed write is tried again at the next scan), and the whole file is written only when there is none to append to or it holds as many rows of units that are gone; a scan that only gained units reads their headers and looks up the rows of the slots they joined, so one more unit costs the same however many the root holds; a torn line costs its own unit a header read, each row checked to fold back to its own name, ignored for another root |
| `crew_log/store_removal.py` | `remove_unit` and its `REMOVE_*` outcomes, trash holds, and staging a unit out of and back into the live tree |
| `crew_log/store_retention.py` | `sweep_expired` and `closed_for_good`; the whole-log first-match scan `first_entry_of_types`, `uncarried_entry_types` and `holds_uncarried_entry`, the sweep guard's keep of a unit holding an entry no carry holds or a session-tree or creation record; and the session tree's reads of a unit's log: `read_last_tree_edge` (the tail window the sweep reads), `find_last_tree_edge` (every segment) and `find_spawned_entries` (the whole log) |
| `crew_log/store_handle.py` | `CrewLog`, the handle on one unit's log |

`crew_log/retention_joins.py` is not an owner of the facade: `sweep_expired` imports it on its first
`superseded` candidate, and it reads the store through the facade. It holds `LedgerJoins`, the
sweep's check for a `superseded` unit another slot's work ledger read still folds ("Retention:
whole units", "A joined spelling with carries of its own").

`test/test_store_crew_log_facade.py` pins the owner set and its layer order, the names the facade binds and serves, the patch reach of every name the test trees patch through the facade, and the names served from outside the family.

## 4. Envelope

Line 1 is the header; every later line is an entry. This section is the part that is the same for all three kinds -- the fields, the bounds, and what `ref` and `thread` mean. What belongs to one kind alone is in 4a through 4c.

```json
{"type":"crew","version":1,"id":"qa","createdAt":1789000000000}
{"type":"crew/report","seq":388,"time":1789000000000,"src":"crew:qa","thread":120,
 "ref":{"unit":"session","id":"s-7f3a","from":40,"to":96},"data":{"item":"pr-4127","status":"done"}}
```

| Field | Meaning |
|---|---|
| `type` | `domain/action`, or the one guest form `app:<name>/<action>`. Each name is anchored at `\Z`, so a name carrying a trailing newline is `bad_type` rather than an accepted plain name. A type carries the FACT; who wrote it is `src`. |
| `seq` | Contiguous from 1 after the header. Writer-assigned. |
| `time` | Epoch milliseconds. Writer-assigned. |
| `src` | The emitter. Which names a kind accepts is per kind: 4a through 4c. A guest's name is anchored at `\Z` too, so `crew:qa\n` is `bad_src`. |
| `thread` | Optional. The seq of an earlier entry in this same file -- a grouping key, like a chat thread id. |
| `ref` | Optional. `{unit, id, from, to?}`, a pointer to a segment of another (or the same) crew log. `to` absent means one line. |
| `ignorable` | Optional, `true` only. The writer's promise that a reader which does not know this `type` may skip the line. Absent on every entry that does not set it. |
| `data` | A JSON object. |

A serialized entry is capped at `MAX_ENTRY_BYTES` (64 KiB) and a `ref` at `MAX_REF_SPAN` (500) lines. Both refuse rather than truncate; section 6 states why.

`thread` and `ref` answer different questions and the difference is the file boundary. `thread` groups entries INSIDE one crew log, so it is an int -- a seq this same writer assigned, which is why the anchor can be proved to exist before the append lands. `ref` points ACROSS files, so it must name a unit as well as a seq range, and it is resolved at read time with four outcomes rather than dereferenced at write time: the cited file can be pruned or damaged between the citation and the read, and the citing entry is not rewritten when it is.

`ref` is deliberately kind-independent: it is the envelope's, so a crew's log may cite a session's segment and a session's log may cite a crew's. Section 4b names the one bridge a writer takes today.

Two overlaps between the crew and session kinds are intentional and are not collisions. The `message` domain exists in both with different `data` -- a crew forwards messages, a session records its own bodies -- because ownership answers "does this kind have such events", and both do. And `ref` crossing kinds is the mechanism the records are joined by, rather than one kind copying another's bytes.

### 4a. The session's log

One session's own history: the ACP turn lifecycle, what was put in front of the model, what the model did, and durable work-state updates.

`src` is `gateway` or `acp`, or an `app:<name>` guest confined to its own `app:<name>/` type namespace, and nothing else. The first two are the writers a session's own entries come from -- the gateway around each turn, the ACP runtime for the measured path -- and a list wider than that is an authorization hole rather than a convenience, because `src` is what a reader attributes an entry to. A `patrol` or a guest crew has nothing to say inside one session's turn history. The app guest writes only through the chat-slot crew-log seam (`apps/chat_slot_crew_log.py`, [app-kit-platform](app-kit-platform.md) §41 "Crew log"), which appends only into the session of a live chat slot the app owns that runs on its own session, always `ignorable`; this layer cannot see slot ownership, so that check is the seam's, and the namespace rule here holds the entry to the app's own types whoever calls. The session folds know every guest type (`KNOWN_TYPES`, [crew-log-projection](crew-log-projection.md) §2), so such an entry is passed by rather than skipped into a seq gap. Adding a name is ADDITIVE: no reader validates `src`, so the list names the emitters that exist. `session:<id>` is spelled by no kind, because no emitter writes it.

`thread` stays unset. A session entry's grouping key is its turn, which it carries in `data.turn` (and `data.step` where a step exists) and which is known at emit time, so threading would be a second spelling of a fact the entry already states.

Section 5 lists the session types, their `data` and whether an emitter writes them today; the per-type reference is [session-types.md](../../reference/crew-log/session-types.md).

A session header carries `owner`, `agent`, and the optional `task`, `pack`, `slot`, `thread` (`{crew, seq}`), `cwd` and `remote` -- the facts fixed for the session's whole life, which a reader needs before reading any entry. `owner` never changes. Among them, `thread {crew, seq}` is where a session's place in a crew's work lives: it points back at the crew entry that caused the session to exist, on line 1 rather than in an entry, because it is settled before the first turn.

### 4b. The crew's log

A crew's activity record: its members, its work items, the messages it forwarded, and the sentences a conductor reads. A crew entry is often a sentence plus a `ref` -- "I opened PR-4127" and where to read the work.

A crew header carries the unit's id and its creation time and nothing else. A crew's display name and template belong to the members store, which owns them and can change them; an append-only line cannot, so duplicating them here would make this file the system of record for values it has no way to update, and the first rename would leave a permanent lie on line 1.

`src` is `gateway`, `dashboard`, `patrol`, or one of the two guest forms `crew:<name>` and `app:<name>`. A guest is an emitter that names an INSTANCE rather than a subsystem, and a crew's log is the one kind that accepts one, because it is the record several units contribute to: a child crew reports into its parent's crew log, a conductor signs its own dispatches, and an app records a fact no built-in domain covers. Section 6 states what each guest may write.

The families, from the RFC:

| family | types | pointer |
|---|---|---|
| shipped | `member/*`, `activity/record`, `slot/*`, `patrol/*` | `slot/*` -> the session |
| messages | `message/received`, `message/sent` | redacted body in the crew log |
| tree | `crew/child-attached`, `crew/parent-attached`, `*-detached` | -- |
| dispatch | `crew/dispatch`, `crew/report` | report -> the child's segment |
| topics | `crew/topic-*`, `crew/forwarded`, `crew/run-state` | topic -> its work session |
| items | `item/phase {from,to,reason}`, `item/next`, `item/probe`, `item/verdict`, `crew/round-*` | probe, verdict -> evidence |
| knowledge | `crew/finding`, `crew/summary`, `crew/note-*`, `crew/link` | the segment covered |
| memory | `memory/bound\|copied\|forgotten\|restored` | -- |

Two of these families carry a contract with REQUIRED fields. **Required here is a contract on the writer, and what enforces it is a declaration rather than a branch:** a per-type `data` requirement belongs to the type registry, next to that type's own `data` shape, not to `check_ownership`, which answers who may write a type rather than what the type must contain. `kiro_crew.crew_log.entry_types` declares both kinds: `SESSION_ENTRY_TYPES` for the session families and `CREW_ENTRY_TYPES` for these two contracts, keyed into `ENTRY_TYPES` by kind, so `validate_data` answers for the unit the entry is being written into and a crew's `data` is checked on the same append path a session's is. What the registry cannot state stays a writer's obligation: a CONDITIONAL requirement has no spelling in a declaration, so `target`'s exclusive `slot`-or-`name` pairing and `crew/report`'s required `ref` are enforced where the entry is built, and a field one legitimate form omits is declared optional rather than refusing a valid entry.

**`crew/dispatch`** -- a parent asking for an item to be worked.

```json
{"type":"crew/dispatch","seq":120,"time":1789000000000,"src":"crew:conductor",
 "data":{"item":"pr-4127","target":{"kind":"session","slot":"dashboard:3"},"brief":"drive it green"}}
```

| Field | Required | Meaning |
|---|---|---|
| `data.item` | yes | The item this dispatch is about. |
| `data.target` | yes | `{kind: "session", slot}` or `{kind: "crew", name}`. |
| `data.brief` | no | What the target is being asked to do. |

`target` is required because a dispatch with no target names nobody. It is not a hint a reader can fill in later: the `board` projection folds dispatches into who owes what, so an entry naming no one is a row the fold cannot place, in a file nothing rewrites.

**`crew/report`** -- the answer to a dispatch.

```json
{"type":"crew/report","seq":388,"time":1789000000000,"src":"gateway","thread":120,
 "ref":{"unit":"session","id":"s-7f3a","from":40,"to":96},
 "data":{"item":"pr-4127","status":"done","credits":0.21,"summary":"merged"}}
```

| Field | Required | Meaning |
|---|---|---|
| `data.item` | yes | The item being reported on. |
| `data.status` | yes | One of `done`, `blocked`, `failed`, `progress`, `question`, `reply`. The last two are the work board's, and the enum is derived from that writer's own tuple so a status it gains cannot become a refused entry; [crew-types.md](../../reference/crew-log/crew-types.md#crewreport) states why `question` is not folded into `blocked`. |
| `data.credits` | no | Credits the child spent. Absent is not zero. |
| `data.summary` | no | One sentence. |
| `ref` | yes | A segment of the child's crew log: the evidence. |
| `thread` | when the anchor resolves | The dispatch's `seq`. |

`ref` is required for the same reason `target` is. A report is a CLAIM about work that happened somewhere else, and `board` and `budget` fold status and credits straight off it without opening the child's crew log; the `ref` is what makes that fold checkable rather than trusted. A report with no `ref` is an unfalsifiable claim, permanently, since nothing later can attach the evidence to a line that is already written.

`thread` is the dispatch's `seq` when the report answers one, which is what makes a dispatch and its replies one conversation inside the parent's file. A report volunteered with no dispatch behind it carries no `thread`.

Those two are different facts wearing one shape, and the writer resolves the anchor rather than being told which case it is. A report whose anchor does not resolve is written **unthreaded**, not dropped. The reason is that the dispatch append is best effort, so the anchor can be missing two ways that are not equally recoverable: a transient read failure leaves the dispatch on disk and the item's next report threads normally, while a dispatch whose own append failed leaves no dispatch entry at all -- and refusing the reply then refuses every later report for that item too, so the log reads for good as though the item was never dispatched. An absent history is the worse record: it is unbounded in time and invisible, while an unthreaded report states that the work happened and is only missing its link.

That choice has a real cost and this is where it is written down: an unthreaded report is indistinguishable from a volunteered one, so the ambiguity is one field rather than one item's whole history. The writer logs a warning when it happens, which is what lets a reader tell the two apart.

The refusal that remains is the evidence one: a report with no citable unit is not written at all, because a claim nothing can check is not a record.

Both of these are one type each, not one per writer. The writer signs a report `gateway` and the reporting session is the unit its `ref` cites, so two children reporting on one item write the same `type` into one file and are told apart by that citation.

`ref` on a report is **the one cross-kind bridge a writer takes**: from a crew's log into a session's segment, one level down, in the direction a conductor reads. The pair is symmetric with `subagent/spawned` (section 5): the child's header `thread` points up at the entry that caused it, and that entry's `ref` points down into the child's record.

### 4c. The member's log

A member log is the third crew-log kind. Its header carries the member slug and an
optional display name; `src` is `gateway`, `dashboard`, `patrol`, or an
`app:<name>` guest confined to its own type namespace. The event vocabulary,
writers, projections, migration, and transport are owned by
[member-event-log.md](member-event-log.md); this core owns only the shared
envelope, storage, lease, and damage rules it uses.

## 5. The session-log format and its compatibility rule

`KIROCREW_CREW_LOG` defaults on, so a stock install writes session-kind units and a later
build may read files an earlier one wrote. The shapes below change under one rule. A type
gains fields additively, and a reader ignores a key it does not know. A new type that an
older reader may safely skip is written `ignorable` (see "An unknown type is the reader's
rule" below). Any other change to an existing type's shape carries a migration and spends
`version`, the header's escape hatch.

Every type is `domain/<past participle>`, a fact that happened. Every turn-scoped entry carries
`data.turn`, and `data.step` where a step exists. `thread` stays unset on session entries.

The **Emitter** column says what exists in this commit. `yes` means the gateway writes it today;
`—` means the type is owned, writable and specified, and nothing writes it yet. A type with no
emitter is kept only where the site that will write it is identified; the types with no honest
source were removed (see the emitter spec's "Removed types").

**Where a type is declared.** `crew_log/entry_types.py` is the registry callers import:
it composes `SESSION_ENTRY_TYPES` from one owner per group of type prefixes, in the order
below, and keeps the crew kind's `_CREW_TYPES`, `ENTRY_TYPES`, `declaration_for`,
`validate_data` and `render_markdown`. `Field`, `EntryType` and the JSON field types live in
`crew_log/entry_types_fields.py`, the one module every owner imports; an owner never imports
the registry, and the registry re-exports every public name an owner defines other
than its `TYPES`.

| Owner | Prefixes |
|---|---|
| `crew_log/entry_types_lifecycle.py` | `session/`, `turn/`, `write/` |
| `crew_log/entry_types_exchange.py` | `message/`, `request/`, `context/`, `step/`, `tool/`, `approval/`, `model/`, `compaction/`, `plan/` |
| `crew_log/entry_types_delegated.py` | `subagent/`, `background/` |
| `crew_log/entry_types_ledgers.py` | `ledger/`, `object/`, `work/` |
| `crew_log/entry_types_surfaces.py` | `panel/`, `dashboard/`, `card/`, `guide/` |

A new session type is declared in the owner of its prefix; a new prefix goes to the owner
whose docstring describes it, or to a new owner listed in `_SESSION_OWNERS` at the position
its types render.

### Session, turn
| Type | `data` | Emitter |
|---|---|---|
| `session/opened` | header echo + `resumed`; `model_requested` when a tier resolved one; `session_key`, the key the session's turns run under, when the opener states it; `previous {sid}` on a crew log created while its slot already had one; `parent {slot, sid?}` on a session another session made through `session_create`; `class {memory, app?, channel?, workspace?}` | yes |
| `session/closed` | `{reason, successor?, by?}` — `by: self` only on a `removed` close the session made of its own tab | yes |
| `session/adopted` | `{parent, previous_parent?}` — the session was adopted under a new parent, replacing the `session/opened` parent edge | yes |
| `session/released` | `{previous_parent?}` — the session was released from its parent, retracting the edge | yes |
| `session/class` | `{memory, app?, channel?, workspace?}` — the session's class changed after its log was opened; written only when it differs from the last one recorded | yes |
| `session/unrestored` | `{listed, restored, kept}` — the session's tab was listed as open at startup and did not come back | yes |
| `session/spawned` | `{child {slot}, withdrawn?}` — written on the CREATOR's log by `session_create` or `session_fork` BEFORE the child's birth record, so no transcript names a creator the tree cannot confirm and the edge is durable before the child's first turn opens its own log; with the runtime fabric on, a create or fork that fails after that writes a second one with `withdrawn: true` | yes |
| `turn/started` | `{turn, actor, depth, message_seq?, attempt?}` | yes |
| `turn/refused` | `{turn, actor, reason, depth}` | yes |
| `turn/completed` | `{turn, depth, stop_reason, duration_ms, credits, model, provider, tokens{input,output,cache_read,cache_write}, context?{used, window}}`; `error?` and no `credits`/`tokens` on a turn that ended without its terminal event | yes |
| `write/dropped` | `{dropped_count, dropped_bytes}` — one durable account of writer losses before later entries resume | yes |

`write/dropped` records a hole without creating one in `seq`: the run remains contiguous across the
loss because no line was appended for a rejected or exhausted job. The marker is the evidence that
facts are missing. The next drain for that session puts it ahead of every ordinary entry; more loss
before it lands is merged into the same marker, and a marker that is itself dropped carries its
counts into the next one. It carries no reason code: every loss marks, and the one site that knows a
cause cannot separate them — the writer's refusal check collapses a malformed entry and an entry refused because
another process owns the log into a single boolean. What a reader can act on is that facts are
missing and how many.

**Turn identity under regenerate and rewind.** A turn is identified by `data.turn`, the message
boundary at its start, which is stable and needs nothing looked up -- but a regenerate or a rewind
runs a turn at an ordinal the log has already used. `attempt` is the discriminator: an int
defaulting to 1, incremented per rerun of the same ordinal, and omitted from the entry at 1 because
that is every turn that was never rerun. Without it two starts at one ordinal are
indistinguishable, and a fold cannot tell a deliberate rerun from a duplicate write -- which want
opposite handling. The pair `(turn, attempt)` is therefore the identity a fold groups on, and
`(turn, attempt, step)` locates a single model call.

### Message, request, step

| Type | `data` | Emitter |
|---|---|---|
| `message/received` | `{turn, role, source, text?, attachments?:[ref], attachments_omitted?, chunks?:[seq], chars?}` | yes |
| `message/sent` | `{turn, step?, text?, interrupted?, chunks?:[seq], chars?}` — usage rides on `turn/completed` | yes |
| `message/chunk` | `{turn, step?, delta}` — an oversize body's slice | overflow only |
| `message/queued` | `{source, bytes, queued_seq}` — arrived while a turn ran | yes |
| `request/configured` | `{turn, model, provider, context_window, system?, system_bytes?}` — written on change only | yes |
| `context/composed` | `{turn, step?, sources:[{kind, chars, tokens}], chars, tokens, tokens_estimated, phase?, omitted?}` — `phase` is `session_start` or `per_turn` | yes |
| `context/measured` | `{turn, turn_id?, breakdown?: {schema, categories, model_calls?, total_chars?, compacted?, history?}, ttft?: {total_ms, setup_ms?, model_ms?}}` -- the agent engine's own measurement of the turn, in characters | yes |
| `step/started` | `{turn, step}` — one model call | yes |
| `step/completed` | `{turn, step, ms}` | yes |

`context/composed` is where the per-turn bill for what the gateway injects lands: `sources` names
every block put in front of the model by its `src/kiro_crew/context_blocks.py` label (for example
`agent_instructions`, `memory`, `lessons`, `skill_index`, `steering`, `working_folder`,
`your_message`), each with its `tokens`.

### Tool, approval

| Type | `data` | Emitter |
|---|---|---|
| `tool/called` | `{turn, step?, call_id, call_index?, name, server, kind, args_hash?, args_bytes?}` | yes |
| `tool/completed` | `{turn, step?, call_id, call_index?, name, server, status, is_error?, elapsed_ms?, result_hash?, result_bytes?}` | yes |
| `approval/requested` | `{turn, approval_id, tool?, reason?}` | yes |
| `approval/decided` | `{turn, approval_id, decision, by?, cause?}` — `decision: "unknown"` is written only by the interrupted-tail repair | yes |
| `approval/bridged` | `{turn?, approval_id, transport, outcome, reason?, channel?, actor?, owner?}` — one per action a chat app took through the notification bridge, refused ones included; never replaces `approval/decided` | yes |

Arguments and results are DIGESTED, never recorded: `args_hash` / `result_hash` are the sha256 of
the serialized payload and `args_bytes` / `result_bytes` its length. That answers "same arguments as
last time" and "how large was this" without the crew log becoming where a shell command's secrets and
a file's contents accumulate. Bodies, if they ever land, arrive as their own change. Each pair is
absent rather than zeroed when there is nothing to digest, since 0 is a real size. `is_error` is
tri-state and absent when the caller did not say, because "nobody asserted this worked" is not the
same claim as "it worked".

Approvals ARE emitted. The approval coordinator carries a slot key rather than a session id, but the
site that raises the prompt sits inside the runner's turn, where the session id and the turn ordinal
have been in scope since the turn began. `reason` is the redacted title the human is shown. `by` and
`cause` are written only for a decline the HOST made, which is the one decision this site can
attribute: an answer that came back from a person could have arrived at the dashboard or in Slack,
and naming a guess is worse than naming nobody.

### Model, compaction, plan

| Type | `data` | Emitter |
|---|---|---|
| `model/selected` | `{turn?, model, source}` | yes |
| `compaction/applied` | `{pct_before, pct_after, freed_pct}` | yes |
| `plan/updated` | `{turn, items:[{id, text, state: done \| open}], total?}` — the session's own task list | yes |

### Ledger

| Type | `data` | Emitter |
|---|---|---|
| `ledger/recorded` | `{slot, goal?, phase?, next?, tried?:{approach, rejected_because?}, artifacts?, event?, event_kind?}` — one session-ledger update | yes |

One entry per `session_ledger_record` call, carrying only the fields that call set;
an absent field means unchanged. A phase and the event explaining it ride on the
same entry, so no reader can observe a phase that moved without its reason. No
`turn`: a slot records against its workstream rather than against whichever turn it
happened to be inside, and the record is folded across every session unit of the
slot (`session-work-ledger.md`).

### Observed objects

| Type | `data` | Emitter |
|---|---|---|
| `object/observed` | `{producer: probe \| warm_brief, kind, target, fingerprint, facts, facts_omitted?, observed_at}` — the state of an object outside the session, as one named producer observed it | yes |

One entry per CHANGE of the producer's fingerprint for one subject, never one per
poll, appended into the log of the session the producer works for. `producer` is a
CLOSED vocabulary (`probe`, the structured monitor's provider probe; `warm_brief`, the warm welcome's pull-request read) and the emitter
refuses a value outside it rather than coercing it: the value is what lets a reader
tell a measured record from a sentence an agent typed, and a coerced producer would
attribute the record to a mechanism that did not make it. `facts` is the probe's
canonical snapshot verbatim, so its members are the monitored kind's own vocabulary
and a fact the probe could not establish stays absent; a snapshot too large for one
line is recorded short by a NAMED member in `facts_omitted` rather than dropped or
trimmed silently. No `turn`: a probe runs without a model turn, so the observation
belongs to no turn. The monitor's state document still holds no history of the
subject -- this entry is that history (`monitor-architecture.md`).

The `objects` slot fold (`crew_log/projection_objects.py`) keeps the newest record per subject (`target`) and producer, `{latest: {target: {producer: {kind, facts, observed_at}}}, omitted}`, at most 64 subjects with the least recently observed evicted first, and facts over 2,048 bytes dropped whole. The conductor mode Board (`/api/crew-board`, owner-gated) reads it as `pr_facts`, so a pull request's state shows with its read time and no network read on page load.

### Cards and guides

| Type | `data` | Emitter |
|---|---|---|
| `card/proposed` | `{slot, card_id, kind, title, revision, risk?, turn?, mid?}` — The agent proposed a change card at this point of the conversation | yes |
| `card/finished` | `{card_id, status, revision}` — `status` closed to the card store's finished statuses (`applied`, `partial`, `failed`, `cancelled`, `expired`, `undone`) | yes |
| `guide/offered` | `{slot, guide_id, actions:[id], turn?, mid?}` — The agent offered a guide at this point of the conversation | yes |
| `guide/started` | `{guide_id}` — the first claim after the person pressed Start | yes |
| `guide/finished` | `{guide_id, status, reason?}` — `status` closed to `completed`, `cancelled`, `expired`; `reason` closed to `saved_without_guide` | yes |

A proposal is part of the conversation, so it is recorded twice in one step: a
`card` row in the slot's transcript (display-only, drawn where it was proposed) and
the opener here. `mid` is that row's id and is what joins the two. The opener's
`mid` names the row the card was first drawn at; a repeated proposal can draw the
waiting card again at a later row without a new entry. Every outcome
patches the card's newest row in place and appends a closer, so the conversation with
each card in its final state is reconstructible from this log alone -- the openers say
where each card was first drawn and what it was, the newest closer per id says how it
ended. Only names are recorded: no card
parameter, no edited field and no typed value reaches either record. The live state
-- revisions, apply steps, the tab driving a guide -- stays the card and guide
stores', and a re-preview writes nothing here. `card/finished` may repeat for one id
(`failed` is retryable; an applied card can be undone), so a reader takes the newest.

None of these is `ignorable`. The marker is for an entry that samples a stream, and
a skip reads as a seq gap to the class fold, so marking these would not let an older
reader pass them cleanly anyway; they are declared like every other fact.

### Background and children

| Type | `data` | Emitter |
|---|---|---|
| `background/completed` | `{kind: title \| memory_consolidation \| summary \| dynamic_card, model?, provider?, tokens?, credits?, ms?}` | yes |
| `subagent/spawned` | `{turn?, attempt?, agent_id, agent?, model?, task?, scope?:{memory, lessons, project}}` — no `ref` yet, see below | yes |
| `subagent/steered` | `{agent_id, mode: interrupt \| follow_up}` | yes |
| `subagent/dismissed` | `{agent_id}` — the user cleared that child's card; neither an opener nor a closer | yes |
| `subagent/completed` | `{agent_id, ms?, credits?, child_sid?}` — no `tokens`, see below | yes |
| `subagent/failed` | `{agent_id, reason?, outcome: failed \| stopped \| unknown, ms?, credits?, child_sid?}` — `unknown` is written only by the interrupted-tail repair | yes |

These are the families a single-agent runtime never needs and a gateway does: every token spent on a
session's behalf, whether a person asked for it or not, is a fact in that session's log attributed to
what caused it.

A subagent WOULD be a session with its own crew log, whose header `thread` points at the parent's
`subagent/spawned` entry while that entry carries a `ref` into the child's log -- the same pair as a
crew dispatch, one level down. It is not one yet: the only site that creates a session log is the
dashboard turn path, and a subagent run does not go through it. So the child's facts are written into
the PARENT's log, `subagent/spawned` carries no `ref`, and the pair above becomes writable, unchanged,
the day subagent sessions get logs of their own. Citing a child file that does not exist would be
indistinguishable, to a reader, from citing one that was deleted.

The child's spend is recorded as credits when the run measured them, and never zeroed when it did
not. Tokens are not recorded for a child: nothing reports a child's token counts back to the parent.
Background calls DO carry both, because the two background entry points already measure them for
the usage store. `digest` is not among their kinds: the design named it, and the digest path turned
out to be a filesystem read with no model call in it.

The edge that IS written today is the `session_create` one, and it takes the child's side of that
pair only: a created session's `session/opened` carries `parent {slot, sid?}` -- the creator's slot
key, and the creator's ACP session id as `session_create` froze it when it minted the child. It is
recorded on the child because the child is the side that knows it: `_created_by` and `_created_by_sid`
are stamped on the slot at mint, before any turn, while the creator never learns the child's id. The
sid is frozen rather than read at the child's first turn because a creator slot can be closed and
replaced in between, and a live read would cite the replacement's crew log in an entry that is never
rewritten. The edge is written only from a mint THIS gateway process witnessed (`_lineage_minted`,
never persisted): the transcript is a file an agent's file tools are refused but a sandboxed shell
can still write, and this log is hidden from every sandboxed process precisely so nothing in it can be
forged as gateway-authored, so `_created_by` read back from transcript metadata is never promoted to
lineage, and the sid is not persisted at all. The restore keeps it for authorization only when this
log's creation records name the same creator (`session-control.md`, the member ownership rule). A
child whose gateway restarted between mint and its first turn therefore writes no `parent`. `sid`
is a citation of the creator's unit, not the tree key -- a slot outlives its ACP session,
so the fold that builds the session tree (`crew_log/session_tree.py`, `crew-log-projection.md` section 6)
keys it by `slot`, reads the first `session/opened` of each crew log, takes the parent from any log of
the slot that carries one, and never lets a log without one retract it. The edge can move later:
`session/adopted` records a new parent, replacing the `session/opened` one, and `session/released`
retracts it (`crew-log-projection.md` section 6).

**The other edge is the SLOT's own succession.** A slot outliving its ACP session is not an edge case
but the steady state: a restart whose `session/load` does not re-attach, a reset, an agent/model/effort
switch, a compaction that recycles the session and a provider swap each tear the ACP session down, and
the successor cold-starts under a new id. `CrewLog.exists` is false for that id, so the slot gains a
SECOND crew log, and `resumed` is false there because nothing re-attached. That is correct and is also
all `resumed` can say, so the successor's `session/opened` carries `previous {sid}`: the crew log the
same slot was writing before. Same citation shape as `parent`, written once at creation and never
rewritten, absent rather than empty when there is nothing to name -- the slot's first crew log, a
predecessor the gateway could not name, and one whose own header does not name this slot are all
"nothing to follow". No `slot` is repeated inside it,
because it is the slot in `data.slot`. The id is resolved in three tiers. The store this slot
last handed to a `session/opened`, recorded on the slot as that entry's edge is spent, is
first: the create is queued to a writer thread, so it is the only source that can name a crew
log whose unit is not on disk yet. The slot's own newest unit IN THE STORE -- the unit no other
unit of that slot cites as `previous` -- is next, and it is the durable one: the record above
dies with its process, and this does not. It answers UNDECIDED when the units cannot be listed
or read, or do not say which is newest, and no edge is written then -- but the entry does record
`previous_undecided`, and an entry the read proves is the slot's first records `previous_none`,
because neither meaning may rest on a key being ABSENT. A log that merely omits every
predecessor key is one written before these keys existed, and its silence is equally "I am
first" and "I could not tell": without the two fields the state a later fold must refuse on is
byte-identical to the state it may pass over, and passing over it elects the log before it.
The persisted
slot-to-session mapping,
read without pruning, is last, for a slot the store says has no unit at all -- which includes a
store that is not at the name, the ordinary launch of a crew log switched off, and a slot whose
units all predate this edge and so record no succession to read. It cannot be
higher, and inside the replay-pending window it is not cited at all: an allocation whose
replay is still
pending holds the prior resumable id in the mapping on purpose, so that a restart can still
resume it, and the mapping is then a generation
behind -- two successive crew logs would cite one predecessor
and the crew log between them would be cited by nobody, the one chain gap a reader cannot see.
Whether that window is open is asked where a SESSION EXISTS to answer, as the edge is handed to
an entry, and not where the id is read: the marker belongs to a live session, the read runs
before this turn's session is allocated, and asked from there it answers "no replay owed" both
when none is owed and when there is nobody to ask -- the second being a cold start, which is the
restart this whole tier exists to survive. So a mapped id is carried provisional and becomes a
recorded break at that point instead; what this process itself recorded is never provisional.
A successful resume answers the same id and the emitter writes no edge,
since a crew log cannot be its own predecessor.

An empty answer from that mapping is a FINDING only when the store holds no unit of the slot at
all. When it holds units this read could not rank, the mapping having nothing to give says nothing
about the slot, so the entry records no predecessor key rather than stating it has none -- which
would let a later fold pass over a log whose siblings sit uncited beside it.

The edge is a citation and nothing else. Recording it opens no store for writing but this session's
own, and no writer here appends to the crew log it names. It does READ that crew log's header, because
`previous` means the same slot and the source it comes from can name a crew log the slot never
wrote -- a mapping entry can be stale or recycled: the
edge is recorded only when the named crew log's own header names this slot, and a candidate whose
header cannot be read is not named at all. Closing that crew log's own dangling turn and tool calls
is a SEPARATE job, and the separation is what makes the wait possible: the repair is queued under the
PREDECESSOR's id, and the writer keeps a session's jobs in submission order, so it runs only after
everything that crew log already owes has been attempted -- a real `turn/completed` still queued or
retrying is written first, and one abandoned after its attempt budget is spent is dropped and admitted
in a `write/dropped` marker first. So the superseded crew log's turn is closed as
`turn/completed {stop_reason: "interrupted"}` and its open calls as `tool/completed {status: "unknown"}`,
exactly once, with no create-time decision to stand down on and nothing left to re-run. The repair
re-reads the candidate's header before writing, because it is the one place an outcome is authored into
a unit that is not this session's own, and it closes no unmatched `subagent/spawned`: those children
were dispatched by a session that is gone.

A repair that lands goes on to the repaired crew log's OWN predecessor, read from that log's own
`session/opened` entry, and queues the same repair for it, so the walk follows the whole durable chain
rather than one hop. One hop is not enough: the edge is an append and the repair rides the in-memory
buffer, so a crash between them loses only the repair, and a superseded log is never resumed to
re-queue it. In A -> B -> C, a crash after B named A but before A was repaired leaves A open, and C's
supersede names only B. A hop whose tail was already closed says nothing about the hop before it, so
the walk does not stop there. Each hop is its own queued job with every guard the first hop has: the
wait behind what that log still owes, the live-turn stand-down and the same-slot header re-check. A hop
that stands down or refuses ends the walk. The walk also stops at four points: a log already on this
walk (a loop, reachable only through a damaged or hand-edited entry, logged as a warning); a log this
process already repaired, whose own walk went on from it (silent, so a long-lived slot's history is not
rescanned on every supersede); a bound of 32 logs, logged with the log it stopped before, because
every hop is a whole-file scan on the writer thread; and a hop whose header, read before it is queued,
does not name this slot. That last stop is quiet when the log is gone or its header is unreadable,
because retention removing the oldest logs is how an old chain normally ends, and logged as a warning
when the header names another slot.

The read side is `session/opened.data.previous` itself, folded into the `status` projection and served
by the existing projection route. A reader that wants the SLOT rather than the session folds the newest
crew log, follows `previous` to the one before it, and repeats. There is deliberately no chain-walking
helper in the store: the walk is one field read per fold, and a bounded, cycle-guarded walker belongs
with the first fold that actually performs it rather than shipped ahead of any caller.

## 6. Rules

Every refusal is a `CrewLogError` carrying a stable `code`; the codes are API surface and are additive-only.

**Ownership** answers whether a kind of unit has such events at all. `schema.TYPE_OWNERSHIP` maps kind to owned `type` domains -- crew: `member` `activity` `slot` `patrol` `message` `crew` `item` `memory`; member: `member` `activity` `slot` `patrol`; session: `session` `turn` `step` `tool` `approval` `model` `compaction` `plan` `ledger` `object` `message` `request` `context` `background` `subagent` `write` `work` `panel` `dashboard` `card` `guide` -- and anything else is `event_type_not_owned`. It is prefix-based, so a new action under an owned domain needs no change: `crew/dispatch` and `crew/report` are owned by the `crew` domain the registry already lists. `message` appears in the crew and session registries, which is what ownership means: a crew forwards messages and a session records its own bodies, so both kinds have such events and neither name is a collision.

**Namespacing** answers whether an emitter may write it, and it is a rule about `src`. Two halves:

- **Which emitters a kind takes at all.** `schema.KIND_FIXED_SOURCES` and `schema.KIND_SOURCE_PREFIXES` are the lists, spelled out in 4a through 4c; anything else is `bad_src`. The lists are per kind rather than shared because the writers are: a shared list accepts `patrol` inside one session's own turn history, and `src` is what a reader attributes an entry to, so that is an authorization hole rather than a convenience. `require_src` therefore takes `kind` as a required keyword argument -- it selects the rule, so a caller that omits it fails loudly instead of having its `src` measured against some default kind's list.
- **What a guest may write.** A `crew:<name>` emitter writes the crew kind's own built-in domains: its name in `src` is the signature, so `crew/report` is one type every child writes and the entries are told apart by who signed them. An `app:<name>` emitter writes only under its own `app:<name>/` type prefix, else `namespace_violation`. That prefix is the ONE guest type namespace, kept for a fact no built-in domain covers, and it is judged by this rule *instead of* ownership -- which is why the registry needs no app entries.

A type never carries the writer's identity. `crew:<name>/<action>` is not a type at all but a malformed one (`bad_type`): identity belongs in `src`, where authorization reads it, and a type that repeats it would make the same fact a different type per writer -- so a fold would need to parse the type to group two children's reports on one item, and the registry would grow an entry per crew.

What this layer does NOT check is any relationship between the guest and the crew log. It has no crew tree to consult, so it cannot ask whether `crew:qa` is really a child of the crew whose file it is writing into -- and a check with nothing behind it only looks like a boundary, the same reason `resolve` has no `forbidden` status yet. Authorization here is that the emitter is a form this kind accepts and that a guest stays inside its own namespace; who is whose child arrives with the grants, at the layer that has the tree.

The remaining bounds: `thread` must name an existing, parseable, earlier seq (`bad_thread`); `ref` must be well-formed and span at most `MAX_REF_SPAN` lines (`bad_ref`); a serialized entry must be at most `MAX_ENTRY_BYTES` (`entry_too_large`). Caps refuse rather than truncate, leaving the file byte-identical -- a clipped record the caller believes landed intact is a loss the caller cannot detect.

**An unknown type is the reader's rule, and the writer declares the exception.** `iter_from(known=...)` is a reader stating the types it can interpret; without that argument nothing changes and every entry is yielded, which is what every caller predating the marker gets. With it, an entry whose type is not in the set is skipped when the writer marked it `ignorable: true`, and raises `unknown_entry_type` when it did not. The asymmetry is the point: skipping an unknown KEY loses a detail, while skipping an unknown LINE can lose the plot, because a required entry a reader cannot interpret may change the meaning of every entry after it. A fold that continued past one would return a confident wrong answer instead of an admitted failure, so the refusal names the seq it stopped at and the reader can resume there once it learns the type.

Only the writer can make that promise, since only it knows whether the entry samples a stream or states a fact -- so the marker rides on `append`, never on the read. Read-back is strict: a literal `true` sets it and anything else reads as absent. The marker RELAXES a guard, and this tree is agent-writable, so a truthy coercion would let a damaged or planted line switch the guard off with a string or a number.

The gate is on `iter_from` alone. `page` and `resolve` render history for a person or drill into a citation, where displaying an unfamiliar line is a missing detail rather than a corrupted fold, so neither takes a vocabulary and neither refuses.

**A raw prefilter skips the decode, never the check that decides.** `iter_from(contains=b'...')` does not decode a record whose bytes lack the given bytes, for a caller that filters by entry type itself and so loses nothing (`_seed_attempts` passes `b'"turn/started"'`: its decode cost follows the turns, not the file). It is refused with `strict_seq=True`, whose advancing-seq check reads every record, and a log with more than one segment ignores it so the cross-segment boundary still compares each segment's last entry.

## 7. Append-only guarantee and damage

A line is never rewritten. Exactly one mutation exists: on `open`, trailing bytes that are not a complete line are dropped. Termination decides which those are, so the rule needs no heuristic. Every append writes `line + "\n"` and fsyncs, so unterminated bytes that fail to parse are a crash artifact and go; unterminated bytes that *do* parse lost only their newline, so the record stays and the next append re-supplies the separator. A terminated line that does not parse is damage inside history: reads skip it, the file keeps it. Two readers of the same bytes therefore always agree.

A failing write ROLLS ITSELF BACK. Bytes reach the file before the fsync runs, so a failure anywhere in the write-then-sync sequence leaves an outcome nobody knows: the entry may well be durable. That matters because the write-behind retains and retries a failure, and a retry against an unknown outcome appends the same fact a second time under a new seq -- a duplicate no reader can tell from a real repeat, in a file nothing rewrites. So the append truncates the file back to the size it had before the attempt and re-raises, which makes the failure definite: either the append is whole and synced, or it is gone and the retry writes it cleanly. A partial write is removed for the same reason, and one more -- leaving half a line behind would defer the cleanup to the next append's torn-tail check, so the file would carry a fragment until then.

That truncation is not a second exception to the never-rewrite rule. The bytes removed are the caller's own failed append, so the file is restored to a state a reader could already have seen rather than edited; it is the torn-tail rule applied at the moment the tear happens instead of at the next open. It is safe against a concurrent writer because the append lock is held across the write and its rollback, so no other handle's entries can lie inside the range.

Readers get the matching guarantee: an append still inside its fsync is never yielded. A read lists the segments and measures the newest segment's durable end under one append lock (`CrewLog._durable_segments`), so a line another handle is still writing, or may still roll back, lies past where the read stops; `open` re-reads the tail under the same lock (`_settle_tail`). `test_crew_log_core_damage.py::test_an_open_does_not_see_an_append_whose_fsync_has_not_returned` pins it.

If the rollback ALSO fails -- likely, since whatever broke the write is often still broken -- the file may hold bytes no entry claims, and `IndeterminateAppend` reports exactly that. The residue is an unterminated or unparseable tail, which is the shape the next `open` truncates, so the recovery already exists; the distinct type is so a caller can tell "nothing happened" from "something may have".

The header is the exception, and only at creation: `CrewLog.create()` publishes it with `atomic_write` (temp file, fsync, rename), so the file is either complete or absent and a crash or ENOSPC mid-header cannot leave a fragment. Without that, a fragment would be read as a torn tail, truncated to an empty file, and then refused by `open` while `create` refused the very file it had produced -- a unit wedged with no automated recovery. For the same reason all three of `create`, `open` and `exists` read a **zero-byte file as absent**: it carries no header and no entries, so there is nothing to protect and one shared meaning is what keeps the paths from disagreeing. After the rename the file is append-only for the rest of its life.

Decoding is **strict and per line**, on bytes read in binary mode. Replacement-decoding would be the wrong tolerance: invalid bytes inside a JSON string can decode into still-valid JSON, so a damaged line would be yielded with `U+FFFD` substituted into its values rather than skipped -- handing a consumer altered data as authority, which a record that calls itself the authority must never do. Byte damage is this machinery's expected input, so an undecodable line is damage and is skipped exactly like unparseable JSON; an undecodable header is `bad_header`. A line nested past the interpreter's stack limit is damage too: it fits far under `MAX_ENTRY_BYTES`, and `json` raises `RecursionError` for it, which is not a `ValueError`, so the line readers, the holds scan, the listing's header read and the session tree checkpoint load name it beside the decode errors (`test_a_line_nested_past_the_stack_limit_is_skipped_like_any_damage`).

Both reads are FRAMED by `jsonl_util`, so one planted line cannot cost more memory than the format's own write limit (`MAX_ENTRY_BYTES`) however long it is -- the tree is agent-writable, so an unbounded read is a memory bound an attacker chooses. The two use different postures on purpose. Entries take the SKIP posture (`bounded_raw_records`), matching the rule above: an over-cap line is not something this writer produced, so it is damage and costs that one line. The header takes the ABORT posture (`strict_raw_records`), because skipping an over-cap line 1 would hand back line 2 -- an entry -- as though it were the header. That is a wrong answer rather than a missing one, so an unreadable line 1 becomes `bad_header` and the unit's identity fails closed.

### Interrupted turns

A header naming a format version this build does not read is refused BEFORE the rest of the header is checked and before any row is decoded, with its own code (`unsupported_version`) and a message telling the reader to upgrade and stating the file is not damaged. The ordering is the point: a newer format need not satisfy any of this build's structural checks, so its new required type would surface as `unknown_entry_type` and its header shape as `bad_header` -- both of which accuse the file of corruption when the truth is that the reader is old, and someone acting on that diagnosis deletes a healthy log. Refusing NEWER only; an older version opens as it stands, which is what a future migration is for. Nothing else in this module reads `version`, so without this check carrying it buys nothing.

A session log can be left holding an opener open by a crash, a `SIGKILL` or a pod eviction. `CrewLog.open(kind, id, repair=True)` -- or `log.repair_interrupted_turn()` on a handle already held -- closes what is unbalanced, appending deterministic closers: an `approval/decided` with `decision: "unknown"` for each unmatched `approval/requested` inside the open turn, then a `tool/completed` with `status: "unknown"` for each unmatched `tool/called` inside it, then a `subagent/failed` with `outcome: "unknown"` for each unmatched `subagent/spawned`, each group in first-seen order, and finally `turn/completed` with `stop_reason: "interrupted"`. That order is the only one a live writer could have produced: an approval is decided before the call it gates completes, and a turn cannot close while a call inside it is open.

Two of those three are TURN-SCOPED and the third deliberately is not. A call completes within its turn, and an approval is decided in the same `finally` the turn's own path runs through, so an unmatched one is collected only from inside the open turn -- an unmatched call or approval in a turn that DID complete is a different anomaly, and inventing an outcome for it here would be the repair editing history it was not asked about. A child is the opposite: `subagent/spawned` is matched across the WHOLE file, because a subagent's whole point is that it starts, steers and reports long after its asking turn ended. Scoping its closer to the open turn would close only the rare child that died inside its own turn and leave every ordinary one open forever. It follows that closing a child can fire on a file whose newest turn completed normally, and in that case NO `turn/completed` is appended -- that turn closed itself, and a second closer would be a turn closing twice.

The child closer needs a STRONGER precondition than the other two, and it is the caller's live subagent registry rather than any fact about the file. What a repair knows is that the WRITER is gone, which settles a turn-scoped opener because the turn died with its writer. It does not settle a child: a child outlives its asking turn by design, so a writer torn down inside a live process can leave one still running and still able to file its own real terminal, and a closer written here would put two outcomes for one `agent_id` in a file nothing rewrites. An unmatched opener is what a finished-but-unreported child and a still-running one both look like, so no flag can stand in for the answer -- including "a resume", which is raised for an in-process `session/load` too and therefore does not even imply a different writer. `CrewLog.open` and `repair_interrupted_turn` take `child_gone`, a predicate over `agent_id` that the gateway backs with its subagent manager; omitted, or raising, no child is closed. What backs it has to live for the PROCESS, not for a session: the manager's run map is pruned only when a run COMPLETES, so it still lists a running child across the idle teardown and session reset that clear the emitter's own per-session maps -- which is the case that makes a session-scoped source report a live child as finished. A source that is also bounded, and so can evict a live entry under load, is wrong for the same reason. The registry answers whether a child is still RUNNING, which is not the question of whether its outcome is RECORDED: a terminal outcome reaches the file through the writer and the emitter's submit returns before the entry lands, so a child that has just reported leaves the running set while its own closer is still owed -- and being done, its run record is by then inside the reach of the completed-run bound as well. So the emitter refuses to report any child of a session gone while it still owes an entry for THAT session. The debt set answers this exactly and carries no such bound: it holds a queued entry, one the writer has CLAIMED out of the queue and not yet attempted, a retained one, and an owed loss marker alike, except a PARKED one: a marker no pass will write until the session's next entry (crew-log-emitter.md), which is no closer still coming. The claimed case is the one a reader would miss on their own, because claiming a session's entries takes them out of the queue while they are still owed. The entry being appended at this instant is deliberately NOT among them: the caller asking is itself a job of that batch, and a job that counted itself would refuse every child on the resume path this repair exists for. An entry a hard ceiling refuses is absent from it, which is the wanted answer, because that closer is never coming and the opener is the repair's to close. That default is the direction that loses nothing: a reader treating an open child as unknown is behind, while a fabricated outcome in an append-only file cannot be corrected.

`"unknown"` is the same word in all three, and it is written by the repair alone. A live writer always knows what a human decided and how a child ended, so a reader that sees it knows it is reading a reconstruction rather than an observation.

A group whose members are meaningless apart is written by `append_many`, which takes the file lock once, allocates a contiguous seq run from one read of the tail, and writes every line with one `write()` and one `fsync`. The one caller today is a body too large for a single line: the `message/chunk` entries plus the entry that CITES their seqs. The citation is built INSIDE the lock, by a `cite(seqs)` callable the caller passes alongside the chunks and which receives the run the call has just allocated, so a citation cannot disagree with the allocation it names. Allocating outside the lock and citing the result cannot be made correct, because the lock is a cross-process one: between that read and the write another handle can append and shift the run, after which `chunks` name the intruder's entries -- seqs that exist and parse, so no later read can tell the body apart from the right one. Appending the members separately leaves a different window, in which a hard kill puts the body on disk with nothing pointing at it -- stored and unreachable, with no record of the message at all. Every refusal still happens before any byte is written, including validation of what `cite` returns, so a rejected group leaves the file identical, and `thread` is not accepted because a group is self-contained and an anchor check would have to re-read the tail it is being allocated from.

One write can still tear, so the repair handles what a torn group leaves. A TRAILING run of `message/chunk` entries with no citing entry after it is unreachable, and `repair=True` truncates it -- the same allowed mutation as a torn tail -- with one warning naming the seq range. The residual is the one message that was mid-write, which is the residual of any single entry lost to a hard kill, and the freed seqs are reused by the repair's own closers so a fold sees a contiguous run rather than a gap. A chunk group followed by any other entry landed whole and is left alone.

That scan reads with the ABORT posture, because the offset it produces feeds a truncation. A bounded read drops an over-cap record in full, terminator included, without yielding it, so a byte walk over what such a read yields stops matching the file at the first oversized record and every offset after it is short by that record's length -- and truncating at a short offset cuts valid entries. So a record that cannot be delivered intact aborts the scan and nothing is truncated, with a warning naming why. The cost of failing closed is one unreachable body left in the file, against losing history that was never in question.

**Repair is opt-in, and only a RESUME may ask for it.** A plain `open` never mutates the record. The two callers of `open` want opposite things: a resume -- the gateway finding a session's log whose writer is gone -- wants the open turn closed, while a live writer RECONNECTING to its own crew log must not have it closed, because its turn is still running and a `turn/completed {interrupted}` landing mid-turn would claim an outcome the turn never had and then be followed by more of that turn's entries. Nothing in the file distinguishes an open turn from a dead one, so only the caller's situation can: repair cannot be inferred from the fact that an `open` is happening. A reconnect happens for reasons unrelated to the writer's health -- a handle dropped from a bounded cache is enough -- which is precisely how an unconditional repair corrupts a live turn. The caller's situation is a belief about a writer it cannot see, which is why it is not the only check: see "Write ownership" below.

Every closer reuses the LAST REAL entry's `time`. A closer describes what happened when the writer stopped, not when some later process opened the file, so the current clock would put a gap of arbitrary length inside a turn and make any duration computed off these entries a measure of downtime. Reusing the time also makes the repair deterministic: the same bytes in produce the same bytes out, whenever it runs, and a second repair adds nothing because the tail is balanced.

This is still append-only -- nothing is rewritten and `seq` continues -- so a reader that already folded the file sees only new lines. It is scoped to the SESSION kind, whose turn lifecycle these types belong to, and to the OPEN turn: an unmatched call inside a turn that did complete is a different anomaly, and inventing a result for it would be the reader editing history it was not asked about. Best-effort, like the torn-tail repair: a closer that cannot be written leaves the tail open, which is the state every reader already tolerates.

**A content-aware repair reads with the abort posture, because its result decides whether history is added.** The ordinary reader skips a malformed interior line so one damaged line cannot hide the history in front of it, and that is the wrong tolerance here: a turn whose real `turn/completed` is byte-damaged reads as still open once the line is skipped, and a closer appended from that fold states an outcome no writer observed -- permanently, since later folds skip the damaged real completion too and see only the fabrication. So the fold reports every record it could not read, and a skip refuses the repair outright: the file is left exactly as it is with one warning naming the record. This is the same rule the truncation-offset scan already follows, and both share one classification of what counts as a record, because their results feed the same mutation -- one chooses where the file is cut, the other whether lines are added to it.

`seq` is read back from a bounded window at the file's end inside the per-file lock rather than trusted from an in-process cache, so two writers cannot both claim one number and the read costs the same on a ten-line crew log or a million-line one. `store._anchor_exists()` reuses that same window, so proving a `thread` anchor is parseable is free for a recent anchor and falls back to a scan only for one older than the window.

`resolve` has four outcomes and takes NO access callback. `ok` is a complete answer; `gone` means the cited unit has no crew log at all; `pruned` means the span reaches BELOW the oldest surviving segment's first seq, so retention removed it; `corrupt` means the span lies inside a segment that still exists yet read short, which is damage.

**Retention and damage are never reported as each other.** Both look identical from the caller's side -- a short answer -- so the classification is made from the segment names rather than the result: a span starting below `segment_first_seqs()[0]` is `pruned` when the part of it at or above that seq reads back whole, and anything else that reads short is `corrupt`. The surviving part is checked separately because a partly pruned span is short for a legitimate reason -- so the count that would catch damage in it is already satisfied -- and a citation whose head retention removed can still hold a damaged line further up, in a segment that is still on disk. Reporting that as retention hides the damage behind a normal answer. Getting this backwards is worse than either error alone. A reader told `pruned` stops looking, because retention removing old lines is a normal answer; told `corrupt`, it knows the file it still has is not intact. Reporting damage as retention therefore converts a recoverable alarm into silence. Citing PAST the newest entry is `corrupt` too, and deliberately not `ok`: a `Ref` always names a definite span -- absent `to_seq` means the single line at `from_seq`, so there is no open-ended spelling -- which makes a span reaching beyond the newest entry a claim about lines that are not in the file. `ok` means every cited seq was read back, so a short answer is the citation failing whatever shortened the file. That also covers the case with no torn bytes to give it away: whole lines cleanly truncated lower both the walked entries and a reopened handle's tail together, and an expected count taken from the file rather than from the citation would shrink to match what survived and answer `ok` with the cited lines gone.

This layer claims no authorization, so it has none to deny: a check defaulting to allow would make the shortest call shape the insecure one, and a check with no permission model behind it only looks like a boundary. Every caller of `store.resolve` is in-process gateway code that can already read the file, so `resolve` has no `forbidden` outcome. The permission model lives in the caller that has a caller identity: the crew-log read routes answer 403 `forbidden`.

### Write ownership

A resume's belief that the previous writer is gone is not verifiable from the file, so it is not the only check. **Writes to a unit are owned, and the arbiter is the kernel.** The owner holds a non-blocking advisory lock on a `.lease` file beside the log, and a process that cannot take it is REFUSED with `already_owned` rather than made to wait: it appends nothing and repairs nothing, so the file keeps one writer's account of a turn instead of two interleaved ones. This is what stands between a resume in a second gateway and a turn that reads as completed-as-interrupted and then, further down, completed for real, with one tool call closed both `unknown` and `completed` -- a shape a fold cannot resolve and no later pass can undo.

Ownership is taken LAZILY, on a handle's first write, and never by `open` itself, because `open` also serves readers: `iter_from`, `page` and `resolve` need no ownership, and making a reader contend with the writer would buy nothing. `open(repair=True)` claims it before the closers, and that is the same rule rather than an exception -- the closers are appends. `create` claims nothing: it publishes a header for a unit that has none, and two processes racing it are already settled by `already_exists` under the per-append lock.

`append_if` adds a THIRD append outcome beside written and refused: **declined**, reported as `None`. It takes `max_tail_seq`, the seq the caller's decision was made against, and writes the entry only while the tail read under ownership is still at or below it. The outcome exists because a decision that governs append ORDER cannot be made outside the hold that assigns the order: another process's entry committed between a caller's decision and its own write lands first, and for a reader that takes the last word per field that ordering is the whole result. Comparing the caller's seq here is what proves nothing was committed in between. A decline appends nothing; it is NOT byte-identical, because the torn-tail repair above it is unconditional and a decline can leave that repair behind.

A seq rather than a callback, and that choice is load-bearing. The comparison runs while the lease and the per-append lock are both held, so anything done there is a window in which every other process's append to the unit is refused `already_owned` -- and a peer that exhausts its own retry budget loses its entry for good, since this file has no compaction and nothing replays it. An int cannot parse the file or write to it, so no caller can turn that window into a long one. A caller whose decision needs the log's contents reads it BEFORE calling and passes the tail that read reached.

The lock is REFCOUNTED PER PROCESS, keyed by the lease file's path. That is a correctness requirement rather than an optimization: a POSIX lock belongs to an open file description rather than to a process, so a second `open()` of the lease path inside one process contends exactly as another process would -- and one process legitimately holds several handles for one unit, since the emitter's cached handle and the handle a session claim opens overlap while the cache entry is replaced. So the first writer in a process takes the kernel lock, every later handle shares it, and the last handle to be dropped gives it up. The path is the key rather than `(kind, id)` because the data home is repointable and the kernel locks a file, not a name. Acquire and release both run under one module lock, for the same reason the count exists: two threads reaching for one unit must share a descriptor rather than race two of them and have one refuse the other.

Release is bound to the HANDLE being dropped by default, and that timing closes the window from both sides. `CrewLog.release_ownership` is the one explicit, deterministic release, used when a service retires. The emitter's eviction rule never drops a handle belonging to a live turn, so ownership can only end BETWEEN turns -- and between turns there is no live turn for a successor's repair to damage. A terminal event is queued rather than written, so "between turns" begins when that entry LANDS, not when it is handed over: the emitter marks the turn's record as owing a closer at handover, and a re-claim leaves such a record alone while still closing one whose terminal was never emitted, since nothing else will ever close that one. Meanwhile a queued write that still holds the handle keeps the ownership it is about to need, which an eager release at eviction would have taken out from under it.

There is deliberately NO expiry. The case ownership is for needs none: a crashed, killed or evicted owner has its lock dropped by the kernel when its descriptor closes, so a successor takes ownership at once and closes the turn its predecessor left open. What an expiry would add is the power to expropriate a writer that is merely SLOW, whose next append then lands after a successor has already closed its turn -- the exact damage this prevents, reintroduced as a timeout. A live but wedged owner therefore keeps ownership until its process exits, and the claim it blocks reports its own loss instead of taking the log.

After locking, the held inode is compared with the file now at the lease path, and a mismatch starts over. A POSIX lock names an inode, so a lock on a path that was unlinked and recreated proves nothing about the file a writer is about to append to. Nothing in this tree removes a LIVE unit's lease file: the one path that removes one -- `remove_unit`, under "Retention: whole units" below -- first takes ownership no other handle shares, so by then the unit has no writer, and it unlinks the lease last, after every other file is already gone. The check is what makes that a property of the code rather than an assumption about it.

## 8. Retention: segment files

A crew log is one or more SEGMENT files. `log.jsonl` is the segment beginning at seq 1; a later
segment is `log.<first_seq>.jsonl`, with its first seq in the name so ordering needs no file read.
The first seq is spelled canonically, in ASCII digits with no leading zero. Any other name
(`log.².jsonl`, `log.١٢.jsonl`, `log.05.jsonl`) is a stray file, not a segment, and a reader ignores it.
A reader walks segments in ascending first-seq order and requires seq to stay contiguous ACROSS each
boundary (`segment_gap`), because two files are independent objects: a half-finished copy or a
deleted middle segment is invisible unless it is checked. Inside one file a missing seq is a damaged
line, which the read skips as it always has -- one unreadable record must not make the rest of the
file unreadable -- so the check deliberately does not apply there.

**Retention is deleting whole segments off the front, and it is not a format change.** That is the
reason for segments rather than one growing file: pruning old lines out of a single file would
rewrite it, and the guarantee this store makes is that a written line is never rewritten. Deleting a
segment leaves every remaining line byte-identical, so a pruned log costs a reader the old entries
and costs the format nothing. A first segment starting above 1 is therefore read as it stands rather
than refused -- a gap at the FRONT is retention, a gap in the MIDDLE is damage. The header travels on
every segment, so the oldest survivor still carries the facts a reader needs before reading any
entry, and `open` resolves it from there.

The reader side is implemented here: discovery, ordering, the continuity check, and opening a log
whose oldest segment is gone. `iter_from` and `resolve` span segments, because those are the paths a
fold and a citation take, and a fold that silently stopped at a segment boundary would be wrong
rather than incomplete. `get` and `page` span them too: reading the newest alone made a point read of a rotated
entry answer `None`, which a caller cannot tell from "no such entry", and made paging stop at the
boundary while reporting no cursor -- claiming the whole history had been seen when one segment had.
**A session writer rolls at a turn boundary.** Under the append lock each write follows the newest
nonempty segment. At 8 MiB (`SEGMENT_ROLL_BYTES`), the writer starts a segment only if the first
entry is `turn/started` and no child is outstanding. A segment may exceed the
threshold by several turns while a child is running.
It checks the full segment's header and first seq as a reader does and refuses the append if they fail,
then renames `log.<first_seq>.jsonl` into place with the same header and the whole append. A missing
final newline or occupied target keeps the append in the current segment. Crew and member logs do not roll.

If directory sync fails, the writer unlinks the new segment and syncs the directory again. If
rollback fails too, the writer remembers the segment digest. Append and repair remove leftover
bytes only if they still match and sync the removal before reusing the sequence number.
Rollover drops no committed segment.

An interrupted turn and a closed unit's `session/closed` are in the newest nonempty segment, so
repair and the sweep read only that segment. Retention, `closed_for_good`, and the late-write fence read a bounded
tail; if later entries push the close outside that window, the sweep keeps the unit.

### Retention: whole units

A unit's whole crew log is removed by `store.remove_unit(kind, id)`, and that is the ONE spelling of
deletion in this module: the retention sweep and the two permanent-delete funnels that call it -- a
session's, and the dashboard's crew-member route -- all reach the same spelling,
because two callers deleting one tree two ways is two chances to get the order wrong and the order is
the entire correctness argument. It is not rotation and not a format change, and NOTHING is written
to a crew log that is about to go -- no tombstone, no `pruned` entry. A reader holding a citation into
it already has its answer: `resolve` reports `gone` for a pointer into a unit with no crew log at all.

**A caller whose unit has a companion file OUTSIDE it passes `in_hold`.** Some of a unit's meaning
lives elsewhere -- a crew member's pre-log activity source is the case -- and a caller that removed
such a file after `remove_unit` RETURNED would do it in the window between the lease's release and its
own next line, where another process can create the unit afresh and fold that file back in. Since the
lease is `sole` and cannot be shared, the caller cannot hold it itself, so the step is handed inward
instead. The parameter is optional and the sweep and the session funnel pass nothing, so the one
spelling of deletion stays one spelling.

**It runs FIRST, and a refusal stops the removal.** The gate that keeps such a companion from being
read again can live INSIDE the unit -- a fold marker does -- so a unit destroyed while its companion
survives has ARMED that gate rather than half-finished the job: the survivor becomes readable again
with nothing left to say it was already read, and nothing revisits a unit afterwards. So the action
answers whether the companion is really gone, an exception counts as a refusal, and a false answer
returns `failed` with the unit, its marker and the companion all still in place for a later pass to
aim at again. Taken in this order the partial path needs no special case: the companion is gone
before the first segment is touched.

**Removal goes through the lease, and the lease it takes is SOLE.** Ownership is what stands between
a removal and unlinking the segments a live writer is appending to, so the removal claims it
non-blocking and is refused with `already_owned` when it cannot -- the unit is live, that pass does
nothing, and a later one collects it once its writer is gone. `sole` is load bearing rather than
decorative: the lock is refcounted per process, so a plain claim against a unit THIS process is
already writing succeeds by joining that count and proves nothing, which would let a sweep running
inside the gateway delete the crew log of a session the emitter's cached handle is mid-append to. A
sole holder also blocks every later claim, shared or not, until it is released; without that the
refusal is one-directional -- a writer arriving second would join the remover's own lock and append
into a unit whose files are being unlinked.

**Then the caller RE-DECIDES, inside the hold.** A `guard` callback is REQUIRED and is called once
ownership is held; the unit is removed only if it answers true. The lease alone is not enough, and the
gap is the one `purge_matching` already documents: a selection made outside it is a SNAPSHOT, and
ownership deliberately ends BETWEEN turns, so a session can be revived, append, finish its turn and
release the lease in the window between the decision and the delete -- after which the removal would
take a live conversation's log while contending with nobody. Re-reading under the hold is what makes
the decision current, which is why the guard is a callback rather than a filter the caller applies
first, and why there is no default that skips it. The sweep's guard re-derives the same expiry answer
and requires the same unit id; a caller whose reason is not a property of the file passes an
accept-all guard and says at its call site what does decide.

Then order, with IDENTITY LAST. A unit whose own NAME is a link is refused before any of this and
answers `linked`, which is its own outcome rather than `absent`: absence says the name is free, and a
caller acting on that does its own cleanup at the RESOLVED path, which is where the link points -- very
likely another member's live unit. The two conditions invite opposite actions, so they cannot share a
value. Segments carry the header, so they are the history and they go first;
the per-append `.lock` next; then any other entry, none of them followed if it is a link. The
`.lease` file is removed LAST and only by its holder, which is what keeps the inode check under
"Write ownership" a fact about this code rather than an assumption: while the lease exists its path
names the file whose lock proves ownership, and a lease unlinked before the segments would let a
second remover take a lock on a fresh inode at the same path and unlink the same files concurrently.
Windows refuses an in-hold unlink and gets it after release instead, which is safe there precisely
because it fails while any handle is open -- the same asymmetry `session_ledger.unlink_lock_in_hold`
documents, and that function is reused rather than copied. Failures are COUNTED and reported for what
they are: a unit that could not be fully removed answers `failed` rather than being reported as
collected, and stays addressable by the next pass -- but `failed` does not promise its history
survived. Segments go FIRST, so the ordinary partial removal is history already gone with something
else left standing, and the log line distinguishes that from a removal that got nowhere. Claiming the
segments were kept would send a reader looking for a record the pass had destroyed.

A unit directory that is a LINK is refused, and the check is on the name as WRITTEN. `crew_log_dir`
returns the RESOLVED path, so a link pointing at another unit stays inside the root, satisfies
containment, and hands the removal its target -- which is not itself a link, so checking the resolved
path would prove nothing and one unit's id would delete another unit's history.

**What the sweep selects.** `store.sweep_expired(days)` is called by
`history._cleanup_old_archives`, so `session.archive_retention_days` governs crew logs too: one switch,
one hourly throttle, no new config key, and a negative value disables both halves. It walks
`crew-log/sessions` alone -- the crews' logs are never in scope, since they have no writer and no
`session/closed` to age from, and a rule invented for them now would be a guess applied to files
nothing produces. A missing root costs one directory listing, which is also what makes the sweep de
facto gated by `KIROCREW_CREW_LOG` without reading it: only the emitter creates session units.
Reading the flag here would be worse than not reading it, because turning it off would then strand
every crew log already written, permanently.

A unit is EXPIRED when its newest LIFECYCLE entry is a `session/closed` older than the cutoff.
`session/opened` and `session/closed` are the pair that moves a unit between open and closed, and the
newest of the PAIR is what decides -- not the newest close on its own. A resumed session appends to
the crew log it already had, so `... closed ... opened ...` is a legitimate file whose session is
running right now, and a rule that read the newest close would call it expired and delete a live
conversation's log. Entries that are neither -- a turn, a tool, an in-flight closer the emitter writes
after a teardown by design -- say nothing about the state and are skipped.

Seven things are skipped regardless of age, and each is a refusal rather than an oversight:

- **An OPEN unit** -- one whose newest lifecycle entry is a `session/opened`, or which has no
  lifecycle entry in the window at all.
- **A torn tail.** Unterminated trailing bytes are what `open(repair=True)` truncates, and the sweep
  cannot tell a dead writer's crash artifact from an append that has not reached its fsync -- the
  bytes are identical. Deleting the unit would destroy the history the repair exists to recover.
- **A unit the session trash holds** (a `.trash-hold` file in its directory). Its session is
  still in the trash or being restored, so the user can still get it back whole.
- **A header whose id does not fold back to its own directory name.** The removal is aimed by id, so
  a directory carrying another unit's id would have the removal land on that other unit.
- **A close whose reason does not prove the unit is finished.** A unit is collectable on exactly TWO
  reasons, each written by the gateway only once it established the fact: `destroyed` (below) and
  `superseded` (see "A slot's units are carried, then closed `superseded`" after this list).
  `destroyed` asserts REVOCATION COMPLETED rather than "a destroy ran". `destroy` removes
  exactly one map key, so before claiming it the teardown checks that no OTHER key still maps to that
  sid; when one does, it records `destroyed_sid_retained` instead and the log stays. Two keys on one sid
  is a state the system itself produces -- importing a transferred session twice allocates a new slot key
  each time and deliberately leaves the source intact (`dashboard/session_transfer.py`) -- so the other
  holder is NOT revoked to make the record tidy, and its shared log is not collected while it can resume.
  An unreadable map withholds the claim for the same reason. Reading the map to WITHHOLD a claim is safe
  in the way reading it to grant one is not: a forged or emptied map can only make the gateway assert
  less than the truth, and the sweep itself still reads nothing but the crew log. The permanent-delete
  funnel applies the same veto, because it deletes without consulting the reason.

  `reset` is deliberately excluded even though it cold-starts its successor on a new id, because its own
  `clear_sid` is guarded by `if clear_conversation and session is not None` -- so a reset that keeps the
  conversation writes `session/closed {reset}` while LEAVING the old id mapped, still resumable and its
  log still needed. Once its successor carries it and no key maps it, the same unit gets its
  `superseded` close, and that is what retention reads. `discarded` clears the sid unconditionally and
  would qualify on that test, but no path writes that reason into a crew log today, so admitting it would
  be a rule about a file nothing produces. Every other reason -- a shutdown, a crash, an eviction, a tab
  close (`removed`), or a spelling this build does not know -- ends the gateway's SERVICE of the session
  without ending the id's life. An absent, empty or non-string reason is read as absent, never matched.

  Because the deciding entry is the newest LIFECYCLE one, a `session/opened` after a `destroyed` puts the
  unit back out of reach. So planting a mapping and resuming causes the log to be KEPT, never deleted:
  every way of making the id reachable again also makes the unit uncollectable.

  These reasons are the WHOLE authorization for deleting a unit, and they are read from the crew log rather than
  from anything outside it, never from `session_map.json`'s list of mapped sessions: that file is agent-WRITABLE while this tree is bind-masked, and a
  VALID empty map is not a failed read -- it reads as "nothing is revivable" and hands the trusted sweep
  a positive answer that authorizes deleting a fenced unit the writer of that file cannot touch directly.
  Absence of protection must never be authorization, which is why the rule needs positive proof from
  inside the fence. It also subsumes the revival race it replaced: an id whose mapping the gateway
  DELETED cannot be resumed at all, so there is no window between a revival's authorization and its
  first entry.
- **A `superseded` unit another slot's work ledger read still folds.** Its close proves its own
  slot moved past it, not that every reader did; see "A joined spelling with carries of its own"
  below. This can only keep a unit.
- **A `superseded` unit that holds an entry no carry holds** (`store_retention.uncarried_entry_types`):
  a retired type's (`entry_types.RETIRED_SESSION_ENTRY_TYPES`, today `radar/recorded`), which
  no writer appends now and the legacy read hands back to the app that owned it, or an app's own
  guest entry, `app:<name>/<action>`, whichever app wrote it, recognized by the schema's guest
  namespace (`schema.GuestAwareTypes`, `is_guest_type`) and never by a spelled prefix or an app
  id. No fold reads either, and the app reads its entries back over every unit of its slot
  (`apps/chat_slot_crew_log.py`), so such an entry has no other record. The emitter never closes a unit holding one; this catches one its writer, which files
  it where it named, appended after the close. The removal's own guard (`_still_expired`, under
  the lease) reads the tail window first, then every segment to the first such entry
  (`store_retention.holds_uncarried_entry`), and keeps a unit it cannot read.
- **A `superseded` unit that holds a session-tree or creation record** (`session/spawned`,
  `session/adopted`, `session/released`, `emit_session._TREE_RECORD_TYPES`). The tree is not
  carried, and the tree, the created-session roster and the ownership checks read the record. The
  emitter never closes a unit of a slot holding one; this catches one its writer, which files it
  under the unit it named, appended after the close. Read in the same pass as the uncarried
  types: one tail-window check, then one whole-log read for the union of the two sets.

**A slot's units are carried, then closed `superseded`.** A slot owns one ACP session id at a time, so a
reset, a discarded conversation, a rewind or a restart whose resume fails moves it to a NEW unit and
leaves the old one behind with a `reset` close or no close at all. Collecting that unit on age alone
would lose live data, because every slot-keyed fold (`projection_catalogue.SLOT_PROJECTION_NAMES`
and its part `worker`: the work ledger, the work board and its project
report, a crewmate's dashboard values, refused writes, goal, waiting list, custom records and published
panel, a Bot's workers) is a fold over every unit the slot ran under, and the `worktree` tree fold (the
work tree block on a crewmate's dashboard) is a fold over the units of the board at its root
(`projection_readers.tree_fold_units`). So is one session fold read over a slot that a decision rests
on: `status`, which the gone rows of `session_status` read to tell a worker that finished and closed
its tab (`closed`) from one lost with its process (`lost`). An older unit's open or unclean last turn
makes that row read `lost`, and collecting the unit without a carry would turn it `closed`, the answer
that tells a conductor to stop looking for the worker
(`projection_catalogue.CARRIED_SESSION_FOLD_NAMES`). Those are the carried folds,
`projection_catalogue.CARRIED_FOLD_NAMES`. A unit holding a retired type's entry, which a log an
earlier build wrote still holds and the legacy read hands back to the app that owned it, is never
closed `superseded`. Nor is a unit holding an app's own guest entry, which no fold reads and the
app reads back itself over its slot's units (app-kit-platform.md §41, "Crew log"). So the
emitter first carries the slot forward and only then marks what it replaced (crew-log-emitter.md,
"The slot carry"). A slot whose older units hold a session-tree or creation record -- a
`session/spawned`, a `session/adopted`, a `session/released`, or a `session/opened` that names a
parent -- or cannot be read for that, carries nothing and closes nothing: the session tree, the
created-session roster and the ownership checks read those units, so such a slot keeps every one of
them as before. Nor does a slot whose store cannot be read whole while the carry decides: the carry
reads one strict listing of the store (`store.held_listing`), so a session root that will not list,
a crew log that holds entries whose header could not be read, a listed unit whose header, opening or log
will not read again, a recorded-order file that will not read, or a tail that will not stat stands
it down, and the older logs are kept; the slot's next unit carries instead. A stray file beside the
units, a unit whose opening never landed, or a crew log whose header read and does not prove (no
reader lists it under any slot, `omit_disproved`) stops no carry:

1. When `session/opened` CREATES a unit for a slot that already has units, the emitter folds each
   carried fold over the units its reader folds for that slot (the tree fold over the units of the
   tree the slot roots), in the reader's own order, which must end with the new unit, and writes the
   state of each fold that is not its empty start into the new unit as one
   `session/carried {fold, slot, version, state, state_added?}` entry. That order is never the header clock's: each
   fold reads its owner's recorded order, which places a unit it does not name by the slot's
   `previous_sid` succession, or that succession itself (crew-log-projection.md, "Unit selection
   belongs to the fold"), so a carrying unit folds after every unit its carry holds in every read
   and in a later carry, and a backward clock step between two units of the slot cannot fold one of
   them twice. The fold reads
   run off the writer, behind everything the predecessor still owed; the entries land in one group
   commit, with each state continued over whatever the new unit appended in between. Every OTHER unit
   the fold reads must not change before that commit, because the carry replaces what it gave the
   folds: an older unit with a live turn of this process, or a child this process dispatched from it
   whose origin pin is still held or whose closer is handed over and not landed yet
   (`emit_runtime.child_pinned_to`, over the pin and `emit_runtime.owe_child_closer`'s count: its
   closers land there), stands the carry down before anything is read. Any other job the writer
   owes such a unit, the predecessor walk's next hop for one, does not. A unit whose tail moved
   between the read and the commit (`emit_session._unit_tail`, a stat of its segments) makes the
   fold run again, a bounded number of times, and then stand down.
   A state too large for one entry carries nothing and closes nothing, and so does a unit the slot
   has already moved past when its fold runs or its carry is written, or one a fold's reader does not
   fold last: the slot's later unit carries it instead, and this carry would fold that unit first and
   be published after it.
2. A carried fold that meets a `session/carried` for its own fold and the slot it is folding (a tree
   fold folds its root) REPLACES its state with the carried one (`projection_kernel.carried_state`,
   applied by the drivers that fold a slot's units, `read_tree_projection`'s cell and
   `fold_tree_checkpoint` among them, never a fold's `step`). The units before the new one then no
   longer change any carried fold's answer, so a fold reads the same before and after they are removed.
3. Then each older unit of the slot gets `session/closed {superseded, successor}`, in its own bucket,
   unless a live turn of this process, or a child still pinned to it or whose closer is still owed
   there, still writes it, it gained an entry after the carry read it
   (its tail is not the one the commit checked), it holds an entry no carry holds (a retired
   type's, or an app's own guest entry) or cannot be read for that, its header names another slot,
   it is already
   closed for good (`store.closed_for_good`), or `find_key_by_sid` finds a key that maps its id or the
   map cannot be read. That map read is the one `destroy` makes: it can only WITHHOLD the close. A unit
   held back is asked again when the slot opens its next unit.

The ledger's carry is read over the join its readers make. A read under a caller's own spelling of
the slot (a `cron:<id>` session reaching the unit its slot heads, a workflow's `workflow-<run>`
fallback tab whose turns run under the gone originating chat's `dashboard:chat-x` key, or a Slack
conversation's raw `slack:<ts>` key) folds the units HEADED with that spelling first and then the
slot's (`session_ledger.crew_log_units`), so a ledger carry folded over the slot's units alone would
replace what those units recorded the moment the slot opened a new unit, while they are still on disk.
So the ledger is carried over `session_ledger.ledger_carry_units(slot, newest)`: the slot's units
joined with three kinds of spelling, each spelling's units first and each spelling's units in its own `previous_sid` succession (`projection_readers.units_in_succession`), never the header clock's order, which a backward step inverts.

1. The `ledger_key` of the session key the new unit's own `session/opened` records its turns run under
   (`session_key`, read back with `store.unit_opened_session_key`). Each opener states it: the
   dashboard's turn admission the key its turn acquired the session under (the slot's effective
   session key, so a linked tab's linked key), the channel dispatcher the conversation's own key. A
   ledger caller in that unit is keyed by that spelling, so this is the join a reader in the new unit
   makes. The new unit is this build's own, so this half needs nothing an older build wrote and no
   session-map read, and the slot's first carry after an upgrade joins the units an older build
   headed with that spelling, however the slot is named.
2. Every unit header that is a caller key the gateway names the slot from
   (`session_ledger._slots_named_for`: the key's filename fold, which the channel dispatcher heads a
   conversation with and which names a key's dashboard tab, and for a `cron:<id>` key its `cron-<id>`
   tab), read off the headers.
3. Every spelling in the slot's `aliases` control file, which the ledger's writer and a read with a
   live session record when they make that join.

A new unit whose `session/opened` states no session key, or whose opening cannot be read, carries
nothing and closes nothing, because its carry cannot know the join a reader in it makes; both
openers state one. A carry replaces what a joined read folded before it, and each later carry folds
over the carry before it, which already replaced that state, so a record in a unit headed with
another spelling keeps reading for a key the slot's first carry joined. A later carry that joins the
key does not bring the record back. A slot's turns do not move to a key its first carry did not
join: a session is keyed by its session key, so a tab's turns under a new key run in a new unit
whose opener states that key, and the dashboard links a tab only while it has no link and never
clears one. A tab linked when it is created states its linked key in every unit's opening, the first
carry's unit included, and the tabs it links after they ran (a channel tab, a cron job's `cron-<id>`
tab) are named from that key, so every carry, the first one included, joined it from the unit
headers (2 above). The slot's carry never closes a unit headed with a joined spelling, since that
header names another slot, and from the slot's first carry on a read under the slot's own spelling
reads the records of the units that carry joined too. A spelling list that cannot be read carries
nothing and closes nothing (session-work-ledger.md, "Fold control files"). A slot whose join lists
a unit headed with neither the slot nor a raw caller key the gateway names the slot from (2 above),
or one whose header cannot be proved, reads another conversation's units, so it carries nothing and
closes nothing (`emit_session._joins_another_conversation`,
`session_ledger.other_conversations_units`): see "A joined spelling with carries of its own".

**A joined spelling with carries of its own.** A joined spelling can be a slot that carries and
closes its own units. A workflow's fallback tab `workflow-<run>` reads under its chat's key, so it
joins the `chat-x` units, and a reset of the chat while it was open carried `chat-x`'s ledger into
its next unit and closed the one before `superseded`. Those units are another conversation's: a
permanent delete of the chat excludes them (`session_ledger.exclude_units` under `chat-x`) and
takes none of the tab's, so the tab carries nothing and closes nothing, and a carry of the tab never
holds the chat's records past that delete. Three rules apply to joined spellings while the chat is
kept: the first and third keep the chat's records reading in the tab.

1. A ledger read applies the own carry of the spelling its unit list leads with, inside the
   leading run of units headed with that spelling (`projection_slot_memo._leading_run`, on the
   warm cell, the savepoint resume and the cold pass alike): a carry for THAT spelling's slot
   replaces the state as the spelling's own ledger read would, since the state there holds nothing
   but that spelling's earlier units, so the read holds the chat's records however many of the
   chat's units are left. A carry for the reading slot applies anywhere; a carry a unit headed with
   a later joined spelling holds for its own slot is never applied. Once the chat is deleted its
   units are not in the read's list, which then holds none of the chat's records and all of the
   tab's own. The ledger fold's savepoint version moved with this rule, so a savepoint folded
   without it retires cold.
2. A slot's own older-build raw-key spellings are carried: its FIRST unit carries the
   ledger too when its ledger readers join units headed with a raw caller key it is named from
   (`emit_session._fold_carry`, `projection.ledger_units_of_other_spellings`), carrying no other
   fold and closing nothing, since the slot has no older unit. When a unit headed with such a
   spelling may hold a carry of its own (its opening states a session key), the ledger carry is
   folded cold by `projection.fold_joined_checkpoint`, which applies the same leading run as 1, and
   answers `None` when a unit headed with a later joined spelling holds a carry of its own: nothing
   is carried and nothing is closed. A permanent delete of that conversation takes the slot's
   carrying unit with it.
3. The sweep keeps a `superseded` unit while another slot's ledger read still folds a record of it
   (`crew_log/retention_joins.py`, `LedgerJoins`). Such a slot is one with a unit whose line 2
   opening states a session key whose `ledger_key` is the closed unit's slot, or whose newest
   opening does when line 2 states none (an older build's unit this build resumed; read from the
   newest segment's tail window, and, when the window holds no opening because the unit grew past
   it after the resume, searched segment by segment, newest first, once per pass and only when a
   candidate's answer depends on it, so the join is never lost to the unit's own growth), or one
   the gateway names from the closed unit's slot when that slot is a raw caller
   key (`session_ledger._slots_named_for`). The unit is kept when it holds a `ledger/recorded`
   entry and some such slot holds no ledger `session/carried` for its own slot on disk; from that
   slot's first ledger carry on, the read replaces at that carry everything the joined units folded
   before it (they always fold first), so nothing in them reaches it. A `superseded` unit with no
   ledger record is not kept for a join, since no ledger read can lose anything from it, and
   neither is one the slot index does not list, which no spelling's listing names. That listing is
   strict (`session_units_by_slot(strict=True, omit_disproved=True)`): it leaves out only a unit
   whose header read and does not prove (not a JSON object, or an id that does not fold back to its
   directory) and a link at the name, which no listing ever names, and a unit whose header or
   directory did not read refuses it, since that unit may be any slot's joiner. A listing, a
   scan, an opening (line 2) or a unit directory lookup that cannot be read keeps the unit. So
   does a unit whose removal would
   order the slot's remaining units differently by the readers' own rule
   (`projection_readers.order_in_succession`,
   over the units still on disk; `LedgerJoins._reorders_the_slot`): a chain root, say, whose
   successor would sort after another chain's root that carried it once a backward clock step
   stamped it later, or a link between a kept unit and its carrier, once a backward clock step
   stamped the carrier before the kept unit. The slot's `aliases` control file is
   outside the crew log tree and is not read: a ledger caller's spelling is the `ledger_key` of the
   session key its request names, the one its unit's opening states.

So a record written under the key a slot's new unit runs under keeps reading for a caller under that
key after the carry and after retention. A slot that starts joining a spelling after the sweep
collected one of that spelling's units reads that unit's records from the spelling's own carry,
which its read applies (1 above).

The sweep reads nothing outside the crew log tree: `superseded` is the newest lifecycle entry, it is
older than the cutoff or it is not, the join check reads unit openings and entries under the same
root, and the session map never takes part. A gateway with no session-key probe registered (a CLI
run, a test, an embedder) carries nothing and closes nothing, so it keeps every unit the sweep kept
before. A unit that is never followed by a later unit of its slot -- a closed tab (`removed`), an
archived chat -- has nothing to carry it and is kept, as before.

A carried session fold is replaced only by a driver folding a slot. A read of one unit names no slot,
so the session side panel still shows that unit's own status.

Five things read from those units are not carried, and are lost once the units are collected:

- **A worker's legacy reports, for the operator's rebuild.** `work_ledger.rebuild_from_projection`
  joins each worker of the board through `also_slots`, because a report made before reports were
  written into the conductor's log exists only in the worker's own units. A worker's carry is for
  the worker's slot, so the board's fold does not apply it, and once that worker's older units are
  collected a rebuild no longer finds those reports and writes the items without them. Reports made
  since are in the board's own units and are carried with the board. No read path joins a worker's
  units; only this rebuild does. The rebuild holds one strict listing, then records the units of
  the conductor and worker slots its fold reads (by name and inode); discovery may open units in
  other slots, but those lazy records are dropped before the retention check. That record is the
  one read of each selected unit's folder the rebuild makes under the board's locks: every later
  ask (the open, the walk, and the check of every selected unit once more before the rebuild
  writes, `store.refuse_lost_listed_units`) stats each recorded path (`lstat`, so a segment that
  is a link is compared as the link it was listed as) instead of listing the folder again, the
  residue test reads the recorded segments, and the fold's existence checks, opens, walks, log
  identity and savepoint checks, the raw-record digest a unit with no cut counter is checked by,
  the savepoints a cold fold writes part way through, header and
  opening reads of a selected unit take its segments from the record
  (`store_units.recorded_segment_paths`). A savepoint write's check that its unit still has a
  segment stats the recorded segments, so a unit removed since the record reads as gone. A mark read from the record is not kept in the unit
  mark cache, whose stamps are of the live folder. A recorded path that will not stat at
  that last check stops the rebuild as unable to read the crew log, since nothing shows the unit
  unchanged. A
  segment that appears after the record is neither recorded nor read, so the fold sees the unit as
  it stood when it was recorded. The retention check misses nothing by it: retention takes only a
  unit closed for good, which no writer rolls, and it removes every segment it listed, recorded
  ones included. A selected unit that has lost anything recorded is retention removing it, or a
  unit removed and made again, and the rebuild answers "rebuild
  again" (`ListedUnitUnreadable`, `crew_log_incomplete`); a layout that stays the same keeps its
  own error, and a unit folder with no segment holding content is residue that holds no record and
  neither counts as unprovable nor stops the rebuild. A unit the strict listing could not prove
  that proves by the time it refuses was published while the listing read it, and one gone by then,
  or whose segments (by name and inode) changed while it was checked, was being removed while it
  read; all read as "rebuild again" too (with the runtime fabric on, only the last two: for a unit
  that was published, a session that just opened, `fabric_store_units.shared_listing` takes the
  listing again and answers with it), and the rebuild's pre-check
  counts a unit as unreadable only when it is still there, holds content, fails to prove on a
  second read and kept the same segments through both reads. Other holders record a unit when a read
  first reaches it, so entering a held listing costs no read per unit. shortcut: a removal paused
  between two of its unlinks for the whole rebuild leaves survivors the listing recorded, and the
  fold reads them as the unit, and a removal that took a unit's header segment before the
  pre-check or the strict listing reached it and then paused through their reads is refused as an
  unreadable unit for that rebuild; close both if retention ever takes a lock the rebuild can
  see.
- **How many units past the limit a board's reads left out.** The project report and the work tree
  read a board's newest `projection_workstreams.WORKSTREAMS_UNIT_LIMIT` units and say how many older
  ones they left out. A carry is read over those same units, so it holds what the reads showed, but
  once the left-out units are collected the count goes back to zero.
- **The context panel's history.** `usage_context._usage_read` reads the `usage` session fold over
  the slot's units in succession (`read_slot_state(slot, "usage")`), and `context_trace` and
  `context_turn_detail` serve it: the trend of kept turns and the count of turns before them, each
  past turn's own panel, the newest turn's breakdown and the fullest turn of the last days. `usage` is
  not carried, so once the older units are collected the panel covers only the turns of the units
  still on disk. The slot-wide token, credit and compaction totals the same fold holds lose those
  turns too; no other reader folds them over a slot.
- **The root card's tool tally.** `card_lifecycle` folds the `tools` session fold over the slot's
  succession chain (`fold_slot_warm("tools", ...)` over `read.slot_chain`), and loses the calls a
  collected unit of that chain recorded. The chain walk then ends at the missing unit, so `units_whole`
  is false and the card never licenses a "never called" claim. `tools` is not carried because a carry
  is written for the slot and a reset starts a new chain: a carried tally would bring an earlier
  conversation's calls into the next one.
- **A sub-agent run's records.** The Subagents panel replay
  (`ws.crew_log_panel_units`, `ws_subagent_fold.read_fold_subagent_records`), the child lookups
  `resolve.unit_holding_child` and `resolve.child_record`, and the task timeline
  (`taskq/timeline.read_child_entries`) read the `subagents` session fold over every unit of the
  slot. `subagents` is not carried, so once a unit is collected a run it dispatched has no card and
  no timeline rows. A run this process still pins to the unit, or whose closer is still owed there,
  stands the carry down. With the default 30 days a finished run's card is already outside the
  panel's 24-hour window and what goes is the run's timeline; with `archive_retention_days: 0` the
  card goes at the next sweep.

**Going back to an older build.** `session/carried` is written without `ignorable`, so a build
that does not know the type refuses to fold a unit that holds one (`unknown_entry_type`, "An unknown
type is the reader's rule"): a reader that skipped it would fold only the units the sweep left and
show a wrong state with no error. After a rollback, every slot one of whose units holds a carry
(a chat, crewmate or conductor that moved to a new unit on the newer build and carried, or a slot
whose first unit carried the ledger of a raw caller key it is named from) reads an empty work ledger (`session_ledger.read_state`
logs the refusal and returns the empty record), and the panels that fold the slot refuse, until the
newer build runs again. Nothing on disk is lost, and the newer
build reads all of it again.

**Being UNREADABLE is not one of them.** Segment provenance is checked on the read path: a segment
whose header names another unit or another schema version, or whose filename declares a first sequence
its own first entry does not carry, refuses the whole read with `bad_segment`. The sweep never goes
through that path -- it reads the header line and a bounded tail directly -- so a unit the reader
refuses is still collected on age. That is deliberate. Gating removal on readability would make a
damaged crew log IMMORTAL: the one unit nothing can use would be the one unit retention could never
reclaim, and the corruption would be preserved forever by the rule meant to protect history. None of
the three refusals above needs the entries to be readable end to end, so what is dropped is a closed,
aged, unowned unit either way.

The age comes from the close entry's own `time`, and the newest segment's MTIME is a fallback used
only when that field is unusable. The entry wins because it is the writer's own record of when the
session ended and nothing rewrites it, while mtime is metadata a copy, a restore or a backup tool
resets -- a restored tree would read as freshly closed and never expire. The fallback is kept rather
than skipping the unit because a damaged `time` still proves the session ended, and mtime is then the
best available bound on when writing stopped; it can only be at or after the real close, so it errs
toward keeping the file. The LAST close in the file is the one read, because a resumed session
appends to the crew log it already had and only the newest close describes the life that ended.

**Permanently deleting a session removes its crew log; closing a tab does not.** The dashboard's
history-delete funnel (`dashboard/handlers/sessions_parts/slot_teardown.py` `_remove_session_crew_logs`) takes an
open tab's own unit only once the teardown SUCCEEDED, because `destroy_if` refuses when the session was replaced by a successor
generation, is busy, or still has a live slot owner, and in each of those cases the session may be
writing right now. It flushes the emitter first, so the teardown entry lands and releases the cached
handle's lease, then waits (`eager.drain`, its own 2 s bound) for the eager folder to settle, which
covers the fold that entry woke: that fold seals the unit's savepoints under a shared hold of the
same lease, and a removal claiming it mid-seal answers `owned`.
The candidates are the units `store.session_units_by_slot` lists for the deleted row's
slots that are also in the set of ids the delete claim PROVED. A row whose tab was already closed has
no live session to prove an id, so `delete_claim._closed_row_units` proves them before the unlink: the
header names the row's slot (for a `cron:` or task-review row, the tab name derived from its key) AND
the unit's `session/opened` records a `session_key` whose transcript is that row. The key is
what tells the row's units from those of another conversation that used the same slot key, and listing
before the unlink is what leaves out one that starts on it afterwards. A unit
whose opening records no `session_key` (written before the field existed) is not proved and stays. So
does every unit of a row named like a channel tab (`dashboard_slack_<ts>`): an unbound channel tab
records that same key while it writes the channel's transcript. The listing first flushes the emitter
(2 s bound), then reads one strict listing (`store.held_listing`). A timeout, a store that cannot be
listed, or a header or opening that cannot be read refuses the delete with
`ledger_exclusion_unwritable` and the row intact, because a unit missed there has no row left to retry.
A candidate is kept when it is
protected (a live slot or a running session serves it), when another conversation's session-map key
still maps it or the map cannot be read, when a writer holds its lease, or when a fresh read of what is
running names it just before removal. Every unit taken is first excluded from its slot's ledger fold,
so a later session on the same recycled slot key cannot read the deleted conversation's state out of a
unit whose removal failed, and the removal claims the lease free of other holders. The removal is
best-effort: the transcript row is already gone by then, so raising would ask a person to retry a
delete against a row that is absent.

**Every destroy records its teardown, and without that entry neither half collects the unit.**
`session_lifecycle.destroy` writes `session/closed {destroyed}` through the emitter, beside the
`reset` route that already did. It is not bookkeeping. The emitter holds a destroyed session's cached
handle, and the write lease that handle carries, so a removal claiming the lease `sole` answers
`owned`; the sweep is blocked from the other side, because a unit whose newest lifecycle entry is not
a close reads as OPEN whatever its age. One missing entry defeated both paths, which is why the entry
is written where every destroy passes rather than only in the delete funnel. Writing it cannot start a
file either -- the emitter never creates a crew log for a session that has none -- and the entry itself
is what RELEASES the handle, since `on_session_closed` drops it once no turn of that session is
pinned. The delete funnel therefore FLUSHES before it claims the lease, waiting for that release; a
flush that times out is not a failure, because the entry stays owed and the sweep collects the unit
once it lands.

**The unit's own HEADER has to name the slot being deleted.** The id arrives from
`session_map.json`, which lives inside the agent-visible tree, so a mapping that named another
conversation's session would aim this removal at that conversation's log. The header is the
independent answer: it is written once at creation inside the FENCED crew log tree and never
rewritten, so it does not move when a mapping does. `session_units_by_slot` groups units by that
header, so a unit belonging to another slot is never a candidate, and a session that never ran on a
dashboard slot has no slot in its header and is left to the sweep.

That is the opposite of the rule for the WORK ledger, which the same funnel deliberately PRESERVES
(`session-work-ledger.md`), and the difference is mechanical rather than a re-reading of that ruling.
A work ledger is keyed by the SLOT KEY, which is recycled: a successor tab in the same slot
legitimately inherits and resumes that record, and no in-process check can prove one is not about to
appear, so deleting it can destroy a successor's resumable state. The session's log is keyed by the ACP
SESSION ID, which never names a different conversation, so the removal cannot reach a successor at
all; and it holds a kernel-arbitrated lease, so a writer that IS still there refuses the removal
rather than racing it. Neither property is available to the work ledger, which is why one is collected
here and the other is not.

**Deleting a crew member removes its crew log too, and the ROSTER is the whole authorization.** A
member's unit is keyed by its slug, so the only question that makes the removal safe is whether a live
member still derives that key -- not an age, not a size, and not a threshold anyone can tune, because a
member log has no lifecycle-end entry for the sweep to age from. The crew-delete funnel resolves the
slug through `member_slug` against the config it captured while the record still existed (a member
carrying an explicit `member_id` keys its log by that id, so folding the name after the record is gone
aims at a different unit), and the `guard` re-reads the roster inside the lease hold: a same-name
member created in that window derives THIS unit, and its history is what an unguarded removal would
take. That re-read is a snapshot on its own, so the funnel decides while it still holds
`memory_store_namespace_lock` -- the one seam every allocator of a member id shares, and so the only
thing that stops another PROCESS committing a same-slug record between the decision and the unlink,
which nothing rebuilds. The predicate fails closed -- a config the loader marks degraded answers
`claimed`, since a load
that could not read the file returns defaults and an emptiness test alone would read that as proof the
owner is gone -- and it is asked through `eventlog.service`, not from the handler, so the service's
cached log for that slug is dropped in the same step as the files.

**Exactly one member-delete path reclaims, and the others are named rather than implied.** The
dashboard delete route is that path. `kirocrew agent delete`, the package-sync prune and the Bot
prune migration each remove a member record without collecting its unit, and a unit orphaned before
this exists has no collector at all -- the first two already hold `memory_store_namespace_lock`, so
reaching them is a call apiece, while the migration holds no such lock and reads a member's own
activity to decide what to prune. A sweep that collected ANY unclaimed member unit would cover all of
them, the crash window and the backlog together, but it would also ask the predicate about the whole
tree instead of the one slug a delete is deciding, and that bound is what keeps a wrong answer's cost
to a single already-deleted member. Widening it is a retention decision in its own right, not a
follow-on to this one.

## 9. Scope

The session-log emitter ([crew-log-emitter.md](crew-log-emitter.md)) writes the ACP turn lifecycle behind the `KIROCREW_CREW_LOG` flag. The member event log ([member-event-log.md](member-event-log.md)) independently writes the member kind through `kiro_crew.eventlog`. The crew kind has one writer, behind the same flag: `crew_log.emit.on_crew_dispatch` and `on_crew_report` record the dispatch family into a crew's own log, driven by the conductor work board's `bind` action and by a worker's report. It covers that family alone, so the ownership registry still describes what a crew MAY write rather than what is produced -- the other six domains have no writer, and a guest app needs no registry entry because its `app:<name>/` prefix is its permission.

Those two entries are BEST EFFORT, and the asymmetry with the session emitter is deliberate. A work-ledger route refuses its own write when the `work/recorded` entry cannot be appended, because the board is a projection of that entry and a cache holding a mutation the log never saw is a divergence. The crew entry is the crew-side record of a fact the board already holds, so a crew log that cannot be written must not fail a ledger write that succeeded: the caller reads a zero seq as "not recorded" and proceeds. Neither entry is routed through the session emitter's write-behind queue, whose every structure is keyed by an ACP session id -- a crew store name handed to it would be looked up as a session unit and dropped as a policy no-op.

Which unit a crew entry belongs to is the DISPATCHING crew, and it is resolved from the conductor slot's member slug. A board driven from an ordinary chat slot therefore records nothing here, which is a refusal rather than a gap: a slot key is not a crew name, and a unit whose header named one would attribute the work to a crew no reader can resolve.

Read and write paths ship together deliberately: the guarantees this format makes -- contiguous seq under a lock, torn-tail repair, refusal before any byte is written -- are each a claim about what a reader sees after a writer acted, so neither half demonstrates them alone. `test/test_crew_log_core.py` and its parts `test/test_crew_log_core_damage.py`, `test/test_crew_log_core_segments.py` and `test/test_crew_log_core_groups.py` exercise them against real files rather than against a mock.
