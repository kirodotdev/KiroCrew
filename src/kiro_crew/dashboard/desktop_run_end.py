"""When the desktop agent's run is over, and what its one Stop ends.

The hold (``computer_use.desktop_agent.hold``) keeps the run; what still works for it is
read here, from the sub-agent manager's one read of the chat's spawn tree
(``subagent_manager.spawn_tree``). :func:`turn_over` runs at each end of the desktop chat's
turn. While a sub-agent the chat started, or the report of one, still has work, or an
approval card the turn did not wait out is open, the run goes on and :func:`_watch` ends it
once nothing is left, also where no further turn would. Work nobody can read ends the run.
:class:`RunStop` is the person's Stop: the turn, every sub-agent, and each card one of them
waits on. It owns what it took at the press, goes on until nothing of that is
left, and no ask is taken before.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Coroutine, TypeVar

logger = logging.getLogger(__name__)
_T = TypeVar("_T")

#: How often a run whose turn is over is looked at, and how many looks in a row must find
#: nothing: a report on its way from a sub-agent to the chat shows in neither for a moment.
WATCH_SECS = 1.0
WATCH_LOOKS = 2
#: How long a Stop's answer waits for the end of all it stops; what takes longer ends behind
#: the answer, while the run says that it is still stopping.
STOP_WAIT_SECS = 3.0
#: How soon a Stop looks again at what it could not end yet, and the longest it waits.
STOP_RETRY_SECS = 0.25
STOP_RETRY_MAX_SECS = 5.0
#: The longest a Stop keeps the chat from other work.
STOP_KEEP_SECS = 30.0


async def _work_left(state: Any, slot: Any, session_key: str) -> "bool | None":
    """Whether a sub-agent of *slot*'s chat, at any depth, still has work, a report of one is
    on its way into the chat, or work waits on an approval card the turn went on without
    (``deferred_approvals``), also while the answer to one waits in the queue, for example
    behind a sign-in. ``None`` when nobody can tell."""
    from kiro_crew.dashboard import deferred_approvals, stop_report_hold

    # A person's Stop on the chat page leaves the sub-agents, and ends their run.
    if state._slots.get(slot.key) is not slot or stop_report_hold.holds(slot):
        return False
    works = await _works_on(state, slot, session_key)
    return works if works is None else works or deferred_approvals.work_waits_on_card(slot)


async def _works_on(state: Any, slot: Any, session_key: str) -> "bool | None":
    """:func:`_work_left` but for what waits on a card."""
    from kiro_crew.dashboard.chat_utils_injected_rows import APPROVAL_ANSWERED_PROMPT_KIND

    at_work = await helpers_at_work(state, session_key)
    if at_work is None:
        return None
    summary = slot._synthesis_inflight or slot._synthesis_recheck is not None
    return bool(
        at_work
        or summary
        or slot._subagent_deliveries_inflight
        or any(item.get("kind") == APPROVAL_ANSWERED_PROMPT_KIND for item in slot._queue)
    )


async def helpers_at_work(state: Any, session_key: str) -> "bool | None":
    """Whether a sub-agent under *session_key* has work, ``None`` when nobody can tell."""
    from kiro_crew.subagent_manager import spawn_tree

    manager = getattr(state, "subagents", None)
    try:
        return manager is not None and bool(await spawn_tree.tree_at_work(manager, session_key))
    except Exception:
        logger.warning("the desktop agent's sub-agents could not be read", exc_info=True)
        return None


def waits_at_card(slot: Any) -> bool:
    """Whether *slot*'s chat does nothing itself and has an open card that its turn went on
    without. Its sub-agents are not looked at (:func:`only_a_card_waits`)."""
    from kiro_crew.dashboard import deferred_approvals

    works = slot.running or slot._card_answers_out or _report_owed(slot)
    return not works and deferred_approvals.has_open_card(slot)


async def only_a_card_waits(state: Any, slot: Any, session_key: str) -> bool:
    """Whether nothing of *slot*'s run works any more and it is open for a card alone."""
    # Again after the look at the helpers: the person can have answered meanwhile.
    return (
        waits_at_card(slot)
        and await _works_on(state, slot, session_key) is False
        and waits_at_card(slot)
    )


async def run_at_card(agent: Any) -> int:
    """The number of the run that goes on, when an open card alone keeps it: another one may go
    before it (``Hold.start_run``, *past*). 0 for any other, such as one that is paused, and for
    none."""
    from kiro_crew.computer_use.desktop_agent import hold

    run = agent.hold.snapshot()
    slot = agent.run_slot(run) if run.helpers and run.state == hold.RUN_RUNNING else None
    waits = slot is not None and await only_a_card_waits(agent.state, slot, run.session_key)
    return run.run_id if waits else 0


