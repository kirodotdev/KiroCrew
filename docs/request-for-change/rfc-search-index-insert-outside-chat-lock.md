---
title: The search index inserts a chat's row outside that chat's transcript lock
summary: "Nothing built; it changes no code. Acceptance requested from a maintainer. Verified at `e48f8613607`: `history_index_hold.index_session` reads a chat's messages without the transcript lock on POSIX (under it on Windows) and derives the row with no lock, but `write_unless_moved` runs `SessionSearchIndex.sync`, the whole full-text insert, under `ConversationLog._locked`, so a save that meets it on a 50 MB chat waits 3.3 to 5.1 s. A sweep fix lands first so retention looks for the index under each chat's lock. Part (a) then takes SQLite's write lock first, checks the chat's files under a no-wait transcript lock, and inserts after releasing it, so neither a delete nor a retention purge is overtaken. Part (b), per-chunk documents, needs its own RFC."
status: draft
author: jingchaodev
created: 2026-12-31
last-audited: 2026-12-31
audited-at: e48f8613607
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: The search index inserts a chat's row outside that chat's lock

Status: draft. Nothing is built, and this document changes no code. Acceptance is
requested from a maintainer; the status flips to `accepted` when one records it on
this line. Code was read and measured at `e48f8613607` (main, 2026-12-31). It lands
as its own pull request before any code, because part (a) changes the order between
a chat's delete or retention purge and the index write, which
[CONTRIBUTING.md](../../CONTRIBUTING.md) counts as moving a data boundary. Part (b)
is not decided here (section 7).

## 1. Summary

