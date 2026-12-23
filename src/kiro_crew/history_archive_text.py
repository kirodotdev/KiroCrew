"""A transcript's size-rotated archive head, as search reads it and retention ends it.

Size rotation moves a transcript's oldest rows into ``sessions/archive/`` as
``reason="rotate"`` segments. The chat's own paging corpus reads them back
(``read_rotated_messages``), so session search reads them too: a word only the
moved rows hold still ranks its chat (:func:`iter_rotated_texts`).

Every search cache is keyed on the LIVE file, which rotation rewrites, so a
rotation already invalidates them. Two writers change a chat's archive text
without touching the live file, so each tells search to forget the chat
first: retention removing a segment (:func:`remove_expired_segments`), and the
same sweep putting back the staged segments of a chat delete that stopped
before the transcript went (:func:`finish_staged_archives`).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
from collections.abc import Iterable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew.atomic_write import atomic_write, rename_with_retry
from kiro_crew.history_cache import _LRUCache
from kiro_crew.history_files import (
    STAGED_ARCHIVE_OWNER,
    STAGED_ARCHIVE_PREFIX,
    STAGED_PURGE_HINT,
    path_present,
)
from kiro_crew.history_metadata_line import METADATA_LINE_TRANSIENT, read_metadata_state
from kiro_crew.jsonl_util import RECORD_CAP, bounded_records
from kiro_crew.owner_only_files import OWNER_ONLY_FILE_MODE, mkdirs_owner_only
from kiro_crew.platform_compat import is_link_or_junction, remove_with_retry
from kiro_crew.transcript_count import message_row

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog
    from kiro_crew.history_index import SessionSearchIndex
    from kiro_crew.history_vectors import SessionVectorStore

_LOGGER = logging.getLogger("kiro_crew.history")

#: Bytes past which a segment record is skipped rather than read.
_SEGMENT_RECORD_CAP = RECORD_CAP


def _segment_order(name: str, stem: str) -> tuple[str, int]:
    """Where the segment *name* of transcript *stem* sorts among its segments, oldest first."""
    # Same-second segments carry ``-N`` suffixes; lexicographic order
    # puts ``-10`` before ``-2``, so split the numeric part out.
    rest = name[len(stem) + len("__") : -len(".jsonl")]
    # The stamp itself contains one dash (YYYYMMDD-HHMMSS): the SECOND dash
    # carries the collision counter.
    day, _, clock = rest.partition("-")
    clock, _, suffix = clock.partition("-")
    try:
        n = int(suffix) if suffix else 0
    except ValueError:
        n = 0
    return (f"{day}-{clock}", n)


def rotated_segment_paths(base_dir: Path, key: str) -> list[Path]:
    """*key*'s archive segments under *base_dir*, oldest first, of every reason.

    Through :func:`~kiro_crew.history_files.archive_segments_listed`: another chat
    whose stem extends *key*'s with ``__`` shares the prefix.

    Raises ``OSError`` when the archive directory cannot be listed: an empty
    answer would claim the transcript never rotated. ``Path.glob`` would yield
    nothing there, so the listing is ``os.listdir``, where only an absent
    directory is empty.
    """
    from kiro_crew import history as facade

    adir = facade._archive_dir(base_dir)
    stem = facade._safe_key(key)
    try:
        return sorted(
            facade.archive_segments_listed(adir, stem),
            key=lambda path: _segment_order(path.name, stem),
        )
    except OSError as exc:
        raise OSError(f"rotated archive for {key} could not be enumerated") from exc


def page_row_count(rows: list[dict]) -> int | None:
    """How many rows of the paging corpus *rows* are, or ``None`` when that is not ``len``.

    The slot-detail page folds a ``chunk`` run into one row and drops ``done``
    (``_collapse_wire_rows``). No writer persists either role, so a segment that
    holds one is left uncounted and read in full.
    """
    return None if any(row.get("role") in ("chunk", "done") for row in rows) else len(rows)


def _segment_message_rows(lines: list[str]) -> list[dict] | None:
    """The rows ``read_rotated_messages`` reads from a segment's *lines* after its header.

    ``None`` when that read would refuse a line (not JSON, not an object).
    """
    rows = []
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            return None
        if not isinstance(row, dict):
            return None
        if "_type" not in row:
            rows.append(row)
    return rows


#: A chat's record of its archived rows, ``archive/.rotated/<stem>.json``: a
#: dot-directory no segment listing matches. ``segments`` maps a segment's name to
#: ``[size, mtime_ns, rows]``; ``live_head`` names the first row of the live file
#: that those rows all come before. It is derived data: every read checks it
#: against the files as they are, so a lost or stale record costs one full read.
RECORD_DIR = ".rotated"


def _record_file(base_dir: Path, key: str) -> Path:
    from kiro_crew import history as facade

    return facade._archive_dir(base_dir) / RECORD_DIR / f"{facade._safe_key(key)}.json"


def _load_record(path: Path) -> tuple[str, dict[str, list[int]]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        head, segments = raw["live_head"], raw["segments"]
    except (OSError, ValueError, KeyError, TypeError):
        return "", {}
    if not isinstance(head, str) or not isinstance(segments, dict):
        return "", {}
    return head, segments


def _save_record(path: Path, head: str, segments: dict[str, list[int]]) -> None:
    if _load_record(path) == (head, segments):
        return
    with contextlib.suppress(OSError):  # a lost write only costs one full read
        mkdirs_owner_only(path.parent)
        payload = json.dumps({"live_head": head, "segments": segments})
        atomic_write(path, payload, mode=OWNER_ONLY_FILE_MODE)


def forget_rotated_record(archive_dir: Path, stem: str) -> None:
    """Remove transcript *stem*'s record, for a chat whose archive was deleted."""
    with contextlib.suppress(OSError):
        (archive_dir / RECORD_DIR / f"{stem}.json").unlink()


