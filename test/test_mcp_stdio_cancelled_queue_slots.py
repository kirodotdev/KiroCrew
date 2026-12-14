"""A queued ``tools/call`` the client cancelled must not hold a slot of the busy queue.

The stdio dispatch loop runs one call on its worker and queues up to
``PENDING_CALLS_MAX`` more. A ``notifications/cancelled`` naming a queued call is
honoured when the loop reaches it, but until then the cancelled call still counted
against the cap, so a live call was refused "Server busy: pending tool-call queue is
full; retry" while the queue held no live call at all.

A cancelled call still gets no response and exactly one ``cancelled`` audit row, and a
queue full of live calls is still refused busy. Counts responses and audit rows only;
waits on signals (the slow tool's start event, a ping's answer), never on a clock.
"""

from __future__ import annotations

import threading

import pytest
from mcp_shared_helpers import _framing_undetected  # noqa: F401 - autouse fixture
from mcp_shared_helpers import _LoopHarness, _tools_call

import kiro_crew.mcp_shared as mcp_shared


def _slow_then_echo():
    """A tool whose ``slow`` call holds the worker until the test releases it.

    The shared helper's call ends by itself after 10 s, and then the queue these
    tests fill would drain under them; this one ends only on ``release`` (every
    test sets it in ``finally``). A release that never comes fails the call
    inside the pytest timeout instead of ending it quietly.
    """
    started = threading.Event()
    release = threading.Event()

    def call_tool(name, args):
        if name == "slow":
            started.set()
            if not release.wait(timeout=90.0):
                raise AssertionError("the test never released the slow call")
        return f"done:{name}"

    return call_tool, started, release


def _cancel(req_id) -> dict:
    return {
        "jsonrpc": "2.0",
        "method": "notifications/cancelled",
        "params": {"requestId": req_id, "reason": "Session stopped"},
    }


def _barrier(harness, name: str) -> None:
    """The loop takes one frame at a time, so a ping's answer shows every frame sent
    before it was taken."""
    harness.send({"jsonrpc": "2.0", "id": name, "method": "ping"})
    harness.wait_for(lambda: any(r[0] == name for r in harness.responses))


def _audited(harness, outcome: str) -> list[int]:
    return sorted(
        int(c.kwargs["request_id"])
        for c in harness.sel_mock.log_tool_invocation.call_args_list
        if c.kwargs.get("outcome") == outcome
    )


def test_cancelled_queued_calls_do_not_fill_the_busy_queue(monkeypatch):
    call_tool, started, release = _slow_then_echo()
    harness = _LoopHarness(monkeypatch, call_tool)
    try:
        harness.send(_tools_call(1, "slow"))
        assert started.wait(30.0), "the slow call never started"
        cap = mcp_shared.PENDING_CALLS_MAX
        queued_ids = [100 + i for i in range(cap)]
        for rid in queued_ids:
            harness.send(_tools_call(rid, "echo"))
        for rid in queued_ids:
            harness.send(_cancel(rid))
        # Every queued call is cancelled: the queue holds no live call, so a new
        # one must be queued, not refused as busy.
        harness.send(_tools_call(999, "echo"))
        _barrier(harness, "barrier")
        refused = [r for r in harness.responses if r[0] == 999]
        assert (
            refused == []
        ), f"a live call was refused while the queue held only cancelled calls: {refused}"

        release.set()
        harness.wait_for(lambda: any(r[0] == 999 for r in harness.responses))
        answers = {r[0]: r for r in harness.responses}
        assert answers[999][2] is None and answers[999][1]["content"][0]["text"] == "done:echo"
        # The cancelled calls still get no response, and each is audited cancelled once.
        assert not any(r[0] in queued_ids for r in harness.responses)
        assert _audited(harness, "cancelled") == queued_ids
    finally:
        release.set()
        harness.close()


