"""The daemon-global spawn gate and the ``spawn_queue`` protocol around it.

The gate is a small in-process object, so its contract is pinned directly: FIFO order,
exactly-once ``settle``, neutral cancellation, capacity changes, and drain. Time is
injected; the one real ``asyncio`` timing here is sub-100 ms.

The second half drives ``gatewayd._handle_connection`` to pin the wire. No ``capacity``
refusal carries ``fallback`` on either wire shape: that exec could not be charged to the
host budget. A ``compat`` refusal still does. Timing properties (daemon wait ends before
the stub's, no charge while queued, prewarm yields) use real endpoints, pools and
``run_gatewayd`` rather than doubles.
"""

from __future__ import annotations

import asyncio
import errno
import json
import re
import shutil
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.config.sections import McpGatewayConfig
from kiro_crew.mcp_gateway import admission as adm
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import host_budget as hb
from kiro_crew.mcp_gateway import stub as stub_mod
from kiro_crew.mcp_gateway import transport
from kiro_crew.mcp_gateway.backend import Backend
from kiro_crew.mcp_gateway.pool import BackendUnavailable, PoolAtCapacity, PoolKey
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import async_wait_until, await_until, finished

_POSIX_ONLY = pytest.mark.skipif(
    sys.platform == "win32",
    reason="runs a real gatewayd against an AF_UNIX endpoint under a temp dir; "
    "Windows uses a named pipe whose name is not a filesystem path",
)

# clock


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def _settle() -> None:
    """Let every ready callback run (a few loop turns)."""
    for _ in range(5):
        await asyncio.sleep(0)


#: Lost-run ceiling for a wait on state the code under test reaches in a few loop
#: turns plus a few thread hops (the register-time pid snapshot, the approval and
#: resolver reads): milliseconds, and about a second with every executor job
#: started late. Only a host that stopped scheduling this test reaches it, so
#: reaching it raises naming the state; a quarter of the suite's 120 s ``--timeout``.
_LOST_RUN_CEILING_SECS = 30.0


async def _await_state(predicate: Callable[[], bool], what: str) -> None:
    """Poll until ``predicate()`` holds; past the ceiling raise naming ``what``."""
    await async_wait_until(predicate, describe=lambda: what)


