"""A transcript's size-rotated archive head, as search reads it and retention ends it.

Size rotation moves a transcript's oldest rows into ``sessions/archive/`` as
``reason="rotate"`` segments. The chat's own paging corpus reads them back
(``read_rotated_messages``), so session search reads them too: a word only the
moved rows hold still ranks its chat (:func:`iter_rotated_texts`).

Every search cache is keyed on the LIVE file, which rotation rewrites, so a
rotation already invalidates them. Retention is the one writer that removes a
segment without touching the live file, so it tells search to forget that
text (:func:`remove_expired_segments`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from pathlib import Path

from kiro_crew.history_cache import _LRUCache
from kiro_crew.jsonl_util import RECORD_CAP, bounded_records

_LOGGER = logging.getLogger("kiro_crew.history")

#: Bytes past which a segment record is skipped rather than read.
_SEGMENT_RECORD_CAP = RECORD_CAP


def rotated_segment_paths(base_dir: Path, key: str) -> list[Path]:
    """*key*'s archive segments under *base_dir*, oldest first, of every reason.

    Through :func:`~kiro_crew.history_files.archive_segments_of`: another chat
    whose stem extends *key*'s with ``__`` shares the prefix.

    Raises ``OSError`` when the archive directory cannot be listed: an empty
    answer would claim the transcript never rotated.
    """
    from kiro_crew import history as facade

    adir = facade._archive_dir(base_dir)
    stem = facade._safe_key(key) + facade.ARCHIVE_SEGMENT_DELIMITER

    def _seg_order(p: Path) -> tuple[str, int]:
        # Same-second segments carry ``-N`` suffixes; lexicographic order
        # puts ``-10`` before ``-2``, so split the numeric part out.
        rest = p.name[len(stem) : -len(".jsonl")]
        stamp, dash, suffix = rest.partition("-")
        # The stamp itself contains one dash (YYYYMMDD-HHMMSS): re-join,
        # then look for a SECOND dash carrying the collision counter.
        if dash:
            stamp2, dash2, suffix2 = suffix.partition("-")
            stamp = f"{stamp}-{stamp2}"
            suffix = suffix2 if dash2 else ""
        try:
            n = int(suffix) if suffix else 0
        except ValueError:
            n = 0
        return (stamp, n)

    try:
        return sorted(facade.archive_segments_of(adir, facade._safe_key(key)), key=_seg_order)
    except OSError as exc:
        raise OSError(f"rotated archive for {key} could not be enumerated") from exc


def row_identity(row: dict, line: str) -> str | bytes:
    """What two copies of one transcript *row* share: its ``meta.mid``, else a digest of its *line*.

    Rotation archives a row's line verbatim, so a copy a crash left behind is the
    same line, and a ``mid`` also matches a copy a later rewrite re-serialized.
    """
    meta = row.get("meta")
    mid = meta.get("mid") if isinstance(meta, dict) else None
    if isinstance(mid, str) and mid:
        return mid
    return hashlib.blake2b(line.strip().encode("utf-8"), digest_size=16).digest()


#: A published ``rotate`` segment is never rewritten, so its parsed rows are held by the
#: segment's stat (path, size, mtime, inode, device). Every append to a long chat invalidates
#: the chat's fold, and without this each refold re-read and re-parsed every segment
#: (about 20 MB for a 30 MB chat) to learn about one new live row. The memo holds the
#: rows' text, so it is charged in retained bytes (``str.__sizeof__``, as the other search
#: memos are); a segment that does not fit is not kept.
_SEGMENT_MEMO_MAX_BYTES = 32 * 1024 * 1024
_SEGMENT_ROW_OVERHEAD = 96
#: Charged once per kept segment for the row tuple and the cache entry, so an entry's own
#: container counts toward the byte ceiling and not only its rows.
_SEGMENT_ENTRY_OVERHEAD = 512

_SegmentRow = tuple["str | bytes", str, str]


def _segment_rows_weight(rows: tuple[_SegmentRow, ...]) -> int:
    """Retained bytes of a cached segment: every row field plus the per-entry overhead."""
    return _SEGMENT_ENTRY_OVERHEAD + sum(
        identity.__sizeof__() + text.__sizeof__() + role.__sizeof__() + _SEGMENT_ROW_OVERHEAD
        for identity, text, role in rows
    )


#: Parsed ``rotate`` segments, keyed by the segment's stat so a rewrite or replacement
#: misses. Reuses the shared byte-bounded LRU cache: it weighs each value, evicts the
#: oldest when over the ceiling, refuses a value heavier than the whole budget, and is
#: thread-safe. Only the byte bound is set (``maxsize=0`` disables the count bound).
_segment_memo: "_LRUCache[tuple[_SegmentRow, ...]]" = _LRUCache(
    maxsize=0, max_weight=_SEGMENT_MEMO_MAX_BYTES, weigh=_segment_rows_weight
)


def _segment_key(path: Path) -> str | None:
    """A stat fingerprint of *path* as the cache key, or ``None`` when it cannot be read."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return f"{path}\x00{st.st_size}\x00{st.st_mtime_ns}\x00{st.st_ino}\x00{st.st_dev}"


