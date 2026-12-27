"""The rows a message search reads of a large chat, kept in memory between queries.

``GET /api/sessions/search/messages`` reads every chat its query ranks. A small
chat's parsed transcript stays in the message cache; one past that cache's budget
does not fit there. Most of such a transcript is tool output, which this search never
reads, so what it does read is kept here: the user and assistant rows' text, role,
time and id, each at its index in the paging corpus.

Kept rows answer only while every file they came from is the same: the live files'
stamps (``_file_stamp``: times, size, inode) and write generations, and the name,
size, times and inode of each archive segment. A write to the chat's own file changes that, and
then every byte older than its newest ``VERIFY_ROWS`` lines is hashed again
(``chat_search_cache.read_span``): the same bytes hold the same rows, so only the
lines after them are parsed. Any difference, an edit to an old row included, reads the
whole chat again. The text is kept as written and redacted per search, so a change of
redaction rules needs nothing here.

The rows are bounded like the message cache: ``_TRANSCRIPT_CACHE_MAX_BYTES`` for all
chats together, and dropped when unread for ``_TRANSCRIPT_CACHE_IDLE_TTL``. A chat
without kept rows is read from its file.

Rows are dropped in few places, by what happens to the file and not by who does it. A
write that leaves the chat private or closed drops them in :func:`written`. A delete, a move
to the trash, an expired archive and a rewrite with other rows each call :func:`forget`
where they are done. A read that was under way then may store the old rows after that, so
each store is followed by a second look (:meth:`SearchedRows.read`). An open tab turns
private in memory before its file says so: until that save its rows stay, but no search
reads them and none are stored.
An incognito or temporary chat's rows are never kept, by its file or by its open tab, nor
are those of a chat whose metadata cannot be read.
"""

from __future__ import annotations

import io
import json
import os
import sys
from bisect import bisect_left
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from kiro_crew.atomic_write import on_event_loop
from kiro_crew.history_archive_text import rotated_segment_paths
from kiro_crew.history_cache import (
    _TRANSCRIPT_CACHE_IDLE_TTL,
    _TRANSCRIPT_CACHE_MAX_BYTES,
    _LRUCache,
)
from kiro_crew.history_derivation import (
    TRANSCRIPT_HEADER_MAX_BYTES,
    is_incognito_transcript,
    memory_mode_from_header_line,
)
from kiro_crew.history_files import transcript_lock_stems
from kiro_crew.history_projection import _iter_splitlines
from kiro_crew.transcript_count import message_row

if TYPE_CHECKING:
    from kiro_crew.chat_search_cache import Span
    from kiro_crew.history import ConversationLog

#: The roles a message search lists (``message_search.ROLE_FILTERS``).
_ROLES = frozenset({"user", "assistant"})
#: Bytes one kept row costs besides its strings: its dicts and index.
_ROW_BYTES = 800
#: Bytes one file signature costs: a live file's or an archive segment's.
_FILE_BYTES = 300


class IndexedRows(NamedTuple):
    """Searched rows, and each one's index in the paging corpus."""

    indexes: list[int]
    rows: list[dict[str, Any]]


class _Older(NamedTuple):
    """The part of a chat's last file that later writes are expected to leave alone."""

    span: Span
    #: How many rows of the corpus come before the end of ``span``.
    rows: int


class _Kept(NamedTuple):
    files: tuple
    found: IndexedRows
    weight: int
    older: _Older | None


_kept: _LRUCache[_Kept] = _LRUCache(
    idle_ttl=_TRANSCRIPT_CACHE_IDLE_TTL,
    max_weight=_TRANSCRIPT_CACHE_MAX_BYTES,
    weigh=lambda kept: kept.weight,
)


def _files(log: ConversationLog, chain: list[str]) -> tuple:
    """What every file of *chain*'s corpus is now. ``OSError`` when one cannot be read."""
    out: list[tuple] = []
    for key in chain:
        path = log._path(key)
        segments = []
        for segment in rotated_segment_paths(log._dir, path.stem):
            st = segment.stat()
            segments.append((segment.name, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino))
        stamp = log._read_projection._file_stamp(path)
        out.append((path.stem, tuple(segments), stamp, log._cache_gen(key)))
    return tuple(out)


def _searched(messages: list[dict], start: int = 0) -> IndexedRows:
    """The rows of *messages* a message search can list, with the fields it reads.
    *start* is the corpus index of the first message."""
    found = IndexedRows([], [])
    for index, msg in enumerate(messages, start):
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if msg.get("role") not in _ROLES or not isinstance(content, str) or not content:
            continue
        row = {"role": msg["role"], "content": content}
        # The search reads only a string ``ts``.
        if isinstance(msg.get("ts"), str):
            row["ts"] = msg["ts"]
        meta = msg.get("meta")
        if isinstance(meta, dict) and isinstance(meta.get("mid"), str):
            row["meta"] = {"mid": meta["mid"]}
        found.indexes.append(index)
        found.rows.append(row)
    return found


