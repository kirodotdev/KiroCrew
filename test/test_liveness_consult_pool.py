"""Liveness consults neither starve the subprocess pool nor hold a thread to wait.

1 conductor x 1000 workers: for half an hour every subprocess-pool
worker was in a liveness consult, about half of them only waiting for another
thread's walk of the same runtime's tree, and every claim, spawn and teardown queued
behind them (a person's new chat lost two 5 s claim budgets to it). Consults run on
their own pool now, and a consult that finds the walk it needs running hands its
thread back and waits for that walk on the event loop.
"""

from __future__ import annotations

import asyncio
import json
import signal
import subprocess
import sys
import threading
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp import fabric_liveness_proc, liveness, liveness_proc
from kiro_crew.acp.liveness import (
    VERDICT_DEAD,
    VERDICT_STUCK_INPUT,
    VERDICT_WORKING,
    LivenessOracle,
)
from kiro_crew.acp.liveness_tool_state import ToolCallState
from kiro_crew.acp.session_handle import AcpSessionHandle, WatchdogSettings
from kiro_crew.executors import subprocess_executor
from kiro_crew.testing.wait import async_wait_until, await_until, finished

pytestmark = [
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="walks /proc"),
    pytest.mark.xdist_group("process_pools"),
    # The consults' own pool is Runtime Fabric behaviour; off they run on the
    # subprocess pool, as on main.
    pytest.mark.usefixtures("runtime_fabric_on"),
]

_IDLE_TARGETS = 16
_NEVER = 3600.0

#: The module's one interpreter child (testing-conventions: a real interpreter child is
#: started once per module). It forks the walk targets itself: 16 idle ones and one busy
#: one, each ending by itself after 900 s (past the module's last test), writes their pids as one JSON line, then reaps
#: them; on SIGTERM it kills and reaps what is left.
_TARGETS = """
import json, os, signal, sys, time

def target(busy):
    end = time.time() + 900
    while time.time() < end:
        if not busy:
            time.sleep(end - time.time())
    os._exit(0)

idle = []
for _ in range(%d):
    pid = os.fork()
    if pid == 0:
        target(False)
    idle.append(pid)
busy = os.fork()
if busy == 0:
    target(True)
pids = idle + [busy]

def stop(_signum, _frame):
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

signal.signal(signal.SIGTERM, stop)
part = sys.argv[1] + ".part"
with open(part, "w", encoding="utf-8") as out:
    out.write(json.dumps({"idle": idle, "busy": busy}))
os.replace(part, sys.argv[1])
for _ in pids:
    os.wait()
""" % _IDLE_TARGETS


@pytest.fixture(scope="module")
def walk_targets(tmp_path_factory):
    """The pids the tests' consults walk: ``{"idle": [16 pids], "busy": pid}``."""
    from kiro_crew import platform_compat
    from kiro_crew.testing.wait import default_timeout, wait_until

    pid_file = tmp_path_factory.mktemp("walk_targets") / "pids.json"
    proc = subprocess.Popen([sys.executable, "-c", _TARGETS, str(pid_file)], start_new_session=True)
    try:
        wait_until(
            lambda: pid_file.exists() or proc.poll() is not None,
            timeout=default_timeout(),
            describe=lambda: "the walk targets' pid file",
        )
        assert pid_file.exists(), f"the target child exited {proc.returncode} before its pids"
        yield json.loads(pid_file.read_text(encoding="utf-8"))
    finally:
        try:
            platform_compat.kill_process_group(proc.pid, signal.SIGTERM)
        except ProcessLookupError:  # every target already ended by itself
            pass
        proc.wait(timeout=default_timeout())  # flake-ok: lost-run ceiling, half the test's timeout


@pytest.fixture(autouse=True)
def _fresh_samples(_floor_monkeypatch):
    _floor_monkeypatch.setattr(fabric_liveness_proc, "_tree_samples", {})
    _floor_monkeypatch.setattr(fabric_liveness_proc, "_tree_walk_locks", {})
    _floor_monkeypatch.setattr(fabric_liveness_proc, "_running_walks", {}, raising=False)


@pytest.fixture
def consults_wait(monkeypatch):
    """A consult's own deadline never passes: the walk it waits for is held by the test."""
    monkeypatch.setattr(liveness, "OFFLOADED_CONSULT_TIMEOUT_SECS", _NEVER)  # flake-ok: not waited


