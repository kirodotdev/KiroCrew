"""What waits for the desktop agent, which does one request at a time.

A request of the person's (``ask`` with ``waits: true``) waits with its words in its own chat's
queue, marked :data:`~kiro_crew.dashboard.queue_edit_hold.WAITS_KEY` so that no drain starts
them. They go in the order they were made: :meth:`Line._serve` lets the next one go once nothing
of the desktop agent works any more, and a pause has ended.

The person's Stop ends what waits with what works (:meth:`Line.clear`). The words then stand in
their chat with a line that says they were not started. All of this is in memory: after a restart the words are a card in their chat, as any
message that waited, and one the person runs then ends with that same line
(``desktop_run.begin``).
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from kiro_crew.computer_use.desktop_agent.hold import RUN_PAUSED
from kiro_crew.dashboard.chat_utils_injected_rows import teardown_hold_active
from kiro_crew.dashboard.queue_edit_hold import WAITS_KEY, being_edited, drain_if_idle

logger = logging.getLogger(__name__)

#: How often what goes on is looked at while a request waits for it.
LOOK_SECS = 0.25
#: How long after a try that started nothing the next one comes: each tells every page.
RETRY_SECS = 1.0
#: How long an ask counts as the person's next request while its words are on their way.
ASK_SECS = 30.0
#: How many requests may wait at once. A person who says more than that is told that it is busy.
MAX_WAITING = 20


@dataclass(eq=False)
class _Request:
    """One request that waits. In memory only."""

    slot: Any
    ask: Any
    #: Its words in the queue of *slot*, ``None`` until they came.
    entry: "dict[str, Any] | None" = None


class Line:
    """The requests that wait at one gateway's desktop agent."""

    def __init__(self, agent: Any) -> None:
        self._agent = agent
        self._requests: list[_Request] = []
        self._serving: "asyncio.Task[None] | None" = None
        #: Why what waits is paused, until Resume, whatever becomes of the run before it.
        self.pauses = ""
        #: How many requests the last Stop ended, and the run it was pressed on.
        self._ended = (0, -1)
        #: The asks that a Stop ended before their words came, and whether those count for the
        #: last one still. The newest of them.
        self._wordless: "dict[str, bool]" = {}

    def __len__(self) -> int:
        return len(self._requests)

    def is_full(self) -> bool:
        return len(self._requests) >= MAX_WAITING

    def in_use(self) -> bool:
        """A run goes on or is being ended, or a desktop chat has a turn or its words on their
        way."""
        run = self._agent.hold.snapshot()
        return bool(run.turn_open or run.helpers) or any(
            slot.running or self.expects_words(slot) for slot in self._agent.desktop_slots()
        )

    def _may_start(self) -> bool:
        """Nothing goes on, and no pause stands: only Resume ends one, also once its run is over."""
        paused = self.pauses or self._agent.hold.snapshot().state == RUN_PAUSED
        return not paused and not self.in_use()

    def pause(self, reason: str, *, run: bool = True) -> None:
        """Pause what waits, and the *run* that goes on: only Resume starts what waits then."""
        for request in self._requests:
            if request.entry is not None and self._stands(request):
                # Also on the one that is about to start: the drain reads it last (:meth:`_start`).
                request.entry[WAITS_KEY] = True
        if run:
            self._agent.hold.pause(reason)
        self.keep_paused(reason)

    def keep_paused(self, reason: str = "") -> None:
        """A pause of the run before is one of what waits, and stands once that run is over: the
        hold then reads as paused, so that the panel shows Resume."""
        hold = self._agent.hold
        now = hold.snapshot()
        why = self.pauses or (now.reason if now.state == RUN_PAUSED else reason)
        self.pauses = why if self._requests else ""
        if self.pauses and now.state != RUN_PAUSED and not self.in_use():
            hold.pause(self.pauses, waits=True)

    def resume(self) -> None:
        self.pauses = ""
        self._agent.hold.resume()

    def expects_words(self, slot: Any) -> bool:
        """The words of an ask that starts at once are on their way to *slot*."""
        ask = slot._desktop_ask
        return ask is not None and bool(ask.at > _now() - ASK_SECS)

    def ended(self) -> int:
        """How many requests the last Stop ended, until the next ask or the next run."""
        count, run_id = self._ended
        return count if run_id == self._agent.hold.snapshot().run_id else 0

    def asked_anew(self) -> None:
        """An ask was taken: what a Stop ended before it is told no more."""
        self._ended = (0, -1)

    def add(self, slot: Any, ask: Any) -> None:
        """*ask*, whose words come to *slot* next, waits its turn: one that was made before it and
        took longer to be read still goes first."""
        self._requests.append(_Request(slot, ask))
        self._requests.sort(key=lambda request: request.ask.made)
        if self._serving is None or self._serving.done():
            state = self._agent.state
            self._serving = asyncio.get_running_loop().create_task(self._serve())
            state._background_tasks.add(self._serving)
            self._serving.add_done_callback(state._background_tasks.discard)
        self._agent.schedule_push()

    def _find(self, slot: Any, send_id: str) -> "_Request | None":
        return next(
            (r for r in self._requests if r.slot is slot and r.ask.send_id == send_id), None
        )

    def asked(self, send_id: str) -> "tuple[Any, bool] | None":
        """The chat of the ask made as *send_id* whose words did not start yet, and whether it
        waits. ``None``: there is none."""
        if not send_id:
            return None
        for request in self._requests:
            if request.ask.send_id == send_id:
                return request.slot, True
        for slot in self._agent.desktop_slots():
            if self.expects_words(slot) and slot._desktop_ask.send_id == send_id:
                return slot, False
        return None

    def was_ended(self, send_id: str) -> bool:
        """Whether a Stop ended the ask made as *send_id* before its words came: sent
        again, since its answer was lost, it is no new one."""
        return send_id in self._wordless

    def expects(self, slot: Any, send_id: str) -> bool:
        """Whether the words sent as *send_id* to *slot* are those of a request that waits."""
        return self._find(slot, send_id) is not None

    def held_as(self, slot: Any, send_id: str) -> "str | None":
        """The id of the entry those words are already, sent a second time: ``""`` where the
        person took that card back, ``None`` where they came for the first time."""
        request = self._find(slot, send_id)
        if request is None or request.entry is None:
            return None
        return str(request.entry["id"]) if self._stands(request) else ""

    def forget(self, goes: Callable[[Any], bool]) -> None:
        """What was read of the app in front is to be gone where *goes* says so: the words that
        wait start without it."""
        for request in self._requests:
            if goes(request.ask.front):
                front = replace(request.ask.front, context=None)
                request.ask = replace(request.ask, front=front)

    def hold(self, slot: Any, send_id: str, queue_id: str) -> None:
        """Its words are the entry *queue_id* of *slot*'s queue: they start with its turn."""
        entry = next((e for e in slot._queue if e.get("id") == queue_id), None)
        if entry is None:
            return
        request = self._find(slot, send_id)
        if request is None:  # it left the line meanwhile: their turn says so, as in :meth:`clear`
            self._drain(slot)
        else:
            entry[WAITS_KEY] = True
            request.entry = entry

    def clear(self, until: float = math.inf) -> int:
        """No request waits any more that was asked for by *until* (``Ask.made``), and how many did
        with their words here: the person pressed Stop then, or turned Computer Use off. Those
        words get their turn, which says that they were not started. Others go back to the panel."""
        self._requests = [request for request in self._requests if self._stands(request)]
        cleared = [request for request in self._requests if request.ask.made <= until]
        self._requests = [request for request in self._requests if request.ask.made > until]
        self.pauses = self.pauses if self._requests else ""
        ended = [request for request in cleared if request.entry is not None]
        if cleared:
            self._ended = (len(ended), self._agent.hold.snapshot().run_id)
            self._wordless = dict.fromkeys(self._wordless, False)
            self._agent.schedule_push()
        wordless = {request.ask.send_id: True for request in cleared if request.entry is None}
        for slot in self._agent.desktop_slots():
            if slot._desktop_ask is not None and slot._desktop_ask.made <= until:
                wordless[slot._desktop_ask.send_id] = False
                slot._desktop_ask = None  # its words are on their way, and start nothing either
        self._wordless = dict([*self._wordless.items(), *wordless.items()][-2 * MAX_WAITING :])
        for request in ended:
            (request.entry or {}).pop(WAITS_KEY, None)
        for slot in {id(request.slot): request.slot for request in ended}.values():
            self._drain(slot)
        return len(ended)

    def not_begun(self, send_id: str) -> None:
        """The words of the ask *send_id* stand in their chat with the line that they were not
        started. Where the last Stop ended it before they came, it counts from now on."""
        if self._wordless.get(send_id):
            self._wordless[send_id] = False
            count, run_id = self._ended
            self._ended = (count + 1, run_id)
            self._agent.schedule_push()

    def not_taken(self, send_id: str) -> None:
        """The chat refused the words of the ask *send_id*: it holds up no other. One whose
        words are there already, or are being let in, was sent twice, and stays."""
        for request in [r for r in self._requests if r.ask.send_id == send_id]:
            if request.entry is None:
                self._drop(request)
        for slot in self._agent.desktop_slots():
            ask = slot._desktop_ask
            if ask is None or ask.send_id != send_id or slot._turn_admission_reserved:
                continue
            rows = slot.loaded_messages()  # those it took were loaded first
            if not any((row.get("meta") or {}).get("sendId") == send_id for row in rows):
                slot._desktop_ask = None

    def _drain(self, slot: Any) -> None:
        """Start what stands in *slot*'s queue once its chat is idle: a turn that was killed
        starts nothing at its end."""
        state = self._agent.state

        async def drain() -> None:
            if slot.task is not None:
                await asyncio.wait({slot.task})
            await drain_if_idle(state, slot)

        task = asyncio.get_running_loop().create_task(drain())
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)

    def _drop(self, request: _Request) -> None:
        self._requests.remove(request)
        if self.pauses and not self._requests:
            self.pauses = ""
            if not self.in_use():
                self._agent.hold.resume()  # nothing is left that it pauses
        self._agent.schedule_push()

    def _as_of_now(self, ask: Any) -> Any:
        """*ask* as if made now. A Stop since it was made took it off the line, and a pause was
        ended."""
        run = self._agent.hold.snapshot()
        return replace(ask, seen=(run.stops, run.pauses), at=_now())

    def _stands(self, request: _Request) -> bool:
        """Its chat is open and its words are still there, or may still come."""
        if self._agent.state._slots.get(request.slot.key) is not request.slot:
            return False
        if request.entry is None:
            return bool(request.ask.at > _now() - ASK_SECS)
        return any(entry is request.entry for entry in request.slot._queue)

    async def _serve(self) -> None:
        while self._requests:
            await asyncio.sleep(LOOK_SECS)
            for request in [r for r in self._requests if not self._stands(r)]:
                self._drop(request)
            self.keep_paused()
            first = self._requests[0] if self._requests else None
            if first is None or first.entry is None or not self._may_start():
                continue
            try:
                await self._start(first)
            except Exception:
                # It keeps no other from its turn, and its words are an ordinary card again.
                logger.warning("a desktop request that waited did not start", exc_info=True)
                first.entry.pop(WAITS_KEY, None)
                if first in self._requests:
                    self._drop(first)

    async def _start(self, request: _Request) -> None:
        """Start the turn of *request*'s words, those alone. Where its chat takes no turn now,
        or a message there is being edited, it stays first."""
        # circular import: chat_runner imports the dashboard package at module level.
        from kiro_crew.dashboard.chat_runner import _start_next_queued_turn, idle_slot_admits_drain

        state, slot, entry = self._agent.state, request.slot, request.entry
        async with slot._lock:
            # The lock can have waited, for a Stop too.
            if (
                self._requests[:1] != [request]
                or entry is None
                or not self._stands(request)
                or not self._may_start()
            ):
                return
            if any(map(being_edited, slot._queue)) or not idle_slot_admits_drain(state, slot):
                return
            if teardown_hold_active(state, slot):  # the conversation is to be cleared first
                return
            left = self._agent.current_slot()
            slot._desktop_ask = ask = self._as_of_now(request.ask)
            slot._turn_admission_reserved = True
            # When it was asked for: a Stop pressed since then is of this run too, and one from
            # before, which the app sends again, is not.
            self._agent.asked_at = request.ask.made
            started = False
            entry.pop(WAITS_KEY, None)
            try:
                started = await _start_next_queued_turn(state, slot, required_queue_id=entry["id"])
            finally:
                slot._turn_admission_reserved = False
                if not started:
                    if slot._desktop_ask is ask:
                        slot._desktop_ask = None
                    if request in self._requests:  # no Stop meanwhile
                        entry[WAITS_KEY] = True
                state.push_slots_update()  # it read as working meanwhile
        if started:
            if request in self._requests:
                self._drop(request)
            self._agent.go_to(slot, left)
        else:
            await asyncio.sleep(RETRY_SECS)


def _now() -> float:
    return asyncio.get_running_loop().time()


__all__ = ["ASK_SECS", "LOOK_SECS", "Line", "RETRY_SECS"]
