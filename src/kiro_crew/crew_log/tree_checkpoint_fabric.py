"""The session tree's checkpoint with the Runtime Fabric on: how a start reads the units it
is behind on, and when the file is written. Loads only on.

A unit's position (``session_tree_projection_checkpoint.ScanIdentity``) says how much of its
log the held decisions and spawns answer for; a start reads what is behind it, or the whole
log without one. Few logs hold an entry of the tree, so those bytes are searched for its three
types and decoded only when one may be there.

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

from kiro_crew.crew_log.errors import CrewLogError
from kiro_crew.crew_log.schema import KIND_SESSION, MAX_ENTRY_BYTES, parse_header
from kiro_crew.crew_log.store import (
    ResumePoint,
    _parses_to_object,
    _read_header_line,
    _seq_of,
    log_exception_text,
    read_cuts,
)
from kiro_crew.crew_log.store_retention import _SPAWNED_TYPE, _TREE_EDGE_TYPES, _type_needles

if TYPE_CHECKING:
    from kiro_crew.crew_log.session_tree_projection import SessionTreeProjection

logger = logging.getLogger(__name__)

#: The least time between two saves of one tree, in seconds. The whole file is written each
#: time, and it grows with the units, so a save a second is most of what the log's folder writes.
SAVE_EVERY_SECS: Final[float] = 15.0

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