async def turn_over(state: Any, slot: Any) -> None:
    """*slot*'s turn ended: end its run, or leave it to the helpers still at work."""
    from kiro_crew.computer_use.desktop_agent import hold
    from kiro_crew.computer_use.desktop_agent.identity import DESKTOP_AGENT_ORIGIN
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.handlers.computer_use_desktop_agent import drop_request

    # A turn that ended before its prompt was made leaves its request's entry to no other.
    if slot._origin == DESKTOP_AGENT_ORIGIN:
        drop_request(slot)
    held = hold.get_hold()
    session_key = effective_session_key(slot)
    run = held.snapshot()
    if not run.turn_open or run.session_key != session_key:
        return
    if run.state == hold.RUN_STOPPED:
        # Computer Use was turned off. A Stop of the person ends its run itself, later.
        held.turn_ended(session_key, run_id=run.run_id)
        return
    left = False if run.ends_with_turn else await _work_left(state, slot, session_key)
    if left or (left is False and not run.ends_with_turn and _report_owed(slot)):
        after = held.turn_left_helpers(run.run_id)
        if after.helpers and after.run_id == run.run_id and not run.helpers:
            _track(state, _watch(state, slot, session_key, run.run_id))
        return
    _run_is_over(state, session_key, left, run.run_id)


def _run_is_over(state: Any, session_key: str, left: "bool | None", run_id: int) -> None:
    """End run *run_id*. A paused one whose work nobody can read is over too, and what waits
    behind it stays paused: only the person's Resume starts that."""
    from kiro_crew.computer_use.desktop_agent import hold
    from kiro_crew.dashboard.handlers.computer_use_desktop_agent import bound_agent

    if (agent := bound_agent(state)) is not None:
        agent.line.keep_paused()  # the pause can be newer than the line's last look
    hold.get_hold().turn_ended(session_key, reason=_reason(left), run_id=run_id)


def _report_owed(slot: Any) -> bool:
    """Whether this turn's end may start a turn on what sub-agents reported. The watch does
    not count it: on an idle chat it waits for the person."""
    from kiro_crew.dashboard import stop_report_hold
    from kiro_crew.dashboard.chat_utils_injected_rows import SUBAGENT_COMPLETION_KIND

    return not stop_report_hold.holds(slot) and (
        slot._pending_synthesis
        or any(item.get("kind") == SUBAGENT_COMPLETION_KIND for item in slot._queue)
    )


def _reason(left: "bool | None") -> str:
    from kiro_crew.computer_use.desktop_agent import hold

    return hold.REASON_DONE if left is False else hold.REASON_UNREADABLE


async def _watch(state: Any, slot: Any, session_key: str, run_id: int) -> None:
    """End run *run_id* once nothing of it is left, also while it is set aside for another one
    (``Hold.is_aside``). A turn of the chat asks again at its own end, and another run is not
    this one's to end."""
    from kiro_crew.computer_use.desktop_agent import hold

    held = hold.get_hold()
    quiet = 0
    left: "bool | None" = False
    while quiet < WATCH_LOOKS and left is not None:
        await asyncio.sleep(WATCH_SECS)
        if not held.is_open(run_id):
            return
        run = held.snapshot()
        if run.run_id == run_id and run.state == hold.RUN_STOPPED:
            break
        # Work nobody can read is not waited on, whatever else goes on.
        left = await _work_left(state, slot, session_key)
        quiet = 0 if left or slot.running else quiet + 1
    _run_is_over(state, session_key, left, run_id)