The session search index child re-indexes a chat once per quiet burst: the first pass
after the chat's file has been unchanged for `_INDEX_QUIET_WINDOW_SECS` (120 s). Each
pass reads and folds the whole chat, then deletes the chat's old full-text document and
inserts the new one. The delete runs without the chat's transcript lock since
[#55002](https://github.com/kirodotdev/KiroCrew/pull/55002); the insert still runs
under it. On a 50 MB chat the insert held the transcript lock for 3.3 to 6.4 s in the
runs of section 2, and a save that arrives in that span waits the rest of it.

This RFC weighs a longer quiet window for large chats first (section 5) and does not
adopt it: it makes the passes rarer but leaves each hold as long. It proposes part (a):
the index takes SQLite's write lock first, checks the chat's files under the transcript
lock without waiting, releases it, and only then inserts and commits. A delete or a
retention purge takes the two locks in the other order, so one that finished before the
check has moved the files, and one that starts after it waits for the commit and drops
the new row. One remover misses that drop on main today: a retention sweep that
started with no index file. A small fix lands first and closes it. With it, the sweep
looks for the index under each chat's transcript lock, as the staged-archive finish
does (section 6.2). A rollback on a transcript lock timeout or a crash leaves no row
that was not checked. No table, column, `index_meta` row or `_INDEX_VERSION` changes.

## 2. Motivation

### 2.1 How a chat is indexed today

- `history_index_worker.run_index_worker` runs in its own spawned process. Each loop
  calls `SessionCatalogProjection.backfill_index` (`history_search.py`) with a 5 s
  budget, then waits `INDEX_BUSY_PAUSE_SECS` (2 s) while chats are pending, or
  `INDEX_IDLE_PAUSE_SECS` (60 s) once none are.
- `backfill_index` stats each chat in the search window and skips one whose row is
  fresh (`SessionSearchIndex.fresh_keys`: the row's mtime, size, device and inode match
  the file). A stale chat whose file changed within `_INDEX_QUIET_WINDOW_SECS` is
  deferred. Any other stale chat goes to `history_index_hold.index_session`.
- `index_session` takes `files_state` (the live file's stat and every archive segment's
  stat) with no lock, reads every message text with no lock on POSIX (`read_hold`; the
  read stays under the transcript lock on Windows), derives the row with `prepare_row`,
  drops the old row with `drop(erase=False)` in its own index transaction with no
  transcript lock, and then calls `write_unless_moved`:
  under `ConversationLog._locked(key)` it compares `files_state` again and runs
  `SessionSearchIndex.sync`, one `BEGIN IMMEDIATE` transaction that inserts the folded
  document into `session_fts`, the CJK column into `session_cjk`, the compressed text
  chunks into `session_text` and the stamp into `session_entry`.

So the cost of a pass is the size of the whole chat, once per quiet burst, not once per
appended row. The CPU is spent in the index child, not in the gateway. What a person
can feel is the one part of the pass that holds the chat's lock: the insert.

### 2.2 What a pass costs, measured on main

One counting script, `index_lock_collide.py` (its text and raw output are in a comment
on the pull request that adds this document), builds synthetic chats in a throwaway
home, appends one row with `ConversationLog.append`, moves the mtime past the quiet
window with `os.utime(ns=)`, and runs one `backfill_index` pass. It times every hold of
`ConversationLog._locked` during the pass and reads `/proc/self/io` around it. Machine:
Linux x86_64, 48 vCPU, 186 GB memory, load average 3.6 to 7.8. Three passes per size:

| chat | rows | CPU per pass | read per pass | written per pass | lock held | written under the lock |
|---|---|---|---|---|---|---|
| 0.84 MB | 401 | 0.15-0.18 s | 3.8-21 MB | 3.7-15 MB | 0.05-0.09 s | 2.6-14 MB |
| 11 MB | 5,346 | 2.1-2.4 s | 111-262 MB | 91-185 MB | 0.73-1.03 s | 63-157 MB |
| 50 MB | 24,109 | 9.7-11.0 s | 528-1,235 MB | 414-814 MB | 3.4-5.3 s | 287-687 MB |

Main's own warning names the holder: `history: held the transcript lock for <chat> for
5.3s at ... write_unless_moved`. Across five passes of the 50 MB chat it logged 3.4 to
6.4 s. Each test chat is one live file (the script turns size rotation off). A live file
does pass the 10 MB rotation size when a slot save keeps its open window live
(`_maybe_rotate` with `drop_at_most`), and a rotated chat's pass also reads its archive
segments, so a pass costs the chat's whole text either way.

### 2.3 How often a save meets the insert

The second part of the script starts the real index child (`run_index_worker`, spawned,
with production budget, pauses and quiet window) in its own throwaway home per trial.
After the child's first pass indexes the chat, the trial waits a random 0 to 60 s, so
the chat's last write lands at a random point of the child's 60 s idle cycle, and
appends one row (the last write of a burst). The moment the child takes the lock to
write that chat's row, the trial appends one more row, a save of 1 ms of its own, and
times its wait. Twelve trials, side by side, load 3.6 to 5.0:

| chat | trials | insert started after the last write | child held the lock | the save waited |
|---|---|---|---|---|
| 11 MB | 8 | 134-173 s | 0.71-1.37 s | 0.75-1.41 s |
| 50 MB | 4 | 140-178 s | 3.30-5.04 s | 3.31-5.07 s |

So in these runs, with one stale chat and an idle child, each quiet burst exposes
exactly one hold, and it lands 120 to about 185 s after the burst's last write, which is
the quiet window plus up to one 60 s idle pause. A save earlier than 120 s finds no
insert, because the chat is not quiet yet. The 120 s mark is the earliest the insert
runs, not a deadline. When several stale chats are pending, the worker indexes them one
after another and checks its 5 s budget only between chats. A large chat can fill a
pass, so later chats wait for later passes, and their inserts can run after the band. In
these runs, a save at a random point of the band meets the insert with a chance of about
the hold over the 60 s idle pause: 1 to 2% on the 11 MB chat, 5 to 8% on the 50 MB
chat. The saves that meet the insert are the first write after a pause of 2 minutes or
more, such as the next message or wake.

What the save does then depends on its caller (`history_locks._locked_stem`). Off the
event loop it polls every 50 ms (`_FLOCK_POLL_INTERVAL_S`) for up to
`_FLOCK_ACQUIRE_TIMEOUT_S` (10 s), then raises `HistoryLockTimeout`. On the event loop
it makes one attempt and raises at once. The dashboard's periodic slot save asks with no
wait and skips the chat; its rows reach the file on a later 5 s pass. No run here held
the lock past 10 s; the hold grows with the chat's size and with the host's load.

## 3. Goals

- No save of a chat waits for that chat's full-text insert or delete.
- Everything the transcript lock promises today still holds: a delete or retention
  purge leaves no row and no index copy of the text it removed, and no row describes
  text other than the files it vouches for. The one exception main has today, a
  retention sweep that started with no index file, is closed before part (a)
  (section 6.2), except on a gateway from before Phase 1 until it restarts
  (section 10).
- Search returns the same rows in the same order, and a chat the index does not vouch
  for is scanned, as today.
- No table, column or `_INDEX_VERSION` change, so no machine rebuilds its index.

## 4. Non-goals

- Part (b), per-chunk documents (section 7).
- Changing `_INDEX_QUIET_WINDOW_SECS` or the worker's pauses (section 5).
- The CPU, reads and writes of a pass. They stay O(chat size) per quiet burst, in the
  index child.
- The search read side ([#60654](https://github.com/kirodotdev/KiroCrew/issues/60654))
  and the search stat passes
  ([#62457](https://github.com/kirodotdev/KiroCrew/issues/62457)).
- The semantic chunk rows (`history_vectors_index.chunk_session`, behind
  `session.semantic_search`, off by default). They keep writing through
  `write_unless_moved` as today.
- The damaged-index rebuild
  ([#58571](https://github.com/kirodotdev/KiroCrew/pull/58571)).
- SQLite's own write lock on the index. A delete or purge holds its chat's transcript
  lock while its drop waits on that write lock, up to the index's busy timeout (10 s).
  If the index's old-row drop or write holds it then, that chat's saves wait behind the
  delete, as saves wait behind any delete today.

## 5. The size-S option first: a longer quiet window for large chats

The cheapest change keeps every line of the write path and raises the quiet window for
large chats, for example 15 minutes for a chat over 10 MB. It is one constant and one
size check in `backfill_index`.

What it saves: a chat whose writes come in bursts closer together than the window is
not re-indexed between them. For example, a 50 MB chat that wakes every 5 minutes is
re-indexed 12 times an hour today, about 2 minutes of the child's CPU and 6 to 15 GB of
reads an hour (section 2.2). With a 15-minute window it is re-indexed only after a
15-minute pause.

What it costs in freshness: until the pass, no row vouches for the chat, so every
search that covers it scans its file in the searching process (the gateway for the
dashboard's search, the MCP server for `search_chat_history`). One search of the test
chats took 0.66 s of CPU while the 50 MB chat's row was stale and 0.29 s once it was
fresh (0.14 s and 0.05 s at 11 MB). Results stay correct, because a scanned chat is
scored the same way. The semantic chunk pass uses the same quiet rule, so a chat's
meaning rows would wait as long.

What it does not fix: each pass still holds the transcript lock for the whole insert. A
person who comes back to a 50 MB chat in the band after the longer window still meets a
3 to 5 s hold with the same chance as today. The window moves the band; it does not
shorten the hold.

So this RFC does not adopt it. On POSIX, part (a) removes the wait for every chat size.
On Windows the read stays under the transcript lock, as `read_hold` keeps it today, and
part (a) takes only the insert out. A longer window only trades freshness for the
child's CPU, and part (b) would remove most of that CPU, so the window is worth
reopening only if (b) is rejected.

## 6. Part (a): the insert leaves the chat's lock

### 6.1 The new order

`history_index_hold.index_session` keeps today's first four steps and changes the write.

1. Take `before = files_state(log, key)`, with no lock. A chat whose file is gone has its
   row dropped, as today.
2. **Read**, with `read_hold`: no lock on POSIX, the transcript lock on Windows.
3. **Derive** the row with `prepare_row`, with no lock.
4. **Drop the old row** with `drop([key], erase=False)`, in its own index transaction,
   with no transcript lock.
5. **Write, in one index transaction, checked under the transcript lock.** Open
   `BEGIN IMMEDIATE` on the index first, holding no transcript lock. With SQLite's
   write lock held, take `_locked(key)` without waiting (`lock_no_wait`), compare
   `files_state(log, key)` with `before`, and release the transcript lock. If the files
   moved, roll back and write nothing, as today. If they did not, insert the row with
   `before`'s stamp, as `sync` does today, and commit, still with no transcript lock.

If a save or a reader holds the transcript lock at that attempt, the write rolls back
and takes the other order once: it waits for `_locked(key)` with today's bound, opens
`BEGIN IMMEDIATE` while it holds it, which is the order a delete uses, compares
`files_state`, releases the transcript lock, and then inserts and commits. A save holds
the transcript lock for about 1 ms (section 2.3), so the child waits about one 50 ms
poll. In both orders the check runs under the transcript lock while the index holds
SQLite's write lock, and the insert and its commit run without the transcript lock.

If the transcript lock cannot be taken (`HistoryLockTimeout` or `OSError`), or the
insert fails, the transaction rolls back. The rollback drops the new row without the
transcript lock: no row that was not checked is ever committed, and the next pass
indexes the chat again. A failed insert is logged once, as `sync` logs one today.

The transcript lock is then held only for the check: a stat of the live file and of
each archive segment, and one listing of the archive folder, plus, in the second order,
the `BEGIN IMMEDIATE`. No insert, delete, commit or checkpoint runs under it, with WAL
or with the rollback journal that `sqlite_wal.enable_wal` keeps on a network
filesystem. So the insert, its commit and SQLite's automatic checkpoint at that commit
(today part of the "written under the lock" column of section 2.2) all run outside it.

### 6.2 Why the order keeps a delete or a purge from being overtaken

Today a delete (`delete_session`) and a retention purge
(`history_archive_text.remove_expired_segments`) take the transcript lock first, then
drop the chat's rows, which takes SQLite's write lock, and unlink only after the drop
succeeded. The index writes only under the transcript lock, after it checks
`files_state`. Moving the insert out of the transcript lock would open two holes if
nothing else changed:

- A delete or purge that lands between the check and the insert finds no new row to
  drop, finishes, and the insert then writes the removed text back.
- A purge does not touch the live file, and freshness compares only the live file's
  stat, so a row holding expired segment text would stay fresh with no time limit.

Step 5 closes both, because the index holds SQLite's write lock from before the check
until its commit, and because of one rule that every remover keeps once Phase 1 lands.
A delete, a retention purge, a move to the trash (`trash_reclaim._purge_search_index`)
and a staged-archive finish (`history_archive_text.finish_staged_archives`) each drop
the chat's rows under its transcript lock through `SessionSearchIndex.drop`, and `drop`
opens `BEGIN IMMEDIATE` before it looks the row up. So a drop waits for an index write
that passed its check, then finds that write's row and removes it. The part (a) pull
request keeps that order in `drop`, and a test pins it (section 6.5).

On main, `remove_expired_segments` looks the index up once, before its loop
(`_search_stores`). So a sweep that started with no index file skips the drop for every
chat it purges, even if the index child creates the file during the sweep. If the
child's write takes a chat's transcript lock first, it commits before the unlink, and
its row, which holds the expired text, stays fresh. Under step 5 alone, the commit could
also land after the unlink. Phase 1 (section 9) makes the sweep look for the file under
each chat's transcript lock, as `finish_staged_archives` does. A write that passed its
check opened `BEGIN IMMEDIATE` before the sweep took the chat's transcript lock, so the
file exists. The sweep finds it, and its drop waits for the commit and removes the row.
A write that has not checked yet finds the moved files and writes nothing.

| when a remover runs | what happens to the new row |
|---|---|
| it finished before the check | the check sees the moved files (the live file gone or moved to the trash, or a segment left) and nothing is written |
| it holds the transcript lock at the check | the no-wait attempt is busy; the write rolls back, waits for the transcript lock, and checks again after the remover finished |
| it starts after the check | its drop waits for SQLite's write lock, so it runs after the commit and removes the new row, as a drop removes a row today; past the index's busy timeout (10 s) the drop fails and the remover refuses, as it does today (section 4) |

The index never waits for the transcript lock while it holds SQLite's write lock: its
first order tries without waiting, and its second order takes the two in the order a
delete or a purge uses. So none of them can deadlock. A crash before the commit leaves
no row, because SQLite discards an uncommitted transaction. No table, column,
`index_meta` row or `_INDEX_VERSION` changes.

### 6.3 What it costs

- **Lost race:** a chat that changed during its read costs one read, one derive and one
  drop of the old row, as today.
- **SQLite's write lock:** the write holds it from the check to the commit, about as
  long as today's insert, with no transcript lock held. A delete or purge of another
  chat waits for it, as it waits for today's insert (section 4).
- **The second order:** it holds the transcript lock while `BEGIN IMMEDIATE` waits, which
  is no time unless another writer holds SQLite's write lock at that moment.

### 6.4 What changes, file by file

| file | change |
|---|---|
| `src/kiro_crew/history_index_hold.py` | `index_session`'s write (step 5). `files_state`, `read_hold` and `write_unless_moved` stay, because `chunk_session` uses them |
| `src/kiro_crew/history_index.py` | `sync` opens its transaction before a caller's check, and rolls back when the check refuses |
| `docs/system-specs/modules/history.md` | the `history_archive_text.py` row of the module table (line 220 at `e48f8613607`): retention drops its rows under the transcript lock under which the index checks the chat's files, and its drop waits for an index write that passed the check; the `history_index_hold.py` row (line 230 there): step 5, and the keyword write no longer holds the transcript lock |
| `src/kiro_crew/history_index_worker.py`, `src/kiro_crew/history_archive_text.py`, `src/kiro_crew/session_storage_parts/trash_reclaim.py` | docstrings only, no code: the worker's "Two processes, one database" paragraph, `remove_expired_segments` and `_purge_search_index` say the indexer writes its row under the transcript lock; they come to name the check under that lock and the rule of section 6.2, with 0 net lines in `history_archive_text.py`, which is past 1,600 lines |

The code changes for part (a) are in `history_index_hold.py` and `history_index.py`
only. In its pull request, no caller of `drop`, `delete_session`,
`remove_expired_segments`, `finish_staged_archives` or the trash path changes, and
`history_search.py` does not change. The retention sweep fix is its own pull request
(section 9, Phase 1).

### 6.5 Tests

The lock-order test calls `index_session` on the test thread. It wraps
`ConversationLog._locked` with a thread-local depth counter and sets
`index._ensure_open().set_trace_callback(cb)` on the index connection, so `cb` records
every statement SQLite runs with the depth at that moment. Both write into one event
list. A monkeypatch of `sqlite3.Connection.execute` cannot work, because the type is a C
type with read-only attributes, and a spy set in the test does not reach the spawned
index child.

- `test/scale_budget/test_index_append_budget.py::test_fts_insert_runs_outside_the_chat_lock`:
  on an indexed chat with one appended row, no SQL statement runs at depth > 0, and the
  events run in this order: `BEGIN IMMEDIATE`, the transcript lock's enter and exit, the
  inserts, `COMMIT`. The result is the same on a 50-row and a 2,000-row chat. With the
  chat's transcript lock held by another thread at the first attempt, the only statement
  at depth > 0 is the second order's `BEGIN IMMEDIATE`.
- In `test/test_transcript_lock_index_hold.py`,
  `test_the_keyword_row_is_written_under_the_lock` becomes the check test, and the hole
  tests drive the steps through seams, with no sleeps: a delete or a purge before the
  check leaves no row and no document for the chat; a delete, and a move to the trash,
  started from another thread right after the check wait for the commit and then leave
  no row; a retention sweep that began before the index file existed also reaches the
  chat from another thread right after the check, waits for the commit and leaves no
  row; a `drop` whose row lookup ran before its `BEGIN IMMEDIATE` would fail that
  test, which pins the rule of section 6.2; an append after the check leaves a row
  that `fresh_keys` does not vouch for, and the next pass replaces it; a transcript
  lock a save holds makes the write roll back and take the second order, with no wait
  while it holds SQLite's write lock; a transcript lock timeout and an insert that
  raises both leave no row.
- The existing tests of the read and drop order keep passing unchanged: the read without
  the transcript lock, the old row dropped without it, the reindex drop with no WAL
  truncate, the Windows read under it, and a segment moved away and back.

## 7. Part (b): per-chunk documents need their own RFC

The O(chat size) work per quiet burst stays after (a). Part (b) would cut it by making
each chunk of whole messages its own full-text document (`_TEXT_CHUNK_CHARS`, 32 KB, the
chunks `session_text` already stores), so a pass after an append folds and inserts only
the new chunks. It is not decided here, and it needs its own RFC before any code:

- It changes a format on users' machines. `session_entry` holds one `fts_rowid` per chat
  today, and `_INDEX_VERSION` would move from 7 to 8, so every machine rebuilds its index
  once.
- It can change ranking. The scorer reads one whole `folded` document per chat
  (`SessionSearchIndex.document`), BM25 length is one `doc_chars` per chat, and the idf
  of a needle the index answers exactly (`answers_presence_exactly`) counts chats from
  the postings. Chunk postings count chunks unless they are grouped, and `sync`'s
  contract says the scorer must not be able to tell index text from scanned text.
- Its RFC must prove with a golden fixture test that scores, the exact-presence idf and
  snippets stay equal to today's on one fixture history.
- Its guard counts rows or bytes read, not only folded characters, because
  `_iter_message_texts` still reads the whole chat.
- Its code goes in `history_search_rank.py` and a new `history_index_chunks.py`, not in
  `history_search.py`.
- It fixes the line of `docs/system-specs/modules/history.md` that still names
  `_INDEX_VERSION` 6.

## 8. Open work and order

- [#62457](https://github.com/kirodotdev/KiroCrew/issues/62457) (open) carries the
  search speed work. [#62589](https://github.com/kirodotdev/KiroCrew/pull/62589)
  (merged) added the `session_entry(fts_rowid)` index that `sync` builds inside its
  write transaction and named "the per-row title fold and the stat passes of the
  search" as next steps; [#62723](https://github.com/kirodotdev/KiroCrew/pull/62723)
  (merged) did the title fold. Part (a) keeps `_ensure_entry_rowid_index` inside
  `sync`'s transaction and touches no search read path.
- [#60654](https://github.com/kirodotdev/KiroCrew/issues/60654) (open) is the read side:
  searching a very large chat reads its transcript again for every query. Part (a)
  changes nothing there.
- [#58571](https://github.com/kirodotdev/KiroCrew/pull/58571) (open) rebuilds a damaged
  index instead of switching it off, for
  [#58866](https://github.com/kirodotdev/KiroCrew/issues/58866) and
  [#58480](https://github.com/kirodotdev/KiroCrew/issues/58480) (both open). It changes
  how `SessionSearchIndex` opens; part (a) changes `sync`, so they meet only in the same
  file.
- The retention sweep gap of section 6.2 is on main today, and no open issue or pull
  request covers it. Phase 1 of section 9 closes it before part (a).
- Order: this RFC, then the retention sweep fix (Phase 1), then the part (a) code pull
  request on main as it is then. If a change for the search stat passes is about to
  touch `sync`, part (a) can follow it.
- [The 2026-11-28 decision](../decisions/2026-11-28-history-search-never-shows-a-continuation-page-from-before-a-rotation.md)
  stays true. It governs the chat's history search pages
  (`dashboard/chat_history_search.py`), which read the transcript, and neither part
  touches them.

## 9. Migration plan

**Phase 1: the retention sweep looks for the index under each chat's lock.** One small
code pull request, after this RFC is on main as `accepted`. In it,
`remove_expired_segments` looks for the index file under each chat's transcript lock,
as `finish_staged_archives` does. The change has no net growth in
`history_archive_text.py`, which is past 1,600 lines. Its docstring and the
`history_archive_text.py` row of `docs/system-specs/modules/history.md` state the new
rule in the same commit. Exit criterion:

- A sweep that started with no index file drops the row the index child wrote for a chat
  during the sweep before it unlinks that chat's segment.

**Phase 2: part (a).** One code pull request with the files of section 6.4, after
Phase 1 is on main. Exit criteria:

- `test_fts_insert_runs_outside_the_chat_lock` passes, and every hole test of section 6.5
  passes.
- The same counting script runs on the base and the head on one machine. On the 50 MB
  chat, each of the child's transcript lock holds in a pass lasts under 0.1 s (3.3 to
  6.4 s on the base). A save that meets a hold waits under 0.5 s (3.31 to 5.07 s on the
  base). That bar is apart from the hold's, because a save off the event loop may wait
  one 50 ms poll (`_FLOCK_POLL_INTERVAL_S`) past the hold's end, plus the host's
  scheduling delay. The pass's CPU and the search results do not change.

**Not phased:** the longer quiet window (section 5), and part (b) (section 7).

Rollback: a `git revert` of the Phase 2 pull request restores today's order and leaves
nothing on disk to clean up. Phase 1 can stay because it changes only where the sweep
looks for the index.

## 10. Backward compatibility

Compatible: no table, column, `index_meta` row or `_INDEX_VERSION` changes, so no
machine rebuilds its index, and an older build reads and writes the file as before. An
older gateway beside a newer index child (an install updated on disk before the gateway
restarts, then a child restart) takes the two locks in the same order as a newer one,
so section 6.2 holds. The one limit is a gateway from before Phase 1, which keeps main's
retention sweep gap until it restarts. Its sweep that started with no index file skips
the drop, as on main. Beside a newer child the commit can land after the unlink instead
of before it, which leaves the same row main leaves. An orphaned older child beside a
newer gateway writes under the transcript lock as today, which is safe on its own.

## 11. Security considerations

The index holds a copy of every message. A delete, a retention purge and a move to the
trash promise that copy is gone when they finish, and that is what part (a) must keep.
Step 5 keeps today's rule that the index never writes text a remover already removed:
the check under the transcript lock sees a remover that finished, and SQLite's write
lock makes one that starts later run after the commit, so its drop removes the new row.
The one exception main has today, a retention sweep that started with no index file,
is closed by Phase 1 before part (a) (section 6.2). A gateway from before Phase 1 keeps
it until it restarts (section 10). The transcript lock still orders every remover
against that check. `secure_delete`, the WAL truncate of an erasing drop and the
owner-only file mode do not change. No new file, path or process reads the text,
and the index child gains no capability.

## 12. Alternatives considered

- **Keep the insert under the transcript lock and make it smaller.** Only part (b)
  makes it smaller, and that is the schema change of section 7.
- **Freshness that includes the segment list.** It closes the expired-text row that
  stays fresh, but not the delete that a late insert writes back.
- **A staged row and a write token.** The index could insert the row with a stamp no
  file matches, check a drop generation kept in `index_meta`, and publish the stamp
  under the transcript lock afterwards. It closes the same holes, but it adds rows to a
  file on users' machines, a commit under the transcript lock, and a gap beside an older
  gateway whose delete does not move the generation. Step 5 needs none of that.
- **Only the second order.** Waiting for the transcript lock, then opening
  `BEGIN IMMEDIATE` under it, then checking and releasing, is one lock order that every
  remover already uses, and it keeps section 6.2. But while another writer (a gateway
  drop of another chat, or its WAL truncate) holds SQLite's write lock, the index would
  wait for it with this chat's transcript lock held, and this chat's saves would wait
  too. The first order avoids that in the common case and keeps the second for a busy
  transcript lock.
- **Move the delete into the child.** `history_index_worker` keeps the delete in the
  gateway on purpose: the delete must learn the drop's outcome at once and refuse when
  it fails.
- **Only a longer quiet window.** Weighed in section 5.

## 13. Open questions

1. Does part (a) fit the order of the search work in
   [#62457](https://github.com/kirodotdev/KiroCrew/issues/62457)? It is asked on the pull
   request that adds this document.
