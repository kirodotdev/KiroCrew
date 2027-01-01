"""The session tree's checkpoint with the Runtime Fabric on: how far each unit's log was
read, and when the file is written. Loads only on.

A unit's position (``session_tree_projection_checkpoint.ScanIdentity``) says how much of its
log the held decisions and spawns answer for; a start reads what is behind it. Few logs hold
an entry of the tree, so those bytes are searched for its three types and decoded only when
one may be there. The folding thread moves a unit's position along with its savepoint, so the
start after a run finds one for every unit the run finished.

The file is a cache: one that is late costs the next start the units it lacks. So it is
rewritten at most once in :data:`SAVE_EVERY_SECS`, and once more at a clean stop.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final
from weakref import WeakKeyDictionary

from kiro_crew.config.paths import data_home
from kiro_crew.crew_log.checkpoint import MIN_ADVANCE_ENTRIES
from kiro_crew.crew_log.errors import CrewLogError
from kiro_crew.crew_log.schema import KIND_SESSION, MAX_ENTRY_BYTES, parse_header
from kiro_crew.crew_log.store import (
    ResumePoint,
    _checked_crew_log_root,
    _parses_to_object,
    _read_header_line,
    _seq_of,
    log_exception_text,
    read_cuts,
)
from kiro_crew.crew_log.store_paths import _segment_first_seq
from kiro_crew.crew_log.store_retention import _SPAWNED_TYPE, _TREE_EDGE_TYPES, _type_needles
from kiro_crew.session_ledger import _store_name

if TYPE_CHECKING:
    from kiro_crew.crew_log.session_tree_projection import SessionTreeProjection

logger = logging.getLogger(__name__)

#: The least time between two saves of one tree, in seconds. The whole file is written each
#: time, and it grows with the units, so a save a second is most of what the log's folder writes.
SAVE_EVERY_SECS: Final[float] = 15.0

#: The most entries :func:`follow` reads at once. More than one savepoint's worth, so a pass
#: that missed (a file that grew during the read) can be made up for by the next.
FOLLOW_ENTRIES: Final = 4 * MIN_ADVANCE_ENTRIES

#: The earliest next save of each live tree, on the monotonic clock.
_next_save: "WeakKeyDictionary[SessionTreeProjection, float]" = WeakKeyDictionary()

#: What every line of one of the tree's types contains, and hardly any other line.
_NEEDLES: Final = _type_needles(_TREE_EDGE_TYPES | {_SPAWNED_TYPE})


def read_as_bytes(
    sid: str,
    directory: Path,
    segments: "list[tuple[int, str]]",
    resume: "ResumePoint | None",
    spawned: int,
    cuts: "int | None",
    ident: "tuple[int, int, int, int]",
) -> Any:
    """``_read_unit``'s answer for a unit with no entry of the tree behind *resume* (in its
    whole log without one), or ``None``: the caller opens and decodes it.

    ``None`` also for what a decoding read answers in its own way: a header that does not
    prove the unit, a position whose record is not there, a line over the store's limit, a
    last line that is torn or no entry, a file or a cut counter that moved meanwhile.
    """
    names = [name for _first, name in segments]
    start, seq = (0, 0) if resume is None else (resume.offset, resume.seq)
    header: "bytes | None" = None
    last = b""
    # A position is in the newest segment: a log that rolled since has none to go on from.
    for name in names if resume is None else names[-1:]:
        ends = _first_and_last(directory / name, start)
        if ends is None or (start and _seq_of(ends[0]) != seq):
            return None
        header = header or ends[0]
        last, start = ends[1], 0
    if resume is not None:
        header = _read_header_line(directory / names[0])
    try:
        parse_header(_parses_to_object(header or b""), kind=KIND_SESSION, unit_id=sid)
    except CrewLogError:
        return None
    at = _seq_of(last)
    now = (directory / names[-1]).stat()
    if at is None or (now.st_size, now.st_mtime_ns) != ident[1:3] or read_cuts(directory) != cuts:
        return None
    held = (-1 if cuts is None else cuts, spawned)
    mark = (segments[0][0], segments[-1][0], ident[1] - len(last), at, *held, *ident)
    return SimpleNamespace(
        mark=mark, edge=None, spawns=[], cut=False, hit_cap=False, full=resume is None
    )


def _first_and_last(path: Path, start: int) -> "tuple[bytes, bytes] | None":
    """The first and the last line of *path* from byte *start* on, or ``None`` when a line
    there may be an entry of the tree, is over the store's limit or has no end."""
    first = last = rest = b""
    with open(path, "rb") as source:
        source.seek(start)
        while block := source.read(MAX_ENTRY_BYTES):
            lines = rest + block
            # Only a line begun in an earlier block can be longer than one block.
            head = lines.find(b"\n") + 1
            if not 0 < head <= MAX_ENTRY_BYTES or any(needle in lines for needle in _NEEDLES):
                return None
            end = lines.rfind(b"\n") + 1
            first = first or lines[:head]
            last = lines[lines.rfind(b"\n", 0, end - 1) + 1 : end]
            rest = lines[end:]
    return None if rest or not last else (first, last)


