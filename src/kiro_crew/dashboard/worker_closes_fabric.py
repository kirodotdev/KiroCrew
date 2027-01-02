"""Closes the chats of accepted workers, each once it has said its last words.

``accept_eval settle=true close_workers=true`` accepts many items in one write and hands
their worker chats over here (:func:`hand_over`). A worker goes on talking after its
report, so its chat waits for the running turn to end and is then closed the way
``session_close`` closes it, as the conductor, :data:`CLOSES_AT_ONCE` at a time. One owner
for the gateway, kept on its state.

What is owed survives a stop: the board's file of owed closes
(:data:`~kiro_crew.dashboard.board_notes_fabric.CLOSES`) names the items before they close
and, from the hand-over on, exactly those still owed one. :func:`resume` reads it after the
next start.

The closes are the conductor's own, so they need its chat open: ``close_target`` refuses a
caller whose chat is gone, and a start looks only at the boards whose conductor's chat is
open. A person who closes a conductor closes the chats it still manages with it
(``conductor_close``). Any other chat that is closed before its workers' last turns end
leaves those workers' chats open. Loaded only with the runtime fabric on.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
from collections.abc import Iterable
from typing import Any

from kiro_crew import session_ledger
from kiro_crew.dashboard import board_notes_fabric, run_clock
from kiro_crew.dashboard.board_notes_fabric import CLOSES
from kiro_crew.dashboard.handlers import work_ledger as routes

logger = logging.getLogger(__name__)

work_ledger = routes.work_ledger

#: How long one turn of an accepted worker may go on before its chat is closed over it,
#: counted from the hand-over, or from its own start if that is later. Last words take
#: seconds and a clean-up command minutes. A turn still running after ten minutes hangs on a
#: command, and would hold its session for the hours a turn may last. Only such a close
#: leaves "This turn was interrupted when its chat was closed" behind.
LAST_TURN_SECS = 600.0

#: Chats closed at once. A close saves the chat and ends its engine session, mostly waiting:
#: one at a time falls behind a thousand workers, and hundreds together hold the loop.
CLOSES_AT_ONCE = 4

#: Between two looks at a turn that is being admitted and has no task to wait for yet.
_ADMISSION_PAUSE_SECS = 1.0

#: ``close_target``'s code for a chat a person is talking in.
PERSON_MESSAGE_OPEN = "person_message_open"
_TURN_RUNNING = "last_turn_running"

_ATTR = "_worker_closes"

#: While this module closes a chat: when its item closed, and when the chat was handed over.
_CLOSING: contextvars.ContextVar[tuple[str, float] | None] = contextvars.ContextVar(
    "worker_closes_closing", default=None
)


class _Closes:
    """The closes one gateway owes."""

    def __init__(self) -> None:
        self.gate = asyncio.Semaphore(CLOSES_AT_ONCE)
        #: Board key, item id: the task that closes the item's chat.
        self.owed: dict[str, dict[str, asyncio.Task[None]]] = {}


def _closes(state: Any) -> _Closes:
    closes = getattr(state, _ATTR, None)
    if not isinstance(closes, _Closes):
        closes = _Closes()
        setattr(state, _ATTR, closes)
    return closes


async def hand_over(state: Any, key: str, items: Iterable[Any]) -> tuple[int, list[dict[str, str]]]:
    """Own the close of each worker chat of *items*, which *key*'s board holds ``accepted``.

    Returns how many close by themselves from here on, and a row for each chat that stays
    open because a person is talking in it. The caller holds the board's lock.
    """
    from kiro_crew.dashboard.chat_resume_all import _track

    closes = _closes(state)
    board = closes.owed.get(key, {})
    begun = 0
    stay: list[dict[str, str]] = []
    for item in items:
        worker = item.worker_session_key
        if not worker or item.worker_instance_id or item.item_id in board:
            continue
        slot = routes._worker_slot(state, worker)
        if slot is None:
            continue
        if _person_talks(slot, item.closed_at):
            _ended(key, item, PERSON_MESSAGE_OPEN)
            row = {"id": item.item_id, "worker_session_key": worker}
            stay.append({**row, "code": PERSON_MESSAGE_OPEN})
            continue
        task = asyncio.create_task(_run(state, closes, key, item))
        _track(state, task)
        board[item.item_id] = task
        begun += 1
    if board:
        closes.owed[key] = board
    # Nothing else stays named: a start would close a chat that stays open for a person.
    await asyncio.to_thread(board_notes_fabric.keep, key, CLOSES, board)
    return begun, stay


async def resume(state: Any) -> None:
    """Owe again, at gateway start, the closes the last gateway did not get to."""
    boards = board_notes_fabric.open_boards(state)
    for key in await asyncio.to_thread(board_notes_fabric.of_boards, boards, CLOSES):
        async with routes._board_lock(key):
            await take_over(state, key)


async def take_over(state: Any, key: str) -> None:
    """Own the closes *key*'s file names and this gateway does not own yet: a settle may
    come before the start's look. The caller holds the board's lock."""
    owned = _closes(state).owed.get(key, {})
    named = (await asyncio.to_thread(board_notes_fabric.of_boards, [key], CLOSES)).get(key, [])
    if left := [item_id for item_id in named if item_id not in owned]:
        await hand_over(state, key, await asyncio.to_thread(_accepted, key, left))


def _accepted(key: str, item_ids: list[str]) -> list[Any]:
    """Those of *item_ids* that *key*'s board holds ``accepted``. BLOCKING."""
    found: list[Any] = []
    for item_id in item_ids:
        try:
            item = work_ledger.read_work_item(key, item_id)
        except (routes.WorkLedgerError, OSError):  # a line a power cut tore names none
            continue
        if item is not None and item.state == "accepted":
            found.append(item)
    return found