async def _within_ceiling(aw: Awaitable[Any], what: str) -> Any:
    """Await *aw* under the lost-run ceiling; past it raise naming ``what``."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        return await asyncio.wait_for(aw, timeout=_LOST_RUN_CEILING_SECS)
    except asyncio.TimeoutError:
        raise AssertionError(
            f"{what}: still running after {loop.time() - started:.2f}s (lost run)"
        ) from None


# SpawnGate unit


class TestPermit:
    @pytest.mark.asyncio
    async def test_settle_is_exactly_once_and_release_is_idempotent(self) -> None:
        gate = adm.SpawnGate(2)
        permit = await gate.acquire(label="a")
        permit.settle(adm.OUTCOME_SUCCESS)
        permit.settle(adm.OUTCOME_FAILURE)  # ignored: the first outcome sticks
        assert permit.outcome == adm.OUTCOME_SUCCESS
        permit.release()
        permit.release()
        assert gate.in_flight == 0
        assert gate.snapshot()["outcomes"] == {
            "success": 1,
            "failure": 0,
            "neutral": 0,
            "refused": 0,
        }

    @pytest.mark.asyncio
    async def test_release_without_settle_records_neutral(self) -> None:
        gate = adm.SpawnGate(1)
        permit = await gate.acquire(label="a")
        permit.release()
        assert permit.outcome == adm.OUTCOME_NEUTRAL
        assert gate.snapshot()["outcomes"]["neutral"] == 1

    @pytest.mark.asyncio
    async def test_unknown_outcome_is_refused(self) -> None:
        gate = adm.SpawnGate(1)
        permit = await gate.acquire(label="a")
        with pytest.raises(ValueError):
            permit.settle("maybe")
        permit.release()

    @pytest.mark.asyncio
    async def test_on_settle_seam_sees_each_outcome_once(self) -> None:
        seen: list[str] = []
        gate = adm.SpawnGate(2, on_settle=seen.append)
        a = await gate.acquire(label="a")
        b = await gate.acquire(label="b")
        a.settle(adm.OUTCOME_FAILURE)
        a.release()
        b.release()
        assert seen == [adm.OUTCOME_FAILURE, adm.OUTCOME_NEUTRAL]


class TestFifo:
    @pytest.mark.asyncio
    async def test_waiters_are_admitted_in_arrival_order(self) -> None:
        gate = adm.SpawnGate(1)
        first = await gate.acquire(label="first")
        order: list[str] = []

        async def wait(label: str) -> adm.Permit:
            permit = await gate.acquire(label=label)
            order.append(label)
            return permit

        tasks = [asyncio.create_task(wait(f"w{i}")) for i in range(3)]
        await _settle()
        assert gate.queued == 3 and gate.in_flight == 1
        first.release()
        await _settle()
        assert order == ["w0"]
        (await tasks[0]).release()
        await _settle()
        (await tasks[1]).release()
        await _settle()
        (await tasks[2]).release()
        assert order == ["w0", "w1", "w2"]
        assert gate.in_flight == 0 and gate.queued == 0

    @pytest.mark.asyncio
    async def test_a_newcomer_never_jumps_the_queue(self) -> None:
        gate = adm.SpawnGate(1)
        held = await gate.acquire(label="held")
        queued = asyncio.create_task(gate.acquire(label="queued"))
        await _settle()
        held.release()
        # The slot went to the queued waiter, not to whoever asks next.
        late = asyncio.create_task(gate.acquire(label="late"))
        await _settle()
        assert queued.done() and not late.done()
        (await queued).release()
        await _settle()
        (await late).release()


class TestCancellation:
    @pytest.mark.asyncio
    async def test_a_cancelled_waiter_leaves_the_queue_and_counts_nothing(self) -> None:
        gate = adm.SpawnGate(1)
        held = await gate.acquire(label="held")
        waiter = asyncio.create_task(gate.acquire(label="w"))
        await _settle()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert gate.queued == 0
        held.release()
        assert gate.in_flight == 0
        assert gate.snapshot()["outcomes"] == {
            "success": 0,
            "failure": 0,
            "neutral": 1,
            "refused": 0,
        }
        assert gate.snapshot()["cancelled"] == 1

    @pytest.mark.asyncio
    async def test_cancel_after_grant_but_before_resume_hands_the_slot_back(self) -> None:
        gate = adm.SpawnGate(1)
        held = await gate.acquire(label="held")
        waiter = asyncio.create_task(gate.acquire(label="w"))
        await _settle()
        # Grant lands (release wakes the waiter) and the cancel arrives on the
        # same turn, before the waiter's coroutine resumes.
        held.release()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert gate.in_flight == 0, "the granted slot must be handed back"
        # And the next arrival gets it at once.
        nxt = await gate.acquire(label="next")
        nxt.release()


class TestCapacitySeam:
    @pytest.mark.asyncio
    async def test_raising_capacity_admits_queued_waiters(self) -> None:
        gate = adm.SpawnGate(1, floor=1, ceiling=8)
        held = await gate.acquire(label="held")
        waiters = [asyncio.create_task(gate.acquire(label=f"w{i}")) for i in range(3)]
        await _settle()
        assert gate.queued == 3
        assert gate.set_capacity(3) == 3
        await _settle()
        assert sum(w.done() for w in waiters) == 2 and gate.in_flight == 3
        held.release()
        await _settle()
        assert all(w.done() for w in waiters)
        for w in waiters:
            (await w).release()

    @pytest.mark.asyncio
    async def test_cutting_capacity_revokes_nothing_and_admits_less_afterwards(self) -> None:
        gate = adm.SpawnGate(4, floor=1, ceiling=8)
        permits = [await gate.acquire(label=str(i)) for i in range(4)]
        assert gate.set_capacity(1) == 1
        assert gate.in_flight == 4, "in-flight spawns finish; nothing is revoked"
        waiter = asyncio.create_task(gate.acquire(label="w"))
        for p in permits[:3]:
            p.release()
            await _settle()
            assert not waiter.done(), "still over the new capacity"
        permits[3].release()
        await _settle()
        assert waiter.done()
        (await waiter).release()

    def test_capacity_is_clamped_to_the_band(self) -> None:
        gate = adm.SpawnGate(100, floor=2, ceiling=6)
        assert gate.capacity == 6
        assert gate.set_capacity(0) == 2
        assert gate.set_capacity(4) == 4
        with pytest.raises(ValueError):
            adm.SpawnGate(1, floor=0)
        with pytest.raises(ValueError):
            adm.SpawnGate(1, floor=3, ceiling=2)


class TestDeadlineAndKeepalive:
    @pytest.mark.asyncio
    async def test_keepalive_reports_position_and_the_deadline_times_out(self) -> None:
        clock = _Clock()
        gate = adm.SpawnGate(1, clock=clock)
        held = await gate.acquire(label="held")
        ticks: list[adm.QueuePosition] = []

        async def on_queued(pos: adm.QueuePosition) -> None:
            ticks.append(pos)
            clock.now += 5.0  # each keepalive tick costs one interval

        with pytest.raises(adm.SpawnGateTimeout) as excinfo:
            await gate.acquire(
                label="w", deadline=clock.now + 12.0, on_queued=on_queued, keepalive_secs=0.01
            )
        assert len(ticks) >= 2
        assert ticks[0].position == 1 and ticks[0].capacity == 1
        assert ticks[0].frame()["type"] == "queued"
        assert excinfo.value.position == 1
        assert gate.queued == 0 and gate.snapshot()["timeouts"] == 1
        held.release()

    @pytest.mark.asyncio
    async def test_positions_are_one_based_and_skip_finished_waiters(self) -> None:
        clock = _Clock()
        gate = adm.SpawnGate(1, clock=clock)
        held = await gate.acquire(label="held")
        seen: dict[str, int] = {}

        def _cb(label: str) -> Any:
            async def on_queued(pos: adm.QueuePosition) -> None:
                seen.setdefault(label, pos.position)

            return on_queued

        w1 = asyncio.create_task(gate.acquire(label="w1", on_queued=_cb("w1"), keepalive_secs=0.01))
        await _settle()
        w2 = asyncio.create_task(gate.acquire(label="w2", on_queued=_cb("w2"), keepalive_secs=0.01))
        await _await_state(lambda: {"w1", "w2"} <= seen.keys(), "both waiters reported a position")
        assert seen == {"w1": 1, "w2": 2}
        held.release()
        (await w1).release()
        (await w2).release()


class TestDrain:
    @pytest.mark.asyncio
    async def test_close_fails_waiters_refuses_newcomers_and_releases_watchers(self) -> None:
        gate = adm.SpawnGate(1)
        held = await gate.acquire(label="held")
        waiter = asyncio.create_task(gate.acquire(label="w"))
        await _settle()
        # A watcher parked on an initialize that will never come, holding the
        # permit that is blocking the waiter.
        done = asyncio.Event()
        watched = held
        task = gate.watch_initialize(
            watched,
            init_done=done,
            init_state=lambda: "unsent",
            process_exited=_never_exits,
            timeout=60.0,
        )
        await gate.close()
        with pytest.raises(adm.SpawnGateClosed):
            await waiter
        assert task.done() and watched.released and watched.outcome == adm.OUTCOME_NEUTRAL
        with pytest.raises(adm.SpawnGateClosed):
            await gate.acquire(label="late")
        assert gate.snapshot()["closed"] is True and gate.queued == 0


async def _never_exits() -> None:
    """A backend process that is still running: ``process.wait`` that does not return."""
    await asyncio.Event().wait()


class TestInitializeWatcher:
    @staticmethod
    def _state_holder(initial: str) -> list[str]:
        return [initial]

    @pytest.mark.asyncio
    async def test_ready_settles_success_and_releases(self) -> None:
        gate = adm.SpawnGate(1)
        permit = await gate.acquire(label="p")
        done = asyncio.Event()
        state = self._state_holder("in_flight")
        task = gate.watch_initialize(
            permit,
            init_done=done,
            init_state=lambda: state[0],
            process_exited=_never_exits,
            timeout=5.0,
        )
        state[0] = "ready"
        done.set()
        await task
        assert permit.outcome == adm.OUTCOME_SUCCESS and permit.released
        assert gate.in_flight == 0

    @pytest.mark.asyncio
    async def test_a_backend_that_exits_before_any_initialize_frees_its_slot_at_once(
        self,
    ) -> None:
        """A stub that left before kiro sent ``initialize`` took its private backend
        with it, so the permit is not held for the whole initialize window."""
        gate = adm.SpawnGate(1)
        permit = await gate.acquire(label="first-stub")
        exited = asyncio.Event()
        task = gate.watch_initialize(
            permit,
            init_done=asyncio.Event(),
            init_state=lambda: "unsent",
            process_exited=exited.wait,
            timeout=600.0,  # flake-ok: the watcher's own deadline, never waited on
        )
        next_spawn = asyncio.create_task(gate.acquire(label="second-stub"))
        await _settle()
        assert not next_spawn.done(), "held while the backend process is alive"
        exited.set()
        second = await _within_ceiling(
            next_spawn, "the next spawn is admitted once the process exits"
        )
        await _within_ceiling(task, "the watcher ends once the process exits")
        assert permit.outcome == adm.OUTCOME_NEUTRAL and permit.released
        assert gate.in_flight == 1
        second.release()

    @pytest.mark.asyncio
    async def test_an_exit_with_a_finished_handshake_still_settles_by_that_handshake(
        self,
    ) -> None:
        gate = adm.SpawnGate(1)
        permit = await gate.acquire(label="p")
        done = asyncio.Event()
        done.set()
        task = gate.watch_initialize(
            permit,
            init_done=done,
            init_state=lambda: "ready",
            process_exited=AsyncMock(),
            timeout=5.0,  # flake-ok: the watcher's own deadline, never waited on
        )
        await task
        assert permit.outcome == adm.OUTCOME_SUCCESS and permit.released

    @pytest.mark.asyncio
    async def test_failed_settles_failure_and_holds_until_the_process_is_reaped(self) -> None:
        gate = adm.SpawnGate(1)
        permit = await gate.acquire(label="p")
        done = asyncio.Event()
        state = self._state_holder("in_flight")
        reaped = asyncio.Event()

        async def exited() -> None:
            await reaped.wait()

        task = gate.watch_initialize(
            permit, init_done=done, init_state=lambda: state[0], process_exited=exited, timeout=5.0
        )
        state[0] = "failed"
        done.set()
        await _settle()
        assert permit.outcome == adm.OUTCOME_FAILURE
        assert not permit.released, "a failed backend may survive SIGKILL; hold until reaped"
        reaped.set()
        await task
        assert permit.released and gate.in_flight == 0

    @pytest.mark.asyncio
    async def test_no_initialize_at_all_is_neutral(self) -> None:
        gate = adm.SpawnGate(1)
        permit = await gate.acquire(label="p")
        task = gate.watch_initialize(
            permit,
            init_done=asyncio.Event(),
            init_state=lambda: "unsent",
            process_exited=_never_exits,
            timeout=0.01,
        )
        await task
        assert permit.outcome == adm.OUTCOME_NEUTRAL and permit.released

    @pytest.mark.asyncio
    async def test_a_handshake_still_in_flight_at_the_deadline_gets_one_more_window(self) -> None:
        gate = adm.SpawnGate(1)
        permit = await gate.acquire(label="p")
        done = asyncio.Event()
        state = self._state_holder("in_flight")
        reads: list[str] = []

        def init_state() -> str:
            # Read only once a window expired with ``init_done`` unset, so the
            # first read IS the deadline passing; the grace wait is armed in the
            # same step.
            reads.append(state[0])
            return state[0]

        task = gate.watch_initialize(
            permit,
            init_done=done,
            init_state=init_state,
            process_exited=_never_exits,
            timeout=0.02,
        )
        await _await_state(lambda: bool(reads), "the watcher's first window expired")
        assert reads == ["in_flight"]
        assert not task.done(), "in flight at the deadline: the backend's own timer fires next"
        state[0] = "ready"
        done.set()
        await task
        assert permit.outcome == adm.OUTCOME_SUCCESS

    @pytest.mark.asyncio
    async def test_a_success_near_its_own_deadline_counts_as_slow(self) -> None:
        """Slow is relative to each init's own timeout, and only successes count."""
        clock = [100.0]
        gate = adm.SpawnGate(4, clock=lambda: clock[0])
        for took, timeout in ((7.9, 10.0), (8.0, 10.0), (20.0, 30.0), (25.0, 30.0)):
            permit = await gate.acquire(label="p")
            done = asyncio.Event()
            clock[0] += took
            done.set()
            await gate.watch_initialize(
                permit,
                init_done=done,
                init_state=lambda: "ready",
                process_exited=_never_exits,
                timeout=timeout,
            )
            assert permit.outcome == adm.OUTCOME_SUCCESS
        # 8.0/10 and 25/30 reach 80% of their own deadline; 7.9/10 and 20/30 do not.
        assert gate.snapshot()["slow_inits"] == 2
        assert gate.snapshot()["slow_init_pools"] == 1, "both came from pool 'p'"
        clock[0] += adm.SLOW_INIT_WINDOW_SECS + 1
        assert gate.snapshot()["slow_inits"] == 0


