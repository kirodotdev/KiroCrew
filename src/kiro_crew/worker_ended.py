"""A person stopped or closed a conductor's worker: the ledger reads it at once.

A worker that is not running reads as at work until the quiet window ends
(``work_ledger.is_stale``), because a silent worker may only be between turns. A
person's Stop or close leaves no such doubt, so it is noted here (:func:`note`) and the
window is skipped (:func:`by_person`). Its conductor is told
(``undelivered_call_watch.tell_person_ended``), and the stall wake says who ended the
work, since a conductor that reads only "idle" would start the stopped work again.

The note ends when the worker's next turn starts, a Continue of the stopped one included
(:func:`forget`). A stop or close by an agent, an app or the idle sweep is not noted, and
neither is a session that is nobody's worker.

The readers run on the event loop, so they read memory only. A note that names its item is
also kept in ``<data home>/work-ledger/ended-by-person.json`` (:func:`save`), which the next
gateway reads once, off the loop, as it starts (:func:`load`). Without it a restart before
the conductor was told, as while its crew is paused, would leave only the silence.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final
from uuid import uuid4

from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
from kiro_crew.config.paths import data_home
from kiro_crew.session_ledger_layout import ledger_key

logger = logging.getLogger(__name__)

STOPPED: Final = "stopped"
CLOSED: Final = "closed"

#: Said in the wake itself, so the conductor reads it when it acts on the stall.
ASK_FIRST: Final = "(ask that person before you send this work again)"

#: Notes kept, the oldest dropped first: a worker whose item closed leaves its own behind.
_MAX_NOTES = 512


@dataclass(eq=False)
class Ended:
    """How a person ended a worker's run."""

    how: str
    #: Tells this Stop from the next. Not a time: two can fall in one clock tick.
    event_id: str
    #: The item it worked on, once read: a later item of the same worker is not this one.
    item_id: str = ""

    @property
    def field(self) -> str:
        """``stopped_by=person`` or ``closed_by=person``, as the wake spells it."""
        return f"{self.how}_by=person"


_ended: dict[str, Ended] = {}
#: The workers that ran before the file was read: their notes in it are over.
_ran: set[str] = set()
_loaded_from: Path | None = None
#: The last write was refused: the next turn that starts writes again (:func:`forget`).
_unsaved = False
#: Guards the three above, never held over file work: the event loop takes it.
_lock = threading.Lock()
#: Held over a read or write of the file, so the last write has the newest notes.
_file_lock = threading.Lock()
#: The startup read, held so the loop does not drop it before it ran.
_loading: "set[asyncio.Task[None]]" = set()


def note(worker_key: str, how: str) -> Ended:
    """Note that a person ended *worker_key*'s run. ON THE LOOP, before the stop awaits."""
    key = ledger_key(worker_key)
    ended = Ended(how, uuid4().hex)
    with _lock:
        _ended.pop(key, None)
        _ended[key] = ended
        _drop_oldest()
    return ended


def _drop_oldest() -> None:
    """Keep the newest ``_MAX_NOTES``, and log what goes. Caller holds ``_lock``."""
    while len(_ended) > _MAX_NOTES:
        key = next(iter(_ended))
        ended = _ended.pop(key)
        logger.warning(
            "over %d workers stopped or closed by a person: the oldest, %s (item %s), is "
            "forgotten, so its conductor may start that work again",
            _MAX_NOTES,
            key,
            ended.item_id or "not read yet",
        )


def forget(worker_key: str, ended: Ended | None = None) -> None:
    """Drop *worker_key*'s note, or only *ended* when given: a newer one stays."""
    key = ledger_key(worker_key)
    with _lock:
        held = _ended.get(key)
        if ended is not None and held is not ended:
            return
        if _loaded_from is None and len(_ran) < _MAX_NOTES:  # A failed read may last.
            _ran.add(key)
        _ended.pop(key, None)
    if not _unsaved and (held is None or not held.item_id):
        return  # The file is right as it is.
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        save()
    else:
        loop.run_in_executor(None, save)


def by_person(item: Any) -> Ended | None:
    """The person's Stop or close *item*'s worker has not run since, or ``None``."""
    if item.worker_instance_id or not item.worker_session_key:
        return None  # A peer's session key names nothing here.
    ended = current(item.worker_session_key)
    return ended if ended is not None and ended.item_id in ("", item.item_id) else None


def current(worker_key: str) -> Ended | None:
    """*worker_key*'s note while it stands."""
    return _ended.get(ledger_key(worker_key))


def _path() -> Path:
    return data_home() / "work-ledger" / "ended-by-person.json"


def save() -> bool:
    """Write the notes that name their item. BLOCKING. ``False`` when the disk refused it:
    the notes hold until a restart, and the next write stores them all."""
    global _unsaved
    with _file_lock:
        try:
            _read_once()
            _write()
        except OSError:
            logger.warning("who a person stopped or closed could not be saved", exc_info=True)
            _unsaved = True
        else:
            _unsaved = False
        return not _unsaved


def load() -> None:
    """Take over the notes of the gateway that ran before. BLOCKING. Never raises."""
    with _file_lock:
        try:
            _read_once()
        except OSError:
            logger.warning("who a person stopped or closed could not be read", exc_info=True)


async def startup_load(_app: Any = None) -> None:
    """The gateway's startup hook: start :func:`load` in a worker thread and return."""
    task = asyncio.create_task(asyncio.to_thread(load))
    _loading.add(task)
    task.add_done_callback(_loading.discard)


def _read_once() -> None:
    """Add the file's notes to memory, once per data home. Caller holds ``_file_lock``.

    Raises ``OSError`` for a file that is there and cannot be read, so that no write
    replaces it.
    """
    global _ended, _loaded_from, _unsaved
    path = _path()
    if _loaded_from == path:
        return
    try:
        kept = _parse(json.loads(read_bytes_with_retry(path).decode("utf-8")))
    except FileNotFoundError:
        kept = {}
    except ValueError:
        logger.warning("%s is damaged and is not read", path)
        kept = {}
    with _lock:
        over = _ran & kept.keys()
        # Oldest first, which :func:`note` drops first: the file's, then this gateway's.
        older = {k: e for k, e in kept.items() if k not in over and k not in _ended}
        _ended = {**older, **_ended}
        _drop_oldest()
        _ran.clear()
        _loaded_from = path
    if over:
        _unsaved = True  # Refused here, it is written with the next turn that starts.
        _write()
        _unsaved = False


def _parse(raw: Any) -> dict[str, Ended]:
    """The whole notes in *raw*; anything else in it is left out."""
    out: dict[str, Ended] = {}
    for key, note_ in list(raw.items())[-_MAX_NOTES:] if isinstance(raw, dict) else ():
        fields = note_ if isinstance(note_, dict) else {}
        how, event_id, item_id = (fields.get(f) for f in ("how", "event_id", "item_id"))
        if how not in (STOPPED, CLOSED):
            continue
        if isinstance(event_id, str) and event_id and isinstance(item_id, str) and item_id:
            out[key] = Ended(how, event_id, item_id)
    return out


def _write() -> None:
    """Store the notes that name their item. Caller holds ``_file_lock``."""
    with _lock:
        notes = {
            key: {"how": e.how, "event_id": e.event_id, "item_id": e.item_id}
            for key, e in _ended.items()
            if e.item_id
        }
    path = _path()
    if not notes and not path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps(notes) + "\n", mode=0o600, restrict_to_owner=True, newline="\n")
