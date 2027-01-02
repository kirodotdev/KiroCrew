"""Ping-gated wedge detection + notifications/cancelled receiver tests.

Covers:
- Old request + fresh ping -> not recycled, single warning logged
- Old request + stale ping -> wedged (recycled)
- HARD_WEDGE_CEILING_SECS exceeded -> wedged even with fresh pings
- An open subscriptions/listen never reaches that ceiling (pings fresh), but still counts once pings stop
- Cold-start not insta-reaped (fresh _last_ping_response_mono)
- notifications/cancelled cancels running tool, no response emitted
- Unknown notification silently ignored
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew.acp.types import JSONRPC_METHOD_NOT_FOUND
from kiro_crew.constants import SUBAGENT_TIMEOUT_SECS
from kiro_crew.mcp_gateway import backend as backend_mod
from kiro_crew.mcp_gateway.backend import (
    HARD_WEDGE_CEILING_SECS,
    HEARTBEAT_PING_ID,
    HEARTBEAT_TIMEOUT_SECS,
    PING_STALE_SECS,
    _PendingRequest,
)

# --- Helpers ----------------------------------------------------------------


@dataclass
class _FakePoolKey:
    server_name: str = "kirocrew-core"
    agent_name: str = "kirocrew"

    def human_readable(self) -> str:
        return f"{self.agent_name}:{self.server_name}"


def _make_backend(
    *,
    refcount: int = 1,
    pending: Optional[dict[str, Any]] = None,
    returncode: Optional[int] = None,
    last_ping_response_mono: Optional[float] = None,
) -> Any:
    """Create a real Backend with mocked process/stdin for heartbeat testing."""
    process = MagicMock()
    process.returncode = returncode
    process.pid = 9999
    stdin = MagicMock()

    async def _drain() -> None:
        return None

    stdin.drain = _drain
    stdin.write = MagicMock()
    stdin.is_closing = MagicMock(return_value=False)

    backend = backend_mod.Backend(
        pool_key=_FakePoolKey(),  # type: ignore[arg-type]
        process=process,
        stdin=stdin,
        stdout=MagicMock(),
        created_at=time.monotonic(),
        last_used_at=time.monotonic(),
    )
    backend.refcount = refcount
    if pending:
        backend._pending_requests.update(pending)
    if last_ping_response_mono is not None:
        backend._last_ping_response_mono = last_ping_response_mono
    else:
        # Default: recent ping (not stale)
        backend._last_ping_response_mono = time.monotonic()

    # Attach a stub inbox so broadcast_backend_gone has a target
    inbox: asyncio.Queue[bytes] = asyncio.Queue()
    backend._stub_inboxes["stub-A"] = inbox
    backend._test_inbox = inbox  # type: ignore[attr-defined]
    return backend


# --- Fix A: Ping-gated wedge detection tests --------------------------------


@pytest.mark.asyncio
async def test_old_request_fresh_ping_not_recycled() -> None:
    """A request exceeding HEARTBEAT_TIMEOUT_SECS with fresh pings should NOT
    cause a recycle. The backend is slow, not wedged."""
    now = time.monotonic()
    pending = {
        "gw-9999-1": _PendingRequest(
            stub_uuid="stub-A",
            original_id=1,
            method="tools/call",
            t_start_ms=(now - 600) * 1000.0,  # 600s old
        ),
    }
    backend = _make_backend(
        refcount=1,
        pending=pending,
        last_ping_response_mono=now - 30,  # ping 30s ago -- fresh
    )
    state = await backend._heartbeat_once(now=now)
    assert state == "alive", f"Expected alive but got {state}"
    assert backend.is_alive
    assert backend._dead_reason is None
    assert "gw-9999-1" in backend._warned_slow_ids


@pytest.mark.asyncio
async def test_old_request_fresh_ping_warns_once() -> None:
    """Warning for a slow-but-responsive request fires only once per request id."""
    now = time.monotonic()
    pending = {
        "gw-9999-1": _PendingRequest(
            stub_uuid="stub-A",
            original_id=1,
            method="tools/call",
            t_start_ms=(now - 600) * 1000.0,
        ),
    }
    backend = _make_backend(
        refcount=1,
        pending=pending,
        last_ping_response_mono=now - 10,
    )
    await backend._heartbeat_once(now=now)
    assert "gw-9999-1" in backend._warned_slow_ids

    # Second heartbeat: same id already warned, no duplicate
    with patch("kiro_crew.mcp_gateway.backend.logger") as mock_logger:
        await backend._heartbeat_once(now=now + 60)
        for call in mock_logger.warning.call_args_list:
            assert "slow in-flight" not in str(call)


@pytest.mark.asyncio
async def test_old_request_stale_ping_is_wedged() -> None:
    """Old request + stale ping (no response in PING_STALE_SECS) -> wedged."""
    now = time.monotonic()
    pending = {
        "gw-9999-1": _PendingRequest(
            stub_uuid="stub-A",
            original_id=1,
            method="tools/call",
            t_start_ms=(now - 400) * 1000.0,  # 400s old > HEARTBEAT_TIMEOUT_SECS
        ),
    }
    backend = _make_backend(
        refcount=1,
        pending=pending,
        last_ping_response_mono=now - 200,  # 200s > PING_STALE_SECS (150)
    )
    state = await backend._heartbeat_once(now=now)
    assert state == "wedged"
    assert not backend.is_alive
    assert "ping stale" in backend._dead_reason


@pytest.mark.asyncio
async def test_hard_ceiling_wedged_even_with_fresh_pings() -> None:
    """HARD_WEDGE_CEILING_SECS exceeded -> wedged regardless of ping freshness."""
    now = time.monotonic()
    pending = {
        "gw-9999-1": _PendingRequest(
            stub_uuid="stub-A",
            original_id=1,
            method="tools/call",
            t_start_ms=(now - (HARD_WEDGE_CEILING_SECS + 100)) * 1000.0,
        ),
    }
    backend = _make_backend(
        refcount=1,
        pending=pending,
        last_ping_response_mono=now - 5,  # ping very fresh
    )
    state = await backend._heartbeat_once(now=now)
    assert state == "wedged"
    assert not backend.is_alive
    assert "hard ceiling" in backend._dead_reason


@pytest.mark.parametrize(
    "method, ping_age, verdict",
    [
        ("subscriptions/listen", 5.0, "alive"),
        ("events/stream", 5.0, "alive"),
        ("tools/call", 5.0, "wedged"),
        ("subscriptions/listen", PING_STALE_SECS + 1, "wedged"),
    ],
)
@pytest.mark.asyncio
async def test_an_open_listen_does_not_reach_the_hard_ceiling(
    method: str, ping_age: float, verdict: str
) -> None:
    """A ``subscriptions/listen`` stays open for the client's whole session, so
    with fresh pings its age past the hard ceiling is no wedge, while a tool
    call that old still is; with pings stopped the listen still counts."""
    now = time.monotonic()
    pending = {
        "gw-9999-1": _PendingRequest(
            stub_uuid="stub-A",
            original_id="listen-1",
            method=method,
            t_start_ms=(now - (HARD_WEDGE_CEILING_SECS + 100)) * 1000.0,
        ),
    }
    backend = _make_backend(pending=pending, last_ping_response_mono=now - ping_age)
    assert await backend._heartbeat_once(now=now) == verdict


@pytest.mark.asyncio
async def test_an_open_listen_does_not_make_a_young_call_read_as_slow() -> None:
    """The listen is the only old entry and is skipped, so the young tool call
    beside it is neither warned about nor marked warned (which would silence
    the warning it earns once it really is slow)."""
    now = time.monotonic()
    pending = {
        "gw-9999-1": _PendingRequest(
            stub_uuid="stub-A",
            original_id="listen-1",
            method="subscriptions/listen",
            t_start_ms=(now - (HARD_WEDGE_CEILING_SECS + 100)) * 1000.0,
        ),
        "gw-9999-2": _PendingRequest(
            stub_uuid="stub-A", original_id=2, method="tools/call", t_start_ms=(now - 2) * 1000.0
        ),
    }
    backend = _make_backend(pending=pending, last_ping_response_mono=now - 5)
    assert await backend._heartbeat_once(now=now) == "alive"
    assert backend._warned_slow_ids == set()


@pytest.mark.asyncio
async def test_cold_start_not_insta_reaped() -> None:
    """A backend with an old pending request but a fresh ping response should
    NOT be recycled -- the ping-gate alone prevents recycling."""
    now = time.monotonic()
    # Request is 350s old (exceeds HEARTBEAT_TIMEOUT_SECS), but ping is fresh
    pending = {
        "gw-9999-1": _PendingRequest(
            stub_uuid="stub-A",
            original_id=1,
            method="tools/call",
            t_start_ms=(now - 350) * 1000.0,
        ),
    }
    backend = _make_backend(
        refcount=1,
        pending=pending,
        last_ping_response_mono=now,  # fresh ping -> not wedged
    )
    state = await backend._heartbeat_once(now=now)
    assert state == "alive"
    assert backend.is_alive


@pytest.mark.asyncio
async def test_ping_response_updates_mono() -> None:
    """_route_backend_line updates _last_ping_response_mono when a ping response arrives."""
    backend = _make_backend(refcount=1, last_ping_response_mono=0.0)
    before = time.monotonic()
    reply = (json.dumps({"jsonrpc": "2.0", "id": HEARTBEAT_PING_ID, "result": {}}) + "\n").encode()
    await backend._route_backend_line(reply)
    after = time.monotonic()
    assert backend._last_ping_response_mono >= before
    assert backend._last_ping_response_mono <= after


@pytest.mark.asyncio
async def test_warned_ids_pruned_on_completion() -> None:
    """Warned slow ids are pruned when the request completes."""
    now = time.monotonic()
    pending = {
        "gw-9999-1": _PendingRequest(
            stub_uuid="stub-A",
            original_id=1,
            method="tools/call",
            t_start_ms=(now - 600) * 1000.0,
        ),
    }
    backend = _make_backend(refcount=1, pending=pending, last_ping_response_mono=now - 10)
    await backend._heartbeat_once(now=now)
    assert "gw-9999-1" in backend._warned_slow_ids

    backend._pending_requests.clear()
    await backend._heartbeat_once(now=now + 60)
    assert "gw-9999-1" not in backend._warned_slow_ids


# --- Fix B: notifications/cancelled tests -----------------------------------


def _stdin_always_readable(fabric: bool):
    """The loop's stdin wait says "readable": off it is ``select.select``, as on main, and
    on ``platform_compat_fdwait.wait_readable``."""
    if fabric:
        wait = "kiro_crew.platform_compat_fdwait.wait_readable"
        return patch(wait, lambda waits, timeout: list(waits))
    return patch("select.select", lambda rlist, wlist, xlist, timeout=None: (rlist, [], []))


@pytest.mark.parametrize("cancelled_by_raise", [True, False], ids=["raises", "returns"])
def test_tool_cancelled_exception_suppresses_response(
    cancelled_by_raise: bool, fabric_off_and_on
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
            tool_started.wait(timeout=5)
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

    seen = _CancelSeen(level=logging.INFO)
    saved_level = mod.logger.level
    mod.logger.addHandler(seen)
    mod.logger.setLevel(logging.INFO)
    try:
        with (
            patch.object(mod, "_read_message", fake_read_message),
            patch.object(mod, "respond", capturing_respond),
            _stdin_always_readable(fabric_off_and_on),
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


def test_unknown_notification_silently_ignored() -> None:
    """An unknown notification delivered through the loop must be ignored:
    no error response is emitted and the loop keeps serving (a subsequent
    tools/call still succeeds)."""
    import kiro_crew.mcp_shared as mod
    from kiro_crew.mcp_shared import run_mcp_stdio_loop

    call_idx = [0]

    def fake_read_message(stdin):
        idx = call_idx[0]
        call_idx[0] += 1
        if idx == 0:
            return {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        if idx == 1:
            return {"jsonrpc": "2.0", "method": "notifications/initialized"}
        if idx == 2:
            # Unknown notification (no id) -- must be silently ignored
            return {
                "jsonrpc": "2.0",
                "method": "notifications/some_future_thing",
                "params": {"x": 1},
            }
        if idx == 3:
            return {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "quick_tool", "arguments": {}},
            }
        return None  # EOF

    def quick_tool(name, args):
        return "ok"

    def list_tools():
        return [{"name": "quick_tool", "description": "t", "inputSchema": {"type": "object"}}]

    respond_calls: list = []

    def capturing_respond(rid, result=None, error=None):
        respond_calls.append((rid, result, error))

    def fake_select(rlist, wlist, xlist, timeout=None):
        return (rlist, [], [])

    with (
        patch.object(mod, "_read_message", fake_read_message),
        patch.object(mod, "respond", capturing_respond),
        patch("select.select", fake_select),
    ):
        loop_thread = threading.Thread(
            target=run_mcp_stdio_loop,
            args=("test-server", "0.1.0", list_tools, quick_tool),
            daemon=True,
        )
        loop_thread.start()
        loop_thread.join(timeout=10)
        assert not loop_thread.is_alive(), "Loop did not exit"

    # The unknown notification produced no response and no error
    errors = [c for c in respond_calls if c[2] is not None]
    assert errors == [], f"Unknown notification must not produce errors: {errors}"
    # The subsequent tools/call (id=7) still got its response
    tool_responses = [c for c in respond_calls if c[0] == 7]
    assert (
        len(tool_responses) == 1
    ), f"tools/call after unknown notification must still work: {respond_calls}"


def test_unknown_request_uses_canonical_method_not_found_code() -> None:
    """An unknown MCP request receives the shared JSON-RPC reserved code."""
    import kiro_crew.mcp_shared as mod
    from kiro_crew.mcp_shared import run_mcp_stdio_loop

    messages = iter(
        [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 9, "method": "future/method", "params": {}},
        ]
    )

    def fake_read_message(stdin):
        return next(messages, None)

    responses: list = []

    def capturing_respond(rid, result=None, error=None):
        responses.append((rid, result, error))

    with (
        patch.object(mod, "_read_message", fake_read_message),
        patch.object(mod, "respond", capturing_respond),
    ):
        run_mcp_stdio_loop("test-server", "0.1.0", lambda: [], lambda _name, _args: "")

    unknown = next(response for response in responses if response[0] == 9)
    assert unknown[2] == {
        "code": JSONRPC_METHOD_NOT_FOUND,
        "message": "Unknown method: future/method",
    }


def test_constants_relationships() -> None:
    """Verify constant relationships: PING_STALE < HEARTBEAT_TIMEOUT < HARD_CEILING."""
    assert PING_STALE_SECS > 0
    assert HEARTBEAT_TIMEOUT_SECS > PING_STALE_SECS
    assert HARD_WEDGE_CEILING_SECS > HEARTBEAT_TIMEOUT_SECS
    # Hard ceiling should accommodate wait max (1800s) + margin
    assert HARD_WEDGE_CEILING_SECS >= 1800 + 60


# --- Fix A: ping answered while tool is in-flight ---------------------------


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
def test_ping_answered_while_tool_in_flight(fabric_off_and_on) -> None:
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
            tool_started.wait(timeout=5)
            return {"jsonrpc": "2.0", "id": 99, "method": "ping", "params": {}}
        # After ping, wait for tool to finish then EOF
        tool_release.wait(timeout=5)
        return None

    def slow_tool(name, args):
        tool_started.set()
        tool_release.wait(timeout=5)
        return "done"

    def list_tools():
        return [{"name": "slow_tool", "description": "test", "inputSchema": {"type": "object"}}]

    respond_calls: list = []
    ping_responded = threading.Event()

    def capturing_respond(rid, result=None, error=None):
        respond_calls.append((rid, result, error))
        if rid == 99:
            ping_responded.set()

    with (
        patch.object(mod, "_read_message", fake_read_message),
        patch.object(mod, "respond", capturing_respond),
        _stdin_always_readable(fabric_off_and_on),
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


def test_hard_ceiling_outlives_the_longest_legitimate_request() -> None:
    """The ceiling must exceed the subagent deadline, not merely be large.

    A blocking ``spawn_sub_agents`` is in flight for as long as its slowest
    member runs, so a ceiling at or below the subagent deadline recycles the
    backend under a caller whose work is healthy: the parent is told
    ``backend gone`` while the subagent keeps running detached and its result is
    stranded. Pinned by identity against the owning constant rather than a
    literal, because raising the subagent default is exactly what breaks it.
    """
    assert HARD_WEDGE_CEILING_SECS > float(SUBAGENT_TIMEOUT_SECS), (
        f"hard-wedge ceiling {HARD_WEDGE_CEILING_SECS}s does not outlive the "
        f"{SUBAGENT_TIMEOUT_SECS}s subagent deadline, so a blocking "
        "spawn_sub_agents awaiting a long subagent is recycled mid-flight"
    )
    # The two-condition rule (old request AND stale ping) stays the primary
    # detector; the ceiling is the pathological backstop above it.
    assert HARD_WEDGE_CEILING_SECS > HEARTBEAT_TIMEOUT_SECS