class TestAdmissionBundle:
    @pytest.mark.asyncio
    async def test_a_host_charge_follows_the_process_not_the_shutdown(self) -> None:
        budget = hb.HostBudget(hb.HostBudgetLimits(max_procs=2))
        admission = adm.Admission(
            gate=adm.SpawnGate(1),
            budget=budget,
            initialize_timeout_secs=1.0,
            spawn_queue_wait_secs=5.0,
        )
        charge = budget.reserve(label="b")
        exited = asyncio.Event()

        async def wait() -> None:
            await exited.wait()

        admission.track_process(charge, wait)
        await _settle()
        assert budget.procs_in_use == 1, "still charged while the process lives"
        exited.set()
        await _settle()
        assert budget.procs_in_use == 0 and charge.released

    @pytest.mark.asyncio
    async def test_close_drops_every_charge_and_cancels_reapers(self) -> None:
        budget = hb.HostBudget(hb.HostBudgetLimits(max_procs=2))
        admission = adm.Admission(
            gate=adm.SpawnGate(1),
            budget=budget,
            initialize_timeout_secs=1.0,
            spawn_queue_wait_secs=5.0,
        )
        charge = budget.reserve(label="b")
        admission.track_process(charge, asyncio.Event().wait)
        await admission.close()
        assert budget.procs_in_use == 0 and admission.gate.closed
        assert admission.snapshot()["host_budget"]["charges"] == 0


# daemon protocol

_STUB = "stub-admission-0001"


class _FakeWriter:
    def __init__(self) -> None:
        self.writes: list[bytes] = []

    def write(self, payload: bytes) -> None:
        self.writes.append(payload)

    async def drain(self) -> None:
        return None

    def frames(self) -> list[Any]:
        return [json.loads(p.decode("utf-8")) for p in self.writes]


class _ScriptedReader:
    """Queued frames, then EOF. An ``asyncio.Event`` item blocks the read until
    the event is set, which is how a test holds the socket open while an
    acquire is pending and then hangs up at a chosen moment."""

    def __init__(self, *items: Any) -> None:
        self._items = list(items)

    @property
    def remaining(self) -> int:
        return len(self._items)

    async def readuntil(self, sep: bytes = b"\n") -> bytes:
        while self._items and isinstance(self._items[0], asyncio.Event):
            await self._items[0].wait()
            self._items.pop(0)
        if not self._items:
            raise asyncio.IncompleteReadError(b"", None)
        item = self._items.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, bytes):
            return item
        return json.dumps(item).encode("utf-8") + b"\n"


def _padded_frame(size: int, seq: int) -> bytes:
    """One non-ping stub frame whose wire length is exactly ``size`` bytes.

    Padding rather than a real payload keeps the byte-bound test off a 64 MiB
    allocation: the bound is moved to meet the frames instead.
    """
    head = b'{"jsonrpc":"2.0","id":%d,"method":"tools/list","params":{"pad":"' % seq
    tail = b'"}}\n'
    return head + b"A" * (size - len(head) - len(tail)) + tail


def _register_frame(**overrides: Any) -> dict[str, Any]:
    frame: dict[str, Any] = {
        "type": "register",
        "stub_uuid": _STUB,
        "poolable": True,
        "server_name": "demo-mcp",
        "agent_name": "adm-agent",
        "command_args_hash": "a" * 8,
        "effective_env_hash": "e" * 8,
        "work_dir": "/tmp/adm",
        "binary_version": "1.0",
        "os_uid": 1000,
        "sandbox_mode": "none",
        "autoapprove_set_hash": "b" * 8,
        "approval_mode": "reads",
        "trust_all_tools": False,
        "config_snapshot_hash": "c" * 8,
        "session_key": "sess-adm",
        "session_type": "dashboard",
        "ancestor_pids": [4242],
    }
    frame.update(overrides)
    return frame


def _fake_pool() -> MagicMock:
    pool = MagicMock()
    pool.unreserve = MagicMock()
    pool.reserve = MagicMock()
    pool.release_exclusive = AsyncMock(return_value=None)
    pool.get = AsyncMock(return_value=None)
    pool.all_backends = MagicMock(return_value=[])
    pool.metrics_snapshot_async = AsyncMock(return_value={"backends": 0})
    return pool


def _resolver(pool_key: PoolKey) -> tuple[str, list[str], dict[str, str], str]:
    return "demo-mcp-server", [], {}, pool_key.work_dir


async def _noop_pump() -> None:
    return None


def _fake_backend(**frame: Any) -> Backend:
    proc = MagicMock()
    proc.returncode = None
    proc.pid = 4242
    stdin = MagicMock()
    stdin.write = MagicMock()
    stdin.drain = AsyncMock()
    now = time.monotonic()
    backend = Backend(
        pool_key=PoolKey.from_register(_register_frame(**frame)),
        process=proc,
        stdin=stdin,
        stdout=MagicMock(),
        created_at=now,
        last_used_at=now,
    )
    backend.run_stdout_pump = _noop_pump  # type: ignore[method-assign]
    return backend


def _admission(**kw: Any) -> adm.Admission:
    return adm.Admission(
        gate=adm.SpawnGate(kw.pop("capacity", 1)),
        budget=hb.HostBudget(hb.HostBudgetLimits(max_procs=kw.pop("max_procs", 0))),
        initialize_timeout_secs=kw.pop("initialize_timeout_secs", 1.0),
        spawn_queue_wait_secs=kw.pop("spawn_queue_wait_secs", 30.0),
    )


async def _handle(reader: Any, writer: Any, pool: Any, admission: adm.Admission | None) -> None:
    await gw._handle_connection(
        reader,
        writer,
        pool,
        _resolver,
        Path("/tmp/adm.sock"),
        None,
        admission=admission,
    )


@pytest.fixture(autouse=True)
def _isolate_module_globals():
    gw._CONN_INDEX.clear()
    gw._STUB_PROBES.clear()
    yield
    gw._CONN_INDEX.clear()
    gw._STUB_PROBES.clear()


@pytest.fixture
def peer_ok(monkeypatch):
    monkeypatch.setattr(gw.socketsec, "PEER_IDENTITY_SUPPORTED", True)
    monkeypatch.setattr(
        gw.socketsec, "check_peer_is_self", lambda w: gw.socketsec.PeerCredResult.MATCH
    )
    monkeypatch.setattr(gw.socketsec, "get_peer_pid", lambda w: None)
    monkeypatch.setattr(gw, "_audit_pool_fallback", lambda *a: None)
    monkeypatch.setattr(gw, "_audit_pool_rejected", lambda *a: None)


class TestWaitBudgetNegotiation:
    def test_absent_or_malformed_budget_means_an_old_stub(self) -> None:
        admission = _admission(spawn_queue_wait_secs=600.0)
        for frame in (
            {"type": "ensure_backend"},
            {"type": "ensure_backend", "wait_budget_secs": "600"},
            {"type": "ensure_backend", "wait_budget_secs": True},
            {"type": "ensure_backend", "wait_budget_secs": 0},
            {"type": "ensure_backend", "wait_budget_secs": -3},
            {"type": "ensure_backend", "wait_budget_secs": float("inf")},
            {"type": "ensure_backend", "wait_budget_secs": float("nan")},
        ):
            assert gw._negotiated_wait_budget(frame, admission) is None, frame

    def test_the_daemon_budget_caps_the_stub_budget(self) -> None:
        admission = _admission(spawn_queue_wait_secs=100.0)
        margin = gw._QUEUE_REFUSAL_MARGIN_SECS
        assert gw._negotiated_wait_budget({"wait_budget_secs": 600}, admission) == 100.0 - margin
        assert gw._negotiated_wait_budget({"wait_budget_secs": 42.5}, admission) == 42.5 - margin
        assert gw._negotiated_wait_budget({"wait_budget_secs": 600}, None) is None

    @pytest.mark.parametrize(
        "asked,ceiling",
        [
            # The shipped pair: the config default and the stub constant pinned
            # equal to it by ``test_stub_reconnect_budget.py`` -- i.e. the case
            # every default install runs.
            (
                stub_mod._SPAWN_QUEUE_WAIT_BUDGET_SECS,
                float(McpGatewayConfig().spawn_queue_wait_secs),
            ),
            (600.0, 100.0),  # an operator who lowered the key
            (30.0, 600.0),  # a stub that asked for less than the ceiling
            (4.0, 600.0),  # ...for less than the margin itself
            (0.05, 600.0),  # ...for less than a socket round trip
        ],
    )
    def test_the_daemon_gives_up_strictly_before_the_stub_does(
        self, asked: float, ceiling: float
    ) -> None:
        """The daemon's wait must END FIRST, at every budget, not tie.

        The stub's timer starts before it writes ``ensure_backend``, so at equal budgets
        the stub gives up first and runs an uncharged ``fallback_exec``.
        """
        armed = gw._negotiated_wait_budget(
            {"wait_budget_secs": asked}, _admission(spawn_queue_wait_secs=ceiling)
        )
        assert armed is not None
        assert armed < min(asked, ceiling), "the daemon must not wait as long as the stub"
        assert armed > 0, "...and must still spend a real wait in the queue"


