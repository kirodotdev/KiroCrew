"""What a turn of ``POST /v1/responses`` needs beside its request.

``crew_api_responses`` runs the turn. This module holds two things: the first for every
turn a local grant started, the second for a ``background: true`` turn, which outlives
the request that started it:

- the lease of a turn a local grant started (:func:`hold_lease`): every
  :data:`LEASE_SECS` the turn's grant is asked again whether it works and still gives
  the turn's scopes, its Bot and the folder it works in
  (``crew_api_grant_turn.may_continue``), and a turn whose grant does not is
  stopped and ends ``incomplete`` with reason ``grant_unverified``. The owner's
  changes stop a turn at once (``crew_api_response_cancel``): a revoke, a pause or an
  App turned off, and a Bot, a scope or a work folder taken away
  (:func:`stop_unverified`). The
  lease is what stops a turn whose grant ran out by time, which nothing announces,
  and any turn such a stop missed.
- the turn's end on its caller's instance event stream (:func:`announce_end`). The
  caller's stream is prepared before the turn is answered ``queued``
  (:func:`prepare_stream`), and the shutdown step marks the stream of every turn
  still running, or whose end is still being written, lost
  (:func:`lose_running_backgrounds`), as a Bot wake does
  (``crew_api_bot_wake``): an app told ``queued`` either reads the end or is told
  to resync.
"""

from __future__ import annotations

import asyncio
import collections
import logging
import time
from collections.abc import Callable
from functools import partial
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard import crew_api_grant_turn
from kiro_crew.dashboard.crew_api_conversations import Caller
from kiro_crew.dashboard.crew_api_grant_turn import GrantTurn
from kiro_crew.dashboard.crew_api_response_answer import Refusal
from kiro_crew.dashboard.crew_api_response_records import GRANT_UNVERIFIED, STOP_ASKED
from kiro_crew.dashboard.crew_api_stream_pool import StreamBusy, stream_ask, stream_write
from kiro_crew.executors import submit_crew_stream

logger = logging.getLogger(__name__)

#: How long a grant's turn runs before it is judged again. The
#: base RFC's lease (``components.yaml``, ``background``).
LEASE_SECS: float = 300.0
#: While an update of an installed App swaps its files, its grant reads as holding no
#: scope though nothing was taken away. How often that is asked again before it is
#: believed, and the pause between: numbers we chose, not measured.
UNSETTLED_TRIES: int = 20
UNSETTLED_PAUSE_SECS: float = 0.25
#: The live record's key of the ``GrantTurn`` a grant's ``POST /v1/responses`` turn runs
#: under, ``None`` for the owner's.
LEASED: Final = "crew_api_leased"
#: The live record's mark of a turn stopped because its grant would not start it now.
LEASE_LOST: Final = "crew_api_lease_lost"
#: The writes and leases in flight, held so the loop does not drop them.
_HELD: set["asyncio.Future[Any]"] = set()
#: The background turns that run on, held so the loop does not drop them.
_TURNS: set["asyncio.Task[Any]"] = set()
#: How many background turns and writes of their ends run per caller stream, for the
#: shutdown step.
_RUNNING: collections.Counter[str] = collections.Counter()


def stream_of(caller: Caller) -> str:
    """The instance stream a background turn of *caller* ends on."""
    from kiro_crew.dashboard.crew_api_instance_events import OWNER_STREAM

    return caller.grant or OWNER_STREAM


def _prepare(stream: str) -> None:
    from kiro_crew.dashboard import crew_api_instance_events as instance_events
    from kiro_crew.dashboard.crew_api_bot_wake import _grant_stream_open
    from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK

    with RETENTION_LOCK:
        works = _grant_stream_open(stream)
        if works is None:
            raise Refusal(503, "instance_unavailable", "the grant record is unavailable")
        if works is False:
            raise Refusal(403, "insufficient_scope", "the grant no longer works")
        log = instance_events.gateway_instance_log()
        log.prepare_if_open((stream,))
        if log.closed:
            raise Refusal(503, "instance_unavailable", "the gateway is stopping")
        if not log.prepared(stream):
            raise Refusal(500, "internal_error", "the turn could not be recorded")


async def prepare_stream(request: web.Request, state: Any, caller: Caller) -> str:
    """Write *caller*'s stream open marker before its turn is answered ``queued``, so
    a gateway that dies mid-turn leaves a stream that reads as broken, never as whole
    without the end. Counts the turn as running on it until :func:`turn_ended`.
    Raises :class:`Refusal` when the marker cannot be written, or the gateway is
    stopping: ``lose_running_wakes`` sets ``stopping`` in the shutdown step before
    :func:`lose_running_backgrounds`, so a turn that one misses is refused here."""
    from kiro_crew.dashboard.crew_api_bot_wake import wakes_of

    stream = stream_of(caller)
    try:
        await stream_ask(request, _prepare, stream)
    except StreamBusy:
        raise Refusal(
            503, "instance_unavailable", "the event streams are busy; ask again"
        ) from None
    # No await between this check and the count.
    if wakes_of(state).stopping:
        raise Refusal(503, "instance_unavailable", "the gateway is stopping")
    _RUNNING[stream] += 1
    return stream


