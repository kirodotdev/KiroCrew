"""One walk of a runtime's subtree answers every oracle that asks within the share window.

A shared runtime hosts many sessions; each session's tool check walked the same
subtree, and at 4 conductors x 1000 workers those walks held every subprocess-pool
worker. The counters are shared for ``TREE_SAMPLE_SHARE_SECS``; each oracle
still judges movement against its own baseline.
"""

from __future__ import annotations

import os
import select
import sys

import pytest

from kiro_crew.acp import fabric_liveness, fabric_liveness_proc, liveness, liveness_proc
from kiro_crew.testing.wait import default_timeout, wait_until

#: Shared readings exist only with the runtime fabric on.
pytestmark = [
    pytest.mark.usefixtures("runtime_fabric_on"),
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc walk"),
    pytest.mark.xdist_group("liveness_shared_tree_sample"),  # one busy target for the module
]

#: Forks one process that never stops computing and one that waits for a signal, prints
#: their pids, and ends both when its stdin closes, which this worker's end does too.
_TARGETS = """
import os, signal, sys
parent = os.getpid()
busy = os.fork()
if busy == 0:
    while os.getppid() == parent:
        pass
    os._exit(0)
idle = os.fork()
if idle == 0:
    signal.alarm(900)
    while True:
        signal.pause()
print(busy, idle, flush=True)
sys.stdin.read()
for pid in (busy, idle):
    os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)
"""


