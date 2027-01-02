"""Read and metadata projections for the conversation-history facade.

``ConversationLog`` remains the identity-bearing owner of transcript paths,
locks, caches, and process-wide invalidation generations.  These components
only implement focused operations against that owner.  Calls that form public
or test patch seams deliberately route back through the owner instead of
calling another component method directly.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib as _importlib
import io
import json
import logging
import os
import secrets
import stat
import sys as _sys
import time as _time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import IO, TYPE_CHECKING, AbstractSet, Any, Literal, overload

import kiro_crew._facade_mirror as _facade_mirror
from kiro_crew import history_late_results as late
from kiro_crew import (  # noqa: F401
    history_line_writes,
    history_patience,
    history_state_line,
    history_state_places,
    owner_only_files,
    platform_compat,
)

# ``replace_with_retry`` is facade surface with no reader here: its inventory,
# test/campaign_facade_inventories/kiro_crew.history_projection.json, pins it.
from kiro_crew.atomic_write import (  # noqa: F401
    TRANSCRIPT_REPLACE_BUDGET_SECONDS,
    atomic_write,
    replace_with_retry,
)
from kiro_crew.chat_attachments import (
    purge_staged_attachments,
    restore_staged_attachments,
    stage_attachments_removal,
)
from kiro_crew.context_assembly.replay import is_steered_wake
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.execution_context import STRICTEST_MEMORY_MODE
from kiro_crew.history_cache import (
    _TRANSCRIPT_CACHE_IDLE_TTL,
    FileStamp,
    _FileChangeCacheEntry,
    _LRUCache,
    _TranscriptIndexBase,
    _TranscriptRowIndexEntry,
)
from kiro_crew.history_files import (
    STAGED_PURGE_HINT,
    archive_segments_listed,
    path_present,
    purge_staged_archive,
    restore_staged_archive,
    stage_archive_removal,
)
from kiro_crew.history_metadata_line import (  # noqa: F401 - facade surface
    METADATA_LINE_CORRUPT,
    METADATA_LINE_READABLE,
    METADATA_LINE_TRANSIENT,
    parse_metadata_line,
    wait_out_hold,
)
from kiro_crew.history_projection_contract import (
    _HISTORY_LOGGER,
    TranscriptRevisionChanged,
    _history_facade,
)
from kiro_crew.history_rewrite import (
    KEEP_HEAD,
    KeepHead,
    rewrite_head_streaming,
    rewrite_metadata_line,
    rewrite_transcript,
)
from kiro_crew.history_tab_chains import TabChainReads  # noqa: F401 - facade surface
from kiro_crew.jsonl_util import (
    bounded_raw_records,
    raise_if_splitlines_boundary,
    strict_raw_records_with_offsets,
)
from kiro_crew.preview_text import speech_preview
from kiro_crew.transcript_count import (
    bump_after_append,
    count_messages,
    message_row,
    stamp_before_append,
)
from kiro_crew.warm_task_brief_contract import is_warm_task_brief_message

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog


def _split_transcript_head(data: bytes) -> tuple[list[str], bool]:
    """``(lines, head_undecodable)``: :func:`_split_transcript_bytes` plus a flag.

    The flag is True when the first line was not UTF-8 and ``lines[0]`` is the
    blank placeholder, so a caller that keys on that line's content (the full
    save's frozen-prefix read) can still treat it as the metadata line by position.
    """
    if not data:
        return [], False
    head, newline, rest = data.partition(b"\n")
    try:
        first: str | None = (head + newline).decode("utf-8")
    except UnicodeDecodeError:
        first = None
    text = (first or "") + rest.decode("utf-8")
    del data, head, rest
    if "\r" in text:
        # Two whole-file copies, so only for a file that has a ``\r`` at all.
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.splitlines(keepends=True)
    if first is None:
        # A placeholder the caller's JSON parse rejects, so it takes the
        # corrupt-line rewrite and replaces it with a real metadata line.
        return ["\n", *lines], True
    return lines, False


def _head_and_undecodable_rows(data: bytes) -> tuple[str, bytes] | None:
    """``(line 0 as text, the raw bytes after it)`` when those bytes are not UTF-8.

    A metadata-line write changes no row, so for such a file it rebuilds line 0
    from this text and appends the rows' bytes unchanged: every byte, ``\r\n``
    ends included, stays as it was. Only when line 0 is a whole metadata record
    that ends at its ``\n``: a line 0 that is not UTF-8 or not JSON, a message row
    (a legacy file), or one a bare ``\r`` joins to the next row gives ``None``, as
    does a file whose rows decode, and the caller takes its usual text path.
    """
    head, newline, rest = data.partition(b"\n")
    try:
        rest.decode("utf-8")
    except UnicodeDecodeError:
        pass
    else:
        return None
    try:
        first = (head + newline).decode("utf-8")
        record = json.loads(first)
    except ValueError:
        return None
    if "\r" in first.rstrip("\r\n") or not isinstance(record, dict):
        return None
    if record.get("_type") != "metadata":
        return None
    # Re-serialized, so a U+2028 inside one of its strings is escaped and the
    # caller's splitlines() cannot cut the record in two.
    return json.dumps(record) + "\n", rest


def _split_transcript_bytes(data: bytes) -> list[str]:
    """``read_text().splitlines(keepends=True)``, except for a damaged FIRST line.

    The first line is cut at its byte newline and decoded on its own. When it
    is not UTF-8 it comes back as a blank placeholder instead of raising, so the
    metadata rewrite -- which replaces exactly that line -- can run; before, the
    whole read raised and the line could never be rewritten. The rows after it
    decode strictly, as ``read_text`` always did, so a damaged ROW still raises.
    """
    return _split_transcript_head(data)[0]


def metadata_record_for_update(metadata: dict, fields: dict, *, healing_corrupt_line: bool) -> dict:
    """Build the exact metadata object a metadata update serializes.

    Shared by the writer and by callers that must bound the line before writing it.
    """
    if healing_corrupt_line:
        record = {
            "_type": "metadata",
            "last_consolidated": 0,
            "memory_mode": STRICTEST_MEMORY_MODE,
        }
    else:
        record = dict(metadata)
    record.update(fields)
    if healing_corrupt_line:
        record["memory_mode"] = STRICTEST_MEMORY_MODE
        record.pop("memory_store", None)
    if runtime_fabric_on():
        from kiro_crew.execution_context_fabric import stamp_mcp_mark

        stamp_mcp_mark(record, fields)
    return record


def _reserialized(head: str) -> bytes | None:
    """Line 0 as a metadata update would write it back, or None when it is not JSON."""
    try:
        return (json.dumps(json.loads(head)) + "\n").encode("utf-8")
    except ValueError:
        return None


def _title_stored(key: str, fields: dict) -> None:
    """Tell the running session of chat *key* that *fields*, just written, hold a title."""
    if "title" in fields:
        # Call-time import: an MCP helper loads this module on its first calls and may never
        # store a title.
        from kiro_crew.session_names import title_stored

        title_stored(key)


class SessionMetadataProjection:
    """Locked metadata mutation and permanent session deletion operations."""

    def __init__(self, log: ConversationLog) -> None:
        self._log = log

    @overload
    def delete_session(
        self,
        key: str,
        *,
        skip_pinned: Literal[False] = ...,
        keep_archive: bool = ...,
    ) -> bool: ...

    @overload
    def delete_session(
        self,
        key: str,
        *,
        skip_pinned: Literal[True],
        keep_archive: bool = ...,
    ) -> bool | None: ...

    def delete_session(
        self,
        key: str,
        *,
        skip_pinned: bool = False,
        keep_archive: bool = False,
    ) -> bool | None:
        """Delete a session atomically with its optional pin check.

        ``keep_archive`` leaves the archive segments in place, for a caller that
        moves the conversation rather than deleting it (the channel migration
        merges only the live rows of the copy it retires).

        ``None`` means deletion was skipped because pinned metadata was
        unreadable or asserted the pin.  The lock sidecar intentionally remains:
        its inode is the cross-process mutex for any later recreation.
        """
        existed = False
        try:
            with self._log._locked(key):
                if skip_pinned:
                    try:
                        metadata, readable = self._log.get_metadata_status(key)
                    except Exception:
                        _HISTORY_LOGGER.warning(
                            "delete_session: unexpected error reading metadata " "for %s, skipping",
                            key,
                            exc_info=True,
                        )
                        return None
                    if not readable or not isinstance(metadata, dict):
                        return None
                    if metadata.get("pinned"):
                        return None
                path = self._log._path(key)
                existed = path.exists()
                # The search index holds a copy of this session's message text, so
                # it goes FIRST. Removing it before the transcript means a failure
                # here has destroyed nothing yet and the delete can abort cleanly;
                # the reverse order would leave the text readable in the index
                # after the transcript was already gone. drop() reports failure
                # rather than swallowing it for exactly this reason.
                #
                # EVERY spelling of the key is dropped, not the caller's one. Rows
                # are written under ``list_sessions``' key, which is the file's
                # ``stem``; a caller holding the logical form (``dashboard:mochi``)
                # names a row that does not exist, and an empty match is a
                # successful drop -- so the transcript would be unlinked while its
                # indexed text stayed readable. ``_cache_key_identities`` is the
                # existing owner of "every spelling of this transcript", used by
                # cache invalidation for the same reason.
                search_index = self._log._catalog_projection.search_index
                identities = set(self._log._cache_key_identities(key)) | {key, path.stem}
                if existed and search_index.available and not search_index.drop(identities):
                    _HISTORY_LOGGER.warning(
                        "delete_session: could not remove the search index row, "
                        "not deleting key=%s",
                        key,
                    )
                    return False
                # An index that exists on disk but cannot be opened is the one case
                # that must fail CLOSED: a copy of this session's text may be in it
                # and nothing here can remove it, so reporting the delete as done
                # would be a claim we cannot support. Removing the index file
                # unblocks it, which is why the path is named in the log.
                if existed and not search_index.available and search_index.store_exists():
                    _HISTORY_LOGGER.warning(
                        "delete_session: search index present but unreadable, so a "
                        "copy of this session's text may remain; not deleting "
                        "key=%s (remove the index to proceed)",
                        key,
                    )
                    return False
                # The chat's history search cache keeps its redacted message
                # text, so it goes before the transcript too.
                from kiro_crew import chat_search_cache

                if existed and not chat_search_cache.drop(self._log._dir, identities):
                    _HISTORY_LOGGER.warning(
                        "delete_session: could not remove the chat's search cache, "
                        "not deleting key=%s",
                        key,
                    )
                    return False
                # The chunk store holds data derived from this text under the
                # same contract: drop() succeeds when no store file exists and
                # fails when one exists and cannot be opened or erased. A store
                # that is only busy fails too, so the warning states no damage.
                # Its -wal or -journal can hold chat text and outlives the file, so
                # the warning names them, and a linked store's target, not the link.
                vector_store = self._log._catalog_projection.vector_store
                if existed and not vector_store.drop(identities):
                    _HISTORY_LOGGER.warning(
                        "delete_session: chunk store %s could not be opened or erased, "
                        "so a copy of this session's text may remain; not deleting "
                        "key=%s (with the gateway stopped, and together with any -wal, "
                        "-shm or -journal file beside it: if the store is damaged, "
                        "remove the file to proceed)",
                        os.path.realpath(vector_store.db_path),
                        key,
                    )
                    return False
                # The images this session's messages showed are its content,
                # served by ``/api/file-raw`` the way the transcript's text is
                # served by the session view. They leave with the transcript in
                # three all-or-nothing steps: the attachments directory is moved
                # aside in ONE rename (a failure aborts with everything intact),
                # the transcript is unlinked (a failure moves the directory back,
                # so the retained rows still resolve), and only then are the
                # staged bytes purged -- nothing references them any more, so a
                # leftover is an orphan for an operator, never a served image.
                try:
                    staged = stage_attachments_removal(path.parent, path.stem)
                except OSError:
                    _HISTORY_LOGGER.warning(
                        "delete_session: cannot move attachments aside for key=%s, not deleting",
                        key,
                        exc_info=True,
                    )
                    return False
                # The reply threads are primary content too (replies cannot be
                # regenerated, unlike the summary caches below), so the sidecar
                # takes the same all-or-nothing route: moved aside in ONE rename
                # before the transcript goes, moved back if the transcript's
                # unlink fails, purged only once nothing references it. A
                # best-effort unlink after the transcript could leave the
                # replies behind while the delete reported success.
                threads_path = self._log.threads_sidecar_path(key)
                threads_staged: Path | None = None
                threads_dir_fd = -1
                if threads_path.parent.exists() and platform_compat.is_link_or_junction(
                    threads_path.parent
                ):
                    # A link where the sidecar directory should be would carry
                    # this delete outside the session store: not ours to touch,
                    # and not a state a delete may report success over.
                    if staged is not None:
                        restore_staged_attachments(staged, path.parent, path.stem)
                    _HISTORY_LOGGER.warning(
                        "delete_session: thread sidecar directory is a link for key=%s, "
                        "not deleting",
                        key,
                    )
                    return False
                # ``Path.exists`` swallows EVERY OSError as "absent", so a sidecar
                # the process cannot stat (EACCES, EIO, a stale mount) would read
                # as no sidecar and the transcript would go while the replies
                # stayed behind. Only a genuine absence lets the delete proceed
                # without the sidecar step; anything else fails closed.
                try:
                    os.lstat(threads_path)
                except FileNotFoundError:
                    threads_present = False
                except OSError:
                    if staged is not None:
                        restore_staged_attachments(staged, path.parent, path.stem)
                    _HISTORY_LOGGER.warning(
                        "delete_session: cannot inspect the thread sidecar for key=%s, "
                        "not deleting",
                        key,
                        exc_info=True,
                    )
                    return False
                else:
                    threads_present = True
                if threads_present:
                    # A fresh name per attempt, and a move that REFUSES an
                    # occupied destination: a staged sidecar left behind by an
                    # earlier delete whose rollback failed (or by a crash) is
                    # the only copy of those replies, and a same-named move
                    # aside would silently write over it.
                    threads_staged = threads_path.with_name(
                        f"{threads_path.name}.deleting-{os.getpid()}-{secrets.token_hex(4)}"
                    )
                    try:
                        if platform_compat.IS_POSIX:
                            # Pin the directory and move the leaf relative to it,
                            # so a parent swapped under us cannot redirect the move.
                            # link() is the exclusive step (EEXIST on a taken
                            # name); the unlink of the old name completes the move
                            # under the per-key lock, so no reader sees two names.
                            threads_dir_fd = os.open(
                                threads_path.parent,
                                os.O_RDONLY
                                | getattr(os, "O_DIRECTORY", 0)
                                | getattr(os, "O_NOFOLLOW", 0),
                            )
                            try:
                                os.link(
                                    threads_path.name,
                                    threads_staged.name,
                                    src_dir_fd=threads_dir_fd,
                                    dst_dir_fd=threads_dir_fd,
                                    follow_symlinks=False,
                                )
                            except OSError as exc:
                                if not owner_only_files._is_link_unsupported(exc):
                                    raise
                                # Linux also answers EPERM for a directory, which
                                # the purge below cannot unlink: never move one.
                                if stat.S_ISDIR(
                                    os.stat(
                                        threads_path.name,
                                        dir_fd=threads_dir_fd,
                                        follow_symlinks=False,
                                    ).st_mode
                                ):
                                    raise
                                # A data home on FAT/exFAT cannot hard-link. The
                                # atomic no-replace rename is just as exclusive
                                # and moves the leaf in one step; a host without
                                # it still refuses the delete.
                                try:
                                    platform_compat.rename_noreplace(
                                        threads_path.name,
                                        threads_staged.name,
                                        src_dir_fd=threads_dir_fd,
                                        dst_dir_fd=threads_dir_fd,
                                    )
                                except NotImplementedError as missing:
                                    raise exc from missing
                            else:
                                try:
                                    os.unlink(threads_path.name, dir_fd=threads_dir_fd)
                                except OSError:
                                    # Half a move: drop the second name so the
                                    # sidecar is left exactly as it was.
                                    with contextlib.suppress(OSError):
                                        os.unlink(threads_staged.name, dir_fd=threads_dir_fd)
                                    raise
                        else:
                            # os.rename refuses an existing destination on Windows.
                            os.rename(threads_path, threads_staged)
                    except OSError:
                        if threads_dir_fd >= 0:
                            os.close(threads_dir_fd)
                        if staged is not None:
                            restore_staged_attachments(staged, path.parent, path.stem)
                        _HISTORY_LOGGER.warning(
                            "delete_session: cannot move the thread sidecar aside for key=%s, "
                            "not deleting",
                            key,
                            exc_info=True,
                        )
                        return False
                # The archive holds the rotated head and the rows a rewind dropped:
                # this conversation's own text. Left behind, a later session under
                # the same key would read it as its own older history. Staged in
                # the same step as the unlink, so a refusal of either keeps both.
                # Gated on ``existed`` like the derived-row drops above, which
                # must go before the text they were derived from. Every spelling
                # of the key that names no other transcript: a legacy Slack file
                # lives under the bare ``<ts>`` while a rewrite archives under the
                # canonical key's spelling, and the lock covers all of them. So is
                # the stem a merged dashboard copy left its segments under.
                archive_staged: list[tuple[Path, Path]] = []
                archive_stems: list[str] = []
                # A move keeps the rows, so it takes none from the tab.
                if existed and not keep_archive:
                    self._log._note_tab_delete(key)
                try:
                    adir = _history_facade()._archive_dir(path.parent)
                    if existed and not keep_archive:
                        # circular import: channel_transcript_migration imports history.
                        from kiro_crew.channel_transcript_migration import retired_copy_stem
                        from kiro_crew.history_archive_text import forget_rotated_record

                        # A link would carry the delete outside the session store,
                        # onto files that are not ours, so it is never followed.
                        linked = platform_compat.is_link_or_junction(adir)
                        safe_key = _history_facade()._safe_key
                        stems = [safe_key(i) for i in sorted(identities)]
                        stems += [copy for copy in map(retired_copy_stem, stems) if copy]
                        # Recorded with the staged segments, so the pass that
                        # finishes a delete an exit cut off can tell this chat
                        # from a new one under the same key.
                        created_at = self._log.thread_transcript_identity(key)
                        for stem in dict.fromkeys(stems):
                            # ``path_present``, not ``exists``: a stat that fails would
                            # otherwise read as "no other transcript" and stage its text.
                            if stem != path.stem and path_present(path.parent / f"{stem}.jsonl"):
                                continue
                            if linked:
                                # Readers do follow it: a segment of this chat behind
                                # the link is text a later chat under the key reads back.
                                if archive_segments_listed(adir, stem):
                                    _HISTORY_LOGGER.warning(
                                        "delete_session: archive directory is a link holding "
                                        "segments of key=%s, not deleting",
                                        key,
                                    )
                                    raise OSError(f"archive directory {adir} is a link")
                                continue
                            archive_staged += stage_archive_removal(adir, stem, path, created_at)
                            archive_stems.append(stem)
                    path.unlink(missing_ok=True)
                    # Only now: a refused delete must keep what the record says of a
                    # segment that retention removed. A stop in between leaves a record
                    # that can only make a later chat of this key stricter.
                    for stem in archive_stems:
                        forget_rotated_record(adir, stem, created_at)
                except OSError:
                    self._log._note_tab_delete(key, undo=True)
                    restore_staged_archive(archive_staged)
                    if staged is not None:
                        restore_staged_attachments(staged, path.parent, path.stem)
                    if threads_staged is not None:
                        try:
                            if threads_dir_fd >= 0:
                                os.replace(
                                    threads_staged.name,
                                    threads_path.name,
                                    src_dir_fd=threads_dir_fd,
                                    dst_dir_fd=threads_dir_fd,
                                )
                            else:
                                os.replace(threads_staged, threads_path)
                        except OSError:
                            _HISTORY_LOGGER.warning(
                                "delete_session: thread sidecar left aside at %s for key=%s",
                                threads_staged,
                                key,
                                exc_info=True,
                            )
                    if threads_dir_fd >= 0:
                        os.close(threads_dir_fd)
                    return False
                purge_staged_archive(archive_staged)
                if staged is not None:
                    purge_staged_attachments(staged)
                if threads_staged is not None:
                    try:
                        if threads_dir_fd >= 0:
                            os.unlink(threads_staged.name, dir_fd=threads_dir_fd)
                        else:
                            with contextlib.suppress(FileNotFoundError):
                                platform_compat.remove_with_retry(
                                    threads_staged, retry_hint=STAGED_PURGE_HINT
                                )
                    except OSError:
                        # Nothing references the staged bytes any more: an
                        # orphan for an operator, never a served reply.
                        _HISTORY_LOGGER.warning(
                            "delete_session: staged thread sidecar %s not removed",
                            threads_staged,
                            exc_info=True,
                        )
                if threads_dir_fd >= 0:
                    os.close(threads_dir_fd)
                for sidecar in (
                    self._log._summary_cache_path(key),
                    self._log._intent_summary_cache_path(key),
                ):
                    try:
                        sidecar.unlink(missing_ok=True)
                    except OSError:
                        pass
        except _history_facade().HistoryLockTimeout:
            _HISTORY_LOGGER.warning(
                "delete_session: lock timeout, not deleting key=%s",
                key,
            )
            return False
        if existed:
            self._log._invalidate_cache(key)
            self._log.invalidate_tab_id_cache()
        return existed

    def set_title(self, key: str, title: str) -> None:
        """Persist a title into the session metadata line."""
        self._log.update_metadata(key, {"title": title})

    def update_metadata(self, key: str, fields: dict) -> None:
        """Merge fields into the metadata line, renaming under the transcript writers' lock.

        The replacement is built and synced before the lock is taken
        (:func:`~kiro_crew.history_rewrite.rewrite_metadata_line`), so appenders do
        not wait on the flush; a write that landed in between is merged again under
        the lock.
        """
        if runtime_fabric_on() and "tab_id" in fields:
            from kiro_crew.history_projection_reads_fabric import update_metadata

            return update_metadata(self, key, fields)
        rewrite_metadata_line(
            self._log,
            key,
            lambda _path, head, _rows: self._metadata_replacement(key, head, fields),
        )
        if "tab_id" in fields:
            self._log.invalidate_tab_id_cache()
        _title_stored(key, fields)

    def update_metadata_if(
        self,
        key: str,
        fields: dict,
        guard: Callable[[dict], bool],
        *,
        require_existing: bool = False,
        require_write: bool = False,
        after_commit_under_lock: Callable[[], None] | None = None,
    ) -> bool:
        """Merge fields only when the locked on-disk metadata passes a guard.

        *require_write* refuses a skipped write on a legacy message-first file.
        By default, a passing guard still returns True for that no-op; callers
        requiring durable fields must read them back. The commit callback runs
        only when the metadata line was actually written.

        *require_existing* additionally refuses a session that has no file at
        all. The guard cannot express that itself: :meth:`_read_metadata_status`
        answers ``({}, True)`` for an ABSENT path -- no metadata, reported as
        readable -- so through the dict the guard receives, a session DELETED
        since the caller's own read and one whose file carries no metadata line
        are the same value. :meth:`_update_metadata_locked` then upserts, so any
        caller whose guard accepts an empty record recreates a deleted session as
        a metadata-only line with no transcript behind it.

        Decided INSIDE the lock the write takes, which is the whole point: a
        deletion landing between a checked-then-written pair is precisely the
        window this closes, so the caller cannot do it for itself beforehand.
        ``after_commit_under_lock`` runs after the atomic metadata rewrite but
        before that lock is released. It is for an in-process witness whose
        ordering against readers must match the line commit; it must not mutate
        event-loop-affine state, nor do I/O beyond the small turn state file.

        Off by default, per caller rather than for everyone, because creating the
        line is the documented behaviour some callers depend on:
        ``bind_session_execution`` publishes a session's execution context and
        memory store into its record, and a session whose record does not exist
        yet must still end up carrying the mode it was admitted under. Refusing
        there would leave a restricted session with no durable record of being
        restricted, which is worse than the stub this flag prevents.
        Refuses to write over a line it cannot read -- with one distinction. A
        TRANSIENT read failure defers: the guard is not run and ``False`` is
        returned, so the caller retries later. A CORRUPT first line (bytes that
        are not JSON) will never become readable, and a writer that kept
        deferring on it would never persist anything again -- an empty tab's
        ``closed`` could never land and the tab would resurrect on every
        restart. So the guard is run against the line as the write below will
        REBUILD it: no identity, no store, ``memory_mode`` at
        :data:`~kiro_crew.execution_context.STRICTEST_MEMORY_MODE`. The line's
        real contract is unknowable and the ratchet forbids relabelling it
        looser, so the strictest mode is the only value the rewrite may carry;
        :meth:`_update_metadata_locked` enforces the same fold on the bytes it
        writes, whatever *fields* say.
        """
        with self._log._locked(key):
            if require_existing and not self._log._path(key).exists():
                return False
            # Peer metadata writes can preserve mtime; CAS must read disk under
            # the writer lock even when the local cache identity still matches.
            self._log._meta_cache.pop(key, None)
            metadata, readable = self._log._read_metadata_status(key)
            if not readable:
                if self._log.metadata_line_state(key) != METADATA_LINE_CORRUPT:
                    return False
                metadata = {"memory_mode": STRICTEST_MEMORY_MODE}
            if not guard(metadata):
                return False
            if not self._log._update_metadata_locked(key, fields):
                # Legacy callers use read-back to distinguish a skipped write;
                # lease callers require a persisted claim before reporting success.
                return not require_write
            if after_commit_under_lock is not None:
                after_commit_under_lock()
        if "tab_id" in fields:
            if runtime_fabric_on():
                from kiro_crew.history_projection_reads_fabric import index_new_tab_id

                index_new_tab_id(self._log, key, metadata.get("tab_id"), fields["tab_id"])
            else:
                self._log.invalidate_tab_id_cache()
        _title_stored(key, fields)
        return True

    def _update_metadata_locked(self, key: str, fields: dict, *, durable: bool = False) -> bool:
        """Merge or upsert one metadata line while the owner lock is held.

        *durable* ``False`` (every caller through the log's own
        ``_update_metadata_locked``: a lease claim or renewal, a retry counter, a
        memory-mode relabel) writes the replacement unsynced. These are small
        conditional writes made while the caller holds the lock, so a sync here
        would make every writer of the session wait on a whole-transcript flush,
        and this method is the seam their tests inject failures at, so the
        stage-outside-the-lock path cannot serve them. *durable* ``True`` (the
        agent-selection rollback) syncs before the rename.

        Returns True when the line was written or already held *fields*, False
        when the write was SKIPPED — a first line that is JSON but not a metadata object (a
        legacy row-first file) is left as it was, as before, and the caller's
        CAS can require a write rather than report a claim that is not on disk.

        A first line that is not JSON is REWRITTEN rather than left alone: the
        old bytes are dropped, the rows after them are kept, and the new line
        carries no ``created_at`` (the identity is unknowable, and a minted one
        would read to the owning slot's next save as a fresh incarnation born
        after a delete -- an absent field fails that check open, the way a
        legacy line does, and the slot's save restores its recorded identity),
        no ``memory_store`` (a restricted line names none) and ``memory_mode``
        at the strictest value, whatever *fields* carry. A first line that IS
        JSON but not a metadata object (a legacy row-first file) is left as it
        was, as before.
        """
        path = self._log._path(key)
        previous_mtime = _history_facade()._safe_mtime(path)
        # A merge that changes nothing writes nothing: copying a long transcript
        # to restate its own line 0 costs seconds under the lock every writer of
        # the session waits on. The rows still get the copy's checks, so a body
        # the copy would refuse takes the whole-file path below as a rewrite
        # does. The line on disk already carries *fields*, so the update counts
        # as written. A durable caller still rewrites, because the line it reads
        # may not have been synced yet.
        unchanged = False
        new_head: bytes | None = None

        def replace_head(head: str) -> bytes | KeepHead | None:
            nonlocal unchanged, new_head
            new_head = self._metadata_replacement(key, head, fields)
            if new_head is not None and not durable and new_head == _reserialized(head):
                unchanged = True
                return KEEP_HEAD
            return new_head

        # Only line 0 changes, so the rows are copied in chunks rather than read
        # into memory; None means this file needs the whole-file path below.
        count_before = stamp_before_append(path)
        file_before = history_line_writes.file_identity(path)
        streamed = rewrite_head_streaming(
            path,
            replace_head,
            fsync=durable,
            replace_budget_s=TRANSCRIPT_REPLACE_BUDGET_SECONDS,
        )
        if unchanged and streamed is False:
            return True
        if streamed is not None:
            if streamed and new_head is not None:
                _history_facade()._restore_mtime(path, previous_mtime)
                # The rows are unchanged, so their stored count still holds and
                # the chat's next save can still append to them.
                bump_after_append(path, count_before, "")
                file_after = history_line_writes.file_identity(path)
                history_line_writes.note(path, file_before, file_after)
                self._log._invalidate_cache(key)
            return streamed
        # An undecodable first line comes back as a blank placeholder, so the
        # corrupt-line rewrite below can replace it (see _split_transcript_bytes).
        data = history_state_line.folded(path.read_bytes()) if path.exists() else None
        split = _head_and_undecodable_rows(data) if data is not None else None
        if split is not None:
            # Rows that are not UTF-8: only line 0 is rebuilt, their bytes stay.
            new_head = self._metadata_replacement(key, split[0], fields)
            content = None if new_head is None else new_head + split[1]
        else:
            text = "".join(_split_transcript_bytes(data)) if data is not None else None
            content = self._metadata_replacement(key, text, fields)
        del data, split
        if content is None:
            return False
        if not durable:
            # Unsynced, owner-only on every root (see the docstring). The rename
            # carries the transcript budget so a held Windows reader does not
            # defeat it inside the count-based retry's short window; off the event
            # loop (the consolidation lease claim) the budget is spent, on the
            # loop replace_with_retry re-raises at once and never sleeps.
            atomic_write(
                path,
                content,
                mode=owner_only_files.OWNER_ONLY_FILE_MODE,
                replace_budget_s=TRANSCRIPT_REPLACE_BUDGET_SECONDS,
                on_staged=lambda fd: history_state_places.replaced(path, fd, content),
            )
            _history_facade()._restore_mtime(path, previous_mtime)
            self._log._invalidate_cache(key)
            return True
        # Synced before the rename: only line 0 changed, but the file renamed into
        # place carries every row of the conversation. The helper writes every byte
        # (a short write cannot publish a prefix of the transcript) and renames
        # through the shared retrying replace that a concurrent Windows reader
        # needs, keeping the file owner-only on every root (eval workspaces too).
        rewrite_transcript(path, content)
        _history_facade()._restore_mtime(path, previous_mtime)
        self._log._invalidate_cache(key)
        return True

    def _metadata_replacement(self, key: str, text: str | None, fields: dict) -> bytes | None:
        """The transcript *text* with *fields* merged into line 0, or ``None`` to leave it.

        Shared by :meth:`_update_metadata_locked` and :meth:`update_metadata`, so both
        apply the same upsert, corrupt-line and legacy-file rules. The result is
        bytes, so no newline translation happens on Windows.
        """
        lines = text.splitlines(keepends=True) if text is not None else []
        healing_corrupt_line = False
        if lines:
            try:
                # An undecodable first line arrives as a blank placeholder, so
                # it fails here and is rewritten like any line that is not JSON.
                metadata = json.loads(lines[0])
            except json.JSONDecodeError:
                _HISTORY_LOGGER.warning(
                    "history: metadata line for %s is corrupt (not JSON); rewriting it "
                    "under the %s mode so the transcript can be written again",
                    key,
                    STRICTEST_MEMORY_MODE,
                )
                healing_corrupt_line = True
                metadata = {}
            if not healing_corrupt_line:
                if not isinstance(metadata, dict):
                    return None
                if metadata.get("_type") != "metadata":
                    return None
        else:
            self._log._dir.mkdir(parents=True, exist_ok=True)
            metadata = {
                "_type": "metadata",
                "created_at": _history_facade().metadata_now_iso(),
                "last_consolidated": 0,
            }
            lines = [""]

        metadata = metadata_record_for_update(
            metadata, fields, healing_corrupt_line=healing_corrupt_line
        )
        lines[0] = json.dumps(metadata) + "\n"
        return "".join(lines).encode("utf-8")

    def mtime_of(self, key: str) -> float | None:
        """Return a session file mtime without reading its contents."""
        try:
            return self._log._path(key).stat().st_mtime
        except OSError:
            return None

    def clear_closed(
        self,
        key: str,
        *,
        only_if_closed_before: float | None = None,
        only_if_closed_id: str | None = None,
    ) -> None:
        """Remove a stale closed marker with an optional compare-and-clear.

        *only_if_closed_before* keeps a stamp whose ``closed_at`` is at or past
        the bound. *only_if_closed_id* keeps every stamp whose ``closed_id``
        differs from the given identity -- a line stamped without one included,
        so a writer can clear only the stamp it wrote itself. Both are read
        under the transcript lock, against the line as it is now.
        """
        with self._log._locked(key):
            path = self._log._path(key)
            if not path.exists():
                return
            previous_mtime = _history_facade()._safe_mtime(path)
            # Rows that are not UTF-8 are carried through as bytes, as every
            # metadata-line write carries them (_head_and_undecodable_rows).
            # The chat's state, which can be on a later line, comes back on line 0.
            data = history_state_line.folded(path.read_bytes())
            split = _head_and_undecodable_rows(data)
            rows = b""
            if split is not None:
                lines, rows = [split[0]], split[1]
            else:
                with io.TextIOWrapper(io.BytesIO(data), encoding="utf-8") as text:
                    lines = text.read().splitlines(keepends=True)
            if not lines:
                return
            try:
                metadata = json.loads(lines[0])
            except json.JSONDecodeError:
                return
            if not isinstance(metadata, dict):
                return
            if metadata.get("_type") != "metadata" or "closed" not in metadata:
                return
            if only_if_closed_before is not None:
                raw = metadata.get("closed_at")
                try:
                    close_time = float(raw) if raw is not None else None
                except (TypeError, ValueError):
                    close_time = None
                if close_time is None:
                    close_time = previous_mtime
                if close_time is not None and close_time >= only_if_closed_before:
                    return
            if only_if_closed_id is not None and metadata.get("closed_id") != only_if_closed_id:
                return
            metadata.pop("closed", None)
            metadata.pop("closed_at", None)
            metadata.pop("closed_id", None)
            lines[0] = json.dumps(metadata) + "\n"
            # Synced: the replacement carries every row, not just the cleared flag.
            # Bytes, so no newline translation turns the LF ends into CRLF on Windows.
            rewrite_transcript(path, "".join(lines).encode("utf-8") + rows)
            _history_facade()._restore_mtime(path, previous_mtime)
            # Invalidate before releasing the lock so no preserved-mtime fill
            # can publish the pre-clear metadata under the current generation.
            self._log._invalidate_cache(key)


#: Imports this module keeps bound for its importers and for the patches the mirror
#: routes through it, though its own code does not read them.
_BOUND_FOR_IMPORTERS = (
    AbstractSet,
    Any,
    FileStamp,
    IO,
    Iterator,
    _FileChangeCacheEntry,
    _LRUCache,
    _TRANSCRIPT_CACHE_IDLE_TTL,
    _TranscriptIndexBase,
    _TranscriptRowIndexEntry,
    _time,
    asyncio,
    bounded_raw_records,
    count_messages,
    dataclass,
    datetime,
    hashlib,
    io,
    is_steered_wake,
    is_warm_task_brief_message,
    late,
    logging,
    message_row,
    raise_if_splitlines_boundary,
    speech_preview,
    strict_raw_records_with_offsets,
)
#: Tracebacks and logged error chains name this exception by the path callers import.
TranscriptRevisionChanged.__module__ = __name__
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = ("kiro_crew.history_projection_contract", "kiro_crew.history_projection_reads")
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.history_projection_contract import (  # noqa: F401
        _TRANSCRIPT_INDEX_FINGERPRINT_BYTES,
        _TRANSCRIPT_PAGE_INDEX_MAX_CHECKPOINTS,
        _TRANSCRIPT_PAGE_INDEX_STRIDE,
        _TRANSCRIPT_PAGE_READ_ATTEMPTS,
        _TRANSCRIPT_READ_CHUNK,
        DISPLAY_ONLY_ROLES,
        ChainRevision,
        TranscriptPage,
        _facade_flock_acquire_timeout,
        _iter_splitlines,
        drop_persisted_tail_prefix,
    )
    from kiro_crew.history_projection_reads import (  # noqa: F401
        _SEGMENT_FILE_CHANGES_MAX_BYTES,
        TranscriptReadProjection,
        _archived_file_change_rows,
        _ArchivedFileChangeScan,
        _file_change_row,
        _retained_bytes,
        _segment_file_changes,
    )
