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
from kiro_crew.dashboard import turn_credit_cap
from kiro_crew.dashboard.chat_handlers import stop_slot_turn, write_sse_or_abort
from kiro_crew.dashboard.crew_api_errors import (
    CREW_API_VERSION,
    REQUEST_ID_HEADER,
    VERSION_HEADER,
    request_id_for,
)
from kiro_crew.dashboard.crew_api_response_feed import Feed, Part, feed_events
from kiro_crew.dashboard.crew_api_response_stream import ASK, CALL, RESULT, Events, encode, writes
from kiro_crew.dashboard.openai_compat import _redact, _TurnOutcome
from kiro_crew.dashboard.state import DashboardState, is_stop_event_row, parse_cls_meta, row_mid
from kiro_crew.dashboard.turn_dispatch import TurnTimeoutError, native_cancel_ack_timeout_secs
from kiro_crew.llm_helpers import crew_api_usage

if TYPE_CHECKING:
    from kiro_crew.dashboard.crew_api_responses import ParsedRequest, _TurnStream
    from kiro_crew.dashboard.crew_api_turn_withdrawal import TurnHold

# The route's own logger: a turn's warnings read as the route's, wherever they are made.
logger = logging.getLogger("kiro_crew.dashboard.crew_api_responses")

#: The longest the reader sleeps before it looks again for a caller that left. The
#: Crew API's own keepalive interval for a stream (15 seconds).
WAKE_SECS: float = 15.0

#: ``incomplete_details.reason`` of a turn that reached its time limit.
TIME_LIMIT: Final = "turn_time_limit"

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
    #: The session the turn runs in, made for this response alone, so what the engine
    #: billed it is this response's usage; ``None`` when no turn ran.
    slot: Any = field(default=None, repr=False)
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
            # What the engine billed the turn, once it ended: null when it reported nothing.
            "usage": None,
            "crew": crew,
        }
        if self.slot is not None and status not in ("queued", "in_progress"):
            response["usage"] = crew_api_usage(self.slot._billed_usage)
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
    """Whether a Stop cut this turn short, by the turn's own account.

    The whole rule is :data:`_STOPPED`: the engine's last word on the slot, crossed
    with the Stop card in the turn's rows.
    """
    reason = slot._last_stop_reason
    if reason == TURN_STOP_REASON_CANCELLED:
        ending = _ENDED_CANCELLED
    elif reason in ("", STOP_REASON_CANCEL_UNACKED):
        ending = _ENDED_SILENT
    else:
        ending = _ENDED_ITSELF
    card = _CARD_NONE
    for row in slot.messages:
        if is_stop_event_row(row):
            state = (parse_cls_meta(row.get("cls") or "") or {}).get("state")
            if state != _STOP_DECLINED:
                card = _CARD_PRESSED
                break
            card = _CARD_DECLINED
    return _STOPPED[ending, card]


def _stop_pressed(slot: Any) -> bool:
    """Whether a Stop was pressed in this session and taken, however its turn then ended.

    Run now leaves the same card and stops no request: it makes room for a message. A
    Stop pressed on top of it kills the turn on that same card, which is marked at once
    (``_stop_escalated_card_id``) and settles only when the session was reset.
    """
    for row in slot.messages:
        if not is_stop_event_row(row):
            continue
        card = parse_cls_meta(row.get("cls") or "") or {}
        killed = (
            card.get("state") == "force_stopped" or card.get("id") == slot._stop_escalated_card_id
        )
        if killed or not (card.get("interrupt") or card.get("state") == _STOP_DECLINED):
            return True
    return False


def _look_secs(told: float | None, now: float) -> float:
    """How long the next wait may last: up to *WAKE_SECS*, or, for a refused turn's
    reader last sent a keepalive at *told*, only until the next one is due."""
    if told is None:
        return WAKE_SECS
    return max(0.0, told + WAKE_SECS - now)