def turn_ended(stream: str) -> None:
    """A background turn counted by :func:`prepare_stream`, or a write counted by
    :func:`_queue_write`, ended."""
    _RUNNING[stream] -= 1
    if _RUNNING[stream] <= 0:
        del _RUNNING[stream]


def hold_turn(task: "asyncio.Task[Any]", stream: str) -> None:
    """Keep *task*, a background turn :func:`prepare_stream` counted on *stream*, until
    it ends."""

    def ended(_task: "asyncio.Task[Any]") -> None:
        _TURNS.discard(task)
        turn_ended(stream)
        # A refusal before the turn started was the request's answer; anything later
        # is the turn's own failure, which its record and event already tell.
        failure = None if task.cancelled() else task.exception()
        if failure is not None and not isinstance(failure, Refusal):
            logger.warning("Crew API background turn ended with %s", type(failure).__name__)

    _TURNS.add(task)
    task.add_done_callback(ended)


async def lose_running_backgrounds(app: web.Application) -> None:
    """An ``on_shutdown`` step, before ``close_event_waits``: mark lost the stream of
    every caller with a background turn still running, or its end still being written:
    that end may never reach the disk."""
    from kiro_crew.dashboard.crew_api_bot_wake import _lose

    streams = set(_RUNNING)
    if not streams:
        return
    try:
        await stream_write(_lose, streams)
    except Exception as exc:  # noqa: BLE001 - the other shutdown steps still run
        logger.warning("Crew API background streams not marked lost: %s", type(exc).__name__)


def _hold(future: "asyncio.Future[Any]") -> None:
    _HELD.add(future)
    future.add_done_callback(_HELD.discard)


def _queue_write(stream: str, write: Callable[..., None], *args: Any) -> None:
    """Run *write* off the loop, counted as running on *stream* until it is done. The
    turn it ends is still counted here, so no shutdown step runs between the two."""
    future = asyncio.wrap_future(submit_crew_stream(partial(write, *args)))
    _RUNNING[stream] += 1
    _hold(future)
    future.add_done_callback(lambda _future: turn_ended(stream))


def _may_continue(turn: GrantTurn) -> bool | None:
    """Whether *turn*'s grant would be given it now; ``None`` while that cannot be told
    (:func:`_approval_settled`). Blocks; a record that cannot be read is a grant that
    cannot be verified."""
    try:
        told = told_once_settled(lambda: crew_api_grant_turn.may_continue(turn), turn.grant_id)
        # Ticked Bots that cannot be read do not say that the owner unticked this one.
        return None if told is False and crew_api_grant_turn.ticks_unread(turn) else told
    except Exception as exc:  # noqa: BLE001 - unverified is the answer, not a crash
        logger.warning("Crew API lease: the grant record is unreadable (%s)", type(exc).__name__)
        return False


def told_once_settled(holds: Callable[[], bool], grant_id: str) -> bool | None:
    """What *holds* says of grant *grant_id* now; ``None`` while that cannot be told
    (:func:`_approval_settled`). A no is asked again once the approval is settled: the
    first may have been read while an update of the App was still swapping its files.
    Blocks."""
    if holds():
        return True
    return holds() if _approval_settled(grant_id) else None


async def holds_once_settled(ask: Callable[[], bool | None]) -> bool:
    """*ask*, run off the loop and asked again while it answers ``None``: an update of the
    grant's App reads as nothing approved while it runs, and takes nothing away. ``False``
    once it is still ``None`` after :data:`UNSETTLED_TRIES`."""
    told = await asyncio.to_thread(ask)
    for _ in range(UNSETTLED_TRIES):
        if told is not None:
            break
        await asyncio.sleep(UNSETTLED_PAUSE_SECS)
        told = await asyncio.to_thread(ask)
    return bool(told)


def held_once_settled(ask: Callable[[], bool | None]) -> bool:
    """:func:`holds_once_settled` for a caller already off the loop. Blocks."""
    told = ask()
    for _ in range(UNSETTLED_TRIES):
        if told is not None:
            break
        time.sleep(UNSETTLED_PAUSE_SECS)
        told = ask()
    return bool(told)


