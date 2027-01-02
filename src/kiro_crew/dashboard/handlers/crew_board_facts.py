"""What the Crew page's board is made from, and how a change of each input is found.

The page asks for its board every few seconds and nearly always gets what it already shows.
``handlers.work_ledger_board`` therefore keeps the board it built last
(:mod:`kiro_crew.dashboard.prepared_view`) and sends it again while every input still reads
as its build read it. The inputs, who writes each one, and what finds a write:

* **The ledger**: header, dirty marker, items, event logs. Written by this process, by
  ``kirocrew ledger-sweep`` and by a person's editor. :func:`note_ledger` notes each file by
  its own stamp and both folders by their names, so a file that is replaced, edited in place,
  added or removed shows, and it asks the store again whether the folder is its own. The
  build then lists the items with ``fresh``: it never takes a walk begun before the notes.
* **Undelivered calls and bindings.** The same writers. One stamp for each file a build
  reads, also when the file is absent.
* **Remote workers.** The puller replaces a worker's record at each pull, and a pull counts
  for a bounded time only. So the board's own reading is taken again, not the file's stamp.
* **The conductor's crew log**: offered answers, pull request facts. Appended by this process
  and its children. What the board shows of the two folds is read again through the folds'
  own caches, which ask the log's files. The log's stamp is no use here: a working conductor
  moves it all the time, and hardly any line of it is on the board.
* **Slots, turns, sub-agents, jobs, loops, the patrol, a person's Stop.** The memory of this
  process, and the clock: an item goes stale and a loop's budget ends with no write at all.
  :func:`board_now` reads them, a kept board asks it again on every request, and that is why
  the board needs no end time.
* **The masking rules**, through ``view_facts.note_redaction``.

A file or folder of the ledger that is there and cannot be read for a moment is left out of the
board, and nothing about it changes when that ends. The store tells the build
(``work_ledger.telling_unread``), and such a board is sent once.

The rows are drawn from the :class:`BoardNow` value alone, never from a slot, so nothing live
can reach a row without being asked about again.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable, Iterable, Mapping
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple

from kiro_crew import session_ledger, work_ledger
from kiro_crew.dashboard.handlers.work_ledger import (
    _find_slot,
    _slot_closed,
    _slot_loop_held,
    _slot_looping,
    _slot_open,
)
from kiro_crew.dashboard.read_facts import ReadFacts
from kiro_crew.dashboard.session_activity import (
    SessionActivity,
    session_activity,
    session_activity_for_key,
    session_execution_active,
    session_known_execution_active,
    session_work_pending,
)


class ItemNow(NamedTuple):
    """What a board says of one item's worker at this moment."""

    #: ``running`` / ``idle`` / ``closed``.
    alive: str
    stale: bool
    #: Idle, and its worker's own loop will wake it (waiting on CI): the page reads it as
    #: working, not waiting. A running turn keeps its own reading.
    looping: bool
    #: Whether its worker's turn runs, told only where a board shows it: on an open item
    #: the conductor asked the person about.
    turn_running: bool


class BoardNow(NamedTuple):
    """Everything on a board that no file holds."""

    conductor_open: bool
    conductor_working: bool
    #: The conductor's patrol, in ``conductor_mode_run.patrol_of``'s words.
    patrol: str
    items: dict[str, ItemNow]


def item_now(
    state: Any,
    item: work_ledger.WorkItem,
    *,
    activity: Callable[[str], tuple[SessionActivity, ...]] | None = None,
    remote: tuple[bool, bool] | None = None,
) -> ItemNow:
    """*item*'s worker as every page reads it. Memory and the clock only, for the event loop.

    *remote* is a remote item's stored ``(running, closed)``; this gateway's slots know
    nothing of such a worker. *activity* lets a caller with many items ask each worker once.
    """
    ask = activity or partial(session_activity_for_key, state)
    worker = item.worker_session_key or ""
    running, closed, looping, held = work_ledger.item_liveness(
        "",
        item,
        running=lambda key: session_known_execution_active(ask(key)),
        closed=partial(_slot_closed, state),
        looping=_slot_looping,
        held=_slot_loop_held,
        remote=remote or (False, False),
    )
    if item.worker_instance_id:
        pending, turn = False, running
        alive = "running" if running else "closed" if closed else "idle"
    else:
        pending, turn = session_work_pending(ask(worker)), "turn" in ask(worker)
        alive = _alive_of(state, worker, running=running)
    return ItemNow(
        alive=alive,
        stale=work_ledger.is_stale(
            item,
            worker_running=running or pending,
            worker_closed=closed,
            worker_looping=looping,
            worker_loop_held=held,
        ),
        looping=looping and not running,
        turn_running=turn and bool(item.ask) and not item.is_terminal,
    )


