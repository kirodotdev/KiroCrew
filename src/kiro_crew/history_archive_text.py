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
import glob
import hashlib
import json
import logging
import mmap
import os
import re
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew.atomic_write import atomic_write, fsync_dir, rename_with_retry, replace_with_retry
from kiro_crew.history_cache import _LRUCache
from kiro_crew.history_files import (
    STAGED_ARCHIVE_OWNER,
    STAGED_ARCHIVE_PREFIX,
    STAGED_PURGE_HINT,
    _retained,
    archive_segments_listed,
    damaged_segment_header,
    is_rotate_header,
    path_present,
)
from kiro_crew.history_late_results import without_own_record
from kiro_crew.history_metadata_line import (
    METADATA_LINE_READABLE,
    METADATA_LINE_TRANSIENT,
    read_metadata_state,
)
from kiro_crew.jsonl_util import RECORD_CAP, bounded_records
from kiro_crew.owner_only_files import OWNER_ONLY_FILE_MODE, mkdirs_owner_only
from kiro_crew.platform_compat import (
    IS_WINDOWS,
    file_lock,
    is_link_or_junction,
    open_lock_file,
    remove_with_retry,
)
from kiro_crew.transcript_count import message_row

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog
    from kiro_crew.history_index import SessionSearchIndex
    from kiro_crew.history_vectors import SessionVectorStore

_LOGGER = logging.getLogger("kiro_crew.history")

#: Bytes past which a segment record is skipped rather than read.
_SEGMENT_RECORD_CAP = RECORD_CAP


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
    try:
        listed = facade.archive_segments_listed(adir, facade._safe_key(key))
    except OSError as exc:
        raise OSError(f"rotated archive for {key} could not be enumerated") from exc
    return oldest_first(listed, key)


def oldest_first(segments: Iterable[Path], key: str) -> list[Path]:
    """*key*'s *segments* in the order their rotations wrote them."""
    from kiro_crew import history as facade

    start = len(facade._safe_key(key) + facade.ARCHIVE_SEGMENT_DELIMITER)
    return sorted(segments, key=lambda p: segment_stamp_order(p.name[start : -len(".jsonl")]))


def segment_stamp_order(rest: str) -> tuple[str, int]:
    """The sort key of a segment whose name after ``<stem>__`` is *rest* (no ``.jsonl``)."""
    # Same-second segments carry ``-N`` suffixes; lexicographic order
    # puts ``-10`` before ``-2``, so split the numeric part out.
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


def segments_by_owner(base_dir: Path) -> dict[str, list[Path]]:
    """Every archive segment under *base_dir*, grouped by owner stem, each oldest first.

    One listing for a scan of many transcripts; a stem is looked up as
    ``os.path.normcase(_safe_key(key))``, matching :func:`rotated_segment_paths`
    (case-insensitive exactly where ``Path.glob`` is). Raises ``OSError`` when the
    directory cannot be listed; an absent one has no segments.
    """
    from kiro_crew import history as facade
    from kiro_crew.history_files import archive_segment_split

    adir = facade._archive_dir(base_dir)
    try:
        names = os.listdir(adir)
    except FileNotFoundError:
        return {}
    groups: dict[str, list[tuple[tuple[str, int], Path]]] = {}
    for name in names:
        if not os.path.normcase(name).endswith(os.path.normcase(".jsonl")):
            continue
        split = archive_segment_split(name[: -len(".jsonl")])
        if split:
            entry = (segment_stamp_order(split[1]), adir / name)
            groups.setdefault(os.path.normcase(split[0]), []).append(entry)
    return {owner: [path for _, path in sorted(found)] for owner, found in groups.items()}


def segment_counts(rows: list[dict]) -> tuple[int, int] | None:
    """How many rows of the paging corpus a segment's *rows* are, and how many are transient.

    ``None`` when the first is not ``len``.

    The slot-detail page folds a ``chunk`` run into one row and drops ``done``
    (``_collapse_wire_rows``). No writer persists either role, so a segment that
    holds one is left uncounted and read in full.
    """
    # call-time: the dashboard package imports this module
    from kiro_crew.dashboard.state import _TRANSIENT_ROLES

    # Every read of an archive counts, so the common case is one pass over the rows.
    roles = {row.get("role") for row in rows}
    if "chunk" in roles or "done" in roles:
        return None
    return len(rows), 0 if roles.isdisjoint(_TRANSIENT_ROLES) else transient_row_count(rows)


