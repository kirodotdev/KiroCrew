"""What each schedule's fire sent and how its wake ended: ``pending.json`` of the store.

A fire writes the event it is about to send as its job's *pending* event before it sends, so
a failed send, or a restart between the write and the send, sends that same id again and
never a second one. The Receiver reports the wake's end through ``ChatWakes.ended``, which
moves the pending id to *ended* with its outcome: a second report of it is the same
outcome, and a report of an older id is stale.

Every change reads the file again under a lock beside it, edits a copy and writes it before
anyone here sees it (:func:`update`), so two gateways on one data home keep each other's
rows, and a write that fails changes nothing. A file that exists but cannot be read is never
written over.

The file is new: an older build never opens it, and an existing store with no such file
loads as one whose jobs sent nothing yet.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

FILE_NAME = "pending.json"


@dataclass(frozen=True)
class Row:
    """One job's row. Every field may be missing on disk and reads as its default."""

    #: The event its fire sent, or is about to send, that no report ended yet.
    pending: str = ""
    #: When the store first took that event (``time.time``); 0 while it is not known.
    sent: float = 0.0
    #: The delivery id the store answered for it: what an unsigned row of it settles.
    delivery: str = ""
    #: The last event whose end was reported, and that report's outcome.
    ended: str = ""
    outcome: dict[str, Any] = field(default_factory=dict)
    #: Whether the fire judged *pending* against policy before it sent it. False, or a row
    #: an older build wrote, means the Receiver judges it when it takes the wake.
    checked: bool = False


def _row_of(raw: object) -> Row | None:
    if not isinstance(raw, dict):
        return None
    texts = {name: raw.get(name, "") for name in ("pending", "delivery", "ended")}
    sent, outcome = raw.get("sent", 0.0), raw.get("outcome", {})
    if not all(isinstance(value, str) for value in texts.values()):
        return None
    checked = raw.get("checked") is True
    if (
        isinstance(sent, bool)
        or not isinstance(sent, (int, float))
        or not isinstance(outcome, dict)
    ):
        return None
    return Row(sent=float(sent), outcome=dict(outcome), checked=checked, **texts)


def read_json(path: Path) -> dict[str, Any]:
    """The JSON object in *path*: {} when there is none. Raises ``OSError`` when the file
    exists but cannot be read or holds no object. Blocking."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except UnicodeDecodeError as exc:
        raise OSError(f"{path.name} is not text") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise OSError(f"{path.name} cannot be parsed") from exc
    if not isinstance(data, dict):
        raise OSError(f"{path.name} holds no object")
    return data


def update(path: Path, change: Callable[[dict[str, Any]], T]) -> tuple[T, dict[str, Any]]:
    """Read *path* again under the lock beside it, let *change* edit that copy, and write it
    when it changed: *change*'s answer and the object as it is now. Raises what *change*
    raises, and ``OSError`` when the file cannot be read or written: nothing is written
    then. Blocking: call it off the event loop."""
    from kiro_crew import platform_compat
    from kiro_crew.atomic_write import atomic_write

    path.parent.mkdir(parents=True, exist_ok=True)
    with platform_compat.open_lock_file(path.with_name(path.name + ".lock")) as fd:
        with platform_compat.file_lock(fd, exclusive=True):
            data = read_json(path)
            before = json.dumps(data, sort_keys=True)
            answer = change(data)
            text = json.dumps(data, sort_keys=True)
            if text != before:
                atomic_write(path, text, restrict_to_owner=True)
    return answer, data


class PendingRows:
    """The rows as last read or written here, ``{job: Row}``. Anything unreadable at load is
    no row; a write never replaces a file that cannot be read."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self.rows: dict[str, Row] = {}

    def load(self) -> None:
        """Blocking."""
        try:
            data = read_json(self._path)
        except OSError:
            logger.warning("chat wakes: %s is unreadable; pending wakes start again", self._path)
            return
        self.rows = _rows_of(data)

    def update(self, change: Callable[[dict[str, Row]], T]) -> T:
        """Let *change* edit the rows as they are on disk now, write them, and only then
        show them in :attr:`rows`: its answer. Raises what *change* raises, and
        ``OSError``. Blocking."""

        def edit(data: dict[str, Any]) -> T:
            draft = _rows_of(data)
            answer = change(draft)
            data.clear()
            data.update({job: asdict(row) for job, row in draft.items()})
            return answer

        answer, data = update(self._path, edit)
        self.rows = _rows_of(data)
        return answer

    def row(self, job: str) -> Row:
        return self.rows.get(job) or Row()

    def read(self) -> dict[str, Row]:
        """The rows on disk now, without keeping them here. Raises ``OSError`` when the
        file exists but cannot be read. Blocking."""
        return _rows_of(read_json(self._path))


def _rows_of(data: dict[str, Any]) -> dict[str, Row]:
    rows = {}
    for job, raw in data.items():
        row = _row_of(raw)
        if row is not None:
            rows[str(job)] = row
    return rows


def keep(rows: dict[str, Row], jobs: set[str]) -> None:
    """Drop the rows of jobs that are gone and that wait for no end."""
    for job in [job for job, row in rows.items() if job not in jobs and not row.pending]:
        del rows[job]