def _held_tree() -> "SessionTreeProjection | None":
    """This process's tree while it stands for the store in use: read from it, and not a
    failed seed's empty stand-in. Looked up, never loaded."""
    module = sys.modules.get("kiro_crew.crew_log.session_tree_projection")
    tree = getattr(module, "_projection", None)
    if tree is None or not tree.seeded_for_current_store or tree.seed_given_up:
        return None
    return tree


def follow(sid: str, seq: int, closed: bool) -> None:
    """Move *sid*'s position in the held tree to the end of its log: at its close, and when
    the folding thread's pass through *seq*, just made, wrote the unit's savepoint.

    This process is not a log's only writer, so the position moves on a read of the log,
    and only of what is behind the position. It stays where an entry of the tree may be
    there, where the files are not the ones it was taken from, and where more than
    :data:`FOLLOW_ENTRIES` are behind it; the next start reads on from it. No save is armed.
    """
    if not closed and seq < MIN_ADVANCE_ENTRIES:
        return
    from kiro_crew.crew_log.projection_session_memo import _session_memos

    held = _session_memos.get((str(data_home()), sid))
    if held is None or not (closed or held.bundle.saved_seq == held.bundle.last_seq):
        return
    tree = _held_tree()
    if tree is None:
        return
    with tree._lock:
        record, mark = tree._records.get(sid), tree._marks.get(sid)
    behind = held.bundle.last_seq - (0 if mark is None else mark[3])
    if record is None or behind > FOLLOW_ENTRIES:
        return
    try:
        read = _read_behind(sid, mark)
    except (OSError, LookupError, ValueError, CrewLogError):
        return
    with tree._lock:
        # Whatever takes held evidence of the unit away takes its position too, so one that
        # is not the one read from stands for evidence this read knows nothing of.
        if read is None or tree._marks.get(sid) is not mark or sid not in tree._records:
            return
        if mark is not None or not _holds_any(tree, record.slot, sid):
            tree._marks[sid] = read.mark
            tree._dirty = True


def _read_behind(sid: str, mark: "tuple[int, ...] | None") -> Any:
    """:func:`read_as_bytes` from *mark* on, or ``None`` where ``_read_unit`` would not go on
    from it. The files' identity is taken as it takes it."""
    directory = _checked_crew_log_root(KIND_SESSION) / _store_name(sid)
    segments = sorted((n, p.name) for p in directory.iterdir() if (n := _segment_first_seq(p)))
    stats = [(first, (directory / name).stat()) for first, name in segments]
    cuts = read_cuts(directory)
    older = hash(tuple((first, st.st_ino, st.st_size) for first, st in stats[:-1]))
    newest = stats[-1][1]
    ident = (newest.st_ino, newest.st_size, newest.st_mtime_ns, older & (2**63 - 1))
    if mark is None:
        return read_as_bytes(sid, directory, segments, None, 0, cuts, ident)
    same = (segments[0][0], segments[-1][0], cuts, ident[0], ident[3])
    if (mark[0], mark[1], mark[4], mark[6], mark[9]) != same or mark[7] > ident[1]:
        return None
    resume = ResumePoint(segment=segments[-1][1], offset=mark[2], seq=mark[3], cuts=mark[4])
    return read_as_bytes(sid, directory, segments, resume, mark[5], cuts, ident)


def _holds_any(tree: "SessionTreeProjection", slot: str, sid: str) -> bool:
    """Whether *tree* holds a decision or a spawn read from *sid*'s log. Caller holds the lock."""
    return (slot, sid) in tree._edges or any(s.sid == sid for s in tree._spawned.values())


def save_later(tree: "SessionTreeProjection", target: Path, epoch: int, root: str) -> bool:
    """Hold the save just armed until :data:`SAVE_EVERY_SECS` after the last one. ``False``
    when that is past: the caller saves as it does without this.

    On a thread of its own, because the maintenance pool has few and this one only waits. It
    ends with the process, and at once when the tree is given up (``_cancelled``).
    """
    now = time.monotonic()
    due = max(now, _next_save.get(tree, now))
    _next_save[tree] = due + SAVE_EVERY_SECS
    if due <= now:
        return False
    done: "Future[None]" = Future()

    def _wait_and_save() -> None:
        try:
            with tree._lock:
                tree._cancelled.wait_for(lambda: epoch != tree._cancel_epoch, timeout=due - now)
            tree._debounced_write(target, epoch, root)
        finally:
            done.set_result(None)

    threading.Thread(target=_wait_and_save, name="session-tree-save", daemon=True).start()
    tree._pending_write = done
    return True


def save_at_stop() -> None:
    """Write what the held tree has not saved yet, as the process ends. Never raises."""
    try:
        tree = _held_tree()
        if tree is not None and tree._dirty:
            tree.flush_checkpoint()
    except Exception:
        log_exception_text(logger, logging.DEBUG, "session tree checkpoint not saved at the stop")