def transient_row_count(rows: list[dict]) -> int:
    """How many of *rows* have a role no durable read returns (``durable_row_count``)."""
    # call-time: the dashboard package imports this module
    from kiro_crew.dashboard.state import durable_row_count

    return len(rows) - durable_row_count(rows)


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
#: ``[size, mtime_ns, rows, transient]`` (*transient* of those rows are not durable;
#: absent in a record that did not count them). Retention adds a fifth number before it
#: removes a segment: 1 when the segment showed no sensitive tool call, else 0
#: (:func:`_note_verdicts`). A segment that lost rows has a sixth, the most rows it was
#: ever recorded with, and 0 as its fifth (:func:`_save_record`). ``live_head`` names the
#: first row of the live file that those rows all come before. It is derived data but for the
#: fifth and sixth numbers: every read checks it against the files as they are, so a lost or
#: stale record costs one full read. ``created_at`` is the live transcript's, the chat the
#: record is for (:func:`_load_record`); absent in a record written before it was stamped.
RECORD_DIR = ".rotated"

#: Between a stem and the ``created_at`` of the chat whose record was set aside for another
#: chat of the key: ``<stem>@<created_at>.json``. ``_safe_key`` never writes it in a stem.
_ASIDE_MARK = "@"

#: How many numbers a segment's entry in the record may have.
_ENTRY_LENGTHS = (3, 4, 5, 6)


def _record_file(base_dir: Path, key: str) -> Path:
    from kiro_crew import history as facade

    return facade._archive_dir(base_dir) / RECORD_DIR / f"{facade._safe_key(key)}.json"


#: The threads' part of :func:`_record_lock`.
_RECORD_LOCK = threading.Lock()
#: How long one process waits for another's write of a record, in seconds. A rotation
#: waits with the chat's lock held, so it stays well under what others wait for that one.
_RECORD_LOCK_TIMEOUT = 2.0


@contextlib.contextmanager
def _record_lock(archive_dir: Path) -> Iterator[None]:
    """Held over each write of a record, and by retention from its note to the unlink.

    Shared by threads and processes: a CLI reads chats while the gateway sweeps them.
    Taken after a transcript lock, never before one. Raises ``OSError`` when another
    process keeps it.
    """
    folder = archive_dir / RECORD_DIR
    with _RECORD_LOCK:
        mkdirs_owner_only(folder)
        with open_lock_file(folder / ".lock") as fd, file_lock(fd, timeout=_RECORD_LOCK_TIMEOUT):
            yield


#: The name, after the stem, of the segment a record that cannot be read answers with.
_UNREAD_STAMP = "00000000-000000.jsonl"
#: Its entry when the file may be whole and only this read of it failed.
_NOT_READ = [-1, 0, 1, 0]


class _Unknown:
    """Whose a record or transcript is, when no read could tell: :data:`_UNKNOWN`."""


_UNKNOWN = _Unknown()


def _read_record(path: Path) -> tuple[str, dict[str, list[int]], str | _Unknown | None]:
    """The live head, entries and owner (``created_at``) of the record at *path*.

    Owner ``None`` when it names none (or there is none), :data:`_UNKNOWN` when unreadable:
    then a gone segment older than any other stops a reader taking the files for everything.
    """
    from kiro_crew.history_files import ARCHIVE_SEGMENT_DELIMITER

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        head, segments = raw["live_head"], raw["segments"]
        if isinstance(head, str) and isinstance(segments, dict):
            return head, segments, _identity(raw.get("created_at"))
    except FileNotFoundError:
        return "", {}, None
    except OSError:
        return "", {f"{path.stem}{ARCHIVE_SEGMENT_DELIMITER}{_UNREAD_STAMP}": _NOT_READ}, _UNKNOWN
    except (ValueError, KeyError, TypeError, RecursionError):
        pass
    return "", {f"{path.stem}{ARCHIVE_SEGMENT_DELIMITER}{_UNREAD_STAMP}": [0, 0, 1, 0]}, _UNKNOWN


def _load_record(path: Path) -> tuple[str, dict[str, list[int]]]:
    """The live head and entries of the record at *path*, when it is the live chat's.

    One naming another chat is one the trash took, so the chat's own set-aside record answers,
    or none; so too for no record, as a failed restore leaves it. Any other is trusted: gone
    rows stay counted when a file names no chat or cannot be read.
    """
    head, segments, owner = _read_record(path)
    if isinstance(owner, _Unknown) or owner is None and (segments or not _any_aside(path)):
        return head, segments
    live = _live_identity(path, owner)
    if not isinstance(live, str) or live == owner:
        return head, segments
    # This chat's own may still be set aside, when its restore could not put it back.
    return _read_record(_aside_file(path, live))[:2]


def _identity(created: object) -> str | None:
    return created if isinstance(created, str) and created else None


def _live_identity(record: Path, owner: str | _Unknown | None) -> str | _Unknown | None:
    """The live ``created_at`` for *record*: *owner*'s when gone, :data:`_UNKNOWN` unread."""
    sessions_dir = record.parent.parent.parent
    try:
        metadata, state = read_metadata_state(sessions_dir, [record.stem])
    except (OSError, ValueError, RecursionError):  # a first line nested past the stack
        return _UNKNOWN
    if state != METADATA_LINE_READABLE:
        return _UNKNOWN
    created = _identity(metadata.get("created_at"))
    if metadata or (sessions_dir / f"{record.stem}.jsonl").exists():
        return created
    return owner if isinstance(owner, str) else None