def _alive_of(state: Any, worker: str, *, running: bool) -> str:
    """An item never bound to a session is ``closed``: nothing is running for it."""
    if running:
        return "running"
    if _slot_open(state, worker) or _find_slot(state, worker) is not None:
        return "idle"
    return "closed"


def board_now(
    state: Any,
    key: str,
    items: Iterable[work_ledger.WorkItem],
    remote: Mapping[str, tuple[bool, bool]],
) -> BoardNow:
    """The live half of *key*'s board. Memory and the clock only, for the event loop."""
    from kiro_crew import conductor_patrol
    from kiro_crew.autonudge import get_instance
    from kiro_crew.dashboard import conductor_mode_run

    asked: dict[str, tuple[SessionActivity, ...]] = {}

    def activity(worker: str) -> tuple[SessionActivity, ...]:
        if worker not in asked:
            asked[worker] = session_activity_for_key(state, worker)
        return asked[worker]

    slot = _find_slot(state, key)
    return BoardNow(
        conductor_open=_slot_open(state, key),
        conductor_working=slot is not None
        and session_execution_active(session_activity(state, slot)),
        patrol=conductor_mode_run.patrol_of(
            get_instance(), (conductor_patrol.nudge_slot_for(state, key) or "", key)
        ),
        items={
            item.item_id: item_now(state, item, activity=activity, remote=remote.get(item.item_id))
            for item in items
        },
    )


# The notes. Each is called before the files it names are read, on a worker thread.


def note_ledger(facts: ReadFacts, key: str) -> None:
    """Note the folder of *key*'s board, and every file in it and in its items folder."""
    try:
        folder = work_ledger.conductor_dir(key)
        items = work_ledger.items_dir(key)
    except (work_ledger.WorkLedgerError, OSError):
        facts.unprovable()  # the read that follows refuses the key in its own words
        return
    facts.value(partial(work_ledger.conductor_dir, key), folder)
    for directory in (folder, items):
        facts.names(str(directory))
        try:
            names = os.listdir(directory)
        except FileNotFoundError:
            continue  # noted: its appearance is a change
        except OSError:
            facts.unprovable()  # its files stay without a note
            continue
        for name in names:
            if not name.endswith(".lock"):  # held by writers, read by nobody
                _note(facts, directory / name)


def note_undelivered(facts: ReadFacts, items: Iterable[work_ledger.WorkItem]) -> None:
    """Note the record each open item's worker has while a call of it was not delivered."""
    for item in items:
        if item.worker_session_key and not item.is_terminal:
            _note_named(facts, work_ledger.undelivered_path, item.worker_session_key)


def note_bindings(facts: ReadFacts, items: Iterable[work_ledger.WorkItem]) -> None:
    """Note the binding of each of *items*' workers, in both spellings of its key."""
    for item in items:
        worker = item.worker_session_key or ""
        for spelling in dict.fromkeys((worker, session_ledger.ledger_key(worker))):
            _note_named(facts, work_ledger.binding_path, spelling)


def _note_named(facts: ReadFacts, path_of: Callable[[str], Path], worker: str) -> None:
    try:
        path = path_of(worker)
    except (work_ledger.WorkLedgerError, OSError, ValueError):
        facts.unprovable()  # no file to ask about later
        return
    _note(facts, path)


def _note(facts: ReadFacts, path: Path) -> None:
    with contextlib.suppress(OSError, ValueError):  # noted: its appearance is a change
        facts.stat(str(path))
