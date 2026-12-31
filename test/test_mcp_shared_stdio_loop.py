"""What ``run_mcp_stdio_loop`` does with a call it cannot run at once, or at all.

A call that arrives while the worker is busy is queued and answered in order, a
cancelled queued call gets no response, an overflow is refused as busy and
audited, and a ping or an unknown method is still answered while busy. One frame
the loop cannot use costs that frame, never the server process. A pooled backend
whose install an update pruned refuses the call, answers what is queued behind it
and exits so the pool respawns it; with no respawner to replace it, it refuses but
keeps its transport. At stdin EOF a call that outlives the exit's join is logged as
abandoned, and one that ends inside it is answered with no such line. The shared
loop harness, request builders and framing reset live in ``mcp_shared_helpers.py``.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
import time
from typing import Any

import pytest
from mcp_shared_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _framing_undetected,
    _LoopHarness,
    _slow_then_echo,
    _tools_call,
)
from stray_line_helpers import STRAY_LINES

import kiro_crew.mcp_shared as mcp_shared
import kiro_crew.mcp_shared_dispatch as mcp_shared_dispatch
import kiro_crew.mcp_shared_dispatch_fabric as mcp_shared_dispatch_fabric
from kiro_crew import mcp_session_once
from kiro_crew.mcp_dashboard import TABLE
from kiro_crew.mcp_shared import SKIP
from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
from kiro_crew.mcp_tools.table import Caller, ToolContext
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import wait_until

# --- run_mcp_stdio_loop busy-queue behavior ----------------------------------
#
# A tools/call arriving while a worker is busy must not be silently dropped:
# with no response ever written, the client waits forever. These tests
# drive the real loop over a pipe-backed stdin (select() needs a real fd;
# on Windows the loop's stdin pump thread reads the same pipe) and assert
# queued calls are answered FIFO once the worker frees.


class _AheadClock:
    """``time`` for the loop's owners, whose ``monotonic`` jumps one second ahead once
    the slow tool returns: a buffered call then always waited past a 0 s bound, even
    on a clock that ticks once per 15.625 ms (Windows before Python 3.13)."""

    def __init__(self) -> None:
        self.ahead = 0.0

    def monotonic(self) -> float:
        return time.monotonic() + self.ahead

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


def _slow_then_ahead(monkeypatch):
    """``_slow_then_echo`` whose slow tool moves the loop's clock past the bound."""
    slow, started, release = _slow_then_echo()
    clock = _AheadClock()
    monkeypatch.setattr(mcp_shared, "time", clock)
    # The fabric's queue reads its own clock (``mcp_shared_dispatch_fabric``).
    monkeypatch.setattr(mcp_shared_dispatch_fabric, "time", clock)

    def call_tool(name, args):
        result = slow(name, args)
        if name == "slow":
            clock.ahead = 1.0
        return result

    return call_tool, started, release