#: Every acquire failure that means the HOST or the moment, with the
#: ``retry_after_secs`` hint each carries. Shared by the classifier table and by
#: the wire pin below, so a class added to one is measured on both.
#: The pre-`spawn_queue` stub's own pre-flight wait, read from that binary rather
#: than from this daemon: a refusal later than this reaches a stub that has already
#: exec'd, so it is the window the daemon's own wait has to fit inside.
_PRE_UPGRADE_STUB_PREFLIGHT_SECS = 25.0

_CAPACITY_FAILURES: list[tuple[str, BaseException, int]] = [
    ("pool full", PoolAtCapacity("full"), 30),
    ("host budget", hb.HostBudgetExhausted("procs", 1, 4, 4), 30),
    ("gate wait spent", adm.SpawnGateTimeout(3, 4, 600.0), 30),
    ("gate closed", adm.SpawnGateClosed("drain"), 5),
    ("breaker OPEN", BackendUnavailable("breaker OPEN"), 60),
    ("owner port unproven", gw.OwnerPortUnproven("'kirocrew-core': no port"), 30),
    *[
        (f"pressure errno {name}", OSError(getattr(errno, name), name), 30)
        for name in ("ENOMEM", "EAGAIN", "EMFILE", "ENFILE", "ENOSPC")
    ],
]


class TestRejectionClasses:
    @pytest.mark.parametrize(
        "exc,cls,fallback",
        [
            (gw._TargetUnknown("no target mapping"), "compat", True),
            (OSError(2, "ENOENT"), "compat", True),
            *[(exc, "capacity", False) for _, exc, _ in _CAPACITY_FAILURES],
        ],
    )
    def test_each_failure_has_one_class(self, exc: BaseException, cls: str, fallback: bool) -> None:
        verdict = gw._classify_rejection(exc, exclusive=False)
        assert verdict is not None
        assert (verdict.cls, verdict.fallback) == (cls, fallback)
        if cls == "capacity":
            assert verdict.retry_after_secs is not None
            assert "retry_after_secs" in verdict.frame("r")
        else:
            assert "retry_after_secs" not in verdict.frame("r")

    @pytest.mark.parametrize("label,exc,retry", _CAPACITY_FAILURES)
    def test_a_capacity_verdict_authorises_no_exec_on_any_wire(
        self, label: str, exc: BaseException, retry: int
    ) -> None:
        """No stub shape earns a fallback from a capacity refusal.

        A stub's exec after closing its socket cannot be charged, so N refusals would
        leave N uncounted backends. The retry hint is what the refusal offers instead.
        """
        verdict = gw._classify_rejection(exc, exclusive=False)
        assert verdict is not None, label
        assert verdict.cls == "capacity", label
        assert verdict.fallback is False, label
        assert "fallback" not in verdict.frame("r"), label
        assert verdict.retry_after_secs == retry, label
        # Same answer for a connection-private target: exclusivity re-routes a
        # LAUNCH failure to ``isolation``, never a host-pressure one.
        private = gw._classify_rejection(exc, exclusive=True)
        assert private is not None and private.fallback is False, label

    def test_the_pressure_table_covers_every_errno_the_daemon_calls_pressure(self) -> None:
        """A pressure errno added to the daemon has to be measured above.

        Without this the table is a hand-kept list: a sixth errno routed to
        ``capacity`` would pass through untested, and the one thing that must
        hold for it -- no exec authorisation -- would be unasserted.
        """
        assert {
            errno.ENOMEM,
            errno.EAGAIN,
            errno.EMFILE,
            errno.ENFILE,
            errno.ENOSPC,
        } == set(gw._PRESSURE_ERRNOS)
        measured = {
            exc.errno for _, exc, _ in _CAPACITY_FAILURES if isinstance(exc, OSError) and exc.errno
        }
        assert measured == set(gw._PRESSURE_ERRNOS)

    def test_the_capacity_table_covers_every_exception_the_daemon_calls_capacity(self) -> None:
        """The EXCEPTION dimension is held equal too, not just the errno one.

        The errno set above is a module constant this table is pinned against; the
        exception family has to be the same kind of thing, or a sixth capacity
        exception reaches ``capacity`` with nothing asserting the one property that
        must hold for it -- that no ``capacity`` answer authorises an exec.
        """
        assert set(gw._CAPACITY_FAILURES) == {
            PoolAtCapacity,
            hb.HostBudgetExhausted,
            adm.SpawnGateTimeout,
            adm.SpawnGateClosed,
            BackendUnavailable,
            gw.OwnerPortUnproven,
        }
        measured = {type(exc) for _, exc, _ in _CAPACITY_FAILURES if not isinstance(exc, OSError)}
        assert measured == set(gw._CAPACITY_FAILURES)

    def test_the_legacy_gate_wait_stays_under_the_pre_upgrade_stubs_own_window(self) -> None:
        """The capacity guarantee holds only for a refusal that ARRIVES in time.

        A pre-upgrade stub execs after its own 25 s pre-flight, so this constant is a
        security bound, not a tuning knob. It bounds the gate wait only (see `mcp.md`).
        """
        assert gw._LEGACY_SPAWN_WAIT_SECS < _PRE_UPGRADE_STUB_PREFLIGHT_SECS

    def test_a_private_target_the_daemon_cannot_launch_is_isolation(self) -> None:
        verdict = gw._classify_rejection(OSError(13, "EACCES"), exclusive=True)
        assert verdict is not None and (verdict.cls, verdict.fallback) == ("isolation", True)

    def test_an_internal_error_has_no_class(self) -> None:
        assert gw._classify_rejection(RuntimeError("bug"), exclusive=False) is None