def _person_talks(slot: Any, closed_at: str) -> bool:
    """Whether a person is talking in *slot*, so it is not closed under them.

    ``close_target``'s rule (a message of theirs that waits or is being answered), and, for
    a close that waited, one that came after the item closed, answered or not.
    """
    from kiro_crew.dashboard import person_message_open
    from kiro_crew.dashboard.slot_persistence import metadata_line

    if person_message_open.person_message_waiting(slot):
        return True
    if person_message_open.person_message_running(slot):
        return True
    typed = metadata_line._newest_human_turn_ts(slot.sidebar_messages())
    return bool(typed) and metadata_line._latest_stamp(closed_at, typed) == typed


def _turn_left(slot: Any, since: float) -> float:
    """For how many more seconds *slot*, handed over at *since*, is left to its turn;
    ``0.0`` without one. A turn that began since has the whole time for itself."""
    if not slot.running:
        return 0.0
    if not slot.turn_running:  # a message is being admitted, and its turn has not begun
        return LAST_TURN_SECS
    began = max(since, slot._task_started_at or since)
    return max(0.0, began + LAST_TURN_SECS - run_clock.now())


def last_look(slot: Any) -> None:
    """Refuse a close made here while *slot* still talks; ``close_target`` asks at its
    point of no return, where nothing comes between the answer and the close. Every other
    close passes."""
    closing = _CLOSING.get()
    if closing is None:
        return
    from kiro_crew.dashboard.chat_handlers import SlotCloseError

    closed_at, since = closing
    if _person_talks(slot, closed_at):
        raise SlotCloseError("a person is talking in it", code=PERSON_MESSAGE_OPEN, status=409)
    if _turn_left(slot, since):
        raise SlotCloseError("its last turn has not ended", code=_TURN_RUNNING, status=409)


async def _run(state: Any, closes: _Closes, key: str, item: Any) -> None:
    try:
        code = await _close(state, closes, key, item)
    except Exception:  # noqa: BLE001 - the item is accepted, whatever its chat does
        logger.exception("work ledger: closing %s's worker chat failed", item.item_id)
        code = "close_failed"
    _ended(key, item, code)
    board = closes.owed[key]
    del board[item.item_id]
    if not board:
        del closes.owed[key]
    # Named no more: a person may open it again from History, and a start would close it.
    await asyncio.to_thread(board_notes_fabric.strike, key, CLOSES, (item.item_id,))


def _ended(key: str, item: Any, code: str) -> None:
    """Record how the close of *item*'s chat ended: *code* is why it stays open, or ``""``."""
    routes._audit(
        key,
        "work_ledger_record.close_worker",
        "failure" if code else "ok",
        resources=item.item_id,
        error=code,
    )


async def _close(state: Any, closes: _Closes, key: str, item: Any) -> str:
    """Close *item*'s worker chat once its turn has ended; why it stays open, or ``""``."""
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric

    worker = item.worker_session_key
    since = run_clock.now()
    _CLOSING.set((item.closed_at, since))  # in this task's own context: no other close sees it
    while (slot := routes._worker_slot(state, worker)) is not None:
        if _person_talks(slot, item.closed_at):
            return PERSON_MESSAGE_OPEN
        # A worker that conducts closes its own workers' chats, as itself: first those.
        own = closes.owed.get(session_ledger.ledger_key(worker), {}).values()
        if going := [task for task in own if not task.done()]:
            await asyncio.wait(going)
            continue
        if left := _turn_left(slot, since):
            if slot.turn_running:
                await asyncio.wait([slot.task], timeout=left)
            else:
                await asyncio.sleep(_ADMISSION_PAUSE_SECS)
            continue
        async with closes.gate, fabric.worker_act(worker):
            if not await asyncio.to_thread(fabric._serves, key, item.item_id, worker):
                return "worker_rebound"
            try:
                await sc.close_target(state, caller_session_key=key, target=worker)
                return ""
            except sc.SessionControlError as exc:
                if exc.code != _TURN_RUNNING:
                    return exc.code or "refused"
    return ""