class TestStdioLoopBusyQueue:
    def test_tools_call_while_busy_is_queued_and_answered_fifo(self, monkeypatch):
        spy = _ReadSpy(monkeypatch)
        call_tool, started, release = _slow_then_echo()
        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(201, "slow"))
            assert started.wait(timeout=5.0)
            harness.send(_tools_call(202, "fast"))
            harness.send(_tools_call(203, "fast"))
            # The busy loop finishes one frame before it reads the next, so a stray
            # line sent behind the two calls is read only once both are buffered.
            harness.send_raw(STRAY_LINES["null"]())
            spy.wait_read("the stray line behind both calls", lambda v: v is SKIP)
            assert harness.responses == []  # nothing answered while busy
            release.set()
            assert harness.wait_for(lambda: len(harness.responses) >= 3)
            assert [r[0] for r in harness.responses] == [201, 202, 203]
            assert all(r[2] is None for r in harness.responses)
        finally:
            release.set()
            harness.close()

    def test_queued_session_send_spends_its_budget_while_waiting(self, monkeypatch):
        clock = ManualClock()
        clock.install(monkeypatch, mcp_shared_dispatch)
        clock.install(monkeypatch, mcp_session_once)
        started = threading.Event()
        release = threading.Event()
        dash = InMemoryDashboardClient(
            {
                "GET /api/chat/slots": [],
                "POST /api/session-control/send": {
                    "target": "chat-2",
                    "started": True,
                    "steered": False,
                },
            }
        )
        ctx = ToolContext(dash, Caller.strict("dashboard:chat-1-100"))

        def call_tool(name, _args):
            if name == "slow":
                started.set()
                assert release.wait(timeout=5.0), "the test never released the slow tool"
                return "done:slow"
            return TABLE.call(
                "session_send",
                {"target": "chat-2", "message": "go"},
                ctx,
            )

        spy = _ReadSpy(monkeypatch)
        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(211, "slow"))
            assert started.wait(timeout=5.0)
            harness.send(_tools_call(212, "send"))
            spy.wait_read("the queued session_send", _request_frame(212))
            # A ping behind it proves the loop stored the queued frame and its
            # receive time before the manual clock moves.
            harness.send(_PING)
            assert harness.wait_for(_answered(harness, 7))
            clock.advance(mcp_session_once.CALL_BUDGET_SECS - mcp_session_once.MIN_POST_SECS + 1.0)
            release.set()
            assert harness.wait_for(lambda: {211, 212} <= {r[0] for r in harness.responses})
            answer = next(r[1] for r in harness.responses if r[0] == 212)
            text = answer["content"][0]["text"]
            assert "has no time left to wait for a reply, so nothing was sent" in text
            assert dash.sent("POST /api/session-control/send") == []
        finally:
            release.set()
            harness.close()

    def test_cancelled_queued_call_gets_no_response_and_loop_continues(self, monkeypatch):
        spy = _ReadSpy(monkeypatch)
        call_tool, started, release = _slow_then_echo()
        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(301, "slow"))
            assert started.wait(timeout=5.0)
            harness.send(_tools_call(302, "fast"))
            # Let the read loop consume 302 before the cancel arrives: two
            # back-to-back pipe writes can coalesce into one buffered read,
            # in which case cancel-of-queued is best-effort (same as the
            # pre-existing in-flight cancel race).
            spy.wait_read("the queued call 302", _request_frame(302))
            harness.send(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": 302},
                }
            )
            # The cancel must be read before the release frees the worker.
            spy.wait_read("the cancel for 302", _cancel_frame)
            # Read is not taken: on Windows the stdin pump reads ahead of the loop. The loop
            # takes one frame at a time, so the answer to a ping sent behind the cancel shows
            # the loop took the cancel.
            harness.send(_PING)
            assert harness.wait_for(_answered(harness, 7))
            release.set()
            assert harness.wait_for(lambda: any(r[0] == 301 for r in harness.responses))
            # Loop must still serve new calls after skipping the cancelled one
            harness.send(_tools_call(303, "fast"))
            assert harness.wait_for(lambda: any(r[0] == 303 for r in harness.responses))
            assert not any(r[0] == 302 for r in harness.responses)
        finally:
            release.set()
            harness.close()

    def test_queue_overflow_returns_busy_error(self, monkeypatch):
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
        spy = _ReadSpy(monkeypatch)
        monkeypatch.setattr(mcp_shared, "PENDING_CALLS_MAX", 1)
        call_tool, started, release = _slow_then_echo()
        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(401, "slow"))
            assert started.wait(timeout=5.0)
            harness.send(_tools_call(402, "fast"))  # fills the queue
            spy.wait_read("the queued call 402", _request_frame(402))
            harness.send(_tools_call(403, "fast"))  # overflow
            assert harness.wait_for(lambda: any(r[0] == 403 for r in harness.responses))
            overflow = next(r for r in harness.responses if r[0] == 403)
            assert overflow[2] is not None and overflow[2]["code"] == -32000
            # The rejection is a tool-invocation decision and must be SEL-audited
            assert any(
                call.kwargs.get("outcome") == "rejected_busy"
                for call in harness.sel_mock.log_tool_invocation.call_args_list
            )
            release.set()
            assert harness.wait_for(lambda: {401, 402} <= {r[0] for r in harness.responses})
        finally:
            release.set()
            harness.close()

    @pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
    def test_the_busy_answer_comes_at_the_cap_the_switch_reads(self, monkeypatch, request, fabric):
        """Off, the queue holds ``PENDING_CALLS_MAX`` calls (here 1); on, it holds
        ``mcp_shared_dispatch_fabric.FABRIC_PENDING_CALLS_MAX`` (here 2). The next call is refused busy.
        """
        if fabric:
            request.getfixturevalue("runtime_fabric_on")
        else:
            request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
        monkeypatch.setattr(mcp_shared, "PENDING_CALLS_MAX", 1)
        monkeypatch.setattr(mcp_shared_dispatch_fabric, "FABRIC_PENDING_CALLS_MAX", 2)
        cap = 2 if fabric else 1
        spy = _ReadSpy(monkeypatch)
        call_tool, started, release = _slow_then_echo()
        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(500, "slow"))
            assert started.wait(timeout=5.0)
            queued = [501 + i for i in range(cap)]
            for rid in queued:
                harness.send(_tools_call(rid, "fast"))
            spy.wait_read("the last queued call", _request_frame(queued[-1]))
            over = queued[-1] + 1
            harness.send(_tools_call(over, "fast"))
            assert harness.wait_for(lambda: any(r[0] == over for r in harness.responses))
            refused = sorted(r[0] for r in harness.responses if r[2] is not None)
            assert refused == [over]
            release.set()
            assert harness.wait_for(lambda: {500, *queued} <= {r[0] for r in harness.responses})
        finally:
            release.set()
            harness.close()

    @pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
    def test_the_queue_holds_mains_32_calls_with_the_fabric_off(self, monkeypatch, request, fabric):
        """Off, main's queue: 32 calls wait behind a busy worker and the 33rd is refused
        busy. On, every one of them waits."""
        if fabric:
            request.getfixturevalue("runtime_fabric_on")
        else:
            request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
        spy = _ReadSpy(monkeypatch)
        call_tool, started, release = _slow_then_echo()
        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(900, "slow"))
            assert started.wait(timeout=5.0)
            for i in range(901, 934):
                harness.send(_tools_call(i, "fast"))
            spy.wait_read("the 33rd queued call", _request_frame(933))
            # Read is not taken: on Windows the stdin pump reads ahead of the loop. The
            # loop takes one frame at a time, so the answer to a ping sent behind 933
            # shows the loop took all 33 while the slow call ran.
            harness.send(_PING)
            assert harness.wait_for(_answered(harness, 7))
            busy = sorted(r[0] for r in harness.responses if r[2] is not None)
            assert busy == ([] if fabric else [933])
            release.set()
            assert harness.wait_for(
                lambda: len({r[0] for r in harness.responses if r[0] != _PING["id"]}) >= 34
            )
        finally:
            release.set()
            harness.close()

    @pytest.mark.usefixtures("runtime_fabric_on")
    def test_a_hundred_calls_at_once_all_wait_and_run(self, monkeypatch):
        """One conductor's 100 parallel work_dispatch calls: none is refused (fabric on)."""
        call_tool, started, release = _slow_then_echo()
        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(700, "slow"))
            assert started.wait(timeout=5.0)
            for i in range(701, 800):
                harness.send(_tools_call(i, "fast"))
            release.set()
            assert harness.wait_for(lambda: len({r[0] for r in harness.responses}) >= 100)
            assert all(r[2] is None for r in harness.responses if 700 <= r[0] < 800)
        finally:
            release.set()
            harness.close()

    def test_a_queued_call_waits_past_the_secrets_bound_on_any_other_server(self, monkeypatch):
        """A worker's call queued behind another's long one waits; it is never
        answered busy."""
        from kiro_crew import mcp_shared_dispatch

        spy = _ReadSpy(monkeypatch)
        # A zero wait bound, past at once: only a server that opts in may answer busy.
        monkeypatch.setattr(
            mcp_shared_dispatch, "PENDING_CALL_WAIT_MAX_SECONDS", 0.0, raising=False
        )
        call_tool, started, release = _slow_then_echo()
        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(811, "slow"))
            assert started.wait(timeout=5.0)
            harness.send(_tools_call(812, "fast"))
            spy.wait_read("the queued call 812", _request_frame(812))
            release.set()
            assert harness.wait_for(lambda: any(r[0] == 812 for r in harness.responses))
            late = next(r for r in harness.responses if r[0] == 812)
            assert late[2] is None
        finally:
            release.set()
            harness.close()

    def test_with_the_fabric_off_a_long_wait_is_never_answered_busy(self, monkeypatch):
        """Off, main's queue: a buffered call waits as long as its caller does, whatever
        bound the server names (the bound is the fabric's)."""
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
        spy = _ReadSpy(monkeypatch)
        call_tool, started, release = _slow_then_ahead(monkeypatch)
        harness = _LoopHarness(monkeypatch, call_tool, {"pending_wait_max_secs": 0.0})
        try:
            harness.send(_tools_call(821, "slow"))
            assert started.wait(timeout=5.0)
            harness.send(_tools_call(822, "fast"))
            spy.wait_read("the queued call 822", _request_frame(822))
            harness.send(_PING)
            assert harness.wait_for(_answered(harness, 7))
            release.set()
            assert harness.wait_for(lambda: any(r[0] == 822 for r in harness.responses))
            late = next(r for r in harness.responses if r[0] == 822)
            assert late[2] is None
        finally:
            release.set()
            harness.close()

    @pytest.mark.usefixtures("runtime_fabric_on")
    def test_a_call_that_waited_past_the_bound_is_answered_busy(self, monkeypatch):
        spy = _ReadSpy(monkeypatch)
        call_tool, started, release = _slow_then_ahead(monkeypatch)
        harness = _LoopHarness(monkeypatch, call_tool, {"pending_wait_max_secs": 0.0})
        try:
            harness.send(_tools_call(801, "slow"))
            assert started.wait(timeout=5.0)
            harness.send(_tools_call(802, "fast"))
            spy.wait_read("the queued call 802", _request_frame(802))
            # Read is not taken: on Windows the stdin pump reads ahead of the loop. The
            # loop takes one frame at a time, so the answer to a ping sent behind 802
            # shows 802 was queued while the slow call ran, before its clock jumps.
            harness.send(_PING)
            assert harness.wait_for(_answered(harness, 7))
            release.set()
            assert harness.wait_for(lambda: any(r[0] == 802 for r in harness.responses))
            late = next(r for r in harness.responses if r[0] == 802)
            assert late[2] is not None and late[2]["code"] == -32000
            assert "waited" in late[2]["message"]
        finally:
            release.set()
            harness.close()

    @pytest.mark.usefixtures("runtime_fabric_on")
    def test_a_call_answered_busy_is_never_also_run(self, monkeypatch):
        # The busy answer ends the call: its tool never runs after it. A later call
        # (803) is answered only once the worker is free, so by then a run of 802
        # would have been recorded.
        spy = _ReadSpy(monkeypatch)
        slow, started, release = _slow_then_ahead(monkeypatch)
        ran: list[str] = []

        def call_tool(name, args):
            ran.append(name)
            return slow(name, args)

        harness = _LoopHarness(monkeypatch, call_tool, {"pending_wait_max_secs": 0.0})
        try:
            harness.send(_tools_call(801, "slow"))
            assert started.wait(timeout=5.0)
            harness.send(_tools_call(802, "fast"))
            spy.wait_read("the queued call 802", _request_frame(802))
            # Read is not taken: on Windows the stdin pump reads ahead of the loop. The
            # loop takes one frame at a time, so the answer to a ping sent behind 802
            # shows 802 was queued while the slow call ran, before its clock jumps.
            harness.send(_PING)
            assert harness.wait_for(_answered(harness, 7))
            release.set()
            assert harness.wait_for(lambda: any(r[0] == 802 for r in harness.responses))
            harness.send(_tools_call(803, "after"))
            assert harness.wait_for(lambda: any(r[0] == 803 for r in harness.responses))
            assert [r[0] for r in harness.responses].count(802) == 1
            assert "fast" not in ran, ran
        finally:
            release.set()
            harness.close()

    def test_ping_still_answered_while_busy(self, monkeypatch):
        call_tool, started, release = _slow_then_echo()
        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(501, "slow"))
            assert started.wait(timeout=5.0)
            harness.send({"jsonrpc": "2.0", "id": 599, "method": "ping"})
            assert harness.wait_for(lambda: any(r[0] == 599 for r in harness.responses))
            release.set()
            assert harness.wait_for(lambda: any(r[0] == 501 for r in harness.responses))
        finally:
            release.set()
            harness.close()

    @pytest.mark.parametrize("method", ["server/discover", "resources/list"])
    def test_unknown_method_gets_method_not_found_while_busy(self, monkeypatch, method):
        call_tool, started, release = _slow_then_echo()
        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(601, "slow"))
            assert started.wait(timeout=5.0)
            harness.send({"jsonrpc": "2.0", "id": 699, "method": method, "params": {}})
            # Answered while the slow call still holds the worker, not after it.
            assert harness.wait_for(lambda: any(r[0] == 699 for r in harness.responses))
            assert not any(r[0] == 601 for r in harness.responses)
            answer = next(r for r in harness.responses if r[0] == 699)
            assert answer[2] is not None
            assert answer[2]["code"] == mcp_shared.JSONRPC_METHOD_NOT_FOUND
            release.set()
            assert harness.wait_for(lambda: any(r[0] == 601 for r in harness.responses))
        finally:
            release.set()
            harness.close()


