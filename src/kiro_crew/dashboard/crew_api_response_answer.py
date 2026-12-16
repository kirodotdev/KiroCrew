"""How one ``POST /v1/responses`` turn is answered: read until it ends, as JSON or a stream.

:func:`_answer` reads the turn's rows and its live record until the turn ends and builds
the ``Response`` it is answered with; :func:`_stream` sends the same turn as Responses
stream events. :func:`_answer_turn` answers a turn that wants its answer as data
(``text.format: json_schema``, ``crew_api_structured_output``) with its result.
:class:`_Answering` holds what every ``Response`` of one turn repeats, and
:class:`Refusal` is a request answered with its contract error. The route itself, its
request parsing and its records are ``crew_api_responses``.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from aiohttp import web

from kiro_crew.agent_sdk import TURN_STOP_REASON_CANCELLED
from kiro_crew.agent_sdk.drivers.acp_vocab import STOP_REASON_CANCEL_UNACKED
from kiro_crew.dashboard import crew_api_structured_output as structured
from kiro_crew.dashboard.chat_handlers import stop_slot_turn, write_sse_or_abort
from kiro_crew.dashboard.chat_utils import TURN_END_WIRE_CLS
from kiro_crew.dashboard.crew_api_errors import (
    CREW_API_VERSION,
    REQUEST_ID_HEADER,
    VERSION_HEADER,
    request_id_for,
)
from kiro_crew.dashboard.crew_api_response_feed import Feed, Part, feed_events
from kiro_crew.dashboard.crew_api_response_records import turn_task
from kiro_crew.dashboard.crew_api_response_stream import ASK, CALL, RESULT, Events, encode
from kiro_crew.dashboard.openai_compat import _redact, _TurnOutcome
from kiro_crew.dashboard.slot_buffers import stream_frames, stream_wait
from kiro_crew.dashboard.state import DashboardState, is_stop_event_row, parse_cls_meta, row_mid
from kiro_crew.dashboard.turn_dispatch import TurnTimeoutError, native_cancel_ack_timeout_secs

if TYPE_CHECKING:
    from kiro_crew.dashboard.crew_api_responses import ParsedRequest, _TurnStream

# The route's own logger: a turn's warnings read as the route's, wherever they are made.
logger = logging.getLogger("kiro_crew.dashboard.crew_api_responses")

#: The longest the reader sleeps before it looks again for a caller that left. The
#: Crew API's own keepalive interval for a stream (15 seconds).
WAKE_SECS: float = 15.0

#: The state ``turn_stop`` settles a Stop card on when the press stopped nothing.
_STOP_DECLINED: Final = "stop_declined_compacting"

# How the engine ended the turn, as the slot's ``_last_stop_reason`` says it.
_ENDED_CANCELLED: Final = "cancelled"  # the engine reported ``cancelled``
_ENDED_SILENT: Final = "silent"  # no last word, or ``error: cancel unacked``
_ENDED_ITSELF: Final = "itself"  # any other reason: ``end_turn``, a refusal, a stall
# The Stop card in the turn's rows.
_CARD_NONE: Final = "none"
_CARD_DECLINED: Final = "declined"  # the press stopped nothing
_CARD_PRESSED: Final = "pressed"  # any other state; a late press reads the same

#: Whether the answer is ``cancelled``: the turn's ending crossed with its Stop card.
#: A silent ending is what a turn that absorbed the cancel leaves, so the card
#: decides there and nowhere else.
_STOPPED: Final = {
    (_ENDED_CANCELLED, _CARD_NONE): True,
    (_ENDED_CANCELLED, _CARD_DECLINED): True,
    (_ENDED_CANCELLED, _CARD_PRESSED): True,
    (_ENDED_SILENT, _CARD_NONE): False,
    (_ENDED_SILENT, _CARD_DECLINED): False,
    (_ENDED_SILENT, _CARD_PRESSED): True,
    (_ENDED_ITSELF, _CARD_NONE): False,
    (_ENDED_ITSELF, _CARD_DECLINED): False,
    (_ENDED_ITSELF, _CARD_PRESSED): False,
}


class Refusal(Exception):
    """A request this route does not serve, as the contract error it is answered with."""

    def __init__(
        self, status: int, code: str, message: str, extra: dict[str, str] | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


class CallerGone(Refusal):
    """The caller's connection was lost while its turn ran, and the turn was stopped."""