class TestEnsureBackendWire:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("label,exc,retry", _CAPACITY_FAILURES)
    async def test_an_old_stub_is_refused_capacity_with_no_fallback(
        self, peer_ok, monkeypatch, label: str, exc: BaseException, retry: int
    ) -> None:
        """The legacy WIRE -- a bare ``ensure_backend`` -- earns no exec either.

        Driven through ``_handle_connection`` because the frame is what a pre-upgrade
        stub reads: on ``fallback: true`` it closes its socket and execs uncharged.
        """
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(side_effect=exc))
        writer = _FakeWriter()
        admission = _admission()
        await _handle(
            _ScriptedReader(_register_frame(), {"type": "ensure_backend"}),
            writer,
            _fake_pool(),
            admission,
        )
        frames = writer.frames()
        assert [f["type"] for f in frames] == ["registered", "rejected"], label
        assert "spawn_queue" in frames[0]["capabilities"], label
        assert frames[1]["class"] == "capacity", label
        assert "fallback" not in frames[1], label
        assert frames[1]["retry_after_secs"] == retry, label
        assert not any(f["type"] == "queued" for f in frames), label
        # Nothing was charged as a fallback either: a charge taken here and
        # released at the socket close is what made the leak invisible.
        assert admission.budget.snapshot()["by_kind"] == {}, label

    @pytest.mark.asyncio
    async def test_concurrent_old_stub_refusals_authorise_no_exec_at_all(
        self, peer_ok, monkeypatch
    ) -> None:
        """The fan-out shape: many legacy refusals at once, zero exec authorisations.

        The failure mode is a rate, so eight refusals against a budget of one must hand
        out no authorisation at all.
        """
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(side_effect=PoolAtCapacity("full")))
        admission = _admission(max_procs=1)
        pool = _fake_pool()
        writers = [_FakeWriter() for _ in range(8)]
        await asyncio.gather(
            *[
                _handle(
                    _ScriptedReader(
                        _register_frame(stub_uuid=f"fanout-{i}"), {"type": "ensure_backend"}
                    ),
                    writer,
                    pool,
                    admission,
                )
                for i, writer in enumerate(writers)
            ]
        )
        rejections = [w.frames()[1] for w in writers]
        assert all(f["class"] == "capacity" for f in rejections)
        assert [f for f in rejections if f.get("fallback")] == []
        assert admission.budget.snapshot()["by_kind"] == {}

    @pytest.mark.asyncio
    async def test_an_old_stub_still_falls_back_for_a_target_shaped_refusal(
        self, peer_ok, monkeypatch
    ) -> None:
        """The complement, and the reason this is not a blanket refusal.

        ``compat`` means the daemon has no mapping for the target; refusing the exec would
        strand pre-upgrade sessions after map drift. The exec is still charged.
        """
        monkeypatch.setattr(
            gw, "_acquire_backend", AsyncMock(side_effect=gw._TargetUnknown("no mapping"))
        )
        admission = _admission(max_procs=4)
        hangup = asyncio.Event()
        writer = _FakeWriter()
        task = asyncio.create_task(
            _handle(
                _ScriptedReader(_register_frame(), {"type": "ensure_backend"}, hangup),
                writer,
                _fake_pool(),
                admission,
            )
        )
        await _await_state(lambda: len(writer.writes) >= 2, "the compat rejection written")
        frames = writer.frames()
        assert frames[1]["type"] == "rejected" and frames[1]["class"] == "compat"
        assert frames[1]["fallback"] is True
        assert "retry_after_secs" not in frames[1]
        assert admission.budget.snapshot()["by_kind"] == {"fallback": 1}
        hangup.set()
        await _within_ceiling(task, "the handler ending on the hangup")
        assert admission.budget.procs_in_use == 0

    @pytest.mark.asyncio
    async def test_a_new_stub_gets_a_classed_capacity_rejection_with_no_fallback(
        self, peer_ok, monkeypatch
    ) -> None:
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(side_effect=PoolAtCapacity("full")))
        writer = _FakeWriter()
        await _handle(
            _ScriptedReader(_register_frame(), {"type": "ensure_backend", "wait_budget_secs": 600}),
            writer,
            _fake_pool(),
            _admission(),
        )
        frames = writer.frames()
        assert frames[1]["type"] == "rejected" and frames[1]["class"] == "capacity"
        assert "fallback" not in frames[1] and frames[1]["retry_after_secs"] > 0

    @pytest.mark.asyncio
    async def test_a_queued_new_stub_gets_keepalives_and_pings_are_answered(
        self, peer_ok, monkeypatch
    ) -> None:
        """The wire while a spawn waits: ``queued`` every tick, ``pong`` for every
        ping, a non-control frame parked for after ``ready``."""
        admission = _admission(capacity=1)
        blocker = await admission.gate.acquire(label="blocker")
        backend = _fake_backend()

        async def acquire(*args: Any, **kwargs: Any) -> Any:
            # A real gate wait with the keepalive callback the handler supplied,
            # then a fake backend in place of a fork.
            permit = await admission.gate.acquire(
                label="x",
                deadline=kwargs["wait_deadline"],
                on_queued=kwargs["on_queued"],
                keepalive_secs=0.01,
            )
            permit.release()
            return backend, True

        monkeypatch.setattr(gw, "_acquire_backend", acquire)
        hangup = asyncio.Event()  # never set: only the parked unregister may end the conn
        reader = _ScriptedReader(
            _register_frame(),
            {"type": "ensure_backend", "wait_budget_secs": 600},
            {"type": "ping"},
            {"type": "ping"},
            {"type": "unregister"},
            hangup,
        )
        writer = _FakeWriter()
        handler = asyncio.create_task(_handle(reader, writer, _fake_pool(), admission))
        try:
            # ``queued`` is written only from inside the gate wait, and only the
            # hangup is left unread once both pings were answered and
            # ``unregister`` was parked: release the slot at exactly that state.
            await _await_state(
                lambda: reader.remaining == 1
                and any(f["type"] == "queued" for f in writer.frames()),
                "a queued spawn with both pings answered and unregister parked",
            )
        except BaseException:
            handler.cancel()
            await asyncio.gather(handler, return_exceptions=True)
            raise
        blocker.release()
        await _within_ceiling(handler, "the handler ending on the parked unregister")
        types = [f["type"] for f in writer.frames()]
        assert types[0] == "registered"
        assert types.count("pong") == 2, types
        assert "queued" in types, types
        assert types.index("queued") < types.index("ready"), "keepalives precede ready"
        queued = next(f for f in writer.frames() if f["type"] == "queued")
        assert queued["position"] == 1 and queued["capacity"] == 1
        # Nothing ever set the hangup, so the parked ``unregister`` is what ended
        # the connection, after ``ready``, rather than being dropped.
        assert types[-1] == "ready"

    @pytest.mark.parametrize("dimension", ["frames", "bytes"])
    @pytest.mark.asyncio
    async def test_a_flood_parked_during_a_spawn_wait_drops_that_one_conn(
        self, peer_ok, monkeypatch, dimension
    ) -> None:
        """Either aggregate bound ends the connection. ``pending`` is drained
        only after the acquire returns, so an unbounded park during a 600 s queue
        wait is the daemon's whole RSS -- and with it every co-pooled session."""
        size = 100
        if dimension == "frames":
            monkeypatch.setattr(gw, "_MAX_PENDING_FRAMES", 4)
            fits = gw._MAX_PENDING_FRAMES
        else:
            monkeypatch.setattr(gw, "_MAX_PENDING_BYTES", 250)
            fits = gw._MAX_PENDING_BYTES // size
        cancelled = False
        admitted = asyncio.Event()  # never set: the spawn stays queued

        async def acquire(*args: Any, **kwargs: Any) -> Any:
            nonlocal cancelled
            try:
                await admitted.wait()
            except asyncio.CancelledError:
                cancelled = True
                raise
            return _fake_backend(), True

        monkeypatch.setattr(gw, "_acquire_backend", acquire)
        flood = [_padded_frame(size, i) for i in range(fits + 3)]
        reader = _ScriptedReader(
            _register_frame(),
            {"type": "ensure_backend", "wait_budget_secs": 600},
            {"type": "ping"},
            {"type": "ping"},
            *flood,
            asyncio.Event(),  # a hangup the test never sets
        )
        writer = _FakeWriter()
        await finished(
            _handle(reader, writer, _fake_pool(), _admission(capacity=1)),
            "handle connection",
        )
        # Dropped with no ``ready`` and no ``rejected``; the pings were answered
        # and never counted toward the bound.
        assert [f["type"] for f in writer.frames()] == ["registered", "pong", "pong"]
        assert cancelled, "the queued acquire was cancelled, not orphaned"
        # What fits, plus the one frame that overflowed -- parked before the bound
        # is read, so it is never silently dropped. The rest of the flood and the
        # hangup are still unread, so it was the bound that ended the connection
        # and not EOF.
        assert reader.remaining == len(flood) - (fits + 1) + 1

    @pytest.mark.asyncio
    async def test_a_burst_one_frame_under_the_bound_is_parked_whole(self, monkeypatch) -> None:
        """The under-bound companion: one frame short of the count bound is a
        LEGITIMATE burst, so every frame is still parked in arrival order for the
        main loop and the acquire's own result is what comes back."""
        monkeypatch.setattr(gw, "_MAX_PENDING_FRAMES", 8)
        burst = [_padded_frame(100, i) for i in range(gw._MAX_PENDING_FRAMES - 1)]
        pending: deque[bytes] = deque()
        reader = _ScriptedReader({"type": "ping"}, *burst, asyncio.Event())
        writer = _FakeWriter()
        admitted = asyncio.Event()

        async def acquire() -> str:
            await admitted.wait()
            return "acquired"

        async def admit_once_the_burst_is_parked() -> None:
            while reader.remaining > 1:  # only the hangup event left
                await asyncio.sleep(0)
            admitted.set()

        asyncio.create_task(admit_once_the_burst_is_parked())
        result = await finished(
            gw._await_answering_pings(reader, writer, pending, acquire(), stub_uuid=_STUB),
            "await answering pings",
        )
        assert result == "acquired"
        assert list(pending) == burst, "every parked frame survives, in arrival order"
        assert [f["type"] for f in writer.frames()] == ["pong"]

    @pytest.mark.asyncio
    async def test_a_fallback_is_charged_until_the_stub_hangs_up(
        self, peer_ok, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            gw, "_acquire_backend", AsyncMock(side_effect=gw._TargetUnknown("no target mapping"))
        )
        admission = _admission(max_procs=4)
        hangup = asyncio.Event()
        reader = _ScriptedReader(
            _register_frame(), {"type": "ensure_backend", "wait_budget_secs": 600}, hangup
        )
        writer = _FakeWriter()
        task = asyncio.create_task(_handle(reader, writer, _fake_pool(), admission))
        await _await_state(lambda: len(writer.writes) >= 2, "the compat rejection written")
        frames = writer.frames()
        assert frames[1]["type"] == "rejected" and frames[1]["class"] == "compat"
        assert frames[1]["fallback"] is True
        assert admission.budget.snapshot()["by_kind"] == {"fallback": 1}, "the exec is charged"
        assert not task.done(), "the charge holds while the socket is open"
        hangup.set()
        await _within_ceiling(task, "the handler ending on the hangup")
        assert admission.budget.procs_in_use == 0

    @pytest.mark.asyncio
    async def test_a_fallback_the_budget_cannot_take_becomes_capacity(
        self, peer_ok, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            gw, "_acquire_backend", AsyncMock(side_effect=gw._TargetUnknown("no target mapping"))
        )
        admission = _admission(max_procs=1)
        admission.budget.reserve(label="occupant")
        writer = _FakeWriter()
        await _handle(
            _ScriptedReader(_register_frame(), {"type": "ensure_backend", "wait_budget_secs": 600}),
            writer,
            _fake_pool(),
            admission,
        )
        frames = writer.frames()
        assert frames[1]["class"] == "capacity" and "fallback" not in frames[1]

    @pytest.mark.asyncio
    async def test_stats_carry_the_admission_snapshot(self, peer_ok) -> None:
        writer = _FakeWriter()
        await _handle(
            _ScriptedReader({"type": "stats"}), writer, _fake_pool(), _admission(capacity=3)
        )
        (frame,) = writer.frames()
        assert frame["admission"]["spawn_gate"]["capacity"] == 3
        assert "host_budget" in frame["admission"]