class _ReadSpy:
    """Wraps ``_read_message`` and records what each call returned.

    The interleaving handshake for the busy-loop tests: a test waits until the
    loop has CONSUMED the frame it sent before it lets the tool finish, so the
    frame is read on the busy path rather than wherever timing puts it.
    """

    def __init__(self, monkeypatch) -> None:
        import threading

        self.returned: list = []
        self._lock = threading.Lock()
        real = mcp_shared._read_message

        def _spy(stdin):
            value = real(stdin)
            with self._lock:
                self.returned.append(value)
            return value

        monkeypatch.setattr(mcp_shared, "_read_message", _spy)

    def saw(self, predicate) -> bool:
        with self._lock:
            return any(predicate(v) for v in self.returned)

    def wait_read(self, what: str, predicate) -> None:
        """Wait until the loop has read a frame ``predicate`` accepts.

        The loop finishes with one frame before it reads the next, so a frame it
        has read means every frame sent ahead of it was handled. Raises by name,
        with the frames read so far, when the frame never arrives.
        """
        wait_until(
            lambda: self.saw(predicate),
            describe=lambda: f"the loop never read {what}; frames read so far: {self.returned!r}",
        )


def _request_frame(req_id):
    return lambda v: isinstance(v, dict) and v.get("id") == req_id