def _may_be_anothers(sessions_dir: Path, record: Path, owner: str | None) -> bool:
    """With no transcript (merged away, or mid-restore), is an unlisted segment another chat's?"""
    gone = not (sessions_dir / f"{record.stem}.jsonl").exists()
    return gone and (owner is not None or _any_aside(record))


def _aside_file(record: Path, created_at: str) -> Path:
    """Where *record* goes when a chat other than the one made at *created_at* writes it."""
    # The digest keeps apart two created_at that ``safe`` folds together (``-08:00`` and
    # ``+08:00``). Any string names one, a lone surrogate that JSON let through included.
    safe = re.sub(r"[^0-9A-Za-z_-]", "-", created_at)[:48]
    raw = created_at.encode("utf-8", "surrogatepass")
    digest = hashlib.blake2b(raw, digest_size=6).hexdigest()
    return record.with_name(f"{record.stem}{_ASIDE_MARK}{safe}-{digest}.json")


def _any_aside(record: Path) -> bool:
    """Whether a record of *record*'s key is set aside for some chat."""
    try:
        return any(record.parent.glob(f"{glob.escape(record.stem)}{_ASIDE_MARK}*.json"))
    except OSError:
        return False


def _claim_record(path: Path) -> tuple[str, dict[str, list[int]], str | None] | None:
    """:func:`_read_record` of *path* for a write by the live chat; ``None`` when it must wait.

    The identity returned is what the write stamps. It waits when the live chat cannot be
    told: it could stamp, or take, the wrong chat's. Another chat's record moves to
    :func:`_aside_file`, where its restore finds it; the live chat's own set-aside one
    takes its place. One that names no chat, or cannot be read, keeps its entries and
    names no chat. The caller holds :func:`_record_lock`.
    """
    head, segments, owner = _read_record(path)
    named = owner if isinstance(owner, str) else None
    live = _live_identity(path, owner)
    if isinstance(live, _Unknown):
        return None
    if live is None or named == live:
        return head, segments, named
    mine = _aside_file(path, live)
    if named is None and (segments or not mine.exists()):
        return head, segments, None if segments else live
    try:
        if named is not None:
            replace_with_retry(path, _aside_file(path, named))
        if not mine.exists():
            return "", {}, live
        replace_with_retry(mine, path)
    except OSError:
        _LOGGER.warning("Record of %s kept: another chat's, not set aside", path.stem)
        return None
    head, segments, _owner = _read_record(path)
    return head, segments, live


def _most_rows(entry: object) -> int:
    """The most rows a record's *entry* says its segment ever held; 0 when it does not say."""
    if not isinstance(entry, list) or len(entry) not in _ENTRY_LENGTHS:
        return 0
    most = entry[5] if len(entry) == 6 else entry[2]
    return most if type(most) is int else 0


def _save_record(
    path: Path, head: str, segments: dict[str, list[int]], *, sync: bool = False
) -> None:
    """Write the record at *path*. What it said of rows that are gone stays in it.

    A record that a power loss tore counts as a lost segment from then on, so a rotation
    asks for *sync*. A read does not wait for one, unless the record holds a number that
    no file gives back (the fifth and sixth).

    A segment is never made shorter, so one that holds fewer rows than before, or none,
    lost them. Its entry then has both counts: the new one places the rows that are left,
    the old one tells a reader that needs them all. A new entry whose file has changed since
    it was read, or is gone, is left out: a reader without the chat's lock may come late.
    """
    if not segments and not path.exists():
        return
    if not sync and _load_record(path) == (head, segments):
        return  # the record already says this, so a read takes no lock
    archive_dir = path.parent.parent
    # A write that is lost, or that another process holds up, only costs one full read.
    with contextlib.suppress(OSError), _record_lock(archive_dir):
        claimed = _claim_record(path)
        if claimed is None:
            return
        current_head, current, owner = claimed
        if _NOT_READ in current.values():
            return  # what it holds is not known, so it is not replaced
        if _may_be_anothers(archive_dir.parent, path, owner):
            segments = {name: entry for name, entry in segments.items() if name in current}
        # A reader without the chat's lock may have read the record before retention noted
        # a segment and removed it.
        gone = _lost(archive_dir, current)
        segments = {
            name: entry
            for name, entry in segments.items()
            if entry == current.get(name) or entry[:2] == _stamp(archive_dir / name)
        }
        for name, entry in current.items():
            most, new = _most_rows(entry), segments.get(name)
            if most and (new is None or (name in gone and len(entry) == 5)):
                segments[name] = entry
            elif new is not None and most > _most_rows(new):
                segments[name] = [*new[:4], 0, most] if len(new) > 3 else entry
                if len(entry) != 6:
                    _LOGGER.error("Archive segment %s lost rows: it had %d", name, most)
        if (current_head, current) == (head, segments) or not (current or segments):
            return
        kept = any(isinstance(entry, list) and len(entry) > 4 for entry in segments.values())
        _write_record(path, head, segments, fsync=sync or kept, created_at=owner)