async def stop_unverified(
    state: Any,
    store: Any,
    grant_id: str,
    entries: list[dict[str, Any]],
    request: web.Request | None = None,
) -> int:
    """Stop grant *grant_id*'s turns in *entries*, which it would not start now: each
    this cuts short ends ``incomplete`` with reason ``grant_unverified``. One already
    being stopped is stopped again and keeps that end. Returns how many."""
    from kiro_crew.dashboard.crew_api_response_cancel import _stop_turns_of_grant

    _mark_unverified(entries)
    return await _stop_turns_of_grant(state, store, grant_id, request, entries)


def _mark_unverified(entries: list[dict[str, Any]]) -> None:
    for entry in entries:
        if not entry.get(STOP_ASKED):
            entry[LEASE_LOST] = True


async def _judge(
    state: Any,
    store: Any,
    turn: GrantTurn,
    entry: dict[str, Any],
    request: web.Request | None = None,
) -> None:
    """Stop the turn of *entry* unless its grant would be given it now. While that cannot
    be told it is asked again (:func:`holds_once_settled`), and the turn stopped after."""
    if await holds_once_settled(lambda: _may_continue(turn)):
        return
    stopping = asyncio.ensure_future(stop_unverified(state, store, turn.grant_id, [entry], request))
    _hold(stopping)
    # The end of the turn must not cut the stop's own cleanup short.
    await asyncio.shield(stopping)


async def _judge_unread(
    state: Any, store: Any, entry: dict[str, Any], request: web.Request | None
) -> None:
    """:func:`_judge` for the sweep, which does not wait for it; ends with the turn."""
    judging = asyncio.ensure_future(_judge(state, store, entry[LEASED], entry, request))
    await asyncio.wait({judging, entry["ended"]}, return_when=asyncio.FIRST_COMPLETED)
    judging.cancel()


async def _lease(state: Any, store: Any, turn: GrantTurn, entry: dict[str, Any]) -> None:
    # Asked first at once: a scope or folder taken away between the turn's admission and its
    # live record is one no sweep saw. Asked until the turn ends, which cancels this.
    while True:
        await _judge(state, store, turn, entry)
        await asyncio.sleep(LEASE_SECS)


def _approval_settled(grant_id: str) -> bool:
    """Whether what grant *grant_id* may do can be told now: ``False`` while an update
    of an installed grant's App runs or its approval cannot be read, when its scopes
    read as none though nothing was taken away. Blocks."""
    from kiro_crew.apps.crew_api_grant import settled_scopes
    from kiro_crew.dashboard import local_authorization

    grant = local_authorization.gateway_local_authorization()._working_grant(grant_id)
    if grant is None or grant.get("kind") != local_authorization.KIND_INSTALLED:
        return True
    return settled_scopes(str(grant.get("app", ""))) is not None


async def stop_withdrawn(
    state: Any, store: Any, live: list[dict[str, Any]], request: web.Request | None = None
) -> int:
    """Stop the ``POST /v1/responses`` turns in *live* whose grant works but would not start them
    now, because the owner took away the Bot, a scope or the folder it works in, or
    deleted the Bot. A turn already being stopped keeps that end. When the grant record or the Bot roster
    cannot be read nothing is stopped here, and neither is a turn whose App's approval
    cannot be told now (:func:`_approval_settled`): the lease asks again, and refuses
    what it cannot verify. A turn whose App's ticked Bots cannot be read is judged as its
    lease judges it, but from now on and not awaited: a tick may be what the owner took
    away. Returns how many it stopped."""
    leased = [entry for entry in live if entry.get(LEASED) and not entry.get(STOP_ASKED)]
    if not leased:
        return 0
    unread: list[dict[str, Any]] = []

    def withdrawn() -> list[dict[str, Any]]:
        gone: list[dict[str, Any]] = []
        for entry in leased:
            turn = entry[LEASED]
            holds = partial(crew_api_grant_turn.may_continue, turn)
            if told_once_settled(holds, turn.grant_id) is False:
                (unread if crew_api_grant_turn.ticks_unread(turn) else gone).append(entry)
        return gone

    try:
        # Off the loop: it reads the config and the grant record.
        ended = await asyncio.to_thread(withdrawn)
    except Exception as exc:  # noqa: BLE001 - left to the lease
        logger.warning("Crew API withdrawn turns not checked: %s", type(exc).__name__)
        return 0
    for entry in unread:
        _hold(asyncio.ensure_future(_judge_unread(state, store, entry, request)))
    from kiro_crew.dashboard.crew_api_response_cancel import _start_stops, _wait_for_stops

    # Every grant's stops start before any is waited for.
    started = []
    for grant_id in sorted({entry[LEASED].grant_id for entry in ended}):
        turns = [entry for entry in ended if entry[LEASED].grant_id == grant_id]
        _mark_unverified(turns)
        started.append(_start_stops(state, store, grant_id, request, turns))
    return await _wait_for_stops(*started)