@pytest.fixture
def share_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The shared sampler's clock, frozen: a slow worker never ages a sample."""
    clock = [1000.0]
    real = fabric_liveness_proc.shared_tree_sample

    def on_clock(*args: object, **kwargs: object) -> object:
        return real(*args, now=lambda: clock[0], **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(fabric_liveness, "shared_tree_sample", on_clock)
    return clock


@pytest.fixture
def walks(monkeypatch: pytest.MonkeyPatch, share_clock: list[float]) -> list[int]:
    seen: list[int] = []
    real = liveness.iter_descendants

    def counting(proc_root: str, pid: int) -> list[int]:
        seen.append(pid)
        return real(proc_root, pid)

    monkeypatch.setattr(liveness, "iter_descendants", counting)
    monkeypatch.setattr(fabric_liveness_proc, "_tree_samples", {})
    monkeypatch.setattr(fabric_liveness_proc, "_tree_walk_locks", {})
    return seen


def test_many_oracles_on_one_runtime_walk_its_tree_once(walks: list[int]) -> None:
    oracles = [liveness.LivenessOracle() for _ in range(64)]
    for oracle in oracles:
        oracle._tree_movement(os.getpid())
    assert walks == [os.getpid()]


def test_a_sample_older_than_the_window_is_walked_again(
    walks: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fabric_liveness_proc, "TREE_SAMPLE_SHARE_SECS", 0.0)
    for _ in range(3):
        liveness.LivenessOracle()._tree_movement(os.getpid())
    assert len(walks) == 3


def test_an_oracle_on_an_injected_clock_walks_each_time(walks: list[int]) -> None:
    clock = iter(range(100))
    oracle = liveness.LivenessOracle(now=lambda: float(next(clock)))
    oracle._tree_movement(os.getpid())
    oracle._tree_movement(os.getpid())
    assert len(walks) == 2


def _state(pid: int) -> str:
    return (liveness_proc.read_pid_stat("/proc", pid) or ("gone", 0, 0))[0]


@pytest.fixture(scope="module")
def busy_and_idle():
    """A subtree that moves (a CPU loop) and one that does not (parked in ``pause``)."""
    import subprocess

    proc = subprocess.Popen(
        [sys.executable, "-c", _TARGETS], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        ready, _, _ = select.select([proc.stdout], [], [], default_timeout())
        assert ready, "the targets were never started"
        busy, idle = map(int, proc.stdout.readline().split())
        # Asleep in the one wait it has, it runs nothing more: its counters stay put.
        wait_until(lambda: _state(idle) == "S", describe=lambda: _state(idle))
        yield busy, idle
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=default_timeout())  # flake-ok: lost-run ceiling
        finally:
            proc.kill()
            proc.stdout.close()


def _cpu_advanced(pid: int, after: int) -> None:
    """Wait until *pid*'s CPU ticks pass *after*: the next walk must see it."""
    wait_until(lambda: _ticks(pid) > after, describe=lambda: f"{_ticks(pid)} of {after} ticks")


@pytest.mark.parametrize("sample_min_secs", [0.0, 0.5, 1.0, 3.0])
@pytest.mark.parametrize("oracles", [1, 8])
def test_a_moving_subtree_never_reads_flat_against_its_own_sample(
    busy_and_idle, monkeypatch: pytest.MonkeyPatch, sample_min_secs: float, oracles: int
) -> None:
    """An oracle is never answered with the sample it holds as its baseline, so a
    moving subtree reads moved on the next check, early branch included."""
    monkeypatch.setattr(fabric_liveness_proc, "_tree_samples", {})
    monkeypatch.setattr(fabric_liveness_proc, "_tree_walk_locks", {})
    busy, _idle = busy_and_idle
    pool = [liveness.LivenessOracle(sample_min_secs=sample_min_secs) for _ in range(oracles)]
    for oracle in pool:
        oracle._tree_movement(busy)
    for _ in range(3):
        _cpu_advanced(busy, (liveness_proc.read_pid_stat("/proc", busy) or (0, 0, 0))[2])
        for oracle in pool:
            moved, evidence = oracle._tree_movement(busy)
            assert moved, evidence


def test_a_flat_subtree_still_reads_flat_with_sharing_on(busy_and_idle, monkeypatch) -> None:
    """Two keys at once: the moving one never makes the still one look moved."""
    monkeypatch.setattr(fabric_liveness_proc, "_tree_samples", {})
    monkeypatch.setattr(fabric_liveness_proc, "_tree_walk_locks", {})
    busy, idle = busy_and_idle
    pool = [liveness.LivenessOracle(sample_min_secs=0.0) for _ in range(4)]
    for oracle in pool:
        oracle._tree_movement(busy, key_prefix="b")
        oracle._tree_movement(idle, key_prefix="i")
    for oracle in pool:
        moved, evidence = oracle._tree_movement(idle, key_prefix="i")
        assert not moved, evidence


def test_a_walk_that_raises_leaves_no_lock_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fabric_liveness_proc, "_tree_samples", {})
    monkeypatch.setattr(fabric_liveness_proc, "_tree_walk_locks", {})

    def broken() -> tuple[int, bool, int]:
        raise RuntimeError("walk failed")

    with pytest.raises(RuntimeError):
        fabric_liveness_proc.shared_tree_sample("/proc", 4242, broken)
    assert fabric_liveness_proc._tree_walk_locks == {}
    assert fabric_liveness_proc._tree_samples == {}


def _ticks(pid: int) -> int:
    return (liveness_proc.read_pid_stat("/proc", pid) or (0, 0, 0))[2]


@pytest.mark.parametrize("sample_min_secs", [0.5, 3.0])
def test_oracles_checked_faster_than_the_window_never_read_a_moving_subtree_flat(
    busy_and_idle, monkeypatch: pytest.MonkeyPatch, sample_min_secs: float
) -> None:
    """A walk taken just after the baseline, before the counters moved, must not
    answer the other oracles' early checks once the subtree has moved."""
    monkeypatch.setattr(fabric_liveness_proc, "_tree_samples", {})
    monkeypatch.setattr(fabric_liveness_proc, "_tree_walk_locks", {})
    busy, _idle = busy_and_idle
    pool = [liveness.LivenessOracle(sample_min_secs=sample_min_secs) for _ in range(8)]
    for oracle in pool:
        oracle._tree_movement(busy)
    # One early check right after the baseline: it may read flat (nothing moved yet),
    # and on a shared walk it is what the other oracles would be answered with.
    pool[0]._tree_movement(busy)
    _cpu_advanced(busy, _ticks(busy))
    for oracle in pool[1:]:
        moved, evidence = oracle._tree_movement(busy)
        assert moved, evidence