def _cancel_frame(v) -> bool:
    return isinstance(v, dict) and v.get("method") == "notifications/cancelled"


_PING = {"jsonrpc": "2.0", "id": 7, "method": "ping"}


def _answered(harness, req_id):
    return lambda: any(r[0] == req_id for r in harness.responses)


def _assert_one_refusal_audited(harness) -> None:
    refusals = [
        c
        for c in harness.sel_mock.log_api_access.mock_calls
        if c.kwargs.get("operation") == "tool_call.invalid_params"
    ]
    assert len(refusals) == 1
    assert refusals[0].kwargs["outcome"] == "rejected"


class TestStdioLoopStrayFrames:
    """One frame the loop cannot use costs that frame, never the server process."""

    @pytest.mark.parametrize("stray", sorted(STRAY_LINES))
    def test_the_idle_loop_answers_the_next_request(self, monkeypatch, stray):
        harness = _LoopHarness(monkeypatch, lambda name, args: "ok")
        try:
            harness.send_raw(STRAY_LINES[stray]())
            harness.send(_PING)
            assert harness.wait_for(_answered(harness, 7))
        finally:
            harness.close()

    def test_a_cancel_with_non_object_params_is_ignored(self, monkeypatch):
        harness = _LoopHarness(monkeypatch, lambda name, args: "ok")
        try:
            harness.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": [1]})
            harness.send(_PING)
            assert harness.wait_for(_answered(harness, 7))
        finally:
            harness.close()

    @pytest.mark.parametrize(
        "policy",
        [
            mcp_shared.ToolPolicy(frozenset(), ""),
            mcp_shared.ToolPolicy(frozenset({"echo"}), ""),
            mcp_shared.ToolPolicy(frozenset(), "resolution_failed"),
        ],
        ids=["empty", "excluded", "unresolved"],
    )
    @pytest.mark.parametrize(
        "params",
        [[1], "x", None, {}, {"name": ""}, {"name": ["echo"]}, {"name": {"n": 1}}, {"name": 5}],
        ids=[
            "list-params",
            "string-params",
            "null-params",
            "no-name",
            "empty-name",
            "list-name",
            "dict-name",
            "int-name",
        ],
    )
    def test_a_tools_call_without_an_object_params_and_string_name_is_invalid_params(
        self, monkeypatch, policy, params
    ):
        """Answered ``-32602`` before the policy check: never dispatched, never
        audited as a call to a tool with no usable name, and audited as the
        refusal it is."""
        ran: list = []
        harness = _LoopHarness(monkeypatch, lambda name, args: ran.append(name) or "ok")
        monkeypatch.setattr(mcp_shared, "_resolve_tool_policy", lambda *a, **k: policy)
        try:
            harness.send({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": params})
            harness.send(_PING)
            assert harness.wait_for(_answered(harness, 7))
            reply = next(r for r in harness.responses if r[0] == 9)
            assert reply[2] is not None and reply[2]["code"] == mcp_shared.JSONRPC_INVALID_PARAMS
            assert ran == []
            assert not harness.sel_mock.log_tool_invocation.called
            _assert_one_refusal_audited(harness)
        finally:
            harness.close()

    @pytest.mark.parametrize("arguments", [["x"], "x", 5, True], ids=["list", "str", "int", "bool"])
    def test_a_tools_call_with_non_object_arguments_is_invalid_params(self, monkeypatch, arguments):
        """Refused like non-object params, not served as a call that sent no arguments."""
        ran: list = []
        harness = _LoopHarness(monkeypatch, lambda name, args: ran.append(name) or "ok")
        try:
            params = {"name": "echo", "arguments": arguments}
            harness.send({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": params})
            harness.send(_PING)
            assert harness.wait_for(_answered(harness, 7))
            reply = next(r for r in harness.responses if r[0] == 9)
            assert reply[2] is not None and reply[2]["code"] == mcp_shared.JSONRPC_INVALID_PARAMS
            assert ran == []
            _assert_one_refusal_audited(harness)
        finally:
            harness.close()

    def test_an_envelope_error_on_a_request_is_answered(self, monkeypatch):
        """Answered, so the caller (the gateway's pending table) does not wait
        for the stub to detach or the hard ceiling."""
        harness = _LoopHarness(monkeypatch, lambda name, args: "ok")
        try:
            harness.send({"jsonrpc": "2.0", "id": 5, "method": 7})
            harness.send({"jsonrpc": "1.0", "id": 6, "method": "ping"})
            harness.send(_PING)
            assert harness.wait_for(_answered(harness, 7))
            codes = {r[0]: r[2] and r[2]["code"] for r in harness.responses}
            assert codes[5] == codes[6] == mcp_shared.JSONRPC_INVALID_REQUEST
        finally:
            harness.close()

    def test_a_worker_that_cannot_start_costs_that_call(self, monkeypatch):
        """``Thread.start`` raises at the scope's task ceiling. Nothing holds the
        unstarted thread afterwards: joining it raises, and would end the server
        for every session sharing it."""
        import threading

        harness = _LoopHarness(monkeypatch, lambda name, args: "ok")
        real = threading.Thread

        class _NoWorker(real):  # type: ignore[misc, valid-type]
            def start(self) -> None:
                if getattr(self, "_target", None).__name__ == "_run_tool":
                    raise RuntimeError("can't start new thread")
                super().start()

        monkeypatch.setattr(threading, "Thread", _NoWorker)
        try:
            harness.send(_tools_call(301, "echo"))
            harness.send(_PING)
            assert harness.wait_for(_answered(harness, 7))
            reply = next(r for r in harness.responses if r[0] == 301)
            assert reply[2]["code"] == mcp_shared.JSONRPC_INTERNAL_ERROR
            # The refused start is still an audited invocation decision.
            assert [
                (c.kwargs["request_id"], c.kwargs["tool_name"])
                for c in harness.sel_mock.log_tool_invocation.call_args_list
                if c.kwargs.get("outcome") == "failed"
            ] == [("301", "echo")]
        finally:
            monkeypatch.setattr(threading, "Thread", real)
            harness.close()

    def test_a_dispatch_that_raises_is_answered_internal_error(self, monkeypatch):
        def _boom():
            raise RuntimeError("listing failed")

        harness = _LoopHarness(monkeypatch, lambda name, args: "ok", list_tools_fn=_boom)
        try:
            harness.send({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
            harness.send(_PING)
            assert harness.wait_for(_answered(harness, 7))
            reply = next(r for r in harness.responses if r[0] == 3)
            assert reply[2] == {
                "code": mcp_shared.JSONRPC_INTERNAL_ERROR,
                "message": "Internal error",
            }
        finally:
            harness.close()

    @pytest.mark.parametrize("stray", ["undecodable", "null", "list"])
    def test_a_finished_tool_is_answered_after_a_stray_frame_with_nothing_after_it(
        self, monkeypatch, stray
    ):
        """The busy loop gets back to the worker after each dropped frame. Had it
        skipped internally, it would sit in ``readline`` until the client wrote
        again -- with no heartbeat, forever -- holding the result back."""
        spy = _ReadSpy(monkeypatch)
        call_tool, started, release = _slow_then_echo()
        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(301, "slow"))
            assert started.wait(timeout=5.0)
            harness.send_raw(STRAY_LINES[stray]())
            assert harness.wait_for(lambda: spy.saw(lambda v: v is SKIP))
            release.set()
            assert harness.wait_for(_answered(harness, 301))
            harness.send(_PING)
            assert harness.wait_for(_answered(harness, 7))
        finally:
            release.set()
            harness.close()

    @pytest.mark.parametrize(
        "before", ["stray", "request"], ids=["after-a-stray-line", "after-a-request"]
    )
    def test_a_busy_loop_reads_a_frame_already_buffered(self, monkeypatch, before):
        """``select`` polls the descriptor and cannot see what the reader already
        buffered: a ping that comes in the same write as the line before it is
        answered without waiting for the client's next write or the tool."""
        call_tool, started, release = _slow_then_echo()
        harness = _LoopHarness(monkeypatch, call_tool)
        first = b"null\n" if before == "stray" else (json.dumps(_PING) + "\n").encode()
        second = {"jsonrpc": "2.0", "id": 8, "method": "ping"}
        try:
            harness.send(_tools_call(301, "slow"))
            assert started.wait(timeout=5.0)
            harness.send_raw(first + (json.dumps(second) + "\n").encode())
            assert harness.wait_for(_answered(harness, 8)), "the buffered ping was stranded"
            assert not _answered(harness, 301)(), "answered only because the tool finished"
        finally:
            release.set()
            harness.close()

    def test_a_busy_tools_call_without_a_usable_name_is_refused_not_queued(self, monkeypatch):
        """The busy path refuses it exactly as the idle one, so it is never
        queued, busy-rejected, or audited as a call to a tool named by whatever
        it sent."""
        call_tool, started, release = _slow_then_echo()
        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(301, "slow"))
            assert started.wait(timeout=5.0)
            harness.send(
                {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": [1]}}
            )
            assert harness.wait_for(_answered(harness, 9))
            reply = next(r for r in harness.responses if r[0] == 9)
            assert reply[2]["code"] == mcp_shared.JSONRPC_INVALID_PARAMS
            assert not _answered(harness, 301)()
            _assert_one_refusal_audited(harness)
            release.set()
            assert harness.wait_for(_answered(harness, 301))
            names = [c.kwargs["tool_name"] for c in harness.sel_mock.log_tool_invocation.mock_calls]
            assert [1] not in names
        finally:
            release.set()
            harness.close()

    def test_a_busy_cancel_with_non_object_params_cancels_nothing(self, monkeypatch):
        spy = _ReadSpy(monkeypatch)
        call_tool, started, release = _slow_then_echo()
        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(301, "slow"))
            assert started.wait(timeout=5.0)
            harness.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": [301]})
            assert harness.wait_for(
                lambda: spy.saw(
                    lambda v: isinstance(v, dict) and v.get("method") == "notifications/cancelled"
                )
            )
            release.set()
            # Delivered: a list ``params`` names no request, so 301 is not cancelled.
            assert harness.wait_for(_answered(harness, 301))
            harness.send(_PING)
            assert harness.wait_for(_answered(harness, 7))
        finally:
            release.set()
            harness.close()


class TestStdioLoopExitsWhenItsInstallIsPruned:
    """A backend whose install an update removed must be replaced, not limp on.

    Lazy imports fail there with ``No module named 'kiro_crew.<x>'`` (seen live
    on ``kirocrew-core``: every ``monitor_*`` and ``session_ledger_record`` call)
    and keep failing until the process is gone. The loop answers the call with a
    retryable refusal, answers anything queued behind it, never runs the tool,
    and exits non-zero so the pool respawns it from the current install.
    """

    def setup_method(self):
        mcp_shared._use_content_length = False

    def test_a_call_after_the_prune_is_refused_and_the_process_exits(
        self, monkeypatch, tmp_path
    ) -> None:
        import shutil as _shutil

        from kiro_crew import install_liveness

        package = tmp_path / "0.8.0.4" / "kiro_crew"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("")
        monkeypatch.setattr(install_liveness, "_PACKAGE_ROOT", package)
        monkeypatch.setenv(
            install_liveness.POOLED_BACKEND_ENV, install_liveness.POOLED_BACKEND_VALUE
        )
        monkeypatch.setenv(install_liveness.POOLED_RESPAWN_COMMAND_ENV, sys.executable)
        exits: list = []
        monkeypatch.setattr(mcp_shared.sys, "exit", exits.append)

        calls: list[str] = []

        def call_tool(name, args):
            calls.append(name)
            return f"done:{name}"

        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(1, "before"))
            assert harness.wait_for(lambda: len(harness.responses) == 1)
            _shutil.rmtree(package.parent)  # the update's prune
            harness.send(_tools_call(2, "monitor_start"))
            assert harness.wait_for(lambda: len(harness.responses) == 2)
            harness._thread.join(timeout=5.0)
            assert not harness._thread.is_alive(), "the loop kept serving a pruned install"
        finally:
            harness.close()

        assert calls == ["before"], "a tool ran from the pruned install"
        req_id, result, error = harness.responses[1]
        assert req_id == 2 and result is None
        assert error["code"] == -32000 and "retry" in error["message"]
        assert exits == [install_liveness.INSTALL_PRUNED_EXIT_CODE]

    def test_calls_queued_behind_the_prune_are_answered_too(self, monkeypatch, tmp_path) -> None:
        """The loop exits on the first refused call; anything already queued
        behind it must get the same retryable answer, not silence."""
        import shutil as _shutil

        from kiro_crew import install_liveness

        package = tmp_path / "0.8.0.4" / "kiro_crew"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("")
        monkeypatch.setattr(install_liveness, "_PACKAGE_ROOT", package)
        monkeypatch.setenv(
            install_liveness.POOLED_BACKEND_ENV, install_liveness.POOLED_BACKEND_VALUE
        )
        monkeypatch.setenv(install_liveness.POOLED_RESPAWN_COMMAND_ENV, sys.executable)
        monkeypatch.setattr(mcp_shared.sys, "exit", lambda _code: None)
        spy = _ReadSpy(monkeypatch)
        call_tool, started, release = _slow_then_echo()
        harness = _LoopHarness(monkeypatch, call_tool)

        def _tool_responses() -> list:
            # The ping that paces the prune is answered too; it is not a tool response.
            return [r for r in harness.responses if r[0] != 7]

        try:
            harness.send(_tools_call(1, "slow"))
            assert started.wait(timeout=5.0)
            # One frame per read so the busy loop's select() sees each and
            # moves it into the pending queue (two frames in one write land in
            # the text buffer together, where select() cannot see the second):
            # each frame is sent only once the loop has read the one before it.
            harness.send(_tools_call(2, "queued-a"))
            spy.wait_read("the queued call 2", _request_frame(2))
            harness.send(_tools_call(3, "queued-b"))
            spy.wait_read("the queued call 3", _request_frame(3))
            harness.send(_tools_call(4, "queued-c"))
            spy.wait_read("the queued call 4", _request_frame(4))
            # Cancelled while it waited: must get no response, as on the
            # ordinary dispatch path.
            harness.send(
                {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 4}}
            )
            spy.wait_read("the cancel for 4", _cancel_frame)
            # Read is not taken: the loop takes one frame at a time, so the answer to a ping
            # sent behind the cancel shows the loop took the cancel before the prune.
            harness.send(_PING)
            assert harness.wait_for(_answered(harness, 7))
            _shutil.rmtree(package.parent)
            release.set()
            assert harness.wait_for(lambda: len(_tool_responses()) == 3), harness.responses
            harness._thread.join(timeout=5.0)
        finally:
            harness.close()
        by_id = {r[0]: r for r in _tool_responses()}
        assert sorted(by_id) == [1, 2, 3], "a cancelled queued call was answered"
        assert by_id[1][2] is None  # in flight before the prune: delivered
        assert by_id[2][2]["code"] == -32000
        assert by_id[3][2]["code"] == -32000

        def _audited(outcome: str) -> list:
            return sorted(
                (c.kwargs["request_id"], c.kwargs["tool_name"])
                for c in harness.sel_mock.log_tool_invocation.call_args_list
                if c.kwargs.get("outcome") == outcome
            )

        # Every refusal is its own audited invocation decision, queued or not.
        assert _audited("rejected_install_pruned") == [("2", "queued-a"), ("3", "queued-b")]
        assert _audited("cancelled") == [("4", "queued-c")]

    def test_an_intact_install_keeps_serving(self, monkeypatch, tmp_path) -> None:
        from kiro_crew import install_liveness

        package = tmp_path / "kiro_crew"
        package.mkdir()
        (package / "__init__.py").write_text("")
        monkeypatch.setattr(install_liveness, "_PACKAGE_ROOT", package)
        monkeypatch.setenv(
            install_liveness.POOLED_BACKEND_ENV, install_liveness.POOLED_BACKEND_VALUE
        )
        monkeypatch.setenv(install_liveness.POOLED_RESPAWN_COMMAND_ENV, sys.executable)
        exits: list = []
        monkeypatch.setattr(mcp_shared.sys, "exit", exits.append)
        harness = _LoopHarness(monkeypatch, lambda n, a: f"done:{n}")
        try:
            harness.send(_tools_call(1, "a"))
            harness.send(_tools_call(2, "b"))
            assert harness.wait_for(lambda: len(harness.responses) == 2)
        finally:
            harness.close()
        assert [r[2] for r in harness.responses] == [None, None]
        assert exits == []

    def test_a_directly_launched_server_refuses_but_keeps_its_transport(
        self, monkeypatch, tmp_path
    ) -> None:
        """Without the pool there is no respawner: exiting would leave the
        session with no kirocrew-core/kirocrew-cron tools at all. The server
        stays up and refuses every call with the restart that recovers it."""
        import shutil as _shutil

        from kiro_crew import install_liveness

        package = tmp_path / "0.8.0.4" / "kiro_crew"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("")
        monkeypatch.setattr(install_liveness, "_PACKAGE_ROOT", package)
        monkeypatch.delenv(install_liveness.POOLED_BACKEND_ENV, raising=False)
        exits: list = []
        monkeypatch.setattr(mcp_shared.sys, "exit", exits.append)
        calls: list[str] = []

        def call_tool(name, args):
            calls.append(name)
            return f"done:{name}"

        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(1, "before"))
            assert harness.wait_for(lambda: len(harness.responses) == 1)
            _shutil.rmtree(package.parent)
            harness.send(_tools_call(2, "monitor_start"))
            harness.send(_tools_call(3, "cron_list"))
            assert harness.wait_for(lambda: len(harness.responses) == 3), harness.responses
            assert harness._thread.is_alive(), "a directly launched server exited"
        finally:
            harness.close()

        assert calls == ["before"], "a tool ran from the pruned install"
        for req_id, result, error in harness.responses[1:]:
            assert result is None
            assert error["code"] == -32000 and "restart" in error["message"]
        assert exits == []
        audited = sorted(
            c.kwargs["request_id"]
            for c in harness.sel_mock.log_tool_invocation.call_args_list
            if c.kwargs.get("outcome") == "rejected_install_pruned"
        )
        assert audited == ["2", "3"]

    def test_a_pooled_server_whose_respawn_launcher_was_pruned_keeps_its_transport(
        self, monkeypatch, tmp_path
    ) -> None:
        """The pool respawns from the command it spawned this backend with, and
        that launcher can sit inside the pruned tree. Exiting then gets no
        replacement, so the server must stay up and refuse like a direct one."""
        import shutil as _shutil

        from kiro_crew import install_liveness

        package = tmp_path / "0.8.0.4" / "kiro_crew"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("")
        launcher = tmp_path / "0.8.0.4" / "bin" / "kirocrew"
        launcher.parent.mkdir(parents=True)
        launcher.write_text("#!/bin/sh\n")
        launcher.chmod(0o755)
        monkeypatch.setattr(install_liveness, "_PACKAGE_ROOT", package)
        monkeypatch.setenv(
            install_liveness.POOLED_BACKEND_ENV, install_liveness.POOLED_BACKEND_VALUE
        )
        monkeypatch.setenv(install_liveness.POOLED_RESPAWN_COMMAND_ENV, str(launcher))
        exits: list = []
        monkeypatch.setattr(mcp_shared.sys, "exit", exits.append)
        calls: list[str] = []

        def call_tool(name, args):
            calls.append(name)
            return f"done:{name}"

        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(1, "before"))
            assert harness.wait_for(lambda: len(harness.responses) == 1)
            _shutil.rmtree(package.parent)  # takes the launcher with it
            harness.send(_tools_call(2, "monitor_start"))
            assert harness.wait_for(lambda: len(harness.responses) == 2), harness.responses
            assert harness._thread.is_alive(), "exited with no working respawn"
        finally:
            harness.close()

        assert calls == ["before"], "a tool ran from the pruned install"
        _req_id, result, error = harness.responses[1]
        assert result is None
        assert error["code"] == -32000 and "restart" in error["message"]
        assert exits == []

    def test_a_pooled_server_whose_interpreter_survived_a_partial_prune_keeps_its_transport(
        self, monkeypatch, tmp_path
    ) -> None:
        """Windows keeps a running ``python.exe`` through the prune, so the
        respawn command still exists, but a relaunch from it cannot import the
        package. The server must stay up and ask for a restart."""
        from kiro_crew import install_liveness

        package = tmp_path / "0.8.0.4" / "kiro_crew"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("")
        interpreter = tmp_path / "0.8.0.4" / "python.exe"
        interpreter.write_text("")
        interpreter.chmod(0o755)
        monkeypatch.setattr(install_liveness, "_PACKAGE_ROOT", package)
        monkeypatch.setenv(
            install_liveness.POOLED_BACKEND_ENV, install_liveness.POOLED_BACKEND_VALUE
        )
        monkeypatch.setenv(install_liveness.POOLED_RESPAWN_COMMAND_ENV, str(interpreter))
        exits: list = []
        monkeypatch.setattr(mcp_shared.sys, "exit", exits.append)
        calls: list[str] = []

        def call_tool(name, args):
            calls.append(name)
            return f"done:{name}"

        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(1, "before"))
            assert harness.wait_for(lambda: len(harness.responses) == 1)
            (package / "__init__.py").unlink()  # the prune; the interpreter stays
            harness.send(_tools_call(2, "spawn_run"))
            assert harness.wait_for(lambda: len(harness.responses) == 2), harness.responses
            assert harness._thread.is_alive(), "exited into a respawn that cannot start"
        finally:
            harness.close()

        assert calls == ["before"], "a tool ran from the pruned install"
        _req_id, result, error = harness.responses[1]
        assert result is None
        assert error["code"] == -32000 and "restart" in error["message"]
        assert exits == []