def _parsed(raw: bytes) -> list[dict]:
    """The message rows of *raw*, decoded and split as a full read does."""
    lines = _iter_splitlines(io.TextIOWrapper(io.BytesIO(raw), "utf-8", errors="replace"))
    return [row for row in map(message_row, lines) if row is not None]


def _after(path: Path, length: int) -> bytes:
    """The bytes of *path* past the first *length* bytes of its rows."""
    from kiro_crew.chat_search_cache import rows_start

    with open(path, "rb") as handle:
        handle.seek((rows_start(handle) or 0) + length)
        return handle.read()


def _older_of(path: Path, messages: list[dict]) -> _Older | None:
    """:class:`_Older` of the file whose corpus was just read as *messages*, or None
    when the file's newest lines are not the corpus' newest rows."""
    from kiro_crew.chat_search_cache import read_span

    hashed, _ = read_span(path, 0, None, last=True)
    if hashed is None:
        return None
    newest = _parsed(_after(path, hashed.span.length))
    rows = len(messages) - len(newest)
    return _Older(hashed.span, rows) if rows >= 0 and messages[rows:] == newest else None


def _extended(path: Path, kept: _Kept) -> tuple[IndexedRows, _Older] | None:
    """*kept*'s rows with those written to *path* since, or None when an older byte
    of the file differs."""
    from kiro_crew.chat_search_cache import read_span

    if kept.older is None:
        return None
    was, start = kept.older
    if was.length == 0 and kept.files[-1][1]:
        # Every line of the file is new to the hash, and the full read drops the ones
        # its archive segments also hold, which the new lines alone do not show.
        return None
    hashed, same = read_span(path, 0, was, last=True)
    if hashed is None or not same or hashed.span.length < was.length:
        return None
    raw = _after(path, was.length)
    cut = hashed.span.length - was.length
    moved = _parsed(raw[:cut])
    newer = _searched(moved + _parsed(raw[cut:]), start)
    held = bisect_left(kept.found.indexes, start)
    found = IndexedRows(
        kept.found.indexes[:held] + newer.indexes, kept.found.rows[:held] + newer.rows
    )
    return found, _Older(hashed.span, start + len(moved))


class SearchedRows:
    """One message search's reads. Make one per request: it counts what the request used.

    A chat is kept only while it fits beside the chats this request already read.
    Without that, a query over more large chats than the budget holds would drop
    each one just before the next query reads it, and none would ever be reused.
    """

    def __init__(self, log: ConversationLog, private: Callable[[], Iterable[str]] = tuple) -> None:
        """*private* names the transcripts of the open chats that are private now: a chat
        turns private in memory before its file says so."""
        self._log = log
        self._private = private
        self._used = 0

    def read(self, key: str, chain: list[str]) -> IndexedRows:
        """*key*'s searched rows, *chain* being its tab chain. BLOCKING.

        Raises what ``read_messages_chained_full`` raises.
        """
        log = self._log
        slot = f"{os.path.abspath(log._dir)}\0{key}"
        # A chat that shrank since it was kept is the message cache's now.
        if not log._read_projection._too_big_to_cache(key, chained=True) or not _keepable(
            log, chain, self._private
        ):
            _kept.pop(slot)
            return _searched(log.read_messages_chained_full(key))
        try:
            files = _files(log, chain)
        except OSError:
            # A file went while it was looked at: the full read says what is left.
            return _searched(log.read_messages_chained_full(key))
        kept = _kept.get(slot)
        if kept is not None and kept.files == files:
            self._used += kept.weight
            return kept.found
        _kept.pop(slot)
        kept = self._read_again(key, chain, files, kept)
        if self._used + kept.weight <= _TRANSCRIPT_CACHE_MAX_BYTES:
            _kept[slot] = kept
            # Looked at after the store. Each event that must drop the rows first sets
            # what is looked at here (it writes the file, or marks it as leaving) and
            # then calls `forget`: so either `forget` sees these rows, or this sees the
            # event. A delete's `forget` comes before the file goes, so its mark, and
            # then the missing file, answer for the time between.
            if (
                not _keepable(log, chain, self._private)
                or _leaving(log, chain, files)
                or not self._unmoved(key, chain, files)
            ):
                _kept.pop(slot)
            elif _kept.get(slot) is kept:
                self._used += kept.weight
        return kept.found

    def _unmoved(self, key: str, chain: list[str], files: tuple) -> bool:
        """Whether no file of *key*'s chain moved since *files* was taken."""
        try:
            return (self._log.chained_keys(key) or [key]) == chain and (
                _files(self._log, chain) == files
            )
        except OSError:
            return False

    def _read_again(self, key: str, chain: list[str], files: tuple, stale: _Kept | None) -> _Kept:
        """*key*'s rows at *files*: from *stale* and the newest lines when only the last
        file of the chain was written since, else from the whole chat."""
        log = self._log
        path = log._path(chain[-1])
        if stale is not None and _parts_before_the_last_write(stale.files) == (
            _parts_before_the_last_write(files)
        ):
            with log._cache_fill_lock(chain[-1]):
                extended = _extended(path, stale)
                # Two opens of one file: a writer that does not take the lock may
                # have replaced it in between.
                if extended is not None and self._unmoved(key, chain, files):
                    found, older = extended
                    return _Kept(files, found, _weight(found, files), older)
        messages = log.read_messages_chained_full(key)
        found = _searched(messages)
        # Hashed only for a chat that is being written: one that is not costs no more
        # than its read.
        after = None if stale is None else _older_of(path, messages)
        return _Kept(files, found, _weight(found, files), after)