def test_a_cancelled_call_is_settled_once_and_live_ones_keep_their_order(monkeypatch):
    monkeypatch.setattr(mcp_shared, "PENDING_CALLS_MAX", 3)
    call_tool, started, release = _slow_then_echo()
    harness = _LoopHarness(monkeypatch, call_tool)
    try:
        harness.send(_tools_call(1, "slow"))
        assert started.wait(30.0), "the slow call never started"
        harness.send(_tools_call(2, "echo"))
        harness.send(_tools_call(3, "echo"))
        harness.send(_tools_call(4, "echo"))  # the queue is at its cap
        harness.send(_cancel(3))
        harness.send(_tools_call(5, "echo"))  # takes the slot 3 held
        _barrier(harness, "barrier")
        assert [r for r in harness.responses if r[0] in (2, 3, 4, 5)] == []

        release.set()
        harness.wait_for(lambda: any(r[0] == 5 for r in harness.responses))
        # Later frames go through the idle path once the worker frees: one more
        # barrier shows the loop has dispatched everything it holds.
        _barrier(harness, "after")
        calls = [r[0] for r in harness.responses if isinstance(r[0], int)]
        # The live calls on both sides of the cancelled one keep their order.
        assert calls == [1, 2, 4, 5]
        assert all(r[2] is None for r in harness.responses)
        # One row when it is taken out of the queue, none when the worker frees.
        assert _audited(harness, "cancelled") == [3]
        assert _audited(harness, "rejected_busy") == []
    finally:
        release.set()
        harness.close()


def test_a_queue_of_live_calls_at_its_cap_is_still_refused_busy(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setattr(mcp_shared, "PENDING_CALLS_MAX", 2)
    call_tool, started, release = _slow_then_echo()
    harness = _LoopHarness(monkeypatch, call_tool)
    try:
        harness.send(_tools_call(1, "slow"))
        assert started.wait(30.0), "the slow call never started"
        harness.send(_tools_call(2, "echo"))
        harness.send(_tools_call(3, "echo"))
        harness.send(_tools_call(4, "echo"))  # no cancelled call to make room
        harness.wait_for(lambda: any(r[0] == 4 for r in harness.responses))
        refusal = next(r for r in harness.responses if r[0] == 4)
        assert refusal[2] == {
            "code": -32000,
            "message": "Server busy: pending tool-call queue is full; retry",
        }
        assert _audited(harness, "rejected_busy") == [4]

        release.set()
        harness.wait_for(lambda: {1, 2, 3} <= {r[0] for r in harness.responses})
        assert _audited(harness, "cancelled") == []
    finally:
        release.set()
        harness.close()


def _buffered_times(harness) -> dict:
    """The loop's own ``id(request) -> buffered at`` table, read off its running frame."""
    import sys

    for frame in sys._current_frames().values():
        while frame is not None:
            if frame.f_code.co_name == "_run_stdio_dispatch_loop":
                return frame.f_locals["fabric"].pending_since
            frame = frame.f_back
    raise AssertionError("the dispatch loop is not running")


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_cancelled_call_settled_at_the_cap_leaves_no_wait_entry(monkeypatch):
    """The settle takes the cancelled call out of the queue and out of the wait table
    (the fabric's, ``mcp_shared_dispatch_fabric``), so the table holds exactly the calls
    still queued."""
    from kiro_crew import mcp_shared_dispatch_fabric

    monkeypatch.setattr(mcp_shared_dispatch_fabric, "FABRIC_PENDING_CALLS_MAX", 3)
    call_tool, started, release = _slow_then_echo()
    harness = _LoopHarness(monkeypatch, call_tool)
    try:
        harness.send(_tools_call(1, "slow"))
        assert started.wait(30.0), "the slow call never started"
        for rid in (2, 3, 4):
            harness.send(_tools_call(rid, "echo"))
        harness.send(_cancel(3))
        harness.send(_tools_call(5, "echo"))  # at the cap: the settle drops 3
        _barrier(harness, "barrier")
        assert len(_buffered_times(harness)) == 3  # 2, 4 and 5
    finally:
        release.set()
        harness.close()