async def _answer(
    request: web.Request | None,
    state: DashboardState,
    slot: Any,
    task: "asyncio.Task[Any]",
    answering: _Answering,
    said: "Callable[[list[Part]], Awaitable[None]] | None" = None,
    turn_stream: "_TurnStream | None" = None,
) -> dict[str, Any]:
    """Read the turn until it ends, and build the ``Response`` it is answered with.

    The reply text is the rows', as it always was (:attr:`_Answering.collected`), and
    the record keeps it alone (:attr:`_Answering.kept`). A :class:`Feed` places the
    turn's tool calls and approvals among it, from the turn's live record, for the
    live answer only. *said* is how a stream follows the turn: it is awaited with every
    part (a piece of reply text, a tool call, its result, an approval) one look at the
    turn found ready, together, and with none when a wait ended with nothing new. A look
    never waits for more parts. *turn_stream* is the turn's
    conversation stream, which is told of each tool prompt as its row is read.
    *request* is ``None`` for a turn no caller waits on (a schedule's run,
    ``crew_api_schedule_runs``): there is no reader to lose.
    """
    feed = Feed(state, slot, app=answering.app, collected=answering.collected)
    outcome = _TurnOutcome()

    async def _tell(parts: list[Part]) -> None:
        if said is not None and parts:
            await said(parts)

    ended = False
    # Set once the drain reaches the note of a turn of this request that admission
    # refused. The session lives until the queued message behind it ends, so the rows are
    # still read for that end, and no part of them is the answer's.
    past_refusal = False
    #: When a refused turn's reader was last sent a keepalive; ``None`` before the first.
    told: float | None = None
    while not ended:
        # Recovery hands the cycle to a new task. Keep its ending, not the
        # predecessor's; the terminal done row clears slot.task before settling.
        task = slot.task or task
        # Read before the drain: a turn that ended meanwhile has written its last row.
        finished = task.done()
        # Taken before the record is read: a part added after the read sets it.
        changed = feed.changed()
        asked = False
        ready: list[Part] = []
        for row in slot.drain():
            refused_at = slot._request_unstarted_row
            past_refusal = past_refusal or (bool(refused_at) and row_mid(row) == refused_at)
            if past_refusal:
                if row.get("cls") == "done":
                    ended = True
                    break
                continue
            if not turn_credit_cap.is_no_failure(slot, row):
                outcome.observe(row)
            if row.get("cls") == "done":
                ended = True
                break
            # The prompt's future is registered in the step that wrote its row.
            asked = asked or row.get("role") == "permission"
            ready += feed.from_row(row)
        # Never final here: an approval whose id is still read waits for the read below.
        unstarted = slot._request_unstarted_row is not None
        await _tell(ready + ([] if unstarted else feed.from_record(final=False)))
        if ended or finished:
            break
        # A queued message's rows are not sent, and each one cuts the wait short: the
        # reader of a refused turn is kept alive by the clock, here alone, and no wait
        # below outlasts the next keepalive.
        if (
            unstarted
            and said is not None
            and (told is None or not _look_secs(told, time.monotonic()))
        ):
            told = time.monotonic()
            await said([])
        if asked and turn_stream is not None:
            await turn_stream.approvals_raised(state, slot.key)
        # A refused turn left nothing of the caller's to stop: what runs now is queued work.
        # The marker is read here, after the writes above: admission can refuse during one.
        if request is not None and slot._request_unstarted_row is None and _client_gone(request):
            await stop_slot_turn(state, slot, source="crew_api", escalate=False)
            await _settled(task)
            raise CallerGone(500, "internal_error", "the caller closed the connection")
        # A new row or the turn's end, whichever comes first: a turn that dies
        # without a row sets no event.
        row_written = asyncio.ensure_future(slot.event.wait())
        waits: set[asyncio.Future[Any]] = {row_written, task}
        waits.update(asyncio.ensure_future(signal.wait()) for signal in changed)
        wait_secs = WAKE_SECS if told is None else _look_secs(told, time.monotonic())
        try:
            woke, _ = await asyncio.wait(
                waits, timeout=wait_secs, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            for waiting in waits - {task}:
                waiting.cancel()
        if not woke and said is not None and told is None:
            await said([])
    failure = await _settled(task)
    wanted = structured.turn_of(slot)
    if wanted is not None and (
        failure is not None
        or not ended
        or slot._credit_stopped
        or slot._request_unstarted_row is not None
        or (outcome.reason if slot._request_error is None else slot._request_error)
        or _stop_took_effect(slot)
        or _stop_pressed(slot)
    ):
        wanted.may_ask_again = False  # this ending is the answer: there is no more to stop
    # An approval whose id is still being read gets it: bounded by the reader's own wake.
    reads = feed.pending()
    # A refused turn's answer reads none of them, and its reader hears nothing meanwhile.
    if reads and slot._request_unstarted_row is None:
        await asyncio.wait(reads, timeout=WAKE_SECS)
    # What the record still holds once the turn ended, read before the answer is built.
    unstarted = slot._request_unstarted_row is not None
    if not unstarted:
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

    def completed() -> dict[str, Any]:
        live = respond("completed", output("completed"))
        bounded = feed.bounded
        if bounded is not None:
            # Its live record passed a bound while the turn ran on: the live answer's tool
            # items are cut short. The reply is the rows' and the record stays ``completed``.
            live = answering.response(
                "incomplete", output("incomplete"), incomplete=bounded, omitted=feed.omitted
            )
        return live

    # A capped turn is not retried after an error, so a result it handed in is given,
    # whatever the turn then ended on.
    data = wanted if slot._max_credits is not None else None
    given = data is not None and data.result is not None
    if wanted is not None and wanted.stopped:
        # A Stop taken after the turn ended, whatever that turn ended on.
        return respond("cancelled", output("cancelled"))
    if unstarted:
        # Whatever the queued message ended on, a turn of this request never ran. The one
        # refused can be its continuation, after it handed its result in.
        if given:
            return completed()
        ran = [item for item in output("failed") if item["type"] != "message"]
        return respond("failed", ran, error=_redact(slot._request_error) or None)
    if isinstance(failure, TurnTimeoutError):
        return respond("incomplete", output("incomplete"), incomplete=TIME_LIMIT)
    cancelled = isinstance(failure, asyncio.CancelledError)
    if failure is not None and not cancelled:
        # It raised: the same answer whether or not a Stop was pressed meanwhile.
        logger.warning("Crew API turn %s failed: %s", answering.response_id, type(failure).__name__)
        raise Refusal(500, "internal_error", "the turn could not be run")
    # The owner can stop this session from another client: the turn absorbs the
    # cancel and still ends its cycle.
    if cancelled or _stop_took_effect(slot):
        return respond("cancelled", output("cancelled"))
    if slot._credit_stopped and not given:
        return respond(
            "incomplete", output("incomplete"), incomplete=turn_credit_cap.BUDGET_EXCEEDED
        )
    if not ended:
        # It ended without the row that closes a turn's cycle.
        logger.warning("Crew API turn %s failed: no end", answering.response_id)
        raise Refusal(500, "internal_error", "the turn could not be run")
    # The kept error was read inside the chat turn, where the owner's setting can leave a
    # text unredacted, so it is redacted here, before the answer and its record are built.
    kept = slot._request_error
    error = outcome.reason if kept is None else (_redact(kept) or None)
    if error is not None and not given:
        # Its calls and approvals, as its stream gives them; its reply text stays out,
        # as a failed JSON answer has always given it.
        ran = [item for item in output("failed") if item["type"] != "message"]
        return respond("failed", ran, error=error)
    return completed()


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
    request: web.Request | None,
    state: DashboardState,
    slot: Any,
    task: "asyncio.Task[Any]",
    answering: _Answering,
    said: "Callable[[list[Part]], Awaitable[None]] | None",
    turn_stream: "_TurnStream | None",
    result: _ResultRun | None,
) -> dict[str, Any]:
    """The ``Response`` the turn is answered with: :func:`_answer`'s for a text answer.

    A turn that wants its answer as data is answered with its result, as JSON, and
    never with its reply text. One that ends without a result is asked once more, unless
    a stop was asked for or pressed meanwhile (``cancelled``); with still none it is
    ``incomplete``, reason ``output_schema_mismatch``. A turn that ran out of time stays
    ``incomplete``, reason ``turn_time_limit``, and gives the last result it handed in,
    which was checked. Any other turn that did not complete keeps its own status and has
    no result. Each answer gives the turn's tool calls and approvals before the result
    (:func:`_as_data`); whether the turn completed is its own outcome, the status its
    record keeps (:attr:`_Answering.kept`).
    """
    final = await _answer(request, state, slot, task, answering, said, turn_stream)
    if result is None:
        return final
    # From here a Stop ends the attempt it finds: nothing awaits before the next one starts.
    result.turn.may_ask_again = False
    if answering.kept["status"] == "completed" and result.turn.result is None:
        # A Stop pressed during the first attempt or since it ended keeps its word, also
        # when that attempt ended by itself.
        if result.stopped() or _stop_pressed(slot):
            return _as_data(answering, final, answering.response("cancelled"))
        # The second attempt's feed reads the first one's record again, so its answer
        # holds the tool items of both.
        # A turn continued after an engine cancel has had its one more attempt.
        if not result.turn.cancel_continued:
            again = result.nudge()
            final = await _answer(request, state, slot, again, answering, said, turn_stream)
    if answering.kept["status"] != "completed":
        kept = {**answering.kept, "output": []}
        timed_out = kept["incomplete_details"] == {"reason": TIME_LIMIT}
        if timed_out and result.turn.result is not None:
            text = structured.output_text(result.turn.result)
            kept["output"] = answering.reply("incomplete", text)["output"]
        return _as_data(answering, final, kept)
    if result.turn.result is None:
        mismatch = answering.response("incomplete", incomplete=structured.MISMATCH)
        return _as_data(answering, final, mismatch)
    text = structured.output_text(result.turn.result)
    return _as_data(answering, final, answering.reply("completed", text))