def _write_record(
    path: Path,
    head: str,
    segments: dict[str, list[int]],
    *,
    fsync: bool = False,
    created_at: str | None = None,
) -> None:
    if _NOT_READ in segments.values():
        raise OSError(f"{path.name} was not read, so it is not replaced")
    mkdirs_owner_only(path.parent)
    record: dict[str, object] = {"live_head": head, "segments": segments}
    if created_at is not None:
        record["created_at"] = created_at
    atomic_write(path, json.dumps(record), fsync=fsync, mode=OWNER_ONLY_FILE_MODE)


def _records_of(folder: Path, stem: str) -> list[Path]:
    """*stem*'s record and every one set aside for another chat of its key."""
    aside = folder.glob(f"{glob.escape(stem)}{_ASIDE_MARK}*.json")
    return [folder / f"{stem}.json", *sorted(aside)]


def forget_rotated_record(archive_dir: Path, stem: str, created_at: str | None = None) -> None:
    """Remove the records of transcript *stem*'s chat made at *created_at*, now deleted.

    The key's record goes only once a read shows it is that chat's or names none; one that
    names another chat or cannot be read stays, as do those set aside for other chats:
    those chats are in the trash and may come back.
    """
    record = archive_dir / RECORD_DIR / f"{stem}.json"

    def forget() -> None:
        owner = _read_record(record)[2]
        if owner is None or owner == created_at:
            record.unlink(missing_ok=True)
        if created_at is not None:
            _aside_file(record, created_at).unlink(missing_ok=True)

    try:
        if not record.parent.exists():
            return  # nobody has written, or is writing, a record
        with _record_lock(archive_dir):
            forget()
    except OSError:
        # Without the lock then: a record that stays would speak for a later chat of this key.
        with contextlib.suppress(OSError):
            forget()


def restore_rotated_record(sessions_dir: Path, stem: str) -> None:
    """Put back the record set aside for transcript *stem*, a chat the trash gave back.

    Through :func:`_claim_record`, which sets another chat's record aside in turn. The
    caller holds *stem*'s lock. Nothing moves through a link. Never raises: the transcript
    is published, and an error must not leave it listed in the trash too; the chat's next
    read or write of its record puts it back instead.
    """
    try:
        record = _record_file(sessions_dir, stem)
        archive_dir = record.parent.parent
        if is_link_or_junction(archive_dir) or is_link_or_junction(record.parent):
            return
        created = _live_identity(record, None)
        if not isinstance(created, str) or not _aside_file(record, created).exists():
            return
        with _record_lock(archive_dir):
            _claim_record(record)
    except Exception:  # noqa: BLE001 - any failure, so the restore that called it completes
        # The aside stays: it is the only note of the rows retention took from this chat.
        _LOGGER.warning("Record of %s not put back", stem, exc_info=True)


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
    return not damaged_segment_header(header) and header.get("reason") != "rotate"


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
    entries = _vouched_entries(base_dir, live)
    return None if entries is None else sum(entry[2] for entry in entries.values())


def rotated_durable_count(
    base_dir: Path, live: Path, may_hold_transient: Callable[[Path], bool]
) -> int | None:
    """:func:`rotated_row_count` for the durable rows alone (``durable_row_count``).

    A segment recorded without its transient rows is searched for one, once:
    ``None`` when *may_hold_transient* finds any, for the full read to count them.
    """
    entries = _vouched_entries(base_dir, live)
    if entries is None:
        return None
    archive_dir = _record_file(base_dir, live.stem).parent.parent
    uncounted = [name for name, entry in entries.items() if len(entry) < 4]
    if any(may_hold_transient(archive_dir / name) for name in uncounted):
        return None
    if uncounted:
        entries.update({name: [*entries[name], 0] for name in uncounted})
        record = _record_file(base_dir, live.stem)
        _save_record(record, _load_record(record)[0], entries)
    return sum(entry[2] - entry[3] for entry in entries.values())


def readable_rotated_count(base_dir: Path, stem: str) -> int:
    """The durable rows that read back from *stem*'s ``rotate`` segments, damage skipped.

    For an archive the full read refuses. 0 when the folder cannot be listed.
    """
    total = 0
    with contextlib.suppress(OSError):
        for path in rotated_segment_paths(base_dir, stem):
            with contextlib.suppress(OSError), open(path, "rb") as handle:
                if _discarded_segment(path):
                    continue
                rows = [
                    row
                    for line in bounded_records(
                        handle, path, cap=_SEGMENT_RECORD_CAP, label="history_archive_text"
                    )
                    if (row := message_row(line)) is not None and "_type" not in row
                ]
                total += len(rows) - transient_row_count(rows)
    return total