class TestAcquireBackendOrder:
    """``_acquire_backend`` with a real pool: permit, then budget, then slot."""

    @pytest.mark.asyncio
    async def test_nothing_is_charged_while_a_spawn_waits_in_the_gate(self, monkeypatch) -> None:
        """A queued spawn holds NO host charge, and none is left after it fails.

        A charge taken before the gate would price a nonexistent process for up to
        ``spawn_queue_wait_secs``. The real budget's ceiling equals the waiter count, so
        a held charge makes the third acquire raise ``HostBudgetExhausted``.
        """
        from kiro_crew.mcp_gateway.pool import BackendPool

        pool = BackendPool(max_backends=8)
        admission = _admission(capacity=1, max_procs=2)
        blocker = await admission.gate.acquire(label="blocker")
        waiters = [
            asyncio.create_task(
                gw._acquire_backend(
                    pool,
                    PoolKey.from_register(_register_frame(server_name=f"queued-{i}")),
                    _resolver,
                    admission=admission,
                    wait_deadline=time.monotonic() + 30.0,
                )
            )
            for i in range(2)
        ]
        await _await_state(
            lambda: admission.gate.queued == 2,
            "both spawns parked in the gate behind the blocker",
        )
        assert admission.gate.in_flight == 1
        snapshot = admission.budget.snapshot()
        assert (snapshot["procs"], snapshot["charges"], snapshot["by_kind"]) == (0, 0, {})
        # A third arrival meets the QUEUE, never a full host: the budget still
        # has both its units, so what it waits for is a spawn slot.
        with pytest.raises(adm.SpawnGateTimeout):
            await gw._acquire_backend(
                pool,
                PoolKey.from_register(_register_frame(server_name="third")),
                _resolver,
                admission=admission,
                wait_deadline=time.monotonic() + 0.02,
            )
        for task in waiters:
            task.cancel()
        await asyncio.gather(*waiters, return_exceptions=True)
        assert admission.budget.procs_in_use == 0, "and a cancelled waiter leaves none behind"
        assert pool.resident_pending == 0
        blocker.release()

    @pytest.mark.asyncio
    async def test_the_charge_is_released_on_a_gate_failure(self, monkeypatch) -> None:
        from kiro_crew.mcp_gateway.pool import BackendPool

        pool = BackendPool(max_backends=4)
        admission = _admission(capacity=1, max_procs=4)
        blocker = await admission.gate.acquire(label="blocker")
        key = PoolKey.from_register(_register_frame())
        with pytest.raises(adm.SpawnGateTimeout):
            await gw._acquire_backend(
                pool, key, _resolver, admission=admission, wait_deadline=time.monotonic() + 0.02
            )
        assert admission.budget.procs_in_use == 0, "the charge is released with the gate failure"
        assert pool.resident_pending == 0
        assert admission.gate.queued == 0
        blocker.release()

    @pytest.mark.asyncio
    async def test_resident_capacity_is_refused_before_any_fork(self, monkeypatch) -> None:
        from kiro_crew.mcp_gateway.pool import BackendPool

        pool = BackendPool(max_backends=1)
        occupant = _fake_backend(server_name="other")
        await pool.add(PoolKey.from_register(_register_frame(server_name="other")), occupant)
        await occupant.attach_stub("s-occupant")  # attached: not evictable
        spawned = AsyncMock()
        monkeypatch.setattr(gw, "spawn_backend", spawned)
        admission = _admission(capacity=2, max_procs=4)
        with pytest.raises(PoolAtCapacity):
            await gw._acquire_backend(
                pool, PoolKey.from_register(_register_frame()), _resolver, admission=admission
            )
        spawned.assert_not_awaited()
        assert admission.gate.in_flight == 0 and admission.budget.procs_in_use == 0
        assert admission.gate.snapshot()["outcomes"]["neutral"] == 1

    @pytest.mark.asyncio
    async def test_a_fork_refused_for_want_of_memory_counts_whichever_pool_asked(
        self, monkeypatch
    ) -> None:
        """One pool's own fork failures are one pool; a pressure errno is the host's."""
        from kiro_crew.mcp_gateway.pool import BackendPool

        pool = BackendPool(max_backends=4)
        admission = _admission(capacity=2, max_procs=4)
        monkeypatch.setattr(gw, "_declared_env_to_forward", lambda k: {})
        monkeypatch.setattr(gw, "resolve_secret_uris", lambda env, home: (env, []))
        key = PoolKey.from_register(_register_frame())

        async def fork_refused(code: int) -> None:
            refused = AsyncMock(side_effect=OSError(code, errno.errorcode[code]))
            monkeypatch.setattr(gw, "spawn_backend", refused)
            with pytest.raises(OSError):
                await gw._acquire_backend(pool, key, _resolver, admission=admission)
            refused.assert_awaited_once()

        await fork_refused(errno.ENOENT)
        await fork_refused(errno.ENOENT)
        assert admission.gate.snapshot()["failing_pools"] == 1, "a missing binary is that server's"
        await fork_refused(errno.ENOMEM)
        await fork_refused(errno.EAGAIN)
        assert admission.gate.snapshot()["failing_pools"] == 3
        assert admission.gate.snapshot()["outcomes"]["failure"] == 4

    @pytest.mark.asyncio
    async def test_prewarm_settles_neutral_at_once_and_a_stub_spawn_watches_initialize(
        self, monkeypatch
    ) -> None:
        from kiro_crew.mcp_gateway.pool import BackendPool

        pool = BackendPool(max_backends=4)
        admission = _admission(capacity=2, max_procs=4)
        backend = _fake_backend()
        exited = asyncio.Event()
        backend.process.wait = exited.wait

        async def fake_spawn(**kwargs: Any) -> Backend:
            assert kwargs["initialize_timeout_secs"] == admission.initialize_timeout_secs
            return backend

        monkeypatch.setattr(gw, "spawn_backend", fake_spawn)
        monkeypatch.setattr(gw, "_declared_env_to_forward", lambda k: {})
        monkeypatch.setattr(gw, "resolve_secret_uris", lambda env, home: (env, []))
        key = PoolKey.from_register(_register_frame())
        got, was_spawned = await gw._acquire_backend(
            pool, key, _resolver, admission=admission, prewarm=True
        )
        assert got is backend and was_spawned
        await _settle()
        assert admission.gate.in_flight == 0, "prewarm releases its permit at once"
        assert admission.gate.snapshot()["outcomes"]["neutral"] == 1
        assert admission.budget.procs_in_use == 1, "but the process is charged until reaped"
        exited.set()
        await _settle()
        assert admission.budget.procs_in_use == 0

        # A stub spawn on another key holds its permit until initialize resolves.
        second = _fake_backend()
        second.process.wait = asyncio.Event().wait

        async def fake_spawn2(**kwargs: Any) -> Backend:
            return second

        monkeypatch.setattr(gw, "spawn_backend", fake_spawn2)
        await gw._acquire_backend(
            pool,
            PoolKey.from_register(_register_frame(server_name="two")),
            _resolver,
            admission=admission,
        )
        await _settle()
        assert admission.gate.in_flight == 1, "held through the initialize window"
        second._init_state = "ready"
        second._init_done_event.set()
        await _settle()
        assert admission.gate.in_flight == 0
        assert admission.gate.snapshot()["outcomes"]["success"] == 1
        await admission.close()

    @pytest.mark.asyncio
    async def test_one_command_with_two_declared_envs_is_two_launch_identities(
        self, monkeypatch
    ) -> None:
        """The backend's env identity is the fingerprint of the declared env its spawn
        applied, so one command run for two accounts gives the edition two launches."""
        import dataclasses

        from kiro_crew.mcp_gateway import launch_approval
        from kiro_crew.mcp_gateway.pool import BackendPool

        pool = BackendPool(max_backends=4)
        admission = _admission(capacity=2, max_procs=4)
        base = PoolKey.from_register(_register_frame())
        key_a = dataclasses.replace(base, effective_env_hash="env-a")
        key_b = dataclasses.replace(base, effective_env_hash="env-b")
        envs = {"env-a": {"ACCOUNT": "a"}, "env-b": {"ACCOUNT": "b"}}
        exited = asyncio.Event()

        async def fake_spawn(**kwargs: Any) -> Backend:
            backend = _fake_backend()
            backend.process.wait = exited.wait
            return backend

        monkeypatch.setattr(gw, "spawn_backend", fake_spawn)
        monkeypatch.setattr(gw, "_declared_env_to_forward", lambda k: envs[k.effective_env_hash])
        monkeypatch.setattr(gw, "resolve_secret_uris", lambda env, home: (env, []))
        got_a, _ = await gw._acquire_backend(
            pool, key_a, _resolver, admission=admission, prewarm=True
        )
        got_b, _ = await gw._acquire_backend(
            pool, key_b, _resolver, admission=admission, prewarm=True
        )
        assert got_a.launch_env_hash == launch_approval.env_fingerprint({"ACCOUNT": "a"})
        assert got_b.launch_env_hash == launch_approval.env_fingerprint({"ACCOUNT": "b"})
        assert got_a.launch_env_hash != got_b.launch_env_hash
        # What the ``mcp_servers`` scope judges a call it serves on: the launch it got.
        runs = (f"command:{shutil.which('demo-mcp-server') or 'demo-mcp-server'}",)
        for got in (got_a, got_b):
            assert got.governed_as is not None
            assert got.governed_as.servers == {base.server_name: runs}
        exited.set()
        await _settle()
        assert admission.budget.procs_in_use == 0
        await admission.close()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "launch", [["npx", "-y", "@acme/tickets"], ["own-server", "--stdio"]], ids=["npx", "path"]
    )
    async def test_policy_judges_a_shared_process_by_the_launch_as_declared(
        self, monkeypatch, tmp_path, launch
    ) -> None:
        """Not by the ``node`` start of a prefetched package, nor by a bare name whose
        folder only the declared ``PATH`` holds."""
        from kiro_crew.mcp_gateway.pool import BackendPool
        from kiro_crew.mcp_server_policy import server_items

        for name in ("own-server", "own-server.bat"):
            (tmp_path / name).write_text("", encoding="utf-8")
            (tmp_path / name).chmod(0o755)
        declared = {"PATH": str(tmp_path)}
        key = PoolKey.from_register(_register_frame())
        target = "KIROCREW_MCP_TARGET_" + key.server_name.upper().replace("-", "_")
        monkeypatch.setenv(target, " ".join(launch))
        exited = asyncio.Event()

        async def fake_spawn(**kwargs: Any) -> Backend:
            backend = _fake_backend()
            backend.process.wait = exited.wait
            return backend

        def prefetched(pool_key: PoolKey):
            _command, _args, env, work_dir = _resolver(pool_key)
            return "node", ["/store/entry.js"], env, work_dir

        monkeypatch.setattr(gw, "spawn_backend", fake_spawn)
        monkeypatch.setattr(gw, "_declared_env_to_forward", lambda k: declared)
        monkeypatch.setattr(gw, "resolve_secret_uris", lambda env, home: (env, []))
        admission = _admission(capacity=1, max_procs=2)
        got, _ = await gw._acquire_backend(
            BackendPool(max_backends=2), key, prefetched, admission=admission, prewarm=True
        )
        entry = {"command": launch[0], "args": launch[1:], "env": declared}
        assert got.governed_as.servers == {key.server_name: server_items(entry)}
        if launch[0] == "own-server":
            judged = got.governed_as.servers[key.server_name][0]
            assert tmp_path.as_posix() in judged
        exited.set()
        await _settle()
        await admission.close()

    @pytest.mark.asyncio
    async def test_a_key_reaped_at_the_initialize_deadline_gets_a_longer_one_next(
        self, monkeypatch
    ) -> None:
        """A respawn after a deadline reap is not reaped at the same point again.

        The reaped backend is killed, so its respawn starts cold. With the same
        deadline every attempt on a host whose cold start runs a little past it
        fails the same way, and the server never starts. Each reap in a row
        doubles the next deadline up to the cap; a completed handshake resets it.
        """
        from kiro_crew.mcp_gateway.backend_handshake import (
            _INITIALIZE_TIMEOUT_COLD_START_FLOOR_SECS as floor,
        )
        from kiro_crew.mcp_gateway.pool import BackendPool

        pool = BackendPool(max_backends=4)
        admission = _admission(
            capacity=4,
            max_procs=8,
            initialize_timeout_secs=10.0,  # flake-ok: only compared, never waited on
        )
        deadlines: list[float] = []
        spawned: list[tuple[Backend, asyncio.Event]] = []

        async def fake_spawn(**kwargs: Any) -> Backend:
            deadlines.append(kwargs["initialize_timeout_secs"])
            backend = _fake_backend()
            exited = asyncio.Event()
            backend.process.wait = exited.wait
            spawned.append((backend, exited))
            return backend

        monkeypatch.setattr(gw, "spawn_backend", fake_spawn)
        monkeypatch.setattr(gw, "_declared_env_to_forward", lambda k: {})
        monkeypatch.setattr(gw, "resolve_secret_uris", lambda env, home: (env, []))
        key = PoolKey.from_register(_register_frame())

        async def spawn_once() -> tuple[Backend, asyncio.Event]:
            await gw._acquire_backend(pool, key, _resolver, admission=admission)
            return spawned[-1]

        async def reap_at_deadline(backend: Backend, exited: asyncio.Event) -> None:
            # The backend's own deadline timer, on a live process still in the handshake.
            backend._init_state = "in_flight"
            backend.shutdown = AsyncMock()  # type: ignore[method-assign]
            await backend._init_deadline(0)
            backend.process.returncode = -9
            exited.set()
            await _settle()

        for _ in range(3):
            await reap_at_deadline(*await spawn_once())
        # The first spawn keeps the configured value (the backend lifts it to the
        # floor); each reap doubles the floor, capped.
        assert deadlines == [10.0, 2 * floor, adm.INIT_DEADLINE_STRETCH_CAP_SECS]

        backend, exited = await spawn_once()
        assert deadlines[-1] == adm.INIT_DEADLINE_STRETCH_CAP_SECS, "never past the cap"
        backend._init_state = "ready"
        backend._init_done_event.set()
        await _settle()
        backend.process.returncode = 0
        exited.set()
        await _settle()
        await spawn_once()
        assert deadlines[-1] == 10.0, "a completed handshake resets the key"

        # A backend that died for any other reason does not stretch the deadline.
        other = PoolKey.from_register(_register_frame(server_name="other"))
        assert admission.initialize_timeout_for(other) == 10.0
        await admission.close()

    @pytest.mark.asyncio
    async def test_reaped_keys_that_never_come_back_ready_are_capped(self) -> None:
        """Keys that are reaped and never ready again do not pile up forever.

        Each one is stored as a fixed-size digest, and past the cap the key
        reaped longest ago is forgotten first.
        """
        from kiro_crew.mcp_gateway.backend_handshake import INITIALIZE_DEADLINE_REASON

        admission = _admission(initialize_timeout_secs=10.0)  # flake-ok: only compared
        cap = adm.INIT_DEADLINE_REAP_KEYS_MAX
        never = asyncio.Event()
        keys = [("server-" + "x" * 4096, i) for i in range(cap + 5)]
        for key in keys:
            done = asyncio.Event()
            done.set()
            admission.track_initialize(
                key,
                init_done=done,
                outcome=lambda: ("failed", INITIALIZE_DEADLINE_REASON),
                process_exited=never.wait,
            )
            await _settle()

        assert len(admission._deadline_reaps) == cap
        assert all(len(slot) == 64 for slot in admission._deadline_reaps)
        assert admission.initialize_timeout_for(keys[0]) == 10.0, "oldest forgotten"
        assert admission.initialize_timeout_for(keys[4]) == 10.0
        assert admission.initialize_timeout_for(keys[5]) > 10.0, "newer kept"
        assert admission.initialize_timeout_for(keys[-1]) > 10.0
        await admission.close()