def _handle(pid: int, *, tool: ToolCallState | None = None) -> AcpSessionHandle:
    rt = MagicMock()
    rt._last_activity = time.monotonic()
    rt.pid = pid
    rt.is_alive = MagicMock(return_value=True)
    rt.send_notification = AsyncMock()
    handle = AcpSessionHandle("sA", asyncio.Queue(), rt, watchdog=WatchdogSettings())
    handle._oracle = LivenessOracle(sample_min_secs=0.0)
    handle._inflight_tool = tool
    return handle


def _threads_in(function_name: str) -> int:
    frames = sys._current_frames()
    count = 0
    for frame in frames.values():
        while frame is not None:
            if frame.f_code.co_name == function_name:
                count += 1
                break
            frame = frame.f_back
    return count


@pytest.mark.asyncio
async def test_consults_leave_the_subprocess_pool_to_claims_spawns_and_teardowns(
    monkeypatch, walk_targets, consults_wait
):
    """The bar: a claim, a spawn and a teardown each get a subprocess-pool thread and
    finish while sixteen consults are still stuck in their walks."""
    loop = asyncio.get_running_loop()
    release = threading.Event()
    eight_walking = asyncio.Event()
    walking = [0]
    count_lock = threading.Lock()
    real = liveness.iter_descendants

    def held_walk(proc_root, root_pid):
        with count_lock:
            walking[0] += 1
            if walking[0] == 8:  # every worker of an eight-thread pool is walking
                loop.call_soon_threadsafe(eight_walking.set)
        assert release.wait(_NEVER), "release was never set"  # flake-ok: set in a finally
        return real(proc_root, root_pid)

    monkeypatch.setattr(liveness, "iter_descendants", held_walk)
    consults = [
        asyncio.ensure_future(_handle(pid)._consult_oracle_offloaded(model_wait=True))
        for pid in walk_targets["idle"]
    ]
    try:
        await await_until(eight_walking, what="eight consults in their walks")
        jobs = [  # a claim frame, a spawn's tracking, a teardown's child list
            loop.run_in_executor(subprocess_executor(), lambda: None) for _ in range(3)
        ]
        await await_until(
            asyncio.ensure_future(asyncio.gather(*jobs)), what="three subprocess-pool jobs"
        )
        # They ran while every consult was still held in its walk.
        assert not release.is_set() and not any(c.done() for c in consults)
    finally:
        release.set()
        await asyncio.gather(*consults, return_exceptions=True)


@pytest.mark.asyncio
async def test_consults_on_one_runtime_wait_for_its_walk_holding_no_thread(
    monkeypatch, walk_targets, consults_wait
):
    pid = walk_targets["busy"]
    loop = asyncio.get_running_loop()
    release = threading.Event()
    walking = asyncio.Event()
    real = liveness.iter_descendants

    def held_walk(proc_root, root_pid):
        loop.call_soon_threadsafe(walking.set)
        assert release.wait(_NEVER), "release was never set"  # flake-ok: set in a finally
        return real(proc_root, root_pid)

    monkeypatch.setattr(liveness, "iter_descendants", held_walk)
    handles = [_handle(pid) for _ in range(8)]
    entered = asyncio.Event()
    asked = [0]
    asked_lock = threading.Lock()
    for handle in handles:
        check = handle._oracle.check_model_wait

        def counted(runtime_pid, check=check):
            with asked_lock:
                asked[0] += 1
                if asked[0] == len(handles):
                    loop.call_soon_threadsafe(entered.set)
            return check(runtime_pid)

        handle._oracle.check_model_wait = counted  # type: ignore[method-assign]
    consults = [
        asyncio.ensure_future(h._consult_oracle_offloaded(model_wait=True)) for h in handles
    ]
    try:
        await await_until(walking, what="the first walk")
        await await_until(entered, what="every consult at the walk")
        # A consult that found the walk running has left its thread, or is leaving it.
        await async_wait_until(
            lambda: _threads_in("shared_tree_sample") == 1,
            describe=lambda: f"{_threads_in('shared_tree_sample')} threads at the walk",
        )
    finally:
        release.set()
    verdicts = await await_until(asyncio.gather(*consults), what="every consult")
    # Each one took its baseline from the one walk.
    assert {v for v, _ in verdicts} == {liveness.VERDICT_UNKNOWN}
    assert all(e == liveness.EVIDENCE_SAMPLING for _, e in verdicts)


def _cpu_ticks(pid: int) -> int:
    stat = liveness_proc.read_pid_stat("/proc", pid)
    assert stat is not None, f"process {pid} is gone"
    return stat[2]


