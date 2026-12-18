"""A tool stall's end waits for the engine to answer its ``session/cancel``.

When a call outlives its bound, the stall end sends ``session/cancel`` and, as a
Stop and a stale probe do, waits the cancel grace for the stalled
``session/prompt``'s answer. Answered, the turn ends in tool-stall recovery on the
same session, and the rest of that turn, which the engine streamed before its
answer, never reaches the next turn. Unanswered, the engine still holds the turn
open, so the turn ends in stale recovery: the session is reset and resumed instead
of sent a continue into that open turn.

Runs on the tick harness in ``test/acp_tool_silence_helpers.py``; the engine here
never answers a cancel on its own (``answers_cancel=False``), so each script says
what it answers.
"""

from __future__ import annotations

import pytest
from acp_tool_silence_helpers import (
    _BOUND,
    _START,
    _TICK,
    _at,
    _tool_call,
    _Turn,
    _update,
    install_tick_clock,
)

from kiro_crew.acp import session_handle
from kiro_crew.acp.liveness import VERDICT_UNKNOWN
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_handle_agent_turns import AGENT_STARTED_REQUEST_ID
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    EVENT_TEXT_CHUNK,
    STOP_REASON_END_TURN,
    STOP_REASON_STALE_RECOVER,
    STOP_REASON_TOOL_STALL,
    JsonRpcMessage,
)

#: A built-in read the engine never finishes.
_READ = _tool_call("tc-read", kind="read", kiro={}, raw={"path": "some-file"})
#: The cancel grace, shortened to four ticks.
_GRACE = 4 * _TICK


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(session_handle, "_CANCEL_GRACE_SECS", _GRACE)  # flake-ok: tick-clock grace
    return install_tick_clock(monkeypatch)


def _chunk(text: str) -> JsonRpcMessage:
    return _update(
        {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
    )


@pytest.mark.asyncio
async def test_a_stall_whose_cancel_goes_unanswered_ends_in_stale_recovery(clock):
    """The engine never answers the stall's cancel: after the whole grace the turn
    ends in stale recovery, not in a tool stall a continue would go into. The
    terminal still names the call and its evidence."""

    def script(tick: int, handle: AcpSessionHandle) -> list[JsonRpcMessage]:
        return [_update(_READ)] if tick == 1 else []

    turn = _Turn(clock, script, backend=ACP_BACKEND_KAS, answers_cancel=False)

    end = (await turn.prompt())[-1]

    assert turn.cancelled_at == _at(1) + _BOUND + _TICK
    assert end.stop_reason == STOP_REASON_STALE_RECOVER
    assert clock.now - _START == turn.cancelled_at + _GRACE
    assert end.title == "tc-read"
    assert "silence_timer=builtin" in end.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        {"result": {"stopReason": "cancelled"}},
        {"error": {"code": -32603, "message": "Internal error"}},
    ],
    ids=["cancelled", "error"],
)
async def test_an_answered_stall_continues_on_the_session_without_the_old_turns_tail(clock, answer):
    """The engine streams the rest of turn 1, then answers its cancel. Turn 1 ends
    in tool-stall recovery, and turn 2 on the same session shows only its own text:
    before the wait, turn 1's tail arrived after turn 2 was sent and read as turn
    2's own."""
    state = {"tail_sent": False}

    def script(tick: int, handle: AcpSessionHandle) -> list[JsonRpcMessage]:
        if tick == 1:
            return [_update(_READ)]
        if turn.cancelled_at is not None and not state["tail_sent"]:
            state["tail_sent"] = True
            return [_chunk("LATE TEXT FROM TURN 1"), JsonRpcMessage(id=1, **answer)]
        if handle._prompt_starts == 2:
            return [
                _chunk("turn 2 answer"),
                JsonRpcMessage(id=2, result={"stopReason": STOP_REASON_END_TURN}),
            ]
        return []

    turn = _Turn(clock, script, backend=ACP_BACKEND_KAS, answers_cancel=False)

    first = await turn.prompt()
    second = await turn.prompt()

    assert first[-1].stop_reason == STOP_REASON_TOOL_STALL
    assert "silence_timer=builtin" in first[-1].text
    assert [ev.text for ev in second if ev.kind == EVENT_TEXT_CHUNK] == ["turn 2 answer"]
    assert second[-1].stop_reason == STOP_REASON_END_TURN


@pytest.mark.asyncio
async def test_a_stall_in_a_turn_the_agent_started_waits_for_no_answer(clock):
    """A turn the agent started sent no ``session/prompt``, so no answer can come:
    its stall ends in tool-stall recovery at once, with no read of the queue."""
    turn = _Turn(clock, lambda tick, handle: [], backend=ACP_BACKEND_KAS, answers_cancel=False)

    events = [
        ev
        async for ev in turn.handle._end_stalled_tool(
            VERDICT_UNKNOWN, "no frame", 1.0, req_id=AGENT_STARTED_REQUEST_ID
        )
    ]

    assert turn.cancelled_at is not None
    assert events[-1].stop_reason == STOP_REASON_TOOL_STALL
    assert turn.queue.tick == 0
