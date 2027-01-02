# Conversation History Module

<!-- docs-lint: wrong-on-purpose slot_not_persistent -->

## Overview

Persistent conversation history with provenance tracking and LLM-driven consolidation. Conversations survive session expiry and gateway restarts.

Private essential-context receipts are not transcript metadata and are never
restored as authority. A resumed provider gets a current complete snapshot even
when native history contains the previous copy. User/history replay identity and
current-request exclusion remain independent of essential-envelope deduplication.

Consolidation resolves its destination through the same strict recorded memory
binding as interactive turns, before starting an extraction provider. A named
member store must be declared, readable and prepared; malformed or unavailable
identity aborts the pass without writing to Global Memory V1. Sessions with no
memory binding retain the V1 consolidation path.
The async consolidation pass reads that execution record in a worker thread,
before applying privacy policy or allocating the extraction provider.

Owned V2 consolidation never publishes or refines shared auto-skills and does
not run the global skill lifecycle. Member experience remains in that member's
store; the existing V1 auto-skill behavior is unchanged.

The extraction pass freezes its original transcript and rechecks it after the
model returns, before writing memory. A generation change, edit/deletion or new
user turn leaves that pass pending; an appended assistant acknowledgment can
remain for the next pass. Revision checks additionally prevent a stale proposal
from overwriting a newer fact. V2 preference/project Markdown is read-only to
the consolidator even when the global legacy migration flag is false; new facts
and corrections use structured records. The full policy is owned by
[memory-skills-hooks](memory-skills-hooks.md#consolidation-historypy-historyconsolidator).

Metadata readability is part of this contract: invalid JSON or invalid text
encoding in an existing transcript returns an unreadable status. Identity-aware
consumers refuse the operation; the legacy `get_metadata()` projection still
returns an empty dictionary for callers that only display history.

Guarded metadata updates preserve the legacy message-first no-op: a passing guard
returns `True` without rewriting the first message, so durable-mode callers still
verify by read-back. Consolidation lease writes opt into `require_write=True`,
which returns `False` for that skipped write and prevents an unpersisted claim.
The commit callback runs only after an actual metadata write.

Template-versus-member selection survives recent-session restore, explicit
resume and dormant-slot rehydration through the canonical execution context in
the owning session metadata. `session_agent_selection.py` preserves that record
instead of inferring selection from display fields. Restoring a template
conversation after discovery imports a member with the same name keeps its
original namespace. The same record carries member/store identity; ordinary
authorization remains independent. Old V1 conversations retain legacy resolution,
while missing member identity refuses routing.
See [session](session.md#agent-selection-provenance).

Bulk clear excludes transcripts whose metadata cannot be read, including Global
V1 transcripts. Their owner and pinned state cannot safely be inferred. An exact
sidebar delete (`DELETE /api/sessions/{key}`) still bypasses bulk identity and
pin selection, but it reads `linked_session_key` while holding the transcript
lock because that field may be the only exact cron owner key. Unreadable metadata
therefore returns `409 cron_ownership_unknown` with the row intact; the operator
must release any candidate jobs, repair the metadata, and retry. A readable exact
delete leaves every other session untouched. When the transcript is still there
afterwards (its lock stayed held, or a file that leaves with it could not be removed) the
answer is `409 session_files_not_removed`; `200 {"ok": false}` means there was no
transcript to delete.

### Composition and source ownership

`kiro_crew.history` remains the compatibility facade and defines the real
`ConversationLog` type. It keeps the class's identity and construction
(`__init__` builds the caches and the components below), the transcript path
(`_path` and its pre-migration Slack fallback), the process-wide lock and
cache-generation registries as class attributes, the thin delegates to the
components, and every module name it bound before its owners existed (bound, or
served from its owner for the two globals an owner rebinds at run time). A few
members with real bodies stay on the class too: `init`, `has_log`, `has_messages`,
`listing_has_messages`, `indexed_has_messages`, `indexed_rows_for_stems`, `listing_identities`, `session_mtime`,
`_cache_key_identities`,
`delete_session` (with its durable-vouch cleanup), `delete_if_metadata_only`,
`delete_memory_consolidation_session` and `get_unconsolidated`. `get_unconsolidated` stays only because the derivation-seam
fence's `PLAIN_READS` list keys on its name, so new consolidation-progress work goes to
`history_marker.py`, not beside it. The rest
lives in flat `history_*.py` siblings of the facade, not in a package: the
family's five component modules were already siblings, and a package would split
them from the owners added beside them.

The components are objects `ConversationLog.__init__` constructs, each with the
log as its only owner; the class keeps a thin delegate for each method callers
use:

- `history_cache.py` owns the bounded cache containers and the invalidation /
  guarded-publish coordinator. Cache objects and generation state remain on
  the facade owner.
- `history_search.py` owns the list/search/snippet catalog projection
  (`SessionCatalogProjection`) with the scan, ranking and indexing constants
  it reads, and is a mirrored facade (`kiro_crew._facade_mirror`) over four
  sibling owners, lowest layer first: `history_search_query.py` (what a query
  means: `parse_search_query`, `SearchNeedle` and its caps and weights,
  `count_needle`, the forge-reference spellings, the source-provider spelling
  slot, `snippet_needles` and `needles_match_text`),
  `history_search_memo.py` (what every search over one directory shares: the
  byte budgets of the log's fold and snippet caches, the content-addressed
  count and snippet memos and their byte ceilings, the single-flight table and
  the memo-gated counter), `history_search_listing.py` (`listing_row`, the
  one place a catalog row is read from one transcript, which the directory
  scan and the listing index share through
  `SessionCatalogProjection._listing_row`; the unreadable-file warning and the
  crew catalog fields), and `history_search_rank.py` (how much each query word
  counts: `WordWeights`, the idf over the window and the term-frequency
  saturation). A patch of `open` through the facade reaches the
  metadata-line read in `listing_row`, which also reads a cold untitled
  transcript's head from that handle, and the path head scan
  (`_scan_head_title`, which the facade passes to `listing_row`). The facade binds every name its owners define
  except `_search_ref_resolver`, the one global an owner rebinds at run time,
  which it serves, so a patch of `kiro_crew.history_search.<name>` reaches
  every owner that reads it. The query owner logs under the
  `kiro_crew.history_search` logger; the classes that moved name their owner
  as `__module__` (nothing reads it). New parsing work goes to
  `history_search_query.py` and new shared search state to
  `history_search_memo.py`; `test/test_history_search_bindings.py` pins the
  owners, the served slot, the logger and the patch reach.
- `history_projection.py` owns locked metadata updates and permanent deletion
  (`SessionMetadataProjection`) and is a mirrored facade
  (`kiro_crew._facade_mirror`) over three sibling owners, lowest layer first:
  `history_projection_contract.py` (`DISPLAY_ONLY_ROLES`, the chained page and revision types, the bounded
  readers' tuning and chunked line splitter, `drop_persisted_tail_prefix`, and
  the `kiro_crew.history` logger the projections share),
  `history_projection_index.py` (`RowIndexReads`: the sparse row index of a
  transcript and the reads that find their rows through it) and
  `history_projection_reads.py` (`TranscriptReadProjection`, built on it: bounded
  transcript reads, chained pages, metadata reads, and previews). The facade
  binds every name it imported and serves the moved ones, so a patch of
  `kiro_crew.history_projection.<name>` reaches every owner that reads it.
  `TranscriptRevisionChanged` keeps `kiro_crew.history_projection` as its
  `__module__`, because its name reaches tracebacks; `TranscriptPage` and
  `TranscriptReadProjection` name their owner (nothing reads it). New read work
  goes to `history_projection_reads.py`, which is past the line count a file is
  split at, so a new read family gets an owner of its own; a name both projections
  need goes to `history_projection_contract.py`. `test/test_history_projection_facade.py`
  pins the owners, the exception's module, the logger and the patch reach.
  `history_metadata_line.py`, outside the facade and importing nothing of the
  store, defines the metadata-line states (`METADATA_LINE_*`, which the facade
  serves), `parse_metadata_line`, the one rule for turning a transcript's first
  line into a record and a state (a line nested too deep to load, or with an
  integer past the interpreter's digit limit, is `corrupt` like one that is no
  JSON: no read of it raises), and `read_metadata_state`, one uncached read
  with the store's bounded retries of the first transcript that exists among a
  session's stems (`history_files.transcript_stems`, canonical first, the file
  `ConversationLog._path` resolves). After each failed try, `wait_out_hold`
  lets a Windows program that opened the file without sharing it finish: off the event
  loop only, while `file_held_open_elsewhere(refuses_reads=True)` sees the hold, for at most
  `METADATA_HELD_WAIT_SECS` a try. The store's own retried reads wait the same way. The
  reads of one pass over many transcripts, or through one `RestoreFiles` (a try of the start's
  restore, or of the chats and merges it left for later), share one
  `METADATA_HELD_WAIT_SECS` (`history_patience.HeldWait`), so many held files do not add
  their waits together; a turn's own read has the whole of it. The cached reader in
  `history_projection_reads.py` parses with the same function. A process that
  has not loaded the store reads one session's record through it
  (`execution_context.read_session_execution`): a stdio tool server does, for a
  tool description it writes before it loads its handlers. Once
  `kiro_crew.history` is loaded the same call goes through `ConversationLog`.
  `test/test_history_metadata_line.py` pins that both readers agree.
  `history_page_index.py` is such an owner, outside the facade: it keeps the
  bounded-page index base on disk and carries it across first-line rewrites
  (see "Bounded transcript pages"), and the index owner imports it inside the
  functions that use it, so the facade serves none of its names.
  `history_tab_chains.py` (`TabChainReads`, the base class of `RowIndexReads`)
  is outside the facade too: which files make one chat (`chained_keys`, the
  tab-id index and its invalidation). A metadata write adds a new tab to the index in
  place. A delete, a chat's change of tab, an unreadable transcript and another
  process's tab, which the listing finds, have it built again.
- `history_rewrite.py` owns locked compaction rewrites and size-based rotation,
  and holds the synced whole-file replace (`rewrite_transcript`), the
  metadata-line rewrite under the lock (`rewrite_head_streaming`, and
  `replace_line` with what must follow it: `LineWrite` restores the mtime, carries
  the stored row count and tells this process's readers that the rows only moved)
  and the name of the one beside other writers (`rewrite_metadata_line`).
  `history_metadata_rewrite.py` does that one's work and is loaded by the first
  such write (see "Durable replace" under "Session Archive").
- `history_listing_index.py` owns `SessionListingIndex`, the in-memory row index
  behind `list_sessions_indexed`, `list_sessions_current` and the index half of
  `listing_has_messages` (see "The listing index" under `ConversationLog`). `__init__`
  constructs it empty; it reads no file until the first `list_sessions_indexed`,
  `list_sessions_current` or `warm_listing_index`. `history_listing_store.py` owns the file its rows are kept
  in between two starts (see "The saved transcript heads").
- `history_patience.py` owns the wait for a transcript that never answers (see "A silent
  transcript").
- `history_consolidation.py` defines `HistoryConsolidator` (construction,
  `reconfigure`, retry accounting, off-loop counting and every scheduling entry
  point through `consolidate_now`) and is a mirrored facade
  (`kiro_crew._facade_mirror`) over seven sibling owners; `history.py`
  re-exports the class unchanged. The class binds each moved method under its
  own name, so `HistoryConsolidator._consolidate` and its peers keep their
  names, signatures and `__qualname__`; a moved method's `__module__` and
  source file name its owner. A patch of `kiro_crew.history_consolidation.<name>` reaches
  every owner that reads the name; a moved method is not a module name and is
  patched on the class, as before the split. The owners, lowest layer first:
  `history_consolidation_span.py` (the span a pass prompts: prompt budget,
  chunking, head slicing, `AttemptedSpan`, the run sentinels and the
  `memory.*` switches), `history_consolidation_lease.py` (the cross-process
  consolidation lease and the fence every durable write of a pass takes on
  it), `history_consolidation_selection.py` (which rows of an over-cap
  semantic table a pass shows, under `memory.consolidation_selection`, and
  what each pool added),
  `history_consolidation_memory.py` (the semantic snapshot and the
  unseen-delete fence, lesson and structured-memory writers, the embed budget),
  `history_consolidation_skills.py` (auto-skill eligibility, detection,
  dedupe, staging and publication), `history_consolidation_pass.py`
  (`_consolidate` and its `_call_llm` turn) and `history_consolidation_busy.py`
  (when a chat that never goes idle gets its history pass). New code for a stage goes to that
  stage's owner.

Every `ConversationLog` component is constructed with only the same owner; there
is no helper-callback dependency bundle and no duplicate mutable history state.
Calls that are established instance patch/diagnostic seams route back through
the owner. The few module bindings with demonstrated post-construction facade
rebinds are read through narrow call-time lookups (the search scan window, read
lock/preview settings, and rewrite rotation/archive settings). Stable clocks,
parsers, formatters, logging, and atomic I/O remain ordinary module dependencies;
stable helpers still owned by the core facade are resolved lazily rather than
injected into every component.

The owners hold the module-level code the facade had and the members the class
binds from them. New work goes to the owner of its responsibility:

| Owner | Owns |
|---|---|
| `history_archive_text.py` | the archive half of the search corpus: `rotated_segment_paths` (a key's segments, oldest first, shared with `read_rotated_messages`, listed through `history_files.archive_segments_listed`, so a chat whose stem is `<stem>__more` keeps its segments and an `archive/` folder that cannot be listed raises `OSError` instead of reading as never rotated), `iter_rotated_texts` (the `reason="rotate"` segments' message texts, streamed through `jsonl_util.bounded_records` so a record past `_SEGMENT_RECORD_CAP` is skipped, which `_iter_message_texts` yields before the live file's; each comes with its `row_identity`, the row's `meta.mid` or else a digest of its line, and a row an earlier segment held, or a live row the archive yielded, is skipped, so the rows a rotation that stopped between its archive write and its live rewrite leaves in two files, and the overlapping segment the next rotation writes, are counted once; index and chunk rows stored before that rule are not rebuilt for it, since only a chat left in that state differs and its rows are rebuilt once its transcript next changes) and `remove_expired_segments` (retention's delete: per chat, under that chat's `_locked(stem)`, the lock under which `index_session` and `chunk_session` write their rows (`history_index_hold.py`), it first drops the chat's search index rows, semantic chunk rows and chat history search cache (`chat_search_cache.drop`, which also removes every cache whose tab chain reads the chat; a cache built before a size rotation holds the rows the rotation moved into the segments) under every spelling its caches know (as `delete_session` does; the stores key rows by the transcript stem `list_sessions` returns), and unlinks the expired segments and moves the stem's cache generations only once all three drops succeeded, so an index pass that read a segment either finds the segment list changed when it takes the lock and writes nothing, or wrote before the purge and has its rows dropped by it, and a failed drop keeps the segments for the next sweep to retry; a chat whose lock times out keeps its segments too), and `finish_staged_archives` (the same sweep finishing a chat delete that left its staged folder behind; see `delete_session`) |
| `history_line_writes.py` | what this process itself wrote to a transcript, for the readers that would otherwise take it for another writer's work: the first-line writes the chat's next save may append after (`note`, `since`), and the chain of appends and first-line writes the row index follows (`begin`, `appending`, `line_changed`, `follow`, `invalidated`; see "Bounded transcript pages") |
| `history_indexed_file.py` | an open transcript with its row index, for a reader that looks for a row by what it holds: the lines of one stride a byte test takes, each with the number of its row (`lines`), and the row of one (`record`), refused (`FileMoved`) when the file is not, or did not stay, the one its index describes. `dashboard/prompt_above.py` finds the prompt above a page with it |
| `history_row_find.py` | where a chat's row is that has one id or one time (`Wanted`): `in_live_files` searches the bytes of the chain's files for the string as JSON spells it and decodes only a line that has it, `in_archive` searches the `rotate` segments that the chat's record counts. `dashboard/slot_detail_around.py` finds the row of `?around=` with it |
| `history_archive_tail.py` | a chat's newest rows continued into its `rotate` segments: `newest_first` (the live rows, then each segment read from its end only as far as the reader goes) and `recent` (what `ConversationLog.recent` and `derive_recent` return when the live file holds fewer messages than asked). A chat with no archive is read from its live files alone (`live_or_archived`), and the archive is looked for again after that read, since a first rotation during it moves rows. An archive that cannot be read is logged; `derive_recent` then raises `ArchivedRowsUnreadable`, which carries the newest rows it did read. It does so too for a segment it gets to that holds fewer rows than were written, or is gone without a note from retention that it was clear |
| `history_files.py` | transcript stems and their Slack aliases (`transcript_stem(s)`, `transcript_lock_stems`, `_safe_key`), the sessions and archive directories, the durable archive write (`_archive_lines`) and its retention sweep (`_cleanup_old_archives`), the file stamps (`_safe_mtime`, `_cache_identity`, `_restore_mtime`) |
| `history_schema.py` | which metadata keys a rebuilding writer owns (`SLOT_OWNED_META_KEYS`, `ROWS_ONLY_*`, `carry_unowned_metadata`), row provenance (`carry_provenance`), `HUMAN_TURN_META_KEY`, `mint_row_mid`, and the spelling and order of transcript timestamps (`transcript_sort_key`, `metadata_now_iso`, `monotonic_transcript_ts`, `latest_transcript_ts`) |
| `history_turn_state.py` | the small file beside a transcript for what changes on every turn (`overlay` reads it, `record` writes it, `forget` removes it), the comparison of two first lines without those times (`same_line`) and whether a recorded turn was still running (`anchor_holds`) |
| `history_state_line.py` | `closed`, `closed_at`, `closed_id` and `queued_prompts` as one line at the end of a transcript: how it is read in place of line 0's fields (`head_with_state`) and put back on line 0 by a whole write (`folded`, `rows_only`). This release reads the line and never writes it; the next one does |
| `history_state_places.py` | the file that remembers where each chat's last state line is (`<sessions>/.index/state-lines.jsonl`); a shortcut only, checked against the chat file before use. A whole write notes its new file there (`replaced`). A start puts its passes' searches off (`search_later`): the row of a chat that was not searched leaves `closed` out and says so itself (`ListingRow.unsearched`), a read of one chat searches that chat (the start does so for each filed, pinned or recent one before it decides), and `search_rest` finds the rest once the chats are back. The listing index never saves such a row, and a background thread reads it again once its file was searched. A search that fails or does not end is tried again by a later reconcile, after a wait that starts at 60 s, doubles with each failed try and is never over an hour. A search of the rest that stops halfway, or meets a folder that gives no answer, goes on at the next start. The file is read once per process (`load`); one that gives no answer counts as empty and is left alone. So does one whose `.index` folder is a link that leads out of the sessions folder (`places_path`). A read on the event loop searches nothing: a chat that grew or was replaced since its last search raises `NoAnswer` there (`without_a_search`) |
| `history_late_results.py` | a tool call's result saved on a later row (`meta.crew_tool.late`): how a row carries it (`carrying`), and how a reader of whole rows puts it back (`merged`, `completed`, `newest_first`, `oldest_first`) |
| `history_offload.py` | the on-loop persistence discipline (`OnLoopPersistError`, `allow_on_loop_persist`, `on_loop_persist_strict`) and the off-loop writers (`append_off_loop`, `append_if_absent_off_loop`, `append_rows_if_absent_off_loop`, `update_metadata_off_loop`) |
| `history_locks.py` | the transcript lock: `_locked`, `locked_stems`, `atomic_appends`, the per-stem reentrant lock and cross-process `flock` (`_locked_stem`, `_try_acquire_named_sidecar`, `HistoryLockTimeout`, the acquire bounds), the one-attempt mode `lock_no_wait` and its `HistoryLockBusy`, the holder an acquire timeout names on Linux (the pid and process name `/proc/locks` gives for the sidecar's `flock`; the sidecar itself stays empty), the one warning a hold past `_LONG_HOLD_LOG_S` (2 s) logs with its caller (the two nearest frames outside the lock and `contextlib`, where a run of derivation-seam frames counts as its outermost one, so a deriving reader is named beside the seam entry it called), the deferred release and its proof-of-hold witness, and the delete-in-flight marks |
| `history_index_hold.py` | building a transcript's index rows without its lock: `files_state` (the live file's and every archive segment's stat), `write_unless_moved` (run the write under `_locked` only if the files are still the ones read; otherwise write nothing and let the next pass read again) and `index_session` (read, derive with `history_index.prepare_row` and drop the old keyword row with `drop(erase=False)`, which skips the WAL truncate an erasure needs, all without the lock; insert the new row under it); `read_hold` keeps the read under the lock on Windows, where an open reader makes a delete or rotation fail; `chunk_session` reads and cuts without the lock and writes through `write_unless_moved` too. On an 80 MB chat the keyword write holds the lock a few seconds (the FTS insert of the whole document) and the chunk write about 1 s |
| `history_derivation.py` | the header's privacy contract (`INCOGNITO_MEMORY_MODES`, `memory_mode_from_header_line`, `is_incognito_transcript`, `transcript_privacy_mode`) and the derivation seam (`derivation_hold`, `publication_hold`, `derive_messages*`, `derive_recent`, `TranscriptWithheld`, `TranscriptBusy`) |
| `history_threads.py` | the reply-thread sidecar: its location, `read_threads`, `append_thread_reply` and `ThreadStoreUnreadable` |
| `history_summaries.py` | the one-line and intent summary sidecar caches |
| `history_append.py` | `append`, `append_if_absent`, the write-boundary redaction and inline-image persistence |
| `history_marker.py` | consolidation progress: `rotation_generation`, `snapshot_for_consolidation`, `mark_consolidated`, the sub-offset, and the retry ledger (`consolidation_retry_state`, `record_consolidation_failure`, ...) |

A bound member's body is a module-level function in its owner whose first
parameter is `self` (annotated `ConversationLog` for type checkers only), and the
class binds it by name under one comment header per owner (`append =
_history_append.append`, `staticmethod(...)` for a static method). Every member
therefore stays an attribute of the one class, so a patch of a method on the class
or on an instance reaches every caller, and the state stays on the instance; each
owner's docstring names the instance fields its members write and read. A bound
member's `__qualname__` and `__module__` name its owner (nothing reads them), and
its `self: ConversationLog` annotation is there so mypy checks the moved body:
`ConversationLog` is imported for type checkers only, so `typing.get_type_hints` on a
bound member (or on an owner function whose annotation names it) needs it passed in
(`localns`). The
exception classes the owners define (`ThreadStoreUnreadable`, `HistoryLockTimeout`,
`OnLoopPersistError`, `TranscriptWithheld`, `TranscriptBusy`) keep
`kiro_crew.history` as their `__module__`, because their names reach tracebacks and
logs. `history_locks` reads the lock registries as `type(self).<registry>`: they stay
class attributes of `ConversationLog`, which is the object that read finds while no
subclass binds a registry of its own, and none does. The facade's `_OWNERS` lists the
owners lowest layer first: an owner imports only owners listed before it. Owners log
under the `kiro_crew.history` logger, never import `history.py` at run time, and read
their globals in their own namespaces: `history.py` keeps binding every name it bound
before, and a write through it reaches every owner binding the same object
(`kiro_crew._facade_mirror`). The two globals an owner rebinds at run time
(`_last_cleanup`, `_on_loop_warn_last`) are served through the facade and never bound
there, so a read through it is never stale. `test/test_history_bindings.py` pins the
member inventory, the binding and the reach.

### Bounded transcript pages

`ConversationLog.read_messages_chained_page` serves dashboard pagination without
materializing the complete parsed transcript. `TranscriptReadProjection` keeps a
bounded in-memory sparse index per transcript revision, mapping every row
stride to a byte offset. The stride starts at 128 rows and doubles whenever the
entry would exceed 1024 checkpoints, so an entry's size is capped regardless of
transcript length. A file-stamp or invalidation-generation change makes the
cached entry unusable; an exact revision reuses it. `ConversationLog.append`
invalidates on every write and the file only grows by appends, so what is known of
the file outlives the revision (`_page_index_kept`, one record per transcript). The
next index goes on from it in the first of these ways that holds:

1. **This process wrote everything since.** `history_line_writes` keeps a chain of
   file stamps for each transcript, which its appends and streamed first-line writes
   take on. While the chain ends at the stamp the file has now, the rows are where they
   were, moved by the first line's change in length: only the bytes behind them are
   read and parsed. Any other write, in this process or outside it, gives the file another
   stamp, and that ends the chain. The module's docstring names the writers one by one.
2. **The content shows that the rows are there.** The base is the first line's length,
   the boundary of an earlier scan, a blake2b digest of three 4 KiB body windows -- the
   start of the body, the last checkpoint and the bytes before the boundary -- plus the
   byte before and the 64 bytes after EVERY checkpoint, the row count, the checkpoints
   and the transient-free prefix `clean_end`. It is identified by content, never by
   inode (`history_page_index.relocate`): the open handle it is about to read is checked
   with every offset moved by the first line's change in length, must reach the moved
   boundary, and must hash to the saved digest there; the scan then covers only the rows
   after the boundary. When the first line is itself a row (a legacy file with no
   metadata line) it is part of the digested body, and a change to its length refuses
   the base.
3. **Nothing holds**, and the scan starts at byte zero.

A check costs one read per checkpoint, and so does a new base. So a base is kept until
the file has grown by 256 KiB since (`history_page_index.due`) or more rows follow it
than it has checkpoints. The first of the two ends way 1 for one index too: what this
process appends is checked again at that pace. A page of a chat with 700 checkpoints
takes fewer than ten reads after a write of this process
(`test/test_history_index_own_writes.py`). A final row without a line terminator is
never used as a boundary.

The base also survives a restart, a copy and every rewrite that keeps the rows
(`kiro_crew.history_page_index`). For a transcript of 256 KiB or more it is
persisted to `<transcripts>/.page-index/<file>.json` (format version 3) after a
build, again after each further 256 KiB, and whenever the base no longer extends
the one this process last wrote; a read with no usable in-memory base loads it,
checks its shape, and applies the same relocation check, so a stale, damaged or
older-version sidecar costs one rebuild and never a wrong page. `delete_session`
removes it. Because the check follows the rows, no writer has to move the base: the
metadata-line writers (`update_metadata`, `clear_closed`, `mark_consolidated`,
`advance_consolidation_sub_offset`), the dashboard's full save (which rewrites the
whole file through `atomic_write` behind a new first line on every flush), a copy of
the data home and a restore all resume. An inode-keyed base failed every one of
those, which on a live data home left most large transcripts framing from byte zero
on their first page after a restart. Compaction, rotation and body rewrites that
change a row's length move the windows after it off their expected offsets, so they
rebuild from byte zero; the per-checkpoint windows matter for a rewrite whose length
changes cancel out before the end, which would otherwise leave the end windows in
place while every checkpoint between the edits points at the wrong row
(`test_interior_row_length_changes_that_cancel_out_are_rescanned`). Not noticed: a
rewrite that changes rows outside all those windows while keeping every row's length,
which leaves the offsets correct and only the row count at risk if a row's validity
changed. A key with
no transcript file is a stable empty revision (`total=0`); any other stat error
propagates rather than reading as empty.
The index is built lazily by the first paginated read of a revision (one O(rows)
byte scan off the event loop); authoritative full reads (restore, search, export,
consolidation) never build or touch it, so callers that never paginate pay
nothing for the feature. A page seeks to
the nearest checkpoint, decodes only the intersecting range plus at most one
stride, and reads nothing behind the first checkpoint after it. Tab-chain membership and ordering come from the same `_tab_id_index` (see
"The saved transcript heads" for what it is built from) as
`read_messages_chained`, including its terminal fallback (a chain none of whose
members yields a row is served from the key's own file); there is no second
lineage model, and a chain whose membership changes during a page read is treated
as a revision change.

The transient-free prefix is the one part of the base that its check does not prove: a row
between two windows can have another role by now. Behind a first line of another length,
which another process may have written, `relocate` therefore takes no byte as free, and the
next open searches the file again (`slot_window_tail`). The process that wrote the line
knows that the rows stayed. `history_rewrite.LineWrite.done` tells its index
(`RowIndexReads.line_changed`), which moves the kept base and the one on disk, prefix
included. So an open after a rename, a close or a memory pass searches only the rows added
since, also when the gateway started again in between (`test/test_history_index_own_writes.py`
counts the bytes).

The index stores counts and offsets only, never message content. The persisted base
is trusted no further than the in-memory one: it sits beside the transcript with the
same permissions, every row a page returns is decoded from the transcript itself,
and a writer able to forge it can rewrite the transcript directly. In-memory validity
requires the full file stamp (`mtime_ns`, `ctime_ns`, size, inode, device) and the process-wide
history invalidation generation. The stamp is taken by path and from the open file that is
read, and the two must agree. On Windows its `ctime_ns` is the creation time, the one time
both looks have there (`platform_compat.change_ns`), so a write of another program that stays
in place, keeps the size and puts the mtime back leaves the stamp as it was. If that write
moved rows, pages between the places it changed are wrong until way 2 checks the content again
(`test_a_write_that_no_stamp_shows_is_found_at_the_next_check`): after 256 KiB more, after a
write of another program that the stamp does show, or in a new process. Nothing finds it
before. An unpinned page read whose revision changes
mid-read is retried once; a read pinned to an `expected_revision` is not, since
the stamp that broke the pin cannot recur, and the caller's retry policy decides.
The `limit=0` total/revision probe never falls back to a full read: after its
retry it raises `TranscriptRevisionChanged` to the caller, which spends one
snapshot attempt on it. Repeated churn falls back to the complete-reader oracle,
so the endpoint never returns a mixed revision. Indexed reads use the strict framing posture
(`strict_raw_records_with_offsets`): a record over `RECORD_CAP` raises instead of
being skipped, because a skipped row would shift every cursor above it; the
endpoint then serves the request from the full reader, which has no per-record cap.
The framer (`jsonl_util._frames_with_offsets`) reads the handle in 1 MiB chunks
(`_FRAME_CHUNK`) and serves its line requests from them, so a scan drops and
retakes the GIL once per megabyte rather than once per line; while turns and
searches run Python threads in the same process, each retake can cost a switch
interval, and per-line reads made a cold page read of a 20 MB transcript take about
50 times longer than it does alone. Framing and offsets are unchanged; a caller that
stops early finds the handle up to one chunk further on, which is why every caller
takes positions from the yielded offsets.

`ConversationLog.read_messages_chained_tail(key, limit)` answers the newest *limit*
rows of `read_messages_chained` without building that index: it reads the end of
the chain's newest file (the geometric tail read `recent` uses, whose last growth
reads the whole file when it is within the rotation budget, so a role-filtered
`recent` never answers fewer rows than such a file holds) and falls back to
the chained page read only when that file holds fewer than *limit* rows and the
chain has other members. The open-tab restore reads a sidebar row's tail through
it, so a row's boot cost follows the tail rather than the transcript.

Paginated slot detail composes an indexed durable prefix with the resident disk
suffix and the existing unflushed/transient window reconciliation. The first
range read returns an ordered chain revision (`key`, file stamp, invalidation
generation); every later range in that response must match it, otherwise the
whole composition retries and ultimately falls back to the full-reader oracle.
It preserves the legacy exact `total`, `before`, `next_before`, and `has_more`
fields. The no-limit route and callers requiring complete history remain on
`read_messages_chained`. Display redaction remains at `_prepare_messages`; neither
the sparse index nor page projection stores a redacted or alternate transcript.
When every row of the disk suffix carries a `meta.mid`, a row the window holds
under an id that appears once there is served as the window's copy, as the
no-limit route serves it, so an in-place edit not yet flushed (a variant switch)
does not repaint the text it replaced. A suffix row no window row matches (another
writer's append) is served from disk where it sits.

What a page took from the transcript is kept per chat with the chain revision it was read
at (`dashboard/slot_kept_rows.py`), and a later page that finds this revision opens no
file. A suffix row the window holds is kept as its `meta.mid` alone: the merge serves the
window's copy of it, with an edit not yet flushed. Any other suffix row is kept decoded, and
so is every row of the newest page of a row whose window has not loaded. A read is kept only
when the files' mtime and ctime were more than two seconds old as it began
(`history_settled.py`), because two writes in one tick of a file system's clock can leave one
stamp. So the first page after a save reads the rows from the file: another writer can have
changed it in that tick. The newest prompt above a page is kept the same way. The store holds
the file's own text, 8 MiB of rows for all chats and 2 MiB for one. Each page masks it as it
renders, for the person who asked.

A page takes two worker-thread hops, since on a busy gateway a hop, which waits for the
interpreter twice, costs more than the reads. The first makes every read the page needs, in
the order `dashboard/slot_page_read.py` gives. The second cuts a display floor, renders,
encodes, tags and compresses the answer (`conditional_get.prepare_json_forms`). A third runs
only when the window changed during the first (*Consistent transcript snapshot*), for a
`cron:` line's floor, and once per process for the saved context readings. The newest page of
an unchanged chat that never rotated opens no file: one stat of the archive folder says that
it has no segment (`history_archive_tail.owns_segments`), and its tab is told from the
metadata line this process already holds. Rows older than a loaded window are read from
the file each time. `test/scale_budget/test_slot_detail_budget.py` holds the counts.

A read that passes `around=<meta.mid>` gets the page with that row in its middle, for a
link or a search hit that knows a row by its id (`dashboard/slot_detail_around.py`). It is
the page of `before = min(total, index + ceil(limit / 2))`, through the same checks and
steps, plus `around_index`: the row's index as `next_before` counts, so the row is
`messages[around_index - next_before]`. `around_ts=<ts>` names it by its time, and a row can
have no id. The row with both names is taken, as two rows can have one id. Else it is the
newest with the id, and when no row has that, the oldest with the time. Only a line
that has the name as a JSON string is decoded, or the whole stride it is in where a blank or
torn line stands there (`history_row_find.py`). Rows can come and
go between the search and the read of the page: a page without the row is not served. The
full reader then looks for it in all rows, as it does when the files cannot be searched.
A row that the chat does not show is `404 message_not_found`, the same answer for every
reason: a row of another chat, one that a rewind took, an answered permission card, one
behind a display floor. Past the byte budget the page gives up the rows that are furthest
from the row, on either side, and never the row. `around` goes with `limit` (200 when
omitted; only a read that names a `limit` leaves a chat that nobody opened unloaded) and
with `identity`. Together with `before`, `cursor`, `from`, `since` or `digest`, with both
names empty or with one longer than 200 characters it is `400 invalid_query_params`.

A poller of the newest page reads it incrementally (`dashboard/slot_detail_delta.py`;
its callers are the app-sdk `ChatEmbed`, which issues the read on a poll and,
when its host passes a push channel, on each change signal for the slot -- see
app-kit-platform.md, *ChatEmbed live updates*; the read itself is unchanged -- and
the dashboard store's newest-page reads, `api.chatSlotDetail` in
`website/src/api/client/chat.ts`, on every refresh, switch and pane hydrate). A paged read passing `cursor=1` also
gets `cursor: {from, since, digest}`: the page's first and last row indices and a
digest over the rows in `[from, since)`, so the last row (the folded streaming
row) is never inside it. The digest is built from each row's render-memo identity
(`wire_render.prepare_message_rows`: a keyed digest of the whole stored row and the
render context -- what the render memo already trusts to mean "renders the same"),
never from display text. The context names how redaction answers this reader, so the
owner's page with redaction off has cursors too, and turning redaction on makes the next
read of every open tab a full page. Each row is serialized once
and both its fragment and its identity come from that snapshot, so an in-place
edit the event loop makes mid-render cannot pair one row's fragment with
another row's identity. A streaming chunk and an OAuth row
(its render reads live endpoint approvals) have no identity, so a span holding one
issues no cursor. Echoing `from` +
`since` + `digest` composes the page as before, reaching back to `from`, and
compares the digest of that span again. Equal
answers only the rows from `since` on, marked `delta: {from, since}`, with
`next_before` the new window start (the reader drops held rows before it); anything
else -- a row edited in place, a rewind, a rotation, a changed redaction context,
a forged digest, a span wider than a page -- answers the full page with no `delta`,
which replaces what is held. A page whose rendered rows do not line up one-to-one
with its indices, or whose span holds a row that renders as nothing, issues no
cursor, so the next read is a plain full one. A cursor read always takes the paged
route (200 rows when `limit` is omitted), cannot be combined with `before`, and a
malformed triple is `400 invalid_query_params`. The read reaches back to the
span's `from` so it can be checked, but only rows from the older of `from` and the
new window start are rendered (`render_from`): about one page plus the rows that
arrived since the last poll, the same render work as a full page. What shrinks is
the payload and the reader's merge. A cursor read that also passes `page_bytes=1`
is cut by the plain page's byte budget, oldest rows first, with `next_before` and
`cursor.from` naming the first row sent; a window starting older than the held
`from` is answered whole. Only the dashboard store sends it, because it pages older
with `before=next_before`; the embed does not page back, so its window is not cut.
A paged or cursor read that passes `prompt_above=1` also gets `prompt_above`:
`{index, message}` for the newest prompt the person typed above the page's first
row, or `null` when nothing is older or no prompt was found
(`dashboard/prompt_above.py`). A prompt is a `user` row that is not a sub-agent
completion envelope and not a retracted steer, the backend twin of the
pinned-prompt banner's `isPromptMessage`. The scan starts with rows the read holds
but does not send (a byte-budget cut, a cursor's reach back), then the composed
window rows above the page, then the durable prefix, and stops at the first prompt or
after `PROMPT_ABOVE_SCAN_ROWS` (10,000) rows. In the chat's files it goes by their row
index (`history_indexed_file.py`), newest stride first: of a stride's lines only those
whose bytes can be a prompt are decoded, and the newest prompt of a whole stride, or that
it holds none, is kept while this process alone writes the file (way 1 of "Bounded
transcript pages"), so the next page of the chat reads the prompt and little more. A file
that does not stay what its index says is scanned one
`read_messages_chained_page` of 250 rows at a time, with the same answer.
The durable part runs after the page's own reads, in the same hop, and it is not pinned
to the page's revision: an append does not move durable rows older than the window. Its
prompt is kept for the revision only when the files are still at that revision after the
scan, and then the next page of an unchanged chat reads nothing for it. Any read failure
there, an undecodable row or a rewrite meanwhile, ends the scan with `null`, never the
page. The row is rendered by `wire_render` like a page row. A transcript with a display floor answers `null`, and the no-limit route never
carries the field. Every page read the dashboard makes through `api.chatSlotDetail`
asks for it and records it by page start (`website/src/api/promptAbove.ts`). A
probe narrower than the held newest page (a hover preview), the app-sdk `ChatEmbed`
and other HTTP readers do not ask, so they pay nothing for the scan. Reads and
row-keyed `chat_message_update` patches share one sequence: a read that started
earlier cannot replace the answer of a read that started later, and a patch that
landed after a read started is applied to that read's answer when it arrives.
When a chain member after the first has rotated-archive segments, the archived
block sits between rows the page serves, so slot detail serves that page through
`read_messages_chained_full` rather than leaving the block unreachable. A
rotated-archive read that fails answers the retryable `503 history_corpus_unreadable`
instead of a page that silently omits the archive. The transfer bundle (send and file
export) reads the same full chain (`derive_messages_chained_full_with_keys`), so a chat
past the rotation size travels with its archived rows, oldest first. An archive that
will not read sends nothing: the send answers the retryable `503
transfer_snapshot_unstable` and the export its `500 export_failed`, both audited.
A transcript whose metadata line carries a `display_floor` (a row `ts`;
`dashboard/display_floor.py`) is served without the rows stamped at or before it:
every slot-detail route's composed page, the no-limit one included, and the resume
route's first page are cut after its last such row (`clip_to_floor`), `next_before` moves to the first row kept and `has_more`
turns false once a page meets the floor: it holds a hidden row, or, on the resume routes
(`clip_page_off_loop`), every row before it is hidden. A page the window or the byte budget
starts after the floor still offers the rows between. `total` keeps counting the whole
corpus. The rows stay on disk, so a cold-start replay and the agent's own session
reads are unchanged. A cron tab hydrated without them (`read_cron_tab_rows`) counts
them, and the older rows its 50-row window leaves out, as its frozen prefix
(`_disk_older_count`, `_disk_older_durable_count`), so a save keeps them even when it
rewrites the window, as a rewind does, and a session-control cursor still names its row. Only a cron
job's `on_tab_close="fresh"` reopen writes one, and it first copies the rows the floor
newly hides to a closed History chat of their own ([learn-cron-dashboard](learn-cron-dashboard.md), *Fresh Tab
After a Close*).

### Slot-detail rendered row memo

`dashboard/wire_render.py` keeps rendered row JSON in a process-local bounded
LRU. A read keeps the rows it renders on its way: no page is rendered a second
time to fill the memo. The newest page is kept with redaction on and off alike. An older
page and a whole-history read of up to 2,000 rows are kept while redaction applies to the
reader; with redaction off they are only rendered, since a reader asks for them once and
a row then costs less to render than to digest
(`keeps_single_reads`). A fragment is reused only when the complete source row and the
render context match. The context (`_context_digest`) reuses
`_display_redaction_cache_key("")`, so changes to that key's redaction dependencies
invalidate row fragments too, and adds whether the credential pass stands down for this
reader and the blocked-link hosts: a fragment shown as written is found only by a reader
whose own answer is as written. A read digests the context before and after its rows;
when it moved, or the redaction setting was published meanwhile, every row is rendered
again against the live context, nothing from that read is stored and no row identity is
issued. The first read that sees the setting changed drops every fragment. OAuth rows are
never memoized: every response rechecks live child identity and endpoint approval.
Where the credential pass stands down (`chat_utils_display._redact_for_display`), a
string is returned as it is, with no digest, no cache lookup and no scan.
The per-string cache still serves cold reads, changed rows and other callers.
The security-posture inventory classifies this module as an internal projection
of the existing dashboard output sink, not as a separate egress boundary.
The memo removes the per-string pass and rendered-output encoding on a row hit;
it still encodes and hashes the source row to detect in-place changes.

Retained fragments are limited to 16 MiB of charged output and 60,000 entries, and one
read keeps at most a quarter of that, its newest rows, so a long page does not push out
the others. Slot detail joins these JSON fragments
between separately encoded response fields without changing response bytes.

### The dashboard transcript window (frontend)

The dashboard renders the rows these pages return through one windowing hook,
`website/src/hooks/virtualizer/useVirtualChat.ts`. The chat page, every
`VirtualTranscript` host and the artifacts gallery use it. It is a projection
only. It mounts the rows around the viewport, prices the rest from measured
heights (estimating rows not yet measured), and asks the host for the next older
page when the reader climbs near the top. It never filters, reorders, hides or
reclassifies a row. An incognito or temporary transcript is therefore windowed
exactly like a persistent one; its rows stay visible and ordered (see
[A restricted transcript is kept](#a-restricted-transcript-is-kept-what-is-derived-from-it-is-not)).

The hook is a facade over composed owners, each holding one responsibility:

| Owner (`website/src/hooks/virtualizer/`) | Owns |
|---|---|
| `useVirtualChat.ts` | option wiring, row identity (display key, stable id, alt id), and the hook-call order the owners depend on |
| `windowRange.ts` | the mounted window as the reader scrolls: the scroll recompute and its merge, the near/far jump rule behind `mountIndex`, sentinel expansion, the coverage watchdog, the older-history index trigger, and the tail-append mount (rows appended under a followed reader join the window in the render that first sees them, so they never commit as estimate-priced spacer; rows that land above the tail under a followed reader, such as a prompt sent from another tab or device that reaches the page after its turn began, leave the tail's rows in the window in that render, so the tail keeps its DOM nodes, a live card's canvas and an MCP App's iframe among them, while follow moves the window onto it). A placement that moves the scroller (follow's tail and jump, a prepend rebase, the reading position's entry, visibility and restore) mounts its own window from its owner, through the same window math. The retained range a host holds for a native text selection (`retainRange`) widens every window write; it names rows, so each landing owner moves it by the rows' displacement at commit (the anchored prepend uses its anchor's measured displacement, its arithmetic fallback and follow measure where the old first row landed, the fallback using the inserted count only when that row did not survive), and it keeps holding the rows under the selection rather than whichever rows took their numbers |
| `measurement.ts` | the per-scope `HeightIndex`, the spacer geometry read from it (re-synced to the rendering list's own row count, so a deferred render that React throws away never leaves its rows priced into the next commit's spacers), and every measurement writer (resize observer, row ref seed, measure farm), each gated on the caller's `canMeasure` so a width-transition measurement never lands in the old scope, plus the mounted-row reseed a scope change runs after the reading-position restore. Only the cache WRITE stands down for the gate: the observer classifies every fire (first mount vs resize, the above-fold delta the compensation adds to scrollTop) against the height the DOM last showed for that node, tracked per mounted element apart from any scope, so a re-wrap during the transition is compensated once and a repeated fire adds nothing. The write a fire makes is the RESIDUAL for the reader's row — the row seen highest among those reaching below the fold at the last frame the reader saw — between where it is after layout and where it was last seen (moved by its own credited change: a re-wrapped straddler keeps its bottom, an appending or in-place one its top, and a row an older page grew at its head keeps its bottom wherever its top is: its first message changed and its last did not, which is how a Bot DM's page of replies joins the turn at the top of the list without adding a row, and at scrollTop 0 neither the straddling rule nor Chromium's native anchoring would move the reader), never the batch's summed growth: Chromium's native scroll anchoring adjusts scrollTop during the reprice layout, before any observer callback, so the summed growth was paid twice there and a row native pushed under the fold read as straddling. Row positions are re-read at scroll events and seeds (the last painted frame), carried arithmetically by a fire's own write, and never re-read at the end of a fire (a layout is delivered over several callbacks). A scroll event that is not the reader's own gesture keeps the earlier record when its read lays out a pane width no fire has classified, or when a row at or above the reader's row (the one the next fire measures: the fired row, else the first on record reaching below the fold) shows a height the observer has not delivered (a commit between frames re-wrapped it, such as a widened table gaining its scrollbar): recording that unpainted frame would leave the coming fire nothing to pay. A row below the reader never keeps it, and neither does a row that grows by appending (the streaming reply or the row in its post-stream grace, outside the rail's collapse): the first moves nothing the reader sees, the fire credits the second nothing, and the streaming reply is undelivered between most frames, so a scroll no reader input caused (a search hit, a jump link, a focus scroll) is recorded and the fire never writes it back. The one such scroll still written back is one landing in the very frame a row at or above the reader's row re-wraps undelivered, and only by that frame's fire. The record cannot be stale against the reader's own input: a user scroll reaches scrollTop at the start of a rendering update and dispatches its scroll event in that update's scroll steps, before layout and the observer, so the record is refreshed before any rect the fire reads; only a row that is no longer mounted stands the write down (a click or key that scrolls nothing leaves the record valid). The scope reseed announces immediately rather than through the debounce, so the cold owner's estimate spacer is replaced in the swap commit's layout phase |
| `geometryScheduling.ts` | when a measurement becomes geometry: the debounced sync, its deferral while the reader moves, the streaming row's immediate path, the rail-collapse window |
| `shiftCompensation.ts` | holding a scrolled-up reader still across prepends (a prepend anchors on the first mounted row after the previous first row when there is one, because a landing can change what that row draws at its head, such as the date line it drew while nothing came before it; an anchor row whose first message, or key when the host gives none, changed took the page at its head and is held by its bottom edge; a page that reshapes the first rows without adding any, which a Bot chat's hidden rows make common, is captured like a splice by a row identity the commit keeps; and the relative corrections carry what whole-pixel scrollTop rounded away into the next one while nothing else moved the scroller), splices, window shifts in either direction (rows mounting above the reader are re-priced from the estimate; rows unmounting above them are replaced by a spacer the tree prices, which is short by every re-wrap the tree has not been allowed to learn during a width transition), appends, height syncs and the width-scope swap, and planning which row measurements a commit retires. The swap: the settled bucket's cold owner re-prices the before-spacer from estimates in the render that constructs it, so a same-session swap over an unchanged list captures the reader's row render-phase into the height-sync slot; the consumer is keyed on the owner's identity as well as its announced version (two owners can report equal versions) and stands down on the swap commit itself, leaving the capture for the reseed's announcement in that commit's layout phase, which is where the committed spacer it must be paid against exists. That stand-down also reads the engine's RANGE CLAMP: the cold document prices every unmounted row at the flat estimate, so it can be shorter than the reader's scrollTop, and the engine then drags scrollTop to its ceiling (`scrollHeight - clientHeight`) with no application write anywhere and leaves it there when the reseed grows the document back (Firefox and Chromium alike at a matched depth; a shallower reader never reaches the ceiling). When the pending capture's scrollTop is above that ceiling and the live scrollTop is exactly the ceiling (within `SELF_SCROLL_EPSILON`), the capture is re-based to the clamped value with its candidates' painted geometry kept, so the reseed pays the whole move; a drop that is not the ceiling (native anchoring's spacer-delta move) is left alone, and any movement after the clamp still differs from the re-based value, so the scrollTop freshness guard still drops the capture. A followed reader keeps the tail pin; a true session switch captures nothing |
| `readingPosition.ts` | the persisted reading position: entry latch, debounced save, leave flush, visibility re-placement, restore and settle. A restore owed on slot entry is dropped once the reader moves the scroller after the entry latch (`readerMovedSinceEntry`). An entry made while the chat has rows but no scroller mounted (Split View) stays owed, and is placed when the scroller mounts. A new scroller for a session already placed (the chat's own, mounted again when Split View closes over it or a cleared chat's welcome screen gives way to rows) enters the session again from the tail window instead of staying at its top: a reader who was not following lands on their saved row while that row is still in the list, and anyone else at the latest message. The leave flush on a session switch applies the debounced save's intent gate: it clears while following or at the bottom, and keeps a row above it only after the reader's own input within the intent window. The flush records what it wrote as the debounced save's last write, and the switch then drops that input, so the entered chat's own movement inside the window is never saved as a reading position. An entry placed while the scroller has no height (a Remote Crew pane warming in a `display:none` iframe, which never gets a `visibilitychange`) is re-run when the resize observer first sees the box with a height. A box that loses its height under a released reader on a visible document (the pane hidden behind another tab) records the row on screen at the last scroll settle as a return (kept in memory whether or not the intent gate saved it, so a jump to a search hit counts; the stored position when nothing settled since entry), because on show the chat lays out again from estimates, so the old scrollTop no longer holds the reader's row and a deep one is clamped to the end, which reads as a return to the bottom; the regrow re-places it without the skeleton, since the rows are already mounted, unless an entry restore still owns the position (an entry waiting for its row stays behind the skeleton). When the box gets its height back under a reader still following at the bottom, follow's last-write reference is set to the offset the box shows (`restOnShownBox` in `followPolicy.ts`), so the auto-pin carries them to the latest message, with its usual hold for scroll input already under way: in Chromium the box hides and shows with no scroll event, while it has no height its scrollTop reads 0 and takes no write, so the follow bookkeeping can hold a last write that never landed, and the old offset shown again then reads as a scroll-up, which releases follow and leaves the chat far above the newest message. Whichever pin judges the shown box first sets it: the resize observer, or a layout effect of the commit that shows the pane, which runs before any observer (the setup gate hides the drawn app on a browser's first visit and shows it again that way). A reader who is already scrolling up as the box comes back is judged from where they rested when it was hidden, so their scroll still lets go. A hidden document's collapse is left to the visibility return. A debounced save that fires against a zero-height box writes nothing, so it cannot clear the stored position |
| `followPolicy.ts` | follow, pin and reader intent, plus `writeScrollTop`, the one path for the hook's programmatic scroll writes |
| `observers.ts` | the scroller element, the mounted-row registry, the scroll listener and the resize observer. Whether the scroller had a height when last seen outlives a re-attach of the observer, so a hide or a show that falls between two observers is still told |

Beneath them sit the helpers they share. `FollowController.ts` (follow and
position-owner decisions), `WindowCalculator.ts` (window math) and
`anchorGeometry.ts` (reader-row geometry) are pure. `HeightIndex.ts` over
`HeightCache.ts` holds height truth, persisted per height scope under
`vc_heights_` (the transcript hosts scope it to the session plus a width
bucket; a slot keeps at most `MAX_WIDTH_FAMILIES` (8) per-width height blobs,
the least recently touched pruned first, in `utils/widthFamilyGc.ts`), and `ScrollAnchorCache.ts` persists reading anchors under
`vc_anchor3_`. `MeasureFarm.tsx` is the off-screen measuring component and
`inPlaceResize.ts` the in-place resize notes. Browser storage holds measurements
and reading positions only, never message content.

**A restore records where it put the reader.** The hook holds a reader still by comparing
each row with the place where it last saw it, a record that is kept while the pane changes
width (the side panel slides in as the chat opens). So the restore reads the rows again right
after each write of its own, the placement and every settle correction: kept through that
write, the record would make the next growing row undo it.

**A row that draws nothing is measured at 0.** A reply without visible text, a turn of
hidden steps, and a marker whose setting is off take a place in the list and no room on
screen. Automatic paging waits until every row in reach is measured, so such a row must
count as measured, and its own box decides. A box with a width and no height was laid out
and is empty: 0 is its height. A box without a width was not laid out (a hidden ancestor,
`display: none`, a DOM without layout), and its 0 is refused. The mounted rows and the
measure farm share this rule, so a host gives every row a box that keeps its width: the
chat page's empty wrappers drop their padding (`empty:py-0`) and are not hidden. A 0 is out
of the mean and the fit that price the rows not measured yet, it is not persisted, and a
reader is never held by such a row.

**Two lists of one chat** (its live rows, a window of old ones) have different session ids
and share the height scope. The caller's `positionKey` says where the position of each is
stored, or that it is not (`null`). A new session id can also open at a row the caller names
(`entryRow`): the first frame shows that row, and follow starts released. The spacer geometry
is read again when the other list comes under the scope, because it can have as many rows.

**A spacer is as tall as the rows it replaces.** The height tree takes new measurements when
the reader rests. A row that leaves the drawn range before that gives the tree its measured
height in the render that drops it (`HeightIndex.settleRows`). With the old height, the text
would jump back against the wheel at the end of a long scroll.

**A turn that grows at its tail keeps its top**, while it grows and for 400 ms after
(`TAIL_SETTLE_MS`): a row that took messages, or a turn the foot of a window of old rows cut.
Every capture names the reader's row by the one id its correction looks it up by: the host's
stable id where it gives one, else the key. A height sync announced while the capture of an
earlier one still waits is captured in the commit that pays the earlier one. A render starts
without a capture: one that a render left which React threw away would be paid by a later
commit, with all that the reader has scrolled since.

Follow (`followPolicy.ts` over the pure `FollowController.evaluateAutoPin`) keeps
a reader at the end of the transcript, and decides "is the reader still at the
end" by position alone. A reader resting on follow's own last write — the pixel a
pin, a layout clamp, or the reader's own return to the bottom left them on — is
carried to the new bottom whenever content opens a gap under them, whether or not
a turn is running: a complete message landing in an idle chat (a Bot's or
worker's report arriving in a DM, a notice, a cron row) follows without the
reader touching anything. Hardware input on its own never counts as leaving; a
wheel at the end that moves nothing is not a move. The one exception is scroll
intent whose scroll event has not dispatched yet — an UPWARD input, or a pointer
that grabbed the scrollbar (`scrollIntentPending`): the automatic pin is held
until that scroll event decides, and retried once when the intent expires
without one (a click on the thumb, a wheel-up on an unscrollable transcript). A
scroll event that lands inside `SELF_SCROLL_EPSILON` of follow's own write does
not decide it: it is either the pin landing or the first frame of the engine's
answer to a wheel notch or a slow touchpad step, and it cannot say which, so the
hold outlives it until a frame outside the epsilon lands (and releases follow) or
the intent expires. Retiring the hold on that frame would let a row appended inside
it pin a reader who had just started to leave, cancelling their notch with it. A
reader whose scroll took them off that write has left: follow releases, an idle
append leaves them where
they are, and only their return to the bottom, the jump pill, or sending a message
(every chat host force-pins on send) re-arms it. A downward arrival near the bottom
re-arms follow only when the reader's own downward travel across the gesture is at
least the viewport's growth (`FollowController`), so a collapsing toolbar that brings
the bottom up to a nudge does not. Growth is followed wherever it
lands at the end: a tail row streaming, and the host's chrome below the rows
(`TranscriptScrollShell` wraps `belowRows` in one block the resize observer
watches, so the working footer mounting under a reply that went quiet carries a
followed reader down to it instead of leaving them its height short of the end).
Chrome above the rows (the earlier-messages bar) that mounts or resizes re-pins a
followed reader too. Its height is measured per session: a session that opens is
never compared with the one before it, which would release follow in the commit
that opens it, before its landing pin arms the entry fill, and leave a long idle
chat a row short of its end.

**A nested pane that tails appended text follows on its own latch.** The expanded
reasoning trace (`ThinkingBlock`, capped at 360px) and a subagent card's output pane
(`ActivityViewer`'s `SubagentPane`) scroll inside the row, so the transcript's follow
never sees them; `lib/tailFollow.ts` decides theirs. Any upward scroll releases
it, however small (a fraction of a pixel included) and even inside the `TAIL_SLACK_PX`
at-end slack, since a touchpad steps a few px per event and a slack-only test
re-pinned a reader scrolling up on every chunk. The one upward move that keeps it is
the engine's clamp: the box got shorter and the landing is flush at its new end.
Positions are held to the scroll range, so Safari's elastic overscroll settling back
is not an upward move. A downward return into the slack re-arms it. The reasoning trace also releases on an
upward wheel over a box that can scroll, before its scroll event lands, so a chunk
committing in between cannot cancel the wheel's scroll. Collapsing and reopening the
trace re-arms it. Its position and latch outlive the row: an open trace that remounts
(its turn regrouping it under `TurnBlock` when the first tool call lands, or the
virtualiser recycling it) goes back to where it was, still following or still
released, from the row disclosure store (`useRowScroll`). The saved state is scoped
to the slot and cleared on collapse, so a reopened trace and another session's rows
start fresh.

**Re-entering a Bot's chat lands on the last message the reader saw.** The
persisted reading position above answers a reader who left mid-transcript and is
cleared at the bottom on purpose, so on its own the common Bot return -- caught
up, left, the Bot kept talking -- opened at the live end with every new message
above the fold. The Bot thread (`ChatPane` with a `crewmate` identity; a split
pane is not) adds the missing fact as a HOST-level layer over the virtualizer,
`components/chat/useUnreadLanding.ts`, which never touches the hook's own entry
placement:

- The **caught-up marker** (`chat-core/transcript/caughtUpMarker.ts`, localStorage
  `vc_seen_<slot key>`, swept by `storageGc` with the slot's other entries) is the
  `durableMessageId` -- the server-minted `meta.mid` ALONE when the row has one, else
  the row's `ts`; never the client-side `clientTs`, which a reload does not round-trip.
  The mid is not paired with `ts` because the reader's own send keeps its client `ts`
  after confirmation stamps the mid (a dashboard user row is not echoed) while the next
  visit's hydrated copy carries the server's `ts`: the mid is the one identity both
  sides share -- of the newest message while the reader is at the bottom. It is written from the pane's `isAtBottom`, not
  from the scroll path, so a transcript too short to scroll still records it.
- On entry the marker the PREVIOUS visit left is read once and resolved ONCE, against
  the slot's HYDRATED transcript (`findUnreadRun`, after the pane's slot-detail page has
  landed in the store -- a live frame can seed a partial list first, whose missing marker
  row would otherwise lock in "no run"), then held for the visit. The hydrated page is
  bounded (`PANE_HYDRATE_LIMIT`), and a Bot that spoke more than a page since the
  last visit is the long absence this exists for: a marker row not on hand while older
  history remains is PAGED BACK TO, one page at a time through the pane's own
  older-history loader, up to `MARKER_WALK_MAX_PAGES`, and the decision waits for the
  last page asked for to land; a walk spent with history still above leaves the stored
  marker alone (a row not loaded is not a row gone) until the reader first reaches the
  bottom on their own this visit -- they have then seen the newest row, the old marker is
  beyond reach and no longer needed, and saving resumes, so one long absence cannot
  freeze a thread's marker for good. No marker (a first visit), a marker whose row is
  gone (a reset or truncated thread, with no older history left to hold it: a boundary is
  never guessed), or a marker that IS the newest row (caught up) all answer "no run",
  and the default bottom placement stands. Otherwise the run starts after the marker or
  the reader's last confirmed own send, whichever is later, and counts only drawn rows
  with a server identity. If a held sender could change the run, the entry waits for
  attribution for up to `OWNER_WAIT_MS` (3 seconds) against the same snapshot of rows.
  At the deadline, held rows do not move the boundary: a teammate's message stays
  unseen, though the divider may appear above the reader's own held send. The run is a fact about the ENTRY: a
  message that arrives while the reader is present is live, not unseen -- it never
  opens a run, grows the count, moves the divider or lands the reader, whatever they
  were doing at the time.
- `ChatMessageList` draws the **divider** ("N new messages", `--accent`, hairlines
  either side; a start marker, never a status colour) INSIDE the first unseen
  message's own output, ahead of it, so a turn row holding both seen and unseen
  messages is split at the right message and the row's measured height carries the
  line. It stays for the visit as the landmark, after the reader has read through and
  after the marker in storage has moved on.
- The **landing** runs once per slot entry, after the virtualizer's own entry pin
  (a layout effect of the host, so before paint): the divider's live rect is placed
  `UNREAD_LANDING_PAD_PX` below the scroller's own top padding (read from its computed
  style, where ChatPane pays the floating DM header) through a scrollTop write on the
  scroller -- the same host-level write the pinned prompt's jump makes, exact whatever
  the rows above are still priced at. The follow policy reads the resulting scroll
  event as a reader leaving the bottom, so follow releases and the jump pill shows,
  carrying the count (`JumpToBottomButton.unreadCount`: "N new · Jump to latest", one
  element in both states) until the reader has reached the bottom once in the visit,
  when it returns to the plain arrow. Reaching the bottom unmounts the pill, so a pill
  that held keyboard focus hands it to the nearest composer field rather than to
  `<body>`. A start row outside the mounted window is
  pointed at first (`mountIndex`) and landed on the commit that mounts it, within a
  bounded number of frames; a start the list holds no row for is not landed on.
  **The reader's own position outranks the landing**: a saved reading anchor for the
  same transcript (they left mid-history) is restored by the virtualizer as always, the
  landing stands down, and the divider still marks the run.
- The marker is the newest row with a SERVER identity (`newestDurableMessage`): an
  optimistic send awaiting its echo, a queued send drawn as a bubble or a row still
  streaming is renamed when the server's copy lands, so a marker saved from one would
  match nothing on the next visit, and a client-only row with no `ts` (a local
  send-failure notice) is passed over rather than blocking the row before it. It is written only while a person can SEE the thread
  (`crewmateShown`: the Bots page's "window visible and focused" read condition
  AND nothing floating over the chat -- an overlay side panel, a floating Profile card or
  the phone roster drawer covers it, the docked placements sit beside it) -- a reply landing at the bottom of a parked or covered window is not
  read, and the window coming back or the overlay closing is what reads it -- and from
  the scroller's LIVE geometry, with the host's `isAtBottom` only as the trigger: that value is the entry's default until the
  virtualizer's report lands a render later, and a slot switch that keeps the pane
  mounted carries the previous slot's value over. It is **not** written while the
  landing is still owed, nor while the virtualizer's own anchored entry still owns the
  position (`restoreGate`: a reader who left mid-history is being put back there), nor
  on the at-bottom value a landing write has not yet corrected: the first report of the
  reader OFF the bottom retires that wait, and their next arrival at the bottom saves
  the newest message as the next visit's marker. Read-through, and with it the count
  coming off the pill, is a fact about the visit: a later visit to the same thread with
  a new run starts with the count on.
  That wait is armed only by a write that really took the reader off the bottom band
  (`DEFAULT_BOTTOM_THRESHOLD`) while the host still reports them at it -- a settle
  write landing after the host has already reported the move has nothing stale to wait
  out, and arming then would leave the wait armed for good: a write the browser clamped (the whole transcript fits)
  or one that stayed inside the band (a short run already visible below the line)
  leaves the reader at the bottom, the transcript may never report otherwise, and the
  save proceeds.

The rows themselves come from the chat store, not the hook.
`website/src/store/chatSlice.ts` is the facade of the one `chat` slice (the
slot-lifecycle and UI-state owners are in
[session](session.md#dashboard-chat-state)); the transcript and history-cache
owners behind it are:

| Owner (`website/src/store/chat/`) | Owns |
|---|---|
| `transcript.ts` | message identity (the client id, the server `meta.mid`, the one-shot `sendId`), redelivery and duplicate detection, echo reconciliation, the chunk-seq floor a snapshot vouches for, and the bounded-page identity rules every slot-detail merge cuts by. Pure: callers pass the arrays in |
| `paging.ts` | page sizes and limits, the switch and count-matched fetch limits, the coverage shortfall, the paging-cursor shift after a kept head, and the abort handle of the one older page in flight. The count-matched limit (`countMatchedFetchLimit`) sizes a refresh or warm to the rows the tab already holds (identified rows for `refreshSlot`, placeable rows for `warmSlotCache`), between a floor and a ceiling; it declines when nothing is identified or the floor would over-request into unidentified history. `warmSlotCache` asks one row more for a running slot |
| `windowWalk.ts` | the bounded older-window walk (`walkWindowBackTo`) `refreshSlot`, `switchSlot` and `warmSlotCache` take when their newest window misses the rows a tab holds; see the bounded-read rule below |
| `slotCache.ts` | what a slot-detail page writes besides its rows (`parkActiveTranscript` is the one writer of the outgoing active slot's cache entry): the active paging cursor (`has_more` and `next_before` become `slotHasMore` and `slotOldestIndex`), a background pane's page with its has-more, bounded, and (while more history remains) `next_before` cursor (`slotPaneNextBefore`) markers, the retained server `total` baseline, and the context meter |
| `messages.ts` | edits to a cached transcript outside the live frame: the optimistic send and its confirmation, streaming and final text, patches by tool-call id / `mid` / `ts`, and a background pane's one-time hydrate |
| `historyWindow.ts` | the second list of rows, drawn in place of the live one while the reader is far from the live end (`historyWindow`), the count of how often the drawn list was replaced (`historyEntry`), and every transition between the two lists: open, extend at either end, join, close |
| `historyReads.ts` | the reads that feed it: the rows around a jump target in one request, the next page above it and the next page below it |
| `thinking.ts` | client-only reasoning rows, re-seated after every server replace or parked until their anchor pages in |
| `queue.ts` | queued rows, hydrated from a slot-detail `queue` field |
| `lifecycle.ts` | the Older-sessions list (`fetchHistory`) and its paging, and resume and delete of a history row |

**Bounded reads.** `refreshSlot`, `switchSlot` and `warmSlotCache` never read the
whole chained transcript. When their newest window misses the rows a tab holds, they
walk OLDER one `SLOT_DETAIL_MAX_LIMIT` (500-row) page at a time, up to
`WINDOW_WALK_MAX_PAGES` (8) pages, plus one re-read of the newest page so the
returned tail and its `running`, `stopping`, `turn`, and `turn_gen` status fields
come from the same newest edge. When the cap is spent, or the held rows carry no
`meta.mid` to anchor on, the replacing reducer keeps no head: the rows above the
walked window leave the tab and are one page-back away.

**Rows far from the live end are a second list.** `messages` always ends at the
live end; the live reducers, the composer, run state, approvals, title and queue
rely on that. A reader who jumps to an old message needs rows that do not reach it:
the history window (`store/chat/historyWindow.ts`). While one is set for the active chat,
the transcript draws it in place of `messages` (`drawnMessages`, `drawnPaging`).

- *Open.* `openHistoryWindow` asks once for the `HISTORY_WINDOW_ROWS` (200) rows
  around the target (`around` / `around_ts`, see
  [Bounded transcript pages](#bounded-transcript-pages)). Rows that reach the live list
  extend it and no window is set. `missing` (404 `message_not_found`, or a page on which no
  row would draw the target) and `unsupported` (a gateway without `around` answers its
  newest page, with no `around_index`) change nothing: the caller says so or pages back.
- *Extend.* `loadOlderHistory` and `loadNewerHistory` read one page past an edge, each
  with one row the window already holds, and the rows join only when that row comes back
  where the window has it. The byte budget cuts a page at its old end, so below the window
  fewer rows are asked for until they fit (`readBelow`). When the rows do not join, the chat
  was rewound or rotated under the window: it opens again around the row on screen
  (`rowOnScreen`), and the live list takes over when that row is gone too. Id and time name
  a row, never the id alone, which a client can choose (`isSameRow`, `indexOfMessage`).
  Rows of an answer that are not saved (the reply in flight, an unanswered approval or
  question) take a position and go into no window, so positions are counted from its first
  and last saved row (`savedRowsOf`).
- *When.* Older pages are asked for as in the live list, the next newer one while three
  screens of rows or less are left below the reader (`pages/chat/page/newerHistory.ts`). One
  move of the reader, or the opening of the list, buys two pages: a page whose rows all
  belong to one folded turn adds no height and would ask for the next by itself. A page
  lands on a still scroller (`whenScrollQuiet`). The line below the rows (`NewerMessagesBar`)
  has one height in each state, so it moves nothing: a spinner while a page is on its way, a
  Retry after one failed (`newerError`). The reader's next move asks again as well, after a
  cooldown.
- *Read again.* The window is read again around the row on screen when the person allows the
  host of a blocked link in it (the gateway decides which links are live as it serves a row),
  and when a refresh loaded `messages` so far back that they reach into it. When that row is
  gone, the live end shows.
- *Join.* A window whose rows reach the first row of `messages` becomes the head of
  `messages` in the same step, so there are always rows below a window and no "has newer
  rows" flag exists. When a refresh loaded `messages` further back than the window, `messages`
  alone takes over. To the virtualizer it is the same list, so the reader sees no movement.
- *Close.* `closeHistoryWindow` (the jump-to-latest button, the End key, a send while
  "Jump to the bottom when you send" is on), `/clear` and a chat that turns out to be gone
  show the live list. A message does not, whoever sent it: it joins `messages`, and the
  reader stays. Nor does opening the chat that is open already: `messages` is read again
  behind the window, and no page joins it until then, because the switch counts rows in it
  (`_switchLiveFrom`). A request belongs to the list that was drawn when it was made: once
  the window is closed its answer is `gone`, and a jump that waits for it ends.
- *Leave and return.* A chat that is no longer the active one loses its window in the same
  reduction (`withHistoryWindow`), and so does a chat page that goes away. The place in it is
  kept with the message of its row (`useOldRowsPlace`), in memory only: after a load the chat
  opens at its live end. A chat that comes on screen with such a place opens a window around
  that row, held where it was (`returnTop` in `transcriptPins.ts`), behind the skeleton any
  restore shows. The first thing that says where the page stands ends the way back and
  forgets the place (`endReturnRef`): a message the chat is opened for, a jump, the reader's
  own scroll, a send, Continue, Regenerate, the way to the live end, a scroll to a row
  (minimap, turn keys, "Show in chat"). A jump ends the one before it as it starts and drops a
  restore that still waits for its row (`dropOwedRestore`). When the row is gone, the chat
  opens at its live end and says nothing.
- *Edit and resend.* A prompt edited from the window ends the chat at that row: the rows
  above it become `messages`, with the window's own paging edge (`adoptWindow`). A refused
  rewind puts both lists back (`heldChat`, `restoreHeldChat`) and keeps what came in since.

Reasoning rows exist in this browser only. Those of a window that closes wait in
`thinkingOrphans` and return with the rows they belong to. A patch to a saved row
(`chat_message_update`) reaches the window's copy too.

What shows or acts on a row on screen reads the drawn list (`useDrawnTranscript`): turns,
turn navigation, the pinned prompt, pins, quotes, links, fork and edit. What is about the
live chat reads `messages`: the composer, run state, approvals, announcements, the newest
error, Regenerate, a reply's variants and the chord that edits the last request. In a window
no tool row counts as running, the last reply has no footer because its turn may go on below,
and the footer of the chat is hidden. To the virtualizer each list is its own (`<slot>#<n>`,
`n` from `historyEntry`), opened at the row the jump named, or at its end. The Bots page,
split panes and crew windows draw the live list only.

One turn can be longer than a window: then pages land inside one display row, at either end.
Two rules keep the reader in place there. A row keeps the key it was first drawn under while
the message that led it then is in it (`heldRowKeys`), through the join too, so its element
and its open fold stay. And the turn that the foot of a window cuts (`cut`, set by
`applyWindowFoot` unless the turn holds the reply the runner stamped as its last) has no
conclusion yet: a collapse-all fold keeps none of its replies out, for the last one loaded
would be shown as the answer and leave the screen as the next page lands. When that page
shows that it was the answer, it opens at once: an ease would move the text under a reader
who is scrolling.

**A jump to a message reads one page, however old the message is.** Every jump of the chat
page (a pin, a quote, a search hit, a link, the pinned prompt) ends in
`handleJumpToPinnedMessage` (`pages/chat/page/transcriptPins.ts`). A message on screen is
scrolled to. Any other one is asked for with `openHistoryWindow` (`pages/chat/page/farJump.ts`),
or, when old rows cover the live row that shows it, the live list comes back at that row.
The row gets the mark, fold reveal and place on screen of a loaded one. A newer jump, the
reader's own scroll and leaving the chat end the request. Only a gateway without `around`
is paged back with `loadOlderMessages` until the message is there or the history ends;
that is the paging the **Search all chats** entry below speaks of.

**A held window is re-read when it comes back on screen.** A slot that was off
screen while the socket was down missed every frame of that gap: the reconnect warms
only the panes mounted then. A background pane (a bot DM, a split pane) that mounts
onto a window the store already holds therefore runs one `warmSlotCache` in place of
its own hydrate read, whose page `hydrateSlotMessages` would discard
(`components/chat/useHeldWindowWarm.ts`). The warm's outcome does that read's other
two jobs: its landed page sets the pane's hydrated latch, which the unread landing
waits on, and its failure shows the pane's history notice, whose Retry runs the warm
again. A pane that read its page by its own hydrate drops that notice once any other
read (the reconnect warm, a return from a hidden tab) has landed a page, as the chat
page's load notice clears when a load of the chat lands, and that page sets the
pane's hydrated latch as a landed warm does. `switchSlot` likewise drops the cached
trailing reply when it has no row identity, the page reports the slot idle, no chunk
arrived during the fetch, and the page already answers the prompt that reply belongs
to (`pageAnswersLocalPrompt`): re-attached, that frozen partial would sit under the
finished reply. A page is read at one instant, so `switchSlot` also keeps the server
rows (a finalized segment, a tool row, a card) that a live frame added to the view
after the switch began and the page does not carry, ahead of the trailing reply; a
row the view already held when the switch began is left to the page. The page rebuilds
a JSON-`cls` row's meta from that `cls` and so drops its `meta.mid`; such a row is kept
only when it is a stop card the page does not hold by `meta.id` (inject rows keep their
`mid`), and any other one is left to the page. An idle page
that lacks such a row was read before the turn that wrote it, so the chat keeps the
run state that turn set. `refreshSlot` keeps the same rows over its own page (the
re-read a chunk watch's catch-up, a return to the tab or a Regenerate swap starts
mid-turn), each after the row it followed on screen and below any page row the tab
had missed, and drops the page's streaming row when a live segment has finalized that
text. When such a row shows an idle page was read before its turn, `refreshSlot`
also keeps the run state and the tab's own trailing reply.

**A failed open keeps what the pane showed.** When `switchSlot`'s read fails with
anything but a 404, the chat stays selected (`slotOpenFailed`) and the rows already
on screen, from the tab's cache and any live frame since, stay. They keep the
cache's paging cursor when the cache's marker describes them. Rows that only
ever arrived live get no cursor, and parking them leaves their head undescribed,
so a split or grid pane still fetches the older history. Only a pane with
nothing on it stays empty. A 404 still clears the
pane or restores the previous chat, because the chat is gone. An announced open
that failed raises the pane's `failed` notice keyed to that chat: it shows, with a
Retry that repeats the announced open, only while that chat is the active one, and
a `switchSlot` or `refreshSlot` load of that chat clears it.

**A click on a session changes the page once.** A click, Enter or Space on a row of
the sessions sidebar, and its source chip (`chat-sidebar/openRow.ts`), marks that row in the
click's own commit, whatever the gateway does. The page keeps the chat it shows until the
clicked one's rows are in the store, and then changes once: rows, title, message box, side
panel and address together. Rows the tab already holds come in the click's own commit. An
answer that takes longer than `HOLD_LIMIT_MS` (150 ms) gets the skeleton, so a slow gateway
never looks like a click nobody heard, and a failed read shows what a failed open shows.

`switchSlot` knows nothing of this: the store moves to the clicked chat at the click. The
page reads it through a store of its own (`store/viewHold.ts`, put in place by
`pages/chat/ViewHold.tsx` around `ChatPage`) that answers with the state from before the
click while it holds, so everything on the page shows one chat, and ending a hold at any
moment shows the page there would be without one. The sidebar reads the real store
(`LiveStore`), and so does `useAppStore()` wherever it is called, for a read at an event or
after an await. A second click takes the place of the first, and a click back on the chat on
screen ends the hold. Only a page that draws one chat holds: split view, a crew window, a
pop-out and an embedded page follow the click at once, as every other way to open a session
does (a tab, a shortcut, the palette, a notification, a link, the recents flyout).

What a person does before the page has changed (`pages/chat/viewHoldInput.ts`) ends the hold
first, so nothing acts on a chat that is not on screen:

- What was in the message box before the click stays the old chat's draft. What is typed,
  pasted or dropped after it goes to the clicked chat, whose message box has the caret once
  the page has changed.
- Enter, Escape, the person's own stop shortcut and a press on the chat or its side panel do
  nothing: Send, Steer, Stop, an approval or an answer aimed at the old chat reaches no chat.
  Dictation that ends by itself sends nothing and leaves its text in the box, and the
  push-to-talk key starts it for the clicked chat.
- A press on another session row is the next pick, and the hold stays for it.

What the page does by itself asks `useViewHold().held()` first. While it names a chat, the
page opens and closes no side panel (the Board, the Git panel): the panel's state is the
clicked chat's already. A cron note that arrives for the old chat stays unread, because its
row is not drawn.

**A closed chat answers the click at once.** Resuming a chat from Older Sessions, the
palette or a notification rebuilds it from its transcript, which can take seconds. From
the click until the answer the pane shows that chat's title over the skeleton every open
shows (`pages/chat/page/OpeningSession.tsx`, `selectOpeningSession` in `lifecycle.ts`), also
where no chat is open: the title then stands in the same title row (`titleRow` in
`ChatPage`, on a phone the top bar) as once the session is open. A chat with no title, and
one a notification opens, which does not know the title, is headed "Untitled session",
never its key.
The chat being left is still the active one to the store, so everything in the pane is
`inert` (`heldWhile`): the transcript, the docked composer with its draft, and the title
row's controls, on a phone the title's menu and the ⋯ menu in the top bar. Those controls
are drawn faint (`heldLook`), the title is not. Neither a click, a tap nor the
keyboard reaches the old chat through them, the shortcuts that act on the open chat do
nothing, dictation sends nothing, a file dropped on the pane attaches nothing
(`READ_ONLY_DROP`), and a session row cannot be put in as a reference. Nothing of the old
chat's composer shows either (`dockWhile`): not its draft, chips, cards or queued messages.
It stays mounted, so the draft is there again with its chat. On a phone the pick closes the
sessions drawer at the tap.

In its place stands the opening session's own message box (`OpeningMessageBox`), at the same
place and size, without the row of buttons. It takes the caret as the message box of any
chat a click opens does. What is typed or pasted there is that session's draft: it is in the
session's box once it opens, after a draft the session already had, and `restoreToComposer`
keeps it for the next pick when the open is refused or given up, or the page is reloaded
(`pagehide`). Nothing is sent from it.
The caret goes on to the message box the pane shows next. A word an input method is still
spelling keeps the pane as it is, also when the session has opened, until the word is in, the
box loses the caret or no key has come for `WORD_REST_MS` (2 s). A phone keyboard composes
every word and ends the last one only at the next key, so the end of the word alone could
keep the opened chat hidden for good. The letters typed so far go over with the box.

The title and the skeleton stay for as long as the answer takes, so a late one opens the
session the pane already names. The view goes back to the open chat when the resume is
refused, and it goes to whatever chat the user picks meanwhile. Picking the chat being
left counts too, from its row, its tab, its row's menu or the palette: `switchSlot.pending`
then drops the resume's claim on the view (`lastResumeRequestId`), and its answer only lists
the session. A click on that row therefore opens the chat and does not toggle the side panel
(`RowStatus.notShown`). Until the answer that row is not the marked one: the picked
session's row is, in Older Sessions or whichever list has one (`RowStatus.openingSlot`).
After a failed open the open chat's row is marked again.

**What nobody is looking at waits.** A chat's document list, which only badges file rows,
is read once the chat's rows have been painted (`transcriptPainted.ts`). The gateway
builds the Older Sessions list from every saved chat, so a pushed `history` refresh
re-reads it only while a pane shows it (`hooks/historyPaneOpen.ts`); opening the
pane reads it.

In a dev build `refreshSlot` and `warmSlotCache` count, per slot, each read and
each walk that fetched older pages (with the pages and the reason), readable in
devtools as `window.__kcSlotReads()` (`website/src/dev/slotReadCounts.ts`); a
production build records nothing.

`loadOlderMessages` stays in the facade. The chat host answers the hook's
older-page request with it (with `loadOlderHistory` while a window of old rows is
drawn); it reads the page before `slotOldestIndex` and lands
it only while the slot it was read for is still active. A switch, closing the
active chat, a `slot_clear` (`/clear`) for it, and a resume once the server accepts
it cancel the page in flight; a resume that then does not take the view costs one
re-requested page. A new chat leaves it running: the page is for another chat and
is dropped, and that chat is entered again only through a switch or a resume.
Both older-page thunks send the read ahead of the background re-reads at the read
gate (`asFrontRead`, `api/readGate.ts`) and give it one deadline,
`OLDER_PAGE_DEADLINE_MS` (`store/chat/paging.ts`), fixed when the page is asked for:
the wait for a free read and the request share it, and nothing moves it. A read that
has not answered by then fails like any refused page (the retry state, and a jump to
an older message ends with the load-failed notice), so a stalled connection or a line
that never moves cannot leave the page loading for good. A socket reconnect has the
transport send again every read still without an answer (`api/readResend.ts`), inside
the caller's own call, so a page cut off by a dropped connection can land after the
reconnect; the resent read keeps the page's deadline. A pane's own first page (`ChatPane`'s hydrate) goes out the same way, ahead and under the same deadline, and a miss shows the pane's history notice with its Retry; while it is out and live rows are already on screen, the earlier-messages bar shows busy above them. A BACKGROUND pane (a Bot DM on the Members page, a split pane) pages its OWN older history with the separate `loadOlderSlotMessages` thunk, which reads from that pane's own cursor (`slotPaneNextBefore`, written beside the page by `writeSlotPage`) and tracks its in-flight / failed state per slot in `slotPaneLoadingOlder` / `slotPaneOlderError`, so one pane's walk never blocks or reddens another's; `loadOlderMessages` walks only the active slot. Either thunk reaches a pane through the `earlier` model `ChatPane` hands `VirtualTranscript`, and supplying that model arms the automatic walk as well as the bar: `chat-core/transcript/useEarlierHistoryWalk.ts` polls the host's `onLoad` in under the main page's gates (the bar on screen, a real gesture on the scroller within `REAL_GESTURE_AUTH_MS` buying `OLDER_WALK_MAX_PAGES_PER_INPUT` pages (a wheel or touch move the pinned prompt card forwards to the transcript counts as one: on the main page through `transcriptPaging.ts` `noteReaderInput`, in a pane through the `noteReaderInput` that `useEarlierHistoryWalk` returns and `VirtualTranscriptHandle` exposes, which `ChatPane` passes to the card as `onReaderInput`), the scroller settled but the reader recently scrolling or gesturing, not bottom-followed, every mounted row measured, the no-gesture fill only for a transcript too short to scroll and within the same page budget). Those predicates and tunings are the ones `pages/chat/pagination.ts` exports and the page's `transcriptPaging.ts` reads, so a Bot DM pages back exactly as the main page does, and the bar remains the visible affordance, the control for a scroll method the walk cannot see, and the retry after a failed page. None of these owners filters rows by memory
mode, so a restricted transcript is cached and paged like any other.

### Warm task brief rows

A return-triggered task summary stores one hidden `notice` claim followed by
ordinary `assistant` rows. `warm_task_brief_claim` contains only the fingerprint and the ledger digest
and is suppressed by transcript renderers. Its `ts` also counts as owner
presence when the next return measures time away. The one result row (the
model-written brief, the fixed quiet line, or the fixed failure line) carries
normal Bot message roles and classes; older builds also wrote a deterministic
opener row (`warm_task_brief_preparing`), which still reads as a brief row. The
result row's `meta.brief` holds the validated, redacted fields (`status`,
`headline`, `asked`, `remaining`, `done`, `needs_you`, `next`, `extra`, `body`,
`asks` (each `what`, `why`, `options` of `label` and `consequence`,
`recommended`, `recommended_why`), `checked` (the facts the gateway read,
each `id`, `kind`, `label`, `values`, `source`, `read_at`), `lines` (the kept
typed lines, each `text`, `kind`, `facts`), an optional HTML `widget`, and the goal-scoped `progress`; an older row holds `asked`, `now`, `needs_you` and `next`) that the
transcript draws as a fixed card; its `content` is the same brief as plain
text, for export and any reader without the card.
Their metadata marks them only for fingerprint and model-input
exclusion. They remain ordinary visible chat messages but are excluded from
model replay, session-summary extraction, and their own task fingerprint. The
claim and generated messages follow ordinary transcript reset and
permanent-delete lifecycle.

### Card rows: change cards and guide offers

A change card (`propose_change`) or a guide offer (`guide_start`) is part of the
conversation, so it is a transcript row: `dashboard/chat_cards.py` appends ONE
`card` row to the proposing slot when the agent-half propose/start route accepts
it. A proposal identical to a card the same slot still has waiting (same kind, same
params, pending or applying and not expired) is refused with `409 duplicate_card`
naming the waiting card (`CardStore.open_duplicate`), and the store keeps its one
record. When that card is `pending`, the route appends its row again at the end of
the transcript (`chat_cards.record_change_shown_again`: same reference fields, no
crew-log entry) and the refusal says the card "is shown again at the end of the
chat"; every earlier row of that card then draws one "Shown again below" line, and
later status patches go to the newest row. An `applying` duplicate writes nothing.
A card that is pending or failed, with no step in flight, expires at once when
another card in its slot with the same kind and params applies, or a proposal with
them is answered `no_change` (`CardStore.expire_made`). The agent is not told: the
apply or the refusal already says the change is made. If that expiry cannot be
saved, the card waits as before.
The proposal is an MCP tool call of the running turn, so the row lands after
that call's `tool` row and before the turn's later text, and the turn-end refresh
keeps it there. The live frame is placed the same way client-side (ahead of the
open streaming row, like a tool row), and the "tools finished" scan that runs when
text resumes reads past it like a tool row.

The row's `meta.card` is a reference and nothing more: `surface` (`change` /
`guide`), the store `id`, the `slot`, `kind`, a redacted `title`, and the LAST
status the gateway recorded (`summary` on a finished change card; `actions` ids on
a guide). It never carries a parameter, an edited field or a typed value. When the
card or guide store publishes a new status for it, the row is patched in place by
`mid` and a `chat_message_update` frame carries the patch, so a finished card is
still drawn in its final state after the store prunes it. Each patch bumps
`meta.card.rev`, and the dashboard's slot-detail merge
(`preserveSettledUpsertRows`) keeps the copy with the higher revision, so a
snapshot taken before a patch cannot redraw the card's earlier status, whichever
way that status moved (a guide replay takes `completed` back to `offered`).
The same step writes the `card/*` / `guide/*` crew-log entries ([crew-log-core](crew-log-core.md) section 5,
"Cards and guides").

Three surfaces record a change already made, so they have no store
behind them and the row itself is the record. `self` is a Bot's own
`update_self` (see [mcp](../../architecture/mcp.md)). `lesson` is a lesson
`learn_add` wrote: one row per write that changed the store, carrying the redacted
`rule` and the write `status` (`inserted` / `enriched`), appended by
`chat_cards.record_lesson_saved` ([learn-cron-dashboard](learn-cron-dashboard.md),
"`learn_add` in the conversation"). `pinned` is a change to the chat's pinned memory:
a memory pinned or unpinned (`text` the memory's first characters), or one the chat is
told about once (`deleted`, `replaced`, `expired`), in `status`, appended
by the pin route and by a send ([memory-skills-hooks](memory-skills-hooks.md), "Pinned
memory"); the pins themselves live in the metadata line. None of these rows authorizes
anything.

`card` is in `history_projection.DISPLAY_ONLY_ROLES`: no model-bound reader
(provenance citations, consolidation, skill detection) carries it, and the other
model-bound readers already filter to conversation roles. The agent hears an outcome
only through the change-card results it already receives.

The dashboard draws the row through `cards/ConversationCard` (registered in
`pages/chat/transcriptRenderers`, so the single-chat page and every `ChatPane` share
it; the store-free SDK registry leaves the role undrawn). The LIVE card comes from
the card store's own read (`GET /api/cards/pending`, `card_update`) and the live
offer from the guide store's (`GuideContext`), and a row is only ever matched to a
card or guide of the slot drawing it: the transcript is agent-writable, so a row is
a placement, never an authority. A card the store no longer holds draws its recorded
status as a one-line result with no actions; an unfinished record the store has
forgotten reads as expired, once the store's first read has answered. A read that
FAILED is not an answer: the row shows the failure through `ErrorNotice` (no agent
hand-off, since the row sits beside the composer's unsent draft) and draws a
finished record's line beside it, but never calls an unfinished one expired. A collapsed
turn never folds a `card` row into its steps.

### The Sessions sidebar (frontend)

The dashboard's session list, `website/src/pages/ChatSidebar.tsx`, draws two
projections of this history. The live list shows the open slots. With the
Chat on a crew preview on and a crew group to show, it groups them per machine:
`Local` first, then one collapsible group per crew holding that crew's peer rows and
the local slots whose turns run there, under a badge read from the tunnel state. The
header says how many chats the group shows. Beside its toggle, one button names the
most urgent chat and counts the shown chats that wait on an approval, wait on an
answer, or are working, each chat once and in that order; it opens the group, then
that chat as a click on its row does. A disconnected crew keeps its last listed
rows, dimmed and without live state or header counts, until a reload. With no crew
group the list draws no group headers. The Older Sessions
pane shows the `fetchHistory` pages owned by `store/chat/lifecycle.ts`. Once its
search box holds `SEARCH_MIN_CHARS` characters it shows `search_sessions` results in
the server's order, federated across connected crews while one is connected. A row the search found by meaning (`match: "meaning"`, `chat-sidebar/search.ts` `isMeaningRow`) carries a "Related" chip (`RelatedLabel`) and shows its matched passage without a highlight, since the passage need not hold the query: as the snippet line of a live row in the search lane, and as a chip beside the title in the command palette's Sessions tab (`Result.badge`, the passage being the row's subtitle), and at the start of the passage line in the command bar's Search Sessions view (`CommandBarOverlaySlot`). An Older Sessions row keeps its two lines, so there the chip sits on the agent line after the agent name and the passage is in its tooltip. A local hit that a live tab here reads, by the slot's `history_key` or `linked_session_key` under any stem that transcript can occupy (`transcript_stems`) and never by the slot's name alone, shows "Open" where a row shows its date, so an open chat the Sessions list hides does not read as an older one, and activating it switches to that tab as a Sessions row does (`openHitSlot` in `ChatSidebar.tsx`). The cue reads the dashboard's live slots, so it follows a tab that opens or closes after the search answered. A hit with no such tab, one open only in a slot this dashboard does not hold or in one the chat page cannot show, shows its date and resumes like any other row, and a crew's row never carries the cue. While the meaning index is incomplete, both the search lane's header and the Older Sessions pane say "Meaning search is still indexing some sessions." when the reply's `semantic` is `{complete: false}` (`sessionSemanticCoverage`). Both lists order, group
and narrow rows only by what the person chose (sort, lane, filters, folders).
Neither list's ordering, grouping or filtering reads memory mode, so an incognito or
temporary session is listed, searched and filtered like any other (see
[A restricted transcript is kept](#a-restricted-transcript-is-kept-what-is-derived-from-it-is-not)).
The row reads memory mode only to draw its incognito or temporary glyph, and a
restricted session cannot be dropped into the composer as a reference.

Messages that name one session name an untitled one "Untitled session", never its
key: the could-not-delete sentence (`utils/historyDeleteRefusal.ts`) and the
auto-title error notice (`chat-sidebar/rename.ts`). A bulk "Delete all" refusal can
name several untitled sessions, so each named line keeps the key beside the label.
A session chip's tooltip (`utils/sessionRoster.ts`) names an untitled session
"Untitled session"; the chip's own text already shows the key. The chat page and a
Bot DM rebuild that roster on a language switch, so the label follows the
active language. The editable session
title in a split-view pane header and in the main chat header
(`pages/chat/SessionTitleControl.tsx`) shows and announces "Untitled session" for an
untitled session, and its rename editor opens empty, so neither the key nor the
label is saved as a name; rename, Auto-title and Undo still act on the key.
The same holds for the refused-fork notice (`hooks/useSessionActions.ts`,
`components/SessionGridView.tsx`, which also names the Fork button's tooltip), the
refused-close notice (`chat-sidebar/SearchDock.tsx`, from the title `store/chatSlice.ts`
records, or null for an untitled session), the moved-to-folder Undo bar
(`chat-sidebar/dnd/useSidebarDrag.ts`), the microphone-in-use notice and its jump
button (`components/chat-input/voice.ts`), and the OS notifications for a finished
turn and an approval request (`hooks/websocket/turnCompletion.ts`,
`hooks/websocket/chatStream.ts`); the jump and each notification's tag still use the key,
and a session missing from the slot list keeps its key, since its title is unknown.

An untitled session (no title, or a title equal to its key) reads "Untitled
session" in an Older Sessions row's text and hover title, in the session grid's
picker rows (`components/SessionGridView.tsx`) and in the Sessions page rows
(`pages/SessionsPage.tsx`), never its slot key. The same holds for the
palette's recent rows, live and older (`components/commandPalette/providers/recentsProvider.ts`),
and its session search rows (`components/commandPalette/providers/sessionsProvider.ts`).
All of them read `utils/sessionDisplayTitle.ts`. Only the shown label changes. Each surface's
search reads the same fields as before, a pick or click opens the key, and
resume, open and copy send the key with the same payload title as before. Session
search still ranks an untitled row that holds a message by its key, and its
highlights index the shown label; a never-used session (titled only by its key and
with no message, by the one test Older Sessions shares) is not a hit for any query, `title:`
included, and is left out of the word weights. Where nothing else on the row tells
untitled sessions apart, the key leads the row's second line, never its name. That is
the case for a session search hit with no body snippet, where the query is highlighted
instead.

The live session list follows the same rule: a sidebar row
(`chat-sidebar/SessionRow.tsx`) and its drag preview (`chat-sidebar/dnd/targets.tsx`)
read "Untitled session", and so does a session tab (`components/SessionTabStrip.tsx`).
A row or tab has no second line, so its hover title carries the key instead
(`Untitled session · <key>`); a Bot's own thread keeps the Bot's name.
The System → Sessions table names an untitled row "Untitled session" beside its
slot key (`pages/system/sessionRows.ts`), in place of the backend's
`New Session…` placeholder. A single-session message names it "Untitled session"
with no key: the could-not-open notice (`pages/chat/page/ChatPaneNotices.tsx`) and
the Memory tab's failed-consolidation line (`pages/overview/MemoryTab.tsx`).
Other on-screen names read "Untitled session" too: a pane's fork-of tag
(`components/ChatPane.tsx`) and an embedded tab (`components/EmbedTabStrip.tsx`),
whose hover titles keep the key;
the Prompts tab's "Send to…" rows after the agent name, with the key on a muted second
line (`pages/overview/PromptsTab.tsx`);
the computer-use view's session name (`hooks/useComputerUseFrame.ts`); and a
closed-session chip's name (`components/markdown/linkTargets.ts`), localized at
render from the raw row it caches. A session missing from the slot list has an
unknown title, so the fork-of tag and the embedded tab keep its key. Resuming a
closed session still sends its raw title, or its key when untitled, never the label.
A click on a closed-session chip checks the session again (`lib/openClosedSession.ts`)
before it resumes it. A pick the person makes while that check runs owns the pane:
a switch or open of theirs (the active session's too), a resume, a fork, a foreground create of theirs, a request made since that
opened, or a later chip click (`noLaterPick`, `pages/chat/page/sessionsDrawer.ts`).
The click then ends `superseded`: it resumes nothing and the chip shows no notice. A
background create is not a pick, and neither is a move the chat page makes on its
own: dropping a session its list lacks, its automatic switch or create, or a re-read
of the session on screen. The click then still opens. A `/chat?sid=<full key>` link
to a closed session (`shell/nav/openInAppPath.ts`) switches first and, on the
server's 404, checks and resumes the session the same way: `noLaterPick` counts from
its own switch, and a session the person asks for by a link or from another window
(`pick`) supersedes a check, the chip's included.
A Bot's thread on the Bots page offers the same chip
(`pages/members/MembersPageSidePanel.tsx`). Its click checks the session the same
way; once the check finds it, the click goes through the page's whole leave guard
(it asks about an unsaved draft or the bot-edit modal's edits, and refuses during a
write in flight), then resumes the session and opens the Chat page. A kept draft
resumes nothing, and a session gone or a failed check asks nothing. A later chip
click, another Bot, a session opened in the side panel or picked anywhere
(`noLaterPick`), another question asked on the page, or leaving the Bots page
supersedes a click that has not resumed yet.
The collapsed sidebar's session flyout (`pages/chat/SessionFlyout.tsx`), a row's
scroll stub (`chat-sidebar/rows.ts`) and the two cleanup lists
(`chat-sidebar/sessionCleanup.tsx`, `chat-sidebar/FolderCleanupPanel.tsx`) read
"Untitled session" as the row does, and so does the phone top bar
(`chat/page/MobileTopBar.tsx`), which the chat page hands the key. The rename box, a Bot
thread's tooltip, a dragged session reference, the command center node, the chat
page title, a short-name match and the chat, share and popout URL slugs also ask
`isUntitledSession`, and each keeps its own fallback: the rename box opens empty
and the URLs carry no slug. The browser tab title and the popout window title ask
it too: the main tab reads the panel alone (`Chat — <product>`, `shell/appShell.tsx`),
as with no session open, and a chat popout its generic `Session` label
(`pages/PopoutFrame.tsx`).

`ChatSidebar.tsx` is a facade over owners that each hold one responsibility. It
calls each owner hook where that block used to sit, so React runs the effects in
the same order as before. `ChatSidebar.ownerComposition.test.ts` pins that call
order, and pins that no owner imports the facade:

| Owner (`website/src/pages/chat-sidebar/`) | Owns |
|---|---|
| `sessionSources.ts` | the rendered row set (local tabs plus live peer rows, deduplicated by row identity, local wins), the crew groups, the peer-list error, and the federated Older Sessions search |
| `SessionRow.tsx` | one session row: its type scale, its ordered state resolver (the status line and the one marker leading it), the live per-slot state it subscribes to under `view.localKey`, its menus, and its click, keyboard and drag gestures |
| `compactTitleMarks.tsx`, `CrewRootSummaryLine.tsx` | title-only session cards (`compactSessionCards`, Settings > Chat > Sessions, off by default, per browser in `mc-chat-config`; any stored non-boolean reads as off): a card keeps only its title line and hides the agent line (whatever `showAgentNameOnCards` says), the status line, the linked-items count and the chips. After the title, never inside `[data-session-title]` (rename and the scroll peek read only the title, and every title starts at the same x), with the title keeping at least half its line in every state (the marks get the rest and are clipped at the line's end, the last first, a Conductor mode root's bolt and Paused before its attention mark), it keeps one labelled mark for a state that needs the person (an owed approval or question, a waiting loop, an interrupted turn in the full card's words, a blocked monitor, a collapsed conductor's hidden ask, an unread result), the live dot for live work (a goal loop, workflow run or monitor action too), the mute mark, the runs-elsewhere chip, a code channel's badge, fold and want, the popped-out, incognito or temporary, process-released and pinned marks with the full card's glyphs and words (`CompactSessionStateMarks`, drawn after every other mark, so on a short line they are the first cut), and on a Conductor mode root its bolt, Paused, the crew's needs-you count from the same `useCrewRootAttention` counts as the full card's line, but no counts while its crew read has failed: then, and only then, the card adds the full card's crew line under the title (`CrewRootSummaryLine` `failedOnly`), so the `ErrorNotice` and its Ask the agent hand-off show at rest, after the full card's own state word (`own`), so a crew member's approval wait still says Needs you; the line sits 8px down (`mt-2`) because the hover and focus actions' box (its padding and border, not only its buttons) reaches 8px under the title line, so its Ask the agent never sits under it, and the line wraps the notice under that word where both do not fit. While the row's hover or focus actions show, where it draws them as an absolute strip (not a peer, opens-elsewhere or phone-width row, whose title line keeps its width on hover), the title line ends before them, so no mark is drawn under them; the row is a size container (`@container/sessionrow`), and where its content box is under 192px (px, like the buttons it guards, so it does not move with the text-size tier) a pointer card's actions are More options alone (its menu still lists Fork and Close), so the line keeps clear of one button instead of three. While a guide step points at the open row's actions they show at rest too and its line keeps clear of them then as well: all three, or under 192px More options plus the Fork or Close the step points at, if any. History cards are unchanged. Also the full card's Conductor mode crew line (`CrewRootSummaryLine`) |
| `SessionSourceChips.tsx` | a row's pull-request and issue chips: the provider mark, the one status glyph a change chip shows (`chipStatusGlyph`), and the `+N` overflow that fetches the links the slots payload leaves out |
| `scope.ts` | the shell's interface: `ChatSidebarProps`, and `SidebarScope`, the one object of props, shell state, owner-hook results and confirming callbacks the shell builds after its last hook call and hands every render owner below |
| `laneRows.tsx` | how a lane draws its rows: `renderSessionRow` (each row behind its window stub, stamped in paint order and clamped at `SIDEBAR_DISPLACEMENT_WINDOW`), the dormant section and its hover hold, the Older Sessions hint that ends a lane, and the crew groups |
| `folderBlocks.tsx`, `SteadyPart.tsx` | the tree's folder blocks: the folder header row (drawn again only when a value it shows changed) and its hover cluster, the shared dropdown/context action renderer used by tree and board headers, the body with the pinned conductor card and the sorted and dormant rows, the hidden-folder reveal, and the folder-scoped create-failure notice |
| `listLanes.tsx`, `boardLane.tsx`, `columnDragFeedback.ts` | the conductor, flat and tree lanes, with the drag overlay and the chat-area drop targets the flat and tree lanes share (the open chat, or each Split View pane; the conductor lane has no drag and drop), and the tree lane's two orders for the ungrouped bucket (below the folders, filling the lane, or above them with a lane tail filling the space below; `dashboard.unfiled_sessions_above_folders`, see config.md "Unfiled sessions above folders"); the tag-column board with its column headers, filter popover, card drop, column folder blocks (and the same two orders for a column's unfiled cards) and unfile strip; and what a column reorder shows while a header grip is dragged: the whole column is the drag image, the dragged column dims, and the column under the pointer draws an accent bar on the side the dragged column takes on release (data attributes on the columns rather than shell state, because `dragover` repeats many times a second) |
| `SidebarHeader.tsx`, `SearchDock.tsx` | the header (list menu and split New button); the dock over the lanes: its field (the search row's lane toggle and sort and filter menu, with the filter and sort label tables; the lane toggle is the shared `IconButton`, which shows the button's name, what the next press does, as its hint after a short intent delay on hover, at once on keyboard focus, and never on a touch tap; it carries no native `title`, and its icon crossfades between lanes and takes no pointer events, so the hover target is the button itself) and its shelf (the active filter chips and the list-level notices) |
| `HistoryPane.tsx`, `folderModal.tsx` | the Older Sessions splitter, footer and pane; the one folder create / settings modal |
| `sessionCleanup.tsx`, `bulkModelSwitch.tsx`, `resumeAll.tsx` | the cleanup panel (`useSessionCleanup`: window, dry-run preview, whose rows note the scheduled jobs that report to each session (`reportingJobNames`, blocking nothing), archive write), the model switch panel (`useBulkModelSwitch`: pick, roster, skip-running, an effort level for the same switch (disabled until a model that uses effort is picked), the line naming the sessions already on the pick (on the model, or on the model and the effort while an effort is picked), switch write, a partial failure's notice, which names the failed sessions, with the Switch button reading as their retry while it would resend exactly that request, and, after a switch that skipped busy sessions or deferred an effort to the next start, one line per outcome naming its sessions, each session in one line only (a deferred session is not also listed as switched, and the already-on-the-pick line is hidden), plus one line under the busy one naming the busy sessions that are idle now, have no running or queued sub-agents, and that Switch would move without stopping a reply, with Cancel reading Close), and the Resume-all row the dock's shelf leads with (`useResumeAll`: the interrupted idle count read from the rows' own `interrupted` and `interrupted_stale` fields (a turn cut short over a week ago is left out), the one `POST /api/chat/slots/resume-all` write, which answers at once while the gateway runs the resumes, the confirmation above `RESUME_ALL_CONFIRM_ABOVE` sessions, the pending state until the run's `resume_all_done` frame, during which the sessions it counted read "Waiting to resume" on their own rows (`lib/resumeAllWaiting.ts`, read by `interruptedRowLabel.ts`), as do the rows the gateway sends with `resume_waiting` (held by its own resume run after a restart; a sign-in instruction wins over both), the outcome line it then shows for a few seconds; `renderResumeAllRow`) |
| `chrome.tsx` | the sidebar's shared drawing atoms, used by the row and the render owners: the open-in-tab click predicate, the open chat row's side-panel re-click (`reclickTogglesPanel` and `reclickDoubleClick`) and its tooltip (`reclickPanelTitle`, naming the live side-panel shortcut), all three re-exported from `lib/reclickPanelToggle.ts`, `DisclosureChevron` (the sidebar's one disclosure grammar), the folder and divider chrome (the pinned-section divider, the folder body geometry and the text-control classes), and `dateSegment`, the date-segment label the flat lane and the Older Sessions pane head their groups with |
| `CrewGroups.tsx` | the per-machine group chrome: the `Local` header, each crew group's header, badge, offline note and tunnel-error notice, and the collapsed-crew set |
| `rows.ts` | the row model: the one declaration of every filter dimension and what each consumer derives from it (`filteredSlots`, `listNarrowed`, the reveal registry), the status-chip predicates and badge counts, the one lane order, the drag freeze, the split of the filtered rows between the `Local` lanes and the crew groups (each crew group's rows, the folder hide applied), the flat lane, the tree's ungrouped rows and per-folder rows, the board's pool (local rows the folder filter does not conceal), the dormant split's gates, and each rendered row's `SessionRowView` and window |
| `rowStatus.ts` | the row-status store: the open session, the crew window, the crew-parent mark, Split View, whether the pane shows the open session (not after a failed open, nor while a closed session opens over it), the slot a closed session that opens will have (its row is the active one meanwhile), Settings › Chat › Side panel › **Click Active Session to Open and Close Side Panel** turned off (chat config `sidePanelReclick`, read once by `ChatSidebar`) and the unread keys, which each row selects its own answers from (`useRowStatus`: active, reclick, reclick held (that setting off: a plain click on the open row does nothing rather than re-fetching its transcript), crew parent, unread, and whether the row below is active, for its divider), and the narrow reads the body takes of it (`useRowStatusSelect`, `useActiveRowAmong`) |
| `search.ts` | the debounced backend session search, and the folder-name matches the search box adds |
| `rowIdentity.ts` | origin-qualified identity for live and history rows, and the peer test on local folder state for the owners that hold their own lists |
| `persistence.ts` | the browser-stored view preferences (lane, width, filters, fold sets, collapsed crews, pane height): every key except the four status-chip keys, which ride on `SESSION_FILTERS` in `filters.tsx`, and two keys declared beside their own logic (`mc-pinned-session-order` in `utils/pinnedSessionOrder.ts`, `kc-board-folder-collapsed:*` in `utils/boardFolderCollapse.ts`); the session sort is not among them, being gateway config (`dashboard.session_sort`, see `sessionSort.ts`); and the readers, defaults, validation and migrations of every key except the width and the pre-board width (`resize.ts`), the pane height (`history.ts`), and the status chips, the folders-shelved flag, the folders-unread-first flag (`mc-sidebar-folders-unread-first`) and the group-by-kind flag (`filters.tsx`); and the model filter's one key (`mc-session-model-filter`, its selection and direction) |
| `filters.tsx` | the status chips (`SESSION_FILTERS`; a chip's stored value is `'0'` off, `'1'` on, `'2'` on and paused, and each filter is paused on its own, and the active set and the paused set are one state object so a mutation cannot leave a pause with no chip; while Recent is paused its heartbeat stops, and while Unread is paused the unread auto-drain neither removes the chip nor records the count), the folder, tag and model filter state (with the reveal's folder un-hide), the Recent window, the local running, recent and unread sets, and the unread auto-drain |
| `lanes.ts`, `conductor.ts` | the lane preference, the lane actually drawn (`renderedLane`) and the lane cycle; the conductor lane's lineage availability (pushed `slot_patch`, no poll), population, lineage tree and open conductors |
| `folders.ts` | folder sort mode, the unfiled-sessions placement (`dashboard.unfiled_sessions_above_folders`: its read from the shared config, its optimistic toggle and save), visibility (including the pinned-folder subtree the filters step over), the subtree index and ancestor expansion, the filter-menu rows, the tree's root folders, and folder writes |
| `board.ts` | the tag-column board: columns, the column popover, column writes, lane seeding (it widens the sidebar through `resize.ts`), per-column collapse and membership |
| `stale.ts`, `pinnedOrder.ts`, `hoverHold.ts` | the dormant-session collapse state and exemptions, the manual pinned order, and the hover hold |
| `kindSections.tsx` | the filter menu's **Group by kind** view option (`mc-session-group-by-kind`, off by default): each row's kind (conductor mode: `crew_mode_root` or `crew_root`; From Bots: `agent_kind`/`surface` `member`, or opened by such a session up the local `parent.key` chain; Normal: the rest), the per-list split (pinned rows first, then conductor mode, Normal, From Bots, each in lane order; no headers in a list with one kind; off while a search ranks the list, and on the tag board), the section headers, the hover hold's section rank (a captured row is counted in the section it was last drawn in), and the roster it reads (`rowAgents`, kept across a session switch). While it applies in a list lane, the unpinned rows are no manual-order targets (`RowShell.manualReorderOff`: no drop target, no Alt+Arrow), as under a ranked search; the pinned band keeps its order. Applied by the tree root, folder bodies, their expanded sleeping rows, the flat lane and the conductor lane's top level |
| `manualOrder.ts` | the manual order of the unpinned rows (sort "Manual"): their places from each row's `manual_rank` (the latest queued gesture outranks them, as for the pinned order), the order drawn now (held, like the row model's drag freeze, from drag start to drop), the drop between two rows in any sort (switching the sort to Manual) and, under Manual, the Alt+Arrow move, the seed, move and clear writes to `POST /api/chat/manual-order` queued one at a time per store, and the "Sorted by hand" Undo offer, which shares the move-undo bar's slot |
| `rowAnimSettle.ts` | when the lane may start animating its rows: until the slot, folder and tag-column reads settle and the rows have painted once, rows mount with their layout projection but snap instead of springing and skip their slide-in, so the first load does not collapse and re-expand; no time cap, so a slow read is never cut off (the slot read counts as settled once any slot list has landed, `slotsGeneration`, which a socket connect does not reset); mirrored on the sidebar root as `data-row-anim` |
| `sessionSort.ts` | the session sort key: read from the gateway config (`dashboard.session_sort`, through `hooks/useSessionSortKey.ts`), written by the sort menu as an optimistic config save, and the one-time carry-over of the retired browser key `mc-session-sort` |
| `reveal.ts` | reveal-in-sidebar for a session or a folder |
| `FolderCleanupPanel.tsx` | the header menu's "Clean up empty folders" panel: a dry-run preview of every folder with no live session and no settings, then one Delete that sends the previewed ids back, which the server deletes only while still empty (re-checked inside the folder-store lock). Opened with a `root` from a folder's ⋮ menu (**Close sessions and delete…**) it covers that folder's tree: the preview also lists the sessions filed there, each with the live work its ✕ prompt would name (`closeBusyReasons`) and the scheduled jobs that report to it (`reportingJobNames`, a note that blocks nothing) and, on a conductor, how many open workers close with it (the server's `close-preview` count, `closeWorkerCount`, read again on confirm: when it changed, the panel shows the new count and closes nothing until confirmed again), and the confirm closes each through `deleteSlot` (the row ✕'s close), the open chat last, before sending the root-scoped delete; when the dry run's `root_kept` says the root stays, the panel says why under its title and its button reads **Close sessions**, and for a channel's folder that line also names **Delete folder** in the folder's menu as the way to remove it; Cancel is disabled while that runs. With `closeOnly` (the folder ⋮ menu's **Close all sessions** row, directly above **Delete folder**) it is the same session list and per-session close with no dry run and no folder delete, so every folder stays; the panel always opens, even when every session is idle, and says so when no session is open; the button reads **Close all sessions**, and when a session stays open the panel stays open and says some sessions stayed open (it does not name them); the list is the sessions the sidebar already shows, with no server read, so a session filed after the last sidebar load is not closed |
| `rename.ts`, `history.ts`, `resize.ts`, `tags.ts`, `models.ts`, `shortcuts.ts`, `create.ts` | row and folder rename, the Older Sessions pane state, the sidebar width (including the width saved while the board is open), the tag vocabulary, the model vocabulary (the models the sessions use, grouped by canonical key, with the include-or-exclude predicate), the chat-jump order, and session creation |
| `creators.ts`, `creatorFilterMenu.tsx`, `CreatorFilter.tsx` | the Shared Crew **Started by** filter: the vocabulary (You, People, Unattributed, with counts) and its predicate over each row's `attribution`; the filter menu section and the chip with its matching and hidden line; the remembered per-Crew selection, whether the section shows at all (`showsTeamAttribution`), and the capabilities, mode and People read notices at the top of the list (see shared-crew.md, Session list query) |
| `scrollPeek.ts`, `ScrollPeekLayer.tsx` | the scroll peek: which clipped titles in view to show in full while the lane is scrolled, its on / follow-the-rows / off lifecycle, the floating click-through layer that draws them over the rows (rows keep `sidebarWidth`) and its 120ms fade in and out (instant under reduced motion), and the `fullTitlesOnScroll` setting read |
| `dnd/` | collision geometry (`collision.ts`), drop targets and drag previews (`targets.tsx`), and the drag lifecycle with its folder writes and undo offers (`useSidebarDrag.ts`) |
| `folderConductor.ts`, `codeChannelCrew.ts`, `needsMeCard.ts`, `needsMeCardSetting.ts`, `searchHits.tsx`, `cardLines.ts`, `connectedChannelLinks.ts`, `unreadFolderFloat.ts`, `interruptedRowLabel.ts`, `stickyCollapse.ts`, `collapseFloor.ts` | the folder's derived conductor; a code channel's workers folded under its conductor; the needs-me hover card's data and its setting; a row's search snippet and the results line; the title and preview line counts, and whether a card shows its agent name (`showAgentNameOnCards`, on by default, any stored non-boolean reads as on; off drops the name and hides the separator the line's first remaining item opens with; the rest of that line (time, tags, channel and state marks) floats, at its own width, to the right of the title row while the title keeps at least half the row, else the title sits under it and the line keeps its row, and when the line is wider than the row its text items (creator, answered-by, tags, search folder) ellipsize first, then the participant chips drop whole from the end ("+N" first, at least one stays), so nothing is cut mid-glyph and the time stays whole unless the markers, one chip, the time and their gaps are wider than the row; a crewmate's thread and a crew root keep their line as is, and a row being renamed, a runs-elsewhere, Members-page, code-channel, conductor-lane or folder-conductor row, and a row showing its linked-items count keep that line on its own row, without the name, so their chips and controls keep their width and the hover actions stay clear of the count); the connected-channel marks; the unread-folders-first folder order; the interrupted row's label; and the folder collapse that keeps a pinned header and the lane's scroll floor in place |

Board folder headers open the same actions from right-click as from their ⋯
button. `boardLane.tsx` wraps only the header in a context-menu trigger, leaving
body session menus separate and disabling the trigger during that column's
inline rename. `folderBlocks.tsx` supplies both menu families: an optional
column id scopes Rename and private-chat creation to the clicked column and
omits the tree-only visibility and conductor actions. Both board menus keep
the shared offline guards and folder-delete confirmation.

**The row model and peer isolation.** A live peer row's raw key can be
byte-identical to a local slot's, and every piece of local sidebar state (folder,
pin and pinned rank, unread, running, recent, search rank, rename, reveal flash,
digit badge, popped-out window, sub-agent counts, the active slot) is indexed by
local key. `rows.ts` reads that state for the rows it builds only after its one
origin check, so a peer row never sorts into the pinned section, joins a local
folder, rides in on a local search rank, or carries a local status into its view.
The active row follows the same rule: a peer row is active only while the crew
window open over the pane names its own (crew, key) pair, and a local row only while
no crew window is open. The tag and status dimensions exempt a pinned local row, so
the pinned band stays on screen under them; the search and a folder hide still apply
to it, and a peer row is never exempt. A paused Pinned chip withdraws the status
dimension's row-pin exemption, so the other status chips narrow pinned rows too and
no longer bring up the band caption; the tag exemption and the folder-pin exemption stay.
The Unread, In progress and Recent chips (`OPEN_CHAT_CHIPS`) also pass the open local
chat (`LocalRowIndex.openKey`) until another chat is opened, because it can stop
matching them while it is open: opening it marks it read, its turn ends, or its last
turn leaves the Recent window. Pinned and Conductor mode do not; the search, a folder
hide, the status hides and the tag, model and creator filters still drop it; and the
chip counts still count only matches.
The divider under the pinned band is one line; it is drawn doubled only in the root
lanes while that caption shows, where it closes the band the caption labels.
Three reads outside the model still take the raw key: the conductor lane's collapsed
needs-you aggregate (unread, sub-agent approvals), the pinned-section divider
(`startsAutomaticSection` in `pinnedOrder.ts`) and the tree root's fresh/dormant
divider (`pinned.has(...)` on the last fresh root row in `listLanes.tsx`). The facade calls `buildSidebarRows` on every render
with the previous result. Each memoized output (the lists, the lane populations, the
order, the predicates, the reveal registry, the chip counts) keeps its identity while
the inputs it reads are unchanged, so an effect keyed on `filteredSlots` or
`laneOrder` re-runs only when that output can have changed; the result object, its
`lanes` container, `staleSplit` and `views` are fresh per build. Every closure the
model hands out is made from only the values it reads, so a reused output never keeps
an earlier build alive. `views(scene)` builds
each rendered copy's `SessionRowView` (per placement, because a multi-tag row renders
in several board columns), already masked for its origin: a peer view's local fields
hold what a row with no local state shows, its `localKey` is `''`, and only a peer
view carries `peerId` and `peerName`. The values every row shows alike (connection,
mode, touch layout, palette, tags, agents, the drag in flight) are one `RowShell`
object the shell rebuilds when any of them changes, held by reference in every view.
`windowOf(slot)` answers what the windowed stub needs (its title, and whether the row
must stay mounted); its dnd-kit clause compares the raw drag id with each row's raw
key, so a peer row whose key collides with the dragged local session also stays
mounted for the drag. `SessionRow` takes `{ view, actions }`: `actions` is one object
of callbacks the shell builds once, and the row's memo compares it by reference and
the view field by field (`sameRowView`, the conductor extras by value), so a row
re-renders only when something it draws changed. Rows still subscribe to their own
live state (status line, goal loop, queued sub-agents, workflow runs) slot-scoped,
under `view.localKey`.

What stays in `ChatSidebar.tsx`: every hook call (the owner hooks in `CALL_ORDER`
order, and the inline state, queries and memos between them), the row actions and
row shell the row memo compares, the crew-window open, the confirming callbacks
the render owners call (each asks through the in-app `askAppConfirm()` dialog,
never a browser-native `confirm()`), the scope it builds after its last hook call, and the
root region with its resize handle.

A session close (the row ✕, a session menu's Close, ⌘W / Ctrl+W, ⌥⇧W) asks through
`closeConfirmPrompt` (`lib/closeConfirmPrompt.ts`) when the setting "Confirm Before
Closing Session" is on, when the session has live work (`closeBusyReasons`), when
another person started it, when a conductor's close takes open workers, and when
scheduled jobs report to it; all but the first ask with the setting off (⌥⇧W skips
only the live-work check). A job reports
to a chat when the server puts its result there: only a script job's result goes
into the chat that owns it (`cron_exec._deliver_script_result`). So a job counts
when it is enabled, not `silent`, has a `script` and no `command` (a command runs
instead when both are set), and its `session_key` names that chat (folded as
the server folds it: the `dashboard:` prefix off and the persisted filename fold,
so a channel-born chat's `slack:<ts>` matches its `slack_<ts>` tab); a channel
or a pinned destination does not change that, since it is delivered as well. An
agent job's result goes to its own tab and the bell, and a command job's to the
bell, so neither asks.
That rule is `reportingJobNames`, read from the cached `['cron-jobs']` list, so a
close never waits on the network and, with no cached list, asks exactly as
before. The prompt names the first three jobs and counts the rest, and says that
while the chat is closed their results arrive as notifications, until it is
reopened. The history row's delete asks every time; when the session owns such
jobs its body adds a paragraph naming them and saying the delete releases them to
the Schedule page, where they keep running with no owning chat (the server clears
their owner, `sessions_parts/slot_teardown.py`). The render owners call no hooks: the factories
(`createLaneRows`, `createFolderBlocks`, `createListLanes`, `createBoardLane`) run
once per render after the scope is built, so the rows' paint ordinals (which
decide the projection window) and the enrolled order `RowOrderPulse` reads
belong to that render's pass. A displaced row does not re-render to slide:
`RowOrderPulse`, one hidden member of the rows' `LayoutGroup`, re-renders when the
enrolled order changes and so makes Framer measure the whole group. Source pins read the facade and its owners together: the list-shell, search
row and UI-location pins join the facade with the owner files; the switchSlot
call-site table, the hover-state rows and the restyle ratchet name each owner file;
`useInteractiveModels.test.ts` reads `bulkModelSwitch.tsx`; and
`hoverVariantPolicy.test.ts` reads the row shell's touch flag here.

**A chat switch.** The default export is a thin outer layer over the body
(`ChatSidebarBody`, memoized). The outer layer takes `activeSlot`, `unreadSlots`,
`canStageSessionRef` and `chatDropTarget`, the props a chat switch or the first open
changes (the first two from the real store, ahead of the page: `LiveSidebar` in
`pages/chat/page/SessionsSidebarChrome.tsx`), and keeps them out of the body's props: the first two in the row-status
store (the unread set keeps its identity while its members hold, because the chat
page hands a new array on every switch), the other two in contexts. A switch
therefore re-renders the rows whose highlight or divider changes and the window
wrapper that keeps the open row mounted, not the body. The body reads the open
session only where it changes the list's structure, each through a selector that
answers null for every other session: a row the Slack setting hides
(`crewModeView`), an aged unpinned row the dormant collapse would fold (and the
just-left entry it records), a code-channel worker that must not fold, the cleanup
panel while it is open, and a session drag (the drop zone's refusal; the drop
re-reads the store). An unread change still re-renders the body, since the Unread
chip, its count and the unread-first folder order depend on it.

**A slots frame.** Every event of a listed session ends in a frame that replaces the
session list, so the body renders on each one: its lists, counts and order come from
the whole list. Below the body only what the frame changed is drawn: a row with its
window stub (`LaneRow` in `laneRows.tsx`) when its own view differs, and a folder's
header row with its two menus when one of the values it shows differs (`SteadyPart`,
whose `reads` name them all). What one frame draws therefore does not grow with the
number of sessions (`ChatSidebar.rowMemo.test.tsx`). A header that is not drawn again
keeps the handlers of its last draw, so the folder actions in the scope forward to the
latest ones.

The chat page beside the list does not render for it. Of a session that is not open
the page reads what names, places and links it, and whether it waits on the person,
never its work: `samePageRows` in `pages/chat/page/pageEnvironment.ts` passes a list
on only when the open session's row moved or another row moved outside `WORK_FIELDS`,
so a field not named there counts. The lists that show every session's work (the
sidebar, the recents flyout, the embedded sessions list) read the store themselves
(`useListedRows`), and code in the page that needs another session's work does the
same. The page's close rule asks only whether a list came after a close hold retired,
so `useUrlSidCloseHolds` follows the list count no further than that list
(`ChatPage.otherRowWriteBodies.test.tsx`).

New sidebar code goes to the owner whose row above names its responsibility, not
to `ChatSidebar.tsx`: a new filter dimension is one entry in `rows.ts`, and a new
piece of local per-row state is read there, behind the origin check. A
responsibility no row names gets a new file under `pages/chat-sidebar/` that never
imports the facade, and a new owner hook is listed at its call position in
`CALL_ORDER` in `ChatSidebar.ownerComposition.test.ts`. A new browser-storage key
is declared in `persistence.ts` (the three keys named in its
row above are the exceptions), and a view type the owners share goes to
`types.ts`. A value a render owner needs from the shell is one more `SidebarScope`
member. The facade grows only in the code listed above as staying there.

## ConversationLog (`history.py` facade)

Per-thread JSONL files at `~/.kiro/crew/sessions/{safe_key}.jsonl`. First line is metadata, subsequent lines are messages with `role`, `content`, `ts`, `tools`, `source_thread`, `source_user`. A writer can also supply `cls` (presentation class) and `mid` — persisted as `meta.mid`, the same field shape the dashboard slot save writes, so a dual-write injector's durable copy carries the SAME delivery identity as its in-memory window copy and a bounded slot-detail read reconciles the two as one message instead of re-appending the injection. A writer may also pass `extra_meta` (`append` / `append_if_absent`), a dict of display fields merged into the row's `meta` — e.g. `{"turn_stats": …}` for the usage footer; the merge never overrides `mid` (`{**extra_meta, **{"mid": …}}`). The multi-row off-loop writer `append_rows_if_absent_off_loop` takes `row_meta`, a sequence aligned with its `rows` by index, applying each entry as that row's `extra_meta`. A row appended with neither `mid` nor a non-empty `extra_meta` carries no `meta` at all (the pre-id shape readers keep an id-less fallback for; existing transcripts are never migrated); supplying `extra_meta` alone writes a `meta` dict even without a `mid`.

**A row that is not UTF-8 costs only itself.** Kiro Crew's writers escape non-ASCII,
so a byte that is not UTF-8 comes from outside (an editor, a sync tool, a cut write).
Every reader that parses rows decodes with `errors="replace"`: the full read
(`_read_messages_locked` and its streamed form), `transcript_count.count_messages`, the
page index's `_message_record` and the tail read. A bad byte inside a JSON string reads as
U+FFFD; one that breaks the JSON makes the row skip like any malformed row. A multi-byte
sequence never holds `0x0A`, so all of them see the same rows and the same count.
Compaction (`rewrite_session`) and size rotation read the file the same way, and they
write U+FFFD back where each byte was, so before either replaces a file that is not all
UTF-8 it keeps the file's bytes, unchanged, in a synced owner-only copy in the chat's
attachments folder (`<stem>.attachments/transcript.undecodable-<stamp>`,
`history_rewrite.UNDECODABLE_COPY_INFIX`) and logs a warning naming the copy. That folder
already goes with the chat: a delete takes it all-or-nothing with the transcript, a move to
trash and a restore carry it, and Session Storage counts it; `/api/file-raw` serves only
image types from it; the copy is refused when that folder is a link. A rewrite that does
not land removes its copy. Both rewrites still refuse a file that is not all UTF-8 when
`get_metadata_status` finds no metadata record on line 0 (`_require_readable_metadata`:
unreadable, blank or a legacy row), since the line they write carries its `memory_mode`. A metadata-line write changes no row, so
when line 0 is a whole metadata record it rebuilds that line and appends the rows' bytes
unchanged (`history_projection._head_and_undecodable_rows`), `\r\n` ends included, and
keeps no copy; any other such file still raises, as before. The Files tab's
`read_file_change_messages` decodes a row the same way as the full read.
`clear_closed` carries such rows through the same way. The cross-chat recent context
(`recent_from_source`) still decodes a chat's first lines strictly and leaves out a chat
they do not decode for, so a damaged privacy line never reads as open. The startup channel transcript migration leaves both
files unmerged when either is not all UTF-8 or the orphan it would retire keeps such a
copy, because its merge rewrites and retires rows.

**Write-boundary redaction, and its one-way door.** Every row, whatever its `role`, is
scrubbed by `_redact_at_write_boundary` on its way into the transcript, so the rule lives
where the bytes are written rather than in any caller -- a conversation's dashboard tab and
its channel thread persist through different paths to the same file, and a new persister is
covered without being registered. A user row goes through the host's composed policy
(`redact_via_context`); on a host whose policy fails to compose it falls back to the
composed baseline pass (`security.redact`), so known credentials are still removed and the
text is kept.
Other roles always use the baseline pair. No row is ever withheld. The
dashboard slot save does not route through this
boundary at all -- it builds its rows in `chat_persistence` and writes them itself -- so a
row typed into the dashboard is still stored verbatim. One linked transcript therefore
holds user rows under two rules until that save routes through the boundary. Because a
window replay can meet either form, `append_if_absent` treats a raw or a redacted copy on
disk as the same row.

The redaction is NOT reversible: the original span is not retained, so a false positive
rewrites a user's own text at rest permanently and a later pattern fix cannot restore it.
That is the accepted cost of the sink-side rule.

**Why user and assistant rows use different redactors.** Only a user row goes through the
composed policy; assistant and system rows keep the baseline pair. The cost: when a companion-only pattern catches a credential the user typed, an
assistant row that echoes it back keeps it at rest, because the baseline pair does not know
that pattern. Credentials the baseline pair recognises are removed from both.

**Two copies bypass the boundary and are scrubbed where they are made.** A channel's
session title is derived from the first inbound message and stored in metadata, so each
transport scrubs it with the user-row rule, `_redact_at_write_boundary("user", ...)`,
before the 40-character cut. Discord, Telegram and the Slack mirror
project a turn into the live dashboard slot, which is not a `ConversationLog` write.

**Scrubbing user rows is cheap.** The pre-filter (`_might_contain_credential`) is flat on a long uniform run (0.32 ms at 32 kB)
and gates the quadratic `_CREDENTIAL_PATTERNS` alternation, so the boundary costs 2.4 ms there
and scales linearly. With user rows scrubbed, `test_history_consolidation_retry.py` and
`test_history_locking_remediation.py` pass in under nine seconds, the slowest test 2.9 s.

**Serve-time scrubbing was evaluated as the alternative, and rejected.** Storing the row
verbatim and scrubbing on the way out would keep the user's own words recoverable, the one
real advantage and the reason it was considered. Rejected on three grounds, all properties
of this file rather than preferences. First, the transcript at rest IS an egress: the JSONL
sits on the host, is carried by whatever backs that directory up, and is read by the search
index, so storing a credential verbatim defers the exposure instead of removing it, and the
threat this rule exists for is the copy that outlives the conversation. Second, it moves the
rule from a few writers to MANY more readers -- `read_messages`, `read_messages_chained`,
`recent`, `recent_with_provenance`, `search_sessions`, the snippet builders, the archive
endpoints -- which is the same "rule lives in each caller" weakness reviewers name against
the write side, relocated to the side with more callers. Third, the memos above
(`_folded_cache`, `_snippet_cache`, `_msg_cache`) are filled from the stored bytes and keyed
by mtime, so a read-side scrub is bypassed by any warm entry. The residual cost of the write
side is the irreversible false positive, which nothing undoes.

- Append-only for LLM cache efficiency
- Rotation at 10MB (keeps metadata + last 200 messages, atomic write), run by
  `ConversationLog.append` and by the dashboard whole-file save
  (`_save_slot_to_history`). Rotation moves the dropped lines to `archive/`.
  `read_messages_chained` does not stitch them back; `read_messages_chained_full`
  does, and slot detail pages into them by row offset (`history_archive_rows.py`).
  A save rotates only the rows ahead of its open window, at least 200 of them,
  and only rows memory consolidation has read (`last_consolidated`; a chat whose
  `memory_mode` is never consolidated has no such limit). While that limit holds
  rows back, it waits until a quarter of the rows ahead of the window are read,
  because each rotation rewrites the rows that stay. It lowers the marker by
  the rows that left. A save of a caller's own snapshot (a rewind, an edit) does
  not rotate; the next ordinary save does. Nor does a save that a turn or a
  request awaits (`save_slot_off_loop`), the shutdown save, or one while the slot's turn runs, since
  moving a long chat's prefix holds the transcript lock for seconds: it marks the
  slot `_rotation_owed`, and the periodic flush (every 5 s) rotates the file once
  no turn runs. The flush does the same for a clean tab whose unstamped file an
  append found over the cap (`ConversationLog.unstamped_tab_files`).
  A save's rotation that could not write stays owed, and the flush tries again no
  sooner than 5 minutes later (`ConversationLog.rotation_failed`). With
  `session.file_changes_keep_turns` on, a save's rotation leaves the oldest turn
  inside the limit that holds file copies, and every row after it, in the live
  file, unless those rows alone exceed the byte cap; a segment is never cut back
  to the limit. An append's rotation does not
  apply this.
  A full save writes `rows_before_window` (the rows ahead of its window) on the
  metadata line. While the tab is open, an append's rotation moves at most that
  many rows, so the window's rows stay in the live file, unless those rows alone
  exceed the byte cap. An open tab's file without the stamp waits for the tab's
  next full save; past twice the cap an append rotates it, leaving the newest
  1,000 rows (`_UNSTAMPED_KEEP_ROWS`). A tab closed for good (`closed`) has no window to write back, so
  an append rotates its file as any other, whatever its stamp.
  A rotation that fails after the append is logged and retried on the next
  append; it never fails the append, whose row is already durable, so a caller
  writing a turn's rows writes the rest. When the rewrite after the archive
  raises and the transcript is unchanged (same inode, size and mtime), the
  archive it just wrote is removed so a lasting fault adds no copy per append;
  a rewrite that replaced the file before failing keeps its archive. A
  `rotation_generation` that `int()` cannot read restarts at 1 rather than
  blocking the rotation.
- **Cache-fill staleness guard** — transcript memos use a cache identity of `(st_mtime_ns, st_ctime_ns, st_size, st_ino)` (`_cache_identity`), rather than mtime alone. That makes the normal atomic rewrite visible even when housekeeping restores its pre-write mtime via `_restore_mtime`; the replacement inode or changed ctime forces a miss. `st_size` catches an in-place append that lands on the same clock tick, which the timestamps alone miss on NTFS (coarse write clock, and Windows `st_ctime` is creation time); it cannot catch a same-length rewrite, which the generation below (this process) and the flock witness (another process) cover. A per-key invalidation **generation** still closes in-process fill races: `_invalidate_cache` bumps it BEFORE dropping entries, and each fill snapshots it before `stat` then re-checks it around publish via `_publish_if_current`, discarding a fill if it moved. `_meta_cache`, `_title_scan_cache`, `_has_messages_cache`, `_recent_cache`, `_folded_cache`, `_snippet_cache`, and `_msg_cache` record both identity and generation; `_folded_cache`/`_snippet_cache` serialize stat → read → store under `_file_lock`, while `_msg_cache`'s unlocked on-loop fallback additionally needs a cross-process flock-hold witness. The generation table is process-wide (class-level, keyed by transcript directory + sanitized stem), and invalidation covers each spelling of one session — logical key, sanitized `path.stem`, and canonical/legacy Slack aliases in both directions (`_cache_key_identities`).
- `recent(key)` — last 20 messages for context injection
- `recent_with_provenance(key)` — entries with source citations, newest first until it has enough and on into the rows a size rotation archived (`history_archive_tail.recent_cited`); an archived line that is surely not a cited row is passed over unparsed, and an archive that cannot be read ends the search with what was found. Never a display-only row (`DISPLAY_ONLY_ROLES`, the `notice` and `card` roles): notices are drawn for the reader, not conversation, and the consolidator's memory and skill-detection prompts skip them the same way while its offset still passes them (the Slack thread-parent row reaches a model only through its fenced block)
- `list_sessions(*, keys=None)` — lists all sessions with title (first user message or LLM-generated). Rows are ordered by `modified`. Each row's ISO `created` string is in UTC (`+00:00`), so a reader that sorts by its text orders rows by instant: the metadata `created_at` converted to UTC (a dashboard slot writes UTC, `metadata_now_iso` the host's offset, an older build a naive stamp read as host local time), or the file's `st_mtime` when there is none; a `created_at` that does not parse is listed as stored. Each returned session's meta dict also carries `folder_id` when present in the persisted metadata line, so sessions can be grouped by the folder they were filed in. It carries `pinned: true` for a pinned one, so the startup restore can tell an open chat from an older session when the line itself cannot be read. Given `keys`, it reads only those sessions' files (the app-ownership screen uses this). A whole-directory listing is memoized per directory, shared by every `ConversationLog` over it (`history_listing_memo`), keyed on the directory's `st_mtime_ns` and the process-wide write epoch (`_dir_write_epoch`), and served for at most `history_listing_memo.TTL_SECS` (2s) as fresh row copies. Every write through a log in this process moves the epoch, so it is seen at once; another process's write is seen within the TTL. A listing that was incomplete, raced an in-process write or raised while reading a metadata line or a head (a line that does not parse included) is not stored.
- `list_sessions_indexed()` (the listing index) — the rows `list_sessions()` returns, in the same order, as fresh copies a caller may decorate, answered from `SessionListingIndex` (`history_listing_index.py`). The index holds one row per transcript, each read by `listing_row`, within two bounds. `MAX_ROWS` (100,000) bounds the transcript count. `MAX_RETAINED_BYTES` (256 MiB) bounds the charges from `_retained_bytes`. Each charge includes the row's compact JSON (`json.dumps(row, default=str, separators=(",", ":"))`), CPython allocation bounds per JSON token, the full allocated size of each non-ASCII string, and `_ROW_OVERHEAD` (1,400 bytes) for the entry and its share of the index maps. The charge includes keys and values at every nesting depth. Each entry's charge is computed once, when the entry is made. A typical row is charged about 4.3 KB, so the byte budget binds first, at about 62,000 typical rows. The index keeps the charges as a running total, moved on every insert, replace and drop, so a call checks it with one comparison. Rows are never clamped: the index lists the scan's rows or none. A pass that counts more than `MAX_ROWS` transcripts drops every row before it reads one. A build or reconcile whose fresh rows alone pass the byte budget stops before its next read, and a call or reconcile that leaves the total over the budget drops every row. Either way the index logs one warning per index, and each call then returns `list_sessions()` itself; `listing_has_messages` answers from its stamp memo, and the build is tried again at most every `RECONCILE_SECS`. Removing a transcript drops its row on the call that re-reads it, and the stem leaves the order at the next names pass or reconcile. The first build starts from the rows the last run saved (see "The saved transcript heads"): it stats every transcript and opens the ones that changed. With no such file it reads every transcript and opens each one once: `listing_row` reads an untitled session's head (`_scan_head_lines`) from the handle it read the metadata line from, and reads the head by path only when the metadata came from `_meta_cache` or that open raised. The dashboard gateway builds it in the startup restore, whose recent-session pass (`restore_recent_sessions_async`) lists through it; a gateway with no dashboard builds it at boot through `warm_listing_index` (`SessionListingIndex.warm`). Either way the first later call finds the index built; see "Session search index writer" for when it runs. `warm` acquires the index lock without waiting and returns False when a call holds it, because that call builds the index or finds it built. A call that arrives during the boot build waits on the index lock, as it waits on any other pass, and then reads no transcript. `warm` asks its `should_stop` before every `_STOP_CHECK_EVERY` (256) transcripts. A build that stops or raises commits nothing: the rows, the build state and the journal replay position stay as they were, so the next call builds the index. `warm` logs one line with its outcome (built, not built, or superseded by a listing), the transcripts it indexed and its wall time. After a build, four signals keep the rows current. A write through any `ConversationLog` in this process calls `_invalidate_cache`, which records the sanitized stem in `_dir_bumped_stems` (per directory, stem to the write epoch of its latest bump, in bump order), and each call re-reads only the stems bumped since the last call. The call then drops every record that each index over the directory has replayed. `_BUMP_JOURNAL_MAX` (8,192 records, about 200 bytes each) caps the rest per directory: past it the oldest records go and `_dir_bump_floors` records the newest epoch dropped, and an index that had not replayed up to that epoch re-reads every transcript on its next call, so no write is lost. A bumped stem the index does not hold, whose file exists, makes the call re-read the directory's names, because only the directory order places a new row. Each call also stats the directory once. When its `(st_dev, st_ino, st_mtime_ns)` moved since the last names pass, or its mtime is less than `_DIR_STAMP_SETTLE_NS` (2 s) old by the wall clock, the call re-reads the directory's names before it answers. So a file created, removed or renamed with no journal record (the trash's move and restore, a slot or archive import, another process) shows on that call, and Delete all reads the same rows. The settle rule covers a change in the same timestamp tick as the stamp's read. A names pass reads only the files the index holds no row for. A change to a file's content with no journal record (another process's append, a file replaced under a listed name) is found by a stat reconcile: a call that finds the last one at least `RECONCILE_SECS` (5 s) old hands one to the maintenance pool and answers from the rows it holds. The reconcile stats every transcript outside the index lock, re-reads only files whose cache identity moved, and swaps the result in under the lock, keeping any row a call re-read meanwhile and the order of any names pass that ran meanwhile. Such a change therefore shows on the first call after the reconcile that follows it; the bound assumes calls keep arriving, which the dashboard's history refreshes provide, and the design assumes this gateway makes nearly every write to its home. A rebuild (after a lost journal record) never starts from the saved rows. A read that failed with an I/O error is retried on every call. A head the read cannot interpret, such as a JSON line that is not an object, keeps its row until the file's stamp or generation moves, and the scan does not memoize a listing that holds it. A `scandir` error other than a missing directory keeps the rows, the order and the memoized listing, and the next pass tries again; only a missing directory empties the index. The listing is the scan's dedup and sort over the rows, in the directory order of the last pass, memoized until a row or the order changes. `GET /api/sessions` reads it for every request without an app claim, and so do `DELETE /api/sessions` and `GET /api/sessions/clearable/count`, so the pane and its Delete all read one listing. The callers that read titles, folders, agents, keys or the search window read it too: `suggestions._build_context`, `session_storage._titles_by_stem`, `session_status._created_history_roster`, `chat_follow_default._closed_lines`, `chat_folders_records._folder_history_counts` (the sidebar's folder counts) and `archived_session_names_in_folders`, `chat_folder_suggest._folder_sample_titles`, `session_documents._collect_session_docs`, the Shared Crew People, session list and access reads (`routes_identity._catalog_rows`), the channel folder backfill (`channel_slots.backfill_channel_folder`), the channel resume picker and its title fallback (`session_resume.resolve_session_choices`), the startup recent-session restore (`restore_recent_sessions_async`), the Webex `/sessions` command (`transport_dispatch_commands._handle_sessions`), the channel slot reconcile (`channel_slots._reconcile_channel_slots_locked`, through `list_sessions_status`), and `SessionCatalogProjection.agent_usage`, `_search_titles` and `_search_parsed`. So does the start pass that learns the closed Crew Mode roots (`crew_mode_migration._closed_roots`), which takes only the candidates from it and reads each one's own line. Each of them sees another process's append to an existing transcript (or its metadata rewrite) only after the next reconcile, up to `RECONCILE_SECS` and only while calls keep arriving, where the scan saw it within `history_listing_memo.TTL_SECS`; files created or removed by anyone still show on the next call. An app-scoped listing keeps the direct scan, and so do `session_revive._consider` (it picks the newest stacked `dashboard_` file by mtime, which a stale mtime could get wrong), the synchronous recent-session restore (`restore_drivers._restore_recent_sessions_steps`, not used at boot), and the search index pass (`SessionCatalogProjection.backfill_index`): it runs in the index worker's own process, which writes no transcript, so every gateway append would reach its index only after a reconcile, up to two worker passes later. The MCP `list_sessions` tool reads the direct scan for the same reason: its tool-server process writes no transcript, so an index there would show a gateway append only on the listing after the reconcile that follows it.
- `history_listing_async.list_sessions_indexed(log)` — the awaitable form of `list_sessions_indexed()` for code on the event loop. It runs the call on the two-worker `mc-chatlist` pool (`chat_list_pool.py`), one call per log at a time, so a burst of listings on a cold index holds at most one pool worker and no default-executor worker (each `asyncio.to_thread` caller used to wait on the index lock on a default worker). A call that arrives while a listing runs joins the next one, which begins after the call, so a write the caller made just before it shows. Each caller gets its own row copies. A cancelled caller leaves the shared call running; a raising call raises to everyone who joined it. Sync callers keep the method. `run_on_listing_pool` runs an app-scoped listing's direct scan and ownership check there too.
- `list_sessions_current()` — `list_sessions_indexed()` after `SessionListingIndex.reconcile_now()`, for a long-lived reader in another process than the writers (an agent's MCP server). The reconcile stats every transcript and reads only those whose stamp moved, so another process's append, a new chat and a deleted one show on the next call while an unchanged transcript costs no read. A caller that comes while a reconcile runs waits for it, then runs its own unless one started after it came. The wait is capped at `RECONCILE_WAIT_SECS`; past it the call logs a warning and lists the rows it holds, which can miss a change made before the call. It counts as the periodic reconcile. Over `MAX_ROWS` or `MAX_RETAINED_BYTES` the index holds no rows and the call is `list_sessions()`, whose whole-listing memo can hide another process's append for up to `TTL_SECS`.
- **A silent transcript** (`history_patience.py`): a file whose `open`, or the first read after it, does not return, while the rest of the folder is fine. Nothing can interrupt that call, so the module keeps it to the one thread that asked. `asked(path)` goes around the open and the first read in `listing_row`, the head scan, `_read_metadata_state`, `_read_messages_locked`, the tail reads and `_row_index`. Once somebody has waited `SILENT_AFTER_S` (3 s) for a file, every other read of it is refused at once with `NoAnswer`, an `OSError`, so it reads as a file that cannot be read now; when the first read gets its answer the file is readable again. `until_answered` waits for that answer, until the file has been asked for `ANSWER_LIMIT_S` (15 s): the start does so for what one chat cannot come back without ("No file can hold the restore" below has all the limits). A `Reader` says which file a thread has in hand and how long it has waited, for whoever waits for that thread. `read_each` is for a pass that reads many transcripts under a lock every other reader waits for: the tab-chain index, the listing index (build, names pass, reconcile and re-read), the direct scan, the restore budget's lines and the choice of the recent chats. It reads on a helper thread, one hand-off for the whole pass, and goes on without a silent file, so the pass always ends. Three silent files in a row are the folder (`FolderNotAnswering`). A silent transcript is not listed, and the listing is reported incomplete. The tab-chain index leaves it out until it answers (its late answer drops the index, and a read of its own chat has an index without it built again), and a chain that the saved heads say holds it is refused, not read without it. Pinned by `test_history_patience.py`.
- **The saved transcript heads** (`history_listing_store.py`, `sessions/.index/heads.jsonl`): the listing index's rows and the tab ids, kept between two starts, so a start opens only the transcripts that changed. The file is a header line (`v`, `rules`, `n`) and one line per transcript: stem, cache identity (`mtime_ns`, `ctime_ns`, size, inode), the settled `has_messages`, `tab_id`, the row's memory charge and the row. One line per transcript, so neither side holds the GIL for the whole file. Two readers share one load per `ConversationLog` (`SavedHeads`). The listing index's first build passes the rows to `_stat_pass`, which keeps a row only while its transcript still has the saved identity, the test the reconcile uses; a changed or new transcript is read, and a deleted one gives no row. The first `_rebuild_tab_id_index` takes a tab id under the same test. That serves Older Sessions, the folder counts, the tab chains and the title half of search. Measured on a Mac with 2,500 chats: first listing 268 ms without the file and 21 ms with it, tab ids 277 ms and 35 ms.
  - **What the file is trusted for.** It sits beside the transcripts with their permissions (`0600`), so a writer able to forge an entry can rewrite that transcript's first line instead. A tab id decides whose rows are read together, so `chained_keys` joins a file only after its first line was read again in this process, a dashboard key must be a member of its own chain, and any mismatch rebuilds the index from the files. A saved id that hides a member leaves nothing to check there, so the derivation seam (`publication_hold`, `_settled_chain_hold`) and the fork's picture copy call `forget_saved_tab_ids` first: every tab id is then read from its transcript, once in the life of the log. Ownership, memory mode, deletes and permissions are decided from the transcript's own line, as before.
  - **What is never in it.** An incognito or temporary chat, and a transcript whose first line could not be read, whose mode is unknown: each is read from its file on every start. Nor the owner's name: the creator a legacy session lists is filled in on load (`attribution.with_owner_creator`), because that name is learned after a start.
  - **When it is dropped whole.** Another format, other row code (`rules` is the build's version and the newest mtime of the modules a row is built by), a count that does not add up, a line that does not have the shape `_entry_line` writes, a link or a pipe in its place, or more than `MAX_FILE_BYTES` (64 MiB). The start then reads the transcripts, as it does with no file. An older gateway ignores the file, and what it writes moves the identities.
  - **When it is written.** By the gateway only (`save_listing_index`): after the boot build, at shutdown (last in `save_all_slots_to_history`), and with a reconcile at most every `SAVE_SECS` (10 min). Nothing is written while the index is not built, when nothing changed since the file was read or written, or while a build holds the index lock for more than a second. An entry whose transcript is gone is left out.
  - **Deletes.** `delete_session` cuts the chat's line out in place (`forget`) after it unlinked the transcript, and `move_to_trash` does for every chat it moved, so the title leaves the disk with the chat; a file that cannot be cut is removed. A bulk clear removes the file before its first delete (`drop`), because each cut reads all of it; the next save writes the rows that are left. A save takes its rows and replaces the file under one lock with `forget`, so a delete is either not in those rows or cuts them afterwards.
- `indexed_has_messages(key)` — what the `user_only` listing and the `user_only` bulk clear ask first of an untitled row that `list_sessions_indexed` returned. It returns the index's settled answer for the row's stem with no `stat`, after the index replays this process's bumps, so it is as current as the indexed row: another process's append shows after the next reconcile, as the row's title does. It returns None when the index holds no settled answer, and the caller then asks `listing_has_messages`.
- `listing_identities()` — the index's cache identity for each listed transcript stem, with no `stat`, as current as the rows `list_sessions_indexed` last returned. It returns None when the index is not built, is due a rebuild, or is over a bound. The Artifacts session-docs display scan passes each row's identity to `read_file_change_messages`.
- `list_sessions_status()` — the `list_sessions_indexed()` rows plus whether the listing is complete, read from the same index (`SessionListingIndex.list_sessions_status`) and as current as those rows. Both answer as the direct scan (`SessionCatalogProjection.list_sessions_status`) answers. When the call could not read the directory (its names pass or build failed, or the index is not built) it returns no rows and False. When a listed transcript's last stat or read raised an I/O error other than a missing file, it returns the rows and False, and the index re-reads that file on every call. A missing directory lists complete and empty, and a file that vanished is dropped. Over a bound the answer is the direct scan's. The channel slot reconcile reads it on every pass (every `RECONCILE_INTERVAL_SECS`, 30 s, and whenever a channel transport asks it to surface a session) and holds every channel key while the listing is incomplete. The folder deletes that keep a folder holding closed chats (the empty-folder cleanup, an agent's `if_empty` delete and the person's delete of a folder inside a Bot's home) count them from it through `chat_folders_records.archived_folder_counts`, and delete nothing while the listing is incomplete. A pass therefore re-reads only the transcripts that changed, where the direct scan stats every transcript, and reads each head its caches miss, once a write in this process has moved the write epoch or `history_listing_memo.TTL_SECS` (2 s) has passed.
- `indexed_rows_for_stems(stems)` — the listing rows of the transcripts *stems* name, as `{canonical key: row copy}`, as current as `list_sessions_indexed`. It copies only the rows asked for, so a caller that needs a few rows (the Telemetry folder roll-up: the closed sessions its window names) costs the window, not every session. A stem is looked up by its canonical key, so a stacked `dashboard_` copy answers with the listing's one row for that conversation, and a stem with no transcript has no entry. Over an index bound it is the direct scan, filtered.
- `listing_has_messages(key)` — `has_messages` for an untitled listing row that did not come from the index, and for an indexed row that `indexed_has_messages` could not answer. It answers from the index row when that row's reads settled the answer: True when one of the first 21 lines of the head scan is not a metadata line (an unparseable line counts, as in `has_messages`) or a cached parse holds a message, False when the file ended within those lines. It replays this process's bumps first. Before it uses an index answer, it stats the transcript and requires the entry's cache identity to match. A stale index answer falls through to `_has_messages_cache`, so a direct append by another process is visible without an index refresh. Otherwise it reads `_has_messages_cache`, keyed on the file's cache identity and write generation, and a miss runs the locked `has_messages`. The memory-boundary gates (member store, session create, members roster, Slack thread parent, chat fork) keep the locked, uncached `has_messages`.
- `agent_usage()` — returns `{agent_name: (session_count, last_used_mtime)}`; built on `list_sessions_indexed()` (the same rows as `list_sessions()`) so it inherits canonical-session dedup + symlink-skip (counts per logical conversation). Used by `GET /api/agents` to order the roster most-used-first, degrading to config order on failure.
- The listing index takes the store's names from `platform_compat_dirs.read_directory`: a few
  kernel calls for the whole folder. `os.scandir` gives the interpreter lock away at every
  name, and a pass runs on every listing while a chat was saved within the last two seconds.
- A search reads the index in one step and stats each chat once. `SessionSearchIndex.shortlist`
  takes every stored row of the window and every needle's candidates from one snapshot, each
  as ONE value (`_sqlite_compat.rows_in_one_step`): the driver gives the interpreter lock away
  for each row it hands over, so a window read row by row waits one switch interval per chat
  while another thread computes. That read vouches for no row. `_index_shortlist` stats each
  transcript that has a row AFTER it, and uses the row only when it describes that stat
  (`IndexRow.describes`), so a chat that grew in between is scanned.
  `test/test_history_index_one_step_reads.py` pins both counts.
- `history_index.py` stores file freshness identities without truncation: signed-64-bit
  `st_dev`/`st_ino` values remain SQLite INTEGERs; wider values use prefixed decimal
  TEXT (`i:<value>`) to avoid INTEGER-affinity conversion to floating point. Sync,
  freshness checks, shortlist validation and snippet reads use the same encoding.
  Existing integer rows and schema version 2 remain compatible; unsigned Windows
  device IDs and 128-bit inode IDs do not require an index migration.
- `history_index.py` finds an FTS hit's entry through the index `session_entry_fts_rowid` (`_ENTRY_ROWID_INDEX_SQL`). `sync` builds it inside its own write transaction, never an open, since an open must not wait for the index worker's write lock; building it reads each entry once. It carries no version bump, so an older build opens the file as before. `_candidates_from` asks with an `IN` list, not a join: on a file that has no index yet it reads every entry once, where the join's plan could scan them all once per hit.
- `search_sessions(query, limit=50, *, keys=None, snippets=True, by_meaning=True, meaning_accept=None, folders=None, window=0, visible_only=False)` — case-insensitive, normalization-insensitive substring content search (see the fold bullet below) over the newest `session.search_scan_window` session JSONL files (default 2000, clamped 100..100000, read at each search through `configured_search_scan_window`: the config watcher's snapshot in the gateway, a file load in a process without one, the default when neither reads; `history._SEARCH_SCAN_WINDOW`, `None` unless a test or embedder sets it, overrides it). Stateless cron runs (`cron_service.identity.is_stateless_cron_run_key`: `cron:<job id>:<run id>`, one transcript per fire) take no window slot and are not counted, so a job firing every few minutes cannot push conversations out of the window. A run tagged `cron_run="tab"` (a `new_chat_per_run` run that opened its own chat tab, or the History copy of the rows a fresh job-tab reopen hides) is a conversation and is searched, and a persistent job's single `cron:<job id>` transcript is searched like a chat. `window=N` scores the N-th window past the newest one (W the scan window), after the `folders` and `title:` narrowing. Window N is sessions `N*W` to `(N+1)*W` of that list, so each window reads at most W transcripts, together they score each session once, and each window's scored set is the range its `start`, `searched` and `eligible` counts name. `visible_only=True`, which every caller that drops incognito and temporary rows passes (`search_chat_history`, the `exclude_incognito` arm of `GET /api/sessions/search`, the chat channel session picker), removes those sessions after the memo prune (which still sees the unscoped positional window) and before any window is cut: every window, window 0 included, is then a slice of the visible sessions, the counts count visible sessions only, and neither the rows nor the counts depend on how many private sessions there are. The title-only path applies the same filter before its result limit, so private title matches cannot displace an older visible match. Without it (the owner's dashboard search, which shows private rows; the federated owner search; the message search) every window is positional over all sessions, private ones included, and the counts count every session. A `keys` search (an app caller) has no older window: `window > 0` answers empty rows and no `scan` before any ownership check, since judging ownership past window 0 reads every transcript's owner marker. An older window reads its transcripts without the content index (`_index_shortlist`, which covers the newest window), so it is slower than the newest window; its full-fold or snippet-cache admissions may spend the one-shot ceiling warning when they reach the shared budget. An older window ranks by keyword only (the meaning leg covers the newest window), runs neither memo prune (`_prune_search_memos`, `_prune_content_memos`: both keep what the newest window holds), and shares a single flight only with a search of the same window; a bare `title:` query reads every title already, so its older windows are empty. The rows come back as `SearchRows` (`search_coverage.py`, re-exported by `history_search`), a list carrying `start` (the window index times W), `size` (W), `searched` (`start` plus W, capped at `eligible`) and `eligible` counts; `search_coverage` returns `(searched, eligible)` when sessions older than the window are left, and the surfaces that share the result say so: `GET /api/sessions/search` takes `window` (a non-negative integer, anything else reads as 0, capped at `SEARCH_WINDOW_INDEX_MAX`, the window ceiling over its floor) on all three arms and adds `scan: {start, searched, total}` (`search_scan`) when older sessions are left and for every older window, `GET /api/instances/search-sessions` adds `scan: {searched, total}` (this machine's newest window only; it takes no window), the Older Sessions pane shows **Search the next N older sessions** under the note (`pages/chat-sidebar/olderWindows.tsx`), which asks the local search for the next window and appends its rows below a "Sessions F to T" divider labelled from the reply's own `scan` (a reply whose `start` is not the window asked for fails instead), until every session was searched and an **Every session was searched** line takes the button's place, starting over on a new query or scope, after a successful clear of closed sessions, when the folder-scope digest changes, and when a reply reports fewer sessions than the one before it (sessions were deleted, so the appended windows are dropped and the newest window is searched again); the button shows only once the newest result answers the current query and scope, and stays busy until its request settles, a request a reset dropped included, `search_chat_history` takes `window` (local history only; with `crew` it refuses) and its note names the next window (`search_window_hint`), `search_chat_history` adds one line to its reply, empty or not, and the shared channel session picker adds it under its heading or empty-result message. A search restricted by `keys` alone reports no count, since counting a caller's sessions past the window would judge every transcript; one that is also `title:`-scoped counts the caller's visible title matches. `searched` is the window's end capped at `eligible`. Under `visible_only` both counts are over visible sessions alone, so a caller that hides private rows learns nothing about them from the note; the owner's counts include them, so a private session that pushes a visible one out of the newest window makes the note offer the next window. The federated endpoint marks its `scan` `scope: "local"`, and the pane then says the count is this machine's. `search_chat_history` asks the backend for up to the window's ceiling, so the window is read once per search, and passes `snippets=False`, since it builds the excerpt itself for only the rows it keeps; a row from such a search carries no `snippet` key. This is the ONE ranking shared by the dashboard history filter, the `search_chat_history` MCP tool, and Discord session resume. It reads each message's text after `redact` (`_iter_message_texts` through `search_shown_text.shown_text`, which keeps the digests of texts `redact` left unchanged in two generations of sets held to `CLEAN_MEMO_BYTES` (16 MiB), and up to 4,096 changed redacted forms totaling at most 8,388,608 characters, each at most 262,144 characters; longer forms are returned in full without being kept, so search still matches the redacted text shown in results; the memo is emptied when the loaded rule table, the owner's published redaction setting (flip count included) or the token-parameter URL prefixes the installed platform context exempts change, and a call the credential pass stands down for neither reads nor fills it), the text the results show, for the fold, the index (`_INDEX_VERSION` 6 rebuilds rows stored before, and `index_meta` keeps the loaded redaction rule digest, `history_index.loaded_rules_marker`, so rows stored under other rules are rebuilt too; the marker is written only when it differs, so opening a current index writes nothing and never waits on the index worker's write; the owner's redaction switch is not part of it, since the index worker process never sees it and this path does not read it), the snippets and the chunk store, and matches each title in its redacted form (`search_shown_text.shown_title`), the `title:` scope included. The query is parsed by `parse_search_query` into needles: non-CJK terms are required substrings (AND over the document); a spaceless-script run (Han ideographs + kana; NOT Hangul, since modern Korean is space-separated) gates on its individual characters (required, down-weighted) plus an adjacency floor — at least one of the run's character bigrams must hit somewhere, so a spaceless multi-word CJK query matches documents containing the words apart (each word is a bigram hit) while scatter-only character noise is excluded, and adjacency dominates the ranking; the floor is waived when the query's bigram set exceeds its cap (a partial set cannot prove no-adjacency-anywhere, so truncation only ever loosens). When a Chinese segmenter is registered (`register_cjk_segmenter`), a pure-Han run of 2..64 characters is split into dictionary words instead: each word is a required needle (`SearchNeedle.word`; a one-character word carries the lone-character weight), so words may sit apart but each word's own characters must be adjacent, and a run split into more than one word adds itself as a scoring-only `verbatim` needle. A required word of two or more characters that survives the token cap proves adjacency in every session the gate admits, so it turns the adjacency floor off: a kana run's bigrams beside it (`吉卜力 テスト`) do not gate. Rows sort by how many verbatim runs they hold before score, so a session holding the run as typed ranks above every session holding only its words, at any word frequency or age. A run holding kana, a run the split leaves as single characters, a run past the bounds (`CJK_SEGMENT_MAX_RUN_CHARS`, `CJK_SEGMENT_MAX_RUNS`) and every run of a query whose segmenter fails or is absent keep the character path above, which is exactly the parse without a dictionary. The dictionary is rjieba (the jieba-rs binding), held once per host: the gateway registers `history_words.segment_runs`, which loads it lazily on the first Chinese query (about 45 MB, 0.15 s), and an mcp-core process registers `mcp_tools.sessions.gateway_cjk_words`, which asks the gateway over `POST /api/search/segment` (strict internal: loopback or the gateway's unix socket plus the internal secret, re-checked by the handler) with a 2 s timeout. Answers are validated (the words must join back to the run) and memoized per run, and a failed call is not repeated for 60 s. A two-character word is looked up in the index's CJK-character column as an AND of its characters, a longer one in the trigram table; a short needle holding a kana punctuation or symbol mark (the middle dot U+30FB, U+309B, U+30A0) is not looked up at all, because `unicode61` has no token for it, and is left to the scoring pass. Each needle's content hits pass through BM25's term-frequency saturation (`k1` 5, `b` 0.75, each length counted with 1,024 characters added), so a long transcript repeating one word levels off instead of outscoring a session that holds a rarer word; `k1` sits above BM25's usual 1.2 so the recency boost cannot outweigh a decisively better content match. Each needle is then weighted by its BM25 idf over the visible sessions in the window, so a word few sessions hold counts for more than one most of them hold. The idf counts only needles whose presence the index answers exactly (`SessionSearchIndex.answers_presence_exactly`: not a digit-bounded number, not a two-character CJK word), from the index's postings for a session it vouches for and by counting for a scanned one, so it is the same on both paths; any other needle weighs `ln 2`, as if half the sessions held it. Incognito and temporary sessions are left out of the counts, so their contents cannot move anyone else's rows. Title hits carry the same idf, then the title boost; the phrase bonus is saturated the same way. The sum is multiplied by a bounded recency boost (×2.5 for a session modified now, decaying toward ×1 with a 30-day half-weight — never a penalty; sized so a year-old double mention loses to today's single mention while a decisively better old match still wins), and capped to `limit` results. `keys`, when given, drops every session outside it from the scan window before scoring (after the memo prune, which still sees the whole window, and after every session a fresh index row vouches for has its fold and snippet cache entries dropped, since scoring, snippets and the meaning route's literal check read the index for it), so the cap counts allowed sessions only; an app caller's `GET /api/sessions/search` passes the transcripts that app owns. `folders`, a `search_folder_scope.FolderScope`, keeps only the sessions filed in one of its folder ids, a session named by open tabs judged by every folder those tabs are filed in now (`live_folder_of`) rather than its transcript's `folder_id`; any matching live folder admits the session, and the live folders collectively replace its persisted placement. The scope is applied BEFORE the scan window is cut (after the memo prune, which still sees the unscoped window), so the window, `searched` and `eligible` count that folder's sessions alone and an old session in the folder is still scored. A session with no folder never matches a scoped search, and a scoped search neither prunes the content memos nor joins another's single flight. `GET /api/sessions/search?folder_id=<id>` expands the id to the folder and every folder under it (`chat_folders_records.chat_folder_subtree_ids`) on all three arms; an unknown or empty id answers no rows, never an unscoped search. The sidebar's "Search in this folder" sends it, and a scoped sidebar search is local only: `GET /api/instances/search-sessions` takes no folder, since a crew's folder ids name its own folders. A short ASCII term (one or two characters: `5`, `s3`; never CJK or other non-ASCII, and never a run of three or more characters, digits included — incidental substring frequency falls roughly 10x per extra character, so `4411` keeps raw frequency) carries `SearchNeedle.saturate_body`; a forge-reference needle is saturated when any of its spellings is such a term (`issue 5` gates on `#5`, `issues/5` and the bare `5`) and keeps raw frequency otherwise (`#4411`), and its CONTENT contribution is `log1p` of its hit count over `sqrt(1 + length / 1024)` instead of the BM25 factor: such a substring matches timestamps, account ids and commit hashes far more often than prose about the thing does, so unsaturated a long transcript's thousands of incidental digit hits out-score the session whose title IS the query (`"case 5"`). Saturating the normalized count keeps body-only matches in frequency order (a long substantive discussion still beats one stray mention in a short session). Its title hits carry the `ln 2` weight of a needle the index cannot count, and its place in the AND gate is unchanged. Exposed via `GET /api/sessions/search?q=<q>&limit=<n>` (min 2 chars); used by the dashboard history filter to find sessions by content (CR ids, error messages, file paths) rather than title alone. Returns the same meta dicts as `list_sessions()`, so each search hit likewise carries `folder_id` (when present), letting the sidebar group results by folder. A snippet of the dashboard's search starts and ends at a whole letter, never between a letter and its marks (`search_fold.letter_start`). Snippet builders (`_content_snippet`, mcp_core's `_extract_history_snippet`) derive their needles from the same parse via `snippet_needle_tiers` (phrase first, then whole terms/bigrams, lone CJK characters last) so match and excerpt cannot drift apart. A spelling the gate counts only outside a longer number (a forge reference's, `count_needle`'s digit boundary) anchors a snippet, and takes mcp_core's `<<<>>>` mark, only there too (`find_spelling`), so `pr 4411` never shows the `4411` inside `144110`; a bare `4411` still matches as a substring. A query with no dictionary words is one tier, and the first message holding any of its needles gives the snippet, except that its one- and two-character ASCII terms (the `saturate_body` needles: `is`, `at`, `s3`) form a last tier of their own when the query has a longer term, since such a substring sits inside so much incidental text (`is` in `this`) that an early message holding only it would take the snippet from the message about the query's real words; a query with words has three tiers (phrase and verbatim runs, then words of two or more characters and whole terms, then one-character words), plus that last tier of short ASCII terms; a forge reference counts as a term even when it is short (`#9`, `!5`: its spellings match only outside a longer number), except for its all-digit spelling (the `5` of `issue 5`), which waits with the short ASCII terms because it still sits in `5 minutes`, and its `owner/repo` slug, which only ranks, is a tier of its own after every term and before the short ASCII terms (so a `ci` inside `decided` does not beat the repository's name), so an early message that only names the repository never takes the snippet from a message that names a reference the query kept; and the snippet comes from the first message holding the best tier any message holds, so a lone character in an early message cannot take it from the phrase later on. The fold/snippet memos backing the search are keyed by the sanitized `path.stem` (from `list_sessions`' meta dicts) while writers invalidate under the logical session key; `_invalidate_cache`'s identity-wide pops are what connect the two spellings, so a housekeeping rewrite that restores the file's mtime still drops the memo and search stops matching text the transcript no longer contains. `search_chat_history` builds one log per call and, once its excerpts are built (or the ranking raises), empties that log's fold and snippet memos and parsed-row cache and closes the index and chunk store connections the search opened, because a log is a reference cycle that only a generation-2 collection frees.
- **With an edition's added redaction rules, an excerpt is cut from its whole message, read again, or withheld.** Matching, ranking and every store (the keyword index, the chunk store, the per-chat cache) use texts redacted under the core rules alone, whatever edition is installed. When the installed context's `CredentialPolicy` is not the default one (`search_shown_text.rules_added`), a stored row only says which message matched: the message is redacted whole under the core and the added rules (`installed_text`) and the excerpt is cut from that. Both orders of the two are computed, and a text on which they differ is withheld: one set of rules then took a label the other needs. A policy that runs the core rules itself gives one answer. The keyword excerpt streams the stored texts to the match, reads the transcript up to that place and requires the message there to have the core-redacted text that matched (`installed_snippet`), and the chat to have the creation time it was ranked with (`same_chat`, for the meaning excerpt too). Two paths cut nothing anew: they show the excerpt an install without added rules shows, or `[REDACTED]`. The meaning excerpt, whose message comes from its one read under the transcript lock and the privacy check, is withheld when the added rules change the whole message or the chunk alone (`meaning_snippet`). A hit of the search in one chat is withheld (`withhold_hits`) when they change the message or a string the hit shows or names, each taken whole: the display text, a file's name, a path, a widget's title, a label. A change is one from what the core rules alone show. The row is read again for this decision only, at the chain revision and row layout that gave the hit; one that cannot be read there withholds the hit. A withheld hit has its place, role and counts and no name, title, label, sender or thumbnail. The message search holds the message already. A message that is not there any more, a chat made anew under the same key, or rules that fail show as `[REDACTED]`. A title passes through the added rules as it stands. A search under added rules does not join one that is running (`search_sessions`), and a connected crew's title or excerpt over the length bound is withheld, not cut. So a change of the rules holds in the next search and needs no rebuild. Text at rest keeps the core redaction, and a query for a word only an added rule hides still finds the chat, whose excerpt then shows the start of the message. With no added rules nothing is read again. `search_chat_history` redacts the whole message before it cuts its excerpt on every install.
- `GET /api/sessions/search` rows carry `marks` beside `snippet` on the dashboard arm (not an app caller): the `[start, end]` spans of the snippet the query matched (`search_marks.mark_rows`, UTF-16 units, an empty list when none, so a page does not mark the typed words where the search declined to), found by the gate's own needles (`query_needles`: a leading `title:` term is not a content needle) in the search fold, so `--force`, two words that match apart, `strasse` against `Straße` and Chinese text matched by characters are marked. The ellipsis a cut snippet starts or ends with is never marked, and a digit-bounded spelling touching a cut edge is not judged and not marked. A row found by meaning has no `marks`. The sidebar (`sidebarSearchHits` keeps them per row; `SearchHitTail` draws them) and the command palette (`sessionsProvider`) draw them through `snippetIndices` and fall back to the typed query as one literal for a row with none (an older gateway, a peer's row).
- **One fold for every history-search surface.** `search_fold.fold_text` (a leaf module outside the search family, so `history_index` and `search_shown_text` can import it; `history_search` re-exports it) is NFKC, `str.casefold`, then NFKC again (`memory_v2`'s fold plus the closing pass, so folding a folded string changes nothing and a query parsed twice still matches), so `e` plus U+0301 matches `é`, `テ` plus U+3099 matches `デ`, and fullwidth or halfwidth forms match their plain ones, in either direction. The equivalence is symmetric: a bare `cafe` no longer matches text stored as `cafe` plus U+0301, which now folds to `café`, as it never matched the composed spelling. The stored fold (`history_index.fold_texts`, also the per-chat cache's `rows.body`) and every query-side fold (the needles `parse_search_query`, `split_title_scope` and the provider spellings produce; the title, row and message texts they are matched against) come from it, so folding one side alone would reopen the mismatch. Normalization changes lengths in both directions, so a folded offset is mapped back to the text through `search_fold.fold_clusters` (runs of source characters that fold on their own), never by adding per-character fold lengths: `_source_offset` and the agent snippet's `<<<match>>>` span both use it. The fold is persisted, so changing it bumps `history_index._INDEX_VERSION` (7) and `chat_search_cache.FORMAT_VERSION` (4, which also stores each user hit's sender stamps redacted); files of an older version are dropped and rebuilt on open.
- Restricted search re-judges `keys` membership under the transcript lock held through snippet extraction for each output row, dropping the row if membership changed or the lock timed out.
- `GET /api/sessions/search/messages?q=&agent=&role=&since=&limit=` (`dashboard/handlers/sessions_parts/message_search.py`) lists the matching MESSAGES across chats. It takes `search_sessions`' keyword ranking (the same `q` syntax, `SEARCH_MIN_CHARS` floor and app scope through `_AppOwnedKeys`, `snippets=False`, `by_meaning=False`, since it lists the messages that hold the query's own words, which a meaning row need not, the whole `search_candidate_cap` window, since its filters run after the ranking), keeps the sessions whose `agent` equals `agent` and whose `modified` is at or after `since` (epoch seconds; `since` also drops each hit whose `ts` is older), and reads each kept session's `read_messages_chained_full`, the slot-detail paging corpus. A tab chain is read whole, so its other keys are not listed again, and an app caller gets a row only when it owns every key of its chain (`chained_keys`), judged under one hold of the chain's transcript locks together with the read (`_read_chain`, as `app_scope._app_owned_messages` does for one key), and a chain that changed before the locks were held, or a lock timeout, skips the row. The ranking reads each chat's size-rotated archive head with its live file (`history_archive_text.iter_rotated_texts`), so a word that size rotation moved into the archive alone still ranks its chat and finds its message in the paging corpus. A leading `title:` term narrows the ranked chats only: hits are looked for with the rest of the query, and a query that is only a `title:` term, or whose rest holds only `-exclusions`, lists none (`message_query` gives it no needles). A message is a hit when its string `content`, after `redact` (the text its excerpt shows), passes the session search's own gate on its own (`needles_match_text`: every required term, the adjacency floor, no excluded term; `search_shown_text.shown_text` memoizes the redaction, so a message read again is not redacted again) and its role is in the `role` filter (`user`, `assistant`, or both when empty; tool and system rows never match). Each result is `{key, title, agent, modified, open?, hits, hit_count}`, at most `MAX_SESSIONS` of them; `hits` holds the first `MAX_HITS_PER_SESSION` as `{index, role, ts?, mid?, snippet, marks?}`: `marks` are the `[start, end]` spans of `snippet` the query matched, found by `search_marks.excerpt`: the gate's own needles (`SearchNeedle`, every spelling a forge reference carries, with its digit boundary) are looked for in the message text itself, in the search fold and mapped back to the source characters, one character either side of the excerpt's window, and the spans inside the window are carried through the whitespace collapse onto the excerpt, so `--force` and `-32603` (a hyphen is literal text unless a word or quote follows it), `strasse` against `Straße` and Chinese text matched by its characters and pairs are all marked, `pull/4411` is not marked inside `pull/44110`, and the ellipsis the excerpt adds never is; a spelling of one ASCII character is never marked; the offsets count UTF-16 code units, which is what the page slices, and the field is left out when nothing in the excerpt matches; `ts` and `mid` (the row's `meta.mid`) are what the chat deep link `?msg=`/`?mid=` resolves, and `index` addresses the paging corpus, and `hit_count` counts them all. Titles pass through `redact`, and each hit's whole message passes through it before the excerpt is cut, so a secret the excerpt's edge would split is still recognized. The reply's `agents` lists the Bots of every chat the ranking matched, before the filters, so a Bot whose chats rank below the listed rows can still be chosen. An unknown `role`, or a `since` that is not a non-negative finite number, answers 400 (`invalid_role`, `invalid_since`). The reply carries `scan` when the window cut the ranking short, as `GET /api/sessions/search` does. Like every `api_session*` history read it is an owner surface (`dashboard_owner_only`).
- The dashboard's **Search all chats** dialog (`website/src/components/globalChatSearch/`, opened with ⌘⇧F / Ctrl+Shift+F, shortcut id `search-all-chats`; the in-chat find's ⌘F / Ctrl+F handler in `useMessageSearch` and the file panel's in `useMarkdownPanelFind` ignore the chord when Shift is down, since macOS reports `e.key` as `f` for ⌘⇧F, and the shell's action stops the keydown's propagation, so a page's own window-level ⌘F listener (the File Explorer app's) never answers it as well, or the first item of the sidebar's sort and filter menu) is this route's reader. It lists the hits grouped by chat with the spans the gateway sent in `marks` marked, or the query's words when a gateway sent none (`highlightRanges`; a span the page cannot slice is skipped; an empty or too-short field shows the `hint_min` line in their place), filters by Bot (the reply's `agents`, kept across queries, plus the `agent`s seen in results), by speaker and by a date preset (`since` from today's midnight, 7 or 30 days back), shows a failed search or a failed open through `ErrorNotice` (its Ask-the-agent hand-off closes the dialog), and on Enter or click first asks the page on screen through `useGuardedLeave` (a page holding unsaved work keeps it, and nothing is resumed, unless the user agrees to leave), then resumes the chat through `resumeFromHistory` with `leaveSplit` (Split View is left, so the resumed chat is the one on screen) and, when that resume made the slot active, closes a crew window shown over it (`closeShownCrewWindow`: a window that covers a chat already active stays up, since it closes only on a switch) and files a `pendingMessageJump` (`website/src/lib/pendingMessageJump.ts`) naming the resumed slot, the hit's `ts` and `mid`. The shell mounts the dialog through `GlobalChatSearchHost`, which fetches its chunk on the first open through `lazyRetry` (so it stays out of the first load and its chunk budget, and a chunk that fails to load shows a Try Again notice on an opaque card while the dialog is open, closed by Escape since the dialog's own Escape handler is in the failed chunk, instead of reaching the root boundary) and keeps it mounted afterwards. The copy-failed notice and the spoken "Copied" sit in a polite live region between the filters and the scrolling list, so a copy on a hit far down the list is told where it can be seen. Each hit that has a `ts` also carries a **Copy link** button, a sibling of the option so it never nests inside it, that calls `copySessionLink` (`website/src/utils/shareUrl.ts`) with the chat's slot key (`linkSlotKey` in `website/src/utils/sessionKeys.ts`: the ranked row's transcript stem with its `dashboard_` prefix removed, and a persistent cron job's `cron_<job id>` named as its tab `cron-<job id>`, the inverse of the backend's `slot_transcript_key`, since `?sid=` names a slot) and title and the hit's `ts` and `mid`: the link the chat's own "Copy link to message" gives. A copy shows a check and a polite status line, a refused clipboard write an `ErrorNotice`, and a hit with no `ts` gets no button. A link naming a chat that is not open shows the closed-chat notice, whose Resume (`resumeClosedLink`, `pages/chat/resumeClosedLink.ts`) files the same `pendingMessageJump` from the link's `?msg=` and `?mid=`, kept at mount in the controller's `linkJumpRef` with the link's `?sid=` because `initialMsgRef` is cleared after 5 s, before the notice shows. The page stays mounted when the person follows another link, and the closed probe runs only for the mount-time `?sid=`, so the capture is used only when the closed transcript the notice named is the chat it names (compared through `linkSlotKey`, since a cron transcript reopens as its job's tab). The chat page's transcript jumps take it once that slot is active and its window belongs to it, through the pins' `handleJumpToPinnedMessage`, which scrolls to a loaded message, pages back to an older one, and marks it with the landing highlight (`landedTs`, the `msg-landed` ring and tint held for `LANDED_HIGHLIGHT_MS`, which every `link` jump, `?msg=` included, draws instead of the pins' brief `msg-highlight` flash). A target inside a turn's step fold opens that fold: `ChatPage` publishes the highlighted row's `ts` through `JumpRevealContext`, and `TurnBlock` opens a fold holding it, as it does for an in-chat search match, A turn that holds the target, folded or not, then ends the jump's turn-level settle poll (`claimScroll`, the controller's `cancelNavScroll`) and scrolls the row itself into view, so a target in a turn taller than the viewport is not left off screen; that row is never a `data-jump-target` inside message content (`data-message-body`), so a copy authored in a reply cannot take the landing. A split-view pane (and so a Crew Members DM thread) and the crew window publish their own quote jump's landed row through the same context (`useQuoteJump`'s `reveal`, around their `ChatMessageList`, which marks that row `data-jump-target` where it draws the ring); the pane's `claimScroll` ends its in-place glide (`usePinnedPrompt`'s `cancelJumpInPlace`), and the crew window's one `scrollIntoView` landing needs none. A reader's own scroll on the transcript (`attachUserScrollIntent`, through the context's `scrollerEl`) while that row scroll waits cancels it, so the jump never pulls them back. Every jump's mark and its expiry have one owner, `useJumpMark` (`pages/chat/page/jumpMark.ts`): a new mark clears the other kind and cancels the previous expiry, so an older jump's timer never clears a newer target. The Alt+↑ / Alt+↓ turn stepper flashes its landed prompt through the same owner (`markStep`), which also clears the landing highlight and the jump target, so the reveal context, keyed on the jump target alone and with a stable `scrollerEl`, never reruns an earlier hit's row scroll after a step. A mark carries the jumped-to message's `mid` with its `ts` (`jumpTarget`, the context's `mid`), and `isJumpTarget` marks, reveals and scrolls to only the row with that `mid`, so of several messages sharing one `ts` (an import keeps the supplied stamps) only the chosen one is marked; a jump to a message with no `mid` matches by `ts` alone. It also counts every mark (`jumpSeq`, carried in the context as `seq`), so a repeat jump to the row already marked, a second click on the same pin, reruns the fold reveal and the row scroll. A hit with no `ts` opens the chat without a jump.
- `GET /api/chat/slots/{slot}/history/search?q=&kind=&since=&until=&before=&limit=` (`dashboard/chat_history_search.py`) searches ONE open chat's transcript (`slot_history_key`) for its history search window. It walks the corpus slot detail pages back from the newest row (or from `before`, a previous reply's `next_before`) through `read_messages_chained_page`, `SCAN_PAGE_ROWS` rows per page read, and stops at `limit` hits (default `DEFAULT_HITS`, at most `MAX_HITS`), after `SCAN_BUDGET_ROWS` rows, at the first row, or at a page whose every dated row is older than `since`, since rows are written in time order; no request reads the whole transcript except for a page that reaches a rotated chat's archived rows (below). Only speech matches: a `user` or `assistant` row that `system_notices.is_speech_row` accepts (the backend twin of what a chat draws as a message), so a system notice, a say-nothing reply or a sub-agent completion envelope is never a hit. A superseded user steer is omitted when a later non-steer user row in the scanned range has the same text and its `supersededBy` id (or no id), mirroring `groupDisplayItems.supersededSuccessorIdx`; candidates carry across indexed pages, before date and kind filtering. When `before` or the scan window cuts off the successor, the old row remains visible, as it does in a bounded transcript view. `q` uses the session search's syntax, at least `SEARCH_MIN_CHARS`, and is gated by `needles_match_text` on the message's own text after `redact`, the redacted text the results show (URLs whole, so a number inside a link matches; a sent file's name and widget titles are matched redacted too) before the excerpt is cut from the readable form by `message_hits`; `kind=files` keeps a row with an attached file (`meta.files`, or `[attached_file N]` markers), `kind=images` one showing an image (an attached image file or a local inline image, `iter_local_refs`), `kind=links` one carrying a web link (`row_links`), `kind=videos` one with a video (an attached file, a sent file, or a local inline ref whose extension is in the upload boundary's `_ALLOWED_VIDEO_EXT`; such a ref is a video, never a picture), `kind=pdfs` one with a `.pdf` file or a sent file typed `application/pdf`, `kind=html` one with a `.html`/`.htm` file, a sent file typed `text/html`, or a link to a saved html artifact (`[name](/artifacts/<slug>)`, the form `mcp_core._artifact_ref_link` writes; `artifact_links` finds and classifies at most `MAX_ARTIFACT_LINKS` per row with linear `str.find` scans (`MAX_NAMES` caps only the names a hit lists), and `artifact_kinds` asks `ArtifactStore.kind_of` once per slug per request; the link label is the name in `html_names`; for an app caller an artifact counts only when `app_token_path_allowed` admits its token on `GET /api/artifacts/<slug>`, the same app-scope rule the auth middleware applies to the artifact routes, while the dashboard user sees all), and `kind=widgets` an assistant row with at least one `<mcwidget>` that `widget_parse.parse_widgets` finds (fence and code-span aware, so a widget quoted in code is not one), and `kind=pinned` a row this chat pinned (`Pinned`, over `chat_pins.slot_pins(state, slot, app)`, so an app caller counts only its own pins, as the pins list shows it). A widget's body is never searched or shown: the query matches the row's prose and its widget titles, and the excerpt is the prose, or the titles when there is none. A picture or video in a widget's body counts for `kind=images` / `kind=videos` only when the body is markdown (`widget_parse.is_markdown_widget_body`, the twin of the frontend's `isMarkdownWidgetBody`: text and no HTML element tag), which the chat draws as markdown; an HTML body is drawn in the widget's frame, so media it quotes is not the reply's. A `file_send` card (a `file` row whose JSON names a `filename`) is searched too, by its file name, which is also its excerpt, and its hit's `role` is `file`; a bot chat draws these cards as well (`crewmateBubbles.isCrewmateChatRow`), so its search finds them the same way. `since` / `until` are epoch seconds against the row's `ts`, `until` exclusive. With none of them the reply is empty. A parsed `q` with no searchable terms (including exclusions alone or a title-only query) also returns no hits, even with a filter; an absent or blank `q` keeps filter-only search. A cron tab's display floor hides the rows at or before it (`clip_to_floor`). The reply's `counts` gives, for every `kind` (`""` for all), how many of the rows this reply scanned match the query and dates with that kind, which depends on how far that reply walked, so the panel does not show it. `GET /api/chat/slots/{slot}/history/counts?q=&since=&until=` (same file) is the panel's count read: one walk over the whole chat (at most `COUNT_BUDGET_ROWS` rows, `complete: false` past it) with no `kind` and no hit list, answering `{counts, total, complete}` for every kind at once; its pages are not pinned to one revision (`pin_revision=False`), since rows are appended and a pinned walk that long would rarely finish in a busy chat. Both routes answer from the chat's search cache first (`dashboard/chat_history_cached.py` over `chat_search_cache.py`): one SQLite file per chat at `<sessions>/.search-cache/<_safe_key(key)>.db`, owner-only from creation (`mkdirs_owner_only`, `prepare_owner_only_sqlite`), WAL with `secure_delete` on. Its `rows` table holds one record per row the scan reads (`cache_entry`: each message, plus a user row kept only for its steer and successor ids), every text already redacted through `search_shown_text.shown_text` and made storable (`history_index.storable_text`: a lone surrogate becomes U+FFFD): the case-folded text a query matches (indexed by the `rows_fts` FTS5 table, `trigram` tokenizer, `detail=none` and `columnsize=0`, so it records only which rows hold each trigram), the excerpt source, the kinds as a bit mask, the time, `mid`/`ts` for pins, the linked artifacts and the part of the hit no query changes (`static_hit`), so search matches the redacted text shown in results. A cache is built only for a chat that was searched, never for every chat. The first search or count of a chat in the process (`ChatSearchCache.holds` is False, a file on disk or not) never waits for it: the paged scan answers with `indexing: true`, and only then is the build started (`start_build`), on one dedicated build thread, so builds run one at a time and never hold a default-executor thread; a request that arrives while it runs is answered the same way and starts no second build. The panel (`ChatHistorySearch.tsx`) reads the counts again 1 s, 2 s and 4 s after each reply that says `indexing`, at most three times, so the whole-chat counts show once the build is done without a new search. Between its `BUILD_PAGE_ROWS`-row committed pages the build waits, at most `SCAN_YIELD_SECS`, while any paged scan of the process runs (`scanning`), since both read and redact the chat and the scan has a person waiting. Once the process holds the chat's cache, a cache that matches the transcript's revision answers at once (`ChatSearchCache.current`, one probe off the build thread), so a search never queues behind another chat's build; a cache behind the transcript is caught up on the build thread, and a request waits at most `BUILD_WAIT_SECS` for that; a build or answer that fails (an unreadable file, a text SQLite cannot bind) falls back to the paged scan, never to an error. The cache is touched only from these routes, never on the message-write path. Each update probes the chain revision: the revision last reached answers at once; otherwise row 0, the oldest of the newest `VERIFY_ROWS` covered rows and every row the chat may still edit in place (`chat_search_cache.editable`: a reply with regenerated variants, which a variant switch rewrites however old it is, and a steer still `written` or `requeued`, which can turn `superseded`) are compared by content digest, changed rows among them are read again and new rows appended, and a changed row 0 or oldest window row, another chain of files, fewer rows (a rewind or a compaction), another format version or other loaded redaction rules (`history_index.loaded_rules_marker`) rebuild it; a size rotation moves no row of the corpus the cache indexes, so the update appends the rows written since. A query whose every required term has at least three characters is a trigram `MATCH` (each spelling's distinct trigrams ANDed, since `detail=none` refuses phrases) narrowed by an SQL substring test (`instr`) of each longer spelling; a term the lookup cannot decide alone (an exclusion, a digit-bounded number, a CJK adjacency floor) has each candidate confirmed with `needles_match_text`, and a query with a 1-2 character term reads the stored redacted text instead. Steer hiding, `since`/`until`, `before`, pins and the caller's artifact scope are applied per request, never stored. From the cache, `counts` cover the whole chat (one `SUM` per kind), the same for every tab, and both replies carry `complete: true`; `next_before` is the last hit's index when more hits remain. The paged scan stays the answer when the log has no sessions directory, SQLite has no FTS5, the build failed or is still running, or for a cron tab with a display floor. All cache files together stay under `DISK_CAP_BYTES`, least recently searched removed first (a search touches the file's mtime at most once every `TOUCH_EVERY_SECS`); a chat whose file alone passes the cap after any commit of a build or update (an appended page, re-read rows or the reset, all checked in one post-commit step) is removed and not built again in the process (`CacheTooLarge`), so its search stays the paged scan, and since `start_build` starts nothing for a chat the store refuses (`ChatSearchCache.too_large`), its replies carry no `indexing`; a chat's file and its sidecars are removed, its connection closed first, together with every cache whose stored chain of transcripts reads the removed one (a tab's later transcript holds its predecessors' rows) and every cache whose chain cannot be read (a file with no open connection is read through a read-only one, so the sweep writes no other cache and moves no mtime), when the chat is deleted (`delete_session`, which refuses the delete when an existing file cannot be removed; no build starts while the chat's delete is in flight, `delete_in_flight`) or moved to trash (`trash_reclaim._purge_search_index`, which refuses the move the same way; it drops the caches before it moves the files, and its drop, `drop(..., trashed=True)`, also keeps the chat's stems as trashed, so no build starts on a chain that reads one until the chat is restored from trash (`trash_restore` calls `chat_search_cache.untrash`) or the move leaves the session in place; the mark lives in the process's memory only, which a restart safely forgets because a moved transcript is outside the sessions directory), or when archive retention expires the chat's segments (`history_archive_text.remove_expired_segments`, which keeps the segments for the next sweep when an existing file cannot be removed: a cache built before a size rotation still holds the rows the rotation moved into them), or when the sweep puts a cut-off delete's staged segments back (`history_archive_text.finish_staged_archives`, which keeps the folder the same way). A cache file is written in place, so a drop first bumps the drop generation of every transcript it names and sweeps the files second, never waiting for a build; a build copies the generations of its own transcript and its chain when it starts, and after each commit and again before it marks the cache current, removes its own file and stops with `CacheDropped` when one of them changed. A rebuild unmarks the cache before its reset commit, and `ChatSearchCache.reading` reads a file only while it is marked current, checked under the file's lock, so a search that got in first finishes on the old table and one that comes later falls back to the paged scan: a rebuild never serves a partial table. Each hit is `{index, role, ts?, mid?, snippet, marks?, file_count?, link_count?, image_count?, images?, video_count?, video_names?, pdf_count?, pdf_names?, html_count?, html_names?, widget_count?, widget_titles?}`, `marks` being the spans of `snippet` the text query matched, as the message search names them (`with_snippet`; the history window's own text excerpt, so a page marks what the gate matched), the names and titles at most `MAX_NAMES` each, each cut to `MAX_LABEL_CHARS`, and redacted like excerpts: `index` addresses the corpus slot detail pages (`read_messages_chained_full`: each chain member's archived rows, then its live rows), so a row a size rotation moved to the archive is found at the index the chat shows it at: `archived_prefix.page_reader` hands search, counts, around and the cache build an `archived_prefix.CorpusPages` for every chat, which takes `archived_prefix.count` per revision of the live chain (so a cache build queued before a chat's first rotation still indexes its archived rows), reads the `limit=0` probe and a page wholly in the live rows from the live chain, moved up by that count, as slot detail places its bounded pages, and cuts any other page from one read of the whole corpus per revision (a rotation rewrites a live file, so it moves that revision; an archive that cannot be listed answers 503 `history_unreadable`), `file_count` counts attached files that are not pictures, and `images` names the first `MAX_THUMBS` pictures whose path `redact` leaves unchanged (a path holding a credential gets no thumbnail, since a redacted path names another file, but still counts in `image_count`) admitted by the shared `outbound_files.is_remote_destination` classifier and a local resolver: an attached file (`meta.files`, an `[attached_file N]` marker, a sent file's `path`) is a raw path and goes through `local_path`, which keeps its `#` and `?` as name characters, and an inline image ref is a markdown destination and goes through `local_destination`, which drops a query or fragment first. The resolvers return native absolute paths, including backslash UNC paths for approved Windows shares; protocol-relative URLs on POSIX and unapproved Windows shares stay excluded. The panel keeps its absolute-path check before drawing a thumbnail, so a URL in any spelling, `https:host/x.png` included, is never loaded as one. Excerpts and the text the query matches leave out attachment markers and local image markup (`readable_text`), which the hit carries as counts and thumbnails instead, and read as text, redacted first since shortening a URL drops the scheme a credential pattern keys on (`snippet_text`: a markdown link becomes its label, a URL longer than `URL_SNIPPET_MAX` becomes its host, table pipes and rules, headings and emphasis markers are dropped); excerpts pass through `redact`. Rows still only in the slot's unflushed window are not on disk yet and are not found. Every reply with hits carries `row_layout` (all but the early empty reply to no query and no filter, or to a query with no searchable terms, which reads no log and is always a first page): an opaque layout token from the chain's rotation generations (`row_layout`, a short sha256 hex of each `chained_keys` member's `(key, rotation_generation)`, the key alone when there is no chain, plus, for a rotated chat, its `rotate` segment names (`CorpusPages.archive_segments`), since a retention sweep that removes one moves every row after it), naming the row layout its `index` and `next_before` address; clients never parse it. The paged scan reads it right after its `limit=0` probe and before its first pinned page, so a write after it fails a pinned read and `_read_settled` runs the whole read again; a cache answer with hits wanted reads it after `search_cached` answers and then probes the chain again, and when that probe's revision is not the snapshot's (`chat_search_cache.Snapshot.revision`, the revision `current` matched or `update` reached) `cached_search` returns None and the paged scan answers. The panel's page param carries the previous page's `row_layout` with `before`; a continuation reply whose `row_layout` differs is kept as a marked page with no hits listed (never thrown, so no retry sees it), and the list restarts from the newest hit, at most once per query key while the panel stays open; a second mismatch for the same key ends the paging, the hits already listed staying (with none listed it says no recent message matches, never that none does), so each hit is listed once. `row_layout` follows `rotation_generation` only: a non-rewrite dashboard save that interleaves another writer's rows by time or folds a duplicate foreign copy (`dashboard/slot_persistence/transcript_merge.py`), the startup channel transcript merge inserting an orphan past its marker, and a rotation of a legacy file without a metadata line move rows and keep it; a regenerate and a new chain member appended at the end change it with no row moved (a harmless restart), and a chat at the byte budget with very large rows changes it on every append, rightly, since each append rotates and moves every offset. An unknown `kind`, a time that is not a non-negative finite number, or a negative `before`/`limit` answers 400 (`invalid_kind`, `invalid_time`, `invalid_query_params`).
  Search pins every page in one response to the initial probe's revision; a
  rotation between pages discards the partial hits and retries the whole search.
- `GET /api/chat/slots/{slot}/history/around?start=&end=` reads rows `[start, end)` of the same corpus, at most `MAX_AROUND_ROWS` (a wider range is cut from its start), through `_prepare_messages`, so the preview draws and redacts them as the slot detail read does. In a bot chat (`slot_ownership.is_member_thread`) only speech rows and `file_send` cards come back, the rows its own chat draws; `start` and `end` still name the raw range read, so the next read starts where this one stopped. `has_earlier` is false at the first row and at a cron tab's display floor. An optional `mid` anchors the first preview on the message rather than a saved row index: it checks the requested range, then at most `SCAN_BUDGET_ROWS` recent rows, and centres the returned range on the message's current index. Every read is pinned to the probe's transcript revision. When a write moves the revision during a read (`TranscriptRevisionChanged`), either route runs its whole read again from a fresh probe, at most `SNAPSHOT_ATTEMPTS` times in all (`_read_settled`), and only then answers `503 history_unreadable`. An id absent from that bounded lookup or hidden by the display floor answers `404 message_not_found`; omitting `mid` keeps index-based paging. Every reply with rows carries `row_layout`, the token `history/search` describes, read after the probe and before the first pinned page read. The preview keeps its first read's `row_layout`; a "Show earlier" / "Show later" reply with another one is not merged: the rows already shown stay and neither button is offered again for this open of the hit, until the hit is opened again. A first open of a hit with no `mid` still reads by its saved index. Both routes are per-slot routes, so the slot-ownership checkpoint admits an app caller only for a slot it owns, and neither is on the member-chat admitted list, so an agent's member token does not reach them.
- `GET /api/chat/slots/{slot}/history/prompts?limit=` (`dashboard/chat_history_prompts.py`) returns the chat's last `limit` user prompts (default `DEFAULT_PROMPTS`, at most `MAX_PROMPTS`), oldest first, as `{prompts: [{text, id?, pastes?}]}`. It walks the chat's live chain back from the newest row through `read_messages_chained_page`, one page per `SCAN_PAGE_ROWS`, and stops once it has the prompts, after `PROMPT_ABOVE_SCAN_ROWS` rows (the pinned-prompt banner's budget, logged at debug when it ends the walk), or at a cron tab's display floor. When it reads back to the live files' first row with `limit` or fewer prompts and size rotation archived older rows (`archived_prefix.count` is not 0), and whenever a later chain member rotated (`chain_mid_rotation`: its archived rows sit between live files), it walks again by the same rules over the corpus slot detail pages, read through the derivation seam (`derive_messages_chained_full_with_keys`), so ↑ also reaches the prompts the chat shows outside its live rows; a transcript the seam withholds or could not lock, or an archive that cannot be read, leaves the live rows' answer. Pages are not pinned to a revision, as `history/counts` reads them: rows are appended, so a write during the walk does not void it; a rotation can skew one reply. The read is still retried as `history/around` is (`_read_settled`) and answers `503 history_unreadable` on an unreadable transcript. User rows go through `_prepare_messages`, so `text` is the `content` the row shows; in a bot chat (`slot_ownership.is_member_thread`) only speech rows (`is_speech_row`) count. `id` is the one the composer's `metaId` gives the row (`sendId`, then `clientTs`, then `mid`, then `ts:` plus the row time; both sides read `test/fixtures/prompt_history_ids.json`), and consecutive identical prompts are one entry with the oldest row's id, as `promptHistoryFromMessages` collapses them. When the row budget ends the walk inside a run of identical prompts, the oldest entry's id can be newer than the one the composer gives that run. Same slot-ownership checkpoint as `history/search`, and not on the member-chat admitted list. Opening a chat does not read it. The first ↑ that recalls while a composer holds the chat starts the read (`useHeldPromptRecall`). An ↑ the loaded rows' prompts can answer lands at once; an ↑ that would walk past the oldest of them (`promptHistoryAtOldest`) is held while the read runs, with every ↑/↓ pressed meanwhile, and once the list that carries the reply is built they are taken in order, as on the full list, up to a key that would move the caret inside a multi-line prompt (`replayPromptHistory` tests each key at the caret the person left, or at the end of a prompt a step wrote). A read still out `HELD_RECALL_STALL_MS` (3 s) after the hold began ends it: the held keys step the loaded rows' prompts, and later keys step them at once. A change of the composer text (typing, a send) or a slot switch drops them, and the replay lands only in a focused, editable composer that still shows the text the ↑ was pressed on. Each list carries the count of its chat's reads that had settled when it was built (`promptHistoryReads`), so a composer never replays on a list built before the reply. The read runs whatever the browser's network state (`networkMode: 'always'`); the reply is kept while a composer holds the chat and dropped once none does (`gcTime: 0`), so the first ↑ that recalls after the next open reads it again. The composer's ↑/↓ list (`useSentPromptHistory`) merges it with the loaded rows' prompts (`withPromptTail`): it finds the oldest loaded prompt in the reply by id, else by text, and puts the entries older than it in front; when the reply does not hold it, the loaded rows already reach further and the list is theirs alone; with no prompt on a loaded row, the reply comes first and only the unlanded sends whose id it lacks follow. So ↑ reaches the last prompts behind a long agent run before any older page loads; a failed read leaves the list built from the loaded rows, and the next ↑ that recalls reads again and waits on that read as a first ↑ does (`promptHistoryFailed`). Because the ids match, a prompt whose row pages in later keeps its entry, and a recall cursor on it stays put. A `/clear` empties the cached reply for that chat while a composer holds it (`slot_clear` in `useWebSocket`); the transcript on disk keeps the cleared prompts, so the next read, on the first ↑ that recalls after a composer opens the chat again, offers them once more.
- The **chat history search** (`website/src/components/chatHistorySearch/ChatHistorySearch.tsx`) is these routes' reader, and it is the chat's find: ⌘F / Ctrl+F (`useMessageSearch`) opens it in place of the old loaded-rows find bar; with no chat open (`ChatPage`'s empty state) the shortcut is left to the browser. Both chats show it as an on-demand Search tab of their side panel, on desktop and on a phone, where the panel is the full-width overlay: the session chat as a leading tab of its panel (`ChatSidePanels`, `useChatHistorySearchTab`), and a bot chat's pane (`ChatPane` with `findInChat`) draws it (`ChatPaneHistorySearch`) into a Search tab of the Bots page side panel (`useCrewHistorySearchTab`), next to Dashboard, Sessions and Workspace. The tab is in the strip only while the search is open, and opening the panel any other way never shows it: hiding the panel ends the search, and the strip never persists a focus on the tab (`usePanelTabs`' `keepFocusIds`). ⌘F, the title or header menu's Search row and the panel's + menu Search row open the panel and focus the tab; ⌘F again focuses the field, and ⌘F in the focused field ends the search. The tab's close button, Cancel and Escape end it too. When it ends with its tab in front, a panel the search opened closes, a panel that was already open goes back to the tab in front before, and on a phone the overlay always closes. On a phone the Search tab is `bare` (`SidePanelLeadingTab`): while it is in front the overlay draws no tab strip and covers the chat's top bar too (`top-safe`, above it), so the search fills the screen with only its own field and Cancel; once it ends the overlay closes and the top bar is back. Opening a file, diff, folder, app or the Crew tab from the chat only switches tabs: the Search tab and its query stay until the person closes it, in both chats. Neither chat's search covers its transcript. The panel has a search field with a clear button and Cancel (Escape closes it too). With nothing typed it shows quick entries in a two-column grid: Date, Images, Files, Links, Videos, PDFs, HTML, Widgets and, in a session chat, Pinned (a bot chat pins nothing, so it has no Pinned). Date opens a one-month calendar (`MonthCalendar`, Monday first, future days disabled) that picks ONE day, sent as `since` local midnight and `until` the next one; a type lists every message of that type. With a query or an entry it lists hits under All / Images / Files / Links / Videos / PDFs / HTML / Widgets / Pinned tabs (`kind`; `pinned` is the messages this chat pinned, read from the pins store through `chat_pins.slot_pins`, the pins list's own app-ownership rule, matched by `mid` or, for a pin saved before rows had ids, by `message_ts`; with none it says how to pin one), with All pinned at the start and the rest in one row that scrolls sideways with no scrollbar, fades its clipped edges (`useScrollEdges`, `edge-fade-x`) and keeps the active tab in view by scrolling only that row (`scrollIntoView` would move its ancestors and clip the pinned All), each tab with its count from one `history/counts` read keyed by the chat, the query and the day, never the tab, so a tab switch reuses it and changes no count; every tab shows its number once the read answers, 0 included, unless the reply says `complete: false` (then no tab shows one), and a failed read draws a `minor` `ErrorNotice` above the list, and a reply for an older query lands under its own key, with the picked day as a chip that clears it (clearing it with nothing else set returns to the entries). Results are a `useInfiniteQuery` over `next_before`, newest first; while fewer than `AUTO_HITS` hits are listed it searches up to `AUTO_STEPS` steps on its own, then offers a "Search older messages" button. Each row's sender line has the speaker's name (You, or for a user row an app or teammate sent, the name `MessageByline` gives it from the hit's `meta` sender stamps `author`, `turnActor`, `appLabel`, redacted on read like every other emit path (`_redact_meta_for_role`); the bot's name in a bot chat, Agent (`role_agent`) in a session chat; a quote taken from the preview carries no author of its own, so its card names the speaker as a quote from the chat itself does) with the time on the right; in a bot chat the bot's messages also carry its 16px avatar (`CrewAvatar`) before the name, and no other row has an avatar, so every excerpt starts at the same left edge. The time (`hitTimeLabel`) is the time today, the weekday within six days and the date before that. Below the sender line come the excerpt with the query words in the accent colour, image thumbnails (`/api/file-raw`), a badge with its type's icon and name for each listed video, PDF, HTML file and widget (a video is an icon, never a player), and file and image counts; a sent file's hit is its card instead of an excerpt: its type's icon and its name. The list ends with its last row and no line after it. Choosing one opens `ChatHistoryPreview` in the panel's place, with a back button: rows from `history/around`, drawn read only by `ChatMessageList`, the hit centred in the preview's own scroller through `JumpRevealContext` and its bubble ringed with a 2px accent outline on the bubble's own edge, drawn inside it so nothing that clips the row cuts it (every reply's text there gets a user bubble's padding and radius, unfilled, so the ring looks the same and ringing moves nothing; a row with no bubble, such as a sent file's card, is ringed itself; no fill; the transcript's landing flash is turned off there, so the ring stays while the preview shows that hit), the query's matches filled the way the chat's find fills them (`SearchHighlightContext`, painted by `utils/domHighlight`), which also stay until another hit opens, the query changes or the panel closes, with buttons that read 20 more rows on either side (Show earlier only while `has_earlier`). When the steps it runs alone find nothing but older rows remain, the list says so (`no_recent_results`) and still offers "Search older messages". Its error notices hand off to the agent and close the panel, which holds only a search. The preview's rows carry the chat's own row actions: copy always, quote (`onQuoteMessage`, into this chat's composer, which the quote hook focuses on a desktop; the row's Quote then shows a check and "Quoted" for `DONE_FLASH_MS`, on every message row, and on a phone the search ends and the overlay closes so the composer with its quote is on screen) where the chat offers it, and fork (`ChatMessageList`'s `onForkMessage`, by `meta.mid`, the main chat's `handleFork`) in the session chat, which is the only one that forks. A failed fork closes the search so the page's existing action error is visible, including on a phone. The bot pane and session chat load the search component lazily when opened. Nothing the panel reads enters the chat's store. While the search is open its settled text query (`onQueryChange`; nothing at once when the field is cleared, and nothing once the search closes) is also marked in the chat's own transcript, through the same `SearchHighlightContext` the preview provides, with no current match, so the marks never scroll the transcript: `ChatPage` wraps `ChatTranscriptView` and `ChatPane` wraps its `ChatMessageList`. Where a transcript sits beside the search, each result row offers "Show in chat" (`onShowInChat`): a pointer-only chip on the sender line, shown on the row under the pointer or the keyboard and always on a screen with no hover, inside the row's option button, which keeps one accessible name; the keyboard reaches it with Shift+Enter on the row or in the field (`aria-keyshortcuts`), and the preview's header carries a real "Show in chat" button beside Back to results. A hit with neither `mid` nor `ts` offers none. In the session chat it is the pins' jump (`transcriptPins` `handleJumpToSearchHit`, origin `search`): a loaded hit is centred and flashed, one older than the loaded rows pages history in until it lands, with the loading spinner shown for the whole wait (in the pinned card, or with no card in the chat's title row, on a phone in the top bar after the title; the reader's own deliberate scroll ends the jump, as for every jump to a message), a miss says the message is no longer in the conversation (the share link's copy) and a failed page the retry copy; Split View draws no transcript, so it offers none. In a bot chat a held hit lands through the pane's quote jump (unfold, glide, 3 s ring), and one not held pages the pane's own older history in (`useSearchHitWalk`) until it arrives or the history ends. The search stays open after the jump, except on a phone, where it covers the chat and so ends, as a quote does.
  Removing the last effective query, type or day filter returns to the quick
  entries, including selecting All after opening Images, Files or Links alone.
- A query that starts with `title:` is scoped to session titles (`split_title_scope` in `history_search_query.py`). The prefix is case-insensitive and read only at the start of the query; its term is the next whitespace-delimited token (`title:parity`) or a double-quoted phrase (`title:"wave plan"`, closing quote optional while typing), and whitespace after the colon is skipped. An unquoted term must satisfy `needles_match_text` against the casefolded title, the same gate a plain search applies, so forge references and CJK terms behave as they do there; a quoted term must appear in the title as typed, whitespace collapsed. With nothing after the term, the search reads titles from `list_sessions` only: no index shortlist, fold or snippet, not held to the scan window, rows newest first with no snippet. Text after the term is an ordinary query ranked as above over a window of the newest scan-window count of sessions whose title matches, chosen from every session the scan window may hold, so never an untabbed stateless cron run (judging a title reads no transcript, so an older session the term alone finds is still searched when words follow it, and the cap still bounds the transcripts scored). A bare `title:` (or `title:""`) matches nothing. `keys` restricts both paths the same way. The sidebar, the command palette, `search_chat_history` and Discord resume all reach it through `search_sessions`, and `search_chat_history` builds its excerpt from the text after the term, as the dashboard snippet does; a federated peer running an older build reads the prefix as literal text.
- Two query operators are read before the parse (`split_query_operators` in `history_search_query.py`). A double-quoted phrase (`"tabs are not loading"`) is one required `quoted` needle: it must appear as typed inside one message or the title (the query's whitespace is collapsed, the transcript's is not, so a phrase broken across a line break does not match), so the FTS separator keeps it from spanning two messages, and it is placed ahead of the plain words so the token cap never drops it. Its snippet tier comes first, so the excerpt shows the phrase. A token starting with a single `-` followed by a quote, or by a word that starts with a letter and is not a one- or two-character ASCII term (`-vinod`, `-日本`, `-"dry run"`), is an `excluded` needle: it carries no weight, never gates the index shortlist, never anchors a snippet, and a session whose title or content holds it is left out, in the scan and the indexed path alike and in `needles_match_text`. `--force`, a lone `-`, a negative number such as `-32603` and a short command flag such as `-k` or `-rf` stay literal text, since excluding one or two letters would drop nearly every session; a longer flag (`-name`) excludes, and quoting it (`"-name"`) searches for it as text, a quote opens a phrase only at the start of a token, and a quote with no closing partner is dropped so a half-typed phrase searches its words, and a half-typed `-"phrase` excludes what is typed so far. A query left with only exclusions matches nothing. A query with no operator parses as a plain query. The `title:` scope is split off first, so its own quoted term keeps its meaning and the operators apply to the text after it. When that text holds only exclusions (`title:deploy -vinod`), the title matches are kept, held to the scan window, newest first and without a snippet, minus any whose title or content holds an excluded term. A quoted phrase replaces an unquoted term only when the two match the same way, so `"#4411" issue 4411` keeps the reference needle that rejects `#44110`.
  A phrase or exclusion ends a run of plain words, so a reference word and a number on opposite sides of one are not read as a reference.
- `needles_match_text(needles, folded_text)` — the single-string form of `search_sessions`' match gate (required needles as substrings + the CJK adjacency floor), for callers filtering one text field; Discord session resume's zero-hit title fallback uses it so title matching cannot grow a second spelling of tokenization.
- **Session search has a labelled recall set.** `kirocrew bench session-recall` writes a frozen golden set (`src/kiro_crew/eval/bench/data/session_golden_v1.json`: 40 synthetic conversations, 56 queries, each labelled with the conversations it looks for) into a throwaway session directory, searches it with `search_sessions`, and reports recall@1, recall@10 and MRR@10 per query class: `literal` (an identifier or phrase copied from the conversation), `paraphrase` (English, no content word shared with it), `paraphrase_cjk` (Chinese), `short` (one or two words), `identifier_plus_description`, and `no_answer` (a topic the set never discusses, reported as how many queries returned rows). Each file is dated `age_days` before the run starts, because the recency boost reads the clock at search time, so a run gives the same ranking whatever the date. The run registers `history_words.segment_runs`, as the gateway does, and the header says whether the dictionary loaded; it refuses a set larger than the scan window, since an unscanned conversation would score as a ranking miss, and a set holding an id search's listing leaves out whatever the window (a stateless cron run's name, or the older of two ids that stacked `dashboard_` prefixes fold onto one conversation), naming each such id with its cause, and the window too when it is smaller than the set, since renamed ids join the listing. Every transcript's metadata title is one space, so a query matches a session's content, never its id or a word of the harness's own. The labels were checked blind: two annotators on different model families labelled all 56 queries from a packet with conversation ids masked, query order shuffled and classes withheld, and both matched the file on all 56. Both annotators were language models, so a shared blind spot reads as agreement. The paraphrase check compares whole words, and three paraphrase queries share a word stem with their conversation. Measured on today's ranking: `literal` 1.000 and `short` 0.750 at recall@1; `paraphrase`, `paraphrase_cjk` and `identifier_plus_description` 0.000 at recall@10; no `no_answer` query returns a row. With `--meaning` and the bundled `qwen3-embedding-0.6b` (160 chunks), all answerable queries score R@1 0.860 on the vector leg and 0.880 routed; `literal` scores 0.875 routed against 1.000 by keyword, because `#2817` is shorter than `SEMANTIC_LITERAL_MIN_CHARS` and takes the vector ranking.
- **The session chunk store** (`history_vectors.SessionVectorStore`, `sessions/.index/session_vectors.db`) is phase 2 of `rfc-session-semantic-search`, behind `session.semantic_search` (default off); search reads its vectors through the meaning leg below. While the flag is on, the session index worker (`history_index_worker._ChunkPass`) runs `history_vectors_index.backfill_chunks` after each keyword pass, over the same search window, the same file-identity freshness and the same `_INDEX_QUIET_WINDOW_SECS` quiet rule as `backfill_index`, and drops sessions that leave the window. With the flag off or no usable model, the pass still prunes a store that exists: it retries an owed WAL truncate and drops private and departed sessions and sessions whose first line cannot be read (the listing reads those as persistent), and only chunking is skipped; with no store file it creates none. A session whose listing marks it incognito or temporary is dropped before the quiet window applies, so making a session private removes its rows on the next pass. Every other session is read under `_locked(key)` and through `_withhold_if_restricted`, so one that is private or whose privacy cannot be read is never chunked and loses any rows it had; an unreadable one counts as remaining, except one whose first line is damaged (not UTF-8 or not JSON): no read fixes that, so it is withheld and the worker does not wait on it. A session whose chunking raises is logged and retried, and the pass goes on. `history_chunks.chunk_messages` replaces lone surrogates with U+FFFD and cuts each message (a chunk never spans two; only user and assistant rows are cut, `CHUNK_ROLES`, in the live file and the `rotate` archive alike, so no meaning excerpt can come from a tool or system row; `message_index` is the message's position among those `_iter_message_texts(key, roles=CHUNK_ROLES)` yields) at most 300 tokens of the active embedding model's tokenizer, loaded vocabulary-only in the worker (no weights) from a path that passes the embedder's gates (with `memory.embedding_provider = "ollama_http"` no model file is usable, since the fill never embeds through that backend, so nothing is chunked; a custom path the resolver rejected, or one `_is_sensitive_model_path` covers, is never opened, and a second name on the bundled weights refuses the load, with the file's stamp re-checked once the constructor returns); a change of model file re-chunks every session through the chunker signature in `session_state`, which `history_vectors_index.chunker_value` stores with a `CORPUS_VERSION` suffix, so a change to what `_iter_message_texts` yields for every chat (2: the size-rotated archive head comes first; 3: each text is redacted; 4: only `CHUNK_ROLES` rows) re-chunks every session too, and so does a change of the loaded redaction rules, which `chunker_value` names, and a chunk whose text did not change keeps its vector. Identical text is one `chunk` row referenced by `chunk_ref` from every session holding it; a chunk without a vector keeps its text in `pending_text` until its vector is written. `delete_session` drops the session from this store right after the keyword index, under the same contract: `drop` succeeds when no store file exists, removes the session's references and every chunk no remaining reference points at, then truncates the WAL and reads the checkpoint's verdict, and returns `False` when the store exists but cannot be opened or erased, which refuses the delete; the warning then names the store's file and says to remove it if it is damaged. For a linked store it names the link's target. It asks for the gateway to be stopped and for any `-wal`, `-shm` or `-journal` file beside the store to go too, since a `-wal` or `-journal` can hold chat text and `drop` does not look for one left without its store. A drop whose rows were removed but whose WAL truncate failed sets `erasure_owed`; the chunk pass retries it through `settle` at the start of every pass and counts it as remaining until it succeeds. The store opens owner-only with `secure_delete` on. An open of a store that has its tables and its `store_revision` row writes nothing (the row is inserted only while it is missing), so it never waits on a write the worker or the fill is running.
- **The chunk store's vectors** are filled in the gateway, which holds the one shared embedding model: `_kick_session_search_index` starts `history_vectors_fill.VectorFill` beside the index worker's supervisor and cancels it when that supervision ends. While `session.semantic_search` is on, a store file exists (the fill never creates one) and the shared embedder is the in-process `LlamaCppEmbedder` (`embeds_on_this_host`; with `memory.embedding_provider = "ollama_http"` nothing is embedded, so no transcript text leaves the host), each step reads up to `FILL_BATCH` texts from `pending_text`, re-reads under its lock the privacy of every session holding one (`session_embeddable`: a holder that is gone, private or unreadable loses its rows, and a chunk is embedded only while some holder is visible), embeds them at `PRIORITY_BULK` and, in one transaction, writes each vector with the space signature of the embedder it ran on and deletes its text; a chunk dropped meanwhile matches no row and is skipped. A batch is discarded when the model returns nothing (still loading) or the space signature changed while it embedded. When the space changes, `release_stale` clears every vector from another space and blanks the chunker signature of each session left with a chunk that has neither a vector nor text, so the chunk pass re-chunks it and restores the text; its `session_state` row stays, so the prune still drops it if it turns private or leaves the window first. `chunk_id` is `AUTOINCREMENT`, so a chunk dropped while its batch embedded never lends its id to a new chunk, and its vector matches no row. Pacing: `FILL_BUSY_PAUSE_SECS` after a batch that wrote while more is pending, `FILL_WAIT_PAUSE_SECS` when pending text could not be embedded, `FILL_IDLE_PAUSE_SECS` otherwise. The step retries an owed WAL truncate (`erasure_owed`) before it returns early for the flag being off or a non-local embedder, so turning the flag off cannot strand a drop it made. `coverage` reports how many sessions of the visible search window (cron runs, incognito and temporary sessions left out, so the numbers do not move with how many private sessions exist) have every chunk embedded, logged every `PROGRESS_EVERY_SECS` while vectors are being written.
- **Search by meaning** (`history_vectors_search.py`) is phase 3 of `rfc-session-semantic-search`, behind the same flag. `_search_parsed` ranks by keyword first; then, unless the query is `title:`-scoped, holds a quoted phrase or an excluded term (the vector leg cannot honour either), or the caller passed `by_meaning=False`, `meaning_route` asks the projection's `VectorLeg`. The leg answers only while a store file exists, `session.semantic_search` is on (`history_vectors_search._SEMANTIC_SEARCH_OVERRIDE`, `None` unless the recall harness sets it, overrides it), numpy imports and the shared embedder runs in this process (`embeds_on_this_host`), so no query text leaves the host; otherwise the keyword rows return unchanged and carry no `match`. The query is embedded at `PRIORITY_INTERACTIVE` with `role=EMBED_ROLE_QUERY`, which prefixes `SESSION_QUERY_INSTRUCTION` (only `LlamaCppEmbedder` takes the role; the default `EMBED_ROLE_DOCUMENT` sends text as given, as stored chunks are embedded), and memoised by text and space signature (64 entries). It is scored by one dot product against a resident, row-normalised float32 matrix of the live signature's vectors (`SessionVectorStore.vector_rows`), loaded on the first meaning query from the references of sessions last chunked under the current chunker signature only (`SessionVectorStore.vector_rows(signature, chunker)`, `current_chunker`), so a store an earlier rule wrote is not read until the chunk pass cuts each session again, which keeps the vectors of identical text; coverage counts the same sessions (`embedded_keys(signature, chunker)`), and with no usable model the leg does not answer, rebuilt when `vectors_fingerprint` moves (the store's `store_revision` counter, which triggers on `chunk_ref` and `chunk` advance on every insert, update and delete, whichever writer makes it, and the space's vector count) but at most every `_RELOAD_MIN_SECS` (60 s) while it keeps moving, and released with the query memo after `embedding_idle_evict_secs` without a meaning query (never, when that is 0). The matrix, the memo and that one timer are held per store file and shared by every leg over it, so a process that builds a `ConversationLog` per call (each `search_chat_history` call does) keeps one matrix, not one per call. Candidates are the keyword search's own window with incognito and temporary sessions removed; each keeps its best chunk, ties break newer first, and at most `SEMANTIC_MAX_ROWS` (10) are returned. A caller that filters rows afterwards passes `meaning_accept` (a predicate on a window row), and the cap is then filled from the rows it accepts, so a hit it would keep is never cut for ones it drops; `search_chat_history` passes its workspace, date and privacy checks this way. It does not filter keyword rows, but `meaning_route` routes only the keyword rows it accepts and the rest follow the routed rows in keyword order, so a row the caller drops (another workspace, out of its dates) never takes the keyword top, decides the literal check or takes a keyword rank from the caller's own text matches (so the predicate runs at most once per session, on each visible keyword match and each vector candidate `rank` asks, up to the scan window, and must stay cheap; `search_chat_history`'s check reads each matching chat's metadata line); and a search that passes it does not join another's single flight. `route` then orders the visible keyword rows and the hits (an incognito or temporary keyword row, which the keyword path also returns, never decides the keyword top or the literal check below and follows the routed rows in keyword order, taking the slots of the first `limit` it takes there): a query of at least `SEMANTIC_LITERAL_MIN_CHARS` (12) characters whose case-folded whole occurs in the keyword top session's folded content is literal, and gets both legs fused by `HybridRetriever._rrf_fuse` (k 60, vector weight 1.5) with that session held first; any other query gets the vector rows first and the keyword rows the vector leg did not return after them, with the keyword top session moved up to row two when it would fall lower (`_KEYWORD_TOP_ROW`), so a short identifier's only text match stays in a caller's first rows while row one stays the vector ranking's, except that while fewer than `SEMANTIC_MIN_COVERAGE` (0.9) of the visible sessions in the scan window are embedded the keyword rows lead and the meaning rows follow. The window is what the chunk pass indexes, so a store with more sessions than the window still reaches full coverage. Each row carries `match` (`"text"`, or `"meaning"` for a row only the vector leg returned; a session the keyword leg also matched is `"text"` with its keyword excerpt wherever the vector ranking places it); a meaning row's `snippet` is its chunk, re-read from the transcript under `_locked(key)` and `_withhold_if_restricted` at the chunk's `message_index` and character offsets, its whole message passed through `security.redact` first and the chunk's offsets mapped into the redacted text, then cut to `_SNIPPET_MAX` around its centre (`chunk_snippet`), so a credential whose label falls outside the excerpt is still hidden, so a session that turned private since its vector was written is dropped, and the keyword extractor is not called for it. With `snippets=False` the keyword excerpt is skipped but a meaning row still carries its chunk, which the caller has no offsets to rebuild. Every row passes the same `_result_rows` gates as a keyword row, `keys` included, so a deleted, private or foreign session never ranks whatever the matrix still holds. `SearchRows.semantic` is `{complete}`, whether every visible session in the scan window is embedded (private ones never counted), and carries no count: beside the scan note's window size, a count of visible window sessions would give away how many private sessions the window holds when the leg answered an unrestricted search, `None` otherwise; `semantic_incomplete` says whether it is `false`, and `semantic_coverage_note` then says "Meaning search is still indexing some sessions." Surfaces: `GET /api/sessions/search` adds `semantic: {complete: false}` while the index is incomplete and keeps the chunk snippet of a meaning row on its `exclude_incognito` arm (the row is still re-judged under its lock); `GET /api/instances/search-sessions` keeps a peer row's `match` only when it is `"text"` or `"meaning"`, so a peer without the field reads as text, and adds this machine's `semantic: {complete: false, scope: "local"}` while its index is incomplete (a peer's own value is not carried); the channel session picker passes `_may_offer_filter` (dashboard keys, and with a native key the stems of that bucket: a superset of its offer check that reads no session map, since it runs on the search thread) as `meaning_accept`, runs its unbounded title fallback when no row is a `"text"` match rather than only on zero rows, puts the title matches ahead of the meaning rows, and marks a meaning row's button `Related: ` (`SessionChoice.related`, `label`; a resume notice quotes the bare title) and adds the coverage note beside the scan note; `search_chat_history` as described under its tool. `kirocrew bench session-recall --meaning` chunks and embeds the recall set with this host's model and adds R@1 per class for the vector leg and the routed rows beside the keyword ranking (the keyword rows kept whole for the orders it fuses, as the search keeps them), both orders of the routed rows with only the newest 50, 75 and 90% of sessions embedded, and the leg's cost: chunk count, matrix bytes, the matrix load's peak allocation, fill CPU per chunk and median query wall and CPU time.
- `read_file_change_messages(key)` — a lightweight Artifacts projection that streams one transcript as bytes, skips lines without the serialized `"file_changes"` key before JSON parsing, and retains only `ts` plus `meta.file_changes` in its own bounded, file-stamped cache. It never warms `_msg_cache`, so scanning the session-document firehose cannot retain the full parsed transcript corpus. With `identity=`, a cache entry read at that identity and generation is returned with no `stat`. The session-docs display scan passes each row's `listing_identities` entry, so an unchanged session costs no `stat` per call and a change by another process shows after the index's next reconcile. Without `identity`, each call stats the file; the materialize allowlist scan passes none.
- Forge references (pull requests, merge requests, issues) are a query dimension of their own, because one item has several written spellings and a transcript carries whichever one its author used. A term naming an item — `#4411`, `PR #4411`, `pr 4411`, `pull request 4411`, `pr4411`, `pull/4411`, a full PR/MR URL (also one that goes on with a comment anchor or a query string, `…/pull/4411#issuecomment-1`, `…/pull/4411?w=1`), `owner/repo#4411` — becomes ONE required needle carrying every spelling of that item (`SearchNeedle.alts`, counted by the shared `count_needle`), so any spelling finds every spelling. Chinese and Japanese are written without spaces, so a word mixing them with other text that the reference parse cannot read whole is read as its same-script runs: `合并#4411`, `合并PR4411` and `PR#4411合并` name the item as the spaced `合并 #4411` does, and the number in `修复4411` gains the ranking hint a spaced number gets, while Hangul, which is written with spaces, is not split off. The words that introduce the number are dropped from the gate: they are not part of the reference, and requiring the literal "pr" would disqualify a transcript that names the item only by URL. Spellings are `digit_bounded` on both sides, so `#4411` matches neither `#44110` nor the run id `1544110293`. The TYPED sigil decides the family, never a word before it: `mr#12` is read as `#12`, because letting the word win produced a reference none of whose spellings was the string the user typed. Coverage of every accepted shape is pinned by a property test that drives each one against a transcript quoting it verbatim, rather than by inspection of the spelling list. GitHub's pull/issue sequence is shared (`#4411` ≡ `/pull/4411` ≡ `/issues/4411`) while GitLab numbers merge requests separately, so `!12` and `#12` stay distinct families and never match each other; bare `merge` is not a GitLab word (GitLab is `MR 12` / `merge request 12` / `!12`). Plain digits remain one of the spellings exactly when the QUERY typed no sigil (`issue 42`, `PR 4411`, `pr4411`): such a query would otherwise lose a gate on the digits, so dropping them would HIDE the transcript that says "we hit issue 42 in prod", and keeping them makes the recall of the literal AND it replaces hold with ONE intended exception — a session whose only claim to the old match was the digits sitting inside a longer number, which is what the boundary exists to exclude. The LEFT edge of that boundary applies only to a spelling that starts with a digit: for a delimited spelling the character before it says nothing about the number's length, and demanding a non-digit there would refuse `#4411` inside `owner/repo2#4411` — a repo whose name ends in a digit, matched against the very reference the query named. Only a lead-in run that actually NAMES a type turns a following number into a reference: `pr 4411`, `issue 42`, `pull request 4411` and `merge request 12` (the two-word GitLab form) do; `requests 12` and `merge 1234` do NOT and stay literal terms, since dropping such a word from the gate would trade a real term for every session mentioning that number. A query that DID type a sigil never gated on bare digits, so it keeps them out and stays precise (a standalone "12" is ordinary prose). A BARE number with no naming word is not a reference at all: it keeps its plain substring needle — numeric content search (ports, error codes, run ids) is unchanged — and gains the spellings as scoring-only needles at `_FORGE_REF_WEIGHT`, so the session that references the pull request outranks one that merely contains those digits. Those ranking needles are NOT adjacency evidence (`SearchNeedle.adjacency`, which only CJK bigrams set), or they would arm the adjacency floor and turn a ranking hint into a hidden gate. Two limitations are accepted rather than special-cased, both needing a query nobody writes and both only widening the result set: a chain-only word wedged between the type word and the number (`issue merge 42`) is swallowed, and because the gate is keyed by term text a query repeating a suffix word as its own term (`pull the pull request 12`) loses that term. Closing either means keying the gate by token position instead of by text. Expansions per query are capped at `_SEARCH_MAX_FORGE_REFS`, each costing one scan per spelling per scanned session (up to eight for a named reference, up to thirteen for a bare number's both-families ranking needle, plus up to eight more for a registered provider's own prefixed id — see below); a token past the cap degrades to a plain needle. The references the query names take the slots first, in the order typed, and a bare number's ranking hint gets only a slot they leave: a hint only ranks, while a reference that degraded would gate on its literal text, so `502 503 504 #4411` gates on every spelling of `#4411` as `#4411 502 503 504` does.
- A REGISTERED source provider contributes its OWN id spellings through the same machinery, so an edition whose reviews are written `REV-987654321` is searchable without any provider vocabulary in core. The seam is one optional plugin hook, `search_ref(token) -> (canonical, alts) | None` on `SourceProviderPlugin`, discovered with `getattr` exactly like `path_markers()`; `source_search_ref()` fans out across the registered plugins (asking each registered plugin until one answers, then handing that answer through unjudged — shape is the normalizer's job, and skipping a malformed answer would only serve the same two-registrant case the merge below is declined for), and `register_source_provider()` publishes that collector DOWNWARD into `history_search.register_search_ref_resolver` at registration time — never from a route handler, because `parse_search_query` is also reached from paths that serve no HTTP (the Discord title-only resume gate, the `kirocrew memory search` CLI) and a process that never ran a route would otherwise answer the same query differently. One slot holds the resolver, not a list: the per-plugin fan-out already lives in the collector. The FIRST plugin to recognize a token WINS, for every token shape: a prefixed id names ONE item, so merging would conflate distinct items, and a cross-plugin merge for a bare number would exist only to serve two registrants holding a real item at the same number — which this repo, registering no provider at all, cannot produce. Cost stays bounded in ONE place: `_MAX_SEARCH_REF_SPELLINGS` (8, sized to the sibling per-plugin `_MAX_PLUGIN_PATH_MARKERS` because it bounds the same kind of thing — what ONE plugin hands core for one lookup) bounds the single answer that arrives, with no collector-side ceiling to drift from it. A bare number is NOT a provider token at all: a provider's ids are prefixed, so a run of digits names nothing it owns and the resolver is not consulted for one. `_provider_search_ref` is the single normalizer — it casefolds every spelling (the query is casefolded before parsing and `count_needle` requires already-folded needles, so a capitalized spelling produces a needle that matches NOTHING, silently), de-duplicates, drops empties, applies the fan-in ceiling, and DROPS an answer none of whose spellings carries the typed token, since such an answer describes some other item and would otherwise rank a query on text it never named. Every way a resolver can fail is contained and costs no more than a debug log — carrying a traceback where an exception was raised, and the offending value where a shape was merely wrong, so none of them is silent: raising when called, returning a malformed answer, and raising while its `alts` are READ — the hook promises a `Sequence`, which cannot do that, but a resolver ignoring the contract can, so the read sits inside the same boundary and the answer is dropped WHOLE rather than half-read, since an exception there would otherwise escape the parse as a 500 on every search. A provider is consulted only for a token no built-in shape recognized (built-ins always win), contributes SPELLINGS ONLY and never lead-in vocabulary (the words a provider would want — "review", "cr" — are common English, so admitting them would trade a real search term for every session mentioning that number), and can never gate a BARE all-digit token, which it is never even asked about — so no number of registered providers can spend the `_SEARCH_MAX_FORGE_REFS` budget on one numeric token. The purity contract — pure, allocation-cheap, no I/O — is documented and not enforced: a resolver is consulted for every term of every query and the parse runs at least twice per search, so a blocking resolver becomes per-keystroke latency in the search box.
- `_read_messages` — identity-guarded message cache with the same double-checked, miss-only locking `_folded_content` uses for this identical race. A warm hit is served lock-free; only a MISS takes the session's in-process writer lock (`_file_lock`) and re-checks identity + cache under it. The identity `(st_mtime_ns, st_ctime_ns, st_size, st_ino)` changes on the normal atomic rewrite even when housekeeping restores the previous mtime, so a stale cache entry cannot remain current. ON the event loop the lock is acquired non-blockingly and a busy lock falls back to an unlocked fill, so an on-loop read never stalls behind a writer holding the RLock across its cross-process flock wait (`_FLOCK_ACQUIRE_TIMEOUT_S`). An unlocked fill publishes through two witnesses: a per-key invalidation **generation** covering local writers and a cross-process **flock-hold witness** covering external processes (`_flock_hold_witness`: publish only while this process provably held the sidecar flock for the whole fill window). A fill that cannot prove its window clean is discarded. Every transcript memo (`_msg_cache`, `_meta_cache`, `_title_scan_cache`, `_has_messages_cache`, `_recent_cache`, `_folded_cache`, and `_snippet_cache`) records identity and generation; a warm hit requires both, so a write through another `ConversationLog` instance also invalidates it through the process-wide generation table keyed by `(transcript dir, sanitized filename stem)`, with canonical and legacy Slack spellings closed over bidirectionally (`_cache_key_identities`).
- `_msg_cache` is bounded by weight as well as entry count: each entry weighs its transcript's file size times `_PARSED_BYTES_PER_FILE_BYTE` (2, measured 1.58–2.34 on the five largest real transcripts), and the LRU evicts until the total fits `_TRANSCRIPT_CACHE_MAX_BYTES` (32 MiB). A count bound alone let a few multi-ten-MiB transcripts hold 210 MiB of parsed rows (tracemalloc, live data copy). A transcript heavier than the whole budget is never cached, so a full read of one re-parses it.
- `delete_session(key)` — permanently removes a session JSONL file together
  with every `archive/` segment of its stem, of every reason (`rotate`,
  `compact`, `foreign-dedup`, `file-changes`). The segments are the deleted
  conversation's own text; left behind, a later session under the same key
  (`dashboard:<name>`, a cron tab, a channel thread) read the rotated head as
  its own older history until the retention sweep removed it. They are moved
  aside (`history_files.stage_archive_removal`), under their own names, into one
  new `archive/.deleting-<pid>-<hex>/` folder that also records the transcript's
  name and its metadata line's `created_at` (`.transcript`), in
  the same step as the transcript unlink, so a refusal of either puts both back,
  and purged after. The purge, like the staged attachments' and reply threads',
  retries a Windows sharing violation for about three seconds
  (`platform_compat.remove_with_retry`), as the staging rename retries its own
  (`atomic_write.rename_with_retry`); a file still held after that is logged and
  left, never served.
  A process exit between staging and purge, or a refused delete that could not
  move every segment back, leaves the folder behind. The retention sweep
  finishes it (`history_archive_text.finish_staged_archives`, inside the sweep's
  hourly throttle and whatever `session.archive_retention_days` says) once the
  folder is an hour old. While the transcript it names is there with the
  recorded `created_at` (or with none), the transcript was never removed, and
  under the lock the delete held the segments go back under their own names, as
  a refused delete leaves them. The chat's search index rows, chunk rows and
  search cache are dropped first, as retention drops them, since rows built
  while the segments were away still match the live file's stat; a drop that
  fails leaves the folder for the next pass. Otherwise the folder is removed:
  its transcript is gone, or a new chat under the same key holds the name with
  its own `created_at`, and a new chat never reads the deleted one's text. A folder
  that recorded no `created_at` while the transcript now has one is left as it
  is, since that chat may be the one kept. A bare `.deleting-*` file, which
  names no chat, is removed; a linked `archive/` is left alone.
  The segments are listed with `history_files.archive_segments_listed`
  (`os.listdir`), not the glob: `Path.glob` yields nothing for a folder it
  cannot list, so an unreadable `archive/` fails the delete (`False`, with the
  transcript and its segments kept) instead of reporting success over its text.
  Names match by the glob's own rule (`fnmatch.translate`, case-insensitive
  where `Path.glob` is), so the delete takes every segment a reader serves.
  The transient consolidation delete lists its leftover segments the same way
  and leaves a linked `archive/` alone. The check for another
  transcript under a spelling uses `history_files.path_present`, which raises
  rather than reading a failed `stat` as absent.
  Every spelling of the key (`_cache_key_identities`) whose stem names no
  other transcript is taken, because a legacy Slack file lives under the bare
  `<ts>` while a rewrite archives under the canonical key's spelling; the
  per-key lock covers all of them. The staged name is short and independent
  of the segment's, so a stem near the filename limit still deletes. Segments
  with no transcript are left to the retention sweep, as the derived-row drops
  are gated on the transcript existing. An `archive/` that is a link or junction is not
  followed, so a delete never removes files outside the session store. Readers
  do follow it, so a delete whose chat has a segment behind the link fails
  (`False`, with the transcript and its segments kept) and logs it; with none
  there the delete proceeds.
  `keep_archive=True` leaves the
  segments in place for a caller that moves a conversation instead of
  deleting it: the channel migration, which merges only the live rows of the
  copy it retires. Those segments stay under the copy's stem
  (`channel_transcript_migration.retired_copy_stem`: `dashboard_<channel or
  cron stem>`), so deleting the chat it merged into takes them as one more
  spelling, unless a transcript of that name still exists.
  Dashboard
  deletion may tear down the exact live slot and idle SessionManager generation
  captured before unlink, but it preserves chat pins, work ledgers, and
  autocompact overrides. Those stores can be claimed by a transcript created or
  restored in another process after any catalog scan; stale sidecars are
  reversible, while deleting a successor's state is not. The teardown contract
  is specified in [session.md](session.md) under **Permanent history deletion
  keeps ownership exact**.
- `delete_if_metadata_only(key, guard)` — `delete_session`, only while the
  transcript is one metadata line that `guard` accepts, all read under the
  transcript lock: a file holding any message row, an unreadable line, or a line
  `guard` refuses is kept (False). For a create withdrawing the record line it wrote
  (`dashboard/app_chat_launch_resume._roll_back`, app-kit-platform §44), which a
  plain delete could not tell from a conversation another writer started on the file
  meanwhile; that rollback holds the key's `delete_in_flight_window` around it. Its
  False is also what a delete the platform refused answers (a Windows sharing
  violation), so a writer removing its own line calls
  `session_line_delete.delete_own_metadata_line(log, key, guard)`, which tries again,
  up to three times 0.25 s apart, only while the file is still the one line `guard`
  accepts. Its callers are that rollback and a reclaimed sub-agent run's inherited
  record (`memory_provider.resolver.forget_inherited_snapshot`, subagent.md).
- `delete_in_flight_window(key)` / `delete_in_flight(key)` — process-local
  marker for a permanent delete in progress, keyed by store directory and
  transcript lock stem (every spelling of one session shares it). Non-blocking,
  so it is safe on the event loop. `delete_session` holds it for its whole
  transaction, and `DELETE /api/sessions/{key}` opens it before it captures the
  slot to remove. History resume does not publish while it is held: the
  resume's lock-free existence re-check cannot see a delete that has the
  transcript lock but has not unlinked yet, and a slot published then is in no
  delete claim, so it would survive as a tab of a deleted conversation. Resume
  instead refuses with a retryable `resume_conflict` (409): it cannot know yet
  whether the delete goes through (a bulk clear skips a pinned row), and a retry
  after the delete ends finds the session gone or opens it. The refusal leaves
  the session as it found it: resume clears the `closed` marker only after the
  slot is built (retracted under its construction mark) and, with a hook, after
  the hook passes, and it publishes only once that write has landed and been
  verified; a later refusal puts the marker back, and a failed write refuses
  with `reopen_failed` (503) instead of publishing a tab that would not restore.
  An app's resume re-checks on every re-read in that window that the app still
  owns the transcript, so a line deleted and recreated under another owner
  refuses with the app's uniform 404, and the rollback puts the marker back only
  on a line that app owns. A delete in another process is not visible here; the save's delete-won guard
  below still keeps that case from rewriting the file. A chat send that would mint
  a new slot on that key (`POST /api/chat`), and a named create of that key
  (`POST /api/chat/slots`), refuse the same way, with a retryable
  `delete_in_flight` (409): a message sent to the new slot would otherwise land
  in the transcript the delete unlinks.

### Session search index writer

The session search index is written by its own process, not a gateway thread: index
building is CPU-bound Python, and in the gateway it holds the GIL the event loop needs.
`history_index_worker.SessionIndexWorkerSupervisor` keeps one spawned (never forked)
daemon child, `kirocrew-session-index`, alive. A child that dies restarts with a
backoff that doubles from 1 s to 60 s; the backoff and the rapid-restart count reset
after `_HEALTHY_UPTIME_SECS` (300 s) of healthy uptime, and after
`_MAX_RAPID_RESTARTS` (5) rapid restarts the next rapid death makes the supervisor give up and search falls back
to scanning the transcripts. It gives up at once when an update removed the Python the
gateway runs on, which no later try brings back. The gateway's exit and its in-place restart end the child
before they end the process (`pre_exec_stops`): a pass in progress gets `EXIT_GRACE_SECS`
(0.25 s) and is then cut, which costs the next start's first pass the same work, so nothing
writes the index once the gateway is gone. A gateway that dies does neither, and the child
retires itself within `_PARENT_CHECK_SECS` (5 s) of the end of its pass. Every
`INDEX_OPTIMIZE_EVERY_PASSES` (60) passes the child runs `SessionSearchIndex.optimize`
(FTS merge, `VACUUM`, WAL truncate) through `optimize_if_written`, which skips it while
no connection has committed (`PRAGMA data_version` and the connection's
`total_changes`) since the last optimize that completed: an index no connection wrote
holds nothing to merge or reclaim. The
gateway migrates the index schema before it starts the child, and deletion stays in
the gateway: `delete_session` removes the index row before unlinking the transcript.
Once the child is started, the supervisor (`_kick_session_search_index`, which both
gateway entrypoints call after the listener serves, the dashboard once its chats are
restored; the first job of the quiet queue, see [slack-gateway](slack-gateway.md), which it
leaves once the search is warm) runs the warm-up on one worker thread: beside the
restore it would hold the GIL the restore needs. `warm_listing_index` (looked up with
`getattr` so a log without it still boots) finds the listing index built when the restore
listed through it, and otherwise makes the boot's one pass over the transcript heads; its
rows are saved for the next start (`save_listing_index`). Then `warm_search` takes its
`_SEARCH_SCAN_WINDOW` sessions from that index and opens the search index with one
shortlist read. `shutdown_event` stops the build at its next check and skips the
search warm-up. A failed build is logged and leaves the index for the first listing to
build.
A backfill pass defers a session modified within `_INDEX_QUIET_WINDOW_SECS` (120 s),
because it is still being written, and reports those in their own `deferred` count,
kept out of `remaining`. A pass whose session folder could not be listed (an `OSError`
other than a missing folder) drops nothing as departed in either store, and the failure
is logged once until a listing succeeds; the next listing drops what really left.

### MCP chat-history tools (`mcp_tools/sessions.py`)

Their specs and handlers live in `mcp_tools/sessions.py`; `mcp_core.py` supplies only
the scoping helpers (defined in `mcp_core_parts/history.py`). These read-only tools expose the session store to the agent and are all
workspace-scoped by default (fail-closed via `_caller_workspace`/`_ws_bucket`,
`all_workspaces` opts out), exclude incognito/temporary sessions (canonical
`INCOGNITO_MEMORY_MODES` in `history_derivation.py`), and redact their output:

- `search_chat_history` — keyword lookup over past transcripts (ranked snippets). A text match's snippet comes from the rows `get_chat_session` returns (`REPLAY_ROLES`: user, assistant and inject, so a `/note` breadcrumb or a prompt delivered into the chat gives one, and each sub-agent report and wake that opened a turn; one steered into a running turn is left out, `context_assembly.replay.is_steered_wake`), never from a tool or system row. When the meaning leg answers, each hit's heading names its match kind (`text match`, or `meaning match (may not contain your words)`), a meaning hit's snippet is its chunk, and the reply carries the meaning coverage note while the index is incomplete. The tool text tells the agent it may describe the thread in its own words or give its identifier. `after` and `before` are days in the default zone, the one the `[CURRENT DATE]` line names (`get_local_tz`: the configured `timezone`, else the host's, else UTC): `after` keeps sessions modified from that day's midnight there, `before` those modified before it.
- `get_chat_session` — read one full transcript by `session_key`. With `tool_call_id` it reads the
  session's tab chain through the `list_sessions` log (`_chain_log`), which marks that log's chain
  index stale first: the rebuild stats every transcript and re-reads the metadata line only of
  those whose stamp moved, so a chain member another writer just added is found, and a repeat
  read opens only the transcripts of the session it reads. A log built for each call would read
  every transcript's metadata line. A read the tool-reply cut would tear (the cut keeps the first
  `MAX_RESPONSE_LEN` characters of the sanitized reply, here its oldest messages) is fitted by
  `_transcript_reply`: it keeps the oldest messages, sized by raw length to `page_limit`
  and checked against the cut after redaction and sanitizing by `fit_page_reply`, and a line under
  the title names the newer ones left out and the `max_messages` that reads them (a message added
  between the two reads moves that window, and the line says so). A reply the cut keeps whole, and
  a one-message read, are not fitted. A `crew=` read renders the peer's messages through the same
  `_transcript_reply`, under its own title. KAS saves a tool result at or past its own cut (30,000
  characters) to a file and shows the model its first and last 500 characters, so there both reads
  fit to that engine's limit (`mcp_reply_limit`, a sub-agent's read included). A one-message read
  and an oldest message past the limit alone are sent whole to the tool layer, which saves them and
  keeps both ends.
- `list_sessions` — browse/overview counterpart to search: returns recent
  sessions newest-first (title, owning agent, transcript size, last-active and created times in UTC) built
  on `ConversationLog.list_sessions_current()`, with `limit` (default 20, max 100). The process
  keeps one log per session directory for it (`_listing_log`), and each call reconciles that
  log's listing index before it reads the rows (`reconcile_now`, which counts as the periodic
  reconcile and waits for one already running): one stat per transcript, and a read and a new
  row only for the transcripts whose stamp moved. Another process's append, a new chat and a
  deleted one show on the next call (past the index's bounds, see `list_sessions_current()`).
  A chat that was never used, with no title and no message, is left out (`_has_user_content`).
  `search_chat_history` takes its scan window from the
  same reconciled index (`_ScanListedLog`), so a repeat search builds no row for an unchanged
  transcript and opens only the ones it returns. This holds past `_METADATA_CACHE_MAX`
  (8,192) transcripts too, where the direct scan evicts each cache entry before it reuses
  it and re-reads every transcript on every call.
  Opt-in `summarize=true` calls `POST /api/sessions/summarize` to attach a fresh
  one-line LLM summary per session — MCP core has no LLM access, so the LLM leg
  runs gateway-side on an ephemeral background session with model `auto` (the governed default),
  bounded to 8 sessions and best-effort (falls back to the title on any failure).
  From an app's slot the gateway summarizes only transcripts that app owns, and
  the other rows keep their title (see app-kit-platform).
  The reply is shape-checked before anything is stored: the taught `SKIP`
  verdict, alone or with a reason, and a refusal (`label_guard.looks_like_prose`
  with the summary's own ceilings, without the conversation-referring openers
  and without the sentence-shape signals, since a summary is a sentence by
  contract) both return `""` — never a cached value — so one model refusal is
  not served on every later list until the transcript changes.
  A generated summary is cached in a **sidecar file** (`sessions/.summaries/`),
  never in the session JSONL, keyed by the session file mtime — so summarizing an
  active session never rewrites (and cannot clobber a concurrently-appended
  message in) its log, and a repeat call for an unchanged session pays zero LLM
  cost. A new message advances the mtime and invalidates the cache. Because the
  session log is untouched, `list_sessions(summarize=true)` remains a true read of
  conversation history (`get_cached_summary` / `set_cached_summary` in
  `ConversationLog`). The intent-level session summary shown in the chat panel
  uses the same mtime-signature contract but a **separate** sidecar
  (`sessions/.intents/`), because the two artifacts have independent writers and
  sharing one file would reintroduce the read-modify-write race the sidecar design
  avoids — see [session-summary.md](session-summary.md). The gateway-side
  one-liner
  generation uses the shared `llm_helpers.run_bg_oneliner` helper (the same
  acquire→drive→destroy skeleton as title / link-label / folder-icon generation).

### Foreign-agent session import

The first-run importer does not import session history from any source; its
non-goal and the regression floor are in
[onboarding-import.md](onboarding-import.md) ("Not migrated").

### Chats in the whole-install export (`portability.py`)

Settings → General → Back up & restore configuration carries dashboard chats only when the export asks:
`GET /api/portability/export?include_sessions=true`, set by the card's
"Include chat history" box, which is off on every visit. Without it the archive
holds no `sessions/` member, exactly as before the option existed.

A chat that travels is its transcript `sessions/<stem>.jsonl` plus the two
companions keyed by its stem: the reply-thread sidecar `.threads/<stem>.json` and
the flat image directory `<stem>.attachments/`, plus its retained `archive/`
segments whose first-line header has `_type="archive"` and `reason="rotate"`.
Segments are paired by the complete stem before `ARCHIVE_SEGMENT_DELIMITER`;
longer stems sharing a prefix cannot donate history. Compaction, foreign-dedup
and rewrite archives stay behind because they contain discarded content. The
rotation header is judged through the same pinned descriptor that is streamed,
under the chat's lock, and re-judged on import. The derived `.summaries/` and
`.intents/` sidecars, lock and temp files, and the
kiro-cli context window (`session_map.json` and the files under the kiro-cli
sessions directory) never travel, so an imported chat renders its transcript and
continues from it rather than resuming the source's context. A stem is accepted
only in the spelling `_safe_key` writes.

The feature carries dashboard chats and nothing else, selected by the
`dashboard_` stem: a dashboard slot key `dashboard:<slot>` is written as
`dashboard_<slot>`, and `portability._chat_stem` (prefix
`_DASHBOARD_STEM_PREFIX`) is the one rule both export and import apply. Channel
threads (`slack_…`), cron runs (`cron_…`) and subagent runs (`subagent_…`) keep
transcripts under other stems; they are not chats for this feature, so they are
neither exported nor installed and are not counted as withheld.

`portability._transcript_header_verdict` decides which transcripts travel, on
both ends. It reads the mode with `history.memory_mode_from_header_line`, the
same parse the restricted-session write gate applies through
`_read_memory_mode`, so the two cannot disagree about a header. Only a
transcript that reads `persistent` travels: a metadata first line whose
`memory_mode` is absent or `null`, or `persistent` in any case with surrounding
whitespace ignored. `incognito` and `temporary` are withheld as private chats.
Everything the parse cannot place is withheld as unreadable, never raised: a
transcript with no metadata header line, a first line that is not a JSON object
or that the parser cannot finish (an integer past the digit limit, nesting past
the recursion limit), and a `memory_mode` that is not a string or not one of
`execution_context.MEMORY_MODES`. Both read at most
`history.TRANSCRIPT_HEADER_MAX_BYTES` of the first line, so a longer one is
unknown to both. The export discovers stems
with one pinned walk, then takes each chat's canonical
`ConversationLog.locked_stems([stem])` lock before reopening and judging its
transcript. It holds that in-process and cross-process transcript lock through
streaming the transcript and its companions, releasing it only after the whole
chat is archived. A delete and private replacement therefore cannot change the
chat between its header check and companion export. Each file is opened with
its ancestors pinned and checked for containment, regular-file type and a single
link; the header and archived transcript bytes come from the same descriptor.
A chat with a sandbox floor (`chat_sandbox_floor`, or a record that cannot be looked
for) is withheld as well, with its name and the reason in the gateway log: the archive
carries no floor, so an import would start that chat at the gateway's looser tier.
The manifest records `session_count` and `sessions_withheld`. A bell note an
`incognito` or `temporary` chat published, or one that names such a chat, is
marked `restricted` when delivered, and the archive's `notifications.jsonl` leaves
it out, with or without chats (`bus.without_restricted_notes`).

The finished archive must pass this build's own import inventory check, so the
export budgets the chats against the very caps import enforces,
`portability._MAX_IMPORT_MEMBERS` (entries) and `_MAX_IMPORT_UNCOMPRESSED`
(declared uncompressed bytes); there is no second copy of either number. The
budget starts from what is already in the archive -- every non-session member
written before the chats -- and reserves one member for the manifest. Its
non-session envelope is measured with the writer's `json.dumps(indent=2)` UTF-8
encoding, including the actual host/user fields and all three session counters
at their maximum width (the candidate count). The uncompressed budget reserves
at least `_MANIFEST_BASE_RESERVE` bytes for that envelope. Each session member
charges its JSON-escaped archive name plus `_MANIFEST_PER_MEMBER_RESERVE` bytes
for its epoch and punctuation; 64 bytes cover a float's maximum 24 ASCII bytes
plus the indentation, colon, comma and newline. The same per-member charge also
spends `_MAX_SETTINGS_DOCUMENT_BYTES` minus the measured envelope, so the
finished manifest's `session_mtimes` stays readable by import's settings-document
cap. Empty-to-nonempty map formatting is included in the envelope reserve. A
chat that exceeds this metadata budget is skipped whole and counted in the same
`sessions_skipped_size` counter, with no new header. One timestamp record per
session member and the reserved manifest member keep the record count strictly
below import's `_MAX_IMPORT_MEMBERS` cap (50,000). Candidates are taken most
recently active first (transcript mtime, ties by stem), and only whole: under the
chat's lock the transcript and its companions
are sized in one pass (each companion opened one at a time) and written in a
second, and a chat whose members or bytes do not fit is left out entirely and
counted, while a later, smaller chat may still fit. The remaining budget is then
charged with what was actually written, so a file that grew between the passes
still counts. The count is `contents.sessions_skipped_size` (present whenever
chats were requested); the export handler adds it to its SEL `resources` line as
`sessions_skipped_size=<n>` and sends it as the bare non-negative integer header
`X-Kirocrew-Sessions-Skipped-Size`, only on an export that asked for chats. The
Import / Export card shows `export_chats_skipped_size` under the download when
that header is above zero.

Import never deletes or overwrites a chat, in Merge and in Replace alike
(`portability._merge_sessions`). It re-applies the header verdict and the
dashboard stem rule to every archived transcript, because the archive cannot be
trusted to come
from an export that applied them, and it skips a transcript whose file name
already exists here together with that chat's companions, so a re-import adds
nothing and two copies of one chat are never spliced. Listings select candidates
only: each source opens from the private extraction root through
`open_pinned_descendant_dir`, including the archive's top-level directory, with
no resolution of extraction-relative ancestors. Every file is copied, never
moved. Transcript and rotation headers are judged through the same no-follow,
regular-file, single-link descriptor passed to `copy_file_pinned`; swapping a
name after judgment cannot substitute another file's bytes. Destination
ancestors are pinned too, and exclusive creation keeps the install add-only.

Each candidate takes the target `ConversationLog.locked_stems([stem])` lock,
re-checks whether its transcript exists, and holds the lock through every
companion copy, the transcript copy LAST, and any rollback. A refused transcript
counts as withheld and installs no companions. If another writer installed the
transcript before the lock was acquired, the chat counts as already here and
installs nothing. Destination collisions or copy failures fail the whole chat:
`copy_file_pinned(on_opened=...)` records each exclusively created file's
`(st_dev, st_ino)` from its descriptor before the first write; its existing
`on_created` callback still fires only on success. Rollback removes only these
recorded files, in reverse order through `unlink_verified` using the destination
parent descriptors retained through the install, or `unlink_verified_by_name`
on an unpinned platform. Pre-existing files are never rollback candidates.
Removal failures and identity mismatches are reported with the unremoved paths;
they never abort subsequent chats. Empty directories and lock sidecars remain.
Refused companion sources are omitted, never followed into an outside tree.
Rotation segments join the same no-overwrite copy under that lock; a skipped
chat installs none of its segments. Platforms without descriptor-relative
operations follow the import driver's `allow_unpinned` decision and report
`staging=unpinned`: every ancestor is screened for links/reparse points, and
files still copy from no-reparse descriptors with exclusive destination creation.
This fallback retains the declared ancestor-swap window, but never removes a
source file. Descriptor pinning does not freeze in-place writes by an unrelated
same-user process. Rollback is exception recovery, not crash atomicity: a killed
process can leave companions or a partial transcript, and a failed removal can
still require manual recovery before a retry. Identity-checked unlink retains
the helpers' adjacent stat/unlink race against a non-cooperating same-user
writer. A successful rollback leaves no transcript marker or newly copied chat
files, so a retry installs the complete chat. The manifest's optional
`session_mtimes` map keys each session member's full archive name to its absolute
epoch mtime, sampled from the exported descriptor. The shared descriptor ZIP
writer clamps header dates to 1980-01-01 00:00:00 through 2107-12-31 23:59:58
for transcripts, reply threads, attachments and rotation segments, without
clamping the manifest epoch. Import restores that epoch
in private staging, and the copy preserves it only for files actually installed,
so timezone and DST differences cannot shift last activity. This optional read
uses the 8 MiB settings-document cap and the archive-member count cap; values
must be finite numbers, not booleans or numeric strings. A missing, malformed
or unrepresentable timestamp leaves the extraction time, never a guess from
ZIP's zone-less wall clock. Other members keep their existing ZIP timestamps.
The summary carries `sessions_added`, `sessions_skipped_existing`,
`sessions_withheld` and `sessions_failed`; an archive without chats adds none of
these. A failed chat is not added, kept or withheld. Its failure and any rollback
residue appear in the existing `items` list, and `refused_merges` includes
`sessions` so the existing API partial-import reporting applies. The export
manifest carries `home` and `home_real`. Before Merge or Replace copies anything,
the import moves saved folder paths from either archive home to this home. This
covers each chat header's `project`, `workspace_dir`, `project_dir`, and
`dashboard.default_project` in `config.json` and `config.local.json`. A path
outside both archive homes stays only if that folder exists here. Otherwise the
import drops it, so the chat opens in the default workspace. The manifest's
`user` is the exporting account: `USER`, then `USERNAME` (which Windows sets),
then the login the OS reports, else `unknown` (`snapshot_build._caller_name`).
An archive whose manifest has a `home` or `home_real` key but no POSIX home in
it (an export from Windows) is left as it is. Only an older archive whose
manifest has neither key infers its home from saved paths and the manifest's
`user`, and only when the inferred home is absent here; extraction uses the gateway-only, sandbox-masked
`import-staging` leaf on the data home's filesystem. Same-home
imports change nothing. Home relocation supports POSIX homes only. The summary
may also carry `home_paths_moved` and `sessions_project_cleared`. The latter counts
only chats this import installs. The Import / Export page shows the
`import_chats_folder_missing` line for that count. On an install whose home is
unknown (Windows) no path moves. `home_paths_unmoved` then counts each folder
that is not found here and that a `dashboard.default_project` or chat `project`
installed by this import names, once per folder (left out when 0). A share path
outside the gateway's own folders is not looked up. The page shows the count as
the `import_home_paths_unmoved` warning.

Image references inside a transcript are absolute paths into the source's
`sessions/` directory, so an image renders after import only when the target's
data home has the same path.

## Dashboard History Persistence — Frozen Prefix + Live Window (`dashboard/chat_persistence.py`)

Dashboard restoration reads an existing canonical execution context before applying
the transcript's agent field. A provisional history write left by an interrupted
switch therefore cannot replace the committed choice, even if its rollback could
not acquire the history lock. Missing selection records retain legacy resolution;
unreadable records remain execution refusals. Member/store integrity and ordinary
authorization are still checked. Async restore prefetches this record off-loop alongside
the transcript and applies the resulting name on the event loop.

**Where the code lives.** `chat_persistence.py` is the facade every caller imports
from, and the one namespace the orchestration runs on. It keeps the reasoning-effort
allowlist, the persisted-entry memo `_build_message_entry` with its bounds, the
request-side retired-mode coercion (`_coerce_requested_mode`) and the history
prefix. The orchestration's text lives in `dashboard/chat_persistence_parts/`,
composed onto the facade by `kiro_crew._facade_compose.compose`, so each function
runs on the facade's globals and reports the facade as its module:
`save_transaction.py` (the save transaction `_save_slot_to_history` -- snapshot,
refusals, the transcript lock, the atomic replace and the witness stamping -- with
its on-loop entry point `save_slot_off_loop`, the shutdown save and the wait for
unwinding turns), `restore_drivers.py` (`restore_open_slots`,
`restore_recent_sessions` and their async twins, with the open-tab plan, budget,
tail and reports), `slot_builders.py` (`_rehydrate_slot_from_history`,
`_apply_recent_session`, the open-tab slot build, the deferred window load and the
prefetch reads they share) and `member_store.py` (the private member-store
assignment). Both slot builders undo the slot they registered when a read raises
(a non-string title, a malformed row), and both restore drivers log that session
and go on to the next. New orchestration goes to the part of its responsibility. The rules
those consult live in `dashboard/slot_persistence/`, and each file names the work
that belongs in it. Only the newest `EAGER_WINDOW_RESTORES` open tabs are built with
their transcript window loaded; every later tab that only a person or a peer session
drives (its own dashboard origin, no linked, app or remote binding, not a member or
crew-bound worker tab, not driven by a loop, and no unsettled local turn or held
notes; a tab another session created qualifies, since `session_send`, retry and read
load the target's window off the loop first) is built
from its metadata line and a bounded tail (`LAZY_TAIL_ROWS`), and its window loads on
the slot's first read of `messages`. The startup recent-session restore
(`restore_recent_sessions_async`: foldered, pinned and recently modified sessions)
builds every such tab the same way, with no eager budget, through
`_recent_row_tail`; the synchronous `restore_recent_sessions` still loads every
window. Only the in-memory
window waits: the transcript is not rewritten, and the
window that loads is the one an eager restore builds, so older rows still page in
from disk.

The startup restore needs every transcript's metadata line three times: for the tab-id
chain index, for the listing, and to choose the recent sessions. It reads each line at
most once: the first two take it from the saved heads while the file is unchanged (see "The
saved transcript heads"), and a line read from its file stays in the metadata cache for the
next. `history_first_lines.hold_first_lines` raises the metadata cache's bound from
`_METADATA_CACHE_MAX` to `HELD_FIRST_LINES` (65,536) while the restore runs, the start's
own passes included, and puts it back on every exit; without it a store larger than the bound evicts each line before the
next walk reaches it. The cache is also bounded by bytes at all times, hold or no hold:
`_METADATA_CACHE_MAX_BYTES` (64 MiB) over `metadata_entry_weight`, which counts every
nested key and value, so a store with very large first lines cannot fill the gateway's
memory. A line with a few fields is charged about 1.8 KB and one with twenty about 4 KB, so
about 17,000 to 36,000 ordinary chats fit. A line
that does not fit is not kept: the next walk reads it from its file, and no session is
dropped for it. A hit still needs the file's current stamp and write generation, so
a line changed between two walks is read again. `recent_candidates` judges all the
listed sessions in one worker call, so an old chat it does not restore costs no thread hop
of its own, and no read either when its row carries a close time.
`_prefetch_recent_session` judges each one kept
again as it reads it, so a session closed after the first look is not restored.
A close whose flag has not reached the file yet is seen too: the driver asks
`slot_closed_since` about the whole time since the accept right before each build. A
session that has a slot at the first look is judged like the rest, because a reopen that
fails takes its slot back; it is not owed to anybody meanwhile.

A row's window load reads that window through the page index
(`dashboard/slot_window_tail.py`): the newest `_WINDOW_ROWS` rows from
`read_messages_chained_page`, the older row count from its total, and the durable
prefix count proved equal to it by a byte search for transient roles. The search reads
256 KiB at a time (`_SEARCH_BYTES`): each call keeps the interpreter lock until it returns,
and one over a mapped file would keep it while the disk is read, too. A hit, a
page read that fails, or an archive the chat's record does not vouch for takes the
full chained read instead. A resume from History (`POST /api/chat/slots/{slot}/resume`)
of a chain larger than `slot_window_tail.TAIL_WINDOW_THRESHOLD_BYTES` (16 MiB) reads
the same way (`slot_window_tail.restored_tail`): its 500-row window comes from the page
read, and the rows before it are counted into the frozen prefix and the position base
(`RestoredRows.skipped`, `skipped_durable`), never parsed. A line that holds a local-turn
marker or held notes, a smaller chain, and every case the page read refuses read in
full, as the open-tab restore does. Pinned by `test/test_resume_reads_newest_window.py`
and the `resume_newest_window` load of `test/test_restored_row_positions.py`. The async paths that act on an existing tab await
`state.load_window_off_loop` first, which reads on a worker thread: every
`/api/chat/slots/{slot}` route but the close and a bounded open (`slot_ownership.load_routed_slot_window`),
a send, a session-control send, retry, read, fork or generate-title, a message, file card, MCP app
message, OpenAI-compatible turn, script cron result, heartbeat result, loop nudge or
subagent notice delivered into a session, a reply in a Slack or transport thread linked
to the tab (which resolves the link again after the load), a change card or guide row
recorded or settled in its conversation (`chat_cards.load_conversation_window`), a
workflow result, a resume of the live tab, every parent tab a fork's merge-back
draft or merge reads (`chat_merge_back._read_inputs`),
and every consistent-transcript read (`transcript_snapshot.read_consistent_transcript`:
the slot detail page read, a fork and a peer transfer). A bounded open (`GET
/api/chat/slots/{slot}` with `limit`) of a row whose window has not loaded does not
load it: the row holds nothing in memory, so `slot_window_tail.read_row_page`
serves the page as a ranged read of the transcript, decoding only the rows it
returns, behind the same transient-role byte search. The newest page is kept
(`slot_kept_rows`), so the next one of an unchanged file reads and searches nothing. A hit, a failed read, a row that owes
its "not saved" notice (*A chat stored only under an old file name*), a load
that lands during the read, or a rotated archive whose rows the page needs or
whose row count is not stored sends the open down the usual
path, which loads the window first. A read that reaches a pending
row on the loop without that still loads it and logs a warning. A load reads the
transcript before it takes the load lock, which covers only the replay, and the row
stays pending until the replay ends, so a reader on another thread waits for the
whole window and never waits behind another tab's transcript read. The sidebar summary,
the idle sweep, the dashboard-card seed, the OAuth banner sweep, the session-health
snapshot, a close's hand-over drain and the save path read
the tail or the window as held (`sidebar_messages`, `loaded_messages`), so none of them forces a load, and a
pending row's save is the metadata-only merge. The tail keeps only what the summary
reads (role, time, class, the `meta` markers the notice, inject, quiet-end and
posted-note checks read, and content bounded to
`TAIL_TEXT_BOUND` keeping its start and end), with non-user content redacted as the
window replay redacts it, and is read with `read_messages_chained_tail`.
Both open-tab restore drivers build tabs newest first and stop
building ordinary ones at `slot_retention.RESTORE_SLOT_BUDGET`; pinned,
foldered, loop-driven and crew-bound tabs, and tabs a restart record names
(`restart_resume.recorded_slot_names`), are always built, and one notification reports
the tabs left in history (see the `slot_retention.py` entry in
learn-cron-dashboard).

**The open tabs are read once per start.** `dashboard/boot_tabs.py` reads
`open_slots.json` right after the listener accepts (`kick`, a tracked background
task; the headless API server restores no tab and never calls it), and
`restore_open_slots_async` builds from that `BootTabs` (`tabs_for_restore`) instead of
reading again. A request that needs the saved tabs before they are built waits for the
same result with `boot_tabs_of(state, timeout)`, which answers `None` when it did not
land in time. With no kick, or when the kicked read failed, the restore reads for
itself and raises what that read raises. A staged start kicks it before the rest of the
gateway is loaded and takes the first half only (the names, and what was on screen); the
second half, which reads up to one line per tab, begins when a reader or the start's own
kick wants it.

| Field | What it holds |
|---|---|
| `raw_keys` | the registry's entries as read, unvalidated; only to count what was listed |
| `keys` | each valid entry once, through `_sanitize_open_slot_key`: the focused tab, the visible tabs, then the newest transcript first |
| `transcripts` | the transcript a Task Runner result tab names; `transcript_key(key)` answers for every tab |
| `known` | False when a generation exists and could not be read, so tabs may be missing |
| `looped` | the loop-driven and restart-recorded tabs; `None` when the loop store cannot be read |
| `stamps` | per key, `ConversationLog.file_identity` of its transcript; `None` without a file |
| `kept` | the entries of `keys` the restore builds |

The read has two halves, each in a worker thread. After the first, which reads the
registry, the tabs are owed (session.md "Requests naming a tab the startup restore still
owes"). The second stats each transcript once, orders the tabs and applies the budget.
With no more tabs than the budget, or an unreadable loop store, `kept` is `keys` and no
transcript is opened, so it can hold a tab that was closed or whose file is gone.
Past the budget the first lines are read (the log's metadata cache keeps them for the
restore): a closed, absent or unreadable tab takes none of the budget's places, and
after the last place only the exempt tabs above are kept. Chats made since the accept
take no place either.

A missing registry, and a damaged one with no usable `open_slots.json.prev`, mean no
tab was open (`known` stays True). There is no size limit: a very large registry only
makes the result land later, a waiting request gives up at its own timeout, and the
restore waits. The result describes the disk at the start and is never brought up to
date, so the restore still reads each tab's line right before it builds the tab, and a
chat closed or deleted meanwhile does not come back. Pinned by `test/test_boot_tabs.py`.

**What the restore builds, and in which order.** The chats on screen come first
(`dashboard/screen_restore.py`): right after the kept approval modes are read, and before
the start's own passes, it builds at most `SCREEN_TABS` (8) tabs. Those are the ones a page
shows or asked for, then the tab focused at the last shutdown, then the tabs visible beside
it; the last two are known from the first half of the registry read
(`boot_tabs.saved_screen`), before the tabs are ordered. Then the passes run
(`server_runtime/start_around_tabs.py`): the channel transcript merge, the Bot pass, the
folder labels, and last the memory preparation, which moves schedules onto the member ids
the Bot pass creates. While they run, only a tab somebody asks for is built. A Bot's or a
channel's chat is not built before they are over, because they can still change it. The
config and the agent map are read again after them. A chat on screen whose files are not read
in time ends this early part ("No file can hold the restore" below, rule 3). The pass below
tries that tab again, and only that pass tells anybody about a tab it could not read. In a
staged start this early part
runs before the rest of the gateway is loaded (`screen_restore.begin`), on the state the
gateway then keeps; `restore_screen` waits for the chat being built at that moment, goes on
from it and does for the chats that are back what needs the services (`on_restored`), so no
chat is built twice (`test/test_screen_ahead.py`).

The passes begin once the requests reading a tab that is back have their answer
(`answers_are_out`, at most `ANSWERS_WAIT_S`, 0.5 s): beside a pass that keeps a thread busy,
that answer takes several times as long. For the same reason the jobs of the start that no
person waits for are held until the passes are over
(`tab_restore.until_jobs_may_start`, `start_around_tabs._start_beside_tabs`), at most
`JOBS_HOLD_S`, 5 s: the enabled apps, the default installs, the sweeps, the change cards, the
comparison behind the Crew API's chat list events, the closes owed to a connected gateway.
Pinned by `test/test_screen_first.py` and `test/test_start_around_tabs.py`.

After that `restore_open_slots_async` builds
exactly `kept`, in order, and the tabs someone asked for (`owed_tabs.ask`: a click or any
request naming the tab, a send, a focus). An asked-for tab is built next, whatever the
budget; one asked for after the restore passed it over is queued again while the open-tab
pass runs. The rest stay in Older Sessions, which counts every tab still coming back as
open (`_open_row_test`), so no chat shows twice meanwhile and a bulk delete takes none of
them. Once each open tab has had its turn, the recent-session pass builds the filed and pinned
chats no registry lists, and the ones inside the window when `restore_sessions` is on
(session.md "Requests naming a tab the startup restore still owes"). It runs within the
open-tab restore (`then`), which waits for the slow chats of both, tells what neither could
read in one notice, and only then counts the registry as read to its end.

**No file can hold the restore.** A file can give no answer: one a scanner or another program
holds open, one only the cloud has. It can also answer and then be read very slowly, or stop
half-way. Every read of the restore runs in a worker thread of its own
(`dashboard/restore_files.py`), and seven rules say who waits for it and how long. Every
number is in `history_patience.py`, and nowhere else.

1. A file's time runs from the first read that asked for it, whoever that was. Its answer is
   its first bytes.
2. A pass over many files (the tab index, the listing, the order of the tabs) goes on without
   one after 3 s (`SILENT_AFTER_S`), because every other reader waits for the pass. One that
   has answered by then gets 15 s: its first search for a state line may be long. Since
   every reader waits for the pass, the time a chat waits for a pass is not counted as its file's.
3. The chats behind a chat wait 5 s for its files (`OTHERS_WAIT_S`), silent or slow, and only
   once, also for a file that several chats need. One on screen is then left to the open-tab
   pass. One in the restore goes on beside the others (`RestoreFiles.in_turn`), the filed ones
   included, and a chat somebody asks for is the next one built.
4. A file that has not answered after 15 s (`ANSWER_LIMIT_S`) costs its own chat its place,
   and no other. A pass or the screen that went on without it before changes nothing in that.
5. A file that has answered is slow, not silent. All files of one chat get 60 s
   (`READ_LIMIT_S`) together, and then cost it its place too.
6. Such a chat is missing, not closed: the key stays in the registry, `unrestored_slot_notice`
   names it, a warning in the log says which chat and which file, and a click reads it again.
7. Three such files (`SILENT_MAX`), in one try or in a row in one pass, are the folder, which
   does not answer: the restore has failed (`FolderNotAnswering`; session.md says what that
   means).

Files are counted, not chats: the one a read really had in hand (`history_patience.Reader`).
So healthy chats that need one stuck file, silent or half-way, are one, and they go without it
together. A stuck read keeps its thread, and the next chat gets another.

The page is sent each chat that is back before the restore waits for one beside the others,
and again after each of those: the paced list (`restore_batches.py`) goes out only when a chat
comes back, and there none may for a minute. The end of the restore, and with it the schedules,
the channels and every reader of the whole list, waits for the last of them. A chat of the
second pass whose read or build raises is handled as in rule 6, and so is a filed or pinned
chat whose line cannot be read. A line that could not be read when the chats were chosen,
whatever the read raised, is read once more at the chat's turn; when that fails too, the row
of the listing, made from the line a moment earlier, says whether the chat is one this pass
builds, and an older session stays where it was. A filed chat whose file gives no answer, and
of which the last run saved no head, is in no list, so nobody knows yet that it is open. The
pass lists again when the file has answered, beside the others (`_restore_late_sessions`). With
no answer in time it is not told as missing, because it may be an older session: the log names
the file. A folder that cannot be listed is a failure too: no row is not "every filed chat is
closed".

A leftover channel copy is a file its chat can do without. The start lists these copies, begins
the merge of each (`late_merges.py`), and waits for all of them for the 5 s of rule 3 at most,
whatever holds one up: a file, a lock or the write. What is not merged by then goes on beside
the restore, and all of it is known before a channel's chat is built. Its own chat waits for
its merges, and no other chat does. The end of the restore waits for all of them, open chat
or not: what starts then reads the channels' transcripts. A copy that is not read by then costs
its chat the turns only the copy holds, and the next start tries again. Both files of a pair
are read once, to their end, before a lock is taken, and neither is opened under the chat's
lock, so a stuck one leaves that lock free for every write to the chat. Only a copy with an
archive record set aside under its name is looked at once more there. The copy is retired under
the chat's lock too: a delete of the chat takes the copy's archived text only once the copy is
gone, so it waits for that. The merge is written only while both are still the files that were
read; one written to meanwhile is read again. Four merges run at once, so that they do not
use up each other's time, and two copies of one chat go in one after the other, by name. From its turn each has the 60 s of rule 5 in all, the locks and the
write included: its chat and the restore then go on, and it starts no write any more. A write
that is stuck itself replaces the transcript whole or not at all, and keeps the chat's lock.
The tab id the restore writes to that chat behind it is waited for as long at most, and for the
5 s of rule 3 when the chat is on screen. Of a cron chat's copy that may not be merged only the
first lines are read: it stays, and every start looks at it.

What is no chat's file has a limit of its own. The fold of the session tree, which the first
chat of a worker waits for, reads every session's log: after `FOLD_LIMIT_S`, 60 s, the workers
come back without their creator, as after a fold that failed (`RestoreReads.session_tree`).
The chats behind such a worker wait for it as in rule 3. Each of the start's passes has
`tab_restore.PASS_LIMIT_S`, 120 s, and is then left for the next start, as one that fails
is (`tab_restore.run_pass`).

The threads are not the loop's shared ones, so a stuck read takes no place from other work,
and they are not joined at exit, so it cannot keep the process alive. Pinned by
`test/test_restore_file_limit.py` and, with `open` itself stuck for an open chat, for a chat
closed long ago and for a file several chats share, by
`test/test_restore_silent_transcripts.py`.

**A chat closed or deleted while its start brings chats back stays so.** The page answers
long before the last chat is back, so the restore meets chats that changed meanwhile. A tab
it has built once and that has no slot now is not built again (`owed_tabs.was_built`), and a
close at any time since the accept stands (`boot_tabs.accepted_at`, compared with the close
tombstone right before each build), whatever the line says yet: the close writes `closed`
only after its own waits. A chat whose permanent delete is under way is not built
(`delete_in_flight`): that delete has already looked for the slot it must remove. It is
judged once more at the end of the pass, so a refused delete costs no tab; one still under
way then leaves the chat in the registry, not told, and it is read again when somebody names
it. Pinned by `test/test_closed_or_deleted_in_the_window.py`.

**The registry while the restore runs.** `_persist_open_slots` runs every 5 s from the start
on. Until the open-tab restore has ended, with the recent-session pass and the slow chats of
both, it merges: the keys on disk stay, and a chat opened meanwhile joins them, so a stop, a
kill or an in-app restart in those seconds loses neither. It also merges for the rest of the
process when that restore did not finish or the registry could not be read.
`_persist_context_snapshots` removes no reading while that holds, and never one of a tab in
`unrestored_slot_keys`.

**What the restore does once instead of once per chat.** Both passes share one
`RestoreReads` (`slot_persistence/restore_inputs.py`): the config is loaded once, in the
worker that reads the first chat, and the agent-to-model map is built only when a line has
no `model` key. A targeted rehydrate loads its config in its worker too. Each new slot adds
its own key to the published open-slot set, and a tab on another session (a cron or Task
Runner result) adds that session's key once its line is read (`_publish_saved_link`). One full
`_sync_dashboard_slots` ends the recent-session pass, and one follows each slow chat that
comes back later. `transcript_binding.alias_index` is open around both passes, so a new
slot's aliases are looked up instead of searched for among every slot; each entry found is
still checked against the live slot table. The recent-session pass reads
`list_sessions_status`, the rows of `list_sessions_indexed` and whether the listing is whole,
which leaves the listing index built for the first Older Sessions read. The restore starts no
agent process, so it takes no cautious-boot pause. Close and delete are still re-checked with
no await before each build, slots are still built on the event loop, and `open_slots.json`
stays the only record of which tabs are open. Pinned by `test/test_restore_reads_once.py`
and, for a slow chat, `test/test_restore_file_limit.py`.

**The open tabs' last rows are kept for the next start.** `<sessions>/.index/open_rows.json`
(`dashboard/short_list_store.py`, written by `short_list.save`, read by
`dashboard/short_list_boot.py`) holds one short row per open persistent tab, so a page
opened while the restore runs can list every session at once ("The short session list" in
learn-cron-dashboard.md). `open_slots.json` stays the only authority on which tabs come
back: a saved row is looked up only by a key the restore owes.

```json
{"v": 1, "rules": "<loaded_rules_marker()>",
 "dir": [mtime_ns, ctime_ns, size, ino, mtime_ns, ctime_ns, size, ino],
 "rows": {"<slot key>": {"s": [mtime_ns, ctime_ns, size, ino], "r": {}}}}
```

- **What a row may say.** `short_list_store.FIELDS` names each field with a type and
  length check, applied when a row is written and again when it is read; a default is
  left out. The time of the newest reply is one of them, so an unread chat is badged at
  once; when the person last read it is asked of the read store at each answer. Running state, queue, approvals, Trust, YOLO, answer options and source
  links are not in it: whoever can write the file could otherwise fake an approval or
  steer what the gateway reads with the owner's credentials.
- **Text.** The title and the last line are display text, redacted in full under
  `always_scan` whatever the owner's switch says. The file names the redaction rules it
  was written under (`history_index.loaded_rules_marker`) and is not used under others.
  Mode 0600, like the transcripts.
- **When it is written.** By the periodic flush after `open_slots.json`, at most every
  30 s while the same tabs are open, on the next flush when a saved tab was closed or
  is no longer persistent, and once more at shutdown. Never while the startup restore
  still owes a tab. A write that failed counts as none: the next flush reads what the
  file really holds and writes again.
- **Whose rows are in it.** A chat is on the record only when its slot, a mode change
  still on its way to the slot, and its transcript's own first line all say so
  (`_on_record`, `short_list_boot.shows_again`): a channel conversation goes incognito in
  the channel, on its transcript alone. The transcripts are looked at again whenever the
  directory moved, and at shutdown: a stat for each, and a read of the first line only
  where the file is not the one the kept row was made from.
- **A permanent delete** takes the chat's row out at once
  (`delete_routes._forget_saved_copies`), by the tab's key or by the transcript it runs
  on, which is not its own for a scheduled job's tab. It deletes the file whole when no
  reader can use it or it cannot be written again.
- **When the rows stand as they are.** `dir` is the identity the `sessions/` directory
  had while the rows were collected, followed by the four numbers of `.turn-state/` in it
  once there is one. While both still have it, no transcript was made, replaced or removed
  since, and closing a chat, deleting it or taking it off the record does one of the
  three. No turn of the dashboard started or ended either: it appends to its transcript,
  which moves no directory time, but its start and its end make, replace or remove its
  small file. So every saved row stands after a look at two directories. A row appended
  without turn state, such as a channel message, moves neither: the last line, its time and
  the unread mark can then be older until the live row comes. The same holds when the small
  file could not be stored, or the process died during a turn, after rows were appended. A
  `.turn-state/` that is a link or no directory takes no turn state, so no `dir` is written
  with one. `dir` is written only when both directories stood still from before the first
  transcript was looked at to after the last, and their last change is over 50 ms old (2.5 s
  on a filesystem that keeps whole seconds): a second change inside one clock tick would not
  show. The save at shutdown, which comes right after the last chats are written, waits those 50 ms out. A tab that
  closed while the others were collected gives no row. Past the restore budget this way
  names only the chats sure to come back (pinned, filed, or in the newest places less the
  ones an unnamed tab could take).
- **When each row is held against its transcript.** Without that proof, its `s` must equal
  the transcript's identity in `BootTabs.stamps`, for the keys in `BootTabs.kept`.
  Otherwise that one transcript's first line and its newest messages are read and the row
  made from them, keeping only the saved row's list stamps (`LIST_STAMPS`: which list the
  chat belongs in is not in the line). The last line, the times and the unread mark come
  from the messages by the live row's own rules (`slot_transcript.summary_of`), never from
  the file's time, so the list does not change its order when the live rows come. A chat
  whose line says closed or not persistent gives no row. With no file, as on the first
  start after an update, every kept tab is read this way; the lines stay in the log's
  metadata cache, where the restore finds them. The restore builds the first tab first,
  so this read starts at the last one and skips the tabs a list has shown by then. The first
  list of a staged start reads the first 40, and up to 40 more that the file has as pinned or
  filed (`pinned_or_filed`, which looks at no text and so asks for no rules), and leaves the
  others out. A tab
  saved with no transcript (`"s": null`) has no row: no start brings it back.
- **When the file is dropped whole.** A wrong version, other rules, more than 2 MB, or
  bad JSON. It is a copy that can always be made again, so it is written without an
  fsync and is in no backup.

A staged start answers from the same file before the history is loaded
(`dashboard/first_stage_list.py`) while the directory stands as it was saved, and otherwise
from the transcripts once it can read a chat (`first_stage_chat.list_from_transcripts`).

Pinned by `test/test_short_list.py` and `test/test_first_stage_list.py`.

The owners in `slot_persistence/`:

- `write_guards.py` -- the paired window/queue snapshot, the routing snapshot, the
  note-row filter, the line a full save folds, the delete witness with the
  lock-free `session_was_deleted` / `session_transcript_remains` probes,
  `_keep_owed_after_refusal`, and the guarded-write registry. New refusal paths.
- `metadata_codec.py` -- every slot field the metadata line carries, in one
  field-by-purpose table (`FIELDS`): how the full save and the empty-window merge
  write each key (`encode`, in the `LINE_ORDER` / `MERGE_ORDER` key order the
  bytes follow), and which reads take it back -- `RESTORE` (the open-tab restore
  and a targeted rehydrate, `_rehydrate_slot_from_history`), `RECENT`
  (`_apply_recent_session`) and `RESUME` (`chat_api/resume.py`'s
  `_hydrate_slot_from_history`, shared by History resume and the transfer
  import) -- through `slot_args` (the constructor keywords), `apply` (every other
  field) and `AppliedMeta.settle` (the fields that need the loaded window: held
  notes already delivered, the turn-in-flight marker, the title refresh mark). A
  purpose missing from a row is a declared asymmetry with its reason. Most
  SLOT-OWNED fields (whose absence a full save reads as cleared) are read by
  every purpose, so a hydration does not leave a slot-owned value at its default
  for the next save to write back over the persisted one: the open-tab restore
  keeps a custom tab theme and a History resume keeps the memory store, artifact
  binding, held notes and queued prompts. The asymmetries that remain are
  deliberate, each a value NOT safe to read back from the line on that path: the
  remote-execution binding (startup only, so an old relay chat comes back a
  read-only archive); the creator attribution, app scope and channel link a
  resume re-derives from a corroborating source rather than the agent-editable
  line (an app resume never reads the link, so its token cannot bind the slot to
  an unauthorized channel session; a restored link moves the history key, so
  the resume joins a live alias's transcript binding with `bind_transcript`
  before it publishes); the ``tab_id`` a resume keeps FRESH per slot
  object, because it is the per-writer ownership mark ``_line_is_this_slots``
  reads and a resume can run while the original slot is still live (two slots
  sharing one id would let the old slot's rows-only save rebuild the resumed
  slot's line); and the theme-consent pair a resume reads beside the theme. A
  JSON `null` origin reads as no origin. A line with no `created_at`, read off
  disk, gives the slot its transcript's first row's time
  (`metadata_values.first_row_created_at`), which the slot's first save writes, so
  the chat keeps one creation time across reopens and restarts; its identity
  (`_disk_meta_created_at`) stays empty. An async reader (the two restore drivers,
  the async rehydrate, a History resume) reads that time off the loop with its other
  prefetches and hands it over as the purpose's `first_row_at`. The value
  checks a read applies live beside their rows, among them the title state, the
  auto-compaction threshold, the dismissed source links, the model and effort, the
  retired modes and the color. The model and effort go through one shared
  `_restore_model_fields`, which the restart loaders, History resume
  (`chat_api/resume.py`) and channel surfacing (`channel_slots.py`) all call, and
  `agent_kind` (`member` or `template`) restores through its codec row on every
  read the table serves. Outside the table,
  `channel_slots.surface_channel_session` and the cron binders still read a few
  fields of the line by hand; the channel surfacing takes the tab's pin, colour and
  mute through the codec's readers (`tab_marks.seed_tab_marks`).
  The open-tab restore marks a tab `channel_origin`
  from the line's flag or its own link, and the History resume from a link or the
  flag the fresh re-read holds; neither marks a tab whose own link is a `cron:`
  key (`restore_inputs.is_cron_link`). That is a job's tab, never a channel's,
  even when its line carries the once-flag from an earlier wrong read: the flag
  stays on disk and is not read, so `GET /v1/crew/chats` keeps listing the job's
  chat after a restart or a reopen (`test_cron_tab_channel_origin.py`). The History resume
  also leaves unmarked a task's review tab, whose own link is a `taskrunner:` key
  (`restore_inputs.is_task_review_link`), when its line names no app, so that chat stays
  listed after a reopen; a review tab whose line names an app keeps the mark
  (`test_task_review_tab_channel_origin.py`). New slot-owned metadata fields (a row, its key in
  `LINE_ORDER` / `MERGE_ORDER`, and in `SLOT_OWNED_META_KEYS` when absence must
  clear it) and new validation of a persisted slot field.
- `metadata_line.py` -- what a save folds against the line on disk before it
  encodes: the full-save line (`build_full_line`), the empty-window merge
  (`merge_empty_window`), the `memory_mode` ratchet and its worker-to-loop
  witness, `last_user_at`, the bounded dismissed source-link line
  (`_capped_dismissed_line`), the held-note retirement and the rows-only
  deferral. New rules about what a save keeps from
  the line it replaces.
- `transcript_merge.py` -- the frozen prefix, the foreign-append merge and its
  time-ordered interleave, the dedup and rewrite archives, and the composed
  payload (`compose_payload`). New rules about what a save keeps from the file it
  replaces.
- `message_entries.py` -- the persisted-row projection
  (`_build_message_entry_uncached`) and the restored-variant attach. New fields a
  persisted row carries.
- `restore_inputs.py` -- the restore-time reads and screens: the agent-to-model
  map, the restore config, the open-tab snapshot and its key screen, the committed
  agent, the recent-session key map, the delete-during-read witness, the app-owned channel-row screen, the
  crew-log fold a restored `created_by` is checked against, and the MCP-app claim recovery. New
  restore-time reads.
- `metadata_values.py` -- what a metadata-line value must satisfy before a
  restored slot takes it: the title state, the clamped compaction threshold and
  turn time limit, the dismissed source links, the retired modes, the model and
  effort, the app-agent binding's shape (`_restore_app_agent_owner`), the
  fail-closed remote-execution marker (`_restore_executor`), and a fork child's
  bounded parent key (`_restore_fork_lineage`) and fork point. New validation of a
  value read back from the line. `session_title_notice` is checked by its own
  reader, `read_title_notice` in `dashboard/app_title_notice.py`, the module that
  owns the record ([app-kit-platform §18m](app-kit-platform.md)).
- `takeover_ordering.py` -- the rewrite-vs-takeover rules a save and a reopen
  consult: the dispatch basis, the truncation claim scope, the overtaken-rewrite
  refusal, the close tombstone gate and the deferred dismissal. New ordering
  rules between a truncating save and a same-key takeover.
- `turn_marker.py` -- the turn-in-flight marker's validation and reconcile. New
  rules about a turn a restart did not see finish.

The orchestration runs on the facade's globals because tests patch its names there
and test fixtures reset its process state there; the gates that read its text (the
off-loop restore reads, the fence-to-registration order and the recreate-won guard of
the save, the transcript plumbing list, the member-store vouch) read the part that
holds it. Every project name the facade bound is still importable from it, and the
owners read every name a test rebinds on it through it at call time;
`test/test_chat_persistence_composition_contract.py` pins both, plus the bytes a
save writes. It also pins the placement rules: the package holds exactly the composed
owner modules and its `__init__` imports nothing; each name lives in exactly one owner;
no owner imports another owner or the facade's rebound names, and owners reach the
facade as a module at call time; the facade imports every owner last.
`test/test_chat_persistence_parts_composition_contract.py` pins the parts: each
composed function and method runs on the facade's globals and reports it as its
module, every global one reads is bound on the facade, nothing but the facade imports a
part, no part binds the facade's process state, async functions sit only in parts
the off-loop gate reads, and only the save transaction dispatches a save.

`_save_slot_to_history` persists dashboard chat slots. It models the session
file as a **frozen prefix + live window** so on-disk history is never
overwritten or truncated — a slot that restored only the last ~500 messages can
no longer destroy older turns.

- **Frozen prefix**: the first `slot._disk_older_count` on-disk message lines —
  the turns OLDER than the in-memory window (set at restore/resume/rehydrate
  from `len(disk) - window`). A save never changes their count or order,
  except after a size rotation by another writer: the slot records the
  `rotation_generation` that count was taken under (`_disk_older_generation`),
  and a save that finds another one under the lock counts the prefix again
  (`write_guards.prefix_rows_after_rotation`: the rows above the last copy of
  the window's first row, else above the first copy of another window row, 0
  when no window row is left, every row when no window row was saved yet;
  never more than the count), so the rows the rotation kept are not written a
  second time above the window. That save lowers the count and records the
  generation it wrote; a rewind's or a regenerate's own snapshot save that
  counted again leaves both to the next save. The
  one change it makes to their bytes is the **file-change copy bound**
  (`transcript_merge._file_change_prefix_bound`), applied when the prefix is
  read from disk and never on the cached fast path or a rewrite save. After a
  committed save `slot._frozen_prefix_cache` holds where the prefix sits in the
  file it wrote (`transcript_merge.prefix_range`: byte offset and size), not its
  text, and the fast path reads that range back (`read_prefix_range`); a range
  that does not read back as whole UTF-8 lines takes the full read instead.
  Where text writes add no `\r` (`streaming_supported`), a save that cannot
  append copies the prefix bytes from the file into the staged replacement
  (`PrefixSource`, `StreamedPayload`, `write_payload`) instead of holding them
  as text, and builds only the rows after them. After another writer rewrote the
  metadata line or appended rows, the prefix this slot wrote is found again by
  the CRC-32 recorded with it, and only the rows after it are read and scanned.
  The copy refuses a prefix whose CRC or file identity changed under it. A
  prefix that changed, a file with a `\r`, Windows, and rewind, regenerate and
  fork saves keep the whole-file path. The
  cache written before the write keeps the text, so a failed write retries on
  the same bytes. A row
  older than the chat's newest `session.file_changes_keep_turns` rows carrying
  `meta.file_changes` (default `0`, which turns the bound off and keeps every
  row's copies) loses each entry's `before`/`after`
  text and its `before_blob`/`after_blob` snapshot-store ids, and keeps everything else, with `content_omitted: true` and
  `omitted_reason: "older_turn"`, which the card renders as "File only" plus one
  sentence. Rows in the in-memory window count towards the newest N and are
  never changed. The changed rows' original lines are written to the session
  archive (`reason="file-changes"`, which `read_rotated_messages` never serves
  back) BEFORE the payload uses them, and `_archive_lines` syncs the archive
  file and its directory before it returns, as it does for every reason; a
  failed archive write keeps the prefix as read and the next prefix read
  retries. A crash after the archive write and before the transcript replace
  leaves the rows whole, so the next uncached prefix read archives them again:
  a duplicate archive file, never a lost row. The prefix is
  cached on the slot keyed by the file's `(mtime, size)` and
  `_disk_older_count`, together with the foreign lines that save kept, so a
  steady 5s flush is O(window), not O(file size).
- **Live window**: all of `slot.messages` (small, bounded by the 10000-message
  cap). A save whose file, metadata line and saved rows are unchanged since its own
  last committed write appends only the new rows (`transcript_merge.appendable_tail`).
  A caller's snapshot that retires no row (`retired_rows=[]`, a decision card's answer)
  only adds rows, so it is written the same way and does not advance
  `rotation_generation`.
  Only rows a save writes are compared (`dashboard/row_digests.py`): the pieces of a
  streaming reply and a turn's `done` come and go without a line in the file, and a
  trim at the cap moves the count of file lines. `row_digest` feeds its hash at most
  2,047 bytes at once, because `hashlib` lets go of the GIL for more and the save,
  which holds the transcript lock, would wait for it behind every busy thread after
  each long row. A write of the first line alone by
  this process (a memory pass claiming or renewing its lease, or its last write, which
  marks how far it read and drops the lease) replaces the file but keeps its rows, so
  `history_line_writes` notes it and the next save still appends. The note holds no
  text: the save reads the line from the file. Such a write may be put in place
  unsynced, so a save that has no new row to append still syncs the file. A line write that
  rebuilds the file from text is not noted, and one that took in rows of another writer is
  noted from the file with those rows on, which the save does not know, so the save writes
  whole. A tool row saved while its call still ran, and a
  reply saved before its last word, can gain the rest later without a whole rewrite
  (`dashboard/late_results.py`). The save puts what the row gained on the next new row,
  as `meta.crew_tool.late`, and appends; `history_late_results.py` puts it back on its
  own row, the nearest one before it that lacks it, for every reader that shows or searches
  the whole row. An app's copy of a transcript has each result on its own row (`file_copy`).
  One gate, `history_late_results.fitted`, says which result may be written this way, and
  every reader in the gateway asks it before it puts one back: the row's id is at most 64 letters, digits,
  `-` or `_` (the gateway makes them itself, `m-` and 16 hex digits, whatever id the engine
  gives the call), and the row with its result is within the record limit. What does not pass
  is written with the whole file, and no reader puts it back. An id that two rows of the
  window have is written whole too. A result too big for one appended line makes the save
  write the whole file as well. A fork takes from memory what a row gained since the last save. The guard that rules out sensitive
  sessions also reads the titles a row carries. With no new row the periodic
  flush of a running turn waits for one, longer the bigger the file and about a minute at 50 MB, then
  writes the file whole. A close, a fork, a stop and the end of a turn do not wait, and
  every whole write moves each result to its own row if it writes that row itself. A row
  it copies unchanged (the frozen prefix) keeps its result on a later row, or gets it when no
  later row has room. A result is on a later row only while its own row is in the live file:
  a rotation moves each result to its own row before it cuts the file (`settled`), so the
  archive is read as it is, and for a row that was archived before its result was saved
  nothing is written. An earlier release shows such a tool row without its result, and such a reply
  without its last word.
  Every other save **re-serializes the window in full**.
  Re-serializing the whole window is what makes in-place edits (stop-event resolution `stopping→stopped`,
  file-change chips, mcp_oauth banner completion) and any reordering done by
  `_flush_segment` (which moves a trailing `stop_event` to land AFTER the
  finalized assistant reply) persist correctly — there is no fragile position
  counter to drift.
- **Default save** (flush loop, close, folder/tag/title changes) writes
  `metadata + frozen_prefix + serialize(window)`. It is always a superset of
  what is on disk, so it archives nothing and skips the O(file) diff read.
- **`slot._disk_window_len`**: count of window messages the last save wrote to
  disk. Memory trimming (`_MAX_SLOT_MESSAGES`) may fold a leading window message
  into the frozen prefix only for messages actually persisted
  (`min(excess, _disk_window_len)`); an unpersisted overflow is logged rather
  than silently counted as on-disk. `_disk_older_count` advances by the DURABLE
  rows of that persisted part only: it counts transcript lines, and a transient
  row is never written as one, so counting it would pull the first window row
  into the prefix and the next rewrite would write that row twice. A fold that
  lands while a save writes (`slot_transcript._fold_head`) is subtracted when
  the save commits (`write_guards.saved_rows_still_held`, rows matched by
  identity), so the folded rows are not counted as the window's on-disk part.
  A native clear (`_keep_cleared_turns`) saves the slot, then folds the same
  way, up to the row that was last before the save, the rows `_disk_window_len`
  counts as saved (normally all of them) and, when no row stays in the window,
  the other writers' lines `_frozen_prefix_cache` holds. When a row stays beside
  such lines it folds nothing: the save merged them among the window's rows by
  time, so no count of rows is the boundary, and every row stays in the window
  for the next flush. The folded turns are then read from the transcript like
  any folded row. A refused or failed save does not raise that count, and the
  rows past it stay in the window for the next flush, as do the rows that
  arrived during the save.
- **Idle window release** (`dashboard/slot_window_release.py`): the flush loop,
  at most once a minute and after its flush, folds every saved row older than
  the newest `_WINDOW_ROWS` of a slot idle for ten minutes into the frozen
  prefix (`_ChatSlot.release_saved_head`), so a long-lived slot holds what a
  restart would load for it. Nothing is written. It runs only when the whole
  window is on disk (`_disk_window_len == len(messages)`, not dirty), alone in
  its region of the file (the last save left an `_append_basis` for this
  window and this prefix, which a save that kept another writer's rows never
  does, so the line count from the front is the real boundary), and no
  Regenerate swap, owed truncating rewrite or guarded metadata write is in
  flight, and skips a slot that is closing, under construction, pending or
  running a turn. Like a restore, it re-bases the title refresh mark against
  the user turns the window still holds (`_rebase_rehydrated_refresh_mark`);
  the cap trim does not, because its window length stays at the cap. Older
  pages are read from disk as for any restored slot; the
  freed heap goes back to the OS through the heartbeat's heap trim.
- **`slot._disk_older_durable_count`**: the durable-only position base — how
  many non-transient rows (`state._TRANSIENT_ROLES`) have left the window off
  the front. Maintained at every site that sets or advances
  `_disk_older_count` (restore/resume/rehydrate/channel rebuild recompute it
  from disk through `dashboard/restored_rows.py`, the durable rows a size rotation
  archived included, and set `_disk_older_rotated_rows` to that part, so
  `_disk_older_count` stays relative to the live file. The archived count comes
  from the chat's record, `rotated_durable_count`, read before the live rows
  and again after them when the live file changed, so that no rotation ran between
  them; a segment recorded without its transient rows is searched for a transient
  role once; when the record does not vouch, the
  archive is read once against the same live rows, and an archive that cannot be
  read is logged as an error and counts the rows that still read back. When a tab is a
  chain of files and a later one rotated, that file's archived rows lie between the live
  rows of the two, so the window starts no earlier than the live rows after the last
  archived one (`restored_rows.window_start`). The earlier files' live rows count in the
  base and in `_disk_older_chained_rows`, not in `_disk_older_count`, and a reader that
  indexes the chained live rows adds them back (`restored_rows.chained_older`). The trim path advances it by the durable rows in the WHOLE
  evicted slice, unpersisted overflow included — it is a position base with no
  disk contract, so an uncounted lost row would silently shift every later
  position). It exists for absolute message positions
  (`session_control.read_messages`), never for save-model arithmetic — the
  save's frozen-prefix contract stays on `_disk_older_count`.
- **Single-file only**: the save touches `_path(history_key)` and never reads or
  writes sibling files. `tab_id` is 1:1 with a file (fork creates a fresh slot
  with its own file), so chaining is untouched and legacy no-tab_id sessions are
  never merged with unrelated sessions.
- **Fork point identity**: response-level forks prefer the selected row's stable
  `meta.mid` (`at_message_id`) and resolve its visible-message position against the
  complete chained transcript inside `chat_fork.py`. The id takes precedence when a
  request also carries the loaded window's `at_message_index`; a missing id is treated
  as stale and a duplicate id as ambiguous, so the handler never guesses a cutoff.
  Modern sessions therefore fork without loading earlier pages into the browser.
  Pre-id transcript rows retain the index path, which the frontend enables only after
  loading the full visible history. Restore paths preserve a missing legacy `mid`
  rather than minting an in-memory-only identity that full-history operations cannot
  resolve. The index and the cut count only user and assistant rows; an ordinary fork also copies, in place with its stored `cls`,
  each row `chat_regenerate.opens_turn_without_person` names (a sub-agent report, a wake, a turn-opening `inject` row; past the
  slot's row cap the oldest give way, counted as the fork's `openers_omitted`). The child's first cold start replays the copied openers in place, as the source's does.
- **Edit point identity**: `rewind` and `edit-resend` take the same optional
  `at_message_id`. In a chat with no archived rows the prompt is placed by its
  `ts` or its index. In a chat with archived rows it is placed by the id alone, and
  `dashboard/rotated_edit.py` first reads the files: one live user row carries the
  id, every row after it has an id, and none of those ids is in a rotation
  segment or in another file of the chain. Any other answer, a request without an
  id included, is 409 `rewind_rotated_chat`. The save asks again under the
  transcript lock (`expected_live_tail`) that the files are the ones read, so the
  cut drops only live rows and changes no rotation segment. The dropped rows go to a
  `compact` segment, as in any edit. A chat rotated while its tab was open refuses
  until the tab's next save records the rotation. A `rewind` of a rotated chat whose
  sub-agents are attached is refused before the conversation swap, which a refused
  save could not undo.
- **Fork point record**: the child keeps where it was cut on its own metadata line:
  `fork_point_mid` and `fork_point_ts` (the `meta.mid` and `ts` of the parent row the
  cut sits after — the selected row, or the last user or assistant row of a whole-transcript fork that is
  not a hidden reply; if every visible row is one, the last row is kept) and
  `fork_direction` (`head` | `tail`). They are slot-owned keys read back on every
  hydration purpose. `slot_persistence/metadata_values.py` holds the one bound both the fork and
  the read apply: a non-string, empty or over-128-character value, or an unknown
  direction, is recorded and read back as none. The parent's transcript (`pages/chat/forkPoints.ts`) matches
  `fork_point_mid` against its rows, and `fork_point_ts` only for a child that recorded
  no id. The index matches `forked_from` to the parent's
  `linked_session_key` when bound, otherwise `dashboard:<slot key>`. Whole-transcript
  forks skip an assistant reply the chat hides when choosing the point (only
  format characters or whitespace in its text and every variant, no file changes:
  `isHiddenInvisibleAssistantRow` in `website/src/utils/invisibleText.ts`, mirrored by
  `preview_text.hidden_invisible_assistant_row`); the copied rows are unchanged.
  Explicit cuts keep their selected row. Split View passes its existing open-full
  path to each pane's session opener, so the fork-parent tag opens the parent
  through that path. As a link the tag sits in its own group behind a divider in
  the pane's title row (`max-two-buttons-per-row`).
  A promotion ("Keep this chat") records none: a kept copy is not a branch.
  A fork made before these were recorded carries neither and marks nothing.
- **Tail-only fork** (`direction="tail"`): copies only the rows after the cut (`visible[at_index+1:]`
  and the turn openers between and after those) into the new slot instead of the head `visible[:at_index+1]`. The head is
  always dropped -- there is no summarize option. Gated server-side by
  `dashboard.tail_fork_enabled`; if the gate is off, a `direction="tail"`
  request falls back to a normal head-fork instead of erroring. The source
  slot's history file is untouched, so the head stays archived in the parent.
  While the gate is on, the dashboard's message menu lists "Fork with earlier messages"
  beside the plain entry: the plain entry sends `direction="tail"` and this one
  sends `direction="head"`. With the gate off the plain entry already forks with
  history, so the menu lists no second entry.
- **Fork with another model**: the same message menu lists "Fork with another
  model" after the fork entries once the fork point resolves. It sends the
  `direction="head"` request "Fork with earlier messages" sends, then opens the new
  chat's own composer model picker, so the model and its effort are picked in the
  one combined control and land through `POST /api/chat/slots/{slot}/model` like
  any pick; the fork request carries no model. The picker opens only when the new
  chat is the open one once the switch lands; if the person opened another chat
  meanwhile it stays an ordinary fork. Until a pick the child runs on the parent's
  model and effort, and a pick on a child with copied history appends the usual
  model-switch notice row. The agent `session_fork` path is unchanged.
- **Fork as incognito / Fork as temporary**: the same message menu lists, after
  "Fork with another model", one entry per mode stricter than the open chat's
  (`stricterForkMemoryModes` in `website/src/utils/forkMemoryModes.ts`): a
  persistent chat offers both, an incognito chat only "Fork as temporary", and
  a temporary chat neither. Each sends the `direction="head"` request with
  `memory_mode`, and the new chat shows the usual incognito or temporary badge
  from the response's `memory_mode`.
- **Fork into a new folder**: the same message menu lists "Fork into a new
  folder" last among the fork entries, for a chat that runs on this machine whose
  project is a git repository's own root (the project-git probe the follow-up
  card reads), when the gateway's dashboard config answers the read-only
  `fork_worktree: true`: an older fork route ignores `worktree` and forks in the
  source's folder. Its line says a new chat starts in a copy of the project
  folder, placed in the folder that holds it. When the project has changed
  files, a line under it counts them as not copied (`ForkWorktreeChangedLine`):
  each time the menu opens it reads the status the Git panel reads
  (`['git-status', project]`), counts a path listed staged and unstaged once,
  reads `N+` when that listing is cut, and shows nothing while the read is
  pending or after it failed. The menu stays open on
  the entry, reading "Forking…", until the fork settles; a too-large refusal
  names the entry. It sends the `direction="head"` request with `worktree: true`, and
  the new chat opens in its own worktree of that project
  (`chat_fork_worktree.py`): a new `fork-<8 hex>` branch at the commit the source
  checkout's `HEAD` names, in `<parent>/<repo>-wt-fork-<8 hex>`, made by
  `handlers/worktree.create_worktree`, the one writer `POST /api/worktree/create`
  runs, for the same callers (`deny_non_dashboard_caller`). The copy holds that
  commit only: the source's uncommitted, untracked and ignored files stay in its
  folder, and nothing there changes beyond the branch and worktree records `git
  worktree add` writes in the shared repository. `fork_slot` makes the worktree
  after every transcript check and before the mint, so a refused fork leaves none;
  a refusal after it (the source changed under the fork) keeps the worktree. The
  child's `project` is the worktree, marked as a picked folder
  (`_project_picked`). The copied rows name the source's absolute paths, so the
  `[PROJECT]` line of a chat whose project is such a copy also names every folder
  its rows came from, the source and, for a fork of a copy, that copy's own
  source: a path under one of them in earlier messages means the same path under
  the copy, the agent edits files only under the copy, and the source's
  uncommitted changes were not copied (`context_assembly/turn.project_line`).
  `fork_copy.sources_of` reads them back from the copy's own name, a linked
  worktree `<source>-wt-fork-<8 hex>`, naming each folder up that chain that
  still holds a checkout beside it, so
  nothing is kept per session, and the note goes out with the line in its
  delivery slot: again after a restart, a cancelled turn or a compaction.
  Nothing removes the worktree: deleting either chat keeps it and its branch. A
  non-boolean `worktree` answers 400 `invalid_field_type`. A caller with the
  internal secret that is not the owner's dashboard answers 403 `owner_only`,
  audited as `worktree_create`: `/api/chat` admits that secret, and
  `POST /api/worktree/create` never receives it. Every other refusal of the
  worktree, a source with no project included, is the route's own; a repository before its first commit answers 400 "This project has no
  commit yet. Commit once, then fork again.", the line the fork's notice shows. The
  plain fork, the agent `session_fork` path and promotion are unchanged.
- **Pinned forks**: a dashboard fork of a pinned session is pinned too, so it
  stays beside its parent in the pinned group. `dashboard.fork_inherits_pin`
  (default true) gates this; when it is false the fork starts unpinned. Agent
  `session_fork` children are never pinned either way.
- **Fork inherits `memory_mode`, and never loosens it on its own**: an
  incognito or temporary session forks like a persistent one, and the child is
  born with the parent's mode -- passed to `get_or_create_slot` at creation so
  the child's `dashboard:` key is registered restricted in the same step,
  never stamped on afterwards. There is no `slot_not_persistent` refusal: one
  would buy no privacy, for the reason the titling section below gives -- the
  parent's full transcript is already in its session JSONL, and a fork copies
  transcript while engaging neither guarantee the modes make (`is_restricted`,
  `blocks_reads`). What an ORDINARY fork must not do is produce a child LESS
  private than its parent -- a persistent child of a restricted parent would
  hand no-write content to consolidation. The body's optional `memory_mode`
  may therefore name the parent's mode or a stricter one in
  `execution_context.MEMORY_MODES` order (persistent, incognito, temporary).
  `chat_fork_memory_mode.fork_child_memory_mode` decides it in `fork_slot`
  before the transcript snapshot: a looser mode answers 409
  `fork_memory_mode_looser` (SEL `denied`) and a value outside the three 400
  `invalid_memory_mode`, with no child. A stricter mode is passed to
  `get_or_create_slot` at birth and bound through `ExecutionContext.with_mode`,
  which only tightens. Without the field the parent's value is the only
  source. Promotion (below) is the one deliberate, consent-gated exception,
  and it ignores the field. A temporary child still receives its copied turns:
  `build_session_context` assembles the thread-history block before any
  `blocks_reads` gate. The response and the `chat.slot_fork` audit event both
  report the child's mode: the inherited or stricter requested one, or for a
  promotion the forced one. The inherited value
  is validated against `VALID_MEMORY_MODES` before the child is allocated:
  rehydration copies the transcript header's `memory_mode` onto the slot as
  written, so a hand-edited or partially written header can leave a value
  outside the allowlist on a live parent, and passing it through would raise
  out of the slot constructor as a 500. The fork instead answers 409
  `fork_source_memory_mode_invalid` (SEL `denied`), and no child exists.
  This refusal precedes execution-identity and database lookup, preserving the
  named mode error even when the source's other metadata is unavailable.
- **Promoting an ephemeral session** (`POST /api/chat/slots/{slot}/promote`,
  `chat_fork.api_chat_slot_promote`): "Keep this chat" turns an
  incognito/temporary slot into a persistent one. The ephemeral transcript is
  already written to History (see
  `docs/decisions/2026-09-25-incognito-and-temporary-chats-keep-their-transcript.md`),
  so the chat is never lost; what the mode withholds is everything derived from
  it (memory, summaries, search, consolidation), and `is_incognito_transcript()`
  (below) is the gate for those readers. Promotion is a THIN wrapper over the
  fork machinery above: it passes an internal-only, keyword-only
  `_promote_from_ephemeral=True` to `api_chat_slot_fork`, the ONE consent-gated
  exception to the mode-inheritance rule the bullet above describes. The child
  is bound through `ExecutionContext.promoted_to_persistent()`, the only method
  that loosens a record's mode, and is created as a `persistent` slot.
  The copy is an ordinary fork in every other respect: the same save, the same
  failure handling and the same whole-fork capacity guard (`fork_corpus_too_large`
  above `_MAX_SLOT_MESSAGES` rows, with no slot created). The new slot is a HEAD
  fork of the ENTIRE transcript, and any body field that would narrow the scope
  (`at_message_index`, `direction`, `mode`, `prompt`) is discarded before
  parsing, because the confirmation dialog promises the whole conversation is
  copied. Unlike an ordinary fork it keeps every persisted renderable row
  (a Stop notice, a compaction card, an error row), preserves each row's stored
  `cls`, and re-stamps a copied App Kit note to the kept session's key. It is
  titled `"↳ Kept: <parent title>"` (a short prefix so the parent title stays
  visible in the truncated sidebar row) and keeps the parent's title rather than
  scheduling an automatic one. **Fork, not in-place header rewrite**, by design:
  rewriting `memory_mode` on the existing transcript would make every earlier
  turn, sent when the user believed the session was private, retroactively
  eligible for memory, summaries and search, a scope the confirmation dialog
  cannot honestly describe up front. Forking leaves the ephemeral ORIGINAL
  untouched (still incognito/temporary, still excluded from those readers). An
  already-persistent slot refuses with `slot_already_persistent` (400). A
  successful promotion is SEL-audited as `chat.slot_promote` (`outcome=allowed`,
  `resources` includes `promoted_from=<incognito|temporary>`); every refusal path
  shares the same operation name so a promote attempt is never misattributed to
  a fork one. **Owner only:** the route requires `is_owner_dashboard_request`. An
  app credential for a slot it owns, an unplaceable internal-secret caller and a
  non-owner dashboard user are refused (`promote_requires_dashboard_user`, 403,
  SEL-audited) before delegating. An app credential for a slot it does not own
  never reaches the handler: the slot-ownership check answers `slot_not_found`
  (404) first, the same as for any other route. There is no MCP tool,
  no CLI command and no other endpoint that can reach
  `_promote_from_ephemeral=True`.
- **Member fork identity**: a V2 fork also inherits the parent's canonical
  execution context before the child receives copied history. The captured
  member/store identity must be valid; missing, damaged or mismatched identity
  refuses routing. Ordinary owner/app authorization is checked independently.
  Persistent, incognito and temporary forks keep
  their existing mode guarantees, and Global or named V1 history is never
  relabeled as private V2 by forking it.
  Cancellation waits for an in-flight binding publication before removing the
  empty child. Any published assignment remains attached to that unique key,
  including after a later save failure, so partial history cannot lose its
  recorded owner. This can leave an unused session identity record.
- **Consistent transcript snapshot** (`dashboard/transcript_snapshot.py`): the fork,
  the transfer bundle (send and file export) and the bounded slot-detail page read
  the durable rows off the event loop and pair them with the window rows not yet on
  disk through one call, `read_consistent_transcript(state, slot, purpose, read, *,
  persist=, rewrite=, discard=)`. It observes the slot on the loop, awaits the
  caller's `read`, observes again, and keeps the attempt only when the purpose's
  witness fields held still; otherwise the attempt is spent. All three share one
  budget, `SNAPSHOT_ATTEMPTS` (the save's own `_FLUSH_SNAPSHOT_RETRIES`, 4), and
  spending it raises `SnapshotUnstable` (re-exported by `session_transfer`). The
  differences between the readers are one table, kept as each reader behaved:

  | Purpose | Witness | Pending rewrite | Boundary ahead of the window | Dirty slot | Deleted session |
  |---|---|---|---|---|---|
  | `FORK` | boundary, `_dirty_gen`, length, `_disk_older_count`, `_dirty` | saved through the fork's `rewrite`, then retried | capped restore merges from `_resumed_count`; otherwise `persist` and retry | read as is; the tail carries it | the fork checks after the snapshot |
  | `TRANSFER` | `_dirty_gen`, boundary, length | refused before and after the read | refused | `persist` before every read | refused before and after the read |
  | `PAGE` | `_disk_older_count`, durable older count | read through | read through | read through | not checked |

  `PAGE` leaves `_dirty_gen` out because every row of a running turn moves it: held
  still, it spent all four attempts and the page fell to the full reader, whose cost is
  the whole transcript. The page captures the window on the loop, makes its whole read in
  one hop, and captures the window again. When neither the rows, nor `_dirty_gen` (an
  edit in place), nor the newest row's text (a streamed one) moved, the page stands.
  Otherwise it is composed again from the second capture over the disk rows already read,
  the order the full reader has, so a row added during the read is in
  the page. A trim still spends the attempt, and so does a row that left the window during
  the read (a rewind, a regenerate): the disk rows already read would bring it back.

  The read and the saves stay with each reader -- the fork's plain chained read and
  its guarded truncating rewrite, the transfer's derivation-seam read and assembly,
  the page's bounded reader -- and a reader answers a refusal in its own terms: the
  fork 503 `fork_snapshot_unstable` / 409 `fork_source_deleted`, the transfer
  `SnapshotUnstable`, the page by falling back to the full reader. A new consistent
  reader of a slot's transcript adds a purpose row there.
- **Concurrency**: `_flush_dirty_slots` runs the save in an executor thread while
  `_run_chat` mutates `slot.messages` on the event loop. `slot._lock` is an
  asyncio lock (unusable from the thread), so the save instead takes a
  consistent snapshot: it reads `_disk_older_count`, snapshots
  `list(slot.messages)`, and re-checks `_disk_older_count` (bounded retry) so a
  concurrent trim cannot interleave with the read-serialize-write. The durable
  queue is read in the same stretch and the pair is proven, not assumed (see
  Queued prompt durability in `session.md`).
- **Explicit-snapshot pairing (`expected_disk_older_count`)**: a caller that
  freezes its own `messages` snapshot on the loop and then awaits the save cannot
  use that retry — the snapshot is already frozen, and the counter the worker
  reads belongs to a later moment. A trim at the window cap in that gap credits
  the trimmed rows to `_disk_older_count`, so the write emits them twice: once in
  the frozen prefix it now claims, once at the head of the still-frozen snapshot.
  Such a caller passes the counter it observed in the SAME synchronous stretch as
  the snapshot; the save refuses on drift (returns `False`, writes nothing) and
  the caller answers its retryable refusal. The rewind boundary transaction does
  this and re-adopts the same boundary at its commit, since the commit puts the
  pre-trim window prefix back, together with `_disk_older_durable_count`, which
  the trim advances beside the boundary — leaving either advanced counts a row as
  having left the window front while it is back inside it. A trim landing after
  the worker read the boundary cannot be refused (the correct file is already
  written), so both are corrected at the commit instead. Neither is stamped by
  the save, so the pre-await values are the file's truth in every interleaving.
  Any other caller that freezes a snapshot across an await owes the same pairing;
  `save_slot_off_loop` forwards the parameter to the worker's save.
- **`_disk_window_len` is deliberately left possibly SHORT after such a trim, and
  the direction is the whole argument.** The save stamps it *absolutely*, so a
  trim landing BEFORE the stamp has its decrement erased while one landing after
  it does not — and the commit cannot distinguish the two without the count the
  save actually wrote, which is not `len(snapshot)` either (a note row authorized
  elsewhere is filtered out of the write, so the snapshot can be longer than the
  file's window region). Over-claiming is the harmful direction: a later trim then
  credits rows to the frozen prefix that the file does not hold, and the next save
  re-emits window rows. Under-claiming costs no rows — it under-credits the prefix,
  warns about rows that are in fact on disk, and drops the following save onto a
  whole-file re-read, while the foreign-append merge below preserves the on-disk
  window line the memory window has dropped. Making it exact wants the save to
  publish its whole witness set as ONE routing-keyed record, which is also what
  the stamping race above wants. `_frozen_prefix_cache`, the trim's last casualty,
  needs nothing: the trim sets it to `None`, which only costs the next save a
  re-read.
- **Witness stamping is routing-gated**: the post-write bookkeeping
  (`_pending_rewrite`, `_disk_window_len`, `_disk_meta_*`, `_frozen_prefix_cache`)
  describes the file this save wrote, but it lives on the live slot, which the
  event loop can rebind mid-write. The write stays correct (it lands on the
  transcript authorized before it), so the save re-confirms
  `slot_history_key(slot)` against the key it wrote and SKIPS the stamping when
  they differ — stamping would clear a `_pending_rewrite` the new transcript still
  owes and claim its unsaved rows as persisted. Every witness left at its pre-save
  value is the conservative reading, so the next save re-reads the prefix,
  re-takes the archive-safe path, and re-observes the file. The
  `ConversationLog` cache invalidation is keyed on the file that WAS written and
  stays unconditional. Everything the stamp needs (the post-write `stat`, the
  carried-forward `created_at`) is computed BEFORE the re-check so the stamped
  region is assignments only — a save runs in a worker thread, and a syscall
  inside that region is the realistic point at which the loop gets to rebind
  under a half-applied stamp. Full atomicity against the loop is not reachable
  from the thread (`slot._lock` is an asyncio lock, and once the rebind path has
  recomputed these for its own transcript no undo is right); it wants the five
  fields collapsed into one assignable record carrying the key it describes.
- **Cross-process lock (`_locked`)**: for an ordinary save,
  `_save_slot_to_history` holds the target session's cross-process `_locked` (the
  SAME lock `append` / `append_off_loop` / rotate / rewrite / metadata edits take)
  across its metadata read, frozen-prefix read, archive diff, and `atomic_write`.
  When the slot's observed identity belongs to a genuinely different source A and
  the current write target is B, the save instead expands both keys through
  `transcript_lock_stems` and passes their union to
  `ConversationLog.locked_stems` before source verification, holding both through
  B's `atomic_write`. `locked_stems` deduplicates and acquires the exact physical
  stems in sorted order, the same order every transcript writer uses; a permanent
  delete of A therefore runs wholly before verification or wholly after B commits,
  never between them. Canonical `slack_<ts>` and pre-migration bare `<ts>` writers
  cannot synchronize on different sidecars. Writers resolve `_path` only after the
  complete applicable set is held, so a
  waiter cannot publish a filename choice made before restore created the other
  alias. Without the lock a concurrent `append_off_loop` (e.g. a workflow/cron
  result appended to the originating dashboard session) could land between the
  save's file snapshot and its file-replacing `atomic_write`, silently deleting
  the acknowledged append. On the event loop `_locked` makes ONE non-blocking
  acquire per physical stem and raises `HistoryLockTimeout` under contention
  rather than blocking the loop — so **on-loop callers MUST offload**:
  `save_slot_off_loop(state, slot, …)` dispatches the save to a worker thread so
  it takes the patient off-loop acquire path. It is `best_effort=True` by default
  (a lock timeout / I/O error is logged, not raised — the in-memory slot is the
  source of truth and the periodic flush retries); archival paths that must
  confirm the durable write before removing the session (session close/cleanup)
  pass `best_effort=False` so the exception propagates and the caller rolls back.
  Off-loop callers (`_flush_dirty_slots`, `save_all_slots_to_history` at
  shutdown) call `_save_slot_to_history` inline — off the loop `_locked` polls
  patiently to a bounded deadline. The periodic `_flush_dirty_slots` pass is the
  exception: it saves each slot inside `lock_no_wait`, so a chat whose lock is
  held right now raises `HistoryLockBusy`, is skipped with nothing logged above
  debug, and stays dirty for the pass 5 s later, instead of holding up every chat
  after it for the acquire bound. The same discipline applies to every other
  session-JSONL writer: `clear_closed` (resume un-flags `closed` under `_locked`,
  offloaded via `asyncio.to_thread`) and all `ConversationLog` mutators hold `_locked`.
  On POSIX a taken sidecar `flock` counts only while the sidecar NAME still reaches
  the locked inode (`_try_acquire_named_sidecar`): the session janitor prunes an
  unheld `<stem>.jsonl.lock` whose transcript is gone (`session.md`, transcript
  staging temps), so a writer that opened the sidecar before that unlink re-opens
  the name and retries, at most `_SIDECAR_REOPEN_LIMIT` (3) times per attempt,
  instead of holding an inode no other process can reach.
- **Delete-won guard**: `delete_session` unlinks the session file under the
  same `_locked` and leaves no tombstone, and the patient off-loop acquire
  means a save can legitimately sit waiting while a permanent delete runs to
  completion ahead of it. Inside the lock, before any `mkdir`/`atomic_write`,
  the save therefore aborts cleanly (no write, no error — the flush loop
  clears `_dirty`) when the file is gone AND the slot has OBSERVED its session
  on disk. The observation witness is `_disk_meta_created_at` — recorded
  exactly at the hydrate sites and at each committed save, nowhere else — with
  the `_disk_meta_observed` bit standing in for legacy metadata that records no
  `created_at` (set at the same sites, and when a deferred-note hold merge lands
  in an existing line). It is the SOLE gate: the window counters take no part in
  either direction,
  because fork/transfer set `_resumed_count` optimistically after a
  best-effort first save (a transient first-write failure must not read as a
  deletion and eat the retry), and a restored zero-message session has
  all-zero counters while its delete must still win against the save of its
  first message. A delete that already
  reported success is not silently undone. Only `FileNotFoundError` from
  `stat` counts as the delete witness; any other failure (permissions, device
  not ready) propagates and leaves the retry armed. A file that EXISTS can
  also be delete-won: `delete_session` leaves no tombstone, so a foreign
  append landing after the delete creates a fresh file — the save tells the
  incarnations apart by the metadata `created_at` (the file's identity, which
  a save always carries forward and which therefore never changes for a
  continuously-existing file) against `_disk_meta_created_at`, the identity
  the slot last observed at restore or at its own save; a known-vs-known
  `created_at` mismatch on the SAME transcript key aborts rather than merging
  the deleted window into the new transcript (a mismatch because the KEY
  drifted is a separate rule, below), while a readable-but-absent `created_at`
  (legacy meta) fails
  open, and so does a CORRUPT line, which the save rewrites under the strictest
  mode. The metadata is read through `get_metadata_status`, and an UNREADABLE
  line fails CLOSED: the save raises (leaving `_dirty` armed for the flush
  retry) and `session_was_deleted` returns True (the copy is refused,
  retryably) — a transient read failure must not blank the identity
  comparison and let deleted content overwrite a replacement session. A brand-new slot's first
  save has none of that evidence and creates the file normally. The abort
  returns `False`, as do the save's other refusals (frozen-prefix drift, an
  unproven window/queue pairing, routing moved off `expected_history_key`, a
  stale queue snapshot, recreate-won); every other completion returns `True`, and
  `save_slot_off_loop` forwards it — for BOTH `best_effort` modes the skip
  raises nothing, so a clean return does not prove a committed write.
  Callers that republish the slot's content elsewhere check it: the fork
  aborts with 409 and the transfer export refuses the bundle, because a copy
  made from the surviving in-memory window would resurrect the destroyed
  conversation under a fresh key whose own save carries no delete evidence.
  Because the periodic 5s flush can hit the guard FIRST and clear `_dirty` —
  after which fork/transfer skip their dirty-gated flush arms and never see
  the `False` — both also call `session_was_deleted(state, slot)` directly at
  their copy choke points: the same evidence + stat-ENOENT witness, answered
  independently of flush ordering (lock-free, safe because a permanent delete
  never un-happens). Being lock-free also means the delete can land INSIDE the
  probe, between its stat and its metadata read, and `get_metadata_status`
  reports a vanished file as a genuine `({}, True)` -- so an empty `created_at`
  is re-stated before it is trusted, which is what tells "legacy metadata"
  (fails open) from "deleted a moment ago" (refuses). The save's guard needs no
  equivalent: it reads the metadata and stats the path inside `_locked`, the
  lock `delete_session` unlinks under, so no delete can interleave between its
  two reads.
  A single pre-copy probe is not enough, because writing the copy is itself an
  await that does not serialise against the source's delete: the transfer
  re-probes after bundle assembly, and the fork re-probes after its DESTINATION
  save, both before the copy is acknowledged. The boundary a handler owns is
  ACKNOWLEDGMENT — a delete committing before it wins, and the fork therefore
  removes the destination transcript it had already written (`delete_session`
  on the destination key, off-loop) and pops the never-broadcast slot before
  answering 409; a delete committing after the copy is acknowledged is out of
  scope and the copy survives its source, the way a repo fork outlives what it
  came from. Rolling the destination back cannot harm the source (different
  key, different lock), so the fail-closed probe costs at worst a retryable
  409. If that removal itself fails the copy stays on disk and is logged at
  ERROR — the one case that still needs a human.
  Archival callers (close/cleanup) ignore it — the delete already disposed of
  what they were archiving. Residuals: a slot that never observed its session
  on disk (fresh slot adopting an existing key whose file is deleted while it
  waits) still recreates — the writer-recreates case `delete_session`'s
  docstring already accepts; and for a slot the delete's cleanup cannot pop
  (e.g. a cron-linked tab whose slot key matches none of the spellings the
  cleanup probes), the abort latches — every later save of new activity is
  skipped, which is why the skip logs at WARNING with the slot key.

  The identity above is observed under ONE transcript key, and the slot records
  that key in `_disk_meta_key` at the same three sites that record
  `_disk_meta_created_at`: the two hydrate sites
  (`channel_slots.py`, `metadata_codec.py`) and the committed save
  (`save_transaction.py`). The write target can later DRIFT to a different key —
  a slot linked only after it observed its file (a reused slot a cron or workflow
  injection binds, a hooked revive) resolves another file B with its own
  `created_at`. (A History resume of a cron transcript binds its own `cron:` key
  in `metadata_codec.slot_args`: the line's link, or, for the dashboard user's
  resume of a job's `cron_<job id>` transcript whose line has none, the key the
  job's tab restores to (`own_cron_link`). A task-runner review transcript binds
  its own `taskrunner:<task_id>:chat:<token>` key. Neither drifts. A sequence
  agent's or stateless run's transcript with no link is not keyed by its name,
  and its reopened tab stays unbound.) Comparing B's identity
  against the observation from file A would read "different file" as "deleted and
  recreated" and skip every save of a live
  session. So when the keys differ the witnesses do NOT compare the target: they
  stat the OBSERVED file A instead (`_observed_file_evidence`, shared by
  `delete_won` and `session_was_deleted`). A still present with the same identity
  means the drift is legitimate and the save proceeds; it first drops the slot's
  `_frozen_prefix_cache`, which was filled from A and is keyed on mtime and size
  only, so a B whose stat happens to match cannot be served A's prefix and lose
  its own rows. A gone or recreated with
  a different `created_at` means the observed session was deleted, so the save is
  refused (`delete_won` True, logged at WARNING; the republish probe True) and the
  deleted window is not resurrected under the drifted key. A transient stat or
  metadata failure raises on the save path, leaving `_dirty` armed for retry, and
  returns True on the lock-free copy probe, refusing republication. A corrupt
  metadata line retains the established fail-open behavior because no retry can
  recover it. A drifted save takes the sorted union of A's and B's lock stems
  before verifying A and holds it through B's commit, closing the check-then-write
  deletion window. The lock-free copy probe has no such ordering, so an empty
  readable identity is re-statted: if A vanished between its first stat and the
  metadata read, the second stat records the delete instead of treating it as
  legacy metadata. The key comparison
  is stem equivalence, not raw string equality
  (`_same_transcript` via `transcript_lock_stems`): `slack_<ts>`, `slack:<ts>`
  and the bare `<ts>` fold onto one file, so an unbound channel slot observed
  under the stem spelling and bound to the canonical one later is the SAME file,
  not a drift, and its delete is still witnessed on the target. The rule is gated
  on a recorded `_disk_meta_key`, so slots hydrated before the field existed keep
  the prior target-only behavior.
- **A drifted cron chat's copy is folded back at startup.** A cron chat reopened
  from History could drift to the `dashboard:cron_<id>` fallback, and its save
  wrote the rows its window held from `cron_<id>.jsonl` (A) into
  `dashboard_cron_<id>.jsonl` (B), followed by the turns typed after them, so
  History listed the conversation twice. The startup channel transcript migration
  (`channel_transcript_migration.migrate_channel_transcripts`) merges such a B
  into A the way it merges a channel orphan: in time order, each copied row kept
  once, A's metadata kept with B's title, folder and pin carried where A has
  none, then B retired through `delete_session`. A name is no proof, so the
  session-map claim on `cron_<id>` does not stop it; the files and rows decide
  instead, as they are under both locks (`_cron_copy_may_merge`, then
  `_leads_with_cron_row`). A's line must name its own `cron:` key, the key a
  History reopen binds. A run file still tagged `cron_run: "ephemeral"` carries
  no link, so it is never A: the cron prune deletes such a file with whatever was
  merged into it. A run that opens its own tab is re-tagged `tab` before it is
  linked, and the prune keeps that file. B's tab must be `closed`: every reopen
  clears that marker under B's lock before it publishes a tab, so no reopened
  slot is saving into the file being deleted. A restore that adopts a closed tab
  (`adopt_closed`: an AutoNudge fire, an app's restore) is the exception, so a
  loop or app still pointed at B's tab loses its target with the file. B's rows
  are in A, but a turn that restore runs while the later removal pass deletes B
  is lost: its save then finds B deleted and writes nothing.
  B must not be private (History does not list it, and A would), must own no
  attachments directory or reply-threads sidecar (the delete would take them),
  and its first row must be one of A's own rows (role, content and `ts`). Anything
  else leaves both files as they are. A missing A leaves B alone, so a cron
  transcript the user deleted is never recreated. The rows cannot tell a copied
  row the user later rewound or edited away in A from a turn typed in B, so such a
  row comes back with the merge.
- **Turn persistence is offloaded through ONE choke point**
  (`save_conversation_turn_off_loop`, `llm_helpers_parts/turn_results.py`): `save_conversation_turn`
  makes TWO `append` calls, so an on-loop caller pays ~24 ms of loop time per turn
  AND takes `_locked`'s single non-blocking acquire — dropping the durable copy
  exactly when another writer is active. Every async caller (the Slack handler,
  gateway, and transport dispatch) awaits the choke point rather than restating
  the offload, and `test_persist_off_loop.py` is an AST build gate that fails if
  any `async def` body calls `save_conversation_turn` directly. Unlike
  `append_off_loop`, the choke point **awaits** the write: its callers go on to
  refresh a dashboard tab or hand the session to consolidation, both of which read
  the transcript back.
- **A turn is an atomic PAIR, and offloading is what makes that need saying.**
  `append` locks per ROW, so two concurrent turn-writes for one session can land
  as `user_A, user_B, assistant_A, assistant_B` — turns that no longer pair up,
  and which no ordering pass can repair because every row's `ts` is individually
  correct. On the event loop this was impossible: a synchronous
  `save_conversation_turn` never yields between its two appends, so the
  single-threaded loop made the pair atomic *by accident*. Moving the write to a
  worker thread removes exactly that accidental guarantee. So
  `ConversationLog.atomic_appends(key)` is the required companion to the offload,
  not an optional extra: **any caller that offloads MULTIPLE appends for one
  session must hold it around the whole group.** `_locked` is reentrant for the
  same key on the same thread, so the per-row locks inside `append` reuse the
  held lock. Enter it off the loop only — it takes the same fail-fast-on-loop
  acquire path as `append`.
- **Row ordering has two writers with different floor sources.** Both
  `ConversationLog.append` and `_ChatSlot.append` stamp each row strictly after
  its predecessor via `monotonic_transcript_ts`, so a `ts` sort reproduces write
  order even on a host whose clock cannot separate two writes (Windows ticks in
  ~15.6 ms steps). They learn about that predecessor differently, and the
  asymmetry is deliberate:
  - `ConversationLog.append` reads the authoritative on-disk tail (`_last_row_ts`)
    under the cross-process flock, so it sees every committed row.
  - `_ChatSlot.append` runs on the event loop, where a `stat` plus a tail read per
    append would violate the no-blocking-call-on-event-loop rule. It floors on
    `latest_transcript_ts(window_tail, slot._disk_tail_ts)` — both in-process
    reads. `_disk_tail_ts` is refreshed at the save boundary, inside the `_locked`
    section where the foreign lines are already parsed, so it costs nothing.

  The window is NOT a superset of the file: a genuinely foreign on-disk row is
  preserved without being folded into `slot.messages`, so without the cached tail
  the slot's next row could TIE it. A foreign row arriving *between* two saves is
  still invisible until the next one — the reachable shape (a subagent/cron append
  observed at the following flush) is closed, the general case is not, and that
  bound is intentional rather than an oversight. The floor is monotone by
  construction: `latest_transcript_ts` only ever selects a *later* candidate, so it
  can move a row forward but never backward. It **skips** candidates it cannot
  parse, because `transcript_sort_key` deliberately buckets unparseable values
  AFTER every real instant (right for display order, backwards for a floor) — one
  corrupt row would otherwise win the comparison, be discarded by the stamper as
  unparseable, and switch the ordering guarantee off for that session.
- **On-loop offload discipline is enforced, not convention-only**: without the
  check, a contributor calling a raw mutator (`append` / `update_metadata` / `set_title`
  / `delete_session` / `_save_slot_to_history`) from an async handler would get
  a write that works in every uncontended test yet silently drops under real
  contention (the on-loop `HistoryLockTimeout` swallowed by a best-effort
  `try/except`), invisible in CI. `_locked` calls
  `_check_on_loop_persist_discipline(key)` on entry: if a running event loop is
  detected it either **raises `OnLoopPersistError`** (strict mode — on under
  `KIROCREW_STRICT_ON_LOOP_PERSIST=1` or `KIROCREW_DEV_MODE`) so an un-offloaded
  call-site fails tests rather than losing data, or emits a **loud throttled
  warning** and proceeds via the single non-blocking safety-net acquire
  (default / production gateway, strict off — never a new hard failure in the
  field). Strict is deliberately NOT auto-on under bare pytest (the suite's own
  async harness calls several mutators directly on the loop as a convenience, so
  auto-strict would flag harness code, not drift); the enforcement tests flip
  the env flag explicitly. Off the loop the check is a no-op (the sanctioned
  path). Tests that deliberately drive the low-level on-loop primitive wrap the
  call in `history.allow_on_loop_persist()` (a `ContextVar`-scoped bypass);
  production code must NEVER use it. **Considered-and-deferred alternative — a single-writer
  queue:** funnel every session-file mutation through one dedicated writer thread
  (or per-key `asyncio.Queue` drained off-loop) so the loop never touches
  `_locked` at all and no caller can bypass the discipline structurally. It was
  deferred because it reshapes every mutator into an async enqueue (touching the
  same ~15 call-sites plus the synchronous CLI/subagent/cron writers that must
  stay inline), serializes unrelated keys unless sharded, and complicates the
  close/cleanup paths that need a confirmed durable write (`best_effort=False`).
  The refcounted `_flock_state` + the strict on-loop guard give most of the
  safety at a fraction of the churn; the single-writer queue is the intended
  escape hatch if the guard's warn-and-proceed production fallback ever proves
  insufficient (e.g. a hot on-loop path that must not be lost).
- **Rewrite path** (`rewrite=True`, an explicit `messages` snapshot, or a slot
  left in `_pending_rewrite` — rewind/fork, and a Regenerate's replace write): writes
  `metadata + frozen_prefix + serialize(snapshot)`. These INTENTIONALLY drop the
  post-edit window tail, so the dropped lines are archived first via
  `_archive_dropped_lines` → `_archive_lines` (the frozen prefix appears
  unchanged in both old and new, so it is never archived). `_pending_rewrite` is
  set by rewind after it truncates the window and cleared only on a
  successful rewrite save, so a failed inline rewrite still gets retried as an
  archive-safe rewrite by the next flush (never silently overwritten).
  A Regenerate truncates nothing up front: the previous reply stays until the
  turn ends, and `chat_turn/regenerate_swap.settle_regenerate` replaces it only
  when the turn produced a reply, through one rewrite pinned to the transcript
  and slot the Regenerate was authorized against that names the rows it removes
  (`retired_rows`). The variants stashed at the press keep the endpoint's
  existing cap (`_MAX_VARIANTS`, the newest kept). They go on the turn's last
  reply row (a turn that called a tool between two texts leaves one row per
  text): the next Regenerate stashes them from that row, the version switch
  finds it and the turn's footer sits on it. Each keeps the `mid` of the
  row it was written as (`variant_from_row`), so that id names the same version
  after the swap moves it into the new reply's list; the discussion card keys
  its sends on it (`grillKey`). A stash of a row that already has versions
  takes no id: that row's `mid` names its newest version, not always the one it
  shows. They stay stashed while
  the turn runs: the segment flush attaches none to a reply of a turn that owns
  the target, and the reply gets them only from the committed rewrite, so a
  declined swap (refused or failed write, a reply trimmed into the frozen
  prefix, a restart mid-turn) never saves the previous reply as a variant of
  the new one beside its own row.
  While the turn runs, the history it hands the model leaves the previous
  reply out: the cold-start replay excludes the target's rows from the disk
  transcript and the live window by delivery identity
  (`build_session_replay(exclude_messages=regenerate_replaced_rows(slot))`),
  and the interrupted-turn preamble walks
  `rows_before_regenerate_target`. The question is asked again, so its old
  answer must not precede it as an answer to nothing.
  A previous reply partly trimmed off the window's front
  into the frozen prefix cannot be retired by a rewrite, so that swap is
  refused. While a swap is in flight (from its snapshot to its memory
  update, `_swap_in_flight`) the window's front trim waits, so no append can
  credit a row the swap is retiring to the frozen prefix; the first append
  after the swap trims the whole excess. An empty turn, or a refused or failed replace, leaves both
  memory and disk as they were, so nothing is owed and `_pending_rewrite` is
  never set.
  A recovery the Regenerate turn queues before it has a reply (a
  session-not-found replay, a refusal fallback, a continuation) is the same
  Regenerate's next attempt: `_queue_recovery` hands the target to it
  (`carry_regenerate_target`), the empty first attempt keeps it waiting with
  the stashed variants held on it, and the drain gives it to the replay turn
  when that turn starts alone (`adopt_regenerate_target`), so the replay's
  reply replaces the previous one. A replay that leaves the queue without
  running drops the target, and the previous reply stays.
  A row made of nothing but backend control notices (the Claude adapter's
  `Compacting...`, streamed as assistant text and flagged
  `AcpEvent.control_notice`; a proven one, `AcpEvent.notice_proven`, is dropped
  once its compaction reports an end) is not a reply: the target records each notice
  chunk (`note_regenerate_notice`), and a row whose text is blank once they are
  removed (`is_regenerate_answer`) is neither recorded as the reply nor given
  the stashed variants. So a notice-only turn that dies leaves the previous
  reply, and one that ends normally hands the target to the compaction
  continuation it queues, whose real reply replaces the previous one.
  Both seams that save such a row (the segment flush and the cancel path's
  `_persist_partial_reply`) tag it `meta.kind="compaction"`,
  `meta.notice="regenerate_notice_only"` (`_segment_row_meta`). It is then a
  system notice on disk and after a reload, so the next Regenerate's scan,
  in the handler and in the frontend, passes over it to the reply that was
  kept, and a later success keeps that reply as a version.
- **Swap-won guard** (`write_guards.swap_basis` / `snapshot_predates_swap`):
  every save reads the slot's swap epoch before it copies the window, and a
  committed Regenerate swap publishes itself inside the transcript lock
  (`publish_swap`, the replace write's `after_commit_under_lock`). A save whose
  copy predates that commit, or falls between the commit and the event loop
  applying it to memory (`finish_swap`), would write the retired reply back and
  drop the new reply's variants. Under the lock such a save re-takes its copy
  from memory and applies the committed swap to it (`apply_committed_swap`,
  with the swap record read before the re-copy, since the event loop may
  apply and clear it meanwhile);
  a caller's own `messages` snapshot cannot be re-taken, so that save is refused
  and the caller re-decides. A decision card's answer row uses the same guard: it
  is written as a private snapshot before memory holds it, and its commit
  publishes a swap that adds the row (`AppliedSwap.added`), so a save that copied
  the window before that write re-takes it with the row (matched by `meta.mid`,
  since memory appends its own copy), placed after the row the write followed
  (`AppliedSwap.after`), instead of writing it away.
- **Rewrite-vs-takeover ordering** (`TruncationClaim`, `slot_registry.py`): a
  same-name close-and-recreate that resumes the SAME transcript is not
  serialized against the per-session lock — the cleanup pops
  `state._slots[name]` and the facade republishes through
  `SlotRegistry.put_slot` on the event loop while the rewrite commits on a
  worker thread. Two guards order them. The **recreate-won map recheck**
  (`expected_slot_name`, supplied by every live-slot truncating caller and
  by the periodic flush): the save
  re-reads the live occupant of the slot's map key inside the lock at the
  commit boundary and refuses (`False`, nothing written) when the map holds a
  different object — this catches every replacement already PUBLISHED. The
  **publication-ordering claim** closes the window the recheck cannot see —
  a takeover that begins after the recheck and reads the file after the
  replace: every truncating save registers a claim on its map key for the
  whole write (opened before the lock, so the lock wait is covered), every
  same-key takeover marks it (`note_same_key_takeover`, called by `put_slot`
  and at the start of a resume's transcript read, fire-and-forget) — when the
  takeover's declared read target names the file the claim writes: claims
  record their transcript's stems at registration, notes declare theirs (a
  publication its slot's `slot_history_key`, a resume the key it reads;
  unknown on either side matches), so a same-name publication that resumes a
  DIFFERENT transcript leaves a linked tab's closing archive undecided and
  that close commits `closed` — and one
  mutex-guarded transition decides the winner before the rewrite's first
  mutation — ahead of the dropped-line archive, so a refusal leaves no
  sidecar recording still-live rows as dropped, and ahead of the file
  replace, both performed under the per-session lock the save holds
  throughout.
  Each takeover note also bumps the count of the key's open takeover watch
  (`TakeoverBasis`): a dispatcher opens the watch at its last synchronous
  instant — while it can still vouch the slot is the live occupant
  (`save_slot_off_loop`, the flush pass, the shutdown pass, the rewind
  handler's dispatch) — and the claim registration compares the count against
  the snapshot, so a takeover firing before the claim exists (nothing to
  mark) leaves the claim born overtaken instead of unobserved.
  `save_slot_off_loop` opens one for EVERY save its caller did not open one
  for, not only saves already truncating at dispatch: the worker reads
  `_pending_rewrite` itself, so an append-shaped dispatch can become a
  truncating rewrite in the gap (a regenerate whose inline save failed), and
  only a basis opened before that gap lets the claim observe a takeover that
  landed in it. A key with no
  open watch records nothing (no save is in flight to observe it), and the
  last holder out retires the entry, so the watch table is bounded by
  in-flight saves rather than by every key the process ever published. The
  vouch itself is a dispatch-time occupancy verify: guarded callers
  (`expected_slot_name`) and the flush/shutdown passes re-read the live
  occupant after opening the watch and refuse or skip when the key already
  changed hands — the pop is the only observable a takeover leaves once its
  own takeover note has already fired. The close/cleanup teardowns write
  POPPED slots by design, so they open one watch before their pop and carry
  it through every await and every save of the teardown (the archive, the
  hand-over drains): a resume that began BEFORE the close and is still
  reading inside the teardown moves that watch, the archive's rewrite-shaped
  write is born overtaken, and the close hands the key over instead of
  truncating underneath the resume — the caller holds the basis, and
  `basis_moved` is what tells a takeover refusal (compensate, hand over,
  report) from a delete-won one (the delete already disposed of the
  archive's subject). The takeover note is **tombstone-gated**: a noter
  (`rehydrate_slot_from_history_async`, `resume_slot_from_history`) whose
  start postdates the key's close tombstone (`_slot_closed_before`, read
  from `channel_slots._RECENT_CLOSES`) is a reopen of a closed tab and notes
  nothing, so the close commits the user's edit and the reopen is refused by
  the `closed` flag the way any reopen of a closed tab is — a delivery
  rehydrate therefore never wins a close (one begun before the close is
  refused by its own `slot_closed_since` check), only an explicit user resume
  can. After the wait the resume endpoint re-reads the close metadata and
  derives its reopen decisions (`defer_clear`, the reserved publish, the
  `closed_at` a restore puts back) from that read, refusing when it is
  unreadable: the save it waited for may be the user's own close committing
  `closed`, and a reopen judged on the pre-wait snapshot would publish a tab
  whose durable line still carries the marker. A noter that noted and then published nothing — refused after its
  note, or handed the key to nobody — **retracts** the note it opened
  (`open_same_key_takeover_note` returns a `TakeoverNote` handle — the
  admitting watch's process-unique `id` and the note's sequence on it;
  `retract_same_key_takeover` withdraws exactly that note from
  `TakeoverWatch.standing`, and only while the key's watch is still the one
  that issued the handle: a watch retires with its last holder and a fresh one
  restarts its sequence, so a noter refused after that withdraws nothing). Accounting is per note and basis-relative, never
  a net counter: `basis_moved` and the claim registration both ask "does a
  note newer than this basis still stand?", so one noter's refusal — before
  or after the basis opened — can neither hide nor fabricate another taker's
  note, and a close never yields the key to a taker that gave up: it takes
  the retry arm, restoring the original with its tail owed. A close that
  handed its key over while the taker was still unpublished keeps its
  dismissal **owed** (`DeferredDismissal`, `hand_basis_to_dismissal`): the
  teardown watch outlives the close, non-truncating so the taker's read is not
  held. It settles only where that is final: a non-noting publication at its
  insert, a noter's publication at the noter's success exit
  (`settle_dismissal_on_publish`; the insert precedes the noter's last refusal
  point), and the last standing taker's retraction returns it to be written
  (`takeover_ordering.record_deferred_dismissal`, under the transcript lock,
  guarded at write time on the key still being unpublished, only onto an
  unclosed line of a session that still exists) — cleared from the watch only
  once that write is confirmed (`settle_written`), a failed write staying owed
  for the next exit on the key to retry (`owed_dismissal`). With nobody
  standing the arm writes the marker itself, against the same registered
  record, and a write that does not land makes the close report
  `history_save_failed` rather than a success no later exit is guaranteed to
  make true — while a publication that took the key and settled the dismissal
  before the write ran (`superseded`) is a committed close with nothing owed.
  The marker also yields to an explicit resume in flight on the key
  (`begin_resume_read` before the resume's header snapshot, `end_resume_read`
  at its exit; `dismissal_still_owed` answers False meanwhile): the deferred
  holder is non-truncating so readers are never held behind a dismissal, and a
  marker that committed between a reopen's snapshot and its publish would stay
  on the live tab's line; the reopen's close-metadata snapshot is taken under
  the transcript lock once the key carries a watch
  (`takeover_ordering.close_metadata_under_lock`), so a marker that landed
  first is seen and cleared before publish and one that has not cannot land
  afterwards. The reopen's exit settles the dismissal (publish) or writes it
  (refusal). A plain same-name create takes no lock, so after the marker's
  rename commits the writer re-reads the ownership under the same transcript
  lock (`after_commit_under_lock`, which only records the verdict) and, right
  after, un-stamps a marker a publication has won against as a compare-and-clear
  keyed on the **close identity** we wrote (`unstamp_superseded_marker`), the
  outcome `superseded`; a clear that fails is parked on the key's watch
  (`OwedUnstamp`) and retried by every exit on the key, never reported as a
  failed close. The identity is `closed_id`, a nonce every close write stamps
  beside `closed_at` (`metadata_line.close_identity` for the slot saves, the
  `DeferredDismissal`'s own id for the owed marker; a slot-owned key, so a
  reopen drops it with the stamp). `clear_closed(only_if_closed_id=...)`
  compares it under the transcript lock and keeps every other stamp: a
  legitimate close of the new tab landing on the same clock tick carries an
  EQUAL `closed_at` (Windows ticks ~15.6 ms) and its own id, and a line
  stamped with no id was not written by this path, so both stay. Both
  noter wrappers (`rehydrate_slot_from_history_async`,
  `resume_slot_from_history`) do that exit work -- the owed record and the
  un-stamp retry (and, for rehydrate, the tab-id commit), worker-thread hops --
  after their body has published, so
  each re-reads the key after its last await and hands back only the slot the
  key holds now: a permanent deletion landing in that window retires the
  published slot, and the wrapper answers `None` (rehydrate) or
  `resume_session_deleted` (resume) rather than a tab no flush persists;
  nothing is retracted, the publication happened. The evidence is the key's
  occupancy read as the body returns, before the first exit await: a slot that
  held the key then and not afterwards was retired; one never registered (a
  body replaced by a test double) is handed back as built. A skipped marker write
  settles only on evidence — `closed` on the line or the session gone — never
  on the line merely reading back. The
  marker carries the closed transcript's `created_at` (`DeferredDismissal.created_at`,
  from `_disk_meta_created_at`) and is written only onto a line whose
  `created_at` matches: a session deleted and recreated under the same key
  while the dismissal was owed is another conversation, and the dismissal
  settles without writing; a closed slot that recorded no identity owes a
  marker nobody can place, which also settles unwritten. The bulk cleanup's takeover arm owes its marker the same way. So a taker that gives up after the
  close answered, before or after registering its slot, leaves the tab
  dismissed rather than resurrected by the recent-session restore, and no
  dismissal is lost to one failed write. A hand-over whose drain does not
  land restores
  the popped original while the key is free, with the same compensation a
  raised archive save gets, so the tail's only holder is never dropped. A
  watch retains at most `_MAX_NOTED_TRANSCRIPTS_PER_WATCH` declared read
  targets — the name is request-controlled — and a takeover note past that
  bound is refused at admission, recording nothing, with the resume behind
  it answered by the retryable lock-contention error. A hand-over drain carrying a `_pending_rewrite` retry
  whose key was taken over does not rebuild at all: only the TRUNCATION lost
  the arbitration, so the drain persists the window through the history
  layer's id-deduped appends (`append_if_absent` under `atomic_appends`) —
  rows already on disk are skipped — judged against the whole durable
  history, size-rotation archives included (`include_rotated`), so a window
  reaching past the live file's rotation cut re-lands none of its archived
  rows — the unsaved tail lands, and the lost truncation drops out instead
  of dragging the tail down with it. The rows are prepared the way the full
  save prepares them: the window snapshot is filtered through
  `drop_notes_authorized_elsewhere` (a note stamped for a session the slot
  was rebound away from is dropped and audited as `note_save_drop`, as every
  full save does) and each row is built by `_build_message_entry`. A prebuilt
  entry keeps its own `ts` only when that already falls after the last row on
  disk; otherwise `append` moves it to one microsecond past that row
  (`monotonic_transcript_ts`, the rule a clock-stamped append already
  follows), so a row the fallback lands behind rows another writer appended
  meanwhile never sorts ahead of them for a reader ordering by `ts`
  (`transcript_sort_key`, the replay). Transcript
  identity is compared by stem throughout (`transcript_stems`), never by the
  raw key string: a resume declares the transcript it reads in whatever
  spelling it was asked for, and a teardown writing the same file under
  another spelling still sees it. The header
  is settled under that same lock before the first row
  (`tighten_line_for_appends`): created with the slot's retained
  `memory_mode` when absent, tightened to it when present (store cleared,
  carried execution record folded, every other field kept), and CONFIRMED
  by a re-read — a header that cannot be read, or still reads looser than the
  retained mode, refuses the append outright (the drain reports the rows and
  the close fails; the commit-gate fallback keeps the window owed), because a
  row under an unverified privacy contract is the breach the mode exists to
  prevent. Watch
  ownership survives cancellation: an executor
  save closes its own basis when it settles, and `save_slot_off_loop`
  shields the executor future so a cancelled caller can neither retire the
  watch under a running worker nor silently drop an authorized durable
  write from the queue.
  The read side honours the ordering it declares: a resume whose takeover note
  overtook a save in flight waits, ON THE LOOP and bounded by the save's own
  lock deadline, for that save's claim (and the key's truncating watch
  holders) to retire — holding no executor thread, since the saves it waits
  for run on the default executor and a waiter parked there would take the
  thread one of them needs (`SlotRegistry.await_takeover_ordering_settled`:
  the waiter's future is registered under the claim mutex and resolved
  through its loop by whichever worker retires the last pending basis or
  claim). Only a TRUNCATING holder makes the key pending: a dispatcher states
  its write's shape when it opens its basis (`truncating=`), a worker that
  finds an append-shaped dispatch turned truncating raises it before its
  claim (`mark_basis_truncating`), and a plain append — a superset of the
  file, never refused — holds the watch without holding readers,
  because a refused hand-over save lands the popped slot's unsaved tail
  append-safely under its lock before releasing and the transcript projection
  serves cached, best-effort-locked reads the lock alone cannot order. The
  wait fails CLOSED: on expiry the resume refuses with the retryable
  lock-contention error (`HistoryLockTimeout` on the facade, 503
  `takeover_ordering_unsettled` at `POST /api/chat/slots/{slot}/resume`)
  rather than hydrating a window whose missing tail a later rewrite deletes.
  A claim marked first means the save refuses and the takeover's read —
  serialized behind the per-session lock — finds the transcript the
  truncation never touched; a claim that commits first means a later takeover
  knowingly resumes the post-rewrite transcript. Every interleaving therefore
  resolves to one of the two sequential histories ("reopen, then the rewrite
  is refused" / "rewrite, then reopen"), and no schedule lets a replacement
  adopt a truncated window it did not knowingly resume. The mutex guards
  in-memory transitions only — it is never held across the file replace, so
  the event loop never waits on the commit (which on Windows is a bounded
  retry loop, not a single rename).
- **A restore commits the tab id it minted before it returns.** A slot rebuilt
  from a line with no `tab_id` mints one, and persisting it is an `os.replace`
  of the whole transcript. Every async driver (`restore_open_slots_async`,
  `restore_recent_sessions_async` and the targeted
  `rehydrate_slot_from_history_async`) collects those backfills through
  `pending_backfills` and awaits them with `_commit_tab_id_backfills`
  (`update_metadata_if(require_existing=True)`, so a session deleted meanwhile
  is not recreated) before returning; the targeted driver does it as exit work,
  before its re-read of the key, so a delete landing meanwhile still answers
  `None`. The wait has a limit ("No file can hold the restore").
  Only the synchronous drivers still fire it off the loop
  (`restore_open_slots` through `_rehydrate_slot_from_history`,
  `restore_recent_sessions` through `_apply_recent_session`). A backfill left in
  flight overlaps what the caller does next: an on-loop read of a file
  mid-replace raises `PermissionError` on Windows, and a turn's admission reads
  the session's execution carrier outside the transcript lock while the replace
  holds it. A read there that finds no file answers "no record", so the turn
  publishes over an empty carrier and the compare-and-set, which waits for the
  lock and then reads the committed record, refuses the turn with "session
  changed during admission" (#37384).
- **Foreign-append merge & id-first dedup** (`_frozen_prefix_and_foreign_appends`):
  a default save captures its `window` snapshot BEFORE taking `_locked`, so a
  cross-process writer (subagent / cron / CLI) can fully append + release the
  lock in that gap. A bare `meta + frozen + window` replace would then delete
  that acknowledged append, so the save first scans the on-disk WINDOW region
  (the bytes after the frozen prefix) for lines the in-memory window does not
  represent and carries them into the payload as `foreign_lines`, merged back
  into the window by timestamp (`_interleave_foreign_lines`) rather than parked
  after it. A save warns once per fresh set of kept lines (keyed by line hash in
  `slot._foreign_reported`), not on every re-scan. Matching is
  **count-bounded** (deques of window-entry indices; each disk line matches at
  most one window entry and each window entry absorbs at most one disk line) and
  runs in ordered passes so the outcome is independent of disk-line order:
  - **Pass 0 — `meta.mid`** across all disk lines, resolved before every
    heuristic tier: every window append mints a stable per-message id
    (`meta.mid`, read via `row_mid`), a save persists it, and the durable-copy
    writers carry the window row's id onto their copy. An id match folds only
    when **corroborated** by body or `ts` (same `(role, content)` — a durable
    copy — or same `ts` — an in-place edit): `meta.mid` is caller-suppliable
    (`_ChatSlot.append` preserves a pre-existing id), so bare id equality
    could pair two genuinely distinct messages. A corroborated match IS the
    same message — the line is dropped (the window re-serializes it) and,
    being exact, it is **not** a dedup drop and never churns the
    `foreign-dedup` archive. An id match with **no** corroborating entry
    falls through to the legacy ladder as if id-less (typically preserved).
    An id-carrying line whose id matches **no** available window entry is
    **foreign regardless of body equality** — two genuinely distinct
    identical-content messages carry distinct ids, which is exactly the case
    the body tiebreak below could never tell apart — and bypasses the
    heuristic tiers; it still **counts in the ts-ambiguity accounting**, so
    its `ts` group stays contested and an id-less line sharing that `ts` is
    preserved (a rare stale duplicate) rather than silently ts-folded — the
    same favour-duplication-over-loss direction as the ambiguity gate itself.
    Id-less lines (pre-id transcripts, writers that pass no id) fall through
    to the legacy ladder below, unchanged.
  - **Pass 1 — exact `(ts, role, content)`** across the id-less disk lines: an
    unchanged re-serialization, unambiguously **ours** (dropped — the window
    re-writes it). Resolving these before the ts/rc passes is what makes a
    burst of messages sharing ONE `ts` (coarse clocks — notably Windows'
    ~15 ms tick — stamp rapid appends with an identical
    `datetime.now().isoformat()`) match one-for-one instead of being
    mis-classified and duplicated on disk.
  - **Pass 2**, for each still-unmatched disk line, in order: (a) a **ts-only**
    match — an in-place edit keeps `ts` but changes content, so the window's
    version wins and the disk line is dropped — but applied ONLY when the `ts`
    group is an unambiguous 1:1 (exactly one unmatched window entry AND exactly
    one unmatched disk line share it), and only into an id-less window entry
    of the same role: a row this slot saved carries its `meta.mid` on disk, so
    its edit folds in pass 0, and an id-less line sharing its `ts` is another
    writer's row; OR (b) a bounded `(role, content)`
    tiebreak against an as-yet-unconsumed window entry — covers an id-less
    `append_if_absent` durable copy persisted with a fresh `ts` (the workflow/
    cron-result injectors reflect the message in the slot AND write it via
    `append_if_absent_off_loop`, so the same message legitimately exists twice
    with different timestamps and must NOT be double-persisted; both copies
    carry one `meta.mid` — the injectors pass the window row's minted id
    through the append path — so those copies fold in pass 0 and reach this
    tiebreak only when the id is missing). A line matching
    NEITHER is foreign and preserved.
  - **Count-bounded, exact-first identity.** `(role, content)` is only a bounded tiebreak in which **each
    window entry absorbs at most ONE disk copy**. So if the on-disk window region
    holds two id-less lines with identical `(role, content)` but distinct
    timestamps — the window's own persisted copy PLUS a *genuinely distinct*
    event from another process (e.g. a cron that reports the same status text
    twice) — the first is folded and the **second is preserved as a foreign
    append**. Symmetrically, because colliding timestamps make a
    ts-only match AMBIGUOUS (a foreign append that happens to share the `ts` is
    indistinguishable from an edited window entry), ts-only matching is applied
    ONLY to unambiguous 1:1 `ts` groups; an ambiguous group preserves its disk
    lines as foreign — favouring a rare stale duplicate over irreversibly
    dropping an acknowledged cross-process append.
  - **Archive of ambiguous drops (no permanent loss).** A fresh-`ts` id-less
    copy folded by tiebreak (b) is the genuinely ambiguous case
    (indistinguishable from a distinct same-content message without a stable
    id), so the scan archives them through `_archive_lines`
    (`reason="foreign-dedup"`) before the atomic replace — the trade-off loses
    no data permanently. When that archive raises, the drops stay in the
    payload as foreign lines, in disk order: a duplicate row, never a lost
    one. (A
    ts-less / ts-matched plain re-serialization is a normal window copy and is
    dropped silently to avoid archive spam; a corroborated id-matched pass-0
    fold is exact, not ambiguous, and is likewise silent.)
  - **Exact identity first, heuristics as fallback.** The **creation-time
    per-message uuid** (`meta.mid`, minted by `_ChatSlot.append`, persisted by
    the save, carried onto durable copies) is the fold's pass-0 identity, so
    for stamped lines identity is *exact* rather than inferred. The bounded
    timestamp-first heuristic above is the **legacy fallback** for un-stamped
    lines: pre-id transcripts
    are never migrated, and writers that persist id-less copies (e.g. the
    Discord/Slack dashboard mirrors) still resolve through it until they thread
    the id through. The
    `test_foreign_append_content_identity_dedup_semantics` contract test pins
    that fallback; the `TestForeignFoldMidIdentity` cases pin pass 0.
  - **Residual window (rewrite saves).** The scan runs for default saves and for
    a rewrite that names `retired_rows` (`collect_foreign = not rewrite or
    retired_entries is not None`): the retired rows are matched, so their disk
    copies drop, but never emitted, and any other window-region line the snapshot
    lacks is kept. The Regenerate replace write is that case, so a workflow result
    landing during its await survives. Such a row is a same-process dual write:
    its window copy can reach the slot after the save that kept its disk line
    as foreign. The cached fast path therefore re-emits a cached foreign line
    only while no window (or retired) entry carries it, by the scan's id tier
    (`_drop_carried_foreign`: equal `meta.mid`, corroborated by
    `(role, content)` or `ts`), so the next save writes that row once. Other rewrite saves (rewind / fork)
    intentionally truncate the window and are same-session/same-process, so they
    **skip** the foreign scan and can still clobber a concurrent cross-process
    append that lands between the pre-lock window snapshot and the lock — a known,
    narrow residual window (the dropped tail is handled by the rewrite's
    archive-diff, not the foreign scan).
- **The metadata line is a fold, and three of its fields only move one way**
  (`metadata_line.py`, encoding through `metadata_codec.py`). A full save rebuilds
  the slot-owned fields from slot state
  and carries every key another layer owns (`carry_unowned_metadata`); a forced
  or closing save of a message-less slot merges instead, writing clearable fields
  even when empty because a merge cannot delete a key, and only into a line that
  exists. The periodic pass (`DashboardPersistenceCoordinator.flush_slot_now`)
  forces this merge for a dirty message-less slot, so a `session_create` newborn's
  sidebar color or title edit reaches its birth line while a plain empty tab still
  gets no file. Only that pass passes `refuse_stale_empty_merge`: inside the
  transcript lock `merge_empty_window` then refuses (`refusal_under_lock`, returned
  as the reason, `_save_slot_to_history` returns False and keeps the slot owed)
  when another writer committed a newer queue or a different slot now holds the
  name. A closing merge is never refused. `memory_mode` is the stricter of the retained mode (the slot's, folded
  with the session's execution record, live or durable) and the line's own, a carried
  `execution_context` record is tightened to match, and the committed tightening
  reaches the event loop through `pending_slot_memory_mode`. `last_user_at` is
  the later of the stored stamp and the newest row carrying
  `HUMAN_TURN_META_KEY`, compared one candidate at a time so an unusable stamp
  costs only itself; it is unowned, so a window with no human row keeps the
  stored value. `dismissed_source_links` is the union of the slot's set and the
  on-disk line -- dismissals only grow -- written as the sorted, validated,
  cap-smallest prefix (`_capped_dismissed_line`); while the slot's set is
  unhydrated or an unlink transaction is open, only the on-disk line is carried
  forward (re-validated and capped the same way).
- **A closed slot's late save keeps its close** (`metadata_line.keeps_own_close`).
  `closed`/`closed_at`/`closed_id` are slot-owned, so an open-shaped full save
  erases them. The close's archive save marks its slot under the transcript lock
  once its write commits (`note_close_recorded`, the `after_commit_under_lock`
  hook), and only when its own transcript took the close. An owed dismissal's
  marker write (`record_deferred_dismissal`) marks the popped original the same
  way when it commits and is not superseded (`DeferredDismissal.slot`). A popped
  slot keeps its close fence, so a full save the marked slot issues afterwards --
  a turn that outlived the close's cancel wait -- writes back the close the line
  carries, `closed_id` verbatim, and on a linked or channel transcript keeps the
  file's mtime as the close does. Every other save keeps the erase: a reopen is a
  new slot object, a close that puts its slot back releases the fence, and the
  hand-over drain runs only when the archive did not commit. The empty-window
  merge never erases a close (the codec omits an open close from a merge).
- **What changes on every turn stays off the first line** (`history_turn_state.py`).
  A field on that line that moves with each turn would make each turn replace the
  whole file. Three facts live in `<sessions dir>/.turn-state/<stem>.json` instead,
  a small owner-only file replaced whole: the running local turn (its generation and
  the ids of the rows it is anchored to), `last_user_at`, and each participant's
  `last_at`. `overlay` is its only reader (`_read_metadata_status` and the channel
  session list call it, so `get_metadata` answers with it applied). Only the slot save
  writes it, under the transcript lock: `record` after the rows committed, and
  `ends_with` before the rows that end a turn, naming the last of them, so a process
  that dies between the two writes leaves a turn that reads as ended; a test holds both. A turn
  that starts in a chat with no rows (the app's own greeting) is recorded too. `same_line` lets a save append when the first line differs in
  those times alone. The line keeps the times as of its own last write.
  Privacy, a close, the creator, the title, tags, the folder, the queue and
  consolidation progress stay on the line, and a change to one still replaces the
  file. The file holds no message text. Lost or old, it costs one interruption
  notice or an older place in a list: `overlay` ignores a file that cannot be read, that is
  a link or sits in a linked `.turn-state/` (a linked sessions folder or data home is fine), that names
  another `created_at`, or a time more than five seconds past the transcript's own mtime
  (a restored backup), and `anchor_holds` ignores a turn whose rows the transcript
  does not hold, already marks `turn_end`, or ends with the row `ends_with` named. A failed write of the file is
  logged and does not leave the chat unsaved. A delete and a move to the trash remove it, so a
  restored chat shows the line's times, and the session sweep removes one whose
  transcript is gone. A writer that puts back a line it read drops the running turn first
  (`history_schema.without_running_turn`). An export and the app-host copy leave the file out, and
  a fork starts without one. An earlier release does not read it: it
  sees the line's older times and no running turn, and every row. A save that keeps a closed
  channel chat's older mtime can leave a time past the five seconds, so that chat shows
  the line's time until its next whole write.
- **The turn-in-flight marker** (`turn_marker.py`). A local turn's opening row is
  saved, by an append, before the turn is dispatched, and the turn's generation
  goes to the turn state above with that save. The teardown marks the newest row
  `turn_end` before the closing save, so the reply, its end and the cleared turn
  land together. An earlier release kept the generation and a bounded copy of the
  opening row (`turn_in_flight_prompt`) on the line; a restore still reads both, and
  the first save drops them. Every restore path calls
  `_reconcile_local_turn_marker` once its window is loaded: such a copy with no row of
  its identity anywhere on disk is re-appended, keeping the row's `mid` and
  `sendId`, its attachment lists, its `injectKind` and the marks that say whose
  text it is (`textInjected`, `cardOrigin`, `slackText`, `turnActor`, `appLabel`,
  `author`) and the inbox deliveries the turn took (`inboxDeliveryId`, one id or a
  list), so the webhook inbox and a channel server's inbox find the row and do not
  deliver its message a second time (the row that admission saves carries them too, and for
  such a turn a save that fails ends the turn with an error before the model gets the
  message), each re-checked, and never the person-typed `human` mark or a
  directive flag. A Shared Crew restart note finds that row by its `sendId` and
  adds no second user row, nor a second note when the reconcile's row already
  follows it. Unless the newest turn already
  ends in an error row or in the user's own Stop card, one `error` row
  (`meta.kind = "gateway_restart_interruption"`) lands past the window boundary
  so the next save writes it. `_latest_turn_shows_an_error` reads past the
  text-less assistant row a turn's file changes ride on when it follows that turn's
  error row (`system_notices.newest_first_past_file_changes_row`). An unanswered opener gets the row too: it proves
  the interruption to `is_turn_interrupted`, but a chat cut after a tool call
  showed the person no reply and no error. A second restart before that save re-decides from
  the same bytes, so rows do not accumulate. A turn's exit clears the marker,
  except when the gateway is going away (a signal shutdown, or the `close_all()`
  final drain of an in-app restart) and the turn has not landed: that marker is
  kept, because the process ending is the interruption it records.
- **Title state round-trips with its provenance** (`metadata_codec.py`). The
  save writes `title_origin`, `title_refresh_mark` and `title_low_signal` beside
  the title; a restore redacts the title for display and resolves the three
  (a legacy titled session with no origin reads as `"user"`), then
  `_rebase_rehydrated_refresh_mark` re-bases the mark against the user turns the
  window holds, counted with `chat_title._counts_as_user_turn` -- after the marker reconcile, which can re-append an opener.
  Restored dismissed source links are re-validated against the identity grammar
  and capped at `_MAX_DISMISSED_SOURCE_LINKS`, with the drop logged once.
- **Retired modes restore as plain chat.** A slot persisted under a
  `_RETIRED_MODES` value (`crew`, `orchestrator`) comes back with no mode
  (`_restored_mode`), and a request still naming `orchestrator` is coerced to
  plain chat (`_coerce_requested_mode`).
- **The persisted-entry memo.** `_build_message_entry` caches the post-redaction
  entry keyed by a hash of the whole message plus its attachment target, bounded
  by `dashboard.chat_entry_cache_max_entries` / `chat_entry_cache_max_bytes`
  (re-read after a config write) and a per-entry ceiling. An entry is charged its
  key, the entry and its written line; of a longer window the newest rows that fit use it.
- **Consolidation offset & rotation generation**: `last_consolidated` is an
  absolute message index. The readers that slice or count by it
  (`consolidated_offset`, `unconsolidated_count`, `get_unconsolidated`,
  `snapshot_for_consolidation`) read it through one helper that answers 0 for a
  value `int()` cannot read or a negative one, since a negative slice start would
  skip the head of the transcript. When the snapshot repairs the marker that way it
  also returns a sub-offset of 0, because the stored sub-offset is a position in
  the row at the old marker. That pair has one reader, `_live_position`, which
  the snapshot slices by and the retry-span check (`_attempts_describe_current_span`)
  compares a charged attempt against, so a failure on a repaired marker counts
  toward the cap. `advance_consolidation_sub_offset` reads the marker
  through the same helper and, when it repaired it, saves `last_consolidated = 0`
  in the same write as the sub-offset, so the next pass resumes the head instead
  of restarting its first slice. The consolidator snapshots it (as `total`) BEFORE its slow
  LLM call and writes back via `mark_consolidated`. A rotation firing during that
  await truncates the file and shifts every surviving index, so the stale offset
  can no longer be applied. Detection uses a monotonically-increasing
  `rotation_generation` counter in the metadata line -- the transcript's
  content-identity counter, bumped by every write that makes the messages a
  different body of content: a rotation (`_maybe_rotate`), a dashboard rewrite
  save (regenerate, rewind, fork) and a channel transcript merge; absent
  field == 0 for legacy files: the consolidator snapshots it alongside the offset
  (`rotation_generation()`) and `mark_consolidated(key, total, generation=…)`
  resets `last_consolidated` to 0 whenever the generation changed — **regardless
  of how many messages the rotation retained**. This closes the gap a pure
  `offset > msg_count` heuristic misses (a rotation retaining ≥ the offset leaves
  `offset ≤ msg_count` true yet still shifted every index, silently marking
  never-consolidated retained messages as done); the `offset > msg_count` check
  remains as a defense-in-depth fallback for legacy callers that pass no
  generation. Reconsolidating a few already-processed messages is harmless and
  idempotent; dropping unprocessed ones is a persisted data-integrity failure.
  The generation guards only a consolidation in flight. A dashboard rewrite save
  that lands after one finished compares, under the transcript lock, the message
  rows below `last_consolidated` in the payload it writes with the rows on disk
  (`metadata_line.consolidated_rows_kept`) and lowers the marker to the first row
  that differs or is gone, so a rewind, regenerate or edit that keeps the chat as
  long or longer has the replaced rows read again. A rewrite that leaves every
  row below the marker in place keeps it, and an append save compares nothing.
  Each rewrite save decides against the file it replaces, so a rewrite retried
  after a failed write decides again.
- **Client-supplied row `meta` survives the whole path (the client-meta
  survival contract).** The `meta` a dashboard send carries (`POST /api/chat`
  body) rides onto the user row it becomes and reaches every
  reader unchanged: ingress drops only `RESERVED_ROW_META_KEYS`
  (`chat_handlers.py`: the keys the gateway mints itself -- `decisions_strip`,
  its receipt carrier, the human-turn marker, the turn-actor stamp, the
  cross-session sender `relay`, the note identity keys `mergedFrom` and
  `noteId` that make a row a merge card, and `noteRowFor`, the closing flush's
  stand-in for `noteId`), plus
  `mid` on an app's send to a user session through `permissions.sessionApproval`,
  where the gateway mints the row id (see
  [app-kit-platform](app-kit-platform.md)); `_redact_meta` (`chat_utils_display.py`) redacts credential- and exfiltration-shaped
  STRING values recursively and is not a key allowlist, `slot.append` broadcasts
  the row's `meta` on the WebSocket `chat_message` echo
  (`include_metadata=True`), `_save_slot_to_history` writes it verbatim on the
  JSONL line, and `read_messages_chained` / `GET /api/chat/slots/{slot}` return
  it on rehydrate. A client may therefore stamp a semantic key on a send and
  read it back from the row wherever the row is drawn -- the optimistic bubble,
  the echo, a reloaded transcript, a second tab -- with no per-slot client state:
  `sendId` (delivery identity), `origin: 'widget'`, and the "Request a Feature"
  flow's `featureRequest: true` (the stamp `isFeatureRequestRefusal` in
  `transcriptRenderers.tsx` keys the usage-limit form fallback on) all
  rest on it. A later allowlist on client-supplied meta would break them
  silently, so the contract is pinned end to end -- ingress, live row, WS echo,
  JSONL line, chained read, slot fetch -- by
  `test/test_chat_send_client_meta_survival.py`, which uses a non-`sendId` key
  (`featureRequest`) with `decisions_strip` as the reserved-key control, beside
  `test/test_chat_send_echo_scope.py`, which pins `sendId` alone.

### Vocabulary deletes drive slot writes: commit, then sweep

Deleting a folder or a tag is two durable writes in two stores that share no lock:
the vocabulary row leaves `folders.json` / `tags.json`, and every slot still naming
that id must lose it from its own session metadata. The ordering, and the shape of
the cancellation protocol around it, live in `dashboard/snapshot_commit.py` and are
shared by both vocabulary stores.

- **Commit before sweep, never the reverse.** Clearing `folder_id` (or stripping the
  tag) BEFORE the vocabulary write leaves a conversation durably unfiled when that
  write then fails — the rollback is withheld by the same condition that withheld the
  persist, so nothing puts the filing back. A failed commit therefore leaves every
  slot untouched and not dirty, and no rollback closure is needed.
- **A cancellation is not proof the removal landed.** `asyncio.to_thread` hands the
  write to a worker that cannot be interrupted, so a cancelled handler's bytes still
  reach disk — but a cancellation can equally arrive while awaiting the store lock,
  before any write. The handlers tell the two apart with a PER-REQUEST confirmation:
  the folder store's existing `on_committed` hook and the tag store's hook of the same
  name on `_commit_tags_snapshot`, both of which fire under the store lock only after
  the persist confirms, and are skipped for a no-op or rolled-back transaction. An
  unfired hook refuses — it re-raises without sweeping — because unfiling against an
  unprovable removal is the unrecoverable direction. There is deliberately no
  store-wide "committed vocabulary" set: the question is always about one request's
  own write, and a shared set would answer a different one.
- **The sweep runs to completion even when the handler is going away**, via
  `chat_utils.run_to_completion`. The work owed after a durable mutation —
  the slot writes, the slots push, and the operation's single audit line — would
  otherwise be skipped by a cancellation arriving in the gap between the two halves,
  leaving the row gone and slot metadata still naming it. Cancellations are captured
  and re-raised in a fixed order, commit before sweep.
- **Each forced slot save is pinned to the transcript AND the slot name** it was
  authorized against, with `expected_history_key` and `expected_slot_name`. The sweep
  force-saves, so without the name pin a close that COMPLETED during the vocabulary
  write is still in the pre-commit capture and its metadata line is rewritten without
  `closed`, which resurfaces the tab (absent means cleared for a slot-owned field). The
  name pin refuses exactly that case, because the popped object is no longer what
  `_slots` holds under its name — while a close whose save FAILED is restored under the
  same name, so the strip still persists for it. The transcript pin cannot substitute:
  a close does not move routing, so the history key is identical either way.
- **A close already in flight is published, because the capture cannot see it.** The
  pre-commit capture reads `state._slots`, so it reaches a slot a concurrent close pops
  DURING the delete but not one popped BEFORE it — and a close whose save then fails
  restores the same object still naming the deleted id, which the periodic flush makes
  durable with no later pass able to reach it. EVERY path that pops a slot and may put it
  back therefore wraps its whole frame, restore included, in `close_in_flight` — the
  single-tab close (an app's `ChatSlotSDK.archive` closes through it), the bulk stale-tab
  archive and History resume's reserved build alike, and both sweeps iterate that registry alongside `state._slots`. A second popping path
  left unwrapped reopens the hole in full, so the pairing is pop-with-restore, not
  close-the-tab.
  The registry is keyed per REGISTRATION rather than by slot name or by object: by name,
  because a same-key recreate can put a replacement on the name while the original is
  still closing; by object, because two closes can overlap on ONE slot, and whichever left
  first would then unregister the other. A slot a sweep reaches twice costs nothing — the
  first visit removes the id, so the second takes the sweep's `continue` — so distinct
  entries are the safe direction. It is partitioned per dashboard state, and held weakly,
  so a delete on one state can never sweep a slot owned by another sharing the process,
  and a discarded state's entry is collected with it. The in-memory strip is what matters
  here: the durable save is refused by the name pin above while the object is out of the
  map, and the restore then puts back an object already stripped.
  History resume's reserved build is held out of `state._slots` across its tail's
  awaits (the containment hook, the reopen write), so it registers from the retraction
  until the publish or its refusal's discard: a delete that commits in that window strips
  it before it is published, and one whose write fails strips nothing.
- **Scope beyond the two deletes.** Because the shield-and-drain protocol lives in the
  commit helper both stores call, every tag create and update and every folder edit
  holds its store lock until a cancelled disk write finishes, rather than returning
  while the worker is still writing. That is the point: releasing the lock early lets a
  later mutation lose to the older in-flight write.

## Session Archive (`history_files.py`, `history_rewrite.py`)

Lines that ARE intentionally dropped (rotation, compaction, history edits) are
archived instead of being permanently deleted:

- **Archive location**: `~/.kiro/crew/sessions/archive/{safe_key}__{YYYYMMDD-HHMMSS}[-N].jsonl`
  (`-N` only when two archives land in the same second),
  where the separator is `ARCHIVE_SEGMENT_DELIMITER`. It is `__` rather than a dot
  because session keys legitimately contain dots (a Slack `thread_ts`), which a
  right-most-dot parse would attribute to the wrong session.
- **A segment belongs to the whole stem before its LAST delimiter**
  (`history_files.archive_segment_stem`). `_safe_key` keeps underscores, so a
  chat whose stem is `<stem>__more` also has segments starting with `<stem>__`.
  Readers that list the archive with `scandir`/`iterdir` (the session digest,
  for every stem it is handed, canonical and legacy; the person-message check
  in `transcript_person_rows.py`; the crewmate prune pass) compare the parsed
  stem to their own exactly, with the name's case kept. The glob reader
  (`GET /api/session/archive?key=`) goes through
  `history_files.archive_segments_of(adir, stem)`: it keeps the glob's own case
  and suffix rule and refuses a file whose last delimiter is not right after
  the stem. The rotated read (`rotated_segment_paths`, behind
  `read_rotated_messages`, `iter_rotated_texts` and `rotated_row_count`),
  `chain_mid_rotation` and the transient-session delete
  `delete_memory_consolidation_session` list with
  `history_files.archive_segments_listed` instead, which matches by the same
  rule, so a folder that cannot be listed raises rather than reading as never
  rotated. The milestone chat count and the unkeyed `GET /api/session/archive`
  group by the parsed stem; the list reports it as `key` and the rest as
  `stamp`, and a file with no delimiter keeps `key` = its stem and
  `stamp` = "". A live transcript's stem is its whole file name.
- **Triggers**: `_maybe_rotate()` (>10MB), `rewrite_session()` (compact), and the
  dashboard rewrite path (`_save_slot_to_history` with a snapshot /
  `rewrite=True` / `_pending_rewrite` → `_archive_dropped_lines`). The default
  frozen-prefix dashboard save archives only the originals of the rows the
  file-change bound rewrites (`file-changes`) and its foreign-dedup drops
  (`foreign-dedup`).
- **No second rotate copy**: `_maybe_rotate` leaves out of its segment every
  dropped row that carries a `meta.mid` and that a `rotate` segment of the same
  chat already holds with every field equal
  (`history_archive_text.already_archived`). An id-less row is always archived:
  two real id-less rows can be equal in every field. Only the leading run of
  such rows is left out, and the first row that is not one ends it: the full
  read folds a segment whose head repeats the archive's tail, and a gap inside
  that head would break the fold. When the row after that run has no id and
  the newest `rotate` segment holds it (a crash before the live rewrite left
  that copy), the run is cut back to the last index where the newest segment's
  rows start, or to nothing: the read folds an id-less row only by the
  identical head of adjacent segments. The digest encodes with `surrogatepass`, so a row that
  persisted an escaped lone surrogate is digested too. An open tab saves its
  whole window back after another writer's rotation, so without this each later
  append archived that window again. The read walks segments newest first and
  stops once every dropped row is found, or after the first segment whose first
  row is not newer than the oldest dropped row (`ts` compared as instants). Each
  segment's digests are held by its stat in `_digest_memo` (16 MiB), filled by
  the rotation that writes it, so a chat that rotates on every append does not
  read its segments again. A row it does not find is archived as before; when
  every dropped row is found, no segment is written.
- **Atomic writes**: the text is written and synced under a staged name
  (`.deleting-*`, which no reader lists and the hourly sweep removes) and then takes
  the segment's name in one step that never replaces a file (`_publish_segment`: a
  hard link, a rename on Windows, and under the chat's lock a check and a rename on a
  volume without hard links), so a crash leaves no cut or empty segment. A save marks
  no segment with a line that does not read
- **Durable before the replace**: `_archive_lines` fsyncs the archive file and
  syncs the archive directory and its parent (`atomic_write.fsync_dir`, a no-op
  on Windows) on every call before it returns, and raises if any sync fails.
  The parent is synced even when the directory already exists, because an
  earlier call may have created it and failed that sync. Every trigger archives
  lines its transcript rewrite is about to remove, so the archive must reach
  disk first. A failed write or sync removes the file that call created before
  raising (best effort; a failed removal is logged and the sync error is still
  raised), so a lasting fault leaves no archive copy per retry. The same holds
  one step later for rotation, for compaction (`rewrite_session`) and for the
  dashboard save (`_save_slot_to_history`): when the transcript rewrite after
  the archive raises and the transcript is unchanged (same inode, size and
  mtime), the archive it just wrote is removed; a rewrite that replaced the file
  before failing keeps its archive, the rows' only copy. The dashboard save
  removes every archive its payload wrote (a rewrite's dropped tail, the
  file-change bound's originals, the foreign-dedup drops) and then clears the
  slot's `_frozen_prefix_cache`: a retry served from that cache would write the
  bound's output and leave out the dedup drops without archiving either again,
  so it re-reads the file and archives what it drops once more.
- **Durable replace**: every write that renames a new copy over a whole
  transcript syncs its data first, because an unsynced replacement can come
  back empty after a power loss and the kept rows are in no other file. The
  history store's writers go through `history_rewrite.rewrite_transcript`,
  which has no `fsync` switch: rotation, compaction, `mark_consolidated`, the
  consolidation sub-offset, `update_metadata`, `clear_closed`, and the agent
  selection rollback. That holds for the metadata-only rewrites too, since they
  replace the whole file. The hot ones (`mark_consolidated`, the sub-offset
  write, the prefs position and `update_metadata`) go through
  `history_rewrite.rewrite_metadata_line`, which stages and syncs the
  replacement before taking the session lock. Under the lock it compares the
  rows of the staged copy with the rows of the file, byte for byte, and renames
  the copy only if the file still holds exactly the line 0 and the rows the edit
  was built from (and the key still names the same path). Rows that were only
  added after those are copied to the staged file then, and those alone are
  synced there. Anything else, another rewrite or an edit in between, discards
  the staged copy and rebuilds the edit under the lock, synced there. So
  appenders never wait on the flush of the whole chat, a chat that goes on
  talking does not make the whole copy again under its lock, and no row or field
  that landed in between is lost. An edit that writes nothing reads line 0 and
  no row. Pinned by `test/test_history_metadata_rewrite.py`.
  The directory is synced after the lock is
  released, best effort, since the rename has already happened. The dashboard
  save in `chat_persistence.py` calls `atomic_write(..., fsync=True)` itself.
  The channel transcript migration syncs the directory (`fsync_dir`) before
  every orphan delete, including a retry whose merge is unchanged and so skips
  the write, because the orphan holds the only other copy. On macOS `os.fsync` does not issue
  `F_FULLFSYNC`, so the drive's write cache is not flushed; that is the
  repo-wide `atomic_write` policy, not specific to transcripts.
- **Fail closed**: an archive failure never lets the rewrite drop the rows.
  Rotation declines to rotate, compaction (`rewrite_session`) raises with the
  transcript untouched, the dashboard rewrite path raises so the save writes
  nothing (a rewind answers `503 rewind_save_failed`; a Regenerate's replace
  write that raises keeps both replies, in memory and on disk), the file-change bound keeps the
  prefix as read, and foreign-dedup keeps its lines.
- **Retention**: configurable via `session.archive_retention_days` (default 30
  days; `-1` or `null` disables cleanup so the user manages deletion manually).
  `_cleanup_old_archives()` reads the value from config when called with no
  explicit `retention_days`, and is rate-limited to once per hour. A segment a
  dashboard save cut, or one holding a row such a save dropped, has
  `"retain": true` in its header: the sweep leaves it, and deleting the chat
  removes it. The mark covers the whole segment, so a save does not rotate while a
  segment it would mark also holds a row the save does not drop, one only the archive
  has or one the live file keeps: the file stays over its size until retention removes
  that segment, or until a save may drop every row it holds, and that save rotates it.
  A rotation or a rewrite, by any process, also ends the wait, since the live rows it
  was about have moved: the next save judges the file again.
  Each save that waits asks for the hourly sweep.
  With retention off it waits too: a mark would still be there once retention is on. A segment whose header is damaged may be one of those, so the sweep
  leaves it too. While
  `config.json` or `config.local.json` does not read or parse (a link whose target
  is gone included), or the load raises, the
  value reads as `-1` (`config.unparsed.read_as_defaults`): the defaults' 30
  may stand in for an owner's `-1`, so no expired segment and no crew log is
  deleted (a deleted chat's staged segments still go), and the first sweep after
  the file is fixed catches up. Session
  search reads the `rotate` segments, and every search cache is keyed on the
  live file, which retention does not touch, so the sweep deletes segments
  through `history_archive_text.remove_expired_segments`, one chat at a time
  under that chat's transcript lock, dropping its search index rows, semantic
  chunk rows and chat history search cache (a cache built before a rotation
  still holds the rows the rotation moved into the segments) in the same hold
  and before the files, so a failed drop leaves the segments for the next sweep
  to retry. Before that hold the sweep judges
  each segment as the sensitive-session guard does, in a hold of its own, and it
  writes the verdicts to the chat's record (`_note_verdicts`), synced, before the
  segments go: the guard reads them afterwards. A segment that could not be read or
  noted, or that changed since, stays for the next sweep; one with a damaged row, or an
  empty one, is noted as not clear. `_archive_lines` runs under the archived chat's
  lock, so it does not sweep inline: `_start_cleanup` runs the due sweep on its
  own thread (`ARCHIVE_RETENTION_THREAD`, one at a time), which holds no lock
  when it starts. Inline, a writer holding chat A that waits for chat B while
  B's rotation sweeps A would deadlock.
  shortcut: a second long-lived process keeps its own warm fold memo until its
  next write to that chat.
- **The same pass expires closed SESSION LEDGERS**, on that same setting and
  inside that same throttle: `_cleanup_expired_crew_logs()` hands the resolved
  window to `kiro_crew.crew_log.store.sweep_expired()`. One switch governs both halves
  because a session's message bodies live in its ledger — expiring the transcript
  archive while the ledger it points into grew forever would keep the larger half
  of the same history indefinitely, and a second setting for it would be a second
  thing to find and turn off. The ledger half is imported lazily and contained: it
  runs on the ARCHIVE path, where raising would turn "a ledger tree that could not
  be swept" into "a transcript that could not be archived", trading a disk-space
  problem for a loss of history. An absent `archive/` directory does not end the pass
  early, since a session holds a ledger long before anything of its transcript is
  archived.
- **API**: `GET /api/session/archive` (list), `GET /api/session/archive/{name}` (read with path traversal protection; without `meta.crew_tool`, the engine's kind and status of a tool call, which only the owner's Crew API reads; the 250,000 characters are counted without it)
- **Rotated history stays pageable.** `read_messages_chained_full(key)` returns,
  per chain key, that key's `reason="rotate"` archive segments (filename-stamp
  order, numeric `-N` collision suffixes sorted numerically; looked up under the
  stem rotation named them after, the live file's own, which for a Slack thread
  still logging in its pre-migration bare `<ts>.jsonl` is `<ts>`, as
  `ConversationLog._path` resolves it) followed by the
  surviving file — the pre-rotation timeline. This is the **pagination corpus**:
  the slot-detail handler's `before`/`next_before` cursors address its collapsed
  rows, and the fork path prepends the same rotated rows so a clicked index
  resolves to the same message (`read_rotated_messages_chained(key)` returns just
  the rotated head). Only `rotate` segments participate — `compact`,
  `foreign-dedup`, and rewrite drops are content the product DISCARDED and never
  resurface. The no-limit slot-detail branch advertises an archived head via
  `has_more=true` / `next_before=<collapsed rotated-row count>` instead of
  retiring the affordance. The resume route's first page, and its answer for an
  already-open chat, carry the same cursor: `next_before` and `total` count the
  rotated rows ahead of the live window, so the next older page is the one slot
  detail serves. The count is `archived_prefix.count` while its record vouches
  and the window was counted on the file's current rotation generation; any other
  window, an open one of a chain, or an unvouched count, is placed in the full
  reader's deduplicated corpus instead (`archived_prefix.live_offset`), whichever
  file of the chain rotated. Plain `read_messages_chained` keeps its
  archive-blind semantics: `_disk_older_count` and `last_consolidated` offsets
  are counted against the un-archived files and must not shift when a rotation
  lands. Rotated rows parse with a per-key cache invalidated on the segments'
  stat signature. It holds at most 8 keys and drops an entry unread for
  `_TRANSCRIPT_CACHE_IDLE_TTL`, as `_msg_cache` does, so a chat's parsed archive
  rows (tens of MB for a long chat) leave memory once nothing has read them.
- **Replayed rows reach a page by HTTP only.** A resume, an import, a restore, a
  fork and a window rebuild append stored rows with `broadcast=False`, so no
  `chat_message` frame carries one: a page takes such a frame as new writing and
  puts the row below the rows it holds. The resume route answers with the newest
  200 rows of a 500-row window, so a page that opens a chat from History could not
  even recognise the older ones (`test_resume_replays_silently.py`). A row written
  after the answer was built is sent live as any new row, and the page keeps it
  below the answer's rows when its frame arrives first
  (`resumeFromHistory.fulfilled`, `rowsLandedDuringFetch`). When that row is the
  finished reply of which a running chat's answer holds the first part, the part goes
  (`withoutFinalizedFold`), so the reply shows once.
- **A page in the live rows does not read the archive.** A paged slot-detail
  read whose page lies wholly in the live rows needs only how many archived rows
  come before them (`dashboard/archived_prefix.py`). Each chat keeps a record
  of them, `archive/.rotated/<stem>.json` (`history_archive_text`): every
  segment's size, mtime, row count and transient-row count (a segment recorded
  without the last one still serves a page), and the identity of the live file's first
  row (`meta.mid`, else a digest of ts, role and content) that those rows all
  come before. `_maybe_rotate` adds its segment once its live rewrite has landed,
  and `read_messages_chained_full` writes the whole record once it has found no
  row in two files, so an archive older than the record is parsed once. The
  record is derived data and is trusted only while it describes the files as
  they are: every segment on disk is in it unchanged, and the live file still
  starts with the row it names. The page is then read from the live files by
  the bounded readers and `total`, `next_before`, the cursor and the
  prompt-above index are moved up by the count. The full reader still serves
  when the record does not vouch (a rotation cut off before its live rewrite, a
  whole-file save that put archived rows back at the head of the live file,
  rows on both sides of a rotation cut that the full read takes for copies),
  when a chain member after the first rotated, when the count moved during the
  read, when a page's archived rows cannot be read alone (`archive_page`), when
  the prompt-above scan runs out of live rows with budget left, and when the
  window's oldest durable row is not the row at the slot's `_disk_older_count`
  (a rotation landed under a loaded window). A segment of another reason, or an
  empty one, counts 0, recorded after one read of its header. One whose first line
  is a message or another record, or names no `reason`, has lost its header
  (`history_files.damaged_segment_header`): every read takes it for damaged, never for
  discarded rows. A size rotation's readers give the newer segments before they stop at
  a bad one. An edit of a rotated chat is refused over a segment with no header, and an
  import names one it leaves out (an export logs it). The Crew Mode lock stays on for
  good once archived rows are gone, retention included, when the chat has rotated
  (`rotation_generation` past 0) or still has segments. A record alone never locks a
  chat that has not rotated: the trash leaves a chat's record behind, and a new chat
  that reuses the key reads it. A write stamps a record it starts with the live file's
  `created_at`; one that keeps the entries of a record without one leaves it unstamped,
  since those entries may be another chat's. A reader ignores a record only when both
  carry one and they differ; a record or live file without one is trusted, and so is a
  record that cannot be read, or any record when the live file cannot be read or decoded
  or is gone. A write with no live file (a copy a channel merge retired, or a restore not
  yet published) keeps the record's own `created_at`; when the record names a chat, or one
  is set aside, it adds no segment and retention keeps a segment with older rows that the
  record does not list, removing the rest. A channel merge first clears the `created_at`
  of the copy's record, so deleting the channel chat removes it. A writer that finds another chat's record renames it to
  `<stem>@<created_at>-<digest>.json` instead of replacing it. A write waits, and
  retention keeps the segments it could not note, when the live file cannot be read or
  decoded; a live file read whole without
  `created_at` writes as before. A restore from the trash puts back the record with the
  restored file's `created_at`, and never fails the restore; when it cannot, the chat
  reads its set-aside record in place of another chat's, or of no record, and its next
  write of the record puts it back. A new segment's
  name is chosen against every record of the key, so it never takes a name a trashed
  segment will come back to. Retention reads a segment
  before it takes the chat's lock (under it on Windows) and checks the file's size and
  mtime again under it. Deleting a chat
  removes its own records, once the transcript is gone: the key's record only after a
  read shows it names that chat or none. One that names another chat of the key, or
  cannot be read, stays, since that chat may come back from the trash. One file lock, `archive/.rotated/.lock`, covers every write of a
  record and retention's note with the delete that follows, in all processes; a read
  that cannot get it writes no record, and retention keeps the segments until its next
  sweep. The entry of a segment that is gone stays in it, with a fifth
  number when retention removed the segment: 1 for clear, else 0. The entry of a
  segment that lost rows holds both counts, the rows it has now and the most it was
  recorded with. This, with the header's own count, detects missing rows, not edited
  ones. A rotation syncs the record it writes; a read that writes one syncs it only
  when it holds one of those numbers, which no file gives back. A record that is
  there but cannot be read counts as one that names a segment that is gone. Retention still applies: archives past
  `session.archive_retention_days` are deleted, and the history behind them
  becomes unreachable again — pageable-rotated-history is best-effort by design.
  The same corpus is what `memory_recall` `open` reads to find a member memory's
  source span by its stored first and last `ts`, so a rotation between the write
  and the read does not move the span, and rows a rewrite discarded are not found.

### Pairing a session key with its files

`transcript_stem(key)` returns the filename stem a key's transcript and archive
segments share — the sanitized key (`dashboard:chat-1` → `dashboard_chat-1`). It is
public so callers that account for or reclaim a session's disk usage
([session-storage](session-storage.md)) resolve the pairing here instead of
re-deriving the sanitization. A second copy of that rule would drift the moment
this one changed, and the failure is silent and destructive: the pairing misses,
and a caller deleting "the session" removes one half and leaves the other behind.

### A chat stored only under an old file name

A tab saves to `dashboard_<tab name>.jsonl`. An earlier version could store a chat as
`dashboard_dashboard_<name>.jsonl`, or under letters a tab name does not keep
(`dashboard_café.jsonl` opens as the tab `caf-`). The chat is read from its file, but
`write_guards.delete_won` finds no file at the tab's own name, takes the chat for a deleted one
and drops the rows. **Such a chat says so when it opens**: `dashboard/unsaved_notice.py` adds
a `notice` row after the owner's reopen and after the start has built the tab. The dashboard
draws it from its token `chat_not_saved` in the reader's language (`gatewayNotice.ts`).

It asks `delete_won` itself about the built slot, so the row shows when the saves are
refused and only then. A failed read is tried once more and then adds no row: the save
that meets it is tried again too. At the start the check has the start's own limits (*No file
can hold the restore*), and one that runs out of time adds no row and is not tried again. A
persistent chat whose old file records no `created_at` gets no row: its first turn writes the
plain file's metadata line (`bind_session_execution`), and with no creation time to compare
`delete_won` then lets its saves through. A tab
whose rows still wait on disk gets the row when they load, so the start reads none of them,
and a bounded open of such a tab loads its window. The row carries the time of the row before
it, or none, is not sent live and is skipped by the sidebar's activity and unread scans
(`slot_row_memo`), so it moves no sidebar time and marks nothing unread. It does not count as a row that waits to be
saved, so a close that a new message interrupts does not fail over it, and a clear leaves it in
the window (`unsaved_notice.row_index`). Only a tab that saves to another file than the
one it was opened from is asked about (`unsaved_notice.saves_elsewhere`), so any
other chat costs one string test. A task run's transcript that names no session is such a tab too.
A read-only chat (`relay_archive.py`) takes no message and gets no row. No file of the chat is changed. The row points to a new chat, because a fork of such a chat is refused too.

**The start adds no row of such a file to a tab that is already open.**
`_recent_session_slot_name` gives each file the name of the tab it opens as, so the second pass
finds the open tab and leaves it alone. With no tab open, the session listing names only the
newer of a plain file and its stacked copy, and the start builds that one. It names both
`dashboard_caf-` and `dashboard_café`, and when the start is to build both, it builds the one the
tab saves to. No file is changed: the other of these two stays in history, and the older of a
plain file and its stacked copy stays on disk unlisted. In a Bot's thread the row's token is
`bot_chat_not_saved`, because a Bot has no second chat; neither door gives a Bot's thread the row
now. The Bot's own chat page draws no notice
rows (`isCrewmateChatRow`, decision 2026-10-09), so that row shows where Sessions draws the
thread. A stacked copy never opens as a Bot's thread, and the start does not count it as a chat it
could not bring back.

- `set_title(key, title)` — persists a title into the session's metadata line (first line of JSONL)

Each writer of a stored title (`update_metadata`, `update_metadata_if`, the dashboard slot save) then calls `session_names.title_stored`, and the chat's running session, on a harness that takes its name from Crew, reads the stored title and is renamed when it is another ([claude-code-provider](claude-code-provider.md), *The adapter's session title*). It never fails the write.

### A Bot's own DM thread is never auto-titled

A slot with `mode == "member"` is one long-lived conversation with one
Bot, and the sidebar names its row after the Bot (its display name,
else its name), derived from the member binding at render time
(`lib/memberThreadTitle.ts`). `chat_title.py` therefore skips it on
every background path: `_maybe_auto_title`, the refresh (`_refresh_blocked`) and
`generate_manual_title`, which answers `""`. Opening the thread
(`POST /api/members/{slug}/thread`) stores the Bot's display name as its
title with origin `member` (`name_member_thread`; a title a person set, origin `user`, is kept, and a stored name follows a renamed Bot on the next open; a rename saved while the Bot's own thread is loaded on its current memory store retitles it at once through `mate_folders.follow_display_name` (a legacy thread on a named store that has had no turn yet follows on its next open), and the new title reaches disk with the slot's next save),
so the tab title and command palette read the same name. The Members page
header and the chat page never draw a member thread's title row, so no rename
or regenerate control exists for it there. Sessions a Bot opens for its workers are
ordinary slots and are titled as usual.

### Session titling is independent of `memory_mode`

Auto-titling (`dashboard/chat_title.py:_maybe_auto_title`) runs for **every**
`memory_mode` — `persistent`, `incognito`, and `temporary` alike — and the
resulting title is persisted for all three. This is deliberate, not an
oversight:

- Titling reads only the slot's **own** messages and prompts the shared `_bg`
  session. It neither reads stored memory nor writes any, so neither of the two
  guarantees a non-persistent mode actually makes (`is_restricted` → no
  consolidation/lessons; `blocks_reads` → no memory-context injection) is
  engaged by it.
- Persisting the title discloses nothing new. `_save_slot_to_history` has no
  `memory_mode` gate, so an incognito/temporary slot already writes its **full
  transcript** to its session JSONL for tab recovery, gateway-restart restore and
  the History browser. The title is a summary of content that is already on disk
  in the same file, and `restore_recent_sessions` skips only on `closed`, never on
  `memory_mode`.

Gating titling on `blocks_reads` would therefore buy
no privacy while leaving temporary tabs permanently labelled "New Session…".
The manual `POST /api/chat/slots/{slot}/generate-title` endpoint has no such
gate either, so a temporary session can be titled and persisted on demand.
Do not reintroduce a `memory_mode` condition here without first changing what
`_save_slot_to_history` writes.

### A restricted transcript is kept; what is derived from it is not

Incognito and temporary sessions persist their transcript exactly like a
persistent one. The mode's
guarantee is about LEARNING from the conversation, not about the conversation
existing: consolidation (`HistoryConsolidator`), the MCP chat-history tools,
memory injection, lesson writes, the session summary and the workflow/task
snapshots all gate on the `memory_mode` the metadata line carries, and the
transcript is what the user reopens from History. Two rules follow for the
writer:

- **The line records the strictest mode known.** The slot's own `memory_mode`
  and the live execution carrier can disagree for a moment (a mode switch
  publishes the carrier first; a queued-prompt flush can outlive a close that
  tightened the slot). The save reads both -- inside the transcript lock, like
  every other field on the line -- and writes the stricter, so a restart never
  re-reads a looser mode than the session ran under. A carrier that raises
  `MissingExecutionIdentity` (a pre-carrier member record) falls back to the
  slot's own mode; every other unreadable carrier still fails the save.
- **The on-disk `memory_mode` is a ratchet.** Both writers of the line -- the
  full save and the empty-window metadata merge -- fold the mode the line
  already carries into that stricter-wins read, so a later writer on the same
  key can only tighten the field, never loosen it. The rows a restricted slot
  committed outlive the slot: its close pops it, `get_or_create_slot` hands the
  freed key to a persistent slot, and that slot's saves rebuild the line from
  their own state. Without the fold the first such save would relabel the
  committed private rows persistent and hand them to every learning reader. A
  persistent slot recreated on a restricted key therefore writes under the
  restricted mode, with no store name (next bullet). An absent or unrecognised
  on-disk value reads as persistent and tightens nothing.
- **An unreadable line is deferred; a corrupt line is rewritten strictest.**
  `get_metadata_status` answers `readable=False` for two different facts, and
  the writers tell them apart through `metadata_line_state` (`readable`,
  `transient`, `corrupt`; `METADATA_LINE_*`). A TRANSIENT failure -- the file
  could not be opened after the bounded retries -- clears on its own, so the
  full save raises and `_dirty` stays armed, the empty-window merge and
  `update_metadata_if` return without writing, and the next attempt re-decides.
  A CORRUPT first line -- bytes on disk that are not JSON, or not UTF-8 at all,
  which every atomic line writer makes permanent rather than a write in flight
  (the first line is read as bytes and decoded on its own, so undecodable bytes
  are never mistaken for a read in flight) --
  never clears, and a writer that kept deferring on it would never persist a
  row again: `closed` could never land and the tab would resurrect on every
  restart. So the WRITERS rewrite it: the full save and `_update_metadata_locked`
  (reached by `update_metadata_if`, which runs its guard against the line as it
  will be rebuilt; its opt-in `require_existing` refuses a session that has no
  file, checked inside the write lock, while the default still upserts) replace the first line, keep the rows after it, and stamp
  `memory_mode` at the STRICTEST mode (`STRICTEST_MEMORY_MODE`, the last of
  `MEMORY_MODES`) with no `memory_store`, whatever the slot or the fields say.
  The line's real contract is unknowable and the ratchet forbids relabelling it
  looser, so the strictest mode is the only value the rewrite may carry; the
  live slot then follows the tightened line like any other fold. A corrupt line
  therefore becomes a restricted transcript, never a persistent one. The healed
  line carries no `created_at` when the title or merge writer heals it (the
  identity is unknowable, and a minted one would read to the owning slot's next
  full save as a fresh incarnation after a delete); the full save's own heal
  stamps the slot's recorded identity. `_update_metadata_locked` splits the file
  by bytes, so an undecodable first line reaches this rewrite like one that is
  not JSON, while rows after it that are not UTF-8 are carried through byte for
  byte (line 0 is rebuilt and their bytes appended unchanged), and it stages the
  result through `atomic_write`, which writes every byte, so a short write never
  publishes a prefix of the transcript. That whole-file path is the fallback:
  `_update_metadata_locked` first tries `history_rewrite.rewrite_head_streaming`,
  which reads only line 0, stages the new line 0 through `atomic_write` and copies
  the rows after it in 4 MiB chunks, so the transcript is never held in memory.
  It writes the same bytes, except that `\r\n` row ends (the ones `append_line`
  writes on Windows) stay as they are where the whole-file path folds them to
  `\n`, and the stored message count carries over because no row changed. A file
  it cannot handle (no row after line 0, a line 0 that is not UTF-8 or holds
  another line boundary, rows with a `\r` not followed by `\n` or with bytes that
  are not UTF-8) writes nothing there and takes the whole-file path. A line 0
  ending in `\r\n` is read as ending in `\n`. A non-durable merge whose new line 0
  is byte-equal to the stored line re-serialized (the bytes a rewrite would
  publish) has its callback return `history_rewrite.KEEP_HEAD`: no row is read and
  nothing is written, and the merge returns True, so `require_write` callers and
  `after_commit_under_lock` still see the fields as committed: opening a Bot chat
  and admitting a turn merge fields that are usually there already, and a copy of
  a long transcript under the session lock otherwise costs seconds per merge. A
  durable merge still rewrites, because the line it read may not be synced yet;
  a value JSON tells apart from the stored one (`1` against `true`) is a change.
  Pinned by `test/test_history_metadata_noop_skip.py`. A plain chat's turn passes
  `unless_bound=True` to `bind_session_execution`, so it makes no such merge when
  line 0 already holds its binding. After every check the bind makes, the bind reads
  line 0 under the transcript lock and skips the merge when its own compare-and-set
  predicate passes and the line holds every field the merge would write, as
  `record_agent_selection` does for a Bot chat's turn. A skipped merge and one that
  changes nothing read no row: a bare `\r` row, which the whole-file path folds into
  a row end, stays as it is until a write that rewrites the file, and a chat with a
  row that is not UTF-8 keeps its file. A metadata read
  finds the chat's last state line through `history_state_places`, which searches the
  whole file once when the file does not match its note, as after a replacement
  without `history_state_places.replaced`. A plain chat's turn reads the record
  without the lock first, in its admission and at the start of the bind
  (`read_session_execution`), so that search falls on the skip's read under the lock
  only when the mismatch arises between the bind's own read and the lock.
  `test/test_execution_noop_bind.py`
  pins that a line holding the binding is not merged, that a line that differs or
  lacks a field is merged, and that a skipping call still refuses on the ownership
  check, an `expected` mismatch, a refusal raised before the persistent branch, the
  predicate's refusal and a binding committed before the lock is granted.
  `test/scale_budget/test_turn_admission_work.py` pins that a warm plain-chat send
  merges no binding its line holds, that a changed binding is merged, and that the
  warm send opens its transcript once less than the same send with the skip off.
  The full save's frozen-prefix and
  rewrite-archive reads split the file the same way, and its frozen prefix takes
  the rows after an undecodable first line by position, so the rows older than
  the in-memory window survive the heal. The first `append` likewise creates a
  transcript through `atomic_write`: it appears with its whole metadata line or
  not at all. READERS are unchanged: the derivation seam
  and every identity-sensitive reader refuse both states, a corrupt line before
  the heal because it cannot be read and after it because it is restricted.
  `read_session_execution` names the two refusals apart: a CORRUPT line answers
  "session record is unreadable (its first line is damaged); start a new chat
  (memory is intact) or archive this one", because no retry reads it, and a
  TRANSIENT one keeps the plain "session record is unreadable". History resume's
  last metadata read before it builds the slot runs on the event loop, where the
  bounded retries cannot pause: a TRANSIENT answer there refuses the resume with a
  retryable `resume_conflict` (409; an app gets its uniform 404) instead of
  building the slot from an empty line, and a CORRUPT line resumes as an empty
  one, because no retry would ever open it and the resumed slot's next save
  rewrites it.
- **A restricted line names no `memory_store`.** See
  [session.md](session.md): with no carrier written for a restricted session,
  the store name is what the restart would read as a legacy owner claim and
  refuse. The member is re-selected from `agent` on the next turn. The store is
  gated on the FOLDED mode above, so a persistent slot writing under a
  ratcheted restricted line names none either.
- **A title-born header carries the mode too.** `_persist_title` can be the
  FIRST writer of a session's line (the on-send titling attempt runs before the
  turn-end save and the periodic flush), and a header with no `memory_mode`
  reads back as persistent after a restart — restored with memory writes
  allowed and listed in History as an empty persistent session. So the title upsert of an
  incognito/temporary slot includes `memory_mode`; a persistent slot's does
  not, because the transcript save owns the field. The title upsert folds the
  on-disk mode under the line lock like every other writer, and the full save
  canonicalises a rehydrated slot mode before applying the stricter-mode fold. If
  the titler outlives a closed restricted slot and a persistent replacement now
  holds the same transcript, it tightens that live replacement and its carrier
  before the metadata write. A failed write re-reads the line off-loop and restores
  the replacement only when the restricted mode did not become durable, matching
  the rows-only hand-over's commit-witness rollback.
- **A rows-only hand-over never files restricted rows under a looser line.**
  The close/cleanup drain (`_persist_handover_tail`) writes a popped original's
  unsaved tail with `rows_only=True`, which defers every slot-owned field —
  `memory_mode` included — to the line a same-key replacement published. A
  restricted original draining onto a PERSISTENT replacement's line would
  therefore put private rows under a line that says persistent. The line is a
  ratchet any writer may tighten, so when the retained mode is stricter than
  the line's the drain folds it in and TIGHTENS the line — `memory_mode`
  becomes the stricter value and a carried `memory_store` is dropped, since a
  restricted line names no store — and the rows land under it; the
  replacement's title, folder, tags and pin are not the drain's and stay. The
  LIVE replacement is tightened with it, in process and before the write
  (`_tighten_replacement_to_restricted_original`): the session summary and the
  export gate on `slot.memory_mode` and then read the whole transcript from
  disk, so a persistent replacement would hand the original's rows to a model
  or a file. The carrier compare-and-set runs before the live slot and restricted
  marker mutate, and retries once from a fresh carrier read, so a failed compare-and-set
  leaves no slot state to roll back. Its live carrier is tightened in place with its
  identity intact;
  the durable `execution_context` record carried on the line is folded to the
  line's mode by the same save (`_tighten_carried_execution`, also on the
  full-save carry), and the turn-start binding folds the line's canonical
  `memory_mode` into a live-first carrier and republishes the stricter carrier
  before memory context is built. A durable-only `read_session_execution`
  already folds the line itself. This is the same file the
  other race order reaches: a line the original had committed ratchets the
  replacement's own save down to the restricted mode.
  Refusing instead would lose the reply the user was watching with no retry
  path (the slot is popped), which is why the drain tightens rather than
  refuses. The reverse (a persistent tail onto a restricted line) commits and
  keeps the line's stricter mode untouched, as stricter-wins requires. The
  tightening is reachable only when the original committed nothing before the
  close; the replacement's next full save folds the tightened line back in, so
  the ratchet holds. If the hand-over save then fails, the line is re-read off
  the event loop while holding the transcript derivation lock: a mode at least
  as strict as the attempted tightening proves the atomic rows-and-line
  replacement landed and keeps the live tightening; a persistent or absent line
  permits restoring the replacement's prior mode, marker and same-generation
  live carrier only while that exact witness is still current. The carrier
  rollback runs inside the transcript hold and is safe off-loop because the live
  execution registry serializes it with its own lock; loop-owned mode and marker
  changes wait until the worker reports that rollback. Every line writer records
  the live holder's monotonic pending mode after its atomic rewrite and before
  releasing the transcript lock. Thus a concurrent tightener ordered before the
  read is visible in the line, while one ordered after it is visible in the
  pending witness re-checked on the event loop before rollback. An unreadable or
  busy line keeps the tightening, as does any restricted rollback floor, failing
  closed until a later read or save settles it. Carrier rollback never restores
  vouched authority; the next binding re-establishes that from independent identity.
- **A live slot follows a tightened line.** The hand-over tightens its replacement
  in process (above); the other writers reach the live holder from the event
  loop instead. A save thread that folds the line stricter than the slot's own
  mode records it as pending state. Each off-loop save registers adoption on
  its loop-bound executor future rather than after the await, and guarded saves
  shield that future so worker completion applies the pending mode and re-derives
  the restricted-key marker even when the awaiting task is cancelled; adoption
  targets the slot on which the committed mode was recorded, including a live
  same-key replacement, while the periodic flush remains a redundant convergence
  path. The turn-start binding
  reads the metadata
  line beside the live-first carrier, republishes the carrier at the folded mode,
  then tightens the slot from that same result. So a persistent slot
  recreated on a restricted key is restricted in memory too, and export, the
  summary and the memory gates never keep reading a persistent slot over a
  restricted line.
- **One derivation seam gates every reader that learns from a transcript.**
  A reader that DERIVES from a transcript -- hands rows to a model, a peer, a
  downloadable file or a memory store -- can be handed rows a restricted line
  already governs if it checks a mode and then reads rows in separate steps: a
  live slot can lag its file (a same-key persistent recreation of a closed
  restricted tab; another writer -- a second gateway on the same data home, a
  hand-over drain, a subagent or cron -- tightening the line while the slot
  still reads persistent), and a line read once is a snapshot a writer can
  tighten before the rows are read. Guarding each consumer separately does not
  end that class, so it is removed at the read seam instead:
  `ConversationLog.derive_messages` / `derive_messages_chained` /
  `derive_recent`, and `snapshot_for_consolidation(key, withhold_restricted=True)`,
  validate the line (`transcript_withholds_derivation`: `memory_mode` through
  `is_incognito_transcript`, failing CLOSED on an unreadable line, an absent
  file being no refusal) and read the rows under ONE `_locked` hold -- the same
  lock every tightening writer takes -- and raise `TranscriptWithheld` instead
  of yielding rows. `derive_messages_chained` locks and validates EVERY
  transcript in the tab-id chain (`chained_keys`) before reading. It resolves
  the chain once more inside the hold, validates that settled set, and reads
  only those settled keys directly through `_read_messages`; it never performs
  a third resolution that could pull in an unlocked, unvalidated member, and it
  preserves the plain reader's shared-list identity when the index knows no
  chain. A member that joined between the resolve and the hold is answered as
  `TranscriptBusy`, the same answer `publication_hold` gives a changed chain: a
  membership change is "cannot vouch right now", not a privacy verdict, so the
  export maps it to its retryable 503 rather than to the privacy 400. A
  restricted sibling of a legacy tab therefore governs the whole
  chained result. `derive_messages_chained_full_with_keys` and
  `derive_within_chain` take `withhold=False` for one reader only, an app's
  read of its own chat (`crew_api_chat_items`): the chain is locked and
  validated the same way, an unreadable line is still `TranscriptBusy`, and a
  restricted one is no refusal. The public `derivation_hold` context is the single
  timeout-mapping seam for these reads. A lock the seam cannot take
  within the acquire ceiling is answered as `TranscriptBusy` (a
  `TranscriptWithheld`): the reader cannot
  vouch for the contract, so it gets no rows and every best-effort skip holds;
  the export and the tunnel map it to their retryable 503, the MCP
  `get_chat_session` says retry rather than private. A full save that meets a
  transiently unreadable EXISTING line refuses (raises, `_dirty` stays armed)
  before the ratchet can fold an empty dict as `persistent` over a restricted
  line; a corrupt line it rewrites under the strictest mode (the ratchet bullet
  above). Every deriving consumer is on the seam: the session summary
  (`chat_summary`, skip with reason `memory_mode`), every transfer bundle
  (`session_transfer._read_chained_history`, shared by the file export -- 400
  `export_slot_not_persistent` -- and the tunnel send -- 400
  `transfer_slot_not_persistent`, each auditing `denied`), the History
  browser's `list_sessions(summarize=true)` leg, the suggestions prompt
  (`suggestions._build_context`, session dropped), the MCP history tools
  (`search_chat_history` row dropped; `get_chat_session` refused as
  `refused_incognito`), and the consolidator (both snapshots refuse as
  `_CONSOLIDATION_REFUSED` with no failure charge; skill detection reads through
  `derive_messages`). The plain reads (`read_messages`, `read_messages_chained`,
  `recent`, ...) stay for transcript PLUMBING -- resume, save, rewind, fork,
  mirror, the History browser, migrations, injections -- which must see a
  restricted transcript. `test/test_transcript_derivation_seam.py` enumerates
  every plain-read reference in the source tree against a named plumbing list,
  so a new consumer written against a plain read fails the suite and must
  either move to the seam or declare itself plumbing in the diff.
- **One publication seam gates every transcript-derived durable or egress
  publication.** `ConversationLog.publication_hold(key, expected_keys=...)`
  takes the chained lock set used by `derive_messages_chained`, re-resolves and
  validates every settled member's live metadata line, and holds those locks for
  one durable write or synchronous response commit. Any chain membership change
  raises `TranscriptBusy`; egress callers pass the exact settled keys returned
  with the rows used to assemble their bundle. A restricted line raises
  `TranscriptWithheld`; lock timeout or unreadable metadata also raises
  `TranscriptBusy`. Intent and one-line summary sidecars, consolidation's
  preference/project/lesson/episodic writes, and auto-skill stage/create/refine
  writes enter this seam after their model calls. Export constructs its response
  under the hold; transfer revalidates immediately before the tunnel POST. A
  threading lock is never held across an await, so network transmission is the
  accepted residual window. `test/test_transcript_derivation_seam.py` enumerates
  the publish consumers, reasons the two await-bearing builder exceptions, and
  pins revalidation between assembly and commit. History search's query-time
  restricted-session filter reads the live metadata line (`list_sessions` plus
  `get_metadata`) on every query; its text index only shortlists content and is
  not the privacy snapshot.
- **The suggestions builder skips restricted transcripts.**
  `suggestions._build_context` walks `list_sessions_indexed()` and pulls each
  session's last user messages and their replies into a prompt shipped to the model and cached
  for the dashboard; it skips any session whose `memory_mode` is restricted,
  mirroring `chat_folder_suggest`, so a restricted transcript is never read
  there at all.

## HistoryConsolidator (`history_consolidation.py` and its `history_consolidation_*.py` owners, re-exported by `history.py`)

Background task that fires once a session's message count reaches
`_CONSOLIDATION_THRESHOLD` (30) messages past its last consolidation offset.
A preference-only pass whose result is discarded because the user spoke while
the model read the window (`_CONSOLIDATION_STALE`, "conversation changed during
extraction") keeps the window pending and waits
`_CONSOLIDATION_STALE_RETRY_SECS` (300 s) before the next turn may start another,
so a live chat does not start and bill a discarded pass on every turn.
Global history extraction uses its own lazily created `_consolidate` session to extract:
- `history_entry` → appended to today's daily history file
- `preferences_update` → overwrites `preferences.md` if changed
- `projects_update` → overwrites `projects.md` if changed

The two `*_update` keys belong to the legacy V1 Markdown path only: they are
asked for and written only for an unmigrated, non-member memory store. A migrated
V1 store and a private V2 member store write structured records only (see
[memory-skills-hooks](memory-skills-hooks.md)). Each message is formatted by
`_fmt_message`, which replaces image references with the stripped-image marker, so
the extraction turn carries text and no image data.

The separate session removes semaphore contention between long extraction turns
and short `_bg` metadata jobs; cheap dedupe and merge judges remain on `_bg`.
Their prompts are self-contained, so both pass `fresh_conversation=True` and
each judge leaves `_bg` on an empty conversation where its provider swaps
conversations in place; elsewhere `_bg` recycles as before (see
[session](session.md)).
The extraction session can idle-expire and is recreated on demand without
native session-map resume.
Active turns hold the existing session semaphore and survive idle cleanup.
The session semaphore queues jobs, and every job starts on an empty conversation:
`_call_llm` asks `background_turn` for `fresh_conversation=True`, which, before
the permit is released and whether the turn succeeded or failed, opens a new
conversation on the same running process (`new_conversation()`). The old
session's teardown deletes its backend record (KAS `_kiro/session/delete`;
kiro-cli terminate plus the guarded `sessions/cli/<sid>` unlink). When the
provider has no `new_conversation` or it raises, the key is `reset` instead,
so the next job starts on a new process with no history; once that reset
returns, the old conversation's backend record (a Codex rollout, a kiro-cli
replay log) is deleted through the provider's `cleanup_session`, and a reset
that raises deletes nothing. INFO names the path
taken, once per job, and the context-driven recycle does not run for this key.
A failed turn's warning names the served model and the prompt size. A reply
with no usable JSON object logs those two facts and the reason its attempt is
charged with, `unparsable reply (<n> chars[, no closing brace])`, and none of
the reply's text, which can quote the chat being consolidated. An empty reply
is free only on a backend in `ACP_BACKENDS_REPORT_USAGE` whose turn billed
nothing; an empty reply that billed, or any empty reply from a backend outside
that set, is charged as `empty reply`.
Private V2 extraction retains its per-store `memory-consolidation:` session and
cleanup path: once `remove` retires the runtime, the session's mapping, its Crew
transcript and the conversation's backend record (`cleanup_session`) are deleted;
a `remove` that raises keeps all three. One `_consolidate` pass keeps that session
for all of its member calls (the extraction, then the kind labels or the lesson
quotes; `begin_member_consolidation_pass`): each later call on the same store
starts by emptying the conversation the call before it left (`new_conversation`),
so the pass's last call opens no conversation it never uses, and the pass's
`finally` retires the runtime once. A call on another store, or one that fails
before its turn, retires its own runtime as before. When the conversation cannot be
emptied (a provider without `new_conversation`, or one that fails), the next call
retires that runtime before it starts its own. Acquisition timing includes startup and semaphore acquisition;
it is not a measurement of queue wait alone.

**Row counts off the loop.** `maybe_consolidate(key)` runs on the event loop
after every completed dashboard, Slack and task-runner turn, and
`check_idle_sessions()` on every sweep. Neither reads the transcript there: the
turn that just ended moved the file, so the message cache misses and a count on
the loop would read and decode the whole transcript. Both go through one counter,
`HistoryConsolidator._count_off_loop`, which runs in a worker thread
(`asyncio.to_thread`):

1. A key inside its retry deadline is not counted: `retry_eligible` would
   refuse its pass anyway. This is what stops a backed-off chat counting every
   turn after a restart, before `_prefs_offset` is read back. The worker thread
   reads the deadline (one metadata read) before it counts. The idle sweep reads it
   first in its own stat thread and starts no count for such a key; the count's
   check catches a deadline armed between the two.
2. Otherwise `ConversationLog._count_messages(key, hold_writer_lock=False)` gives
   the exact count. A warm message-cache entry, or the count stored in the
   transcript's `.msg-count` sidecar while its size and mtime still match,
   answers it; otherwise it streams the file one line at a time through
   `transcript_count.count_messages`, which shares `message_row` with
   `_read_messages_locked`, so the count and the full read cannot disagree and
   rows other processes appended are counted too. It materializes no row list and
   fills no cache. It never takes the per-file writer lock, because an on-loop
   `_locked` caller acquires that lock blocking and would otherwise wait out the
   whole count.

The stored count outlives the writes that change no row, so a turn that ends after a
rename or a memory pass counts nothing. Each writer settles it under the transcript's
lock:

| Writer | The stored count |
|---|---|
| an append, a dashboard save that appends | plus the rows it wrote |
| a write of line 0 alone that copies the rows (rename, tags, agent, the markers of a memory pass, memory mode, lease, retry record), `clear_closed`, `repair_undecodable`, the removal of a torn state line | carried (`carry_count`): both first lines are counted, since a damaged one can be a row to the full count |
| a write of line 0 that takes the whole file (bytes the copy refuses) | removed |
| a compaction | the rows it wrote |
| a rotation | the rows it kept when the count before equals its lines, so that every line is a row; else removed |
| a dashboard save that replaces the file | the rows before the window plus the rows it wrote when it copied the older rows from the file (`store_count_after_write`); else left stale |
| a rewind, an edit, a channel merge, another program | left stale: the size or the mtime differs, and the next count reads the file |

A writer that puts the mtime back never leaves an old count behind: the new file could
match it by chance. The exception is the closing save of a chat that shares its transcript,
for example with a channel: when it writes the file from its text instead of copying the
older rows, it puts the mtime back and leaves the count stale.

Neither reads the config on the loop either: a config load stats the config files,
and on a slow disk one stat can hold the loop. The turn-end check and the session-end
check (`consolidate_session`) read the memory write switch in a worker thread before
they read the transcript, and the pass reads its settings (the write and lesson
switches; the deferral, selection, routing, tier, origin and lesson-dedup modes; the
extraction guidance; the shared-access list) in worker threads too. Nor do they stat
the transcript on the loop. The idle sweep stats the keys one sweep examines (their
stamp and retry deadline) in one worker thread (`_idle_sweep`). The session-end check
reads the transcript's existence and deadline in its eligibility thread
(`_session_end_eligibility`). The `retry_eligible` checks after a count, inside
`_consolidate` and in the manual trigger (`POST /api/memory/consolidate`) run in a worker
thread as well.

`_read_messages_locked`, which every `_read_messages` caller shares (the
consolidation pass's off-loop snapshot among them), reads one
`_TRANSCRIPT_READ_CHUNK` (2^20 characters) at a time and splits lines across chunks into
the same pieces a whole-file `splitlines()` gives. A single whole-file `read()`
or `splitlines()` holds the GIL for the whole file, so it froze the loop even
from a worker thread (0.67 s on a 400 MB transcript).

One count runs per transcript file at a time. The claim is matched like `_busy`, from
the keys' possible file stems (`_count_in_flight`) without touching the disk, so two
spellings of one key share the claim. The thread future is shielded: a
cancelled caller cannot stop the read, so the claim is kept until the thread
finishes. A turn that ends while a count runs starts nothing, because the next
turn's count includes its rows and the idle and session-end passes extract from
the same tail. After the count, the busy check is repeated (an idle or
session-end pass may have claimed the transcript meanwhile), then the
`retry_eligible` check with the counted total, and the pass runs inside the same
task. The idle sweep schedules a count only for a key past its throttle, not busy
and outside its retry deadline, so a key in backoff costs one metadata read in a
worker thread and no count. `_prefs_offset` advances to the count the pass prompted (`PrefsWindow.end`)
only when the prefs pass completes without a refusal, raise or cancellation. A prefs pass whose turn came
back with no reply or an unparseable one, or could not be dispatched, returns
`_CONSOLIDATION_EMPTY`; a parsed `{}` is a completed pass with nothing to write,
because the prefs-only prompt asks the model to omit unchanged keys. On
`_CONSOLIDATION_EMPTY` the offset stays put, the history span's attempt cap is
not charged, and `_prefs_retry` arms an in-memory retry-at for the key from
`_CONSOLIDATION_BACKOFF_BASE_SECS`, doubling per consecutive empty pass up to
`_CONSOLIDATION_BACKOFF_MAX_SECS`. `maybe_consolidate` schedules nothing for a
key inside that deadline, and a completed prefs pass clears it. The retries have
no count cap: the window is retried at most once per deadline, and the deadline
is in memory, so a restart retries it on the next turn.

**The prefs position survives a restart.** Each completed prefs pass also writes
its window end and the `rotation_generation` its snapshot read to the metadata
line (`prefs_consolidated`, `prefs_consolidated_generation`) through
`ConversationLog.mark_prefs_consolidated`, a `rewrite_metadata_line` write that
never moves the end back and writes nothing when the generation moved. A failed
or refused pass writes nothing. The first threshold pass for a key in a process
reads it back (`ConversationLog.prefs_position`); an end recorded under another
`rotation_generation` reads as no recorded end. A transcript with no recorded end
(a new session, one written before the end was recorded, or one rotated since) starts
at `max(last_consolidated, total - _PREFS_RESEED_MAX_ROWS)`, 120 rows: the rows
before that stay unconsolidated for the history pass, which reads from
`last_consolidated`, so a long chat is not re-read from its marker after a
restart. The reseeded floor carries the generation of its row count, just as a
recorded or in-memory floor carries its own generation. The seed is kept separately
in `_prefs_seed` before the scheduling checks and survives every unsuccessful attempt,
so new rows do not move its start forward on retry. It is discarded on completion
or when its generation no longer matches. `_prefs_offset` and `_prefs_generation`
track completed windows only. Only a completed window records a position
on the metadata line; an uncompleted seed does not survive a restart.
If the pass snapshots a
new generation, it starts at that snapshot's history marker instead of skipping
rows by the stale floor. A count spanning a generation change is discarded and
retried on a later check, without taking the writer lock.
The idle throttle is set
only when the history pass completes without one. A pass that raises has already
logged it. A count that fails to read logs a warning and skips that check.

The two `*_update` values replace the whole file, so each is gated by
`_is_plausible_memory_file()` before writing: a value that does not start with
the file's mandated markdown header (`# User Preferences` / `# Active
Projects`) is discarded with a warning instead of written. This rejects
protocol-word answers (the literal string `unchanged` and similar), which would
otherwise destroy the file AND — because the next consolidation prompt embeds
the file's current content — prime every later pass to echo the placeholder
into the other memory file, keeping both destroyed until a human rebuilds them.
The prompt sanctions omitting the key entirely when nothing changed (the write
path treats a missing key as no-change), so a compliant model never needs to
echo the file back — removing the temptation that produces placeholder answers
and saving output tokens each pass; the header gate remains the backstop.
The gate requires the exact mandated header as the first line AND a body that
does not normalize into a known placeholder ("unchanged", "no changes needed",
"N/A", …); markdown emphasis wrapping is stripped first so a decorated
placeholder cannot bypass the set. An empty body after the exact header is
accepted (deleting the last entry is a legitimate complete file), and there is
deliberately no size floor — a legitimate memory file can be a single tiny
bullet, and a legitimate consolidation can shrink a bloated file by half or
more. The discard warning logs only the rejected value's length, never its
content, because raw model output can contain anything and the log ring feeds
the dashboard.

Non-blocking via `asyncio.create_task`. Requires `SessionManager` to be passed
at construction time; consolidation is silently skipped if no session manager
is available.

**Bounded prompt input.** A history pass renders at most
`_CONSOLIDATION_PROMPT_BUDGET_CHARS` (65,536 characters) of transcript, taken as
a message-aligned prefix of the unconsolidated tail by `_consolidation_chunk()`.
The budget counts characters rather than bytes because it exists to fit a
context window, which is measured in tokens: code points track tokens evenly
across scripts, while a byte budget would give a CJK transcript a third of the
span it gives a Latin one.
The tail is otherwise unbounded — a session that goes a long time between passes,
or whose consolidation kept failing, renders every message since the marker into
one prompt, and past some length no provider accepts it, so the span that most
needs extracting becomes the one that can never be extracted. The budget charges
the `"\n"` the prompt builder joins with, one per message after the first.

The split is message-aligned because `last_consolidated` counts messages: a
prompt cut mid-message would leave the marker describing a boundary that does
not exist in the transcript. A first message that alone exceeds the budget is
prompted anyway rather than refused — its size is a permanent property of the
transcript, so refusing stalls that session (and everything queued behind that
message) forever, while sending it is no worse than the unbounded prompt the
budget replaces and terminates through the ordinary attempt cap.

**The marker follows the prompt, not the snapshot.** Both the success path and
the abandon path advance `last_consolidated` to the end of the PROMPTED prefix
(`AttemptedSpan.prompted`), never to the snapshot total. Advancing past the
prefix would mark messages consolidated that no model has read, dropping them
from memory silently — the same loss on the failure path as on the success path.
A long tail therefore drains over successive passes.

**A quota refusal never counts toward the abandon cap.** When the provider
refuses the turn before any text streams with an error tagged `usage_limit` (a
spent allowance, such as Kiro's overage limit) or `throttle` (a rate limit),
`_call_llm` raises `_ConsolidationNotDispatched`. The span then arms the
environment backoff (`_CONSOLIDATION_BACKOFF_BASE_SECS` doubling, capped at
`_CONSOLIDATION_BACKOFF_MAX_SECS`, 24 h) and keeps its attempt count, so a quota
outage of any length abandons nothing; the span is retried once the limit lifts.
Every other billed failure still counts, a reply cut at `max_tokens` or
`max_turn_requests` included: it is a failed attempt, never a parsed answer.

**An abandoned span is announced.** When a failed attempt reaches
`_CONSOLIDATION_MAX_ATTEMPTS`, the abandon path logs a WARNING, marks the
prompted prefix consolidated, and then calls
`HistoryConsolidator.on_abandoned(key, message_count, reason, char_count=...,
last_slice=...)`. The callback
defaults to `None`, and an exception it raises is logged at debug and never
undoes the abandon. The gateway sets it to
`GatewayOrchestrator._notify_consolidation_abandoned`, which posts one
bell-feed notification (kind `agent`, title "Memory consolidation gave up on
a session", or "... on part of a session" when `char_count` names a dropped
slice of one message, `meta.kind` `consolidation-abandoned`, `meta.session_key`) naming
the session, the number of dropped messages and the failure reason, and
saying their history, preferences and lessons were not extracted. A marked
span no longer appears in any pending listing, so this notification is the
only user-visible record of the loss; with no dashboard state the method
posts nothing. A consolidator built outside the gateway (`cli_knowledge.py`,
`cli_server.py`, `dashboard/server_runtime/skill_learning.py`,
`eval/runner.py`) leaves the callback unset and abandons with the WARNING
alone.

`AttemptedSpan.total` stays the transcript's extent at snapshot time and is not
collapsed into `prompted`. The retry accounting stamps both
(`consolidation_attempts_count` and `consolidation_attempts_prompted`) and needs
both. `total` is what a later transcript is compared against to tell new content
from the same content; collapsing it into the prefix would read as growth on
every later check, handing a failing span an unlimited supply of billed retries.
`prompted` is what says whether that comparison means anything: an attempt that
stopped short of `total` covered a prefix, and appending messages cannot change a
prefix, so `_attempts_describe_current_span` does NOT let growth release the cap
for a bounded attempt. Without that, a permanently over-budget head message in a
session still receiving turns would reset its attempts on every idle window and
never reach the cap that abandons it.

**Sub-chunking an over-budget head.** A single message can alone exceed the
prompt budget (the "prompted anyway" case above): prompting it whole is rejected
by any provider with a context ceiling, so the span would only ever reach the
abandon path and lose the whole message. Instead the head is sliced into
budget-sized, stable-boundary windows (`_slice_head_for_budget` /
`_slice_boundary`) and only one window is prompted per pass. The durable
`last_consolidated` marker does NOT move until the LAST slice succeeds; a
non-final slice advances a durable *character* offset into the head instead, so
the next pass resumes where this one stopped and the attempt cap can abandon at
most one slice rather than the whole message. Four metadata keys carry this
state:

- `consolidation_sub_offset` — the character offset extraction has reached in
  the head message now sitting at `last_consolidated`. The next pass slices from
  here.
- `consolidation_sub_offset_generation` — the `rotation_generation` the
  sub-offset was recorded under. The sub-offset is honoured ONLY while this
  equals the live generation (see the invalidation rule below).
- `consolidation_attempts_sub_offset` — the sub-offset the current retry
  accounting is charged against, so a failed slice is scoped to
  `(offset, sub_offset)` and growth BEHIND the head cannot release a bounded
  sub-slice's attempt cap.
- `consolidation_attempts_sub_bounded` — records that the charged attempt was a
  bounded sub-slice, so `_attempts_describe_current_span` keeps the cap through
  message growth behind the head rather than reading it as new content.

The head is sliced against its image-ref-STRIPPED content
(`_consolidation_head_content`), stripped once over the whole message before any
slice is cut. `strip_image_refs` masks fenced code spans, so a raw `content[start:end]`
cut landing inside a fence would flip the fence parity the slice presents and
either strip a reference the whole-head scan would mask or leave a real one to be
inlined into a prompt the sub-chunking path exists to keep image-free. Resolving
references once over the whole head removes that ambiguity. The slice is then
rendered with its image references already resolved (`_fmt_message(...,
prestripped=True)`): a second `strip_image_refs` over a slice that begins inside
a fence would see a different fence parity than the whole head and could still
corrupt a reference the whole-head scan deliberately preserved, so the sub-slice
render skips it and quotes the already-resolved content verbatim. The slice-size
measurement uses the same `prestripped=True`, so a slice's raw width predicts its
rendered width directly.

**Per-head slice ceiling.** A head near the transcript cap
(`_SESSION_MAX_BYTES`, 10 MB) would slice into ~160 budget-sized pieces — ~160
sequential consolidation LLM calls, each holding up every message behind it, the
per-head cost scaling with the message's size unbounded. Once the durable
sub-offset has advanced `_CONSOLIDATION_MAX_HEAD_SLICES` (8) whole slice spans
into the head AND more than one slice of content still remains, the head is
retired: its remainder is marked consolidated the same bounded, FAIL-SAFE way the
attempt cap retires an unprocessable span — the marker advances past the whole
chunk, a warning is logged, and the user-facing abandon notice fires naming the
dropped remainder. A head whose remainder fits in one more slice is NEVER retired;
it drains in full, so no span that would fit a single extra slice is dropped
unread. The retire is NEVER silent; silently marking unread content consolidated
is the exact data-loss bug the sub-offset machinery exists to prevent. The
already-sliced prefix keeps whatever it extracted, and the tail behind the head
consolidates on the next pass with a fresh budget. The bound is on CHARACTERS, so
a near-span head is prompted about `N` times (≈ 512 KB of one message) and
content whose lines advance well under a span can take up to roughly `2 * N` — a
small constant either way, far past any genuine conversation turn.

**A rewrite that changes the head must drop a live sub-offset.** `consolidation_sub_offset`
describes a character position inside ONE specific message — the head at
`last_consolidated`. Anything that changes which message sits there, or changes
that message's content, makes the offset describe a different (or shifted)
string, and resuming a slice at a stale character position would seek into
unrelated content and mark its unread prefix consolidated — silent loss. Two
mechanisms enforce the drop:

- `mark_consolidated` always clears both sub-offset keys in the same locked
  write that moves (or resets) `last_consolidated`. It is reached in exactly the
  two cases that make the sub-offset meaningless: the marker advanced past that
  head (its last slice succeeded, or a whole-message prefix was marked), or it
  was reset to 0 by a rotation/edit — neither leaves a partially-extracted head
  to resume.
- `rotation_generation` gates the sub-offset: a rotation, a transcript edit
  (regenerate / rewind / fork save), or a channel-transcript migration that
  changes the partially-extracted head bumps the generation, so
  `consolidation_sub_offset_generation` no longer matches the live generation
  and the stale sub-offset is dropped — the head is re-sliced from its start
  rather than resumed at a character position that now describes different
  content.

A dashboard save's rotation is the one bump that keeps a live sub-offset. It
drops only rows older than the marker and moves the marker down by their count,
so the same unchanged message still sits there; `_maybe_rotate` writes the new
generation into `consolidation_sub_offset_generation` in the same rewrite, and
the next pass resumes instead of paying for the slices already extracted.

**Draining.** One history pass consolidates one budget's worth, so a tail larger
than the budget needs several. In the gateway a history trigger, the idle sweep
(once per `history_idle_secs` idle window, behind its own post-pass throttle) or
a session-end hook, runs passes back to back through `_drain_history`, up to
`_HISTORY_PASSES_PER_TRIGGER` (8). A later pass runs only while the last one
moved the cursor forward within one generation, rows are left, no row was
appended since the trigger's first pass, and no other entry point claimed the
key; the next trigger resumes the rest. A busy session gets few triggers (a
Slack member about one per session expiry), and at one pass per trigger its tail
could grow faster than it drained. Per-turn callers do not drain it —
they go through `maybe_consolidate`, whose `include_history=False` passes never
advance `last_consolidated`. `consolidate_now()` (the `kirocrew consolidate`
CLI, whose process exits when it returns) has no sweep behind it, so it loops
`_consolidate` itself until the tail is drained or a pass makes no progress, and
the CLI prints the remainder rather than `done` when one is left. Progress is
`last_consolidated` or the sub-offset moving forward while the rotation
generation stays the same, all read from one metadata read, not the message
count: a non-final slice of an over-budget head moves only the sub-offset, and a
row a live chat appends during a pass raises the count. **Known limitation:** a
drain stops when the chat's transcript rotates (or a dashboard edit advances its
generation) during it, and a rerun picks up from there. Inside its
`asyncio.run`, the command and `consolidate_now()` make their message counts and
sensitive-session reads in a worker thread: a transcript read's retry over a
transient `OSError`, such as a Windows sharing violation while another process
rewrites the metadata line, pauses between its attempts only off the event loop.
After a gateway
restart a deferred tail waits for that session's next idle window or session-end
hook; nothing sweeps it on startup.

**Sensitive sessions.** The idle sweep keeps its pinned behaviour: a session that
touched a sensitive path is still consolidated for memory, and only skill
synthesis is suppressed. `consolidate_now()` skips such a session outright, and
because its drain prompts a tail the up-front check never saw — a live session
keeps appending between passes — it re-runs the same whole-session check before
every later pass and stops the drain once the session turns sensitive.
Archived rows count (`_rotated_session_touched_sensitive`), and so does a segment
the record counted that is gone or shorter than it was written: the session is then
taken as sensitive, unless retention noted that segment as clear before it removed
it. That is logged once per chat at INFO, without content.

Prefs-only passes (`include_history=False`) are bounded the same way, against
their own window. The window is the threshold pass's offset (in memory, and
recorded on the metadata line as above) handed to the pass as
`PrefsWindow.start`; the pass prompts the oldest budget-sized chunk from there
and reports the count it covered in `PrefsWindow.end`, and `_threshold_pass`
advances `_prefs_offset` to that count, so a larger window drains over later
passes. A window counted under another `rotation_generation` starts at the
snapshot's own offset. A sole message over the budget is prompted as its first
budget-sized slice, and the window still moves past the whole message.

**Cross-process exclusion (the consolidation lease).** `_running` is an in-memory
set: it stops two passes over one session inside a single process and says
nothing about another one. `kirocrew consolidate` IS another process, and it
runs against the same transcripts while the gateway's 60s idle sweep is live.
Both would snapshot the same span, both would spend a provider turn on it, and
both would write the history entry, preferences and lessons that turn produced.
Nothing catches it afterwards — `mark_consolidated` is idempotent, so the offset
ends up correct and the damage is the duplicate spend and the doubled memory.

`_consolidate` therefore takes a durable lease on the session's metadata line
before its authoritative transcript snapshot and deep copy, so a busy attempt
reads no transcript and a peer's completed span is not submitted again. Existing
callers keep their cheap retry checks; the authoritative retry gate uses the
leased snapshot's count before anything can be billed. Empty spans, backoff,
errors and cancellation all release the acquired lease. It is claimed through
`ConversationLog.update_metadata_if`, whose guard runs under the same
cross-process `flock` as the write, so two processes arriving together cannot
both pass it. The flock is held only for that compare-and-set, never across the
LLM turn: holding it for the pass would block every append to the session and
freeze the conversation behind a provider call.

Acquisition requires an existing session under that same lock, so a deleted
transcript cannot be recreated by the lease write. A persistence failure refuses
the lease and returns `_CONSOLIDATION_BUSY` before any provider call.
`update_metadata_if` discards the local metadata cache inside the writer lock
before reading its guard, because peer metadata writes can preserve the file's
mtime. This freshness guarantee applies to every caller of the CAS primitive.
Unreadable metadata and transient renewal IO errors leave the heartbeat retrying.
A confirmed token mismatch cancels the owning pass, preventing subsequent writes
and failure accounting against a peer's span. An already running thread write
cannot be cancelled; lease loss prevents the pass from scheduling further writes.

That makes the lease a durable record rather than a held lock, so it needs its
own answer to a holder that dies mid-pass. `_lease_holder_is_live` reads the
recorded PID plus `platform_compat.get_process_start_id`, which is stable for a
process's lifetime and differs across a PID reuse, so a crashed holder stops
excluding peers on the very next attempt. `None` from that lookup means "cannot
tell" for any unreadable process on any platform; Windows supplies a FILETIME
identity when readable. Unknown identities use pid-exists plus the ceiling,
never a false mismatch. Acquisition clears any previous start identity when
the current lookup is unavailable. `platform_compat.process_incarnation_id`
also distinguishes Linux PID/start-tick reuse across reboots, using the existing
boot-unique process token reader. Unknown identities remain inconclusive.

Heartbeat age uses cross-process `time.monotonic()`, so forward or backward
wall-clock corrections cannot expire a working lease; no wall-clock stamp is
written. `_CONSOLIDATION_LEASE_CEILING_SECS` (1 h) bounds silence between
heartbeats. Every writer stamps the monotonic heartbeat, so a record without a
readable finite one is malformed and reads as free, like a record without a
PID. A stamp more than one ceiling ahead of the current monotonic clock was
written in an earlier boot (one boot shares one clock), so it reads as free
unless the stored incarnation matches the live one (the same process, its clock
offset, such as by a Linux time namespace); a smaller future lead with inconclusive identity
is retained, since it may be another interpreter's clock source. After a restart
a stale lease therefore excludes peers for at most two ceilings. The ceiling
is not a timeout for the pass — expiry stops excluding peers; a subsequent
renewal detects a replacement claim and cancels the old holder.

The lease token identifies one ACQUISITION, not the holder. That is what makes a
second attempt from the same process refuse, and what stops a pass that overran
the ceiling from clearing the claim that replaced it on its way out. The lease
fields are deliberately NOT in `_CONSOLIDATION_META_KEYS`: those are dropped when
a span is marked consolidated, and the lease is still held at that point — the
memory, lesson and history writes all come after it.

**Every write is fenced on that token.** A holder whose renewals failed past the
ceiling keeps working until its next renewal notices, so the expiry that lets a
peer claim the span also opens a window in which both passes are running over the
same messages. `_lease_is_current` therefore re-reads the metadata line inside the
transcript lock the write is about to take — dropping this process's cached entry
first, exactly as `update_metadata_if` does for its guard — and `_publication_hold_checked`
raises `_LeaseLostMidRun` when the token on disk is no longer this pass's. Every
publication goes through that hold; the marker rewrites
(`_advance_history_marker_fenced`, `_mark_consolidated_fenced`; whole-message
marker or sub-offset) re-check the same token under the transcript lock that
commits the rewrite (`history_rewrite.commit_check`), so the marker cannot
advance for a pass that lost the span either.

Failure accounting is fenced the same way, and in ONE hold with the abandon
marker. `_note_failed_attempt` re-checks the token, records the charge and, at
the attempt cap, writes the abandon marker before releasing the lock. A stale
holder therefore never charges the new holder's span: without the fence, a
fifth charge recorded before the ownership check would leave the span at the
cap with its abandon marker refused, and `retry_eligible` would keep rejecting
the new holder's span after its backoff expired. On a lost lease nothing is
charged, no abandon notice fires, and the pass returns `_CONSOLIDATION_REFUSED`.
A refused pass leaves the span to the new holder; that holds even when an
earlier output already committed, because the pass no longer owns what it would
write next.

The fence refuses writes after a takeover; it does not undo writes the old
holder committed before it. A history entry committed just before a holder fell
silent for the whole ceiling can be appended again by the new holder.
`append_history` carries no receipt; deduplicating
committed outputs is separate work.

A pass refused because the lease could not be taken returns
`_CONSOLIDATION_BUSY`, a second instance of the same
sentinel class as `_CONSOLIDATION_REFUSED`. Callers test with `_no_pass_ran`
rather than against one instance, because what they all act on is the shared
part: no completed pass was recorded. A source recheck or lease loss may refuse
after a billed provider turn, so refusal does not assert zero spend. The
idle sweep's throttle, `maybe_consolidate`'s preference offset and the CLI's
success flag must all stay where they are. Testing against a single instance is
how a new refusal reason silently reads as a completed pass.

When `consolidate_now` returns `False`, `kirocrew consolidate` checks the
session's lease: while a live peer holds it, the command says another Kiro Crew
process is consolidating the session and waits (`_lease_holder_is_live` bounds
the wait). Then it counts the tail again. An empty tail means the peer did the
work, so the key exits 0 with `consolidated by another Kiro Crew process`; a
remainder after a peer gets another `consolidate_now`, and a refusal of that
retry is handled the same way, until a refusal comes with no peer.

**Loop safety:** the task body runs on the event loop thread, so any blocking
work inside it must be offloaded. `_write_structured_memory` and `_save_lessons`
both embed items via blocking in-process llama.cpp inference calls
(`write_lesson` performs one rule embed and embeds no stored lesson), so they are invoked through `asyncio.to_thread()` —
running them inline would freeze the gateway loop (heartbeats, Slack, dashboard)
for the duration of each embed, and can trip the faulthandler hard-kill. A
transcript-derived pass resolves its lesson or episode embedding before entering
`ConversationLog.publication_hold`; `rule_emb_resolved` / `embedding_resolved`
prevent a second inference inside that short hold, and a stored lesson with no
vector is left to the standing repair sweep. (The
model load itself never blocks the embed call — it runs on a background daemon
thread; embed returns `None` until the model is resident.) The same
applies to `TaskRunner._extract_lesson`, which calls `write_lesson` after a task
failure. Dashboard memory handlers that write semantic entries or embed a query
(`set_semantic`, `_try_embed`) offload the same way. Because these writes now run
on worker threads concurrently with loop-thread reads (`search_episodic` during
context assembly), `VectorMemoryStore` serializes the semantic UPSERT
read-modify-write and the FAISS add + id-map append with `_db_lock` (a `RLock`);
`write_lesson`'s dedup checks and vector UPDATE rely on sqlite's serialized-mode
statement atomicity (WAL + `busy_timeout`) rather than application-level locking
— the lock is never held across a blocking embed.

**Embed budget:** the offload bounds the loop, not the cost. One pass writes up
to `_MAX_SEMANTIC_PER_CONSOLIDATION` + `_MAX_EPISODIC_PER_CONSOLIDATION` rows and
each embeds inline, so a degraded embedder made the pass cost N times one call's
latency on an embed-pool worker every other embed consumer shares.
`_write_structured_memory` therefore charges both tiers' inline embeds (and, on the
episodic tier, the write that follows them) against `_EMBED_BUDGET_SECS_PER_PASS`. The first overrun latches for the rest of that
pass: every remaining row is written with `defer_embedding=True`, which stores the
same NULL-vectored row a failed embed already produces and leaves the vector to
`backfill_missing_embeddings`. On the semantic side the same flag also takes the
stale-episodic retirement down its text-only arm, the arm it already takes when an
embed returns nothing. The deferral is logged at INFO once per pass, never once per
row: the default bulk embedding lane trips the budget on most passes, and the repair
sweep heals it. `_EmbedBudget.storage` times the store part of each write on both
tiers apart: the publication hold, whose transcript lock a live turn can hold, plus
the write. The write embeds only when a V1 store must re-embed a retired value
because the key's value or the embedding model changed under the pass. When that
storage time alone reaches the same budget, the pass logs one WARNING, because
deferral cannot fix a lock or disk stall. That timer arms no latch, so it never
changes when a pass defers.

## Stop Events

Stop events are persisted to JSONL as `system` messages. The structured
stop-event data lives in the `cls` field as a JSON-encoded object (which
`parse_cls_meta` lifts into `meta` for frontend consumers via
`StopEventCard`). The `content` field mirrors the same JSON for
backward-compatible consumers that only read `content`.

```json
{
  "role": "system",
  "content": "{\"kind\":\"stop_event\",\"id\":\"stop-<uuid>\",\"state\":\"stopped\",\"outcome\":\"soft\",\"ts_start\":\"2026-04-27T00:07:40Z\",\"ts_end\":\"2026-04-27T00:07:40Z\"}",
  "cls": "{\"kind\":\"stop_event\",\"id\":\"stop-<uuid>\",\"state\":\"stopped\",\"outcome\":\"soft\",\"ts_start\":\"2026-04-27T00:07:40Z\",\"ts_end\":\"2026-04-27T00:07:40Z\"}",
  "ts": "2026-04-27T00:07:40Z",
  "source_thread": "dashboard",
  "source_user": "dashboard"
}
```

Possible `state` values:

| State | Meaning |
|-------|---------|
| `stopping` | Cooperative cancel in flight; waiting for agent ack |
| `stopped` | Agent acknowledged cancel; session preserved |
| `stop_failed_reset` | Agent did not ack within budget; session was hard-killed and reset |
| `force_stopped` | A second stop escalated the pending cooperative cancel; session was hard-killed and reset as asked |

The stop event is inserted at soft-start time with `state: "stopping"` and
updated in place (same `id`) when the outcome resolves. The updated message
is re-broadcast via `_on_message` so the frontend `StopEventCard` transitions
from `stopping` → `stopped`/`stop_failed_reset`/`force_stopped`. A hard kill
reads `force_stopped` when its card is the one the user escalated
(`slot._stop_escalated_card_id`), whichever hard callback settles it, and
`stop_failed_reset` otherwise. A press that finds an orphaned card from a prior attempt **in the same turn** (no turn-opening row —
`user`/`nudge`/`subagent`, mirroring `TURN_OPENER_ROLES` in
`groupDisplayItems.ts` — after it) RE-ARMS that row in place (same `id`, back to `stopping`) instead of
resolving it and appending a fresh row — the pane upserts stop cards by
`meta.id`, so a resolve-plus-append put two chips on screen for one press
(`_open_stop_event_card` in `chat_api/turn_stop.py`, shared by `/stop` and
`/interrupt`). A cross-turn orphan is settled where it lies and the press's
card is appended fresh, so the chip lands in the turn the user stopped.
Because reuse makes card ids non-unique across presses, per-attempt identity
for the resolver callbacks is carried by the monotonic
`slot._stop_generation`, not by the card id.

Stop rows are presentation, not conversation: the tail-preview reader
(`TranscriptReadProjection.last_message_info`, which feeds the Crew Members
roster subtitle and the session-list preview) skips rows matched by
`is_stop_event_row` so a transcript ending on a stop never previews the raw
JSON payload. The skip moves only the preview TEXT: the returned epoch reads
the newest skipped STOP row (a stop is activity), falling back to the
previewed row's own timestamp — every other non-previewable row (a quiet
zero-width-space reply, an empty content row) leaves the timestamp travelling
with the previewed row, so roster recency ordering is unaffected.

After a cancelled turn, `context.build_cancelled_turn_preamble` reads the
cancelled user prompt and partial assistant output from this log and
prepends them to the next prompt as a bracketed preamble, because kiro-cli
discards cancelled turns from its own ACP conversation log. A mid-turn steer
(a `user` row marked `meta.steer`) is not taken as the cancelled prompt: the
plain `user` row that opened the turn is, and each steer the turn took is
carried, labelled and in order, inside the partial assistant output, outside the
cap on the assistant text. A steer marked `requeued` is left out, because it
runs as the next prompt (see "Context restore after a soft cancel" in
`docs/architecture/design-notes/soft-stop.md`). The flag
`_Session.prev_turn_cancelled` (set by `SessionManager.stop_turn` on
soft-cancel success) gates the one-shot re-injection. The shared channel pipeline and
Telegram, which persist the new message only after the restore, pass
`newest_request=True`: a request after the newest `stop_event` marker is then the
stopped one, and the marker an older surface's Stop (a channel Stop writes none).
The dashboard leaves it off, because a drained queue row can already follow its
own marker; Slack keeps its existing call. The dashboard also passes the history
replay its prompt carries (`replay=`). A cold start rebuilds that replay from this
same log, so when it already holds the stopped request as a `User:` row the restore
is `""` and the request reaches the model once (see
`docs/system-specs/modules/session.md`).

## Session Lifecycle

Cold-start prompt replay merges the on-disk chained transcript with a frozen
live-window snapshot before applying role quotas, a tail-first model-window
budget and redaction. Message identity is `meta.mid`, falling back to a delivery
`sendId` or an exact legacy timestamp/role/content tuple. Only object-valued
metadata supplies delivery IDs; scalar and list metadata use the legacy identity
without changing the persisted row. Cross-source matching
is one-to-one, so repeated text with distinct IDs and repeated id-less rows are
retained. The triggering request's captured identity is excluded whether or not
that row was flushed. Queue drain passes its appended row directly to the runner,
including `inject` rows with `cron`, `recovery` and `user_replay` kinds. Other
entry points capture the latest user, nudge, subagent or inject row before any
await. Same-text older deliveries remain history because exclusion uses the
captured row's identity. There is no additional whole-slot prefix after this replay.
An explicit replay, including an empty replay, suppresses `ContextBuilder`'s
inner JSONL fallback; only an absent replay requests fallback construction.

1. New session → full context injected (memory + skills + lessons + last 20 messages)
2. Messages saved to JSONL with provenance after each response
3. Context ≥ configured threshold (`session.autocompact_pct`, default 70%) → compaction via kiro-cli `/compact` (fire-and-forget)
4. Session idle past `session.timeout_secs` (default 3600 s; below 60 is clamped to 60; 0 disables idle expiry) → provider killed (see [session](session.md))
5. User returns → new session with history re-injected
6. After the message count crosses `_CONSOLIDATION_THRESHOLD` (30) past the last offset → background consolidation → structured memory updated

## Reply Threads on Bot Chat Messages (`dashboard/chat_threads.py`)

A **thread** is the set of replies attached to ONE message of a Bot's chat --
a member-mode slot (`slot.mode == members.DM_SLOT_MODE`) -- addressed by that
message's durable `meta.mid`. "Thread" is only ever this reply thread; the main
conversation is the chat. Any message, the user's or the Bot's, can carry
one.

**Flag.** The feature ships behind `dashboard.crewmate_threads` (`config/sections_dashboard.py`,
default `False`; editable from the dashboard, `dashboard/core_config_schema.py` `_EDITABLE_CONFIG`,
and read live -- the config watcher's snapshot, else a load off the loop -- so a
toggle takes effect on the next request without a restart). Off, the three routes
below answer `404 {"error": "not found", "code": "slot_not_found"}` -- the same
body the app-isolation refusal sends, so a caller cannot tell "threads are off"
from "no such slot" -- before any read or write; nothing is stored, no turn runs,
and `ws.broadcast_thread_reply` sends no `chat.thread_reply` frame (also for a
turn that was already running when the flag went off, whose stored reply is
served again once it is back on). The stored sidecar is untouched by the flag
either way: turning threads off hides them, it does not delete them.

**Storage.** Replies live in a sidecar beside the slot's transcript,
`ConversationLog.threads_sidecar_path(key)` =
`<sessions dir>/.threads/<safe key>.json`, keyed by the slot's transcript key
(`chat_utils.slot_history_key`). Shape: `{"version": 1, "threads": {<mid>:
[{"id", "role": "user"|"assistant", "content", "ts"}, ...]}}`. It is a third
sidecar next to `.summaries` and `.intents`, and its own file for the reason
each of those is: it has its own writer (a reply landing) and no mtime contract
with the transcript -- a reply must survive every later append to the main chat,
so nothing about the session file's signature ever invalidates it. Replies
never enter `slot.messages` or the JSONL, so the transcript read paths, the
frozen-prefix save model and consolidation are untouched. The store is owned by
`ConversationLog.read_threads` / `append_thread_reply`: the read-modify-write
runs under the transcript's own `_locked(key)` -- the lock `delete_session`
unlinks the sidecar under -- and REFUSES (`"missing"`) when no transcript
exists, for the reason `set_cached_intent_summary` gives: a turn holds no lock
while its model call is in flight, and an unconditional write landing after a
delete would recreate the sidecar and resurrect a chat the user was told is
gone. The same rule makes a chat younger than its first flush answer 409
`transcript_missing` ("try again in a moment"). A reply is also admitted against
ONE transcript: the handler captures the metadata line's `created_at`
(`thread_transcript_identity`) BEFORE the parent lookup -- so the identity is
never younger than the rows the parent was found in -- and both appends carry
it (`expected_created_at`); a chat deleted and recreated under its
deterministic key anywhere after that capture answers `"replaced"` (409
`transcript_replaced` / a plain failure frame) instead of receiving the old
chat's reply -- the same identity `chat_persistence` uses to tell "deleted and
recreated" apart. Under the same lock the store also reads the chained
transcript and refuses unless a row carries the parent's `meta.mid`
(`"unflushed"`, 409 `transcript_missing` -- "try again in a moment"): a thread
is durable only through the row it hangs off, so a parent that exists only in
the slot's memory window is not admitted until the slot has flushed it, or a
crash before the flush would leave the replies unreachable. For a pre-field
transcript with no `created_at` that same check is what tells a replacement
apart (a replacement never carries the old chat's message ids). Writes are
`atomic_write`. A
sidecar whose bytes are not a thread map raises `ThreadStoreUnreadable` and is
NEVER overwritten (the three routes answer 503 `threads_unavailable`; a turn
publishes a plain failure frame); rows of the wrong shape drop one by one, and
a retained row is reduced to the reply schema (`id`, `role`, `content`, `ts`,
strings, and on a Bot's row the `redactions` credential records that
`credential_sources.bounded_credential_records` accepts) -- the file sits beside
the transcript under the data home, so a field an agent put there never reaches
the dashboard through the detail response, whose `_redacted_reply` likewise
emits only those fields, the records bounded again. One
thread holds at most 500 replies (`thread_full`), one chat's sidecar at most
5 000 across every thread (`threads_full` -- the whole-file bound, since the
panel reads the file whole), and the Bot's stored reply is clipped at
64 000 characters with a `[reply clipped]` marker (the streamed frames carried
the whole text). The reader holds the same line whatever the file says
(`THREAD_REPLY_CONTENT_MAX_CHARS`, `THREAD_MID_RE`,
`THREADS_MAX_REPLIES_PER_THREAD`, `THREADS_MAX_REPLIES_PER_SIDECAR` -- the
reply-count caps and the mid shape spelled once here and imported by the writer,
while the writer's own reply-content clip is a separate, smaller
`_MAX_STORED_REPLY_CHARS` (64 000) that this reader bound deliberately stays above
so a sidecar the writer wrote is read back whole -- and the routes' `_valid_mid` import): the file is opened once without
following a link, sized on that descriptor and read to the ceiling
(`THREADS_SIDECAR_MAX_BYTES`, 64 MiB; a link, a non-regular file or more
bytes is `ThreadStoreUnreadable`, and the writer answers `threads_full` at the
same ceiling so a sidecar it wrote is never past it), a row's `id`, `role` and
`ts` must be in the writer's own shape (uuid hex, one of the two speakers,
ISO-8601) or the row is dropped -- so `content` is the only field that can
carry prose, and it is redacted at the boundary -- the content is cut at the
reader's own `THREAD_REPLY_CONTENT_MAX_CHARS` bound, a thread keeps its newest 500 rows (a key left with none is
not a thread), the map stops at 5 000 rows, and a key that is not a minted row id (`m-` + 16 hex, `mint_row_mid`) is
not a thread, since the summary route hands keys to the dashboard as they are.
The write side holds the same line: the `.threads` directory must be a real
directory (a link there is refused before anything is created under it) and on
POSIX the leaf is replaced relative to its pinned descriptor
(`atomic_write_at`), so no write of this store lands outside the session
directory. A sidecar written by another hand under the data home cannot grow
the gateway's memory past a legitimate one, nor reach the dashboard through a
metadata field or a key, nor redirect a write. Session Storage
(`session_storage_parts/`) counts the sidecar in the session's size and moves,
restores and purges it with the transcript (`_unit_paths`, `_canonical_origin`
accept `crew/.threads/<stem>.json`; the location is the one spelling
`history.threads_sidecar_for_stem` gives). Because the sidecar is written under
the transcript's lock, restore publishes it (relative to the pinned `.threads`
descriptor, so a link swapped in after preflight is refused, not followed) and
rolls it back under that same lock, beside the transcript, never as a pre-lock file -- a reply a recreated
chat committed between publish and a lost-race rollback would otherwise ride
the sidecar back to trash -- and a link where `.threads` should be stops the
scan and leaves the batch staged. `delete_session`
takes the sidecar with the transcript all-or-nothing, the way it takes the attachments directory (moved aside in one
rename before the transcript goes, moved back if the unlink fails, purged only
afterwards; the moves are relative to the pinned `.threads` descriptor on
POSIX, and a link where `.threads` should be refuses the delete outright) -- replies are primary content, so a delete that reported success
while the sidecar stayed behind would be a lie; the summary caches keep their
best-effort unlink. **Threads do not travel**: a fork, a
transfer and an export copy the transcript and leave the sidecar behind. That is
a decision, not an omission -- replies are primary data that cannot regenerate,
unlike the summary caches, and the fork/transfer/export paths carry a
transcript's rows, not its sidecars; a copied chat starts with no threads, and
the original keeps its own. Carrying them is a later, separate change. Assistant prose
is re-redacted at every output boundary (`_redacted_reply`), as pins re-redact
their previews.

**API.** All three answer 404 `slot_not_found` for a missing slot or a foreign
app caller (anti-enumeration, App Kit §5.2) and 409 `not_crewmate_chat` for a
slot that is not a Bot's chat.

- `GET /api/chat/threads?slot=<key>` -- `{"threads": {<mid>: {"count",
  "last_reply_ts", "participants": [roles, first-appearance order]}}}`, the
  footer data under a bubble. A separate read, deliberately NOT folded into
  `GET /api/chat/slots/{slot}`: the transcript read path stays unchanged and the
  payload is small enough to fetch beside it.
- `GET /api/chat/threads/{mid}?slot=<key>` -- `{"parent": {mid, role, content,
  ts}, "replies": [...], "in_flight": bool}`; the Bot's text, parent or reply,
  also carries its `link_blocks` and `redactions` records when it has any. 404 `parent_not_found` when the
  mid is no longer in the chat (the frozen disk prefix plus the memory window,
  after `chat_handlers._reconcile_slot_window` -- the same reconciliation the
  detail and resume handlers run, not a copy of it). Reading finds a parent the
  window holds; writing a reply to it additionally needs the row on disk.
- `POST /api/chat/threads/{mid}/reply` `{slot_key, text, reply_id?}` -- stores
  the user's reply, broadcasts it, starts the Bot's turn and answers
  **202** `{reply, run_id}` at once. `reply_id` (32 hex, minted by the panel
  per send and reused for a retry of the same text) makes the send idempotent:
  a re-send of an id the thread already holds -- the 202 lost on the wire --
  answers 202 `{reply, duplicate: true}` with the stored row: `run_id: ""` while
  its turn runs or once it is answered, or -- stored as the last row with no
  turn active (the turn failed, a restart took it) -- a fresh `run_id` for the
  turn now run for the stored reply, without storing or broadcasting it again;
  the store's own `duplicate` outcome under the lock guards the race; 400 `invalid_reply_id` for any other
  shape. 400 `empty_reply`, 400 `invalid_text` (a lone
  surrogate JSON admits and UTF-8 cannot carry -- a validation answer, never a
  500), 413 `reply_too_long` (32 KiB),
  409 `thread_turn_in_flight` while the Bot is still replying in THAT
  thread (a reply landing mid-turn would be answered by nothing; the panel
  disables its send meanwhile), 409 `thread_full`, 409 `threads_full`, 409
  `transcript_missing` (no transcript yet, or the parent row not flushed yet),
  409 `transcript_replaced`,
  503 `threads_unavailable` (no conversation log, an unreadable sidecar, a
  lock timeout, or an `OSError` out of the sidecar write). The store write is shielded from
  handler cancellation (a gateway shutdown mid-request): the worker's commit is
  drained, and a reply that committed gets a terminal `assistant` row saying it
  was stored but not answered, so a reopened thread never shows a question
  with no answer. The user's reply is
  admitted one seat BELOW each cap (499 / 4 999): it is stored only while the
  Bot's answer to it still fits, so the answer -- written under the full
  caps -- is never the reply that finds the thread full after a whole turn ran. The in-flight reservation is taken with no await between the
  check and the mark -- BEFORE the store write suspends -- so two replies racing
  through it (a double-click) run one turn; one `finally` releases it on every
  path that does not hand it to the turn -- each refusal, and an error the
  store write raises that no outcome names (an `OSError` from the sidecar
  write), so no failure leaves the thread refusing replies until restart. The
  `thread_full` / `threads_full` texts each end in the next step ("Ask in the
  main chat instead." / "Start a new chat to keep discussing.").

**The Bot's turn.** `_run_thread_turn` is the side turn's shape
([side](side.md)) without its steer/queue ledger: resolve the slot's agent
through `resolve_agent_bindings`, run in the thread's own isolated session
`thread:<slot>:<mid>` (a `_STATELESS_PREFIXES` member, so it never resumes
across restarts -- see [session](session.md); `sel._infer_source` classifies it
as the dashboard surface and `messaging.link._TELEMETRY_LOCAL_PREFIXES` labels
it `thread`), and stream through `stream_and_collect`. The tool
posture is the side chat's, for the side chat's reason -- the thread panel has
no approval card to fall back to: on a harness in `ACP_BACKENDS_SIDE_READONLY`
the turn runs under `READ_ONLY` on the side chat's confinement (kiro-cli: the
derived `<agent>--readonly` spec; claude, goose and Strands: a `side_read_only`
session, with the boundary `THREAD_BOUNDARY_PROMPT_NO_SHELL`,
`THREAD_BOUNDARY_PROMPT_LISTING` and `THREAD_BOUNDARY_PROMPT_FILE_READS`
respectively); elsewhere `REJECT_ALL` with `THREAD_BOUNDARY_PROMPT_NO_TOOLS`. Actions go through the main chat, and the boundary prompt says so; every read-only boundary also says why: the thread panel has no approval prompt, and no setting turns changes on (the context-only boundary keeps its own backend reason). The panel states the same limit above its composer (`pages.chat.thread.read_only_note`), before the first reply, so a refusal does not read as a setting left off.
On a `READ_ONLY` thread turn where Kiro Crew fires the agent spec's own `hooks`, each
permission request first asks the PreToolUse hooks of the spec the session runs, under the
thread key, as a Side Chat turn does (`channel_spec_hooks.SessionSpecGate`; see [side](side.md)).
A finished turn's stored reply loses each line that only quotes a directive tool's marker
(`session_directive.strip_quoted_markers`; the interrupted partial answer keeps it): under
`REJECT_ALL` the slot's own spec runs,
and a directive tool it pre-grants runs without a permission request.
A shell-capable thread turn also gets `THREAD_BOUNDARY_PROMPT_NO_SHELL` while
`name_grant.environment_refusal()` refuses every program name, since each shell
read is then declined; the check runs off the loop.
The envelope (`build_thread_message`) is always sent whole (the
instructions, up to 6 chat messages before the parent as background, the parent
itself, the thread so far as its newest 40 replies plus a count of the earlier
ones, the boundary, the reply): a thread turn never reuses
a session -- the one it acquires is released and destroyed in its `finally`, so
every reply cold-starts under the agent, project and derived spec resolved that
turn (`resolve_agent_bindings(..., validate_memory_files=False)`, as the main
chat's resolvers: the validation opens the member's SQLite database
synchronously on the loop), and a slot whose project or agent changed between two replies is never
served by a session bound to the old ones. The parent lookup reads the
transcript by `api_chat_slot_detail`'s rule -- `_reconcile_slot_window` first,
then disk prefix plus window -- so a parent only disk holds is found. The Bot's memory is not injected into a thread turn (not done;
the Bot's agent spec is). The answer is redacted, clipped, appended to the sidecar as
an `assistant` reply and broadcast; it goes through the main chat's credential
pass (`segment_flush._redact_segment_text`, as a Side Chat answer does), so its
text stays `redact()` of the marker-stripped answer byte for byte and the row keeps the `redactions` records
its placeholders need, and the removed values are kept for the owner's reveal
(`_commit_reveals`, in the chat's slot) only once the sidecar holds the row; the
interrupted partial answer below goes through the same credential pass and reveal rule,
unstripped. The thread read
(`GET .../threads/{mid}`) carries each Bot reply's records, and the parent's from
its main chat row's `meta`, bounded, beside `link_blocks`, and the final frame's
`reply` carries the stored row's. `ThreadPanel` hands them to `MarkdownRenderer`
with the thread's slot as `redactionSlot` (a thread is always this gateway's own
slot, as the Bot's main chat passes `revealSlot`), so a removed credential draws as
its lock tag with the owner's reveal and the Blocked link card offers Allow; an
Allow or Undo on that slot (`mc:redaction-hosts-changed`) reads the thread again.
Records whose text holds no placeholder (a clip cut it off, or the "not answered"
line) are dropped by the main chat's rule (`drop_records_without_placeholders`)
before the row is stored, so no value is kept for them. The commit marks a value
the reveal store refuses on a copy of the records, so the final frame names the
same handle the sidecar holds and both answer 410 for it. The panel passes no
`messageTs`, so a card's allow hold in a thread is its own bubble's and is not
shared with the main chat row; it does not keep the card open once the re-read
drops that host's `link_blocks`, so its Undo is reached from Settings -> Security ->
Redaction (no test pins this). Pinned by
`test/test_thread_redaction_records.py`,
`website/src/pages/members/ThreadPanel.redactionRecords.test.tsx` and
`website/src/pages/members/ThreadPanel.blockedLink.test.tsx`.
An empty answer becomes the same visible
read-only boundary line the side chat shows. A refused read-only spec is audited as a
denied SEL API access (`operation=thread_reply`, `source=read_only_spec`),
like the app-isolation refusal. A turn cancelled mid-stream (a gateway
restart) stores the redacted partial answer under
`[reply interrupted: Kiro Crew stopped before it finished]` -- or the
"stored but not answered" row when nothing streamed -- before the
cancellation propagates, since the panel drops its live row on reconnect; the
final store write is shielded and drained, so a cancel that lands while the
whole answer commits writes no interruption row beside it. The audit of a
refused read-only spec is best-effort: an audit subsystem that raises does not
cost the panel its terminal frame. A
reply the store refuses (the
thread filled up, or the chat was deleted, while the model was writing) is
published as the failure it is -- a `final` + `is_error` frame with no `reply`
record -- never as a reply. A signed-out harness is recognised by its error's
class name (the ACP type lives behind the agent-SDK import boundary) and
answered with `host_auth.signed_out_message`, latching the readiness service
signed-out as the main chat does.

**Dashboard.** Only a Bot's chat (the Members page) offers threads: it
hands `ChatPane` a `threads` hook set (`app-sdk/messageRenderers.ThreadHooks`:
`summaryOf(mid)`, `onOpen(mid)`, the Bot's name), which the assistant and
user rows read off `MessageRenderContext.threads`; every other surface has none
and draws neither footer nor action. The page reads the flag through
`hooks/useCrewmateThreadsFlag` (the shared `['kirocrewConfig']` query): `on`
only once a successful read said `true`; a read that FAILED is its own state,
said beside the chat through `ErrorNotice` with a Retry while the last known
value stands -- never rendered as the flag being off, which would make an
enabled feature vanish under a config blip. A bubble whose `mid` has replies gets a
`ThreadFooter` under it (faces of who took part, "N replies" in accent, "Last
reply 2h ago" muted); every user bubble's hover action row and every finished Bot reply's footer row
carry "Reply in thread" (`MessageSquare`); a mid-turn Bot row that runs on into
a tool call has no footer, so no Reply until the turn's last reply. The footer is a SIBLING of its bubble, not a
child, and states its own side as `align-self` (`self-end` under the user's
right-aligned bubble, `self-start` under the Bot's), which beats the row
wrapper's `align-items`. An appearance that re-aligns or indents the ROW must
therefore re-state the footer too: CLI UI mode moves the user's bubble
full-width to the left and indents both bubbles with a bar and padding on the
message root, so it carries its own footer rules in `styles/cli-mode.css` --
without them the user's footer stays pinned to the far right of a left-aligned
bubble and the Bot's sits 16px left of its own. Those rules are measured in
a real engine by `scripts/capture-thread-footer-cli-align.mjs`, which asserts
each footer's first mark against its bubble's edge on both appearances and
requires the pre-fix state to reproduce; `src/test/cliModeThreadFooter.test.ts`
pins the rules' source text, since happy-dom resolves neither `:has()` nor the
`align-self`/`align-items` contest. The assistant-side `self-start` is
load-bearing on every appearance: that column's `align-items` is the default
`stretch`, so without it the footer renders as a full-width button. Either opens the thread in the
right side panel: `pages/members/ThreadPanel` covers the panel's tabs while it
is on screen (slides in; `prefers-reduced-motion` fades) and hands them back on
close, so the main chat stays visible beside it. The panel shows the parent
quoted as one bubble, a hairline reply count, the replies as small bubbles on
the main chat's run and corner rule (`components/chat/crewmateBubbles.ts`:
the Bot's consecutive replies group on the left, the user's right-aligned
bubbles are always singles), a typing row while the Bot replies (an ordinary item, never a
notice) and a one-line "Reply…" composer with the real `SendBtn`, disabled
while a reply is in flight. Stored replies and the per-slot summary are React
Query reads (`api/threads.ts`); the reply in progress streams through
`state/threadLiveStore` from `chat.thread_reply` frames, and a stored frame
(the user's reply, the Bot's `final`) invalidates both queries. Failures
render through `ErrorNotice` in the panel with one plain sentence picked by the
backend `code`; a failed send keeps the draft.

**Wire.** `ws.broadcast_thread_reply` emits owner-only `chat.thread_reply`
frames `{slot, mid, run_id, role, content, ts, final?, is_error?, reply?}`: the
user's reply once, the Bot's reply as streamed deltas grouped by `run_id`
and a terminal `final` frame carrying the stored `reply` record. A frame with a
`slot` field is a tier-1 slot-scoped WS event. Failure arms (the signed-out
harness, `ReadOnlySpecError`, an unreadable sidecar, prompt-busy, anything else)
always send a plain-language `final` + `is_error` frame, so the panel never waits
on a reply that will not come; none of those is persisted. Only a failure a retry
can cure says "Try again": a refused spec points at the main chat, an unreadable
sidecar says the reply was not kept.

## Inline Image Attachments (`chat_attachments.py`)

A message's inline images are session-scoped content and are stored with its
transcript. `![alt](/abs/path.png)` is resolved off disk by the dashboard at VIEW
time (`/api/file-raw`), and the path an agent writes normally points into its own
per-process scratch directory (`agent_scratch.py`), which is reclaimed when the
agent process dies — so the reference outlives the bytes and the transcript
renders a missing-file chip.

At each write boundary the referenced image is copied into
`<sessions dir>/<transcript stem>.attachments/<sha256[:16]>-<basename>` and the
**persisted** destination is rewritten to point there. Two boundaries share the
one helper, `persist_inline_images`:

| Boundary | Covers |
|---|---|
| `ConversationLog.append` / `append_if_absent` | agent, channel, cron and workflow rows |
| `chat_persistence._build_message_entry` | the dashboard slot save's window re-serialization |

Contract:

- **Copy, never move.** The original file stays where the agent put it. The
  dashboard slot save COMMITS the rewritten destination back into its in-memory
  row: the save re-serializes the whole window on every flush, so a row still
  naming the scratch file would be re-resolved each time and, once scratch is
  reclaimed, overwrite the good persisted path with the dead one. The live UI
  reads the image from disk at view time either way.
- **Content-addressed**, so one image referenced by many messages is stored once.
- **Every destination is rewritten where it stands.** The scan reports a reference
  written inside another's title as well as the outer one, so each destination is
  edited at its offsets in the text as given (`span_rewrite.rewrite_spans`), and
  `same_text_modulo_images` compares every one of them, the outer one included.
- **The slot save remembers what the row was written as.** When it commits the
  rewrite it keeps the row's earlier text by row id, and
  `message_entries.text_as_written(mid, content)` answers it while the row still
  holds exactly that rewrite. The linked-channel reply mirror reads it
  ([session](session.md) § cross-surface Delivery), because it must judge the
  paths the agent wrote. The record is in memory and capped; a row that changed
  after its save, or that another process saved, is read as it stands.
- **Idempotent**: a destination already inside the attachments directory is left
  alone, which lets the two boundaries compose and lets the slot save
  re-serialize its window on every flush without re-copying.
- **A preserved image corroborates an id match.** The two boundaries can meet
  one message at different times: the slot save (or an injector's
  `append_if_absent`) lands it with the image rewritten to its stored copy, and
  by the time the other writer runs the agent's scratch file can be gone, so
  that writer's rewrite fails open to the original path and the bodies disagree.
  Both id-aware dedup sites — `append_if_absent`'s same-`meta.mid` check and the
  slot save's pass-0 fold in `_frozen_prefix_and_foreign_appends` — therefore
  accept `same_text_modulo_images` (equal text, image destinations compared by
  the stored copy's own naming, at least one already inside this transcript's
  attachments directory) as corroboration alongside equal body or equal `ts`.
  Corroboration stays required, because `meta.mid` is caller-suppliable; body
  equality stays the rule for id-less callers.
- **`role != "user"`**: an inline image
  is agent output, and a path the user typed names a file of their own.
  **Ingested channel pictures are the one stored user-row case**, apart from a
  fork's copy of one (below). A channel passes
  the files the gateway itself downloaded for the message (`IngestResult.image_paths`)
  as `ConversationLog.append(ingested_images=...)`. Under the same lock and budgets,
  `store_image_file` copies each one, its bare path line becomes
  `![image](<stored copy>)`, and its `image_location_note` is dropped, since that
  note holds only until the turn's temp cleanup. A picture that cannot be kept
  leaves both lines as written, and nothing the user typed is copied. Feishu,
  Teams, Webex, WeCom, Weixin and WhatsApp pass their pictures. A Slack message routed to a linked dashboard slot is stored the same
  way before the hand-off, through `ConversationLog.store_ingested_images(key,
  content, images)` (the slot saves its own window, so this is the store without the
  append); see [slack-gateway](slack-gateway.md). A reply in a thread linked to a
  dashboard chat whose tab is closed runs on Slack's plain route under that chat's key,
  and its user row passes the message's pictures as `ingested_images` (the native
  route's main write stores them first, as Telegram does, so a tab reopened
  mid-turn is shown the same row). Telegram calls
  the same method ahead of its append, because a resumed turn also shows the row in a live dashboard
  window, which re-serializes its rows on every flush: both of its writers get the
  stored text, and a failed store leaves them the text as it came in. Discord's
  question write (`discord.transport_dispatch_ledger._write_question`, when the
  owner's own turn is admitted) does the same with the pictures its turn
  downloaded, after its restricted-session check, as does its `record` adapter
  (`_record_turn`) for a turn that wrote no question first. The other
  channels still persist the temp path.
- **A fork owns its pictures.** `chat_fork.fork_slot` copies each picture a
  copied user row names in the attachments directory of a transcript the fork
  copies from (the source's chain) into the fork's own
  (`persist_source_attachments`), under the fork's session lock and before the
  birth save, which copies the other rows' pictures. Deleting the parent then
  leaves each picture the copy stored, within the usual copy budgets. Any other
  path a user row names, typed or stored by another session, is left as written.
- **Bounded scan.** A row with more than `MAX_IMAGE_OPENERS_PER_MESSAGE` (256)
  `![` openers is left as written without scanning: the reference scanner is
  quadratic in the opener count and this runs under the session lock on
  LLM-authored text. The Storage page's empty-shell `rmdir` of a drained
  attachments directory re-takes the transcript lock, because a resuming writer
  creates that directory and lands its first image under the same lock.
- **Fail-open per image**, at debug level. Skipped: remote and `data:`
  destinations, relative paths, non-image extensions, anything over 25 MiB,
  sensitive paths, and non-regular files — **symlinks are refused, never
  followed**, because the copy lands where the dashboard serves it.
- `delete_session` takes the attachments with the transcript in three
  all-or-nothing steps: rename the directory aside (one atomic rename — a failure
  aborts with transcript and images intact), unlink the transcript (a failure
  renames the directory back, so the retained rows still resolve), then purge the
  staged copy. A purge residue (Windows: a file still open in a viewer) is an
  orphan under a `.attachments.trash-*` name that nothing serves, logged at
  WARNING for the operator; it never fails the delete and never leaves a
  transcript pointing at missing pictures.
- The Storage page's reclaim (`session_storage_parts/`) treats the directory as the
  session's third half: `_unit_paths` lists its files, so they are measured with
  the session, moved to the trash batch under `crew/<stem>.attachments/`, restored
  with it, and emptied with it; an image written recently keeps the session
  fresh. The drained directory is removed after the batch is durable and
  recreated by restore. Only regular files are taken -- a foreign entry stays,
  and so does the directory holding it.

Reads go through `hooks.safe_read_file_bytes_nolink`, the house chokepoint: it
opens the final component as itself on every platform and validates the
descriptor it opened (regular, not hardlinked, not sensitive), so no
check-to-use window remains.

**Reclamation is delete-only, by decision.** Rotation moves old rows to
`archive/`, and those rows still name their attachments — so rotation orphans
nothing and must not sweep; sweeping against the live transcript alone would
break the references the archive keeps. An attachment becomes genuinely
unreferenced only when archive retention expires its last row, so growth is
bounded at the write instead. The ceilings are **per message** (12 images,
64 MiB, 25 MiB each) and **per session**: `MAX_ATTACHMENT_BYTES_PER_SESSION`,
1 GiB. Before a row's first write, the directory's regular files are summed once
(links not followed, subdirectories not entered); a copy that would take the
total past 1 GiB is skipped and its reference keeps the path the agent wrote —
the fail-open outcome, so the picture shows while that file lasts — with one
WARNING per directory per process. Nothing stored is removed to make room, and a
destination already inside the directory or a content-addressed repeat is still
rewritten, since neither costs disk. A row whose pictures are all stored already,
such as the slot save re-flushing it, never scans. A refused picture keeps its
markup, so its row is tried again, read and scan included, each time it is
persisted again; the slot save does that only for a row its entry cache does not
answer.

**Known limitation:** the rewritten destination is the absolute path of the
attachments directory. Relocating or restoring the data home under a different
path breaks every persisted image reference the same way the original scratch
path did; a home-relative encoding belongs with the next renderer change. For
the same reason attachments do not travel with a session transfer or export
(`session_transfer.py` carries the transcript text and drops host-local
references by design), exactly as the scratch path they replace never did.

`sessions/` is write-protected but deliberately not read-sensitive
(`security/paths_lists.py`), so `/api/file-raw` serves an attachment under the existing
sensitive-path policy.

## Source Provenance

Messages include `source_thread` and `source_user` fields:
- **Slack**: `source_thread` = Slack thread_ts, `source_user` = Slack user ID
- **Dashboard**: `source_thread` = "dashboard", `source_user` = "dashboard"
- Session keys prefixed `dashboard:` for dashboard chat slots

Dashboard history rows show a source glyph: `Monitor` for a dashboard session, `MessageSquare` for a unified session, and the channel's brand icon otherwise.