@pytest.mark.parametrize("sample_min_secs", [0.0, 0.05])
def test_oracles_holding_a_baseline_still_share_one_walk(
    walks: list[int], share_clock: list[float], sample_min_secs: float
) -> None:
    """The steady state 4 conductors x 1000 workers need: once every oracle holds a
    baseline, one walk a full sample interval past it answers them all."""
    pool = [liveness.LivenessOracle(sample_min_secs=sample_min_secs) for _ in range(8)]
    for oracle in pool:
        oracle._tree_movement(os.getpid())
    assert len(walks) == 1
    # Past the sample interval, still inside the share window.
    share_clock[0] += sample_min_secs + fabric_liveness_proc.TREE_SAMPLE_SHARE_SECS / 2
    for oracle in pool:
        oracle._tree_movement(os.getpid())
    assert len(walks) == 2


# ── Freshness and distance are counted from when a walk STARTED reading ──

_KEY = ("/proc", 424242)
_LIVENESS_THREAD = "mc-liveness_9"


@pytest.fixture
def fresh_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fabric_liveness_proc, "_tree_samples", {})
    monkeypatch.setattr(fabric_liveness_proc, "_tree_walk_locks", {})
    monkeypatch.setattr(fabric_liveness_proc, "_running_walks", {}, raising=False)


def _held_walk(started, release, value):
    import threading  # noqa: F401 - the events are threading.Event

    def walk():
        started.set()
        assert release.wait(30)
        return value

    return walk


def _walker(clock, started, release, value):
    """A thread that walks _KEY with a walk held until *release*, on *clock*."""
    import threading

    thread = threading.Thread(
        target=fabric_liveness_proc.shared_tree_sample,
        args=(*_KEY, _held_walk(started, release, value)),
        kwargs={"now": lambda: clock[0]},
    )
    thread.start()
    assert started.wait(30)
    return thread


def _on_liveness_thread(fn):
    """Run *fn* on a thread named like a liveness-pool worker; its result or raise."""
    import threading

    out: list[object] = []

    def run() -> None:
        try:
            out.append(fn())
        except fabric_liveness_proc.WalkInFlight as exc:
            out.append(exc)

    thread = threading.Thread(target=run, name=_LIVENESS_THREAD)
    thread.start()
    thread.join(30)
    assert not thread.is_alive()
    return out[0]


def test_a_long_walk_that_ended_after_the_baseline_but_started_too_close_is_not_reused(
    fresh_store: None,
) -> None:
    """Site 3. The baseline started at 90 (sample interval 3, so newer_than 93). A walk
    that started at 92 and ended at 95 is not a reading 3 s after the baseline, though
    it ended after 93: the caller at 95.2 walks for itself."""
    import threading

    clock = [92.0]

    def long_walk():
        clock[0] = 95.0  # the walk takes 3 s
        return (1, True, 1)

    stamp, _ = fabric_liveness_proc.shared_tree_sample(*_KEY, long_walk, now=lambda: clock[0])
    assert stamp == 92.0  # stamped with when the walk started reading
    clock[0] = 95.2
    walked = threading.Event()

    def own_walk():
        walked.set()
        return (2, True, 2)

    stamp, sample = fabric_liveness_proc.shared_tree_sample(
        *_KEY, own_walk, newer_than=93.0, now=lambda: clock[0]
    )
    assert walked.is_set() and (stamp, sample) == (95.2, (2, True, 2))