# --- stdin EOF while a call is running ----------------------------------------


def _abandoned_lines(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING
        and r.getMessage().startswith("stdio EOF: tool call abandoned")
    ]


class TestStdioLoopEofWithACallRunning:
    """At stdin EOF the loop waits ``_EOF_JOIN_SECS`` for the running call, then
    exits. A call still running then gets no answer, so the log names it."""

    def test_a_call_still_running_after_the_join_is_logged_as_abandoned(self, monkeypatch, caplog):
        caplog.set_level(logging.INFO, logger="kiro_crew.mcp_shared")
        monkeypatch.setattr(mcp_shared, "_EOF_JOIN_SECS", 0)
        call_tool, started, release = _slow_then_echo()
        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(701, "slow"))
            assert started.wait(timeout=5.0)
        finally:
            harness.close()  # EOF, then joins the loop, which outlived the join
            release.set()
        assert not harness._thread.is_alive(), "the loop did not exit at EOF"
        assert harness.responses == []
        [line] = _abandoned_lines(caplog)
        assert line.startswith("stdio EOF: tool call abandoned; tool=slow age_s=")
        assert line.endswith(" join_s=0.0")
        assert "701" not in line, "the caller's request id reached the log"

    def test_a_call_that_finishes_inside_the_join_is_answered_with_no_line(
        self, monkeypatch, caplog
    ):
        caplog.set_level(logging.INFO, logger="kiro_crew.mcp_shared")
        spy = _ReadSpy(monkeypatch)
        started = threading.Event()

        def call_tool(name, args):
            # Returns once stdin's EOF is read: inside the join on POSIX; on Windows the
            # stdin pump reads ahead, so it may be answered first (asserted the same).
            started.set()
            wait_until(lambda: spy.saw(lambda v: v is None))
            return f"done:{name}"

        harness = _LoopHarness(monkeypatch, call_tool)
        try:
            harness.send(_tools_call(702, "slow"))
            assert started.wait(timeout=5.0)
        finally:
            harness.close()
        assert not harness._thread.is_alive(), "the loop did not exit at EOF"
        assert [r[0] for r in harness.responses] == [702]
        assert _abandoned_lines(caplog) == []


