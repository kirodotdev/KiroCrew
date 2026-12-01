"""A tool stall ends its turn only once the engine has answered the cancel.

``session/update`` frames carry no request id, so the stalled prompt's answer
is the only boundary between that turn's late frames and the recovery turn's.
The stall's end waits the cancel grace for it: an answer keeps the tool-stall
recovery on the same session, with the frames sent before it dropped with the
old turn; no answer ends the turn on ``STOP_REASON_STALE_RECOVER``, whose
recovery resets the session instead of continuing on the open prompt.

Runs on the tick harness in ``acp_tool_silence_helpers``.
"""

from __future__ import annotations

import pytest
from acp_tool_silence_helpers import _tool_call, _Turn, _update, install_tick_clock

from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_handle_agent_turns import AGENT_STARTED_REQUEST_ID
from kiro_crew.acp.transport_errors import AcpProcessDied
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    EVENT_TEXT_CHUNK,
    STOP_REASON_STALE_RECOVER,
    STOP_REASON_TOOL_STALL,
    JsonRpcMessage,
)

_READ = _tool_call("tc-read", kind="read", kiro={}, raw={"path": "some-file"})


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch):
    return install_tick_clock(monkeypatch)


def _chunk(text: str) -> JsonRpcMessage:
    return _update(
        {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answers", "stop"),
    [(True, STOP_REASON_TOOL_STALL), (False, STOP_REASON_STALE_RECOVER)],
    ids=["answered", "unanswered"],
)
async def test_the_stall_terminal_says_whether_the_engine_closed_the_prompt(clock, answers, stop):
    def script(tick: int, handle: AcpSessionHandle) -> list[JsonRpcMessage]:
        return [_update(_READ)] if tick == 1 else []

    turn = _Turn(clock, script, backend=ACP_BACKEND_KAS, answers_cancel=answers)
    end = (await turn.prompt())[-1]

    assert turn.cancelled_at is not None
    assert end.stop_reason == stop
    # Either terminal names the stalled call: a sub-agent's nudge is built from it.
    assert end.title == "tc-read"
    assert "processes_terminated=0" in end.text
    assert "silence_timer=builtin" in end.text
    assert turn.handle._stalled_prompt_id is None
    assert turn.handle.has_unfinished_turn is False


@pytest.mark.asyncio
async def test_output_sent_before_the_answer_never_reaches_the_recovery_turn(clock):
    """On its first read after the cancel, whichever turn makes it, the engine
    streams the rest of turn 1 and answers its prompt; the recovery turn on the
    same session shows only its own text."""
    state = {"tail_sent": False}

    def script(tick: int, handle: AcpSessionHandle) -> list[JsonRpcMessage]:
        if turn.cancelled_at is None:
            return [_update(_READ)] if tick == 1 else []
        if not state["tail_sent"]:
            state["tail_sent"] = True
            return [
                _chunk("LATE TEXT FROM TURN 1"),
                JsonRpcMessage(id=1, result={"stopReason": "cancelled"}),
            ]
        if handle._prompt_starts == 2:
            return [
                _chunk("turn 2 answer"),
                JsonRpcMessage(id=2, result={"stopReason": "end_turn"}),
            ]
        return []

    turn = _Turn(clock, script, backend=ACP_BACKEND_KAS, answers_cancel=False)
    turn.handle._runtime.session_activity_at = lambda _sid: None
    first = await turn.prompt()
    assert first[-1].stop_reason == STOP_REASON_TOOL_STALL
    assert all(ev.kind != EVENT_TEXT_CHUNK for ev in first)

    second = await turn.prompt()

    assert [ev.text for ev in second if ev.kind == EVENT_TEXT_CHUNK] == ["turn 2 answer"]
    assert second[-1].stop_reason == "end_turn"


@pytest.mark.asyncio
async def test_an_error_answer_closes_the_prompt_too(clock):
    def script(tick: int, handle: AcpSessionHandle) -> list[JsonRpcMessage]:
        if turn.cancelled_at is None:
            return [_update(_READ)] if tick == 1 else []
        return [JsonRpcMessage(id=1, error={"code": -32603, "message": "Internal error"})]

    turn = _Turn(clock, script, backend=ACP_BACKEND_KAS, answers_cancel=False)

    assert (await turn.prompt())[-1].stop_reason == STOP_REASON_TOOL_STALL


@pytest.mark.asyncio
async def test_an_agent_started_cycle_is_never_reused_by_the_recovery(clock):
    """No answer marks an agent-started cycle's end, so its late frames could
    reach a recovery on the same session: the stall resets the session instead."""
    turn = _Turn(clock, lambda tick, handle: [], backend=ACP_BACKEND_KAS, answers_cancel=False)
    handle = turn.handle

    async def no_wait(*_a, **_kw):
        raise AssertionError("no request answers an agent-started cycle")

    handle._wait_for_response = no_wait
    handle._stalled_prompt_id = AGENT_STARTED_REQUEST_ID
    events = [ev async for ev in handle._end_stalled_tool("unknown", "evidence", 1.0)]

    assert events[-1].stop_reason == STOP_REASON_STALE_RECOVER
    assert handle._stalled_prompt_id is None


@pytest.mark.asyncio
async def test_a_runtime_that_dies_during_the_wait_is_reported_as_dead(clock):
    def script(tick: int, handle: AcpSessionHandle) -> list:
        if turn.cancelled_at is None:
            return [_update(_READ)] if tick == 1 else []
        return [None]

    turn = _Turn(clock, script, backend=ACP_BACKEND_KAS, answers_cancel=False)

    with pytest.raises(AcpProcessDied):
        await turn.prompt()