def test_a_running_walk_that_started_too_early_is_waited_for_not_joined(
    fresh_store: None,
) -> None:
    """Site 2 on the liveness side: a consult whose newer_than is 93 meets a walk that
    started at 92. It is told to wait for it, not to take its sample."""
    import threading

    clock = [92.0]
    started, release = threading.Event(), threading.Event()
    walker = _walker(clock, started, release, (1, True, 1))
    clock[0] = 96.0
    answer = _on_liveness_thread(
        lambda: fabric_liveness_proc.shared_tree_sample(
            *_KEY, lambda: (2, True, 2), newer_than=93.0, now=lambda: clock[0]
        )
    )
    release.set()
    walker.join(30)
    assert isinstance(answer, fabric_liveness_proc.WalkInFlight) and answer.joinable is False
    # Its rerun, holding no waited walk, does not take the too-early sample.
    rerun = _on_liveness_thread(
        lambda: fabric_liveness_proc.shared_tree_sample(
            *_KEY, lambda: (2, True, 2), newer_than=93.0, now=lambda: clock[0]
        )
    )
    assert rerun == (96.0, (2, True, 2))


def test_a_rerun_takes_the_walk_it_waited_for_however_long_it_queued(
    fresh_store: None,
) -> None:
    """A deferral sequence: walk 1 started at 100 for a consult whose
    newer_than is 93; the rerun queued 1.5 s and another consult started walk 2 in the
    meantime. The rerun takes walk 1's sample, which fits newer_than, and does not
    defer again."""
    import threading

    clock = [100.0]
    s1, r1 = threading.Event(), threading.Event()
    w1 = _walker(clock, s1, r1, (1, True, 1))
    first = _on_liveness_thread(
        lambda: fabric_liveness_proc.shared_tree_sample(
            *_KEY, lambda: (9, True, 9), newer_than=93.0, now=lambda: clock[0]
        )
    )
    assert isinstance(first, fabric_liveness_proc.WalkInFlight) and first.joinable
    r1.set()
    w1.join(30)
    clock[0] += 1.5  # the rerun waits 1.5 s in the pool's queue
    s2, r2 = threading.Event(), threading.Event()
    w2 = _walker(clock, s2, r2, (2, True, 2))  # another consult's walk meanwhile
    rerun = _on_liveness_thread(
        lambda: fabric_liveness_proc.after_walk_since(
            first.done,
            None,
            lambda: fabric_liveness_proc.shared_tree_sample(
                *_KEY, lambda: (9, True, 9), newer_than=93.0, now=lambda: clock[0]
            ),
        )
    )
    r2.set()
    w2.join(30)
    assert rerun == (100.0, (1, True, 1))


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_one_consult_defers_at_most_twice_when_its_baseline_is_a_full_interval_behind(
    fresh_store: None,
) -> None:
    """The bound: once on a walk that started too early, once on the next walk, which
    started after that one ended and so after the consult first ran, after its
    newer_than. The second rerun is answered by that walk."""
    import threading

    from kiro_crew.executors_fabric import liveness_executor

    clock = [92.0]
    s1, r1 = threading.Event(), threading.Event()
    w1 = _walker(clock, s1, r1, (1, True, 1))
    clock[0] = 96.0  # the consult runs at 96; its newer_than is 93
    s2, r2 = threading.Event(), threading.Event()
    calls = [0]
    later: list[threading.Thread] = []

    def consult_call() -> tuple[str, str]:
        calls[0] += 1
        if calls[0] == 2:
            w1.join(30)
            clock[0] = 97.0
            later.append(_walker(clock, s2, r2, (2, True, 2)))  # a walk from 97
        try:
            stamp, sample = fabric_liveness_proc.shared_tree_sample(
                *_KEY, lambda: (9, True, 9), newer_than=93.0, now=lambda: clock[0]
            )
        finally:
            # Each walk ends only after this run has met it, so each run defers.
            (r1 if calls[0] == 1 else r2).set()
        return "sample", f"{stamp} {sample}"

    class Holder:
        _consult_future = None

    try:
        verdict = await liveness.consult_offloaded(
            Holder(), consult_call, (), executor_factory=liveness_executor
        )
    finally:
        r1.set()
        r2.set()
        for thread in later:
            thread.join(30)
        w1.join(30)
    assert calls[0] == 3, f"{calls[0] - 1} deferrals"
    assert verdict == ("sample", "97.0 (2, True, 2)")


