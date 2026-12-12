"""Two tool calls in one model step, with the first call's ``postToolUse`` list held by
the return gate: the second call's terminal frame leaves no tool dispatched.

``_tool_dispatched`` reads the tracker's own calls (a live call, or an evicted one that
may still run); a held list in ``_hook_tasks`` is the engine waiting on Kiro Crew, not a
running tool, so it keeps the stale probe off (``_stale_eligible``) but dispatches
nothing the tool-stall watchdog would judge.
"""

from __future__ import annotations

import asyncio

import pytest
import test_return_gate
from test_return_gate import _come_back, _list, _Runtime, _width_six

from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.mate_worker import MATE_WORKER_AGENT
from kiro_crew.testing.wait import async_wait_until

held_budget = test_return_gate.held_budget


def _frame(handle: AcpSessionHandle, update: dict) -> None:
    handle._handle_update(
        JsonRpcMessage(method="session/update", params={"sessionId": "sid", "update": update})
    )


def _call(call_id: str) -> dict:
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": call_id,
        "title": call_id,
        "kind": "execute",
        "status": "pending",
        "rawInput": {"command": "true"},
        "_meta": {"kiro": {"toolName": "shell"}},
    }


def _done(call_id: str) -> dict:
    return {"sessionUpdate": "tool_call_update", "toolCallId": call_id, "status": "completed"}


async def _handle(held_budget, key: str = "r-5") -> AcpSessionHandle:
    """*key*'s turn back from a park with the line full, so its list is held."""
    budget, clock = held_budget
    keys = await _width_six(budget, clock, last=key)
    _come_back(budget, keys[:5])
    handle = AcpSessionHandle("sid", asyncio.Queue(), _Runtime())
    handle.kas_projected_agent = MATE_WORKER_AGENT  # the key is set when the list comes
    return handle


async def _hold_the_list(held_budget, handle: AcpSessionHandle, key: str = "r-5") -> None:
    """The parked turn comes back: its engine's list for the call that ended is held.
    Frames fed before this went to a handle with no budget key, so the park stands."""
    budget, _clock = held_budget
    budget.note_in_tool(key, False, restart=True)
    handle._session_key = key
    await handle._answer_kas_hooks_request(_list("postToolUse"))
    assert len(handle._hook_tasks) == 1 and handle._runtime.responses == []


async def _release(held_budget, handle: AcpSessionHandle) -> None:
    budget, _clock = held_budget
    for key in ("a-0", "a-1", "a-2"):
        budget.release(key)
    await async_wait_until(lambda: handle._runtime.responses == [(5, {"hooks": []})])


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # only the fabric holds a list
async def test_a_held_first_list_leaves_no_tool_dispatched_at_the_second_end(held_budget):
    handle = await _handle(held_budget)
    _frame(handle, _call("tc-a"))
    _frame(handle, _call("tc-b"))
    _frame(handle, _done("tc-a"))
    await _hold_the_list(held_budget, handle)
    _frame(handle, _done("tc-b"))
    assert handle._tool_dispatched is False
    assert handle._stale_eligible is False
    assert len(handle._hook_tasks) == 1
    await _release(held_budget, handle)
    assert handle._stale_eligible is True
    assert handle._tool_dispatched is False


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # only the fabric holds a list
async def test_a_single_held_call_reads_as_before(held_budget):
    handle = await _handle(held_budget)
    _frame(handle, _call("tc-a"))
    _frame(handle, _done("tc-a"))
    assert handle._tool_dispatched is False and handle._stale_eligible is True
    await _hold_the_list(held_budget, handle)
    assert handle._tool_dispatched is False and handle._stale_eligible is False
    await _release(held_budget, handle)
    assert handle._tool_dispatched is False and handle._stale_eligible is True


@pytest.mark.asyncio
async def test_two_calls_with_no_hold_read_as_main(held_budget):
    """With nothing held, both answers are main's: ``not _no_tool_in_flight()`` and
    ``_no_tool_in_flight()``, which on main never reads ``_hook_tasks``."""
    handle = await _handle(held_budget)
    _frame(handle, _call("tc-a"))
    _frame(handle, _call("tc-b"))
    _frame(handle, _done("tc-a"))
    # A call still running when another ends: a tool is dispatched.
    assert handle._tool_dispatched is True and handle._stale_eligible is False
    _frame(handle, _done("tc-b"))
    assert handle._tool_dispatched is False and handle._stale_eligible is True
    assert not handle._hook_tasks
