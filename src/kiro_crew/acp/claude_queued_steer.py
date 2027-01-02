"""A claude steer sent as a second ``session/prompt`` into the running turn.

claude-agent-acp advertises ``agentCapabilities._meta.claudeCode.promptQueueing``
(every release from 0.24.0, read from each release's ``dist``). Its
``session/prompt`` handler does not refuse a prompt while a turn runs: it queues
the prompt as a turn of its own and pushes the user message onto the streaming
input of the running Agent SDK query with no ``priority``, which Claude Code
reads as ``next``. Claude Code drains a ``next`` message at its next step, beside
the next tool result, without cutting or backgrounding the tool that runs. That
is the difference from ``_session/steering``, which the adapter writes at
priority ``now``: a ``now`` message during a running tool moves the tool to the
background and ends the turn early, which is why the steering path holds a steer
while a tool call is open, and a call that never reaches a terminal status holds
it for the rest of the turn.

When Claude Code takes the queued message in, the adapter settles the turn that
was running with ``end_turn`` at the message's echo, and the queued prompt's turn
owns the rest of the work (the echo hand-off, in the adapter from 0.55.0). A
message sent as the running turn writes its last answer is not folded: that turn
ends at its own result and the queued prompt runs next. In both cases the answer
to the turn's own ``session/prompt`` arrives while the steer's is outstanding,
and every frame after it is the steer's. So the turn goes on: this module keeps
it open past its own answer until every steer it accepted is answered, and the
last answer is the turn's terminal.

A steer is reported consumed as soon as the turn has read it:

* its own answer is ``end_turn`` (the adapter settled it at its result, or at the
  echo of a later steer, so Claude Code had it either way); or
* it is the oldest steer still outstanding after a hand-off, and the session's own
  model then sends cycle output (text, a thought or a tool call, as
  ``ClaudeSteerRuns.observe`` judges it: a Workflow agent's call and a
  compaction notice prove nothing). Claude Code took
  it in at the hand-off or started its turn on it, and ``session/cancel`` keeps it
  in the conversation, so a Stop after this point does not queue it to run twice.
  The adapter also sends the text of a failed model request as a reply, right
  before the error, so a receipt that rests on text names it, and
  ``failure_text_hold.hold_read_receipts`` keeps it back until more output or the
  steer's own answer shows which it was.

A steer answered otherwise is not reported, and the caller's pending entry for
it is queued by the turn's teardown, as for every concurrent-prompt steer. It then
counts as a waiting message (:func:`note_unread`), so a turn that only a Workflow's
agents work in ends for it. :func:`_note_disposition` says which kind it is. One that may
have run a tool, the default, is named in ``AcpClient.held_steers_possibly_delivered``: a
peer hears that it may not have run, and a person's is queued with a note that tells
Claude to check first what was done. One shown to have run none is named in
``held_steers_unsent``, so a peer's steer is queued too.

Spoken only by ``AcpClient``; ``client_turn_control.steer`` routes a claude steer
here when :func:`ready` holds, and ``client_turn._dispatch_events`` hands every
frame of a prompt turn to :func:`read`.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.acp import workflow_steer
from kiro_crew.acp._dispatch import parse_prompt_token_usage
from kiro_crew.acp._dispatch_parts.session_update_parser import parse_message_id
from kiro_crew.acp.steering_wire import (
    INVALID_TEXT_ID,
    claude_steer_runs,
    prompt_queueing_advertised,
)
from kiro_crew.acp.transport_errors import AcpError, _raise_acp_error
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    EVENT_STEER_CONSUMED,
    STOP_REASON_CANCELLED,
    STOP_REASON_END_TURN,
    STOP_REASON_MAX_TOKENS,
    AcpEvent,
    JsonRpcMessage,
)

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient
    from kiro_crew.acp.client_turn_control import _ConcurrentSteerTurn

#: The client's own logger, as the steer paths in ``client_turn_control`` use.
logger = logging.getLogger("kiro_crew.acp.client")

_NO_EVENTS: tuple[AcpEvent, ...] = ()


def ready(client: AcpClient) -> bool:
    """Whether a claude steer goes out as a queued ``session/prompt``.

    Needs the ``_session/steering`` readiness that ``supports_steer`` reads (the
    advertisement and :data:`CLAUDE_ACP_STEERING_MIN_VERSION`, 0.65.0, which also
    has the echo hand-off) and the prompt-queue advertisement. An adapter without
    the latter keeps the ``_session/steering`` path and its hold.
    """
    return (
        client.backend == ACP_BACKEND_CLAUDE
        and client._steering_request_ready()
        and prompt_queueing_advertised(getattr(client, "_initialize_result", None))
    )


def _outstanding(turn: _ConcurrentSteerTurn) -> list[int]:
    """The accepted steers not answered yet, oldest first."""
    return sorted(rid for rid in turn.accepted if rid not in turn.answers)


def _result(msg: JsonRpcMessage) -> dict[str, Any]:
    return msg.result if isinstance(msg.result, dict) else {}


def _note_unbilled(client: AcpClient, turn: _ConcurrentSteerTurn, result: dict[str, Any]) -> None:
    """Count an answer with no token counts (an error, a Stop, a turn settled over its
    background calls): the other answers' counts are then not all the turn used.

    An ``end_turn`` that counts zeros is whole while a later answer is due. The adapter gives
    one where Claude Code took the next message in, and the result that covers both comes with
    that answer. As the last answer it is uncounted: the adapter gives the same one when Claude
    Code's stream closed before the result.
    """
    counts = parse_prompt_token_usage(result)
    folded = (
        counts is not None
        and result.get("stopReason") == STOP_REASON_END_TURN
        and bool(_outstanding(turn))
    )
    if not folded and not any(counts or ()):
        client.last_prompt_stats.unbilled_answers += 1


def _note_left_behind(client: AcpClient, turn: _ConcurrentSteerTurn, reason: Any) -> None:
    """Count the steers unanswered as an answer with *reason* ends the turn.

    The adapter can have started the next prompt after any answer, a refusal too, and that
    prompt's answer is read only after this turn's figures are. Only a Stop answered
    ``cancelled`` drops the queued prompts as well. Every written steer counts: a Stop does not
    wait for a write to return, and a write that failed can have reached the adapter.
    """
    dropped = client._cancelled and reason == STOP_REASON_CANCELLED
    if not dropped and turn.raw.keys() - turn.answers.keys():
        client.last_prompt_stats.unbilled_answers += 1


def _report(turn: _ConcurrentSteerTurn, rid: int, text_id: str = "") -> tuple[AcpEvent, ...]:
    """The receipt of steer *rid*, once; *text_id* names the text it rests on, if any."""
    if rid in turn.reported or rid not in turn.steers:
        return _NO_EVENTS
    receipt = AcpEvent(kind=EVENT_STEER_CONSUMED, text=turn.steers[rid], message_id=text_id)
    turn.reported[rid] = receipt
    return (receipt,)


async def _writes_settled(client: AcpClient, turn: _ConcurrentSteerTurn) -> None:
    """Wait until each steer being written is accepted or failed; a Stop needs no wait.

    Bounded by the write itself, which fails when the adapter stops reading.
    """
    while turn.writing and not client._cancelled:
        await asyncio.wait(set(turn.writing))


async def read(
    client: AcpClient, action: str, msg: JsonRpcMessage, req_id: int
) -> tuple[str, JsonRpcMessage, tuple[AcpEvent, ...]]:
    """Read one classified frame of prompt turn *req_id* for its queued claude steers.

    Returns the action and message the turn goes on with, and the steer events to
    yield before them. Every frame of any other turn passes through unchanged.

    * The turn's own ``end_turn`` or ``max_tokens`` answer while an accepted steer is
      outstanding is a hand-off: its usage is counted here and the action becomes
      ``skip``. The adapter runs the queued prompt after either, so ending the turn at
      ``max_tokens`` would drop that run's output and have the caller run it again.
    * A steer's answer after the hand-off reports the steer when it is
      ``end_turn``; the last one outstanding ends the turn as the turn's own
      answer would, ``complete`` with its result or ``error`` with its error. So
      does a credential failure of an earlier one, which every later one would meet
      too: the turn's exit owes those a cancel, and the caller queues them.

    * An error that ends the turn first cancels the steers behind it. The adapter would
      start the next one, and between turns its output reads as a turn of the agent's own.

    Both decisions wait for a steer still being written: Claude can have it already,
    so a turn that ended here would drop its reply. Once one of them ends the turn it
    takes no more steers, for the same reason: the caller queues those.
    """
    turn = getattr(client, "_steer_turn", None) if client.backend == ACP_BACKEND_CLAUDE else None
    if turn is None:
        return action, msg, _NO_EVENTS
    events = _NO_EVENTS
    if action == "complete":
        await _writes_settled(client, turn)
        action, msg, events = _own_answer(client, turn, action, msg, req_id)
    elif turn.handed_off and action == "steer_answer":
        await _writes_settled(client, turn)
        action, msg, events = await _steer_answer(client, turn, action, msg, req_id)
    if action in ("complete", "error"):
        turn.ending = True
    if action == "error":
        await _writes_settled(client, turn)
        await client._cancel_unanswered_steers(turn)
    return action, msg, events


def read_output(client: AcpClient, msg: JsonRpcMessage) -> tuple[AcpEvent, ...]:
    """The receipt owed ahead of *msg*, a frame of the session's own model cycle.

    The first such frame after a hand-off reports the oldest outstanding steer.
    """
    turn = getattr(client, "_steer_turn", None) if client.backend == ACP_BACKEND_CLAUDE else None
    if turn is None or not turn.next_unreported:
        return _NO_EVENTS
    turn.next_unreported = False
    waiting = [rid for rid in _outstanding(turn) if rid not in turn.reported]
    if not waiting:
        return _NO_EVENTS
    params = msg.params if isinstance(msg.params, dict) else {}
    update = params.get("update")
    text_id = ""
    if isinstance(update, dict) and update.get("sessionUpdate") == "agent_message_chunk":
        # A text without an id is held as well, under a name no other receipt has.
        text_id = parse_message_id(update) or f"{INVALID_TEXT_ID}{waiting[0]}"
    return _report(turn, waiting[0], text_id)


def _cancelled(turn: _ConcurrentSteerTurn, rid: int) -> bool:
    """Whether steer *rid* was answered ``cancelled``."""
    answer = turn.answers.get(rid)
    return answer is not None and _result(answer[0]).get("stopReason") == STOP_REASON_CANCELLED


def _note_disposition(client: AcpClient, turn: _ConcurrentSteerTurn, rid: int) -> None:
    """Name steer *rid*, which is leaving *turn*, for the caller: read, may have run, or not.

    The default is that it may have run a tool: queued as new, it would run that twice.
    One thing each shows otherwise. A receipt that stands: it was read. A cancel while an
    older steer still waited, or was cancelled as well: it was never started. An answer in
    a turn where every tool call of its own counts as its receipt: it ran none. A call goes
    by without counting in a turn that ran a Workflow, whose agents' calls look the same
    (seen on the real adapter: a Stop after the steer's first tool call), and while a turn
    that has ended reads the answers of the steers behind it.
    """
    receipt = turn.reported.get(rid)
    if receipt is not None and (
        not receipt.message_id or claude_steer_runs(client).verdict(receipt)
    ):
        return
    answer = turn.answers.get(rid)
    if answer is None:
        started = True
    elif _cancelled(turn, rid) and any(
        older < rid and (older not in turn.answers or _cancelled(turn, older)) for older in turn.raw
    ):
        started = False
    else:
        started = turn.tool_dropped or (turn.handed_off and client._raw_sdk.turn_workflows.ran)
    if started:
        client._held_steer_writes().add(turn.raw[rid])
    else:
        # Claude's context can then hold the text twice.
        client._held_steer_unsent().add(turn.raw[rid])


def note_unread(client: AcpClient, turn: _ConcurrentSteerTurn) -> None:
    """At the end of *turn*: a steer it took and did not report waits for the caller.

    A claude steer counts from its write, so one whose write has not returned is named too.

    A receipt that was held and then dropped is counted where it is dropped
    (``failure_text_hold.hold_read_receipts``). A second call notes
    only a steer taken since the first.
    """
    claude = client.backend == ACP_BACKEND_CLAUDE
    if turn.unread or (turn.raw.keys() if claude else turn.accepted) - turn.reported.keys():
        workflow_steer.note_unrun(client)
    turn.unread = False
    for rid in turn.raw:
        _note_disposition(client, turn, rid)
    turn.raw.clear()
    turn.accepted.clear()


def _own_answer(
    client: AcpClient,
    turn: _ConcurrentSteerTurn,
    action: str,
    msg: JsonRpcMessage,
    req_id: int,
) -> tuple[str, JsonRpcMessage, tuple[AcpEvent, ...]]:
    result = _result(msg)
    _note_unbilled(client, turn, result)
    reason = result.get("stopReason")
    runs_on = reason in (STOP_REASON_END_TURN, STOP_REASON_MAX_TOKENS)
    if client._cancelled or not runs_on or not _outstanding(turn):
        _note_left_behind(client, turn, reason)
        return action, msg, _NO_EVENTS
    client._track_prompt_usage(result)
    turn.handed_off = True
    turn.next_unreported = True
    logger.info("claude turn %s goes on as %d queued steer(s)", req_id, len(_outstanding(turn)))
    return "skip", msg, _NO_EVENTS


def _credentials_failed(client: AcpClient, error: Any) -> bool:
    """Whether *error* says the credentials failed, as the turn's own error is classified."""
    try:
        _raise_acp_error(error, client._advertised_model_ids(), backend=client.backend)
    except AcpError as exc:
        return bool(exc.sign_in_needed or exc.credential_reload)
    return False


async def _steer_answer(
    client: AcpClient,
    turn: _ConcurrentSteerTurn,
    action: str,
    msg: JsonRpcMessage,
    req_id: int,
) -> tuple[str, JsonRpcMessage, tuple[AcpEvent, ...]]:
    rid = msg.id
    if not isinstance(rid, int) or rid not in turn.accepted or rid in turn.answers:
        return action, msg, _NO_EVENTS
    if msg.error is not None and client._ends_background_only_turns:
        # Only a background Agent's calls are unfinished: the prompt itself is done.
        msg = await client._settle_background_only(msg) or msg
        # A steer can have been sent during that look. No await follows until the decision.
        await _writes_settled(client, turn)
    turn.answers[rid] = (msg, False)
    result = _result(msg)
    _note_unbilled(client, turn, result)
    reason = result.get("stopReason") if msg.error is None else None
    receipt = turn.reported.get(rid)
    if receipt is not None and receipt.message_id:
        claude_steer_runs(client).judge(receipt, msg.error is None)
    events = _report(turn, rid) if reason == STOP_REASON_END_TURN else _NO_EVENTS
    if _outstanding(turn) and not (
        msg.error is not None and _credentials_failed(client, msg.error)
    ):
        if isinstance(reason, str) and reason:
            # Not the terminal: its usage is counted here, the terminal's below.
            client._track_prompt_usage(result)
        # A later steer now owns the adapter's turn, whatever ended this one.
        turn.next_unreported = True
        if receipt is not None and receipt.message_id:
            # Sent again, now judged: ``hold_read_receipts`` can hold it, and the next
            # event can be as far off as the later steer's first output.
            events = (receipt,)
        if reason != STOP_REASON_CANCELLED:
            # Settled, so a long turn holds only the steers it still waits for.
            turn.unread = turn.unread or rid not in turn.reported
            _note_disposition(client, turn, rid)
            turn.accepted.discard(rid)
            for record in (turn.steers, turn.raw, turn.answers, turn.reported):
                record.pop(rid, None)
        return "skip", msg, events
    if msg.error is not None:
        # The turn's work failed: its caller needs the error, a sign-in failure included.
        return "error", JsonRpcMessage(id=req_id, error=msg.error), events
    _note_left_behind(client, turn, reason)
    return "complete", JsonRpcMessage(id=req_id, result=result), events
