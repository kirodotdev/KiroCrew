"""Main's own tests for ``test_session_start_gate.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import kiro_crew.acp.runtime as runtime_mod
from kiro_crew.acp.runtime import (
    AcpRuntime,
    SessionStartGate,
)
from kiro_crew.acp.types import METHOD_MCP_SERVER_INITIALIZED
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import await_until


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


# The run_turn.py tests below drive ``SubagentManager.spawn``, which refuses while
# the host looks short of memory -- the runner's state, not this test's input.
pytestmark = pytest.mark.usefixtures("healthy_host_memory")

# ── harness ───────────────────────────────────────────────────────────────────

# Upper bound for a wait that is otherwise pinned to a real signal. It exists so
# a genuine hang fails as this test rather than as pytest's own --timeout; it is
# never the thing a passing run measures.
_SETTLE_BACKSTOP = 30.0


@pytest.fixture(autouse=True)
def _fast_paths(_floor_monkeypatch):
    import kiro_crew.acp.session_handle as sh

    _floor_monkeypatch.setattr(sh, "_MCP_DRAIN_NO_REPORT_CEILING", 0.05, raising=False)
    # Fresh gate per test, sized by the test (never by the host's config file).
    runtime_mod._session_start_gates.clear()
    _floor_monkeypatch.setattr(runtime_mod, "_resolve_session_start_concurrency", lambda: 2)
    yield
    runtime_mod._session_start_gates.clear()


def _make_runtime(
    *, backend: str | None = None
) -> tuple[AcpRuntime, asyncio.StreamReader, MagicMock]:
    rt = AcpRuntime(work_dir="/tmp")
    reader = asyncio.StreamReader()
    proc = MagicMock()
    proc.stdout = reader
    proc.stdin = MagicMock()
    proc.stdin.write = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.returncode = None
    proc.pid = UNALLOCATABLE_PID
    rt._process = proc
    rt._pid = UNALLOCATABLE_PID
    rt._initialized = True
    rt._expect_mcp_reports = False
    # Starts time out fast; a collector settles on what the test feeds it, so its
    # budget is only a backstop. A test that needs the deadline sets its own.
    rt._session_start_timeout = 0.05
    rt._start_collect_timeout = _SETTLE_BACKSTOP
    # The over-ceiling check is a thread hop before the gate; these tests count the
    # loop yields between a start and its wire request, so it answers at once here
    # (test_acp_runtime_session_start covers the check itself).
    rt._refuse_over_ceiling_start = AsyncMock()  # type: ignore[method-assign]
    # The project MCP hold is a thread hop too; test_project_mcp_hold_wire covers it.
    rt._hold_project_servers = AsyncMock(  # type: ignore[method-assign]
        side_effect=lambda servers, *_a: servers
    )
    if backend is not None:
        rt._acp_backend = backend
    return rt, reader, proc


def _feed(reader: asyncio.StreamReader, obj: dict) -> None:
    reader.feed_data((json.dumps(obj) + "\n").encode())


def _roster(*names: str) -> list[dict]:
    """An ``mcpServers`` array shaped the way session_servers builds it."""
    return [{"name": n, "command": "/bin/true", "args": [], "env": []} for n in names]


def _mcp_frame(session_id: str, server: str) -> dict:
    """One MCP registration notification, as kiro-cli emits it during a start."""
    return {
        "jsonrpc": "2.0",
        "method": METHOD_MCP_SERVER_INITIALIZED,
        "params": {"sessionId": session_id, "serverName": server},
    }


async def _await_staged(rt: AcpRuntime, count: int, *, timeout: float = 2.0) -> None:
    """Wait until the reader has staged *count* frames in the in-flight scope."""
    deadline = asyncio.get_event_loop().time() + timeout
    while len(rt._pending_init_notifications) < count:
        if asyncio.get_event_loop().time() > deadline:
            raise AssertionError("frame never reached the init staging buffer")
        await asyncio.sleep(0)


async def _await_collected(collector, count: int, *, timeout: float = 2.0) -> None:
    """Wait until the reader has staged *count* frames on *collector*."""
    deadline = asyncio.get_event_loop().time() + timeout
    while len(collector._staged_init) < count:
        if asyncio.get_event_loop().time() > deadline:
            raise AssertionError("frame never reached the collector")
        await asyncio.sleep(0)


async def _start_reader(rt: AcpRuntime) -> asyncio.Task:
    task = asyncio.ensure_future(rt._reader_loop())
    await asyncio.sleep(0)
    return task


async def _stop_reader(task: asyncio.Task) -> None:
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):
        pass


async def _await_pending(rt: AcpRuntime, *, timeout: float = 2.0) -> int:
    deadline = asyncio.get_event_loop().time() + timeout
    while not rt._pending_requests:
        if asyncio.get_event_loop().time() > deadline:
            raise AssertionError("no pending request appeared")
        await asyncio.sleep(0)
    return max(rt._pending_requests)


async def _gate() -> SessionStartGate:
    return await runtime_mod.session_start_gate()


class _SteppedClock:
    """``time`` stand-in whose ``monotonic`` only moves when the test says so.

    Every other attribute is the real module's. asyncio keeps its own import
    of ``time``, so the loop's timers are untouched.
    """

    def __init__(self, real) -> None:
        self._real = real
        self._now = 1000.0

    def monotonic(self) -> float:
        return self._now

    def advance(self, secs: float) -> None:
        self._now += secs

    def __getattr__(self, name):
        return getattr(self._real, name)


# ── the gate ──────────────────────────────────────────────────────────────────


# ── the collector ─────────────────────────────────────────────────────────────


# ── run_turn.py: congestion never falls back to a dedicated process ───────────


class _FakeCollector:
    def __init__(self, outcome: str, *, session_id: str = "") -> None:
        self.req_id = 1
        self.timeout = 0.2
        self.outcome = outcome
        self.session_id = session_id
        self.settled = asyncio.Event()
        self.settled.set()


@pytest.mark.asyncio
async def test_a_gate_queued_claim_already_counts_as_initializing():
    """A claim still queued behind the admission gate reads as initializing.

    Recycle passes kill runtimes ``has_active_or_initializing_sessions`` reads as idle,
    so the init scope opens at ``create_session`` entry, BEFORE the gate.
    """
    rt, _reader, _ = _make_runtime()
    admitted = asyncio.Event()
    queued = asyncio.Event()

    class _BlockingGate:
        async def acquire(self, priority=None):
            # The claim is now queued behind the gate: the product reached its
            # own gate call, which comes AFTER the init scope opens.
            queued.set()
            await admitted.wait()
            raise RuntimeError("not admitted in this test")

    async def _fake_gate():
        return _BlockingGate()

    with patch.object(runtime_mod, "session_start_gate", _fake_gate):
        start = asyncio.create_task(rt.create_session(cwd="/w"))
        # Wait for the claim to be QUEUED -- the gate's own ``acquire`` entry --
        # not for a fixed number of loop turns. Everything before the gate
        # (roster resolution and the control-plane mount, both ``to_thread``
        # hops) runs on the default executor, which a loaded shard schedules
        # late; a turn-counted poll closes before the claim gets there and
        # reads the scope as never opened. ``_SETTLE_BACKSTOP`` only turns a
        # genuine hang into this test's failure instead of pytest's --timeout.
        try:
            await asyncio.wait_for(queued.wait(), timeout=_SETTLE_BACKSTOP)
        except asyncio.TimeoutError:
            raise AssertionError("queued claim never reached the admission gate") from None
        try:
            assert rt._session_inits_in_flight == 1, "queued claim never opened its init scope"
            assert rt.has_active_or_initializing_sessions(), (
                "a gate-queued claim must read as initializing, or a concurrent "
                "displacement pass kills the runtime under it"
            )
        finally:
            admitted.set()
            with pytest.raises(RuntimeError):
                await start
    # The failed admission closed the scope on the way out: the counter
    # balances, so the runtime does not read busy forever.
    assert rt._session_inits_in_flight == 0


@pytest.mark.asyncio
async def test_a_cancelled_gate_wait_closes_the_init_scope():
    """A cancellation landing in the gate queue must not leak the init scope.

    The scope opens before the gate, so the cancellation path through the
    wait has to close it -- a leaked scope would make the runtime read busy
    forever, exempting it from every recycle and displacement decision.
    """
    rt, _reader, _ = _make_runtime()
    entered = asyncio.Event()

    class _HangingGate:
        async def acquire(self, priority=None):
            entered.set()
            await asyncio.Event().wait()

    async def _fake_gate():
        return _HangingGate()

    with patch.object(runtime_mod, "session_start_gate", _fake_gate):
        start = asyncio.create_task(rt.create_session(cwd="/w"))
        # Wait for the task to reach gate.acquire() -- not a fixed number of loop
        # turns. Two asyncio.to_thread hops (roster resolution and the control-plane
        # mount) run before the gate; a loaded CI shard schedules them late and a
        # short fixed timeout races against that delay. await_until() uses half the
        # test's own timeout as a lost-run bound and only names a genuine hang.
        await await_until(entered, what="gate entered")
        assert rt._session_inits_in_flight == 1
        start.cancel()
        with pytest.raises(asyncio.CancelledError):
            await start
    assert rt._session_inits_in_flight == 0