def hold_lease(
    state: Any, store: Any, turn: GrantTurn, entry: dict[str, Any]
) -> "asyncio.Task[None]":
    """Start the lease of a grant's turn *turn*, whose live record is
    *entry*. The caller cancels the task when the turn ends."""
    task = asyncio.ensure_future(_lease(state, store, turn, entry))
    _hold(task)
    return task


def ended_unverified(kept: dict[str, Any]) -> None:
    """Mark *kept*, the ``Response`` of a turn stopped as unverified, as that end. A turn
    that reached its own end before the stop did keeps it."""
    if kept["status"] == "cancelled":
        kept.update(status="incomplete", incomplete_details={"reason": GRANT_UNVERIFIED})


def _failed_unverified(failed: dict[str, Any]) -> None:
    failed.update(status="cancelled", error=None)
    ended_unverified(failed)


def raised_unverified(entry: dict[str, Any] | None, failed: dict[str, Any]) -> bool:
    """Whether the turn of *entry*, which ended by raising, was stopped as unverified:
    *failed*, its ``Response``, then gets that end in place of the failure."""
    if entry is None or not entry.get(LEASE_LOST):
        return False
    _failed_unverified(failed)
    return True


def short_end(response: dict[str, Any], failed: dict[str, Any]) -> dict[str, Any]:
    """*failed*, the short record kept in place of *response*, whose reply cannot be: it
    still says that the turn was stopped as unverified."""
    if response["incomplete_details"] == {"reason": GRANT_UNVERIFIED}:
        _failed_unverified(failed)
    return failed


#: The error message of a failed turn for a caller that may not read the turn.
_WITHHELD_ERROR: Final = "the turn failed; its message is not shown to this caller"


def withheld(response: dict[str, Any]) -> dict[str, Any]:
    """*response*, the answer of a call that did its work, for a caller that may not
    read the turn now: its id and end without the turn's output or the text of its error,
    whose code stays. A turn that completed reads as unverified, so its empty output is not
    taken as its whole reply. Every other field is the caller's own request, a count or a
    fixed word."""
    shown = {**response, "output": []}
    if shown["error"] is not None:
        shown["error"] = {**shown["error"], "message": _WITHHELD_ERROR}
    if shown["status"] == "completed":
        shown.update(status="incomplete", incomplete_details={"reason": GRANT_UNVERIFIED})
    return shown


def _write_end(stream: str, conversation_id: str | None, response_id: str, status: str) -> None:
    """Write a background turn's ``response.<status>`` to *stream* as one short
    ``InstanceLog.change`` of it, as a Bot wake writes its end
    (``crew_api_bot_wake._end``): an ended grant writes nothing, so a revoked grant's
    removed stream stays removed, and an unreadable one marks its stream lost.
    Blocks; never raises."""
    from kiro_crew.dashboard import crew_api_instance_events as instance_events
    from kiro_crew.dashboard.crew_api_bot_wake import _grant_stream_open
    from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK

    log = instance_events.gateway_instance_log()
    try:
        with RETENTION_LOCK:
            works = _grant_stream_open(stream)
            if works is False:
                return
            # Under the lock the shutdown step takes: it runs after this line, or this
            # line sees the log closed and marks the stream lost.
            if works is None or log.closed:
                log.lost(stream)
                return
            with log.change((stream,)):
                log.announce(
                    "response." + status,
                    conversation_id,
                    keys=(stream,),
                    response=response_id,
                    status=status,
                )
    except Exception as exc:  # noqa: BLE001 - the turn's end never fails for it
        logger.warning("Crew API background turn event not written: %s", type(exc).__name__)


def lose_end(caller: Caller) -> None:
    """Mark *caller*'s stream lost, off the loop, for a background turn that ended
    with no record a read can find: the app resyncs instead of reading an end that
    names a missing response. Not awaited; never raises."""
    from kiro_crew.dashboard.crew_api_bot_wake import _lose

    stream = stream_of(caller)

    def lose() -> None:
        try:
            _lose({stream})
        except Exception as exc:  # noqa: BLE001 - the turn's end never fails for it
            logger.warning("Crew API background stream not marked lost: %s", type(exc).__name__)

    _queue_write(stream, lose)


def announce_end(
    caller: Caller, conversation_id: str | None, response_id: str, status: str
) -> None:
    """Write a background turn's end to its caller's instance stream, off the loop.

    *status* is the status of the record that was kept.
    Not awaited: it is called from a ``finally`` a cancelled turn runs too, and the
    write never raises."""
    stream = stream_of(caller)
    _queue_write(stream, _write_end, stream, conversation_id, response_id, status)
