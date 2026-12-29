"""The ``[SCRATCH MOVED]`` note: a resumed chat's ``$KIROCREW_SCRATCH`` is a new directory.

A resume rejoins the directory the chat had (``agent_scratch_trees.recorded_tree``)
unless the sweep reclaimed it or the ownership check refused it. Then the chat
starts in a fresh directory, while its history still names paths under the old
one, which the sandbox now refuses (``EPERM`` on macOS, ``EROFS`` on Linux). The
allocation records the move (:func:`note_moved`) and the chat's next turn carries
one line naming the old path, the new path and the rescue folder that holds any
git work saved from the old tree.

Rules the note is held to:

* **Once.** Built into one turn; kept only when that turn lands (:func:`settle`,
  called from ``delivery_records``), else the next turn carries it again.
* **Gateway paths only.** Both paths and the rescue folder come from the
  allocation, never from the session, and lose any bracket or line break.
* **In memory.** A gateway restart before the next turn drops it.
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from pathlib import Path

#: The opener the note starts with (``context_blocks`` books it as ``scratch_moved``).
SCRATCH_MOVED_HEADER = "[SCRATCH MOVED]"

#: Sessions whose note is kept, oldest evicted.
_PENDING_SESSIONS = 512

_UNSAFE = re.compile(r"[\[\]\r\n]")

_LOCK = threading.Lock()
#: Notes waiting for a turn, by session key.
_PENDING: OrderedDict[str, str] = OrderedDict()
#: Notes a turn built, waiting for its settle.
_BUILT: OrderedDict[str, str] = OrderedDict()


def _plain(path: Path) -> str:
    return _UNSAFE.sub("", str(path))


def note_moved(session_key: str, old: Path, new: Path, rescue: Path) -> None:
    """Record that *session_key* resumed in *new*, not in its earlier *old*."""
    if not session_key or old == new:
        return
    text = (
        f"{SCRATCH_MOVED_HEADER} $KIROCREW_SCRATCH is now {_plain(new)}. The earlier "
        f"{_plain(old)} is gone or refused: do not use paths under it. Git work saved "
        f"from it, if any, is in {_plain(rescue)}.\n\n"
    )
    with _LOCK:
        _BUILT.pop(session_key, None)
        _PENDING.pop(session_key, None)
        _PENDING[session_key] = text
        while len(_PENDING) > _PENDING_SESSIONS:
            _PENDING.popitem(last=False)


def turn_block(session_key: str | None) -> str:
    """The note this turn's prompt carries, or ``""``."""
    if not session_key:
        return ""
    with _LOCK:
        text = _PENDING.pop(session_key, None)
        if text is None:
            return _BUILT.get(session_key, "")  # a second build of the same turn
        _BUILT[session_key] = text
        while len(_BUILT) > _PENDING_SESSIONS:  # a caller that never settles
            _BUILT.popitem(last=False)
        return text


def settle(session_key: str | None, *, landed: bool) -> None:
    """Drop the note once its turn landed; put it back for the next turn otherwise."""
    if not session_key:
        return
    with _LOCK:
        text = _BUILT.pop(session_key, None)
        if text is not None and not landed and session_key not in _PENDING:
            _PENDING[session_key] = text