def test_reruns_woken_by_a_too_early_walk_hold_no_thread_through_the_next_walk(
    fresh_store: None,
) -> None:
    """A walk that started at 100 ends and wakes six reruns whose newer_than is 150,
    so its sample answers none of them. One of them walks next; while it walks, the
    others must have handed their threads back (WalkInFlight), not be queued inside
    shared_tree_sample behind a lock the walker holds. Each rerun then gets a sample
    that started after 150."""
    import functools
    import threading

    reruns = 6
    clock = [100.0]
    s1, r1 = threading.Event(), threading.Event()
    w1 = _walker(clock, s1, r1, (1, True, 1))
    go = threading.Event()
    all_entered = threading.Event()
    done = fabric_liveness_proc._running_walks[_KEY]
    done.add_callback(go.set)
    # The walker wakes hundreds of waiters in production; this one stays in its wake
    # until every rerun has called in, which is when the reruns race the next claim.
    done.add_callback(lambda: all_entered.wait(10))

    lock = threading.Lock()
    inside = [0]
    entered = [0]
    handed_back = [0]
    all_handed_back = threading.Event()
    seen_inside_during_walk: list[int] = []
    second_walks: list[int] = []

    def next_walk():
        second_walks.append(1)
        # Bounded wait on a signal: every other rerun hands its thread back.
        assert all_handed_back.wait(10), "all_handed_back was never set"
        with lock:
            seen_inside_during_walk.append(inside[0])
        return (2, True, 2)

    def call(waited):
        with lock:
            inside[0] += 1
            entered[0] += 1
            if entered[0] == reruns:
                all_entered.set()
        try:
            return fabric_liveness_proc.after_walk_since(
                waited,
                None,
                functools.partial(
                    fabric_liveness_proc.shared_tree_sample, newer_than=150.0, now=lambda: clock[0]
                ),
                *_KEY,
                next_walk,
            )
        finally:
            with lock:
                inside[0] -= 1

    results: list[object] = []

    def rerun() -> None:
        assert go.wait(30)
        waited = None
        for _ in range(3):
            try:
                results.append(call(waited))
                return
            except fabric_liveness_proc.WalkInFlight as exc:
                with lock:
                    handed_back[0] += 1
                    if handed_back[0] == reruns - 1:
                        all_handed_back.set()
                ended = threading.Event()
                exc.done.add_callback(ended.set)
                assert ended.wait(30)
                waited = exc.done if exc.joinable else None
        results.append("deferred three times")

    threads = [threading.Thread(target=rerun, name=_LIVENESS_THREAD) for _ in range(reruns)]
    for thread in threads:
        thread.start()
    clock[0] = 200.0  # the next walk starts after every rerun's newer_than
    r1.set()
    w1.join(30)
    for thread in threads:
        thread.join(30)
    assert not any(thread.is_alive() for thread in threads)

    assert second_walks == [1]
    assert seen_inside_during_walk == [1]  # the walker alone
    assert results == [(200.0, (2, True, 2))] * reruns


def _waiter_behind(clock, walk_started):
    """A non-deferring caller that finds the walk running and waits for its end; it
    then walks for itself. Returns (thread, its answer list, its own-walk event)."""
    import threading

    answer: list[object] = []
    walked = threading.Event()

    def own_walk():
        walked.set()
        return (7, True, 7)

    def run() -> None:
        assert walk_started.wait(30)
        answer.append(
            fabric_liveness_proc.shared_tree_sample(
                *_KEY, own_walk, newer_than=1000.0, now=lambda: clock[0], may_defer=False
            )
        )

    thread = threading.Thread(target=run)
    thread.start()
    return thread, answer, walked