# Tracebacks and reprs name the route's module, the import path callers use.
Refusal.__module__ = "kiro_crew.dashboard.crew_api_responses"
CallerGone.__module__ = "kiro_crew.dashboard.crew_api_responses"


@dataclass(frozen=True)
class _Answering:
    """One response being answered: what every ``Response`` object of it repeats."""

    response_id: str
    created_at: int
    parsed: ParsedRequest
    #: The conversation the turn runs in; ``None`` when none could be recorded for it.
    conversation: str | None = None
    #: Whether the turn is an app credential's: it sees calls as an app does.
    app: bool = False
    #: The first message item's id; the others are made from it
    #: (``crew_api_response_stream.item_id``).
    item_id: str = field(default_factory=lambda: "msg_" + uuid.uuid4().hex)
    #: The reply text of the turn's rows, as they were read: each ``chunk`` row's, or
    #: the first ``assistant`` row's while none came before it. The record is made
    #: from it alone.
    collected: list[str] = field(default_factory=list)
    #: The ``Response`` the record keeps, set once the turn is answered: its reply
    #: alone (:meth:`reply`), with the status the turn's outcome gives. The live
    #: answer's tool items and bounds never reach it.
    kept: dict[str, Any] = field(default_factory=dict)

    def reply(
        self,
        status: str,
        text: str = "",
        *,
        error: str | None = None,
        incomplete: str | None = None,
    ) -> dict[str, Any]:
        """The ``Response`` of a turn that said *text*: its reply as one message item."""
        output: list[dict[str, Any]] = []
        if text:
            output.append(
                {
                    "type": "message",
                    "id": self.item_id,
                    "role": "assistant",
                    "status": "completed" if status == "completed" else "incomplete",
                    "content": [{"type": "output_text", "text": text, "annotations": []}],
                }
            )
        return self.response(status, output, error=error, incomplete=incomplete)

    def response(
        self,
        status: str,
        output: list[dict[str, Any]] | None = None,
        *,
        error: str | None = None,
        incomplete: str | None = None,
        omitted: int = 0,
    ) -> dict[str, Any]:
        """The ``Response`` object: the JSON answer, and what a stream's events carry.
        *omitted* is how many tool calls and approvals its output leaves out."""
        crew: dict[str, Any] = {"ignored_parameters": self.parsed.ignored}
        if omitted:
            crew["omitted_tool_items"] = omitted
        response = {
            "id": self.response_id,
            "object": "response",
            "created_at": self.created_at,
            "status": status,
            "model": self.parsed.model,
            "output": list(output or []),
            "error": None if error is None else {"code": "server_error", "message": error},
            "incomplete_details": None if incomplete is None else {"reason": incomplete},
            "metadata": self.parsed.metadata,
            # Token counts are not known at this layer: null, never a made-up zero.
            "usage": None,
            "crew": crew,
        }
        if self.conversation is not None:
            response["conversation"] = {"id": self.conversation}
        return response


def _client_gone(request: web.Request) -> bool:
    """Whether the caller's connection is lost. Nothing cancels a handler for it."""
    return request.transport is None


async def _settled(task: "asyncio.Task[Any]") -> BaseException | None:
    """How *task* ended: its exception, a ``CancelledError`` when it was cancelled,
    ``None`` for a clean end or a task still running when the wait ran out.

    The ``done`` row is written inside the turn, so the task ends just after it. The
    wait is bounded by the engine's own cancel-acknowledgement budget.
    """
    await asyncio.wait({task}, timeout=native_cancel_ack_timeout_secs())
    if not task.done():
        return None
    if task.cancelled():
        return asyncio.CancelledError()
    return task.exception()


