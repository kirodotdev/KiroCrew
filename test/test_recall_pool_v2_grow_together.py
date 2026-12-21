"""Recalls of one store that grow its recall pool together (``StorePool.grow``).

``grow`` counts what it starts in two locked blocks with the budget and the reclaim of
quieter stores' idle children between them. These tests hold callers at that point
through a stand-in for ``_budget.take`` (the first call ``grow`` makes after its first
block), so the order of callers is forced, never slept. Each scene starts from a full
machine: a quieter store holds every slot with idle children it may give up, and a busier
store holds none. The counts read are the children stopped, the children started, the
pool's ``starting`` count and the machine budget. The child process and its warm-up
are stand-ins (:class:`_FakeConn`): the pool, the budget and the reclaim are real, and
no interpreter starts.
"""

from __future__ import annotations

import itertools
import sys
import threading
from types import SimpleNamespace

import pytest
from test_recall_pool_v2 import _ANSWER, _stub_pool

import kiro_crew.recall_pool_v2 as rp2
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipes and signals"),
    pytest.mark.xdist_group("recall_pool_v2_children"),
]

#: Children the machine holds in every scene here, all of them the quieter store's.
_FULL = 8

_pids = itertools.count(1)


class _FakeProc:
    def __init__(self) -> None:
        self.pid = next(_pids)
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode


class _FakeConn:
    """A started, warm child without a process: what ``_Child`` reads of a conn."""

    def __init__(self) -> None:
        self.proc = _FakeProc()

    def close(self) -> None:
        self.proc.returncode = 0


@pytest.fixture
def stores(tmp_path, monkeypatch):
    """A full machine: a quiet store holding every slot idle, a busy store holding none."""
    monkeypatch.setattr(rp2, "MAX_CHILDREN", _FULL)
    clock = [1000.0]
    monkeypatch.setattr(rp2, "_now", lambda: clock[0])
    monkeypatch.setattr(rp2.recall_pool, "spawn_child", lambda *a, **k: _FakeConn())
    monkeypatch.setattr(rp2.recall_pool, "exchange", lambda *a, **k: {"ok": True})
    quiet = _stub_pool(tmp_path / "quiet", monkeypatch, _ANSWER, ceiling=_FULL, name="member-q")
    busy = _stub_pool(tmp_path / "busy", monkeypatch, _ANSWER, name="member-b")
    # Registered as pool_for registers them, so the reclaim finds the quiet store.
    for pool in (quiet, busy):
        rp2._pools[(pool.db_path, pool.store_name)] = pool
    scene = SimpleNamespace(quiet=quiet, busy=busy, clock=clock, holds=[], callers=[])
    try:
        quiet.grow(_FULL)
        wait_until(lambda: quiet.counts()["idle"] == _FULL, describe=quiet.counts)
        assert busy.acquire() is None  # the busy store's first recall wants no child yet
        clock[0] += rp2.SHED_IDLE_SECS + 1  # the quiet store's children may be given up
        yield scene
    finally:
        # A test that failed may leave a caller held: let it go and wait for it while
        # the budget it took from is still this test's.
        for hold in scene.holds:
            hold.go.set()
        for thread in scene.callers:
            thread.join(FALLBACK_TIMEOUT_SECS)
        quiet.close()
        busy.close()
        # A child still starting hands its slot back to the budget it was taken from,
        # so none is left to reach the next test's budget.
        wait_until(lambda: not _spawning(), describe=_spawning)


def _spawning() -> list[str]:
    return [t.name for t in threading.enumerate() if t.name.endswith("-recall2-spawn")]


class _Hold:
    """A stand-in for ``_budget.take`` that records every ask and holds each named
    caller at its first one until :attr:`go` is set."""

    def __init__(self, stores, monkeypatch, *names: str) -> None:
        stores.holds.append(self)
        self.real = rp2._budget.take
        self.held = {name: threading.Event() for name in names}
        self.go = threading.Event()
        self.asked: list[tuple[str, int]] = []
        monkeypatch.setattr(rp2._budget, "take", self)

    def __call__(self, n: int) -> int:
        name = threading.current_thread().name
        self.asked.append((name, n))
        event = self.held.get(name)
        if event is not None and not event.is_set():
            event.set()
            self.go.wait(FALLBACK_TIMEOUT_SECS)
        return self.real(n)

    def held_or_done(self, thread: threading.Thread) -> None:
        wait_until(lambda: self.held[thread.name].is_set() or not thread.is_alive())


def _run(stores, target, name: str) -> threading.Thread:
    thread = threading.Thread(target=target, name=name, daemon=True)
    stores.callers.append(thread)
    thread.start()
    return thread


def _join(*threads: threading.Thread) -> None:
    for thread in threads:
        thread.join(FALLBACK_TIMEOUT_SECS)
        assert not thread.is_alive(), f"{thread.name} did not return"


def _settle(pool: rp2.StorePool, live: int) -> None:
    """Wait for *live* warm children, then require that nothing else is starting."""
    wait_until(lambda: pool.counts()["idle"] == live, describe=pool.counts)
    assert pool.counts() == {"idle": live, "busy": 0, "starting": 0, "waiting": 0}
    assert pool.spawns == live


def _stopped(stores) -> int:
    return _FULL - len(stores.quiet.pids())