@pytest.mark.parametrize("fails", ["the walk", "after the walk"])
def test_a_walker_that_raises_still_drops_its_claim_and_wakes_its_waiters(
    fresh_store: None, fails: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whether the walk itself raises or the bookkeeping after it does, the claim
    is dropped and a waiter blocked on that walk wakes and walks for itself."""
    import threading

    parked = threading.Event()
    real_wait = fabric_liveness_proc.WalkDone.wait

    def signalling_wait(self) -> None:
        parked.set()
        real_wait(self)

    monkeypatch.setattr(fabric_liveness_proc.WalkDone, "wait", signalling_wait)

    clock = [100.0]
    started, release = threading.Event(), threading.Event()
    calls = [0]

    def clock_now():
        calls[0] += 1
        if fails == "after the walk" and calls[0] == 3:  # claim, start, then end
            raise RuntimeError("clock failed after the walk")
        return clock[0]

    def walk():
        started.set()
        assert release.wait(30)
        if fails == "the walk":
            raise RuntimeError("walk failed")
        return (1, True, 1)

    errors: list[BaseException] = []

    def walker() -> None:
        try:
            fabric_liveness_proc.shared_tree_sample(*_KEY, walk, now=clock_now)
        except RuntimeError as exc:
            errors.append(exc)

    first = threading.Thread(target=walker)
    first.start()
    waiter, answer, walked = _waiter_behind(clock, started)
    done = fabric_liveness_proc._running_walks[_KEY]
    assert parked.wait(30)  # the waiter blocks on the running walk before it ends
    release.set()
    first.join(30)
    waiter.join(30)

    assert not waiter.is_alive()
    assert len(errors) == 1
    assert (
        _KEY not in fabric_liveness_proc._running_walks
        or fabric_liveness_proc._running_walks[_KEY] is not done
    )
    assert walked.is_set() and answer and answer[0][1] == (7, True, 7)


class _CountingTable(dict):
    """The sample table, counting the entries a prune pass reads."""

    visited = 0

    def items(self):  # type: ignore[override]
        entries = list(super().items())
        type(self).visited += len(entries)
        return entries


def test_a_walk_reads_the_whole_table_at_most_once_per_prune_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = _CountingTable({("/proc", 10_000 + n): (100.0, (1, True, 1)) for n in range(2000)})
    _CountingTable.visited = 0
    monkeypatch.setattr(fabric_liveness_proc, "_tree_samples", table)
    clock = [100.0]
    for step in range(50):
        clock[0] = 100.0 + step * 0.01
        fabric_liveness_proc.shared_tree_sample(
            "/proc", 1 + step, lambda: (1, True, 1), now=lambda: clock[0]
        )
    assert _CountingTable.visited <= 2001


def test_a_stale_sample_is_gone_one_prune_interval_after_it_went_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    fabric_liveness_proc.shared_tree_sample("/proc", 7, lambda: (1, True, 1), now=lambda: clock[0])
    stale_at = 100.0 + fabric_liveness_proc._TREE_SAMPLE_KEEP_SECS
    clock[0] = stale_at + 0.5
    fabric_liveness_proc.shared_tree_sample("/proc", 8, lambda: (1, True, 1), now=lambda: clock[0])
    clock[0] = stale_at + fabric_liveness_proc.TREE_SAMPLE_SHARE_SECS + 0.01
    fabric_liveness_proc.shared_tree_sample("/proc", 9, lambda: (1, True, 1), now=lambda: clock[0])
    assert ("/proc", 7) not in fabric_liveness_proc._tree_samples
    assert ("/proc", 7) not in fabric_liveness_proc._tree_walk_locks
    assert ("/proc", 9) in fabric_liveness_proc._tree_samples


def test_a_sample_still_answers_only_inside_the_share_window() -> None:
    clock = [100.0]
    walks: list[int] = []

    def walk() -> tuple[int, bool, int]:
        walks.append(1)
        return (len(walks), True, 1)

    fabric_liveness_proc.shared_tree_sample("/proc", 5, walk, now=lambda: clock[0])
    clock[0] = 100.0 + fabric_liveness_proc.TREE_SAMPLE_SHARE_SECS - 0.01
    fabric_liveness_proc.shared_tree_sample("/proc", 5, walk, now=lambda: clock[0])
    clock[0] = 100.0 + fabric_liveness_proc.TREE_SAMPLE_SHARE_SECS + 0.01
    fabric_liveness_proc.shared_tree_sample("/proc", 5, walk, now=lambda: clock[0])
    assert len(walks) == 2