def _vouched_entries(base_dir: Path, live: Path) -> dict[str, list[int]] | None:
    """The record's entry of each segment by name, under :func:`rotated_row_count`'s rules."""
    stem = live.stem
    segments = rotated_segment_paths(base_dir, stem)
    if not segments:
        return {}
    record = _record_file(base_dir, stem)
    head, known = _load_record(record)
    entries: dict[str, list[int]] = {}
    learned: dict[str, list[int]] = {}
    for path in segments:
        stamp, entry = _stamp(path), known.get(path.name)
        if stamp is None:
            return None
        if (
            isinstance(entry, list)
            and len(entry) in _ENTRY_LENGTHS
            and entry[:2] == stamp
            and all(type(n) is int and n >= 0 for n in entry[2:])
        ):
            entries[path.name] = entry
        elif stamp[0] == 0 or _discarded_segment(path):
            learned[path.name] = [*stamp, 0, 0]
            entries[path.name] = learned[path.name]
        else:
            return None
    if any(entry[2] for entry in entries.values()) and (not head or head != _live_head(live)):
        return None
    if learned:
        _save_record(record, head, {**known, **learned})
    return entries


def _lost(archive_dir: Path, known: Mapping[str, list[int]]) -> dict[str, list[int]]:
    """The entries of *known* that count rows in a segment that now holds none of them.

    It is not in *archive_dir*, it is empty, or its header does not say ``rotate``. A
    record keeps them, so a read can tell that rows are missing and where.
    """
    return {
        name: entry
        for name, entry in known.items()
        if _most_rows(entry) and _holds_none(archive_dir / name, entry)
    }


def _holds_none(path: Path, entry: list[int]) -> bool:
    stamp = _stamp(path)
    if not stamp or not stamp[0]:
        return True
    return not entry[2] if stamp == entry[:2] else _discarded_segment(path)


def recorded_rows(base_dir: Path, stem: str, *, every_chat: bool = False) -> dict[str, int]:
    """The most rows *stem*'s record knows of each segment. Looks at no segment.

    With *every_chat*, also what the records of the key's other chats know, the ones
    the trash took: a new segment's name must not be one of theirs.
    """
    record = _record_file(base_dir, stem)
    if not every_chat:
        known = _load_record(record)[1]
        return {name: _most_rows(entry) for name, entry in known.items()}
    rows: dict[str, int] = {}
    for path in _records_of(record.parent, record.stem):
        rows.update({name: _most_rows(e) for name, e in _read_record(path)[1].items()})
    return rows


def recorded_segments(
    base_dir: Path, stem: str, *, unless_clear: bool = False
) -> tuple[dict[str, int], list[Path]]:
    """The most rows *stem*'s record knows of each segment, and :func:`lost_segment_paths`."""
    record = _record_file(base_dir, stem)
    archive_dir = record.parent.parent
    _head, known = _load_record(record)
    counts = {name: _most_rows(entry) for name, entry in known.items()}
    lost = [
        archive_dir / name
        for name, entry in _lost(archive_dir, known).items()
        if not (unless_clear and entry[4:] == [1])
    ]
    return counts, lost


def lost_segment_paths(base_dir: Path, stem: str, *, unless_clear: bool = False) -> list[Path]:
    """The segments *stem*'s record counts rows in that are gone (retention, or by hand).

    With *unless_clear*, not those retention noted as clear before it removed them.
    """
    return recorded_segments(base_dir, stem, unless_clear=unless_clear)[1]


#: What :func:`_judge_segment` says: the rows it read (at least 1 for a damaged
#: segment) and whether the segment is clear.
_Verdict = tuple[int, bool]


def _judge_segment(path: Path, recorded: int) -> _Verdict | None:
    """Whether *path* is clear, as the sensitive-session guard judges it.

    A damaged or emptied segment, or one of fewer rows than the *recorded*, is not.
    ``None`` when a save marked it to outlive retention, or when it, or its header,
    could not be read: it then stays. A caller without the chat's lock checks the file's
    stamp again under it.
    """
    from kiro_crew.history import _session_touched_sensitive
    from kiro_crew.history_archive_tail import segment_rows_newest_first

    seen = 0

    def counted() -> Iterator[dict]:
        nonlocal seen
        for row in segment_rows_newest_first(path, whole=True, recorded=recorded):
            seen += 1
            yield row

    try:
        if _retained(path):  # marked since the sweep listed it, or damaged: raises
            return None
    except OSError:
        _LOGGER.warning("Expired segment %s kept: header unread", path.name)
        return None
    try:
        clear = not _session_touched_sensitive(counted())
        return seen, clear
    except OSError as exc:
        if exc.errno is None:
            return max(seen, 1), False
        _LOGGER.warning("Expired segment %s kept: unread", path.name, exc_info=True)
        return None
    except (TypeError, AttributeError):  # a row of a shape no writer makes
        return max(seen, 1), False