def _together(stores, monkeypatch, callers: int) -> _Hold:
    """*callers* recalls of the busy store: all but the last are held between grow's
    two blocks while the last runs to its end, then they go on."""
    names = [f"held-{i}" for i in range(1, callers)]
    hold = _Hold(stores, monkeypatch, *names)
    first = _run(stores, stores.busy.acquire, names[0])
    wait_until(hold.held[names[0]].is_set)
    rest = [_run(stores, stores.busy.acquire, name) for name in names[1:]]
    for thread in rest:
        hold.held_or_done(thread)
    _join(_run(stores, stores.busy.acquire, "last"))
    hold.go.set()
    _join(first, *rest)
    return hold


class TestGrowTogether:
    @pytest.mark.parametrize("callers", [2, 3])
    def test_recalls_together_stop_only_the_children_the_store_needs(
        self, stores, monkeypatch, callers
    ) -> None:
        _together(stores, monkeypatch, callers)
        _settle(stores.busy, rp2.START_CHILDREN)
        assert _stopped(stores) == rp2.START_CHILDREN

    def test_control_recalls_one_after_another_stop_the_same_children(self, stores) -> None:
        for _ in range(3):
            child = stores.busy.acquire()
            if child is not None:  # a child warm by now answers, then goes back idle
                stores.busy.release(child, "ok")
        _settle(stores.busy, rp2.START_CHILDREN)
        assert _stopped(stores) == rp2.START_CHILDREN

    def test_after_recalls_together_the_budget_counts_every_live_child(
        self, stores, monkeypatch
    ) -> None:
        _together(stores, monkeypatch, 2)
        _settle(stores.busy, rp2.START_CHILDREN)
        assert len(stores.busy.pids()) == rp2.START_CHILDREN
        assert rp2._budget.used == len(stores.quiet.pids()) + len(stores.busy.pids())

    def test_a_caller_that_wants_more_starts_only_the_difference(self, stores, monkeypatch) -> None:
        busy = stores.busy
        hold = _Hold(stores, monkeypatch, "two")
        two = _run(stores, lambda: busy.grow(2), "two")
        wait_until(hold.held["two"].is_set)
        _join(_run(stores, lambda: busy.grow(4), "four"))
        counts = busy.counts()
        assert counts["idle"] + counts["starting"] <= 4
        hold.go.set()
        _join(two)
        assert [n for name, n in hold.asked if name == "four"][0] == 2
        _settle(busy, 4)
        assert _stopped(stores) == 4

    def test_a_full_machine_with_nothing_to_take_keeps_no_reservation(self, stores) -> None:
        quiet, busy = stores.quiet, stores.busy
        # As busy as the busy store: it keeps its warm children.
        quiet._recalls.extend([stores.clock[0]] * 3)
        busy.grow(rp2.START_CHILDREN)
        assert busy.counts()["starting"] == 0
        assert rp2._budget.used == _FULL and _stopped(stores) == 0
        assert busy._reaper is None
        quiet.close()
        busy.grow(rp2.START_CHILDREN)
        _settle(busy, rp2.START_CHILDREN)

    def test_a_pool_closed_meanwhile_starts_nothing_and_hands_the_slots_back(
        self, stores, monkeypatch
    ) -> None:
        busy = stores.busy
        stores.quiet.close()
        started: list[int] = []
        monkeypatch.setattr(busy, "_bring_up", lambda: started.append(1))
        real = rp2._budget.take

        def take(n: int) -> int:
            busy.close()
            return real(n)

        monkeypatch.setattr(rp2._budget, "take", take)
        busy.grow(rp2.START_CHILDREN)
        assert busy.counts()["starting"] == 0
        assert rp2._budget.used == 0
        assert busy.pids() == []

    def test_an_error_from_the_reclaim_takes_the_reservation_back(
        self, stores, monkeypatch
    ) -> None:
        busy = stores.busy
        real = rp2._reclaim_for
        failed: list[int] = []

        def reclaim(pool: rp2.StorePool, n: int) -> int:
            if not failed:
                failed.append(n)
                raise RuntimeError("made-up reclaim failure")
            return real(pool, n)

        monkeypatch.setattr(rp2, "_reclaim_for", reclaim)
        before = busy.counts()["starting"]
        with pytest.raises(RuntimeError, match="made-up reclaim failure"):
            busy.grow(rp2.START_CHILDREN)
        assert busy.counts()["starting"] == before
        assert rp2._budget.used == _FULL and _stopped(stores) == 0
        busy.grow(rp2.START_CHILDREN)
        _settle(busy, rp2.START_CHILDREN)
        assert _stopped(stores) == rp2.START_CHILDREN

    def test_a_store_holding_what_a_caller_wants_asks_the_machine_for_nothing(
        self, stores, monkeypatch
    ) -> None:
        busy = stores.busy
        busy.grow(rp2.START_CHILDREN)
        _settle(busy, rp2.START_CHILDREN)
        hold = _Hold(stores, monkeypatch, "fewer")
        fewer = _run(stores, lambda: busy.grow(1), "fewer")
        hold.held_or_done(fewer)
        busy.grow(rp2.START_CHILDREN)
        hold.go.set()
        _join(fewer)
        assert hold.asked == []
        _settle(busy, rp2.START_CHILDREN)
        assert _stopped(stores) == rp2.START_CHILDREN
