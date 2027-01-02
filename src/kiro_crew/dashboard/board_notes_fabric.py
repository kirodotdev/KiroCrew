"""What a gateway notes in a board's directory for its next start. Runtime fabric only.

Two files, each with one item id a line, name the items a stop would leave unfinished:
:data:`SETTLES`, whose writes may be in the store and not in the crew log
(:mod:`~kiro_crew.dashboard.handlers.work_unrecorded_fabric`), and :data:`CLOSES`, whose
workers' chats are owed a close (:mod:`~kiro_crew.dashboard.worker_closes_fabric`). Every
caller holds the board's lock, but for a start's first look (:func:`of_boards`) and a close
that ended (:func:`strike`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Container, Iterable
from typing import Any

from kiro_crew import session_ledger
from kiro_crew.atomic_write import append_line, atomic_write
from kiro_crew.dashboard.handlers import work_ledger as routes

logger = logging.getLogger(__name__)

work_ledger = routes.work_ledger

#: The items a settle is writing, and those a batch a stop cut short had written.
SETTLES = "settles.log"

#: The accepted items whose workers' chats are not closed yet.
CLOSES = "closes.log"

#: Held over each change of a file, as not every one is made under the board's lock.
_WRITING = threading.Lock()


def open_boards(state: Any) -> dict[str, Any]:
    """The chats open here, each by the key of the board it conducts, if it conducts one."""
    from kiro_crew.dashboard.chat_utils import effective_session_key

    slots: dict[str, Any] = {}
    for slot in list(state._slots.values()):
        slots.setdefault(session_ledger.ledger_key(effective_session_key(slot)), slot)
    return slots


def add(key: str, name: str, item_ids: Iterable[str]) -> None:
    """Name *item_ids* in file *name* of *key*'s board, on disk when this returns. BLOCKING."""
    lines = "\n".join(item_ids)
    if lines:
        with _WRITING:
            append_line(work_ledger.conductor_dir(key) / name, lines, fsync=True)


def read(key: str, name: str) -> list[str]:
    """The ids file *name* of *key*'s board names, each once. BLOCKING. None without a board
    or a file; an I/O fault raises. A line a stop tore names no item."""
    try:
        path = work_ledger.conductor_dir(key) / name
        text = path.read_text(encoding="utf-8", errors="replace")
    except (routes.WorkLedgerError, FileNotFoundError):
        return []
    return list(dict.fromkeys(text.splitlines()))


def of_boards(keys: Iterable[str], name: str) -> dict[str, list[str]]:
    """:func:`read` for each board of *keys* whose file *name* names any. BLOCKING. A file
    that cannot be read now is left to a later start."""
    found: dict[str, list[str]] = {}
    for key in keys:
        try:
            ids = read(key, name)
        except OSError:
            logger.warning("%s of %s could not be read", name, key, exc_info=True)
            continue
        if ids:
            found[key] = ids
    return found


def keep(key: str, name: str, item_ids: Container[str]) -> None:
    """Take all but *item_ids* out of file *name* of *key*'s board. BLOCKING."""
    _leave(key, name, item_ids.__contains__)


def strike(key: str, name: str, item_ids: Container[str]) -> None:
    """Take *item_ids* out of file *name* of *key*'s board, and no other's: a second gateway
    on this store may have named those. BLOCKING. Needs no board's lock: hundreds of
    workers' reports may be waiting for it."""
    _leave(key, name, lambda named: named not in item_ids)


def _leave(key: str, name: str, stays: Callable[[str], bool]) -> None:
    """Leave only the ids that *stays* accepts in the file, and no file without any. Not
    synced, and a failure is only logged: the next start then looks at an item once too
    often."""
    try:
        path = work_ledger.conductor_dir(key) / name
        with _WRITING:
            named = read(key, name)
            left = [item_id for item_id in named if stays(item_id)]
            if not left:
                path.unlink(missing_ok=True)
            elif left != named:
                lines = "".join(f"{item_id}\n" for item_id in left)
                atomic_write(path, lines, mode=0o600, restrict_to_owner=True)
    except (routes.WorkLedgerError, OSError):
        logger.warning("%s of %s was not rewritten", name, key, exc_info=True)
