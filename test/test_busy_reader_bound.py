"""A shared engine too busy to read stdin is not declared dead while it still works.

A KAS engine starting dozens of sessions at once reads no stdin for tens of seconds.
The plain no-progress bound took that for a gone reader and ended every session on
it. A writer may pass ``busy``: a flat window then continues while the reader's
process used CPU, up to ``_BUSY_READER_BOUND_SECS``.
"""

from __future__ import annotations

import asyncio
import inspect
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp import client as acp_client
from kiro_crew.acp import transport_framing as tf
from kiro_crew.testing.wait import await_until

#: The busy bound lives with the probe, in the fabric module.
_BUSY_CAP = "kiro_crew.acp.fabric_runtime_wire._BUSY_READER_BOUND_SECS"

_BOUND = 0.02


@pytest.fixture(autouse=True)
def _selector_loop(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the selector-loop reading, so each test means the same thing on the Windows
    shards. Their real test loop is the proactor, whose level is never progress, so
    ``await_under_no_progress_bound`` waits out its elapsed-only window there and never
    asks ``busy`` at all."""
    _floor_monkeypatch.setattr(acp_client, "_is_proactor_loop", lambda _loop: False)


def _answers(*values: bool):
    """An async ``busy`` probe answering *values* in turn, then the last one."""
    seq = list(values)

    async def busy() -> bool:
        return seq.pop(0) if len(seq) > 1 else seq[0]

    return busy


def _flat_stdin(*, drain_after: int | None) -> MagicMock:
    stdin = MagicMock()
    polls = {"n": 0}
    gate = asyncio.Event()

    def size() -> int:
        polls["n"] += 1
        if drain_after is not None and polls["n"] > drain_after:
            gate.set()
        return 3_000_000

    async def drain() -> None:
        await gate.wait()

    stdin.transport = MagicMock()
    stdin.transport.get_write_buffer_size = MagicMock(side_effect=size)
    stdin.drain = AsyncMock(side_effect=drain)
    stdin.polls = polls
    return stdin


@pytest.mark.asyncio
async def test_a_busy_reader_keeps_the_wait_alive_until_it_reads():
    stdin = _flat_stdin(drain_after=4)
    ok = await await_until(
        asyncio.ensure_future(
            tf.await_under_no_progress_bound(
                stdin.drain(), stdin, bound_secs=_BOUND, busy=_answers(True)
            )
        ),
        what="the busy wait to resolve",
    )
    assert ok is True


@pytest.mark.asyncio
async def test_a_reader_that_stopped_working_is_still_gone():
    stdin = _flat_stdin(drain_after=None)
    ok = await await_until(
        asyncio.ensure_future(
            tf.await_under_no_progress_bound(
                stdin.drain(), stdin, bound_secs=_BOUND, busy=_answers(True, True, False)
            )
        ),
        what="the busy wait to resolve",
    )
    assert ok is False
    assert stdin.polls["n"] == 4  # baseline + three flat windows


@pytest.mark.asyncio
async def test_busy_forever_is_still_bounded(monkeypatch):
    monkeypatch.setattr(_BUSY_CAP, _BOUND * 3)  # flake-ok: a cap, not a wait
    stdin = _flat_stdin(drain_after=None)
    ok = await await_until(
        asyncio.ensure_future(
            tf.await_under_no_progress_bound(
                stdin.drain(), stdin, bound_secs=_BOUND, busy=_answers(True)
            )
        ),
        what="the busy wait to resolve",
    )
    assert ok is False


@pytest.mark.asyncio
async def test_with_no_probe_a_flat_window_is_a_stall_as_before():
    stdin = _flat_stdin(drain_after=None)
    ok = await await_until(
        asyncio.ensure_future(
            tf.await_under_no_progress_bound(stdin.drain(), stdin, bound_secs=_BOUND)
        ),
        what="the wait to resolve",
    )
    assert ok is False and stdin.polls["n"] == 2


async def _ask(busy) -> bool:
    answer = busy()
    return await answer if inspect.isawaitable(answer) else answer


def _runtime(pid: int = 4242) -> MagicMock:
    runtime = MagicMock()
    runtime._process.pid = pid
    runtime._tree_cpu_sample = None
    runtime._tree_cpu_walk = None
    runtime._tree_cpu_seq = 0
    return runtime


@pytest.mark.asyncio
async def test_the_runtime_probe_reads_the_tree_cpu_only_once_a_window_is_flat(monkeypatch):
    from kiro_crew.acp import fabric_runtime_wire as runtime_wire

    reads: list[int] = []
    samples = iter([100, 200, 200])

    def tree_cpu(_pid):
        reads.append(1)
        return next(samples)

    monkeypatch.setattr(runtime_wire, "_tree_cpu", tree_cpu)
    monkeypatch.setattr(runtime_wire, "_TREE_CPU_SAMPLE_SECS", 0.0)  # flake-ok: no reuse
    busy = runtime_wire._reader_busy_probe(_runtime())
    assert busy is not None and reads == []  # a write that never stalls reads nothing
    assert await _ask(busy) is True  # baseline
    assert await _ask(busy) is True and await _ask(busy) is False


@pytest.mark.asyncio
async def test_the_tree_walk_runs_off_the_event_loop(monkeypatch):

    from kiro_crew.acp import fabric_runtime_wire as runtime_wire

    loop_thread = threading.get_ident()
    seen: list[int] = []

    def tree_cpu(_pid):
        seen.append(threading.get_ident())
        return 100

    monkeypatch.setattr(runtime_wire, "_tree_cpu", tree_cpu)
    busy = runtime_wire._reader_busy_probe(_runtime())
    assert busy is not None
    assert await _ask(busy) is True
    assert seen and loop_thread not in seen


@pytest.mark.asyncio
async def test_writers_on_one_runtime_share_one_tree_reading_per_window(monkeypatch):
    from kiro_crew.acp import fabric_runtime_wire as runtime_wire

    reads: list[int] = []
    clock = [1000.0]

    def tree_cpu(_pid):
        reads.append(1)
        return 100 * len(reads)

    monkeypatch.setattr(runtime_wire, "_tree_cpu", tree_cpu)
    monkeypatch.setattr(runtime_wire, "_now", lambda: clock[0])
    runtime = _runtime()
    waiters = [runtime_wire._reader_busy_probe(runtime) for _ in range(50)]
    assert all([await _ask(w) for w in waiters])  # every baseline, one reading
    assert len(reads) == 1
    clock[0] += runtime_wire._TREE_CPU_SAMPLE_SECS
    assert all([await _ask(w) for w in waiters])  # the tree moved since each baseline
    assert len(reads) == 2
    clock[0] += runtime_wire._TREE_CPU_SAMPLE_SECS
    monkeypatch.setattr(runtime_wire, "_tree_cpu", lambda _pid: 200)
    assert not any([await _ask(w) for w in waiters])  # flat since the last reading: gone


@pytest.mark.asyncio
async def test_writers_waiting_on_a_slow_walk_hold_no_thread_and_walk_once(monkeypatch):
    """1 conductor and 1000 workers: on a stalled engine every waiting writer walked
    the whole tree in a default-pool thread of its own, 13-23 of the 32 at once, and every route's
    ``to_thread`` queued behind them. One walk at a time; the rest await it."""

    from kiro_crew.acp import fabric_runtime_wire as runtime_wire

    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    walks: list[int] = []
    lock = threading.Lock()

    def tree_cpu(_pid):
        with lock:
            walks.append(1)
        loop.call_soon_threadsafe(started.set)
        assert release.wait(10), "the test never released the walk"
        return 100

    monkeypatch.setattr(runtime_wire, "_tree_cpu", tree_cpu)
    monkeypatch.setattr(_BUSY_CAP, 30.0)  # flake-ok: a cap, not a wait
    runtime = _runtime()
    asked = asyncio.Event()
    asks = [0]

    def counted(probe):
        async def busy() -> bool:
            asks[0] += 1
            if asks[0] == 24:
                asked.set()
            return await probe()

        return busy

    writers = []
    for _ in range(24):
        stdin = _flat_stdin(drain_after=None)
        probe = runtime_wire._reader_busy_probe(runtime)
        assert probe is not None
        writers.append(
            asyncio.ensure_future(
                tf.await_under_no_progress_bound(
                    stdin.drain(), stdin, bound_secs=_BOUND, busy=counted(probe)
                )
            )
        )
    await await_until(started, what="the first walk")
    await await_until(asked, what="every writer at the probe")
    in_walk = len(walks)
    release.set()
    for w in writers:
        w.cancel()
    await asyncio.gather(*writers, return_exceptions=True)
    assert in_walk == 1, f"{in_walk} writers walked the tree at once"


@pytest.mark.asyncio
async def test_a_slow_walk_is_fresh_from_when_it_started(monkeypatch):
    """A reading is fresh from when its walk started reading the tree: a walk longer
    than the reuse window does not serve the writer that asks after it ends."""
    from kiro_crew.acp import fabric_runtime_wire as runtime_wire

    clock = [1000.0]
    walks: list[int] = []

    def tree_cpu(_pid):
        walks.append(1)
        clock[0] += 3.0  # the walk itself takes three reuse windows
        return 100

    monkeypatch.setattr(runtime_wire, "_tree_cpu", tree_cpu)
    monkeypatch.setattr(runtime_wire, "_now", lambda: clock[0])
    runtime = _runtime()
    first = runtime_wire._reader_busy_probe(runtime)
    second = runtime_wire._reader_busy_probe(runtime)
    assert first is not None and second is not None
    assert await _ask(first) is True
    assert await _ask(second) is True
    assert len(walks) == 2


@pytest.mark.asyncio
async def test_a_writer_is_never_answered_with_its_own_baseline(monkeypatch):
    """Inside the reuse window a writer asking again gets a NEW walk, so a moving tree
    is never read as flat against the reading it already holds."""
    from kiro_crew.acp import fabric_runtime_wire as runtime_wire

    clock = [1000.0]
    walks: list[int] = []

    def tree_cpu(_pid):
        walks.append(1)
        return 100 * len(walks)

    monkeypatch.setattr(runtime_wire, "_tree_cpu", tree_cpu)
    monkeypatch.setattr(runtime_wire, "_now", lambda: clock[0])
    busy = runtime_wire._reader_busy_probe(_runtime())
    assert busy is not None
    assert await _ask(busy) is True
    assert await _ask(busy) is True  # same instant: a second walk, which moved
    assert len(walks) == 2


def _moving(t: float) -> int:
    """A tree that gains one tick every 2 s: it is moving."""
    return int(t // 2)


@pytest.mark.asyncio
async def test_a_kept_reading_too_close_to_the_baseline_never_reads_a_moving_tree_flat(
    monkeypatch,
):
    """The review's first sequence: A's baseline at t=0, B's walk reads at t=1.1 and
    ends at t=4.6, A asks at t=5.1. A reading started at t=1.1 is too close to A's
    baseline to show the movement A's own reading at t=5.1 would show."""
    from kiro_crew.acp import fabric_runtime_wire as runtime_wire

    clock = [0.0]
    durations = iter([0.1, 3.5, 0.1])

    def tree_cpu(_pid):
        value = _moving(clock[0])  # the root is read when the walk starts
        clock[0] += next(durations)
        return value

    monkeypatch.setattr(runtime_wire, "_tree_cpu", tree_cpu)
    monkeypatch.setattr(runtime_wire, "_now", lambda: clock[0])
    runtime = _runtime()
    a = runtime_wire._reader_busy_probe(runtime)
    b = runtime_wire._reader_busy_probe(runtime)
    assert a is not None and b is not None
    assert await a() is True  # baseline 0 at t=0
    clock[0] = 1.1
    assert await b() is True  # a walk from t=1.1 to t=4.6
    clock[0] = 5.1
    assert await a() is True, "a moving engine read as not busy"


@pytest.mark.asyncio
async def test_a_running_walk_started_too_early_is_waited_for_not_joined(monkeypatch):
    """The review's second sequence: B's walk read the root at t=1.1 and is still
    running when A asks at t=5.1. A waits for it on the loop and reads again."""
    from kiro_crew.acp import fabric_runtime_wire as runtime_wire

    loop = asyncio.get_running_loop()
    clock = [0.0]
    read = asyncio.Event()
    hold = threading.Event()
    calls = [0]
    running = [0, 0]  # now, most at once
    count_lock = threading.Lock()

    def tree_cpu(_pid):
        with count_lock:
            calls[0] += 1
            call = calls[0]
            running[0] += 1
            running[1] = max(running)
        value = _moving(clock[0])
        if call == 2:
            loop.call_soon_threadsafe(read.set)  # B's walk has read the root at t=1.1
            # and is still running when A asks
            assert hold.wait(10), "the test never released B's walk"
        with count_lock:
            running[0] -= 1
        return value

    monkeypatch.setattr(runtime_wire, "_tree_cpu", tree_cpu)
    monkeypatch.setattr(runtime_wire, "_now", lambda: clock[0])
    runtime = _runtime()
    a = runtime_wire._reader_busy_probe(runtime)
    b = runtime_wire._reader_busy_probe(runtime)
    assert a is not None and b is not None
    assert await a() is True  # baseline 0 at t=0
    clock[0] = 1.1
    b_task = asyncio.ensure_future(b())
    await await_until(read, what="B's walk reading the root")
    clock[0] = 5.1
    a_task = asyncio.ensure_future(a())
    # asyncio runs a new task's first step on the next loop turn, so A has met the
    # running walk by the time this returns.
    await asyncio.sleep(0)  # flake-ok: one loop turn, not a wait for time
    assert calls[0] == 2  # A started no walk beside B's
    hold.set()
    assert await await_until(a_task, what="A's answer") is True
    assert calls[0] == 3  # A read again, after B's walk
    assert running[1] == 1  # never two walks at once
    await await_until(b_task, what="B's answer")


@pytest.mark.asyncio
async def test_a_write_that_lands_while_the_probe_reads_is_not_a_stall():
    """The probe answers "not busy", but the write finished while it read."""
    stdin = _flat_stdin(drain_after=None)
    go, landed = asyncio.Event(), asyncio.Event()

    async def write() -> None:
        await go.wait()
        landed.set()

    async def busy() -> bool:
        go.set()
        await landed.wait()
        return False

    ok = await await_until(
        asyncio.ensure_future(
            tf.await_under_no_progress_bound(write(), stdin, bound_secs=_BOUND, busy=busy)
        ),
        what="the bounded write to resolve",
    )
    assert ok is True


@pytest.mark.asyncio
async def test_a_probe_that_never_answers_is_held_to_the_busy_bound(monkeypatch):
    monkeypatch.setattr(_BUSY_CAP, _BOUND * 3)  # flake-ok: a cap, not a wait
    stdin = _flat_stdin(drain_after=None)
    never = asyncio.Event()

    async def busy() -> bool:
        await never.wait()
        return True

    ok = await await_until(
        asyncio.ensure_future(
            tf.await_under_no_progress_bound(stdin.drain(), stdin, bound_secs=_BOUND, busy=busy)
        ),
        what="the bounded write to resolve",
    )
    assert ok is False


@pytest.mark.asyncio
async def test_a_tree_whose_cpu_total_falls_still_reads_busy(monkeypatch):
    """A CPU-heavy child exited between two reads: the engine still moved."""
    from kiro_crew.acp import fabric_runtime_wire as runtime_wire

    samples = iter([1100, 110])
    monkeypatch.setattr(runtime_wire, "_tree_cpu", lambda _pid: next(samples))
    monkeypatch.setattr(runtime_wire, "_TREE_CPU_SAMPLE_SECS", 0.0)  # flake-ok: no reuse
    busy = runtime_wire._reader_busy_probe(_runtime())
    assert busy is not None
    assert await _ask(busy) is True  # baseline
    assert await _ask(busy) is True


@pytest.mark.parametrize("on", ["0", "1"])
def test_the_writes_get_a_busy_probe_only_with_the_fabric_on(monkeypatch, on):
    """Off, both bounded writes keep main's no-progress bound (row 4.82/4.83): a flat
    window is a stall at the window, not after the 120 s busy bound."""
    import sys

    from kiro_crew import acp
    from kiro_crew.acp import runtime_wire

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", on)
    # Both names of the module, so teardown leaves the worker one copy of it.
    monkeypatch.delattr(acp, "fabric_runtime_wire", raising=False)
    monkeypatch.delitem(sys.modules, "kiro_crew.acp.fabric_runtime_wire", raising=False)
    probe = runtime_wire._busy_probe(_runtime())
    if on == "1":
        assert callable(probe)
    else:
        assert probe is None
        assert "kiro_crew.acp.fabric_runtime_wire" not in sys.modules
