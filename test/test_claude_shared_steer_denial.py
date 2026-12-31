"""A denied approval on a shared claude chat does not unsay the steers its turn ran.

claude-agent-acp answers Crew's reject with its ``reject`` option, a ``deny``
without ``interrupt`` that does not end the turn (``ACP_BACKENDS_STEERING_REQUEST``
in ``agent_sdk/backends_turns.py``), so a denial drops nothing the turn was steered
with. Only codex's reject cancels the turn and drops what was injected
(``_note_steering_denial``). A shared claude turn with a denial must therefore
still report its steers consumed at ``end_turn``, and on a Stop the ones a model
cycle had already started on; otherwise the caller queues each one again and the
model runs a message it has already answered a second time.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_claude_shared_runtime import harness  # noqa: F401 - the fixture below
from test_claude_shared_steer_stop import _answer_text, _cycle_result, _read, _shared_claude

from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_handle_steering import _harness_state
from kiro_crew.acp.types import ACP_BACKEND_GOOSE, wrap_user_message

pytestmark = pytest.mark.usefixtures("harness")

_STEER = "use the staging config"


async def _deny(handle: AcpSessionHandle) -> AsyncMock:
    """Crew's reject of an approval in the running turn, through ``reject_tool``,
    with the ``reject`` option claude-agent-acp advertises (``behavior: "deny"``)."""
    sent = AsyncMock()
    handle._runtime.send_response = sent  # type: ignore[method-assign]
    handle._permission_options["perm-1"] = {"reject": "reject"}
    await handle.reject_tool("perm-1")
    return sent


async def _steer_and_prove(handle: AcpSessionHandle) -> None:
    """Steer, then let the turn's dispatch loop prove the answer read."""
    assert await handle.steer(_STEER) is True
    handle._steers_proven.extend(handle._take_injected_steers(can_settle=True))


async def _end(handle: AcpSessionHandle, sid: str, reason: str, refusal: Any = None) -> list[str]:
    released = handle._release_proven_steers(reason, refusal)
    handle._turn_done.set()
    await handle._runtime.terminate_session(sid)
    return released


def _steered_denied_turn(
    tmp_path, sid: str, reason: str, *, deny_first=False, refusal: Any = None
) -> list[str]:
    """One proven steer and one denial in a shared claude turn that ran a model
    cycle on the steer, then ended with ``reason``: the steers it reports consumed."""

    async def scenario() -> list[str]:
        handle = await _shared_claude(tmp_path, sid)
        steps = [_steer_and_prove, _deny]
        for step in reversed(steps) if deny_first else steps:
            await step(handle)
        _read(handle, _cycle_result(sid), _answer_text(sid))
        if reason == "cancelled":
            handle._cancelled = True  # what cancel() sets
        return await _end(handle, sid, reason, refusal)

    return asyncio.run(scenario())


@pytest.mark.parametrize("deny_first", [False, True], ids=["steer-then-deny", "deny-then-steer"])
def test_a_denial_keeps_the_steer_reported_consumed_at_end_turn(tmp_path, deny_first):
    # One steer answered ``injected`` and a clean ``end_turn``: exactly one
    # consumed report, so the caller does not queue it again.
    released = _steered_denied_turn(tmp_path, "s-41", "end_turn", deny_first=deny_first)
    assert released == [wrap_user_message(_STEER)]


def test_a_denial_keeps_the_steer_a_stopped_turn_ran(tmp_path):
    assert _steered_denied_turn(tmp_path, "s-42", "cancelled") == [wrap_user_message(_STEER)]


def test_a_steer_the_turn_never_took_still_queues_after_a_denial(tmp_path):
    """A steer sent while a tool call is open is not sent: the caller queues it,
    and the turn reports nothing consumed for it, so it runs once."""

    async def scenario() -> tuple[bool, list[str]]:
        handle = await _shared_claude(tmp_path, "s-43")
        handle._tool_dispatched = True
        taken = await handle.steer(_STEER)
        await _deny(handle)
        handle._tool_dispatched = False
        _read(handle, _cycle_result("s-43"), _answer_text("s-43"))
        return taken, await _end(handle, "s-43", "end_turn")

    assert asyncio.run(scenario()) == (False, [])


def test_a_refused_turn_with_a_denial_reports_the_steer_it_ran(tmp_path):
    """The refusal ends the turn, not the conversation the steer is already in."""
    released = _steered_denied_turn(tmp_path, "s-44", "end_turn", refusal={"reason": "refused"})
    assert released == [wrap_user_message(_STEER)]


def test_the_claude_deny_on_the_wire_is_unchanged(tmp_path):
    """The denial itself: the advertised ``reject`` option as a ``selected``
    answer to the same request, never a turn-ending ``cancelled``."""

    async def scenario() -> Any:
        handle = await _shared_claude(tmp_path, "s-45")
        sent = await _deny(handle)
        await _end(handle, "s-45", "end_turn")
        return sent.await_args_list

    (call,) = asyncio.run(scenario())
    assert call.args == ("perm-1", {"outcome": {"outcome": "selected", "optionId": "reject"}})
    assert call.kwargs == {}


def test_a_codex_denial_still_reports_nothing():
    """The codex half stays: its reject cancels the turn and drops the steer."""
    from test_codex_steering_request import _drain, _finished, _handle, _Runtime

    async def scenario() -> tuple[bool, list[str]]:
        rt: Any = _Runtime()
        rt.send_response = AsyncMock()
        handle = _handle(rt)
        rt.answer.set_result({"outcome": "injected"})
        assert await _finished(handle.steer("and this"), "the steer") is True
        handle._steers_proven.extend(_drain(handle))
        await handle.reject_tool("perm-1")
        return handle._turn_steering_denied, handle._release_proven_steers("end_turn", None)

    assert asyncio.run(scenario()) == (True, [])


def test_a_goose_denial_is_unchanged():
    """goose keeps today's flag; its steers settle by their echo, not through
    the proven list, so the flag decides nothing for them."""
    from test_codex_steering_request import _handle, _Runtime

    async def scenario() -> bool:
        rt: Any = _Runtime(ACP_BACKEND_GOOSE)
        rt.send_response = AsyncMock()
        handle = _handle(rt)
        await handle.reject_tool("perm-1")
        return handle._turn_steering_denied

    assert asyncio.run(scenario()) is True


def test_a_mocked_runtime_has_no_harness_state():
    """A ``MagicMock`` runtime answers any attribute; it is not read as claude."""
    handle = AcpSessionHandle("sess-1", asyncio.Queue(), MagicMock())
    assert _harness_state(handle) is None