def _parts_before_the_last_write(files: tuple) -> tuple:
    """*files* without the stamp and generation of the last one."""
    return (*files[:-1], files[-1][:2])


def _stems(names: Iterable[str]) -> set[str]:
    """The file stems of *names*, in both spellings of a Slack chat."""
    return {stem for name in names for stem in transcript_lock_stems(name)}


def _keepable(log: ConversationLog, chain: list[str], private: Callable[[], Iterable[str]]) -> bool:
    """Whether the metadata of every transcript of *chain* reads, and none is private,
    there or among the open chats *private* names."""
    if not _stems(chain).isdisjoint(_stems(private())):
        return False
    for key in chain:
        metadata, readable = log._read_projection._read_metadata_status(key)
        if not readable or is_incognito_transcript(metadata.get("memory_mode")):
            return False
    return True


def _leaving(log: ConversationLog, chain: list[str], files: tuple) -> bool:
    """Whether a transcript of *chain*, read from *files*, is being deleted or moved to
    the trash. The trash marks a file by its stem, not by its chat's key."""
    from kiro_crew.chat_search_cache import store_for

    stems = [part[0] for part in files]
    return any(map(log.delete_in_flight, chain)) or store_for(log._dir).trashed(stems)


def _weight(found: IndexedRows, files: tuple) -> int:
    """About how many bytes *found* and its file signatures *files* hold."""
    signatures = sum(1 + len(part[1]) for part in files) * _FILE_BYTES
    return signatures + sum(
        _ROW_BYTES
        + sys.getsizeof(row["content"])
        + sys.getsizeof(row.get("ts", ""))
        + sys.getsizeof(row.get("meta", {}).get("mid", ""))
        for row in found.rows
    )


def forget(sessions_dir: Path, names: Iterable[str]) -> None:
    """Drop the kept rows of every chat that reads one of the transcripts *names*. No IO."""
    for slot in _slots_of(sessions_dir, names):
        _kept.pop(slot)


def _slots_of(sessions_dir: Path, names: Iterable[str]) -> list[str]:
    """The kept chats that read one of the transcripts *names*."""
    held = _kept.items()
    if not held:
        return []
    stems = _stems(names)
    prefix = f"{os.path.abspath(sessions_dir)}\0"
    return [
        slot
        for slot, kept in held
        if slot.startswith(prefix) and any(part[0] in stems for part in kept.files)
    ]


def written(log: ConversationLog, key: str) -> None:
    """Drop the kept rows of *key*, whose transcript was just written, unless its first
    line says that the chat is open and not private.

    ``ConversationLog._invalidate_cache`` calls this, and every write to a transcript that
    is there ends in that, so this is the one place where a chat that turned private or
    was closed loses its rows. Only the first line is read, only for a chat with kept
    rows, and never on the event loop, where the rows are dropped without a look."""
    if _slots_of(log._dir, [key]) and (on_event_loop() or not _open_and_shared(log._path(key))):
        forget(log._dir, [key])


def _open_and_shared(path: Path) -> bool:
    """Whether *path*'s first line reads as that of a chat neither private nor closed."""
    try:
        with open(path, "rb") as handle:
            line = handle.readline(TRANSCRIPT_HEADER_MAX_BYTES + 1)
    except OSError:
        return False
    if len(line) > TRANSCRIPT_HEADER_MAX_BYTES:
        return False
    if memory_mode_from_header_line(line) != "persistent":
        return False
    return not json.loads(line.decode("utf-8", "replace")).get("closed")


def clear() -> None:
    """Forget every kept row."""
    _kept.clear()


__all__ = ["IndexedRows", "SearchedRows", "clear", "forget", "written"]