async def _stream(
    request: web.Request,
    state: DashboardState,
    slot: Any,
    task: "asyncio.Task[Any]",
    answering: _Answering,
    keep: "Callable[[dict[str, Any], dict[str, Any] | None], Awaitable[None]]",
    turn_stream: "_TurnStream | None",
    result: _ResultRun | None = None,
    hold: "TurnHold | None" = None,
) -> web.StreamResponse:
    """Answer the turn as Responses stream events, and *keep* how it ended.

    The events end on the ``Response`` the JSON answer would be. The headers leave
    before the turn ends, so a turn that cannot be answered is an ``error`` event.
    A turn that wants its answer as data streams its tool calls and approvals and none
    of its reply text: its result is one text delta, sent once the turn has ended.
    A grant's turn passes its *hold*, asked before each write: a caller the owner took the
    turn from is sent one ``error`` event and nothing more, and the turn is stopped, then
    read to its end and kept. Its events that are ready together leave in one write
    (``crew_api_response_stream.writes``), so they are judged once; the owner's leave one
    by one.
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

    #: Set once nothing more is written: the turn was taken from the caller, or the
    #: reader left a refused turn.
    refused = False

    async def _send(frame: bytes, number: int | None = None) -> bool:
        nonlocal refused
        if refused:
            return False
        error = await hold.error_now() if hold is not None else None
        if hold is None or error is None:
            try:
                await write_sse_or_abort(request, resp, frame)
            except ConnectionResetError:
                if slot._request_unstarted_row is None:
                    raise
                # A turn of this request was refused, so there is nothing of the caller's
                # to stop: what runs now is queued work, read to its end and not sent.
                refused = True
                return False
            return True
        refused = True
        hold.stop(running=not (slot.task or task).done())
        await write_sse_or_abort(request, resp, encode(events.refused(**error, number=number)))
        return False

    async def _write(batch: list[dict[str, Any]]) -> None:
        most = None if hold is not None else 0
        for first, end, data in writes([encode(event) for event in batch], most):
            if not await _send(data, batch[first]["sequence_number"]):
                return
            for event in batch[first:end]:
                if event["type"] == "response.output_text.delta":
                    written.append(event["delta"])

    #: When the stream last sent a keepalive for reply text it did not send.
    kept_alive = [time.monotonic()]
    #: The approvals sent: a second attempt's feed gives the first one's again.
    asked: set[str] = set()

    async def _said(parts: list[Part]) -> None:
        batch: list[dict[str, Any]] = []
        unsent = False
        for part in parts:
            if result is None or part[0] in (CALL, RESULT):
                batch += feed_events(events, part)
            elif part[0] != ASK:
                unsent = True
            elif part[1]["id"] not in asked:
                asked.add(part[1]["id"])
                batch += feed_events(events, part)
        await _write(batch)
        if not parts or (unsent and time.monotonic() - kept_alive[0] >= WAKE_SECS):
            # A turn whose reply text is not streamed still shows it is alive.
            kept_alive[0] = time.monotonic()
            await _send(b": keepalive\n\n")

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
    try:
        await resp.prepare(request)
        await _write(events.start(answering.response("in_progress")))
        try:
            final = await _answer_turn(
                request, state, slot, task, answering, _said, turn_stream, result
            )
        except CallerGone:
            # Stopped for a reader that left: the ending the write path below keeps.
            raise ConnectionResetError from None
        except Refusal as refusal:
            sent = _reply_sent()
            record = answering.reply("failed", error=refusal.message)
            if hold is not None and hold.raised(refusal, record):
                # Stopped as unverified: the stream closes on that end, as the record does.
                batch = events.end(record)
                record = sent.end(record)[-1]["response"]
                closed_on_error = False
            else:
                batch = events.error(refusal.message)
                closed_on_error = True
        else:
            if hold is not None:
                hold.mark(answering.kept, final)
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
        # handed it to a new task meanwhile.
        task = slot.task or task
        if not task.done():
            await stop_slot_turn(state, slot, source="crew_api", escalate=False)
            await _settled(task)
        if not kept:
            # The reader holds the id. The stream it was sent has no end, so the
            # record keeps nothing of it and a later stream is made from this Response.
            # Its text is the text the reader was sent: what the redactor still held, and
            # text read but not written, stay out.
            record = answering.reply("cancelled", "".join(written))
            if hold is not None:
                # A reader may leave on the ``error`` event of a turn taken from it.
                hold.mark(record)
            await keep(record, None)
    return resp