# --- a call an offloading server wraps for its step pool ----------------------


class _ParkedAsk(mcp_shared.DeferredTool):
    """A parked card: a watch handle and nothing else."""

    handle = object()

    def due_at(self) -> float:
        return 0.0

    def step(self) -> str | None:
        return None

    def watch(self) -> object:
        return self.handle


def test_a_pooled_call_that_parks_is_watched_through_its_wrapper():
    from kiro_crew.mcp_shared_calls_fabric import OnStepPool

    pool = OnStepPool(_ParkedAsk)
    assert pool.watch() is None
    assert pool.step() is None
    assert pool.watch() is _ParkedAsk.handle


def test_calls_with_no_caller_block_keep_their_order():
    """A directly launched server gets no caller block; its calls still run in order."""
    from kiro_crew.mcp_shared_calls import _DeferredEntry
    from kiro_crew.mcp_shared_calls_fabric import OnStepPool
    from kiro_crew.mcp_shared_dispatch_fabric import _orders

    entry = _DeferredEntry(1, "session_send", None, "", OnStepPool(lambda: "sent"))
    assert entry.session_key == ""
    assert _orders(entry)


def test_a_pooled_call_abandoned_while_it_runs_is_not_called_retry_safe():
    """Queued, a retry is safe; running, its work may already have taken effect."""
    from kiro_crew.mcp_shared_calls_fabric import OnStepPool

    during: list[str | None] = []

    def run() -> str:
        during.append(pool.abandon())
        return "dispatched"

    pool = OnStepPool(run)
    assert pool.abandon() is None
    assert pool.step() == "dispatched"
    assert during and during[0] is not None and "outcome is unknown" in during[0]