def _note_verdicts(base_dir: Path, stem: str, verdicts: Mapping[Path, _Verdict]) -> list[Path]:
    """Record what *verdicts* say of *stem*'s segments; return those that may then be removed.

    The caller holds *stem*'s lock and :func:`_record_lock`; see :func:`_may_be_anothers`.
    """
    record = _record_file(base_dir, stem)
    claimed = _claim_record(record)
    if claimed is None:
        return []
    head, known, owner = claimed
    if _may_be_anothers(base_dir, record, owner):  # an unlisted one with rows stays
        verdicts = {p: v for p, v in verdicts.items() if not v[0] or p.name in known}
    noted: dict[str, list[int]] = {}
    for path, (seen, clear) in verdicts.items():
        if not seen:
            continue  # no row of the chat's older history is in it
        entry = known.get(path.name)
        most = _most_rows(entry)
        if not (entry and most and len(entry) > 3):
            # Matches no file: were the segment to stay, a full read counts it.
            entry = [0, 0, max(seen, most), 0]
        # A clear one was read whole, so an older loss it recovered from goes.
        noted[path.name] = [*entry[:4], 1] if clear else [*entry[:4], 0, *entry[5:]]
    try:
        if noted:
            _write_record(record, head, {**known, **noted}, fsync=True, created_at=owner)
            # The names too: the unlink that follows must not outlive the note.
            fsync_dir(record.parent)
            fsync_dir(record.parent.parent)
    except OSError:
        _LOGGER.warning("Expired archive of %s kept: not noted", stem, exc_info=True)
        return []
    return list(verdicts)


def rotation_plan(
    base_dir: Path, live: Path, dropped: list[str], kept: list[str]
) -> tuple[int, int, str] | None:
    """What a rotation of *live* may record for the segment it is about to write.

    The segment's row count, its transient rows and the identity of the first row the live file
    keeps; ``None`` when the count would not add up with the full read's: a
    *dropped* line that read refuses or folds, earlier segments the record does
    not vouch for, or a *kept* row that read would drop as a copy of the newest
    archived one. The segment then stays out of the record until a full read
    has checked it.
    """
    from kiro_crew.history_projection import drop_persisted_tail_prefix

    rows = _segment_message_rows(dropped)
    staying = [row for row in map(message_row, kept) if row is not None]
    if not rows or not staying or (counts := segment_counts(rows)) is None:
        return None
    if rotated_row_count(base_dir, live.stem, live) is None:
        return None
    if any(not drop_persisted_tail_prefix(rows[-1:], [row]) for row in staying):
        return None
    return *counts, head_identity(staying[0])


def record_rotation(base_dir: Path, key: str, segment: Path, plan: tuple[int, int, str]) -> None:
    """Add *segment* to *key*'s record once its rotation has rewritten the live file."""
    record = _record_file(base_dir, key)
    _head, known = _load_record(record)
    stamp = _stamp(segment)
    if stamp is not None:
        on_disk = {name: e for name, e in known.items() if (segment.parent / name).exists()}
        _save_record(record, plan[2], {**on_disk, segment.name: [*stamp, *plan[:2]]}, sync=True)


def record_full_read(
    base_dir: Path, key: str, counts: list[tuple[Path, int, int]], first_live: dict
) -> None:
    """Record what a full read found: each segment's rows, all before *first_live*.

    For a read that met no row in two files. An archive older than the record
    is counted here, once, by the read that parsed it anyway.
    """
    segments = {path.name: [*stamp, *n] for path, *n in counts if (stamp := _stamp(path))}
    if len(segments) == len(counts):
        record = _record_file(base_dir, key)
        _save_record(record, head_identity(first_live), segments)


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
    """A digest of every field of *row*, so two rows match only when nothing differs.

    Not of what a rotation noted on it: an open tab saves its row back without that.
    """
    text = json.dumps(without_own_record(row), sort_keys=True, ensure_ascii=False, default=str)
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


def _digest_lines(lines: Iterable[str], *, pause: float = 0.0) -> _DigestEntry:
    """The first row's instant and every row's whole-row digest, for *lines*.

    With *pause*, sleeps that long after each ``_DIGEST_CHUNK_ROWS`` lines.
    """
    first: float | None = None
    seen_row = False
    digests: set[bytes] = set()
    for index, line in enumerate(lines):
        if pause and index and index % _DIGEST_CHUNK_ROWS == 0:
            time.sleep(pause)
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
        if not is_rotate_header(header):
            return None
        entry = _digest_lines(records)
    if key is not None and _segment_key(path) == key:
        _digest_memo[key] = entry
    return entry


#: A segment with more rows than this is digested on a background thread, so the
#: rotation that wrote it does not hold the transcript lock for it: the first
#: rotation of a chat that never rotated moves its whole history (12,000 rows cost
#: some 300 ms of digests). A rotation that runs before the digests land reads the
#: segment back.
_REMEMBER_INLINE_ROWS = 2_000
#: The background digests sleep this long after each chunk of rows, so the event
#: loop is not left waiting on the GIL while they run: they are needed only by
#: the next rotation, which is a whole ``_SESSION_MAX_BYTES`` of rows away.
_DIGEST_CHUNK_ROWS = 200
_DIGEST_PAUSE_SECS = 0.02