def _parse_segment(path: Path) -> Iterator[_SegmentRow]:
    """Yield ``(row_identity, content, lowered role)`` for each searchable row of one segment.

    Nothing role- or segment-order dependent happens here, so the result is a pure
    function of the file. A segment whose header is damaged, or is not a ``rotate``
    header, yields nothing.
    """
    from kiro_crew.dashboard.host_sandbox_refusal import is_refusal_row

    with open(path, "rb") as handle:
        # Bounded like the live file: a record past the cap is skipped, so
        # one oversized line cannot make search hold it in memory.
        records = bounded_records(
            handle, path, cap=_SEGMENT_RECORD_CAP, label="history_archive_text"
        )
        head = next(records, "")
        try:
            header = json.loads(head) if head.strip() else None
        except (ValueError, RecursionError):
            return
        if not isinstance(header, dict) or header.get("reason") != "rotate":
            return
        for line in records:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(row, dict) or "_type" in row or is_refusal_row(row):
                continue
            content = row.get("content")
            if isinstance(content, str) and content:
                yield row_identity(row, line), content, str(row.get("role", "")).lower()


def _segment_rows(path: Path) -> Iterator[_SegmentRow]:
    """:func:`_parse_segment`, from the memo when the segment's stat is unchanged.

    A miss streams the rows as they are parsed, so a caller that stops early still reads
    only as far as it needs. Rows are held for the memo only while their running cost
    fits the budget; once it is exceeded the accumulator is dropped, so an over-cap
    segment streams without ever holding its whole text and is not cached.
    """
    key = _segment_key(path)
    if key is not None:
        hit = _segment_memo.get(key)
        if hit is not None:
            yield from hit
            return
    collected: list[_SegmentRow] | None = [] if key is not None else None
    running = _SEGMENT_ENTRY_OVERHEAD
    for row in _parse_segment(path):
        if collected is not None:
            identity, text, role = row
            running += (
                identity.__sizeof__()
                + text.__sizeof__()
                + role.__sizeof__()
                + _SEGMENT_ROW_OVERHEAD
            )
            if running > _SEGMENT_MEMO_MAX_BYTES:
                collected = None  # too big to cache: stop holding rows, keep yielding
            else:
                collected.append(row)
        yield row
    # Store only when the stat is unchanged after the read (the segment did not change
    # under us) and rows survived the budget; the cache weighs the value and evicts.
    if key is not None and collected and _segment_key(path) == key:
        _segment_memo[key] = tuple(collected)


def iter_rotated_texts(
    base_dir: Path, key: str, *, roles: AbstractSet[str] | None = None
) -> Iterator[tuple[str | bytes, str]]:
    """Yield ``(row_identity, content)`` for *key*'s ``rotate`` segments' rows, oldest first.

    With *roles*, a row whose ``role`` is not in it is skipped, as
    ``_iter_message_texts`` skips it in the live file.

    The same rows ``read_rotated_messages`` serves: other archive reasons hold
    text the product discarded (a rewind, a regenerate), so they stay out.
    Streams each segment through :func:`~kiro_crew.jsonl_util.bounded_records`
    rather than parsing the archive into rows, so a search pass over many chats
    pins no parsed transcript and a record past the cap is skipped. A damaged
    header or row is skipped, as the live file's are; a segment that cannot be opened raises
    ``OSError``, which search reads as "could not read" and does not cache.

    A row whose :func:`row_identity` an earlier segment held is skipped: a crash
    between a rotation's archive write and its live rewrite leaves those rows in
    the live file, and the next rotation archives them again. Rows within one
    segment are never matched against each other; ``read_rotated_messages``
    keeps those too.
    """
    earlier: set[str | bytes] = set()
    for path in rotated_segment_paths(base_dir, key):
        this_segment: set[str | bytes] = set()
        for identity, content, role in _segment_rows(path):
            if roles is not None and role not in roles:
                continue
            this_segment.add(identity)
            if identity not in earlier:
                yield identity, content
        earlier |= this_segment