def _stop_took_effect(slot: Any) -> bool:
    """Stop evidence for a private request or wake session, which has no successor."""
    return _stop_evidence(slot._last_stop_reason, slot.messages)


def _stop_evidence(reason: str, rows: list[dict[str, Any]]) -> bool:
    """Whether a Stop cut this turn short, by the turn's own account.

    The whole rule is :data:`_STOPPED`: the captured ending, crossed with the
    Stop card in the supplied turn rows.
    """
    if reason == TURN_STOP_REASON_CANCELLED:
        ending = _ENDED_CANCELLED
    elif reason in ("", STOP_REASON_CANCEL_UNACKED):
        ending = _ENDED_SILENT
    else:
        ending = _ENDED_ITSELF
    card = _CARD_NONE
    for row in rows:
        if is_stop_event_row(row):
            state = (parse_cls_meta(row.get("cls") or "") or {}).get("state")
            if state != _STOP_DECLINED:
                card = _CARD_PRESSED
                break
            card = _CARD_DECLINED
    return _STOPPED[ending, card]


async def _answer(
    request: web.Request | None,
    state: DashboardState,
    slot: Any,
    task: "asyncio.Task[Any] | None",
    answering: _Answering,
    said: "Callable[[Part | None], Awaitable[None]] | None" = None,
    turn_stream: "_TurnStream | None" = None,
    epoch: int | None = None,
    turn: int | None = None,
) -> dict[str, Any]:
    """Read the turn until it ends, and build the ``Response`` it is answered with.

    The reply text is the rows', as it always was (:attr:`_Answering.collected`), and
    the record keeps it alone (:attr:`_Answering.kept`). A :class:`Feed` places the
    turn's tool calls and approvals among it, from the turn's live record, for the
    live answer only. *said* is how a stream follows the turn: it is awaited with each
    part (a piece of reply text, a tool call, its result, an approval) as it is read,
    and with ``None`` when a wait ended with nothing new. *turn_stream* is the turn's
    conversation stream, which is told of each tool prompt as its row is read.
    *request* is ``None`` for a turn no caller waits on (a schedule's run,
    ``crew_api_schedule_runs``): there is no reader to lose.

    *epoch* and *turn* are set for a turn in a chat an app opened, a session the owner
    types in too (``crew_api_chat_conversations``): the turn reads only its own epoch's
    frames (``slot_buffers.stream_frames``), so an owner's send that starts a new
    epoch never feeds this answer, and it ends at its own turn's boundary row. It
    follows only the tasks that run *turn* (``turn_task``), its own recoveries, never
    a later turn in the session.
    """
    if task is None:  # Stop landed while the chat was reserved, before dispatch.
        answering.kept.clear()
        answering.kept.update(answering.reply("cancelled"))
        return answering.response("cancelled")
    feed = Feed(state, slot, app=answering.app, collected=answering.collected, turn=turn)
    outcome = _TurnOutcome()

    async def _tell(parts: list[Part]) -> None:
        if said is not None:
            for part in parts:
                await said(part)

    stop_rows: list[dict[str, Any]] = []
    stop_reason = ""
    ended = False
    while not ended:
        # Recovery hands the cycle to a new task. Keep its ending, not the
        # predecessor's; the terminal done row clears slot.task before settling.
        task = turn_task(slot, turn) or task
        # Read before the drain: a turn that ended meanwhile has written its last row.
        finished = task.done()
        # Taken before the record is read: a part added after the read sets it.
        changed = feed.changed()
        asked: set[tuple[str, str]] = set()
        rows = slot.drain() if epoch is None else stream_frames(slot, epoch)
        for row in rows:
            if epoch is not None and row.get("cls") == TURN_END_WIRE_CLS:
                # This turn is over: what follows is a turn the session queued after
                # it (in a chat an app opened, the owner's), never a recovery of it.
                stop_reason = row.get("content") or ""
                ended = True
                break
            if epoch is not None and is_stop_event_row(row):
                stop_rows.append(row)
            outcome.observe(row)
            if row.get("cls") == "done":
                ended = True
                break
            # Capture the exact request before any await can replace it in this slot.
            if row.get("role") == "permission":
                request_id = (parse_cls_meta(row.get("cls") or "") or {}).get("approval_id")
                instance = row_mid(row)
                if isinstance(request_id, str) and instance is not None:
                    asked.add((request_id, instance))
            await _tell(feed.from_row(row))
        # Never final here: an approval whose id is still read waits for the read below.
        await _tell(feed.from_record(final=False))
        if ended or finished:
            break
        if asked and turn_stream is not None:
            await turn_stream.approvals_raised(state, slot.key, asked)
        if request is not None and _client_gone(request):
            if turn is None or turn_task(slot, turn) is not None:
                # Only while this turn holds the session: a later one is not the caller's.
                await stop_slot_turn(state, slot, source="crew_api", escalate=False)
            await _settled(task)
            raise CallerGone(500, "internal_error", "the caller closed the connection")
        # A new row or the turn's end, whichever comes first: a turn that dies
        # without a row sets no event.
        row_written = asyncio.ensure_future(
            slot.event.wait() if epoch is None else stream_wait(slot, epoch)
        )
        waits: set[asyncio.Future[Any]] = {row_written, task}
        if changed is not None:
            waits.add(asyncio.ensure_future(changed.wait()))
        try:
            woke, _ = await asyncio.wait(
                waits, timeout=WAKE_SECS, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            for waiting in waits - {task}:
                waiting.cancel()
        if not woke and said is not None:
            await said(None)
    stopped = _stop_evidence(stop_reason, stop_rows) if epoch is not None else False
    failure = await _settled(task)
    # An approval whose id is still being read gets it: bounded by the reader's own wake.
    reads = feed.pending()
    if reads:
        await asyncio.wait(reads, timeout=WAKE_SECS)
    # What the record still holds once the turn ended, read before the answer is built.
    await _tell(feed.from_record(final=True))

    text = _redact("".join(answering.collected))

    def output(status: str) -> list[dict[str, Any]]:
        # A turn that wants its answer as data gives no reply text: its tool items take
        # the places its stream gives them.
        as_data = answering.parsed.output_format is not None
        return feed.output(answering.item_id, status, text=not as_data)

    def respond(status: str, items: list[dict[str, Any]], **fields: Any) -> dict[str, Any]:
        # The record keeps the reply alone, with the turn's own status: no live bound,
        # tool item or count reaches it.
        answering.kept.clear()
        answering.kept.update(answering.reply(status, "" if status == "failed" else text, **fields))
        return answering.response(status, items, omitted=feed.omitted, **fields)

    if isinstance(failure, TurnTimeoutError):
        return respond("incomplete", output("incomplete"), incomplete="turn_time_limit")
    cancelled = isinstance(failure, asyncio.CancelledError)
    if failure is not None and not cancelled:
        # It raised: the same answer whether or not a Stop was pressed meanwhile.
        logger.warning("Crew API turn %s failed: %s", answering.response_id, type(failure).__name__)
        raise Refusal(500, "internal_error", "the turn could not be run")
    # The owner can stop this session from another client: the turn absorbs the
    # cancel and still ends its cycle.
    if epoch is None:
        stopped = _stop_took_effect(slot)
    if cancelled or stopped:
        return respond("cancelled", output("cancelled"))
    if not ended:
        # It ended without the row that closes a turn's cycle.
        logger.warning("Crew API turn %s failed: no end", answering.response_id)
        raise Refusal(500, "internal_error", "the turn could not be run")
    if outcome.reason is not None:
        # Its calls and approvals, as its stream gives them; its reply text stays out,
        # as a failed JSON answer has always given it.
        ran = [item for item in output("failed") if item["type"] != "message"]
        return respond("failed", ran, error=outcome.reason)
    live = respond("completed", output("completed"))
    bounded = feed.bounded
    if bounded is not None:
        # Its live record passed a bound while the turn ran on: the live answer's tool
        # items are cut short. The reply is the rows' and the record stays ``completed``.
        live = answering.response(
            "incomplete", output("incomplete"), incomplete=bounded, omitted=feed.omitted
        )
    return live


@dataclass(frozen=True)
class _ResultRun:
    """A turn that wants its answer as data (``crew_api_structured_output``)."""

    turn: structured.ResultTurn
    #: Starts the one more turn a turn that ended without a result is given.
    nudge: "Callable[[], asyncio.Task[Any]]"
    #: Whether a stop was asked for the turn (the cancel route, a grant that ended):
    #: then no more attempt starts.
    stopped: "Callable[[], bool]" = lambda: False


def _as_data(answering: _Answering, live: dict[str, Any], kept: dict[str, Any]) -> dict[str, Any]:
    """The live answer of a turn that wants its answer as data, whose record keeps *kept*.

    Its output is *live*'s tool calls and approvals, then *kept*'s output (the result,
    or nothing): the reply text is never given. A live answer cut short at a bound of
    its tool items keeps that ``incomplete`` over a ``completed`` *kept*, as
    :func:`_answer` gives it. The record keeps *kept* alone.
    """
    answering.kept.clear()
    answering.kept.update(kept)
    ran = [item for item in live["output"] if item["type"] != "message"]
    answer = {**kept, "output": ran + kept["output"], "crew": live["crew"]}
    if kept["status"] == "completed" and live["status"] == "incomplete":
        answer.update(status="incomplete", incomplete_details=live["incomplete_details"])
    return answer


async def _answer_turn(
    request: web.Request,
    state: DashboardState,
    slot: Any,
    task: "asyncio.Task[Any] | None",
    answering: _Answering,
    said: "Callable[[Part | None], Awaitable[None]] | None",
    turn_stream: "_TurnStream | None",
    result: _ResultRun | None,
    epoch: int | None = None,
    turn: int | None = None,
) -> dict[str, Any]:
    """The ``Response`` the turn is answered with: :func:`_answer`'s for a text answer.

    A turn that wants its answer as data is answered with its result, as JSON, and
    never with its reply text. One that ends without a result is asked once more; with
    still none it is ``incomplete``, reason ``output_schema_mismatch``. A turn that
    did not complete keeps its own status and has no result. Each answer gives the
    turn's tool calls and approvals before the result (:func:`_as_data`); whether the
    turn completed is its own outcome, the status its record keeps
    (:attr:`_Answering.kept`). *epoch* and *turn* are :func:`_answer`'s, for a turn in
    a chat an app opened; such a turn never wants its answer as data.
    """
    final = await _answer(request, state, slot, task, answering, said, turn_stream, epoch, turn)
    if result is None:
        return final
    if answering.kept["status"] == "completed" and result.turn.result is None:
        if result.stopped():
            return _as_data(answering, final, answering.response("cancelled"))
        # The second attempt's feed reads the first one's record again, so its answer
        # holds the tool items of both.
        final = await _answer(request, state, slot, result.nudge(), answering, said, turn_stream)
    if answering.kept["status"] != "completed":
        return _as_data(answering, final, {**answering.kept, "output": []})
    if result.turn.result is None:
        mismatch = answering.response("incomplete", incomplete=structured.MISMATCH)
        return _as_data(answering, final, mismatch)
    text = structured.output_text(result.turn.result)
    return _as_data(answering, final, answering.reply("completed", text))


async def _stream(
    request: web.Request,
    state: DashboardState,
    slot: Any,
    task: "asyncio.Task[Any] | None",
    answering: _Answering,
    keep: "Callable[[dict[str, Any], dict[str, Any] | None], Awaitable[None]]",
    turn_stream: "_TurnStream | None",
    result: _ResultRun | None = None,
    epoch: int | None = None,
    turn: int | None = None,
) -> web.StreamResponse:
    """Answer the turn as Responses stream events, and *keep* how it ended.

    The events end on the ``Response`` the JSON answer would be. The headers leave
    before the turn ends, so a turn that cannot be answered is an ``error`` event.
    A turn that wants its answer as data streams its tool calls and approvals and none
    of its reply text: its result is one text delta, sent once the turn has ended.
    """
    resp = web.StreamResponse()
    resp.content_type = "text/event-stream"
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    # The owner gate adds these after the handler returns, when a stream's headers have left.
    resp.headers[REQUEST_ID_HEADER] = request_id_for(request)
    resp.headers[VERSION_HEADER] = CREW_API_VERSION
    events = Events(answering.item_id)
    #: The text deltas whose writes succeeded, across every message item: the reply
    #: text the reader was sent, which a stream cut short keeps.
    written: list[str] = []

    async def _write(batch: list[dict[str, Any]]) -> None:
        for event in batch:
            await write_sse_or_abort(request, resp, encode(event))
            if event["type"] == "response.output_text.delta":
                written.append(event["delta"])

    #: When the stream last sent a keepalive for reply text it did not send.
    kept_alive = [time.monotonic()]
    #: The approvals sent: a second attempt's feed gives the first one's again.
    asked: set[str] = set()

    async def _said(part: Part | None) -> None:
        if part is not None and (result is None or part[0] in (CALL, RESULT)):
            await _write(feed_events(events, part))
        elif part is not None and part[0] == ASK:
            if part[1]["id"] not in asked:
                asked.add(part[1]["id"])
                await _write(feed_events(events, part))
        elif part is None or time.monotonic() - kept_alive[0] >= WAKE_SECS:
            # A turn whose reply text is not streamed still shows it is alive.
            kept_alive[0] = time.monotonic()
            await write_sse_or_abort(request, resp, b": keepalive\n\n")

    def _reply_sent(ended: bool = False) -> Events:
        # The record keeps the stream of the reply alone: each row's text through a
        # stream redactor of its own, as the stream sent the reply before it gave
        # tool items. A turn that wants its answer as data sends no reply text: its
        # record keeps its result, once *ended*, as the one delta the stream sent.
        sent = Events(answering.item_id)
        if result is None:
            for text in answering.collected:
                sent.text(text)
        elif ended:
            for item in answering.kept["output"]:
                sent.delta(item["content"][0]["text"])
        return sent

    kept = False
    answered = False
    try:
        await resp.prepare(request)
        await _write(events.start(answering.response("in_progress")))
        try:
            final = await _answer_turn(
                request, state, slot, task, answering, _said, turn_stream, result, epoch, turn
            )
            answered = True
        except CallerGone:
            # Stopped for a reader that left: the ending the write path below keeps.
            raise ConnectionResetError from None
        except Refusal as refusal:
            batch = events.error(refusal.message)
            sent = _reply_sent()
            record = answering.reply("failed", error=refusal.message)
            closed_on_error = True
        else:
            batch = []
            if result is not None:
                for item in final["output"]:
                    if item["type"] == "message":
                        batch += events.delta(item["content"][0]["text"], item["id"])
            batch += events.end(final)
            sent = _reply_sent(ended=True)
            record = sent.end(answering.kept)[-1]["response"]
            closed_on_error = False
        # Kept before the last events leave: a reader that saw the turn end finds it.
        kept = True
        await keep(
            record,
            {
                "deltas": list(sent.deltas),
                "item_id": answering.item_id,
                "error": closed_on_error,
            },
        )
        await _write(batch)
    except ConnectionResetError:
        # The reader is gone: nobody is left to read this turn. A recovery may have
        # handed it to a new task meanwhile. In a chat's session the turn that holds
        # it may be the owner's, and once the answer is read this turn has ended.
        own = turn_task(slot, turn) if task is not None else None
        task = own or task
        if (
            task is not None
            and not task.done()
            and (turn is None or (not answered and own is task))
        ):
            await stop_slot_turn(state, slot, source="crew_api", escalate=False)
            await _settled(task)
        if not kept:
            # The reader holds the id. The stream it was sent has no end, so the
            # record keeps nothing of it and a later stream is made from this Response.
            # Its text is the text the reader was sent: what the redactor still held, and
            # text read but not written, stay out.
            await keep(answering.reply("cancelled", "".join(written)), None)
    return resp