def remember_segment(path: Path | None, lines: Sequence[str]) -> None:
    """Hold the digests of the segment a rotation just wrote, so no later one reads it back."""
    if path is None or (key := _segment_key(path)) is None:
        return
    segment = path

    def _remember() -> None:
        _digest_memo[key] = _digest_lines(lines)

    def _remember_large() -> None:
        _digest_memo[key] = _digest_lines(lines, pause=_DIGEST_PAUSE_SECS)
        # A segment this large is a long chat's history, which "load earlier" pages
        # into: its row index is built here, while the file is in the page cache,
        # rather than by the first such page.
        from kiro_crew.history_archive_rows import warm_row_offsets

        warm_row_offsets(segment)

    if len(lines) <= _REMEMBER_INLINE_ROWS:
        _remember()
    else:
        threading.Thread(target=_remember_large, name="archive-digests", daemon=True).start()


def already_archived(base_dir: Path, key: str, dropped: Sequence[str]) -> set[int]:
    """The indexes :func:`archived_copies` returns, without the segments."""
    return archived_copies(base_dir, key, dropped)[0]


def _may_hold(segments: Sequence[Path], line: str, oldest: float | None) -> bool:
    """Whether a segment :func:`archived_copies` walks may hold the row of *line*.

    False only when none has the bytes of the row's id. It answers without parsing
    the segments: after a restart none is in the memo, and the newest can be a long
    chat's whole history. An id JSON can spell in more than one way, or a segment
    that cannot be read, answers True, and the caller compares whole rows.
    """
    mid = (_line_row(line) or {})["meta"]["mid"]
    if not isinstance(mid, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", mid):
        return True
    for path in reversed(segments):
        try:
            with open(path, "rb") as handle:
                header = json.loads(handle.readline(_SEGMENT_RECORD_CAP))
                # As the walk does: a compaction's rows neither match nor end it.
                if not is_rotate_header(header):
                    continue
                with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as view:
                    if view.find(mid.encode("ascii")) >= 0:
                        return True
                row = _line_row(handle.readline(_SEGMENT_RECORD_CAP).decode("utf-8"))
        except (OSError, ValueError, RecursionError):
            return True
        first = _instant(row.get("ts")) if row is not None else None
        if first is not None and oldest is not None and first <= oldest:
            return False
    return False


def archived_copies(
    base_dir: Path, key: str, dropped: Sequence[str]
) -> tuple[set[int], list[Path]]:
    """Indexes of the leading *dropped* lines whose rows a ``rotate`` segment of *key* holds.

    With them, the segments that hold those rows (a save's rotation marks them
    ``retain``, :func:`retain_segments`).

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
    segments = rotated_segment_paths(base_dir, key)
    if not segments:
        # A chat's first rotation has nothing to compare against; digesting every
        # dropped row would only cost time (seconds for a chat that never rotated).
        return set(), []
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
    if wanted and not _may_hold(segments, dropped[0], oldest):
        return set(), []  # Only a leading run counts, and its first row is in none.
    found: set[int] = set()
    holder: dict[int, Path] = {}
    for path in reversed(segments if wanted else []):
        try:
            entry = _segment_digests(path)
        except (OSError, ValueError, RecursionError):
            continue
        if entry is None:
            continue
        first, digests = entry
        for digest in [d for d in wanted if d in digests]:
            for index in wanted.pop(digest):
                found.add(index)
                holder[index] = path
        if not wanted or (first is not None and oldest is not None and first <= oldest):
            break
    leading = 0
    while leading in found:
        leading += 1
    if 0 < leading < len(dropped) and not _has_mid(row := _line_row(dropped[leading])):
        # The read folds an id-less row only when the new segment opens with the
        # newest segment's rows, the copy a crash before the live rewrite leaves.
        leading = _newest_segment_start(base_dir, key, dropped, leading, row)
    return set(range(leading)), sorted({holder[i] for i in range(leading)})


def segment_with_other_rows(
    paths: Sequence[Path], dropped: Sequence[str], kept: Sequence[str]
) -> tuple[Path, str, int | None] | None:
    """The first of *paths* that holds more than *dropped*, the rows a mark is for.

    With its :func:`_segment_key`, and how many of the leading *kept* rows must leave
    the live file too before it holds no other row: ``None`` when it has rows the live
    file lacks. One with a line that does not read is such a segment: what that line
    held is not known, and a mark would keep a chat's reads failing on it for good.
    A segment marked before is passed over. Raises as
    :func:`retain_segments` does for one that cannot be read.
    """
    leaving: frozenset | None = None
    for path in paths:
        if _retained(path):
            continue
        key, entry = _segment_key(path), _segment_digests(path)
        if key is None or entry is None:
            raise OSError(f"archive segment {path.name} could not be read")
        if leaving is None:
            leaving = _digest_lines(dropped)[1]
        others = set(entry[1] - leaving)
        if not others:
            if _every_line_reads(path):
                continue
            return path, key, None
        for index, line in enumerate(kept):
            row = _line_row(line)
            if row is not None:
                others.discard(_whole_row_digest(row))
            if not others:
                return path, key, index + 1
        return path, key, None
    return None


def _every_line_reads(path: Path) -> bool:
    """Whether a full read of the chat gets past each line of the segment at *path*."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        return all(isinstance(json.loads(line), dict) for line in lines if line.strip())
    except (ValueError, RecursionError):
        return False


def retain_segments(base_dir: Path, key: str, paths: Sequence[Path]) -> None:
    """Mark each of *paths*, ``rotate`` segments of *key*, ``"retain": true``.

    For a save's rotation that leaves out the rows these segments already hold:
    they must then outlive archive retention, as the segment the save cuts does.
    The headers are on disk, by name too, when this returns: the caller then removes
    the live copy. The header is rewritten, so the file's mtime is now and a sweep
    that listed it earlier does not find it due when it checks again under
    the chat's lock; later sweeps read the mark. The record keeps each
    rewritten segment's row count under its new size and mtime. The caller
    holds *key*'s transcript lock. Raises ``OSError`` or ``ValueError`` when a
    segment cannot be read, is not a ``rotate`` segment, or cannot be rewritten.
    """
    record = _record_file(base_dir, key)
    head, known = _load_record(record)
    moved: dict[str, list[int]] = {}
    for path in paths:
        if _retained(path):
            continue
        before = _stamp(path)
        with open(path, "rb") as handle:
            data = handle.read()
        first, newline, rest = data.partition(b"\n")
        header = json.loads(first)
        if not is_rotate_header(header):
            raise ValueError(f"{path.name} is not a rotate segment")
        header["retain"] = True
        # The line ending stays as written (CRLF from a Windows text-mode write).
        ending = b"\r" if first.endswith(b"\r") else b""
        content = json.dumps(header).encode("utf-8") + ending + newline + rest
        atomic_write(path, content, fsync=True, mode=OWNER_ONLY_FILE_MODE)
        entry, after = known.get(path.name), _stamp(path)
        counted = isinstance(entry, list) and len(entry) in _ENTRY_LENGTHS
        if entry and counted and entry[:2] == before and after:
            moved[path.name] = [*after, *entry[2:4]]
    if moved:
        _save_record(record, head, {**known, **moved}, sync=True)
    if paths:
        # Also when all were marked before: that call may have failed at this step.
        fsync_dir(record.parent.parent)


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
            if not is_rotate_header(header):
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
        if not is_rotate_header(header):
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

    Before a segment goes, the chat's record notes whether it is clear
    (:func:`_note_verdicts`); one that could not be judged or noted stays for the next
    sweep. Each is judged before the last hold, since that reads it whole; one that
    changed by then stays too, and so does one whose recorded row count did.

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
                judged: dict[Path, tuple[list[int] | None, _Verdict]] = {}
                recorded = recorded_rows(sessions_dir, stem)
                for path in paths:
                    # Read with no lock, so a message to this chat does not wait for it;
                    # the last hold drops a segment that changed. Windows refuses a
                    # chat's delete while its segment is open, so it reads under the lock.
                    with log._locked(stem) if IS_WINDOWS else contextlib.nullcontext():
                        if not _still_older([path], cutoff):
                            continue
                        stamp = _stamp(path)
                        if verdict := _judge_segment(path, recorded.get(path.name, 0)):
                            judged[path] = stamp, verdict
                with log._locked(stem):
                    due = [p for p in _still_older(paths, cutoff) if p in judged]
                    due = [p for p in due if judged[p][0] == _stamp(p)]
                    now = recorded_rows(sessions_dir, stem)
                    due = [p for p in due if now.get(p.name, 0) == recorded.get(p.name, 0)]
                    if not due:
                        continue
                    kept = _search_rows_kept(log, stem, index, vectors)
                    if kept is not None:
                        _LOGGER.warning("Expired archive of %s kept: %s not dropped", stem, kept)
                        continue
                    with _record_lock(paths[0].parent):
                        verdicts = {p: judged[p][1] for p in due}
                        removed += _unlink_all(_note_verdicts(sessions_dir, stem, verdicts))
                    log._invalidate_cache(stem)
            except HistoryLockTimeout:
                _LOGGER.info("Expired archive of %s kept until the next sweep: chat busy", stem)
            except OSError:
                _LOGGER.warning("Expired archive of %s kept: not noted", stem, exc_info=True)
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
            # The delete stopped before this. A copy that a merge retired has no
            # transcript either, but keeps its segments here, and so its record.
            if not archive_segments_listed(aside.parent, transcript.stem):
                deleted = _identity(owner.get("created_at"))
                forget_rotated_record(aside.parent, transcript.stem, deleted)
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