def remove_expired_segments(
    sessions_dir: Path, expired: Mapping[str, Sequence[Path]], cutoff: float
) -> int:
    """Delete *expired* segments, one chat at a time under that chat's lock.

    *expired* maps a transcript stem to its segments older than *cutoff*. For
    each stem, under ``_locked(stem)`` (the lock ``index_session`` and
    ``chunk_session`` hold from stat to sync), the chat's search index rows,
    semantic chunk rows and history search cache (``chat_search_cache``, with
    every cache whose tab chain reads the chat) are dropped FIRST, under every
    spelling the chat's caches know it by (as ``delete_session`` drops them),
    and the segments still older than *cutoff* are unlinked only once all three
    drops succeeded. A drop that fails keeps the segments, so the next sweep
    retries the whole purge; unlinking first would leave nothing to retry from while the text
    stays indexed. An indexer that already read a segment syncs before the
    purge, never after it, and a row it wrote is dropped.

    The caller must hold no transcript lock: this takes one per chat in turn,
    and a caller holding another could deadlock against a writer that takes
    both. A chat whose lock times out keeps its segments for the next sweep.

    Returns how many segments were removed.

    shortcut: a long-lived second process keeps its own warm fold memo of a
    purged chat until its next write to that chat.
    """
    from kiro_crew import chat_search_cache
    from kiro_crew.history import ConversationLog, HistoryLockTimeout
    from kiro_crew.history_index import INDEX_FILENAME, SessionSearchIndex
    from kiro_crew.history_vectors_index import vector_store_for

    removed = 0
    log = ConversationLog(sessions_dir)
    db_path = sessions_dir / ".index" / INDEX_FILENAME
    # Opening an index that is not there would create it.
    index = SessionSearchIndex(db_path) if db_path.exists() else None
    vectors = vector_store_for(sessions_dir)
    try:
        for stem, paths in sorted(expired.items()):
            if not stem:
                # Not a segment of any chat: no derived row names it.
                removed += _unlink_all(_still_older(paths, cutoff))
                continue
            try:
                with log._locked(stem):
                    due = _still_older(paths, cutoff)
                    if not due:
                        continue
                    names = sorted(set(log._cache_key_identities(stem)) | {stem})
                    if not vectors.drop(names):
                        _LOGGER.warning("Expired archive of %s kept: chunk rows not dropped", stem)
                        continue
                    if index is not None and not index.drop(names):
                        _LOGGER.warning("Expired archive of %s kept: index row not dropped", stem)
                        continue
                    # A cache built before a rotation still holds the rows the
                    # rotation moved into these segments.
                    if not chat_search_cache.drop(sessions_dir, names):
                        _LOGGER.warning(
                            "Expired archive of %s kept: search cache not dropped", stem
                        )
                        continue
                    removed += _unlink_all(due)
                    log._invalidate_cache(stem)
            except HistoryLockTimeout:
                _LOGGER.info("Expired archive of %s kept until the next sweep: chat busy", stem)
    finally:
        vectors.close()
        if index is not None:
            index.close()
    return removed


def _still_older(paths: Sequence[Path], cutoff: float) -> list[Path]:
    """The *paths* that still exist and are still older than *cutoff*."""
    due = []
    for path in paths:
        try:
            if path.stat().st_mtime < cutoff:
                due.append(path)
        except OSError:
            pass
    return due


def _unlink_all(paths: Sequence[Path]) -> int:
    """Unlink each of *paths*; return how many went."""
    gone = 0
    for path in paths:
        try:
            path.unlink()
            gone += 1
        except OSError:
            pass
    return gone