class RunStop:
    """The person's Stop of one run, for as long as it takes. It owns what it took at the
    press: the chat's turn of that moment, and a set of sub-agents (``spawn_tree.TreeStop``).

    The hold was stopped first (``ending=True``), so nothing acts on the desktop and no ask is
    taken until all of it has ended. The chat is kept for it meanwhile
    (``crew_pause.holds_slot``): a message waits in the queue and no other turn starts, for at
    most :data:`STOP_KEEP_SECS`. A second press on the run joins this one
    (:meth:`press_again`).
    """

    def __init__(self, state: Any, run: Any, slot: Any, *, escalate: bool = True) -> None:
        """No await: what is owned is taken in the moment of the press. *slot* is the chat of
        *run*, or ``None`` when it is closed: then only its sub-agents are left to end.
        *escalate*: whether it can be the second press on the chat's Stop."""
        from kiro_crew.dashboard import desktop_run
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key
        from kiro_crew.subagent_manager import spawn_tree

        self._state, self._run, self._slot = state, run, slot
        self._task = slot.task if slot is not None else None
        self._key = run.session_key or (effective_session_key(slot) if slot is not None else "")
        manager = getattr(state, "subagents", None) if self._key else None
        self._tree = manager and spawn_tree.TreeStop(manager, self._key)
        self._kept = True
        self._pressed_at = time.time()
        #: What waited in the chat before the press: a hard stop drops no later message.
        self._waited: set[Any] = set()
        if slot is not None:
            slot._desktop_stopping = True
            # A request of the panel stays queued: its turn says that it was not started.
            queue = [entry for entry in slot._queue if not desktop_run.is_request(slot, entry)]
            self._waited = {entry.get("id") for entry in queue}
        self._bound = asyncio.get_running_loop().call_later(STOP_KEEP_SECS, self._let_go)
        self._discard()
        self._stopping = _track(state, self._stop_turn(escalate=escalate))
        self.work = _track(state, self._end())

    def _discard(self) -> None:
        from kiro_crew.dashboard import stop_report_hold

        if self._kept and self._slot is not None:
            stop_report_hold.discard(self._state, self._slot)

    def _let_go(self) -> None:
        """The chat takes other work: all has ended, or it takes too long to wait for."""
        self._bound.cancel()
        if self._kept:
            self._kept = False
            if self._tree:
                self._tree.close()
            if self._slot is not None:
                self._slot._desktop_stopping = False
                _track(self._state, _start_waiting(self._state, self._slot))

    def _going(self) -> bool:
        """The turn that got the Stop still runs."""
        task = self._task
        return task is not None and self._slot.task is task and not task.done()

    def press_again(self) -> None:
        """A second press of the person: as in the chat, it may end a turn that does not stop."""
        if self._going():
            self._stopping = _track(self._state, self._stop_turn(escalate=True))

    async def _stop_turn(self, *, escalate: bool) -> bool:
        """Stop the chat's turn as the person; whether the stop was taken. A compaction
        declines one. *escalate*: only for a press, never for a stop tried again."""
        if self._slot is None or self._slot.task is not self._task:
            return True  # another turn by now, or none
        try:
            # circular import: chat_handlers loads most of the dashboard.
            from kiro_crew.dashboard.chat_handlers import (
                _cancel_target,
                stop_slot_turn_for_person,
            )

            answer = await stop_slot_turn_for_person(
                self._state,
                self._slot,
                person=True,
                cancel_key=_cancel_target(self._slot),
                source="desktop_agent",
                escalate=escalate,
                spare={entry.get("id") for entry in self._slot._queue} - self._waited,
                pressed_at=self._pressed_at,
            )
            return not answer.get("compacting")
        except Exception:
            logger.warning("the desktop agent's turn could not be stopped", exc_info=True)
            return False

    async def _end(self) -> None:
        """Look again until nothing owned is left. A stop that failed and a store nobody could
        read are tried again, for as long as it takes."""
        from kiro_crew.computer_use.desktop_agent import hold
        from kiro_crew.dashboard.chat_handlers import _compaction_in_flight

        wait = STOP_RETRY_SECS
        while True:
            stopping = self._stopping
            told = stopping.done()
            try:
                ended = not self._tree or await self._tree.look()
            except Exception:
                ended = False
                logger.warning("the desktop agent's sub-agents have not all ended", exc_info=True)
            self._discard()
            if not told:
                # What the turn started while it was being stopped is found by the next look.
                await asyncio.wait({stopping})
                continue
            if ended and not self._going():
                break
            turn = self._task if self._going() else None
            if turn is not None:
                await asyncio.wait({turn}, timeout=wait)  # its end is the next look
            else:
                await asyncio.sleep(wait)
            wait = min(wait * 2, STOP_RETRY_MAX_SECS)
            if self._going() and self._stopping.done() and not self._stopping.result():
                if not _compaction_in_flight(self._state, self._key):
                    self._stopping = _track(self._state, self._stop_turn(escalate=False))
        hold.get_hold().stop_done(self._run.run_id)
        self._let_go()


async def _start_waiting(state: Any, slot: Any) -> None:
    from kiro_crew.dashboard.handlers import crew_pause

    try:
        if slot._queue:
            await crew_pause.drain_held_queue(state, slot)
        crew_pause.rearm_withheld_synthesis(state, slot)
    except Exception:
        logger.warning("what waited in %s could not be started", slot.key, exc_info=True)


def slot_of(state: Any, session_key: str) -> Any:
    """The open chat that runs on *session_key*, or ``None``."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    slots = list((getattr(state, "_slots", None) or {}).values())
    return next((slot for slot in slots if effective_session_key(slot) == session_key), None)


def _track(state: Any, work: "Coroutine[Any, Any, _T]") -> "asyncio.Task[_T]":
    task = asyncio.create_task(work)
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    return task


__all__ = [
    "RunStop",
    "only_a_card_waits",
    "run_at_card",
    "slot_of",
    "turn_over",
    "waits_at_card",
]
