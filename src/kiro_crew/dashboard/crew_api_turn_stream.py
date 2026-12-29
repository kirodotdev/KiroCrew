"""What one Crew API turn writes to its conversation's event stream.

``crew_api_responses`` and ``crew_api_schedule_runs`` announce a turn, its approvals and
its end through :class:`_TurnStream`, which keeps those writes in order.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Callable
from typing import Any

from kiro_crew.dashboard.crew_api_approvals import (
    ApprovalIndex,
    gateway_approval_index,
    record_raised,
)
from kiro_crew.dashboard.crew_api_event_records import (
    APPROVAL_DECIDED,
    APPROVAL_REQUESTED,
    MESSAGE_CREATED,
    TURN_COMPLETED,
    TURN_STARTED,
    EventLog,
)
from kiro_crew.dashboard.crew_api_stream_pool import stream_write
from kiro_crew.executors import submit_crew_stream

# The route's own logger: a turn's warnings read as the route's, wherever they are made.
logger = logging.getLogger("kiro_crew.dashboard.crew_api_responses")


def _turn_ended_events(
    events: EventLog, conversation_id: str, response_id: str, item_ids: list[str], result: str
) -> None:
    """Write what the conversation's stream holds of a turn that ended: one
    ``message.created`` for each of its items the history now lists, then
    ``turn.completed``. Blocks; never raises."""
    for item_id in item_ids:
        events.append(conversation_id, MESSAGE_CREATED, response_id, item_id=item_id)
    events.append(conversation_id, TURN_COMPLETED, response_id, result=result)


class _TurnStream:
    """What one turn writes to its conversation's event stream. Event-loop only.

    Each write is handed to a thread once the write before it has finished, and it
    is handed whether or not the handler that asked for it is cancelled meanwhile.
    Await what a method returns through ``asyncio.shield``. So a turn that was
    announced always gets its end, and never ahead of its start.
    """

    def __init__(self, events: EventLog, conversation_id: str, response_id: str) -> None:
        self._events = events
        self._conversation_id = conversation_id
        self._response_id = response_id
        self._last: asyncio.Future[None] | None = None
        self.ended = False
        #: The ``apr_`` ids of the approvals this turn announced.
        self._announced: set[str] = set()

    def _then(self, write: Callable[[], None]) -> asyncio.Future[None]:
        loop = asyncio.get_running_loop()
        before = self._last
        if before is None or before.done():
            job: asyncio.Future[None] = asyncio.wrap_future(submit_crew_stream(write))
        else:
            job = loop.create_future()

            def _finished(_written: asyncio.Future[None]) -> None:
                if not job.done():
                    job.set_result(None)

            def _handed(_before: asyncio.Future[None]) -> None:
                handed = asyncio.wrap_future(submit_crew_stream(write))
                handed.add_done_callback(_finished)

            before.add_done_callback(_handed)
        self._last = job
        return job

    def _append(self, kind: str, **data: Any) -> asyncio.Future[None]:
        return self._then(
            functools.partial(
                self._events.append, self._conversation_id, kind, self._response_id, **data
            )
        )

    def started(self) -> asyncio.Future[None]:
        return self._append(TURN_STARTED)

    async def approvals_raised(self, state: Any, slot_key: str) -> None:
        """Announce each approval waiting on the turn's session that it has not
        announced: ``approval.requested`` once its record is written, then
        ``approval.decided`` once its ending is written too.

        Records that cannot be read or written announce nothing and leave the stream
        broken, as an event that cannot be written does. Never changes the turn.
        """
        try:
            raised = await record_raised(state, slot_key)
        except Exception as exc:
            logger.warning(
                "Crew API turn %s announced no approval: its record was not written (%s)",
                self._response_id,
                type(exc).__name__,
            )
            lost = functools.partial(self._events.lost, self._conversation_id)
            await asyncio.shield(self._then(lost))
            return
        for record, future in raised:
            if record["id"] in self._announced:
                continue
            self._announced.add(record["id"])
            await asyncio.shield(self._append(APPROVAL_REQUESTED, approval_id=record["id"]))
            # Runs after the record's own watcher and after a route's answer, both of
            # which write the ending into *record*.
            index = gateway_approval_index(state)
            future.add_done_callback(functools.partial(self._decided, index, record))

    def _decided(
        self, index: ApprovalIndex, record: dict[str, Any], _future: Any, asked: bool = True
    ) -> None:
        """Write how the approval *record* names ended, once *index* has stored that
        ending. A done callback of its request.

        Its place in the stream is taken now, so the turn's end still comes after it.
        Nothing is written for one still pending, which the gateway's stop cut and
        the next process reads as ended by the restart, nor after the turn's end.
        *asked* is false for an approval whose ``approval.requested`` is not in the
        stream yet: it is then written first.
        """
        if record["state"] == "pending" or self.ended:
            return
        data = {"approval_id": record["id"], "state": record["state"]}
        if record["expired_reason"] is not None:
            data["expired_reason"] = record["expired_reason"]
        self._last = asyncio.get_running_loop().create_task(
            self._decided_once_stored(index, self._last, data, asked)
        )

    def ended_by_cancel(self, index: ApprovalIndex, record: dict[str, Any]) -> None:
        """Announce the approval *record* names, which the cancel route has just ended.

        Called in the step that refused its request, so no prompt the cancel ends is
        missing from the stream. One the turn had announced is ended by its own done
        callback; one it had not gets ``approval.requested`` and ``approval.decided``
        here, in that order.
        """
        if record["id"] not in self._announced:
            self._announced.add(record["id"])
            self._decided(index, record, None, asked=False)

    def _approval_events(self, data: dict[str, Any], asked: bool) -> None:
        """Write ``approval.decided`` with *data*, after the approval's
        ``approval.requested`` when it was not *asked* yet. Blocks; never raises."""
        if not asked:
            self._events.append(
                self._conversation_id,
                APPROVAL_REQUESTED,
                self._response_id,
                approval_id=data["approval_id"],
            )
        self._events.append(self._conversation_id, APPROVAL_DECIDED, self._response_id, **data)

    async def _decided_once_stored(
        self,
        index: ApprovalIndex,
        before: asyncio.Future[None] | None,
        data: dict[str, Any],
        asked: bool,
    ) -> None:
        """Write ``approval.decided`` with *data* after the write *before*, once *index*
        stored the ending. An ending that cannot be stored is not announced: the stream
        is marked broken in its place."""
        write: Callable[[], None] = functools.partial(self._approval_events, data, asked)
        try:
            await index.store()
        except Exception as exc:
            logger.warning(
                "Crew API approval %s ended; its ending was not stored, so it was not "
                "announced (%s)",
                data["approval_id"],
                type(exc).__name__,
            )
            write = functools.partial(self._events.lost, self._conversation_id)
        if before is not None and not before.done():
            await asyncio.wait((before,))
        try:
            await stream_write(write)
        except RuntimeError as exc:
            # The gateway is stopping and takes no more writes; the stream's open
            # marker stays, so the next process takes the stream as broken.
            logger.warning(
                "Crew API approval %s ended; its end was not written to the event stream: %s",
                data["approval_id"],
                type(exc).__name__,
            )

    def ended_with(self, item_ids: list[str], result: str) -> asyncio.Future[None]:
        """The turn ended as *result*, and the history now lists *item_ids* of it."""
        self.ended = True
        return self._then(
            functools.partial(
                _turn_ended_events,
                self._events,
                self._conversation_id,
                self._response_id,
                item_ids,
                result,
            )
        )
