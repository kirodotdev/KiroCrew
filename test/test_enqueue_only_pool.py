"""``EnqueueOnlyThreadPoolExecutor``: a pool whose ``submit`` only enqueues.

The loop's default executor, the off-loop spawn pool and every pool
``kiro_crew.executors`` builds use it, so the loop's calls into them never wait while
some thread starts a pool worker. These tests hold a worker start, or the test's own
work, on an event the test releases, so no sleep stands in for a slow start; a hold
still in place at the bound fails by name.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import gc
import os
import re
import subprocess
import sys
import threading
import types
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Callable

import pytest

from kiro_crew import enqueue_only_pool
from kiro_crew import platform_compat_offloop_spawn as offloop
from kiro_crew.agent_discovery_parts import dir_revision
from kiro_crew.config import loader_snapshots
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.testing.wait import default_timeout, finished, wait_until

#: A lost-run bound only: the tests release what they hold themselves, and a hold
#: still in place at this bound means the code under test waited for it.
_HOLD_BOUND_SECS = 10.0


def _idle_worker_pool(max_workers: int) -> EnqueueOnlyThreadPoolExecutor:
    """A pool whose first worker, started where the pool is built, waits for work."""
    pool = EnqueueOnlyThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="t-enqueue")
    wait_until(lambda: pool._idle_semaphore._value == 1, describe=lambda: "no idle worker")
    return pool


def test_submit_returns_while_the_pool_is_still_starting_its_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    starting = threading.Event()
    release = threading.Event()
    gate = threading.Event()
    real_start = threading.Thread.start

    def held_start(thread: threading.Thread) -> None:
        if thread.name == "t-enqueue_1":
            starting.set()
            assert release.wait(_HOLD_BOUND_SECS), "submit waited for the worker start"
        real_start(thread)

    monkeypatch.setattr(enqueue_only_pool.threading.Thread, "start", held_start)
    pool = _idle_worker_pool(max_workers=2)
    try:
        busy = pool.submit(gate.wait, _HOLD_BOUND_SECS)  # takes the one idle worker
        future = pool.submit(lambda: "ran")
        assert starting.wait(default_timeout())
        # submit returned while the grower is still inside the second worker's start.
        assert not future.done()
        release.set()
        assert future.result(default_timeout()) == "ran"
        gate.set()
        assert busy.result(default_timeout())
    finally:
        release.set()
        gate.set()
        pool.shutdown(wait=True)


@pytest.mark.parametrize("error", [RuntimeError, MemoryError])
def test_a_pool_whose_first_worker_cannot_start_raises_where_it_is_built(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    real_start = threading.Thread.start
    refused: list[str] = []

    def refusing_start(thread: threading.Thread) -> None:
        if thread.name == "t-enqueue_0" and not refused:
            refused.append(thread.name)
            raise error("can't start new thread")
        real_start(thread)

    monkeypatch.setattr(enqueue_only_pool.threading.Thread, "start", refusing_start)
    with pytest.raises(error, match="can't start new thread"):
        EnqueueOnlyThreadPoolExecutor(max_workers=1, thread_name_prefix="t-enqueue")
    # Nothing was left running: the grower starts only after the first worker.
    assert not [t for t in threading.enumerate() if t.name in ("t-enqueue_0", "t-enqueue_grow")]
    pool = EnqueueOnlyThreadPoolExecutor(max_workers=1, thread_name_prefix="t-enqueue")
    try:
        assert pool.submit(int, "2").result(default_timeout()) == 2
    finally:
        pool.shutdown(wait=True)


def test_a_worker_start_refused_while_growing_leaves_the_call_to_the_running_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refused = threading.Event()
    gate = threading.Event()
    real_start = threading.Thread.start

    def refusing_start(thread: threading.Thread) -> None:
        if thread.name == "t-enqueue_1":
            refused.set()
            raise RuntimeError("can't start new thread")
        real_start(thread)

    monkeypatch.setattr(enqueue_only_pool.threading.Thread, "start", refusing_start)
    pool = _idle_worker_pool(max_workers=2)
    try:
        busy = pool.submit(gate.wait, _HOLD_BOUND_SECS)
        queued = pool.submit(int, "3")
        assert refused.wait(default_timeout())
        assert not queued.done()
        gate.set()
        assert busy.result(default_timeout())
        assert queued.result(default_timeout()) == 3
    finally:
        gate.set()
        pool.shutdown(wait=True)
    assert [t.name for t in pool._threads] == ["t-enqueue_0"]


# Each run starts the gateway loop's spawn path; the spawn tests keep them serial.
@pytest.mark.xdist_group(name="spawn_off_loop")
def test_a_spawn_whose_pool_cannot_be_built_raises_the_start_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_start = threading.Thread.start

    def refusing_start(thread: threading.Thread) -> None:
        if thread.name == "t-enqueue-spawn_0":
            raise RuntimeError("can't start new thread")
        real_start(thread)

    built: list[EnqueueOnlyThreadPoolExecutor] = []

    def spawn_executor() -> EnqueueOnlyThreadPoolExecutor:
        # Held here, so a pool that did build is not dropped before its grower runs.
        built.append(
            EnqueueOnlyThreadPoolExecutor(max_workers=1, thread_name_prefix="t-enqueue-spawn")
        )
        return built[-1]

    monkeypatch.setattr(enqueue_only_pool.threading.Thread, "start", refusing_start)
    monkeypatch.setattr(offloop, "spawn_executor", spawn_executor)

    async def body() -> None:
        await finished(asyncio.create_subprocess_exec(sys.executable, "-c", "pass"), "the spawn")

    try:
        with asyncio.Runner(loop_factory=offloop.gateway_loop_factory()) as runner:
            # The start error itself, raised where the pool is built.
            with pytest.raises(RuntimeError, match="^can't start new thread$"):
                runner.run(body())
    finally:
        for pool in built:
            pool.shutdown(wait=True)
    assert built == []


def test_the_pool_runs_at_most_its_cap_and_delivers_every_outcome() -> None:
    pool = EnqueueOnlyThreadPoolExecutor(max_workers=2, thread_name_prefix="t-enqueue")
    gate = threading.Event()
    running = threading.Semaphore(0)

    def blocked(value: int) -> int:
        running.release()
        assert gate.wait(_HOLD_BOUND_SECS), "the test never opened the gate"
        return value

    try:
        futures = [pool.submit(blocked, n) for n in range(3)]
        assert running.acquire(timeout=default_timeout())
        assert running.acquire(timeout=default_timeout())
        assert sum(f.running() for f in futures) == 2
        gate.set()
        assert [f.result(default_timeout()) for f in futures] == [0, 1, 2]
        with pytest.raises(ValueError):
            pool.submit(int, "not a number").result(default_timeout())
    finally:
        gate.set()
        pool.shutdown(wait=True)
    # The waited shutdown joined the grower, so every worker it started is recorded.
    assert sorted(t.name for t in pool._threads) == ["t-enqueue_0", "t-enqueue_1"]


def test_a_worker_counts_as_idle_once_however_many_queued_calls_it_ran() -> None:
    pool = EnqueueOnlyThreadPoolExecutor(max_workers=1, thread_name_prefix="t-enqueue")
    gate = threading.Event()
    try:
        first = pool.submit(gate.wait, _HOLD_BOUND_SECS)
        queued = [pool.submit(int, str(n)) for n in range(2)]
        gate.set()
        assert first.result(default_timeout())
        assert [f.result(default_timeout()) for f in queued] == [0, 1]
        # As the stdlib's worker does, it marks itself idle only on finding the queue
        # empty, so readers can count busy workers as threads minus idle tokens.
        wait_until(lambda: pool._idle_semaphore._value > 0)
        assert pool._idle_semaphore._value == 1
    finally:
        gate.set()
        pool.shutdown(wait=True)


def test_a_call_queued_while_the_worker_turns_idle_leaves_one_token_per_idle_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The worker is held between finding the queue empty and marking itself idle, and a
    # call is queued then. Had that call asked for a new worker and been taken on the
    # worker's own token, the count would stay one above the idle workers, and a later
    # call would take a token no thread backs and wait while the pool is below its cap.
    built = threading.Event()
    pools: list[EnqueueOnlyThreadPoolExecutor] = []
    submitters: list[threading.Thread] = []
    queued: list[Future[int]] = []
    real_work: Callable[..., None] = enqueue_only_pool._work

    class HeldFirstMark:
        def __init__(self, idle: threading.Semaphore) -> None:
            self._idle = idle
            self.marks = 0

        def release(self) -> None:
            if self.marks == 0:
                assert built.wait(_HOLD_BOUND_SECS), "the pool was never built"
                submit = pools[0].submit
                # A submit that nothing holds back lands inside the window; one that
                # waits on the lock this worker holds lands once the mark is made.
                lands_now = not pools[0]._shutdown_lock.locked()
                submitters.append(threading.Thread(target=lambda: queued.append(submit(int, "1"))))
                submitters[0].start()
                if lands_now:
                    submitters[0].join(_HOLD_BOUND_SECS)
            self._idle.release()
            self.marks += 1

    marks: list[HeldFirstMark] = []

    def work(queue: Any, idle: threading.Semaphore, *rest: Any) -> None:
        if threading.current_thread().name != "t-turning-idle_0":
            return real_work(queue, idle, *rest)  # another pool's worker: untouched
        marks.append(HeldFirstMark(idle))
        real_work(queue, marks[-1], *rest)

    monkeypatch.setattr(enqueue_only_pool, "_work", work)
    pool = EnqueueOnlyThreadPoolExecutor(max_workers=1, thread_name_prefix="t-turning-idle")
    pools.append(pool)
    built.set()
    try:
        wait_until(lambda: bool(queued), describe=lambda: "the call was never queued")
        assert queued[0].result(default_timeout()) == 1
        # Marked idle again after that call, the pool's one worker holds one token.
        wait_until(lambda: marks[0].marks == 2, describe=lambda: marks[0].marks)
        assert pool._idle_semaphore._value == 1
    finally:
        built.set()
        for submitter in submitters:
            submitter.join(_HOLD_BOUND_SECS)
        pool.shutdown(wait=True)


def test_shutdown_cancels_queued_work_and_refuses_new_work() -> None:
    pool = EnqueueOnlyThreadPoolExecutor(max_workers=1, thread_name_prefix="t-enqueue")
    entered = threading.Event()
    gate = threading.Event()

    def blocked() -> None:
        entered.set()
        assert gate.wait(_HOLD_BOUND_SECS), "the test never opened the gate"

    running = pool.submit(blocked)
    try:
        assert entered.wait(default_timeout())
        cancelled = pool.submit(int)
        queued = pool.submit(int)
        assert cancelled.cancel()
        pool.shutdown(wait=False, cancel_futures=True)
        assert queued.cancelled()
        with pytest.raises(RuntimeError, match="after shutdown"):
            pool.submit(int)
    finally:
        gate.set()
    pool.shutdown(wait=True)
    assert running.done() and running.exception() is None
    assert not any(t.is_alive() for t in pool._threads)


def test_a_pool_dropped_without_shutdown_stops_its_threads() -> None:
    pool = EnqueueOnlyThreadPoolExecutor(max_workers=1, thread_name_prefix="t-enqueue-dropped")
    assert pool.submit(int, "7").result(default_timeout()) == 7
    threads = [t for t in threading.enumerate() if t.name.startswith("t-enqueue-dropped")]
    assert len(threads) == 2  # the grower and one worker
    del pool
    gc.collect()
    wait_until(
        lambda: not any(t.is_alive() for t in threads),
        describe=lambda: [t.name for t in threads if t.is_alive()],
    )


class _Clock:
    """A monotonic clock the test's own calls move, so no sleep stands in for a wait."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, secs: float, *_args: object) -> None:
        self.now += secs