class TestSetSpawnCapacityFrame:
    """The gate's capacity seam over the wire: every value earns an ANSWER."""

    @pytest.mark.parametrize("capacity", [float("inf"), float("-inf"), float("nan")])
    def test_a_non_finite_capacity_is_refused_not_raised(self, capacity: float) -> None:
        """``int(inf)`` raises, and a raise here costs the REPLY, not the gate.

        A raise drops the connection with no reply, so the controller retries the pending
        value forever. ``json.loads`` yields ``inf`` for ``1e400``, as asserted below.
        """
        assert json.loads('{"capacity": 1e400}')["capacity"] == float("inf")
        admission = _admission(capacity=2)
        reply = gw._apply_set_spawn_capacity(
            {"type": "set-spawn-capacity", "capacity": capacity}, admission
        )
        assert reply["type"] == "spawn-capacity-rejected"
        assert admission.gate.capacity == 2, "and the live capacity did not move"

    def test_a_usable_capacity_still_moves_the_gate(self) -> None:
        admission = _admission(capacity=2)
        reply = gw._apply_set_spawn_capacity({"capacity": 3}, admission)
        assert (reply["type"], reply["capacity"]) == ("spawn-capacity", 3)


@pytest.mark.xdist_group("mcp_gateway")
class TestTheRefusalArrivesBeforeTheStubGivesUp:
    """Real endpoint, real ``_handle_connection``, real ``stub`` pre-flight.

    The two sides' budgets are the shipped shape -- one number, used by both --
    and the defect this pins is pure timing, so neither side can be a double: a
    scripted reader has no clock skew, and the stub's own timer starts before the
    frame it is negotiating with has been written.
    """

    @pytest.mark.asyncio
    async def test_a_queue_aware_stub_receives_the_capacity_refusal_not_a_timeout(
        self, peer_ok, monkeypatch, short_sock_dir
    ) -> None:
        # One budget for both sides, exactly as the shipped defaults are one
        # number on each side (600 s); scaled down so the test costs its wait.
        budget_secs = 1.2
        admission = _admission(capacity=1, spawn_queue_wait_secs=budget_secs)
        blocker = await admission.gate.acquire(label="blocker")

        async def acquire(*args: Any, **kwargs: Any) -> Any:
            # A real wait on the deadline the handler computed, against a gate
            # that is full: the only thing under test is which side ends first.
            permit = await admission.gate.acquire(
                label="x", deadline=kwargs["wait_deadline"], on_queued=kwargs["on_queued"]
            )
            permit.release()
            raise AssertionError("unreachable: the gate is blocked")

        monkeypatch.setattr(gw, "_acquire_backend", acquire)
        sock = Path(short_sock_dir) / "gw-budget.sock"
        pool = _fake_pool()

        async def handler(reader: Any, writer: Any) -> None:
            await gw._handle_connection(
                reader, writer, pool, _resolver, sock, None, admission=admission
            )

        transport.prepare_dir(sock)
        server = await transport.serve(sock, handler, limit=1 << 16)
        try:
            reader, writer = await transport.connect(sock, limit=1 << 16)
            writer.write(json.dumps(_register_frame()).encode("utf-8") + b"\n")
            await writer.drain()
            registered = json.loads(
                (await finished(reader.readuntil(b"\n"), "read registered line")).decode()
            )
            assert registered["type"] == "registered"
            assert "spawn_queue" in registered["capabilities"]
            outcome, frame = await asyncio.wait_for(
                stub_mod._ensure_backend_admitted(
                    reader,
                    writer,
                    queue_aware=True,
                    total_budget_secs=budget_secs,
                    # Long enough that only the BUDGETS decide this, never the
                    # silence timer the keepalives renew.
                    silence_secs=30.0,
                ),
                timeout=budget_secs + 10,
            )
            assert outcome != stub_mod._ADMIT_TIMEOUT, (
                "the stub gave up first, so it runs fallback_exec -- the exec a "
                "capacity refusal exists to withhold, charged to nothing"
            )
            assert outcome == stub_mod._ADMIT_REJECTED and frame is not None
            assert frame["class"] == gw.REJECT_CLASS_CAPACITY
            assert "fallback" not in frame and frame["retry_after_secs"] > 0
            writer.close()
        finally:
            server.close()
            blocker.release()
            await admission.close()


