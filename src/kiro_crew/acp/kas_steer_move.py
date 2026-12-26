"""A person's steer moves the running shell command of a KAS session to the background.

KAS puts a steer in front of the model at its next model call, and a foreground command
holds that call back until it ends. So once a person's or a peer agent's steer is
written into a turn (``session_handle_steering.steer``), a loop on that session watches
the turn's shell commands while the steer is unread, and asks KAS to move each one that
has kept running for the grace. KAS then hands the model its "moved" result, the model
reads the steer, and the command goes on as a background job.

Only a session whose start stated jobs on with long calls moving to jobs does this
(``kas_background_jobs``), so these moves follow the same switches as KAS's own. A command
whose job Kiro Crew's own limits would stop as it starts is left where it is
(``bt.STORE.stops_at_once``). A failed move leaves the command in its turn, where KAS still
moves it after its own wait.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from kiro_crew.acp.session_handle_agent_turns import KasJobsFrameQueue
from kiro_crew.agent_sdk import background_tasks as bt

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle

logger = logging.getLogger(__name__)

_TICK_SECS = 0.5
#: Ticks a command keeps running before it is moved (1.5 s), so a quick command still
#: gives the model its own result. The check that first finds a command counts as none,
#: so one that starts during the loop gets 1.5 to 2 s. A Bot's chat cancels the turn over an
#: unread steer after ``dashboard.responsive_chat.STEER_GRACE_SECONDS``, and waits longer
#: while :func:`steer_moving_command` says a command is still on its way out.
_GRACE_TICKS = 3
_MOVE_TIMEOUT_SECS = 10.0
#: How many unread steers a turn keeps, the newest: KAS reads them in the order sent, so
#: a turn with older ones left out still ends its watch at the last one.
STEERS_KEPT = 64
#: Moves KAS has not answered, in every session, as ``(session id, call id)``. Each takes
#: a place under the job cap that the store may not show yet.
_unanswered: set[tuple[str, str]] = set()
#: The loop's clock; tests replace it with a gate they release.
_sleep = asyncio.sleep


def moves_commands(handle: AcpSessionHandle) -> bool:
    """Whether a person's steer moves the running commands of *handle*'s session."""
    if not isinstance(getattr(handle, "_queue", None), KasJobsFrameQueue):
        return False
    # A record the store let go of (it is bounded) says nothing, so nothing moves.
    return bt.session_jobs_record(handle._session_key) is True


def person_steered(handle: AcpSessionHandle, sent: str) -> None:
    """A person's or a peer agent's steer, *sent* as written to KAS, goes into *handle*'s turn.

    Called as its frame is written, under the write lock: the grace starts when KAS gets
    the steer, and the model can read it while the write drains.
    """
    if not handle.is_turn_active:
        return
    handle._steers_unread.append((handle._prompt_starts, hash(sent)))
    task = handle._steer_move_task
    if task is None or task.done():
        handle._steer_move_task = asyncio.create_task(_move_while_unread(handle))


def steer_read(handle: AcpSessionHandle, content: str) -> None:
    """The model read the steer whose text is *content*.

    KAS names each steer it reads with the text it was sent, so another one that is
    still unread stays so.
    """
    entry = (handle._prompt_starts, hash(content))
    if entry in handle._steers_unread:
        handle._steers_unread.remove(entry)


def steer_moving_command(handle: AcpSessionHandle) -> bool:
    """Whether a shell command holds back *handle*'s unread steer and is on its way to
    the background: a cancel now would kill a command the model is about to be freed from.

    True as well from a move until the loop's next tick, the moment the model has to
    read the steer in. A command whose move failed counts as none.
    """
    task = handle._steer_move_task
    if task is None or task.done() or not _unread(handle):
        return False
    if handle._steer_moving:
        return True
    return any(call_id not in handle._steer_move_failed for call_id in _running_commands(handle))


def note_call_status(handle: AcpSessionHandle, update: dict) -> None:
    """Mark the call a KAS ``tool_call_update`` reports as running.

    KAS opens a command's card ``pending`` and sends ``in_progress`` once it is approved.
    A pending call cannot be moved, and no permission request need name it: KAS sends
    those one at a time, and its own approver may still be judging the call.
    """
    if update.get("status") == "in_progress":
        state = handle._held_state(update.get("toolCallId"))
        if state is not None:
            state.running = True


def _unread(handle: AcpSessionHandle) -> bool:
    """Whether the turn that runs now has a person's steer the model has not read."""
    turn = handle._prompt_starts
    return handle.is_turn_active and any(at == turn for at, _sent in handle._steers_unread)


def _running_commands(handle: AcpSessionHandle) -> list[str]:
    """The turn's shell calls to move: running, not held by an ask, not a job already, and
    not one whose job Kiro Crew's limits would stop as it starts.

    KAS sends no end for a call it moved to a job, so the tracker keeps that call open.
    """
    held, _unnamed = handle._held_calls()
    jobs = {task.tool_call_id for task in bt.STORE.running(handle._session_id)}
    return [
        call_id
        for call_id, state in handle._tool_tracker.states()
        if call_id
        and state.is_shell
        and state.running
        and call_id not in held
        and call_id not in jobs
        and not bt.STORE.stops_at_once(handle._session_id, call_id, len(_unanswered))
    ]


async def _move_while_unread(handle: AcpSessionHandle) -> None:
    """:func:`_watch`; the steers it leaves unread go with it."""
    try:
        await _watch(handle)
    finally:
        handle._steers_unread.clear()


async def _watch(handle: AcpSessionHandle) -> None:
    """Move each command that runs for the grace, once, until every steer is read, the
    turn ends, or KAS gives a move no answer."""
    seen = dict.fromkeys(_running_commands(handle), 0)
    asked: set[str] = set()
    handle._steer_move_failed = set()
    handle._steer_moving = False
    while _unread(handle):
        await _sleep(_TICK_SECS)
        handle._steer_moving = moved = False
        seen = {call_id: seen.get(call_id, -1) + 1 for call_id in _running_commands(handle)}
        for call_id, ticks in seen.items():
            if ticks < _GRACE_TICKS or call_id in asked:
                continue
            # Read again for each: the move before it took time and a place under the job cap.
            if not _unread(handle) or call_id not in _running_commands(handle):
                continue
            asked.add(call_id)
            handle._steer_moving = True
            try:
                if await _move(handle, call_id):
                    moved = True
                else:
                    handle._steer_move_failed.add(call_id)
            except bt.JobCallError as exc:
                logger.warning(
                    "steer on session %s: no answer that its command moved to the background: %s",
                    handle._session_id,
                    exc.message,
                )
                if exc.timed_out:
                    return  # Each further command would wait as long for a silent engine.
                handle._steer_move_failed.add(call_id)
            handle._steer_moving = moved


async def _move(handle: AcpSessionHandle, call_id: str) -> bool:
    """Ask KAS to move *call_id*; whether it did (KAS can also answer that it cannot)."""
    asked = (handle._session_id, call_id)
    _unanswered.add(asked)
    try:
        answer = await bt.provider_job_call(
            handle, bt.METHOD_JOB_MOVE, {"toolCallId": call_id}, _MOVE_TIMEOUT_SECS
        )
    finally:
        _unanswered.discard(asked)
    outcome = (answer or {}).get("outcome")
    moved = outcome == "moved"
    logger.log(
        logging.INFO if moved else logging.WARNING,
        "steer on session %s: move of its command to the background: %s",
        handle._session_id,
        bt.one_line(outcome, bt.NOTICE_MAX) or "no answer",
    )
    return moved