@pytest.mark.asyncio
async def test_a_full_liveness_pool_makes_a_verdict_late_never_wrong(monkeypatch, walk_targets):
    """Pool held full: a moving tool reads inconclusive while it waits, never DEAD or
    stuck, and WORKING once a worker frees; a flat one is still read flat."""
    from kiro_crew.executors_fabric import liveness_executor

    moving, flat = walk_targets["busy"], walk_targets["idle"][0]
    tool = ToolCallState(title="query", tool_name="query", mcp_server_name="db")
    hold = threading.Event()
    blockers = [liveness_executor().submit(hold.wait, 30) for _ in range(8)]
    monkeypatch.setattr(  # flake-ok: the await gives up; nothing waits on the clock
        liveness, "OFFLOADED_CONSULT_TIMEOUT_SECS", 0.2
    )
    busy_handle, flat_handle = _handle(moving, tool=tool), _handle(flat, tool=tool)
    try:
        while_full = await busy_handle._consult_oracle_offloaded(model_wait=False)
        assert while_full[0] not in (VERDICT_DEAD, VERDICT_STUCK_INPUT, VERDICT_WORKING)
    finally:
        hold.set()
        for blocker in blockers:
            blocker.result(timeout=30)
    monkeypatch.setattr(  # flake-ok: the next ticks wait for their walks
        liveness, "OFFLOADED_CONSULT_TIMEOUT_SECS", _NEVER
    )

    async def settled(handle: AcpSessionHandle, busy: int | None = None) -> tuple[str, str]:
        """The first verdict from a real two-sample delta (the watchdog's next ticks);
        *busy* names a process the kernel charged a CPU tick between the two samples."""
        while True:
            verdict = await handle._consult_oracle_offloaded(model_wait=False)
            if verdict[0] == VERDICT_WORKING or " cpu " in verdict[1]:
                return verdict
            if busy is None:
                await asyncio.sleep(0.05)  # flake-ok: the next tick
            else:
                seen = _cpu_ticks(busy)
                await async_wait_until(lambda: _cpu_ticks(busy) > seen, describe=lambda: seen)

    moved = await finished(settled(busy_handle, moving), "the moving tool's verdict")
    assert moved[0] == VERDICT_WORKING
    still = await finished(settled(flat_handle), "the flat tool's verdict")
    assert still[0] not in (VERDICT_WORKING, VERDICT_DEAD) and "flat" in still[1]


def _waiting_in_sample(thread: threading.Thread) -> bool:
    """Whether *thread* is inside ``shared_tree_sample`` and not walking."""
    frame = sys._current_frames().get(thread.ident or -1)
    names = set()
    while frame is not None:
        names.add(frame.f_code.co_name)
        frame = frame.f_back
    return "shared_tree_sample" in names and "slow_walk" not in names


def test_a_walk_in_flight_hands_back_only_a_liveness_pool_thread():
    from kiro_crew.executors_fabric import LIVENESS_THREAD_PREFIX

    release = threading.Event()
    walking = threading.Event()
    walking_again = threading.Event()
    clock = lambda: 500.0  # noqa: E731 - one instant: freshness is not under test here

    def slow_walk():
        if walking.is_set():
            walking_again.set()
        walking.set()
        assert release.wait(30), "release was never set"
        return (1, True, 1)

    walker = threading.Thread(
        target=fabric_liveness_proc.shared_tree_sample,
        args=("/proc", 4242, slow_walk),
        kwargs={"now": clock},
    )
    walker.start()
    assert walking.wait(30)
    outcome: list[object] = []

    def ask() -> None:
        try:
            outcome.append(
                fabric_liveness_proc.shared_tree_sample("/proc", 4242, slow_walk, now=clock)
            )
        except fabric_liveness_proc.WalkInFlight as exc:
            outcome.append(exc)

    pool_thread = threading.Thread(target=ask, name=f"{LIVENESS_THREAD_PREFIX}_9")
    pool_thread.start()
    pool_thread.join(30)
    assert isinstance(outcome[0], fabric_liveness_proc.WalkInFlight)
    ended: list[int] = []
    outcome[0].done.add_callback(lambda: ended.append(1))  # type: ignore[attr-defined]
    other = threading.Thread(target=ask, name="mc-subproc_9")
    other.start()
    # Any other caller still waits for the walk inside shared_tree_sample, as before.
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not _waiting_in_sample(other):
        time.sleep(0.01)  # flake-ok: a bounded poll on the thread table
    assert _waiting_in_sample(other) and not walking_again.is_set()
    release.set()
    walker.join(30)
    other.join(30)
    # The waiting caller is answered by the walk it waited for, not by a walk of its own.
    assert ended == [1]
    assert not isinstance(outcome[1], fabric_liveness_proc.WalkInFlight)
    assert outcome[1][1] == (1, True, 1)  # type: ignore[index]
    assert not walking_again.is_set()
