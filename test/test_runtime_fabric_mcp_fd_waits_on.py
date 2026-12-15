"""With the runtime fabric on, the stdio loop's stdin wait (``mcp_shared_wire._frame_within``)
and the pool's pipe read (``subprocess_pool.executor._read_exactly``) wait through
``platform_compat_fdwait.wait_readable``, not ``select.select``.

The bodies are 1118ae7d471's on versions of main's tests in
``test_mcp_gateway_wedge_ping_gate.py`` and ``test_subprocess_pool.py``, which stay
main's and patch ``select.select`` (the off wait). Each sets the switch on itself.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from unittest.mock import patch

import pytest

from kiro_crew import platform_compat_fdwait as fdwait_mod
from kiro_crew.subprocess_pool import executor as executor_mod
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.mark.parametrize("cancelled_by_raise", [True, False], ids=["raises", "returns"])
def test_tool_cancelled_exception_suppresses_response(
    cancelled_by_raise: bool, runtime_fabric_on
) -> None:
    """A notifications/cancelled for the in-flight request must suppress the
    JSON-RPC response, whether the tool then raises ToolCancelled or returns
    normally: respond() is never called with that request id.

    Guards the str/int id mismatch: the gateway sends requestId as a
    STRING ("2") while the loop stored the tools/call id as an INT (2) --
    suppression must still fire (ids are normalized to str internally)."""
    import kiro_crew.mcp_shared as mod
    from kiro_crew.mcp_shared import ToolCancelled, run_mcp_stdio_loop

    tool_started = threading.Event()
    # Set by the loop's own "cancel received" log line, which it writes right
    # after it flags the running call: a read that follows the cancel cannot
    # say that, since stdin may be read ahead of the loop (the Windows pump).
    cancel_processed = threading.Event()

    class _CancelSeen(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if record.getMessage().startswith("cancel received for in-flight request"):
                cancel_processed.set()

    # A follow-up call queued behind the cancelled one is answered only after
    # the loop has delivered (or suppressed) the cancelled call's result, so
    # waiting for it makes the "no response for id 2" check non-vacuous.
    follow_up_answered = threading.Event()

    call_idx = [0]

    def fake_read_message(stdin):
        idx = call_idx[0]
        call_idx[0] += 1
        if idx == 0:
            return {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        if idx == 1:
            return {"jsonrpc": "2.0", "method": "notifications/initialized"}
        if idx == 2:
            return {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "cancellable_tool", "arguments": {}},
            }
        if idx == 3:
            # Deliver the cancel while the tool is running. requestId is a
            # STRING while the tools/call id above was an INT (regression).
            assert tool_started.wait(timeout=FALLBACK_TIMEOUT_SECS), "tool never started"
            return {
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {"requestId": "2", "reason": "test"},
            }
        if idx == 4:
            return {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "noop_tool", "arguments": {}},
            }
        # The 0.05 is a tick PACE, not a bound: expiry yields one more tick so
        # the loop keeps delivering worker results; the bound is the tick cap.
        answered = follow_up_answered.wait(0.05)  # flake-ok: tick pace, not a bound
        if idx > 400 or answered:
            return None  # EOF
        return {"jsonrpc": "2.0", "method": "notifications/test_tick"}

    def call_tool(name, args):
        if name == "noop_tool":
            return "ok"
        tool_started.set()
        assert cancel_processed.wait(timeout=5), "cancel never reached the loop"
        if cancelled_by_raise:
            raise ToolCancelled("cancelled by test")
        return "should-have-been-cancelled"

    def list_tools():
        return [
            {"name": n, "description": "t", "inputSchema": {"type": "object"}}
            for n in ("cancellable_tool", "noop_tool")
        ]

    respond_calls: list = []

    def capturing_respond(rid, result=None, error=None):
        respond_calls.append((rid, result, error))
        if str(rid) == "3":
            follow_up_answered.set()

    def fake_wait(waits, timeout):
        return list(waits)

    seen = _CancelSeen(level=logging.INFO)
    saved_level = mod.logger.level
    mod.logger.addHandler(seen)
    mod.logger.setLevel(logging.INFO)
    try:
        with (
            patch.object(mod, "_read_message", fake_read_message),
            patch.object(mod, "respond", capturing_respond),
            patch("kiro_crew.platform_compat_fdwait.wait_readable", fake_wait),
        ):
            loop_thread = threading.Thread(
                target=run_mcp_stdio_loop,
                args=("test-server", "0.1.0", list_tools, call_tool),
                daemon=True,
            )
            loop_thread.start()
            loop_thread.join(timeout=10)
            assert not loop_thread.is_alive(), "Loop did not exit"
    finally:
        mod.logger.removeHandler(seen)
        mod.logger.setLevel(saved_level)

    assert follow_up_answered.is_set(), "the call queued behind the cancelled one never ran"
    # No response may be emitted for the cancelled request id (any type)
    tool_responses = [c for c in respond_calls if str(c[0]) == "2"]
    assert tool_responses == [], f"Cancelled request must get NO response, got: {tool_responses}"


@pytest.mark.skipif(
    os.name == "nt",
    reason=(
        "timing-dependent on Windows and it passes INTERMITTENTLY: the test drives a "
        "stdio loop with threading events, and the shard that reported it also logged "
        "'I/O operation on closed pipe' from the same teardown. A gap-list entry cannot "
        "express 'sometimes passes' -- a strict xfail reds the shard on the runs where "
        "it does pass, and a non-strict one would hide the runs where it does not. So it "
        "is skipped HERE, with the reason, until the loop's Windows teardown is "
        "deterministic; that is the same treatment the hanging hypothesis test gets."
    ),
)
def test_ping_answered_while_tool_in_flight(runtime_fabric_on) -> None:
    """When a tool is executing, an incoming 'ping' request must still be
    answered with an empty-object response so the gateway's wedge detector
    sees the backend as responsive."""
    import kiro_crew.mcp_shared as mod
    from kiro_crew.mcp_shared import run_mcp_stdio_loop

    tool_started = threading.Event()
    tool_release = threading.Event()

    # Messages delivered to the loop via patched _read_message:
    # 1) initialize, 2) notifications/initialized, 3) tools/call, 4) ping (while tool runs), 5) None (EOF)
    call_idx = [0]

    def fake_read_message(stdin):
        idx = call_idx[0]
        call_idx[0] += 1
        if idx == 0:
            return {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        if idx == 1:
            return {"jsonrpc": "2.0", "method": "notifications/initialized"}
        if idx == 2:
            return {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "slow_tool", "arguments": {}},
            }
        if idx == 3:
            # Wait until tool starts before delivering ping
            assert tool_started.wait(timeout=FALLBACK_TIMEOUT_SECS), "tool never started"
            return {"jsonrpc": "2.0", "id": 99, "method": "ping", "params": {}}
        # After ping, wait for tool to finish then EOF
        assert tool_release.wait(timeout=FALLBACK_TIMEOUT_SECS), "tool never released"
        return None

    def slow_tool(name, args):
        tool_started.set()
        assert tool_release.wait(timeout=FALLBACK_TIMEOUT_SECS), "tool never released"
        return "done"

    def list_tools():
        return [{"name": "slow_tool", "description": "test", "inputSchema": {"type": "object"}}]

    respond_calls: list = []
    ping_responded = threading.Event()

    def capturing_respond(rid, result=None, error=None):
        respond_calls.append((rid, result, error))
        if rid == 99:
            ping_responded.set()

    # The stdin wait must say "readable" whenever we have a message to deliver
    def fake_wait(waits, timeout):
        return list(waits)

    with (
        patch.object(mod, "_read_message", fake_read_message),
        patch.object(mod, "respond", capturing_respond),
        patch("kiro_crew.platform_compat_fdwait.wait_readable", fake_wait),
    ):
        loop_thread = threading.Thread(
            target=run_mcp_stdio_loop,
            args=("test-server", "0.1.0", list_tools, slow_tool),
            daemon=True,
        )
        loop_thread.start()

        assert tool_started.wait(timeout=5), "Tool did not start"
        # Wait until the loop actually answers the ping (no fixed sleep)
        assert ping_responded.wait(timeout=5), "Ping response not emitted in time"
        tool_release.set()
        loop_thread.join(timeout=5)

    ping_responses = [(rid, res) for rid, res, err in respond_calls if rid == 99]
    assert (
        len(ping_responses) == 1
    ), f"Expected 1 ping response, got {len(ping_responses)}: {respond_calls}"
    assert (
        ping_responses[0][1] == {}
    ), f"Ping response should be empty object, got {ping_responses[0][1]}"


@pytest.mark.skipif(
    not executor_mod._CAN_SELECT_PIPES, reason="the per-read deadline needs select on a pipe"
)
@pytest.mark.parametrize("deadline_offset", [-1.0, 0.5])
def test_the_rest_of_an_answered_frame_is_drained_after_the_deadline(
    monkeypatch, deadline_offset, runtime_fabric_on
) -> None:
    # An answer can arrive in pieces.  Once its header is in, the child's
    # realpath is done, so each wait for a further piece gets at least
    # ``drain_secs``, whether the deadline has passed (-1.0) or is about to
    # (0.5).  The second piece is written only after the read has seen the
    # pipe empty, so a shorter wait there would refuse.
    read_fd, write_fd = os.pipe()
    reader = os.fdopen(read_fd, "rb", buffering=0)
    writer = os.fdopen(write_fd, "wb", buffering=0)
    writer.write(b"a" * 8)
    real_wait = fdwait_mod.wait_readable
    polls: list[float] = []

    def wait_then_write(waits, timeout):
        polls.append(timeout)
        if len(polls) == 2:
            assert real_wait(waits, 0) == [], "second piece came early"
            writer.write(b"b" * 8)
        return real_wait(waits, timeout)

    monkeypatch.setattr(fdwait_mod, "wait_readable", wait_then_write)
    try:
        deadline = time.monotonic() + deadline_offset
        got = executor_mod._read_exactly(reader, 16, deadline, drain_secs=30.0)
    finally:
        writer.close()
        reader.close()
    assert got == b"a" * 8 + b"b" * 8
    assert polls == [30.0, 30.0]