@_POSIX_ONLY
@pytest.mark.xdist_group("mcp_gateway")
class TestPrewarmYieldsToALiveStub:
    """A real ``run_gatewayd`` prewarm pass, because the yield lives at its call site.

    The per-key decision and bounded wait are arguments the pass hands to
    ``_acquire_backend``, so seeded hot keys run through a real daemon.
    """

    @pytest.mark.asyncio
    async def test_a_stub_queueing_mid_pass_stands_the_rest_of_it_down(
        self, short_sock_dir, monkeypatch, caplog
    ) -> None:
        """The stated priority is "below every stub", which a once-per-pass check
        cannot deliver: a pass takes as long as its spawns, and the gate admits in
        strict arrival order, so a prewarm that enqueues after the stub arrived is
        served BEFORE it. The check is therefore per key, and the wait it does
        take is bounded -- an unbounded one parks under ``_prewarm_lock``, which
        the credential-rotation re-warm has to take.
        """
        socket_path = Path(short_sock_dir) / "gw-prewarm.sock"
        socket_path.parent.mkdir(parents=True, exist_ok=True)
        now = time.time()
        (Path(short_sock_dir) / "hot-keys.json").write_text(
            json.dumps(
                {
                    "keys": [
                        {"register": _register_frame(server_name=s), "hits": h, "last_seen": now}
                        for s, h in (("hot-one", 9), ("hot-two", 4))
                    ],
                    "totals": {"hits": 3, "misses": 1},
                }
            ),
            encoding="utf-8",
        )
        warmed: list[str] = []
        deadlines: list[Optional[float]] = []
        held: list[adm.Permit] = []
        queued: list[asyncio.Task[adm.Permit]] = []

        async def fake_acquire(pool: Any, pool_key: PoolKey, resolver: Any, **kwargs: Any) -> Any:
            warmed.append(pool_key.server_name)
            deadlines.append(kwargs.get("wait_deadline"))
            admission: adm.Admission = kwargs["admission"]
            if len(warmed) == 1:
                # A live stub arrives WHILE the first key is being warmed: it
                # takes the gate's only slot and one more queues behind it.
                held.append(await admission.gate.acquire(label="live-stub"))
                queued.append(asyncio.create_task(admission.gate.acquire(label="live-stub-2")))
                await async_wait_until(lambda: admission.gate.queued >= 1)
                assert admission.gate.queued == 1
            return _fake_backend(), True

        monkeypatch.setattr(gw, "_acquire_backend", fake_acquire)
        monkeypatch.setattr(gw, "_audit_prewarm_spawn", lambda label: None)
        caplog.set_level("INFO", logger="kiro_crew.mcp_gateway.prewarm")
        stop_event = asyncio.Event()
        daemon = asyncio.create_task(
            gw.run_gatewayd(
                socket_path,
                max_backends=8,
                idle_timeout_secs=300,
                stop_event=stop_event,
                target_resolver=_resolver,
                prewarm_count=2,
                spawn_concurrency=1,
            )
        )
        try:

            def _totals() -> list[str]:
                return [
                    m.group(1)
                    for m in (
                        re.search(r"prewarm: warmed (\d+)/2 backend", r.getMessage())
                        for r in caplog.records
                    )
                    if m
                ]

            await _await_state(lambda: bool(_totals()), "the prewarm pass logged its total")
            totals = _totals()
            assert totals == ["1"], f"the pass warmed {totals} of 2 keys, warmed={warmed}"
            assert warmed == ["hot-one"], "the second key stood down for the queued stub"
            assert deadlines and deadlines[0] is not None, "a prewarm wait must be bounded"
            # `(now + cap) - now'` in floats overshoots the cap by ulps when both
            # readings fall in one coarse-clock tick; the bound is to float slack.
            assert deadlines[0] - time.monotonic() <= gw._PREWARM_SPAWN_WAIT_SECS + 1e-6
        finally:
            stop_event.set()
            await await_until(daemon)
            for permit in held:
                permit.release()
            for task in queued:
                task.cancel()
            await asyncio.gather(*queued, return_exceptions=True)


# start order at the daemon: the gate's own order is pinned in test_mcp_gateway_spawn_order.py


_FG = StartPriority.FOREGROUND
_BG = StartPriority.BACKGROUND


class TestStartPriorityAtTheDaemon:
    @pytest.mark.asyncio
    async def test_positions_follow_the_order_a_free_slot_is_handed_out_in(self) -> None:
        gate = adm.SpawnGate(1)
        held = await gate.acquire(label="held")
        positions: dict[str, int] = {}

        def seen(label: str) -> Callable[[adm.QueuePosition], Awaitable[None]]:
            async def record(position: adm.QueuePosition) -> None:
                positions[label] = position.position

            return record

        background = asyncio.create_task(
            gate.acquire(label="bg", on_queued=seen("bg"), keepalive_secs=0.01)
        )
        await _settle()
        person = asyncio.create_task(
            gate.acquire(label="fg", on_queued=seen("fg"), keepalive_secs=0.01, priority=_FG)
        )
        await _await_state(lambda: {"bg", "fg"} <= positions.keys(), "both waiters reported")
        assert positions == {"fg": 1, "bg": 2}

        held.release()
        (await _within_ceiling(person, "the person's grant")).release()
        (await _within_ceiling(background, "the background grant")).release()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("frame", "priority"),
        [({"start_priority": "fg"}, _FG), ({}, _BG), ({"start_priority": "urgent"}, _BG)],
        ids=["person", "old-stub", "unknown-value"],
    )
    async def test_the_daemon_queues_a_spawn_at_the_priority_its_stub_registered(
        self, peer_ok, monkeypatch, frame: dict[str, Any], priority: StartPriority
    ) -> None:
        acquire = AsyncMock(side_effect=PoolAtCapacity("full"))
        monkeypatch.setattr(gw, "_acquire_backend", acquire)

        await _handle(
            _ScriptedReader(_register_frame(**frame), {"type": "ensure_backend"}),
            _FakeWriter(),
            _fake_pool(),
            _admission(),
        )

        assert acquire.await_args.kwargs["priority"] is priority
