"""A transcript's newest rows, continued into the rows size rotation archived.

A rotation leaves only a chat's newest rows in its live file, so a reader that
wants the newest N of some kind can run out there while older ones sit in the
``rotate`` segments. :func:`newest_first` hands a reader the live rows and then
the archived ones, newest first, and reads a segment from its end only as far as
the reader goes: a long archive is not parsed for a few dozen rows.

A segment is read that way only while the chat's record of its archived rows
vouches that no row sits in two files (``history_archive_text.rotated_row_count``).
Without that the full reader, which drops such copies, answers.

An archive that cannot be read ends the rows early. That is logged, and
:func:`newest_first` and :func:`recent` say whether their rows are whole.
"""

from __future__ import annotations

import json
import logging
import mmap
import os
import time
from collections.abc import Callable, Iterator
from collections.abc import Set as AbstractSet
from itertools import islice
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from kiro_crew.context_assembly.replay import is_steered_wake
from kiro_crew.history_archive_rows import _row_offsets
from kiro_crew.history_archive_text import (
    lost_segment_paths,
    oldest_first,
    recorded_rows,
    recorded_segments,
    rotated_row_count,
    rotated_segment_paths,
)
from kiro_crew.history_files import archive_segment_stem, damaged_segment_header
from kiro_crew.history_projection import drop_persisted_tail_prefix
from kiro_crew.jsonl_util import UnreadableRecord
from kiro_crew.transcript_count import message_row
from kiro_crew.warm_task_brief_contract import is_warm_task_brief_message

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog

_HISTORY_LOGGER = logging.getLogger("kiro_crew.history")

T = TypeVar("T")

#: Reads tried while the live file keeps changing under them, before the full reader.
_ATTEMPTS = 3

#: How much of a segment is counted for its lines at a time.
_COUNT_BYTES = 1024 * 1024

#: How every writer starts a message row.
_ROLE_FIRST = b'{"role": "'

#: The roles :func:`recent_cited` answers.
_CITED_ROLES = frozenset({"user", "assistant"})

#: How long an archive folder must have been unchanged for its listing to be kept.
_SETTLED_NS = 2_000_000_000

#: The last archive folder listed: its mtime then, and the stems it held segments of.
_OWNERS: dict[Path, tuple[int, frozenset[str]]] = {}


#: The chats :func:`unclear_archive` already logged.
_UNCLEAR_LOGGED: set[str] = set()


class ArchivedRowsUnreadable(OSError):
    """The archive could not complete a read; ``rows`` holds what was read before it."""

    def __init__(self, key: str, rows: list[dict]) -> None:
        super().__init__(f"archived rows of {key} could not be read")
        self.rows = rows


class _ReadAgain(Exception):
    """What was read so far does not stand: read again from the newest row."""


def _whole_row(raw: bytes) -> bool:
    """Whether *raw* has the shape every writer leaves: its role first, a timestamp, closed."""
    return raw.startswith(_ROLE_FIRST) and raw.endswith(b"}") and b'"ts": "2' in raw


def other_role(raw: bytes, roles: AbstractSet[str]) -> bool:
    """Whether the line *raw* is surely a row of a role not in *roles*, without parsing it.

    Only a whole row in the shape every writer leaves is told apart; any other line
    answers ``False``, for the parser to judge.
    """
    if not _whole_row(raw):
        return False
    start = len(_ROLE_FIRST)
    end = raw.find(b'"', start, start + 64)
    return end > start and raw[start:end].decode("utf-8", "replace") not in roles


def _check_whole(view: mmap.mmap, start: int, header: dict, path: Path, recorded: int) -> None:
    """Raise ``OSError`` when the rows of *view*, from *start*, are fewer than were written.

    That is what *header* counts, or the *recorded* rows when those are more. A blank line
    is no row. It tells that rows are missing, not that one was edited.
    """
    count = header.get("count")
    written = max(count if isinstance(count, int) else 0, recorded)
    # Every writer starts a row at the start of its line, so this counts them all in a whole
    # segment; one it finds too few in is counted line by line.
    slices = range(start - 1, len(view), _COUNT_BYTES)
    if sum(view[at : at + _COUNT_BYTES + 1].count(b"\n{") for at in slices) >= written:
        return
    rows = 0
    while start < len(view):
        end = view.find(b"\n", start) + 1 or len(view)
        rows += bool(view[start:end].strip())
        start = end
    if rows < written:
        raise OSError(f"rotated segment {path.name} is shorter than it was written")