def _stamp(path: Path) -> list[int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return [st.st_size, st.st_mtime_ns]


def head_identity(row: dict) -> str:
    """What names *row* in a record: its ``meta.mid``, else a digest of its ts, role and content."""
    meta = row.get("meta")
    mid = meta.get("mid") if isinstance(meta, dict) else None
    if isinstance(mid, str) and mid:
        return f"mid:{mid}"
    triple = json.dumps([row.get("ts"), row.get("role"), row.get("content")], default=str)
    return "row:" + hashlib.blake2b(triple.encode("utf-8"), digest_size=16).hexdigest()


def _live_head(live: Path) -> str | None:
    """:func:`head_identity` of the first message row of the transcript at *live*."""
    try:
        with open(live, "rb") as handle:
            # Bounded like the segment reads: a row past the cap is skipped, the
            # identity then names a later row, and the record does not vouch.
            for line in bounded_records(
                handle, live, cap=_SEGMENT_RECORD_CAP, label="history_archive_text"
            ):
                row = message_row(line)
                if row is not None:
                    return head_identity(row)
    except (OSError, ValueError):
        pass
    return None


def _discarded_segment(path: Path) -> bool:
    """Whether *path*'s header names a reason other than ``rotate``: rows the product discarded."""
    try:
        with open(path, "rb") as handle:
            records = bounded_records(
                handle, path, cap=_SEGMENT_RECORD_CAP, label="history_archive_text"
            )
            header = json.loads(next(records, ""))
    except (OSError, ValueError, RecursionError):
        return False
    return isinstance(header, dict) and header.get("reason") != "rotate"


def rotated_row_count(base_dir: Path, key: str, live: Path) -> int | None:
    """How many rows size rotation archived from the transcript at *live*, from its record.

    The count ``read_rotated_messages(key)`` returns for the *key* whose live
    file is *live*; segments and record are found by ``live.stem``.

    Opens no ``rotate`` segment. The record is trusted only while it describes
    the files as they are: every segment on disk is in it with the same size and
    mtime, and the live transcript *live* still starts with the row the record
    names. A whole-file save can put archived rows back at the head of the live
    file, where the full read drops them as copies; the first row then differs
    and so does the answer here. ``None`` means the caller reads the archive.

    A segment the record does not hold is read as far as its header: one of
    another reason holds no row of that read and is recorded as 0, as is a
    zero-byte one.

    Raises ``OSError`` when the archive directory cannot be listed.
    """
    # The live file's stem names its segments and record (rotation writes both
    # under ``path.stem``), which for a pre-migration Slack thread is not *key*'s.
    stem = live.stem
    segments = rotated_segment_paths(base_dir, stem)
    if not segments:
        return 0
    record = _record_file(base_dir, stem)
    head, known = _load_record(record)
    total = 0
    learned: dict[str, list[int]] = {}
    for path in segments:
        stamp, entry = _stamp(path), known.get(path.name)
        if stamp is None:
            return None
        if (
            isinstance(entry, list)
            and len(entry) == 3
            and entry[:2] == stamp
            and type(entry[2]) is int
            and entry[2] >= 0
        ):
            total += entry[2]
        elif stamp[0] == 0 or _discarded_segment(path):
            learned[path.name] = [*stamp, 0]
        else:
            return None
    if total and (not head or head != _live_head(live)):
        return None
    if learned:
        _save_record(record, head, {**known, **learned})
    return total


def rotated_rows_newest_first(base_dir: Path, live: Path, rotations: int) -> Iterator[dict]:
    """The rows ``read_rotated_messages`` serves for the transcript at *live*, newest first.

    One segment is read at a time, so a caller that stops early reads no older one. Raises
    ``OSError`` at the place of a segment that is gone, empty, damaged, or holds fewer rows
    than it was written with (its header) or recorded with: the rows above it cannot be
    joined to those already given. *rotations* is how many the transcript's header counts;
    fewer segments than that means the oldest may be gone, so it raises after the rows it
    has. That count also moves when a save rewrites the transcript, and such a transcript
    raises there too: the header cannot tell the two apart. BLOCKING.
    """
    segments = rotated_segment_paths(base_dir, live.stem)
    _head, known = _load_record(_record_file(base_dir, live.stem))
    recorded = {
        name: entry[2]
        for name, entry in known.items()
        if isinstance(entry, list) and len(entry) == 3 and type(entry[2]) is int and entry[2] > 0
    }
    gone = recorded.keys() - {path.name for path in segments}
    newest_gone = max((_segment_order(name, live.stem) for name in gone), default=("", 0))
    read = 0
    for path in reversed(segments):
        if newest_gone > _segment_order(path.name, live.stem):
            break
        try:
            head, _, body = path.read_text(encoding="utf-8").partition("\n")
            header = json.loads(head)
        except (ValueError, RecursionError) as exc:
            raise OSError(f"rotated segment {path.name} is damaged") from exc
        if isinstance(header, dict) and header.get("reason") != "rotate":
            continue
        rows = _segment_message_rows(body.split("\n"))
        written = header.get("count") if isinstance(header, dict) else None
        if (
            not rows
            or not isinstance(written, int)
            or body.count("\n") < written
            or len(rows) != recorded.get(path.name, len(rows))
        ):
            raise OSError(f"rotated segment {path.name} is damaged")
        read += 1
        yield from reversed(rows)
    if gone or read < rotations:
        raise OSError(f"an archive segment of {live.stem} is missing")


def rotation_plan(
    base_dir: Path, live: Path, dropped: list[str], kept: list[str]
) -> tuple[int, str] | None:
    """What a rotation of *live* may record for the segment it is about to write.

    The segment's row count and the identity of the first row the live file
    keeps; ``None`` when the count would not add up with the full read's: a
    *dropped* line that read refuses or folds, earlier segments the record does
    not vouch for, or a *kept* row that read would drop as a copy of the newest
    archived one. The segment then stays out of the record until a full read
    has checked it.
    """
    from kiro_crew.history_projection import drop_persisted_tail_prefix

    rows = _segment_message_rows(dropped)
    staying = [row for row in map(message_row, kept) if row is not None]
    if not rows or not staying or page_row_count(rows) is None:
        return None
    if rotated_row_count(base_dir, live.stem, live) is None:
        return None
    if any(not drop_persisted_tail_prefix(rows[-1:], [row]) for row in staying):
        return None
    return len(rows), head_identity(staying[0])


def record_rotation(base_dir: Path, key: str, segment: Path, plan: tuple[int, str]) -> None:
    """Add *segment* to *key*'s record once its rotation has rewritten the live file."""
    record = _record_file(base_dir, key)
    _head, known = _load_record(record)
    stamp = _stamp(segment)
    if stamp is not None:
        _save_record(record, plan[1], {**known, segment.name: [*stamp, plan[0]]})


def record_full_read(
    base_dir: Path, key: str, counts: list[tuple[Path, int]], first_live: dict
) -> None:
    """Record what a full read found: each segment's rows, all before *first_live*.

    For a read that met no row in two files. An archive older than the record
    is counted here, once, by the read that parsed it anyway. The entry of a segment no
    longer on disk stays, so a read can tell where rows are missing.
    """
    segments = {path.name: [*stamp, rows] for path, rows in counts if (stamp := _stamp(path))}
    if len(segments) == len(counts):
        record = _record_file(base_dir, key)
        _head, known = _load_record(record)
        gone = {name: e for name, e in known.items() if not (record.parent.parent / name).exists()}
        _save_record(record, head_identity(first_live), {**gone, **segments})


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


def _whole_row_digest(row: dict) -> bytes:
    """A digest of every field of *row*, so two rows match only when nothing differs."""
    text = json.dumps(row, sort_keys=True, ensure_ascii=False, default=str)
    # A persisted row can hold an escaped lone surrogate; strict UTF-8 would raise on it.
    return hashlib.blake2b(text.encode("utf-8", "surrogatepass"), digest_size=16).digest()


def _line_row(line: str) -> dict | None:
    """The message row a transcript or segment *line* holds, else ``None``."""
    if not line.strip():
        return None
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return row if isinstance(row, dict) and "_type" not in row else None


def _instant(ts: object) -> float | None:
    """*ts* as a POSIX instant (a naive stamp read as local time), or ``None``."""
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return datetime.fromisoformat(ts).astimezone().timestamp()
    except (ValueError, OverflowError, OSError):
        return None


#: The first row's instant and the whole-row digests of each ``rotate`` segment a
#: rotation compared against, held by the segment's stat like ``_segment_memo``, so a
#: chat that rotates on every append reads each of its segments once. Bounded by memory
#: (a 16-byte digest and its set slot, about 80 bytes a row); a segment that does not fit is read again next time.
_DIGEST_MEMO_MAX_BYTES = 16 * 1024 * 1024
_DigestEntry = tuple["float | None", frozenset]
_digest_memo: "_LRUCache[_DigestEntry]" = _LRUCache(
    maxsize=0,
    max_weight=_DIGEST_MEMO_MAX_BYTES,
    weigh=lambda entry: _SEGMENT_ENTRY_OVERHEAD + 80 * len(entry[1]),
)


def _digest_lines(lines: Iterable[str]) -> _DigestEntry:
    """The first row's instant and every row's whole-row digest, for *lines*."""
    first: float | None = None
    seen_row = False
    digests: set[bytes] = set()
    for line in lines:
        row = _line_row(line)
        if row is None:
            continue
        if not seen_row:
            first, seen_row = _instant(row.get("ts")), True
        digests.add(_whole_row_digest(row))
    return first, frozenset(digests)


def _segment_digests(path: Path) -> _DigestEntry | None:
    """:func:`_digest_lines` of a ``rotate`` segment, from the memo; ``None`` for another reason."""
    key = _segment_key(path)
    if key is not None and (hit := _digest_memo.get(key)) is not None:
        return hit
    with open(path, "rb") as handle:
        records = bounded_records(
            handle, path, cap=_SEGMENT_RECORD_CAP, label="history_archive_text"
        )
        header = json.loads(next(records, "") or "null")
        # Only ``rotate`` rows are read back as the chat's older rows.
        if not isinstance(header, dict) or header.get("reason") != "rotate":
            return None
        entry = _digest_lines(records)
    if key is not None and _segment_key(path) == key:
        _digest_memo[key] = entry
    return entry


def remember_segment(path: Path | None, lines: Sequence[str]) -> None:
    """Hold the digests of the segment a rotation just wrote, so no later one reads it back."""
    if path is not None and (key := _segment_key(path)) is not None:
        _digest_memo[key] = _digest_lines(lines)


def already_archived(base_dir: Path, key: str, dropped: Sequence[str]) -> set[int]:
    """Indexes of the leading *dropped* lines whose rows a ``rotate`` segment of *key* holds.

    A dashboard tab that stays open saves its whole window back into the live
    file after a rotation took the older part of it, so the next rotation would
    archive those rows a second time (and again on every later append). A row
    matches only when it carries a ``meta.mid`` and every field is equal, so an
    edited row is archived again, and so is an id-less row: two real id-less rows
    can be equal in every field, and the one still live would be lost. Only the
    leading run of matches counts: the full read folds a segment whose head
    repeats the archive's tail, and a gap inside that head would break the fold.
    When the row after that run has no id and the newest segment holds it, the
    run is cut back to where the newest segment's rows start (or to nothing): the
    fold matches an id-less row only by that identical head. Segments are read newest first. The walk stops once every dropped row is
    found, or after the first segment whose first row is not newer than the
    oldest dropped row: a segment older than that one ends before it. A row not
    found is archived as before, so a miss costs disk, never a row. Raises
    ``OSError`` when the archive directory cannot be listed.
    """
    wanted: dict[bytes, list[int]] = {}
    oldest: float | None = None
    for index, line in enumerate(dropped):
        row = _line_row(line)
        if row is None or not _has_mid(row):
            break
        wanted.setdefault(_whole_row_digest(row), []).append(index)
        at = _instant(row.get("ts"))
        if at is not None and (oldest is None or at < oldest):
            oldest = at
    found: set[int] = set()
    for path in reversed(rotated_segment_paths(base_dir, key) if wanted else []):
        try:
            entry = _segment_digests(path)
        except (OSError, ValueError, RecursionError):
            continue
        if entry is None:
            continue
        first, digests = entry
        for digest in [d for d in wanted if d in digests]:
            found.update(wanted.pop(digest))
        if not wanted or (first is not None and oldest is not None and first <= oldest):
            break
    leading = 0
    while leading in found:
        leading += 1
    if 0 < leading < len(dropped) and not _has_mid(row := _line_row(dropped[leading])):
        # The read folds an id-less row only when the new segment opens with the
        # newest segment's rows, the copy a crash before the live rewrite leaves.
        return set(range(_newest_segment_start(base_dir, key, dropped, leading, row)))
    return set(range(leading))


def _newest_segment_start(
    base_dir: Path, key: str, dropped: Sequence[str], leading: int, row: dict | None
) -> int:
    """How many leading *dropped* lines to leave out when the line at *leading* has no id.

    *leading* when the newest ``rotate`` segment does not hold that *row*: it is
    then a new row. Else the last index at or before *leading* where the newest
    segment's rows start, so the read folds the new segment by its identical
    head; ``0`` when there is none, the rotation's behaviour before any skip.
    """
    try:
        newest = _newest_rotate_digests(base_dir, key)
    except (OSError, ValueError, RecursionError):
        return 0
    if row is not None and _whole_row_digest(row) not in newest:
        return leading
    rows = [(i, _whole_row_digest(r)) for i, line in enumerate(dropped) if (r := _line_row(line))]
    digests = [digest for _, digest in rows]
    for at in range(len(rows) - 1, -1, -1):
        start = rows[at][0]
        window = digests[at : at + len(newest)]
        if 0 < start <= leading and window == newest[: len(window)]:
            return start
    return 0


def _newest_rotate_digests(base_dir: Path, key: str) -> list[bytes]:
    """The whole-row digests of the newest ``rotate`` segment of *key*, in order."""
    for path in reversed(rotated_segment_paths(base_dir, key)):
        with open(path, "rb") as handle:
            records = bounded_records(
                handle, path, cap=_SEGMENT_RECORD_CAP, label="history_archive_text"
            )
            header = json.loads(next(records, "") or "null")
            if not isinstance(header, dict) or header.get("reason") != "rotate":
                continue
            return [_whole_row_digest(r) for line in records if (r := _line_row(line))]
    return []


def _has_mid(row: dict | None) -> bool:
    """Whether *row* carries a ``meta.mid``."""
    meta = row.get("meta") if row is not None else None
    return isinstance(meta, dict) and bool(meta.get("mid"))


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
    each stem, under ``_locked(stem)`` (the lock under which ``index_session``
    and ``chunk_session`` write their rows), the chat's search index rows,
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
    from kiro_crew.history import ConversationLog, HistoryLockTimeout

    removed = 0
    log = ConversationLog(sessions_dir)
    with _search_stores(sessions_dir) as (index, vectors):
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
                    kept = _search_rows_kept(log, stem, index, vectors)
                    if kept is not None:
                        _LOGGER.warning("Expired archive of %s kept: %s not dropped", stem, kept)
                        continue
                    removed += _unlink_all(due)
                    log._invalidate_cache(stem)
            except HistoryLockTimeout:
                _LOGGER.info("Expired archive of %s kept until the next sweep: chat busy", stem)
    return removed


#: Age past which :func:`finish_staged_archives` takes a staged folder over. The
#: delete that made one holds the chat's lock and removes it, or moves it back,
#: within the same call, so an older folder is one that delete left behind.
STAGED_ARCHIVE_GRACE_SECONDS = 3600


def finish_staged_archives(adir: Path, now: float) -> None:
    """Finish the deletes that left a ``stage_archive_removal`` folder behind.

    Takes over each such folder in *adir* older than
    :data:`STAGED_ARCHIVE_GRACE_SECONDS`. While the transcript it names is
    there with the ``created_at`` the folder recorded (or with none), its delete
    stopped before the transcript went, or was refused and could not move every
    segment back: under the lock the delete held, the chat's search rows are
    dropped as :func:`remove_expired_segments` drops them, then the segments go
    back under their own names, as a refused delete leaves them; a drop that
    fails leaves the folder for the next pass. Otherwise the folder is
    removed: its transcript is gone, or a new chat under the same key holds the
    name with its own ``created_at``, and a new chat never reads the deleted
    one's text. A folder that recorded no ``created_at`` while the transcript
    now has one is left as it is, since that chat may be the one kept. A bare
    ``.deleting-*`` file, which names no chat, is removed. A folder that cannot
    be finished waits for the next pass. A linked *adir* is left alone, as
    ``delete_session`` leaves it.

    The caller must hold no transcript lock, as for :func:`remove_expired_segments`.
    """
    from kiro_crew.history import ConversationLog

    # Never followed: a link would carry the removal outside the store.
    if is_link_or_junction(adir):
        return
    try:
        with os.scandir(adir) as entries:
            asides = [Path(e.path) for e in entries if e.name.startswith(STAGED_ARCHIVE_PREFIX)]
    except FileNotFoundError:
        return
    except OSError:
        _LOGGER.warning("Staged archive folders in %s could not be listed", adir, exc_info=True)
        return
    log = ConversationLog(adir.parent)
    for aside in asides:
        try:
            if is_link_or_junction(aside):
                continue
            if now - aside.stat().st_mtime < STAGED_ARCHIVE_GRACE_SECONDS:
                continue
            if aside.is_dir() and not _put_back_when_kept(log, aside):
                continue
            remove_with_retry(aside, retry_hint=STAGED_PURGE_HINT)
        except OSError:
            # HistoryLockTimeout is an OSError too: a busy chat waits for the next pass.
            _LOGGER.warning("Staged archive folder %s left for the next pass", aside, exc_info=True)


def _put_back_when_kept(log: ConversationLog, aside: Path) -> bool:
    """Move *aside*'s segments back when its chat was kept; ``False`` while that is unknown.

    ``True`` means what is left in *aside* can be removed. The chat's search
    rows go first: built while the segments were away, they still match the live
    file's stat, which the put-back leaves as it is. A drop that fails moves
    nothing back and answers ``False``.
    """
    try:
        owner = json.loads((aside / STAGED_ARCHIVE_OWNER).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return True
    except ValueError:
        # Cut short by an exit while it was written, before any segment moved.
        return True
    name = owner.get("transcript") if isinstance(owner, dict) else None
    if not isinstance(name, str) or Path(name).name != name or not name.endswith(".jsonl"):
        return True
    transcript = log._dir / name
    with log._locked(transcript.stem):
        if not path_present(transcript):
            return True
        metadata, state = read_metadata_state(log._dir, [transcript.stem])
        if state == METADATA_LINE_TRANSIENT:
            return False
        created = metadata.get("created_at")
        created = created if isinstance(created, str) and created else None
        recorded = owner.get("created_at")
        if created is not None and created != recorded:
            # Every new chat mints its own, so another one is not the chat the
            # delete was for. Unless none was recorded: a kept chat may have
            # been given one since, so the folder stays as it is.
            return recorded is not None
        # Looked for under the lock, so an index an indexer just made is not missed.
        with _search_stores(log._dir) as (index, vectors):
            kept = _search_rows_kept(log, transcript.stem, index, vectors)
        if kept is not None:
            _LOGGER.warning("Staged archive of %s kept: %s not dropped", transcript.stem, kept)
            return False
        for staged in aside.iterdir():
            if staged.name != STAGED_ARCHIVE_OWNER:
                rename_with_retry(staged, aside.parent / staged.name)
        log._invalidate_cache(transcript.stem)
    return True


@contextlib.contextmanager
def _search_stores(
    sessions_dir: Path,
) -> Iterator[tuple[SessionSearchIndex | None, SessionVectorStore]]:
    """The search index (``None`` when not on disk) and chunk store, closed after."""
    from kiro_crew.history_index import INDEX_FILENAME, SessionSearchIndex
    from kiro_crew.history_vectors_index import vector_store_for

    db_path = sessions_dir / ".index" / INDEX_FILENAME
    # Opening an index that is not there would create it.
    index = SessionSearchIndex(db_path) if db_path.exists() else None
    vectors = vector_store_for(sessions_dir)
    try:
        yield index, vectors
    finally:
        vectors.close()
        if index is not None:
            index.close()


def _search_rows_kept(
    log: ConversationLog,
    stem: str,
    index: SessionSearchIndex | None,
    vectors: SessionVectorStore,
) -> str | None:
    """Drop *stem*'s chunk rows, index rows and search cache; what was kept, else ``None``.

    Under every spelling the chat's caches know it by, as ``delete_session``
    drops them. The caller holds *stem*'s lock.
    """
    from kiro_crew import chat_search_cache

    names = sorted(set(log._cache_key_identities(stem)) | {stem})
    if not vectors.drop(names):
        return "chunk rows"
    if index is not None and not index.drop(names):
        return "index row"
    # A cache built before a size rotation still holds the rows it moved into the archive.
    if not chat_search_cache.drop(log._dir, names):
        return "search cache"
    return None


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