def _slow_wait_lines(caplog: pytest.LogCaptureFixture, prefix: str) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == enqueue_only_pool.__name__ and f"pool={prefix} " in r.getMessage()
    ]


def _held_by(gate: threading.Event, clock: _Clock, secs: float) -> None:
    assert gate.wait(_HOLD_BOUND_SECS), "the test never opened the gate"
    clock.advance(secs)


def test_a_call_that_waited_for_the_worker_logs_its_wait_and_run(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    clock = _Clock()
    monkeypatch.setattr(enqueue_only_pool, "_monotonic", clock)
    caplog.set_level("WARNING", logger=enqueue_only_pool.__name__)
    pool = EnqueueOnlyThreadPoolExecutor(max_workers=1, thread_name_prefix="t-slow-wait")
    gate = threading.Event()
    try:
        first = pool.submit(_held_by, gate, clock, 2.0)
        second = pool.submit(clock.advance, 2.0, "secret-arg-value")
        gate.set()
        assert [first.result(default_timeout()), second.result(default_timeout())] == [None] * 2
        failing = pool.submit(int, "not a number")
        with pytest.raises(ValueError):
            failing.result(default_timeout())
    finally:
        gate.set()
        pool.shutdown(wait=True)
    lines = _slow_wait_lines(caplog, "t-slow-wait")
    assert lines == [
        f"pool queue wait: pool=t-slow-wait fn={_Clock.__module__}._Clock.advance"
        " wait_ms=2000 run_ms=2000 suppressed=0"
    ]
    assert not any("secret-arg-value" in r.getMessage() for r in caplog.records)


def test_a_to_thread_call_logs_the_function_it_ran(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    clock = _Clock()
    monkeypatch.setattr(enqueue_only_pool, "_monotonic", clock)
    caplog.set_level("WARNING", logger=enqueue_only_pool.__name__)
    pool = EnqueueOnlyThreadPoolExecutor(max_workers=1, thread_name_prefix="t-to-thread")
    gate = threading.Event()

    async def main() -> None:
        loop = asyncio.get_running_loop()
        loop.set_default_executor(pool)
        held = pool.submit(_held_by, gate, clock, 2.0)
        call = asyncio.create_task(asyncio.to_thread(clock.advance, 0.0, "secret-arg-value"))
        loop.call_soon(gate.set)  # after the task's first step has queued its call
        await asyncio.wait_for(call, default_timeout())
        assert await asyncio.wait_for(asyncio.wrap_future(held), default_timeout()) is None

    try:
        asyncio.run(main())
    finally:
        gate.set()
        pool.shutdown(wait=True)
    assert _slow_wait_lines(caplog, "t-to-thread") == [
        f"pool queue wait: pool=t-to-thread fn={_Clock.__module__}._Clock.advance"
        " wait_ms=2000 run_ms=0 suppressed=0"
    ]


def test_a_call_that_waited_under_a_second_logs_nothing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    clock = _Clock()
    monkeypatch.setattr(enqueue_only_pool, "_monotonic", clock)
    caplog.set_level("WARNING", logger=enqueue_only_pool.__name__)
    pool = EnqueueOnlyThreadPoolExecutor(max_workers=1, thread_name_prefix="t-short-wait")
    gate = threading.Event()
    try:
        held = pool.submit(_held_by, gate, clock, 0.999)
        queued = pool.submit(int, "4")
        gate.set()
        assert held.result(default_timeout()) is None
        assert queued.result(default_timeout()) == 4
    finally:
        gate.set()
        pool.shutdown(wait=True)
    assert _slow_wait_lines(caplog, "t-short-wait") == []


def test_slow_waits_log_once_a_minute_and_count_the_rest(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    clock = _Clock()
    monkeypatch.setattr(enqueue_only_pool, "_monotonic", clock)
    caplog.set_level("WARNING", logger=enqueue_only_pool.__name__)
    pool = EnqueueOnlyThreadPoolExecutor(max_workers=1, thread_name_prefix="t-many-waits")
    gate = threading.Event()
    later = threading.Event()
    try:
        held = pool.submit(_held_by, gate, clock, 2.0)
        queued = [pool.submit(int, str(n)) for n in range(10)]
        gate.set()
        assert [f.result(default_timeout()) for f in queued] == list(range(10))
        held_again = pool.submit(_held_by, later, clock, 61.0)
        last = pool.submit(int, "10")
        later.set()
        assert last.result(default_timeout()) == 10
        assert held.result(default_timeout()) is None
        assert held_again.result(default_timeout()) is None
    finally:
        gate.set()
        later.set()
        pool.shutdown(wait=True)
    lines = _slow_wait_lines(caplog, "t-many-waits")
    assert len(lines) == 2, lines
    assert lines[0].endswith("wait_ms=2000 run_ms=0 suppressed=0")
    assert "fn=builtins.int " in lines[1] and lines[1].endswith("suppressed=9")


def test_two_holders_that_stop_at_one_line_are_told_apart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    entered = threading.Semaphore(0)
    release = threading.Event()
    bound = default_timeout()  # read here: its own frame is a Kiro Crew one
    real_scandir = os.scandir

    def held_scandir(*args: Any) -> Any:
        if threading.current_thread().name.startswith("t-holders"):
            entered.release()
            assert release.wait(bound), "the test did not release the walk"
        return real_scandir(*args)

    monkeypatch.setattr(os, "scandir", held_scandir)
    with EnqueueOnlyThreadPoolExecutor(max_workers=2, thread_name_prefix="t-holders") as pool:
        try:
            pool.submit(dir_revision.agents_dir_revision, tmp_path)
            pool.submit(loader_snapshots.refresh_materialized_agents)
            for _ in range(2):
                assert entered.acquire(timeout=default_timeout())
            said = pool.describe_running()
        finally:
            release.set()
    assert str(tmp_path) not in said
    entries = said.split(": ", 1)[1].split("; ")
    where = {}
    for entry in entries:
        found = re.fullmatch(r"1x (\S+) at (.+) \(\d+s\)", entry)
        assert found, entry
        where[found[1].rpartition(".")[2]] = found[2].split(" > ")
    assert set(where) == {"agents_dir_revision", "refresh_materialized_agents"}, said
    walk, refresh = where["agents_dir_revision"], where["refresh_materialized_agents"]
    assert walk[-1] == refresh[-1], "both stop at one line"
    assert re.fullmatch(
        r"agent_discovery_parts/spec_snapshot\.py:\d+ _iter_spec_entries", walk[-1]
    ), said
    assert re.fullmatch(
        r"agent_discovery_parts/dir_revision\.py:\d+ agents_dir_revision", walk[0]
    ), said
    assert len(walk) == 2 and len(refresh) == 4, "the innermost four, outermost first"
    assert walk != refresh


def test_one_route_held_at_two_lines_is_one_entry_with_the_longest_ones_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _Clock()
    monkeypatch.setattr(enqueue_only_pool, "_monotonic", clock)
    # Count this test's own frames as Kiro Crew's.
    monkeypatch.setattr(enqueue_only_pool, "_PACKAGE_DIR", os.path.dirname(__file__) + os.sep)
    entered = threading.Semaphore(0)
    release = threading.Event()

    def hold() -> None:
        entered.release()
        assert release.wait(default_timeout()), "the test did not release the route"

    def route(first: bool) -> None:
        if first:
            hold()
        else:
            hold()

    with EnqueueOnlyThreadPoolExecutor(max_workers=2, thread_name_prefix="t-route") as pool:
        try:
            for first in (True, False):
                pool.submit(route, first)
                assert entered.acquire(timeout=default_timeout())
                clock.advance(5.0)
            said = pool.describe_running()
        finally:
            release.set()
    first_hold = route.__code__.co_firstlineno + 2
    found = re.fullmatch(
        r"2 of 2 workers busy, 0 calls queued: 2x \S+\.route at "
        r"test_enqueue_only_pool\.py:(\d+) route > test_enqueue_only_pool\.py:\d+ hold \(10s\)",
        said,
    )
    assert found, said
    assert int(found[1]) == first_hold


@pytest.mark.parametrize("changes", ["before the capture", "after the capture"])
def test_a_worker_that_changes_calls_while_read_is_not_given_the_other_calls_lines(
    monkeypatch: pytest.MonkeyPatch, changes: str
) -> None:
    clock = _Clock()
    monkeypatch.setattr(enqueue_only_pool, "_monotonic", clock)
    # Count this test's own frames as Kiro Crew's.
    monkeypatch.setattr(enqueue_only_pool, "_PACKAGE_DIR", os.path.dirname(__file__) + os.sep)
    first_entered, first_release = threading.Event(), threading.Event()
    second_entered, second_release = threading.Event(), threading.Event()

    def first() -> None:
        first_entered.set()
        assert first_release.wait(default_timeout()), "the test did not release the first call"

    def second() -> None:
        second_entered.set()
        assert second_release.wait(default_timeout()), "the test did not release the second call"

    def change_calls() -> None:
        clock.advance(5.0)
        first_release.set()
        assert second_entered.wait(default_timeout()), "the worker did not take the second call"

    def current_frames() -> dict[int, types.FrameType]:
        if changes == "before the capture":
            change_calls()
        frames = sys._current_frames()
        if changes == "after the capture":
            change_calls()
        return frames

    # The module's own ``sys`` binding, which only ``describe_running`` reads.
    monkeypatch.setattr(
        enqueue_only_pool, "sys", types.SimpleNamespace(_current_frames=current_frames)
    )
    with EnqueueOnlyThreadPoolExecutor(max_workers=1, thread_name_prefix="t-changes") as pool:
        try:
            pool.submit(first)
            assert first_entered.wait(default_timeout())
            pool.submit(second)
            said = pool.describe_running()
        finally:
            first_release.set()
            second_release.set()
    name = f"{__name__}.{first.__qualname__}"
    assert said == f"1 of 1 workers busy, 0 calls queued: 1x {name} at ? (5s)"


def test_the_logged_name_comes_from_attributes_never_from_repr() -> None:
    class Loud:
        def __repr__(self) -> str:
            raise AssertionError("repr ran")

        def __call__(self) -> None:
            return None

    name = enqueue_only_pool._callable_name
    assert name(functools.partial(int, "secret")) == "builtins.int"
    assert name(functools.partial(contextvars.copy_context().run, int, "4")) == "builtins.int"
    assert name(_Clock().advance) == f"{_Clock.__module__}._Clock.advance"
    assert name(Loud()).endswith("Loud")
    assert name([].append) == "builtins.list.append"


#: One child for every exit case, so this module starts one interpreter: several cold
#: starts at once on parallel workers can stall a whole shard. At a normal exit it
#: leaves three pools with work: a running call and a call queued behind it; a running
#: call on a pool already shut down without ``wait`` and dropped; and a call that never
#: returns on a pool built with ``join_at_exit=False``. Each joined call waits until the
#: exit hook shuts the pools down, so a pool whose work is not joined at exit prints
#: nothing, whatever the timing. A non-daemon thread then submits while the hook runs,
#: to a new pool and to the unjoined one: both are refused, as the stdlib refuses one
#: after interpreter shutdown, rather than left to a worker no one joins. The
#: interpreter still exits, because nothing waits for the unjoined pool's call.
_EXIT_CHILD = f"""
import os
import threading
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor as Pool

BOUND = {_HOLD_BOUND_SECS!r}
exiting = threading.Event()
body_done = False
real_shutdown = Pool.shutdown


def shutdown(self, wait=True, *, cancel_futures=False):
    if body_done:
        exiting.set()
    real_shutdown(self, wait, cancel_futures=cancel_futures)


Pool.shutdown = shutdown


def emit(line):
    # One write(2) per line: print() writes the text and its newline separately, so
    # two workers released by the same exit hook can interleave into "runningdropped".
    os.write(1, (str(line) + "\\n").encode())


def run_at_exit(entered, line):
    entered.set()
    if exiting.wait(BOUND):
        emit(line)


def held_for_good(entered):
    entered.set()
    threading.Event().wait()  # never set: a call that never returns


running = Pool(max_workers=1, thread_name_prefix="t-running")
entered = threading.Event()
running.submit(run_at_exit, entered, "running")
assert entered.wait(BOUND)
running.submit(emit, "queued")

dropped = Pool(max_workers=1, thread_name_prefix="t-dropped")
entered = threading.Event()
dropped.submit(run_at_exit, entered, "dropped")
assert entered.wait(BOUND)
dropped.shutdown(wait=False)
del dropped

unjoined = Pool(max_workers=1, thread_name_prefix="t-unjoined", join_at_exit=False)
entered = threading.Event()
unjoined.submit(held_for_good, entered)
assert entered.wait(BOUND)


def refused_as(line, submit):
    try:
        submit(emit, "late")
    except RuntimeError as exc:
        emit(line if "cannot schedule new futures" in str(exc) else exc)


def late_submit():
    if exiting.wait(BOUND):
        refused_as("refused", Pool(max_workers=1, thread_name_prefix="t-late").submit)
        refused_as("unjoined-refused", unjoined.submit)


threading.Thread(target=late_submit).start()  # joined after the exit hooks
body_done = True
"""


def test_a_normal_exit_finishes_running_and_queued_work_and_refuses_new_work() -> None:
    try:
        done = subprocess.run(
            [sys.executable, "-c", _EXIT_CHILD],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
    except subprocess.TimeoutExpired as exc:
        pytest.fail(f"the exit waited for work it must not join: {exc.stdout!r}")
    assert done.returncode == 0, done.stderr
    assert sorted(done.stdout.split()) == [
        "dropped",
        "queued",
        "refused",
        "running",
        "unjoined-refused",
    ], (done.stdout, done.stderr)