def segment_rows_newest_first(
    path: Path,
    skip: Callable[[bytes], bool] | None = None,
    *,
    whole: bool = False,
    recorded: int = 0,
) -> Iterator[dict]:
    """The message rows of the ``rotate`` segment *path*, last first; none for another reason.

    A line *skip* answers true for is passed over unparsed. Raises ``OSError`` for
    any other row, or a header, the full reader would call damaged. With *whole*, also
    before the first row of a segment that is empty or holds fewer lines than its header
    counts, or than the *recorded* rows.
    """
    with open(path, "rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        if size == 0:
            if whole:
                raise OSError(f"rotated segment {path.name} is empty")
            return
        with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as view:
            newline = view.find(b"\n")
            start = size if newline < 0 else newline + 1
            header = _parsed(view[:start], path)
            if damaged_segment_header(header):
                raise OSError(f"rotated segment {path.name} has no header")
            if header.get("reason") != "rotate":
                return
            if whole:
                _check_whole(view, start, header, path, recorded)
            end = size
            while end > start:
                newline = view.rfind(b"\n", start, end)
                # Windows ends a line with ``\r\n``.
                raw = view[max(newline + 1, start) : end].removesuffix(b"\r")
                end = max(newline, start)
                if raw.strip() and not (skip is not None and skip(raw)):
                    row = _parsed(raw, path)
                    if "_type" not in row:
                        yield row


def _row_of(raw: bytes) -> dict | None:
    return message_row(raw.decode("utf-8", "replace"))


def _rotate_header(path: Path) -> dict | None:
    """The header of the ``rotate`` segment *path*; ``None`` for another reason, or one gone.

    Raises ``OSError`` for one that cannot be read, has a damaged header, or does not
    end with a whole line: its rows are not known to be gone.
    """
    try:
        handle = open(path, "rb")
    except FileNotFoundError:
        return None
    with handle:
        first = handle.readline()
        if not first:
            raise OSError(f"rotated segment {path.name} is empty")
        header = _parsed(first, path)
        if damaged_segment_header(header):
            raise OSError(f"rotated segment {path.name} has no header")
        if header.get("reason") != "rotate":
            return None
        handle.seek(-1, os.SEEK_END)
        # A writer ends every row, so a file that does not is cut short.
        if handle.read(1) != b"\n":
            raise OSError(f"rotated segment {path.name} ends inside a row")
    return header


def _rows_at(path: Path, starts: Any, ends: Any, picked: Any) -> Iterator[dict | None]:
    """The rows *picked* from segment *path* by its row offsets; ``None`` for a damaged line."""
    with open(path, "rb") as handle:
        for i in picked:
            handle.seek(starts[i])
            yield _row_of(handle.read(ends[i] - starts[i]))


def _line_offsets(path: Path) -> tuple[list[int], list[int]]:
    """``(starts, ends)`` of every line after the header of *path* that is not blank.

    For a damaged segment: the page reader's index refuses one with a torn control line.
    """
    starts: list[int] = []
    ends: list[int] = []
    with open(path, "rb") as handle:
        at = len(handle.readline())
        for raw in handle:
            if raw.strip():
                starts.append(at)
                ends.append(at + len(raw))
            at += len(raw)
    return starts, ends


def _committed(base: Path, stem: str, meta: dict) -> list[Path]:
    """*stem*'s segments whose rows left the live file, oldest first.

    ``archived_through`` is written with the live file that drops the rows, so a newer
    segment is from a rotation killed before that write. ``archive_skip`` names such
    segments once a later rotation has passed them.
    """
    segments = rotated_segment_paths(base, stem)
    through = meta.get("archived_through")
    if isinstance(through, str) and segments:
        end = segments[0].parent / through
        order = oldest_first({*segments, end}, stem)
        present = set(segments)
        segments = [p for p in order[: order.index(end) + 1] if p in present]
    skip = meta.get("archive_skip")
    if isinstance(skip, list):
        segments = [p for p in segments if p.name not in skip]
    return segments


def newest_archived(
    log: ConversationLog, key: str, count: int, meta: dict
) -> tuple[int, Callable[..., Iterator[dict]]]:
    """``(found, rows)``: the newest *count* archived rows of *key*; ``rows(skip)`` reads them, oldest first,
    from the one after the first *skip*.

    For the rows a rotation moved out before consolidation read them, by the live file's
    metadata *meta*. *found* is less than *count* when the archive holds fewer. Rows are
    read one at a time through the page reader's offset index (``history_archive_rows``).
    Raises ``OSError`` when a segment cannot be read. BLOCKING; the caller holds the
    chat's lock.
    """
    parts: list[tuple[Path, Any, Any, Any]] = []
    need = count
    for path in reversed(_committed(log._dir, log._path(key).stem, meta)):
        if need <= 0:
            break
        header = _rotate_header(path)
        if header is None:
            continue
        damaged = header.get("damaged")
        offsets = _line_offsets(path) if damaged else _row_offsets(path)
        if offsets is None:
            raise OSError(f"rotated segment {path.name} cannot be read")
        starts, ends = offsets
        recorded = header.get("count")
        if isinstance(recorded, int) and len(starts) < recorded:
            # The count includes control records, which have no row offset: count lines.
            next(segment_rows_newest_first(path, lambda _raw: True, whole=True), None)
        picked: Any = range(len(starts))
        # Only a segment a rotation flagged is parsed to be counted.
        if damaged:
            rows_found = _rows_at(path, starts, ends, picked)
            picked = [i for i, row in enumerate(rows_found) if row and "_type" not in row]
        picked = picked[max(0, len(picked) - need) :]
        parts.append((path, starts, ends, picked))
        need -= len(picked)

    def rows(skip: int = 0) -> Iterator[dict]:
        for path, starts, ends, picked in reversed(parts):
            passed = min(skip, len(picked))
            skip -= passed
            for row in _rows_at(path, starts, ends, picked[passed:]):
                if row is None:
                    raise OSError(f"rotated segment {path.name} holds a row that cannot be read")
                yield row

    return count - need, rows


def _check_archive(log: ConversationLog, key: str, recorded: dict[str, int], clear: bool) -> None:
    """Raise ``OSError`` when a segment of *key* is gone, or shorter than it was.

    For the rows a full read parsed, which come with no word of either. *recorded* is
    what the record counted before that read; *clear* as ``clear_gone`` of :func:`newest_first`.
    """
    stem = log._path(key).stem
    if lost_segment_paths(log._dir, stem, unless_clear=clear):
        raise OSError(f"an archive segment of {key} is missing")
    for path in rotated_segment_paths(log._dir, stem):
        rows = segment_rows_newest_first(
            path, lambda _raw: True, whole=True, recorded=recorded.get(path.name, 0)
        )
        next(rows, None)


def _parsed(raw: bytes, path: Path) -> dict:
    try:
        row = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise OSError(f"rotated segment {path.name} holds an unparseable line") from exc
    if not isinstance(row, dict):
        raise OSError(f"rotated segment {path.name} holds a line that is not an object")
    return row


def _live_newest_first(
    log: ConversationLog, key: str, stamp: Any, paged: dict[str, Any], unpaged: set[str]
) -> Iterator[dict]:
    """*key*'s live rows, newest first, a page at a time when the cache cannot hold them.

    A paged read is noted in *paged* with *stamp*: its pages are only right while
    the file stays as it was, which the caller checks when it is done. A file with a
    record the pages cannot frame goes to the full reader, which has its own answer for
    one. Found partway, it is noted in *unpaged* and the read starts over, so no row
    already given is given again.
    """
    reads = log._read_projection
    if key not in unpaged and reads._too_big_to_cache(key, chained=False):
        try:
            index = reads._row_index(key)
        except (UnreadableRecord, ValueError, OSError):
            index = None
        if index is not None:
            paged[key] = stamp
            try:
                yield from reads._pages_newest_first([(key, index)])
            except (UnreadableRecord, OSError) as exc:
                unpaged.add(key)
                raise _ReadAgain from exc
            return
    yield from reversed(log._read_messages(key))


def _archived_newest_first(
    log: ConversationLog,
    key: str,
    stamp: Any,
    skip: Callable[[bytes], bool] | None,
    all_recorded: bool,
    clear_gone: bool,
) -> Iterator[dict]:
    """*key*'s archived rows after its live ones, read while the live file was at *stamp*.

    With *all_recorded*, a segment that is gone or shorter than it was raises
    ``OSError`` when the read gets to its place: the newer ones still answer.
    """
    live = log._path(key)
    segments = rotated_segment_paths(log._dir, live.stem)
    # After the listing: a segment retention has removed by then has its note. Before the
    # full read below, which records what it finds.
    recorded, lost = (
        recorded_segments(log._dir, live.stem, unless_clear=clear_gone)
        if all_recorded
        else ({}, [])
    )
    segments = oldest_first({*segments, *lost}, live.stem) if lost else segments
    if not segments:
        return
    reads = log._read_projection
    vouched = rotated_row_count(log._dir, live.stem, live) is not None
    copies = 0
    rows: list[dict] = []
    if not vouched:
        kept, rows, deduped = reads.live_and_rotated(key)
        copies = len(kept) - len(deduped)
        vouched = rotated_row_count(log._dir, live.stem, live) is not None
        if vouched:
            # The full read recorded the archive, once. From here it is streamed,
            # and its rows are let go rather than kept for a page that may not come.
            rows = []
            reads._rotated_cache.pop(key, None)
    if reads._file_stamp(live) != stamp:
        raise _ReadAgain
    if vouched:
        for path in reversed(segments):
            if path in lost:
                raise OSError(f"rotated segment {path.name} is missing")
            yield from segment_rows_newest_first(
                path, skip, whole=all_recorded, recorded=recorded.get(path.name, 0)
            )
    else:
        if all_recorded:
            _check_archive(log, key, recorded, clear_gone)
        yield from reversed(rows[: len(rows) - copies])


def newest_first(
    log: ConversationLog,
    key: str,
    consume: Callable[[Iterator[dict]], Any],
    *,
    chained: bool = False,
    skip: Callable[[bytes], bool] | None = None,
    pass_live: int = 0,
    all_recorded: bool = False,
    clear_gone: bool = False,
) -> tuple[Any, bool]:
    """``consume`` over *key*'s live rows, then its archived ones, newest first. BLOCKING.

    Also returns whether the rows it was given are whole: ``False`` when an
    archive could not be read, and the rows then stop where it broke, so none is
    skipped over. *chained* reads every file of the tab, each before its own
    archive. A key with no live file yields nothing: the live line is what says
    whether the archived rows may be read. *skip* is asked about each archived line
    before it is parsed, and one it answers true for may be left out: a reader that
    wants few kinds of row pays little for the others. The newest *pass_live* live
    rows are not given; an archived row never counts toward them. With *all_recorded*,
    a segment that is gone or shorter than it was is one that cannot be read; with
    *clear_gone*, not one that retention noted as clear before it removed it. *consume* may run more than once, so it must not have side effects.
    """
    reads = log._read_projection
    whole = True
    passing = 0
    paged: dict[str, Any] = {}
    unpaged: set[str] = set()

    def live_rows(given: Iterator[dict]) -> Iterator[dict]:
        nonlocal passing
        for row in given:
            if passing > 0:
                passing -= 1
            else:
                yield row

    def rows() -> Iterator[dict]:
        nonlocal whole
        for member in reversed(reads._chain_keys(key) if chained else [key]):
            stamp = reads._file_stamp(log._path(member))
            if stamp is None:
                continue
            yield from live_rows(_live_newest_first(log, member, stamp, paged, unpaged))
            try:
                yield from _archived_newest_first(
                    log, member, stamp, skip, all_recorded, clear_gone
                )
            except OSError:
                _HISTORY_LOGGER.warning(
                    "archived rows of %s could not be read; its newest rows are incomplete",
                    member,
                    exc_info=True,
                )
                whole = False
                return

    for _attempt in range(_ATTEMPTS):
        whole = True
        passing = pass_live
        paged.clear()
        try:
            result = consume(rows())
        except (_ReadAgain, ValueError):
            # ``ValueError``: a page of a file rewritten under the read.
            continue
        if all(reads._file_stamp(log._path(k)) == stamp for k, stamp in paged.items()):
            return result, whole

    # A file written to on every try: its rows and its archive's as two snapshots,
    # joined by the reader that drops the rows both hold.
    def settled() -> Iterator[dict]:
        nonlocal whole
        for member in reversed(reads._chain_keys(key) if chained else [key]):
            live = log._read_messages(member)
            yield from live_rows(reversed(live))
            if not log.has_log(member):
                continue
            stem = log._path(member).stem
            recorded = recorded_rows(log._dir, stem) if all_recorded else {}
            try:
                archived = reads.read_rotated_messages(member)
                if all_recorded:
                    _check_archive(log, member, recorded, clear_gone)
            except OSError:
                _HISTORY_LOGGER.warning("archived rows of %s could not be read", member)
                whole = False
                return
            copies = len(live) - len(drop_persisted_tail_prefix(archived, live))
            yield from reversed(archived[: len(archived) - copies])

    whole = True
    passing = pass_live
    return consume(settled()), whole


def forget_parsed_rows(log: ConversationLog) -> None:
    """Drop the parsed rows *log* keeps, live and archived, for a caller done with it.

    A log is a reference cycle, so dropping it frees them only at a generation-2
    collection. A log built for one read calls this once it has its answer.
    """
    log._msg_cache.clear()
    archived = getattr(log._read_projection, "_rotated_cache", None)
    if archived is not None:
        archived.clear()


def _archive_owners(adir: Path) -> frozenset[str]:
    """The case-normalized stems that own a segment in *adir*, listed again when it changed.

    Adding or removing a segment moves the folder's mtime, so one stat answers for
    an unchanged folder. A folder changed moments ago is not remembered: a second
    change could fall inside one tick of its clock. Nor is any on Windows, where a
    folder's mtime may lag. Raises ``OSError`` when it cannot be listed.
    """
    try:
        changed = os.stat(adir).st_mtime_ns
    except FileNotFoundError:
        return frozenset()
    known = _OWNERS.get(adir)
    if known is not None and known[0] == changed:
        return known[1]
    stems = {archive_segment_stem(name) for name in os.listdir(adir)}
    owners = frozenset(os.path.normcase(stem) for stem in stems if stem)
    if os.name == "posix" and time.time_ns() - changed > _SETTLED_NS:
        _OWNERS.clear()
        _OWNERS[adir] = (changed, owners)
    return owners


def has_archive(log: ConversationLog, key: str, *, chained: bool = False) -> bool:
    """Whether *key* (*chained*: any file of its tab) has archive segments. BLOCKING.

    ``True`` when the archive cannot be listed: the read that follows reports it.
    """
    return _any_archived(log, _stems(log, key, chained))


def lost_archive(
    log: ConversationLog, key: str, *, chained: bool = False, unless_clear: bool = False
) -> bool:
    """Whether *key* (*chained*: any file of its tab) had a segment that is gone. BLOCKING.

    *unless_clear* as in ``history_archive_text.lost_segment_paths``.
    """
    return any(
        lost_segment_paths(log._dir, stem, unless_clear=unless_clear)
        for stem in _stems(log, key, chained)
    )


def unclear_archive(log: ConversationLog, key: str) -> bool:
    """Whether *key* had a segment that is gone and not noted as clear. BLOCKING.

    Logged once per chat.
    """
    if not lost_archive(log, key, unless_clear=True):
        return False
    if key not in _UNCLEAR_LOGGED:
        _UNCLEAR_LOGGED.add(key)
        _HISTORY_LOGGER.info("%s is taken as sensitive: an archived part of it is gone", key)
    return True


def _stems(log: ConversationLog, key: str, chained: bool) -> list[str]:
    """The case-normalized file stems of *key* (*chained*: of every file of its tab)."""
    from kiro_crew import history as facade

    keys = log._read_projection._chain_keys(key) if chained else [key]
    # Only a key with a legacy name needs ``_path``, which stats the file.
    return [
        os.path.normcase(facade._safe_key(k) if facade.legacy_key(k) is None else log._path(k).stem)
        for k in keys
    ]


def _any_archived(log: ConversationLog, stems: list[str]) -> bool:
    """Whether one of *stems* owns a segment; ``True`` when the archive cannot be listed."""
    from kiro_crew import history as facade

    if not stems:
        return False
    try:
        return not _archive_owners(facade._archive_dir(log._dir)).isdisjoint(stems)
    except OSError:
        return True


def live_or_archived(
    log: ConversationLog,
    key: str,
    live: Callable[[], T],
    archived: Callable[[], T],
    *,
    chained: bool = False,
) -> T:
    """``live()`` for a chat with no archive, else ``archived()``. BLOCKING.

    The archive is looked for again after ``live()``: a first rotation during that read
    may have moved rows it then lacks, and a rotation writes its segment before it
    takes a row out of the live file, so no segment afterwards means no row is missing.
    """
    stems = _stems(log, key, chained)
    if not _any_archived(log, stems):
        rows = live()
        if not _any_archived(log, stems):
            return rows
    return archived()


def read_newest_first(
    log: ConversationLog,
    key: str,
    consume: Callable[[Iterator[dict]], Any],
    *,
    chained: bool = False,
    skip: Callable[[bytes], bool] | None = None,
) -> Any:
    """``ConversationLog.read_newest_first``, each file's archived rows after its own. BLOCKING.

    See :func:`newest_first`. A chat with no archive takes the live read as it is.
    """
    return live_or_archived(
        log,
        key,
        lambda: log.read_newest_first(key, consume, chained=chained),
        lambda: newest_first(log, key, consume, chained=chained, skip=skip)[0],
        chained=chained,
    )


def after_newest(
    count: int, skip: Callable[[bytes], bool]
) -> tuple[Callable[[Iterator[dict]], Iterator[dict]], Callable[[bytes], bool]]:
    """``(beyond, skip)`` for a :func:`newest_first` reader that passes the newest *count* rows by.

    Those count whatever their role, so the returned skip passes no line over until
    ``beyond`` has been given them all. From there on it is *skip*.
    """
    given = 0

    def beyond(rows: Iterator[dict]) -> Iterator[dict]:
        nonlocal given
        given = 0  # a reader may start over
        for row in rows:
            given += 1
            if given > count:
                yield row

    return beyond, lambda raw: given >= count and skip(raw)


def recent_cited(
    log: ConversationLog, key: str, max_messages: int, exclude_last_n: int
) -> list[dict]:
    """The newest user and assistant rows of *key* that name their source, oldest first. BLOCKING.

    The rows ``recent_with_provenance`` cites. A save's rotation can leave only a
    turn's tool rows in the live file, so the archive completes them.
    """
    if max_messages <= 0:
        return []

    def uncited(raw: bytes) -> bool:
        return other_role(raw, _CITED_ROLES) or (_whole_row(raw) and b'"source_thread"' not in raw)

    beyond, skip = after_newest(exclude_last_n, uncited)

    def newest(rows: Iterator[dict]) -> list[dict]:
        cited = (
            row
            for row in beyond(rows)
            if row.get("source_thread")
            and row.get("role") in _CITED_ROLES
            and not is_warm_task_brief_message(row)
        )
        return list(islice(cited, max_messages))[::-1]

    return read_newest_first(log, key, newest, skip=skip)


def recent(
    log: ConversationLog,
    key: str,
    max_messages: int,
    roles: AbstractSet[str] | None,
    exclude_last_n: int,
    *,
    all_recorded: bool = False,
) -> tuple[list[dict], bool]:
    """``TranscriptReadProjection.recent``, completed from the archive when it falls short.

    Also returns whether the rows are whole, as :func:`newest_first` does. The
    live read answers alone when it fills *max_messages* or nothing was archived.
    With *all_recorded*, a segment the read gets to that is gone or shorter than it was
    ends it too, but not one that retention noted as clear before it removed it.
    """
    rows = log._read_projection.recent(key, max_messages, roles, exclude_last_n=exclude_last_n)
    if max_messages <= 0 or len(rows) >= max_messages:
        return rows, True
    if not has_archive(log, key):
        if not (all_recorded and lost_archive(log, key, unless_clear=True)):
            return rows, True

    wanted = roles or frozenset()
    beyond, skip = after_newest(
        exclude_last_n, lambda raw: bool(wanted) and other_role(raw, wanted)
    )

    def newest(found: Iterator[dict]) -> list[dict]:
        kept = (
            {"role": row.get("role"), "content": row.get("content", "")}
            for row in beyond(found)
            if not is_warm_task_brief_message(row)
            and (not roles or (row.get("role") in roles and not is_steered_wake(row)))
        )
        return list(islice(kept, max_messages))[::-1]

    return newest_first(
        log, key, newest, skip=skip, all_recorded=all_recorded, clear_gone=all_recorded
    )


__all__ = [
    "ArchivedRowsUnreadable",
    "after_newest",
    "has_archive",
    "live_or_archived",
    "newest_first",
    "other_role",
    "read_newest_first",
    "recent",
    "recent_cited",
]
