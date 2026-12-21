"""A recall pool that closes on purpose does not back its store off (``recall_pool_v2``).

Pools, budget, backoffs and spawn threads are real; the child is an in-process stand-in a test
scripts, so an event forces every order and no test starts a recall child or reaps. A stopped
child answers ``poll`` with ``None`` until its exchange has seen the stop, as a real process does
while another thread waits on it; it ends once, by itself with its own status or by the kill.
"""

from __future__ import annotations

import functools
import itertools
import logging
import subprocess
import threading
from typing import Any, Callable, Iterator

import pytest
from test_recall_pool_v2 import _call, _gateway_tier, _Tier, _tier, alice, home  # noqa: F401

import kiro_crew.recall_pool_v2 as rp2
from kiro_crew import recall_pool
from kiro_crew.recall_pool import JobLost
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

# No Windows skip: no child process, pipe or signal is real here, and the stand-in's
# kill status is the platform's own ``rp2._KILLED``.
pytestmark = [pytest.mark.xdist_group("recall_pool_v2_children")]

_COUNT = 4
#: How a stand-in ends by itself: a status no platform's kill gives.
_OWN_EXIT = 2
_pids = itertools.count(2**23)  # made-up pids, above any the system gives out


class _Child:
    def __init__(self) -> None:
        self.proc, self.pid = self, next(_pids)
        self.wake, self.entered, self.ended = (threading.Event() for _ in range(3))
        self.returncode: int | None = None
        self.stopping = self.exchanging = False

    def poll(self) -> int | None:
        hidden = self.stopping and self.exchanging and not self.ended.is_set()
        return None if hidden else self.returncode

    def die(self, status: int = _OWN_EXIT) -> None:
        self.returncode = status if self.returncode is None else self.returncode
        self.wake.set()

    def close(self) -> None:
        self.stopping = True
        self.die(rp2._KILLED)

    def wait(self, timeout: float) -> int:
        if not self.wake.wait(timeout) or self.returncode is None:
            raise subprocess.TimeoutExpired("stand-in", timeout)
        return self.returncode

    def ends_after_read(self) -> None:
        """The next liveness read answers alive, then the process ends by itself, unseen."""
        poll = self.poll
        self.poll = lambda: setattr(self, "poll", poll) or setattr(self, "returncode", _OWN_EXIT)


def _hang(conn: _Child) -> dict:
    conn.wake.wait(FALLBACK_TIMEOUT_SECS)
    raise JobLost("exited with code -9")


class _Scene:
    def __init__(self, tmp_path, monkeypatch) -> None:
        self.tmp, self.mp = tmp_path, monkeypatch
        self.warm: Callable[[_Child], dict] = lambda conn: {"ok": True}
        self.recall: Callable[[_Child], dict] = _hang
        self.conns: list[_Child] = []
        self.pools: list[rp2.StorePool] = []
        self.threads: list[threading.Thread] = []
        self.events: list[threading.Event] = []

    def spawn(self, max_rss_mb: int, **_options: Any) -> _Child:
        child = _Child()
        self.conns.append(child)
        return child

    def exchange(self, conn: _Child, job: dict, job_id: int, **_options: Any) -> dict:
        conn.ended.clear()
        conn.exchanging = True
        try:
            if job["kind"] == "warm_v2":
                return self.warm(conn)
            conn.entered.set()
            return self.recall(conn)
        finally:
            conn.ended.set()

    def event(self) -> threading.Event:
        self.events.append(threading.Event())
        return self.events[-1]

    def hold(self, owner: Any, name: str) -> tuple[threading.Event, threading.Event]:
        """Make the first call of ``owner.name`` wait. Returns (arrived, go)."""
        arrived, go, calls, real = self.event(), self.event(), [], getattr(owner, name)

        def held(*args: Any, **kwargs: Any):
            calls.append(1)
            if len(calls) == 1:
                arrived.set()
                assert go.wait(FALLBACK_TIMEOUT_SECS)
            return real(*args, **kwargs)

        self.mp.setattr(owner, name, held)
        return arrived, go

    def after(self, go: threading.Event | None, outcome: Any) -> Callable[[_Child], dict]:
        """A script that waits for *go* (if any), then raises *outcome* or returns it as a frame."""

        def script(conn: _Child) -> dict:
            assert go is None or go.wait(FALLBACK_TIMEOUT_SECS)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        return script

    def run(self, target: Callable[[], object], name: str) -> threading.Thread:
        self.threads.append(threading.Thread(target=target, name=name, daemon=True))
        self.threads[-1].start()
        return self.threads[-1]

    def join(self, *threads: threading.Thread) -> None:
        for thread in threads:
            thread.join(FALLBACK_TIMEOUT_SECS)
            assert not thread.is_alive(), f"{thread.name} did not return"

    def pool(self, name: str = "member-stub", ceiling: int = _COUNT) -> rp2.StorePool:
        tier = _Tier(self.tmp / "memory.db")
        # No program to start, and one MB free refuses a child: the real spawn starts nothing.
        argv = [str(self.tmp / "no-child")]
        pool = rp2.StorePool(tier, name, ceiling=ceiling, argv=argv, free_memory_mb=lambda: 1.0)
        pool._tier_keep = tier  # a released tier stops the pool
        self.pools.append(pool)
        self.mp.setattr(rp2, "pool_for", lambda _tier, _name: pool)
        return pool

    def warming(self, pool: rp2.StorePool, children: int = 1) -> list[_Child]:
        pool.grow(children)
        wait_until(lambda: len(pool._warming) == children, describe=pool.counts)
        return list(pool._warming)

    def warm_up(self, pool: rp2.StorePool, children: int) -> None:
        pool.grow(children)
        wait_until(lambda: pool.counts()["idle"] == children, describe=pool.counts)

    def hold_recalls(self, pool: rp2.StorePool, call: Callable[[], object]) -> list:
        callers = [self.run(call, f"recall-{i}") for i in range(_COUNT)]
        wait_until(lambda: sum(c.entered.is_set() for c in self.conns) == _COUNT)
        return callers


@pytest.fixture
def scene(tmp_path, monkeypatch) -> Iterator[_Scene]:
    """On the way out: events are released, pools close (stopping every child), threads end."""
    monkeypatch.setattr(rp2, "MAX_CHILDREN", 8)
    monkeypatch.setattr(rp2.StorePool, "_reap_loop", lambda self: None)
    stage = _Scene(tmp_path, monkeypatch)
    monkeypatch.setattr(recall_pool, "spawn_child", stage.spawn)
    monkeypatch.setattr(recall_pool, "exchange", stage.exchange)
    yield stage
    for event in stage.events:
        event.set()
    for pool in stage.pools:
        pool.close()
    rp2.shutdown()
    for conn in stage.conns:
        conn.wake.set()
    stage.join(*stage.threads)
    wait_until(lambda: not [t for t in threading.enumerate() if "-recall2-" in t.name])


def _key(pool: rp2.StorePool) -> tuple[str, str]:
    return (pool.db_path, pool.store_name)


def _settled(pool: rp2.StorePool) -> None:
    wait_until(lambda: pool.counts()["starting"] == 0, describe=pool.counts)


def _backed_off(pool: rp2.StorePool) -> bool:
    return pool._failures == 1 and rp2._backoffs.get(_key(pool)) == (1, pool._down_until)


def _closed_with_recalls_in_flight(scene: _Scene, ends: int = 0):
    """Close a pool whose children hold recalls; returns it, the answers and gateway queries."""
    pool, (tier, calls), answers = scene.pool(), _gateway_tier(), []
    scene.warm_up(pool, _COUNT)
    callers = scene.hold_recalls(pool, lambda: answers.append(_call(tier)))
    for conn in scene.conns[:ends]:  # each ends by itself just after the close reads it
        conn.ends_after_read()
    pool.close()
    pool.close()  # a second close keeps what the first one attributed to the pool's own stop
    scene.join(*callers)
    return pool, answers, calls


def test_a_pool_closed_with_recalls_in_flight_leaves_no_backoff(scene) -> None:
    pool, _answers, _calls = _closed_with_recalls_in_flight(scene)
    assert (_key(pool) in rp2._backoffs, pool._failures) == (False, 0)


def test_the_next_pool_starts_its_children_on_its_second_recall(scene) -> None:
    _closed_with_recalls_in_flight(scene)
    second, tier = scene.pool(), _gateway_tier()[0]
    assert [_call(tier), _call(tier)] == [{"from": "gateway"}] * 2
    counts = second.counts()
    assert counts["starting"] + counts["idle"] == rp2.START_CHILDREN


def test_a_pool_closed_while_its_children_warm_up_leaves_no_backoff(scene) -> None:
    scene.warm, pool = _hang, scene.pool()
    scene.warming(pool, rp2.START_CHILDREN)
    pool.close()
    _settled(pool)
    assert (_key(pool) in rp2._backoffs, pool._failures, rp2._budget.used) == (False, 0, 0)


def test_a_pool_closed_before_its_child_starts_leaves_no_backoff(scene) -> None:
    pool, (arrived, go) = scene.pool(), scene.hold(recall_pool, "spawn_child")
    pool.grow(1)
    assert arrived.wait(FALLBACK_TIMEOUT_SECS)
    pool.close()
    go.set()
    _settled(pool)
    assert (_key(pool) in rp2._backoffs, pool._failures, rp2._budget.used) == (False, 0, 0)


def test_each_lost_recall_is_answered_and_its_slot_comes_back(scene, caplog) -> None:
    caplog.set_level(logging.WARNING, logger="kiro_crew.vector_memory")
    pool, answers, calls = _closed_with_recalls_in_flight(scene)
    assert answers == [{"from": "gateway"}] * _COUNT
    assert calls == ["q"] * _COUNT
    assert rp2._budget.used == 0
    messages = [record.getMessage() for record in caplog.records]
    assert not [m for m in messages if m.startswith("Recall child for store")], messages
    assert sum(m.startswith("A recall child was lost") for m in messages) == _COUNT


def test_a_replaced_tier_with_recalls_in_flight_gets_a_pool_with_no_backoff(scene, request) -> None:
    member_home, store = request.getfixturevalue("home"), request.getfixturevalue("alice")
    name, answers, argv = "member-alice", [], [str(scene.tmp / "no-child")]
    make = functools.partial(rp2.StorePool, ceiling=_COUNT, argv=argv, free_memory_mb=lambda: 1.0)
    scene.mp.setattr(rp2, "ENABLED", True)
    scene.mp.setattr(rp2, "StorePool", make)
    old = rp2.pool_for(store, name)
    scene.warm_up(old, _COUNT)
    recall = lambda: answers.append(  # noqa: E731
        rp2.in_child(store, name, "q", cap=3000, project_dir=None, keep=None, conversation_id="")
    )
    callers = scene.hold_recalls(old, recall)
    replacement = _tier(member_home, "alice")
    try:
        fresh = rp2.pool_for(replacement, name)
        assert fresh is not None and fresh is not old and old._closed
        scene.join(*callers)
        assert answers == [None] * _COUNT
        assert (old.db_path, name) not in rp2._backoffs
    finally:
        replacement.close()


def test_failures_before_a_stop_back_off_and_the_next_pool_keeps_it(scene) -> None:
    tier, died, dying = _gateway_tier()[0], scene.pool("member-died"), scene.pool("member-dies")
    scene.warm_up(died, 1)
    child = died.acquire()
    child.conn.die(-9)
    died.close()
    died.release(child, "lost")  # a kill not the pool's ended the child, then it closed
    assert _backed_off(died)
    scene.recall = scene.after(None, JobLost("exited with code -9"))
    scene.warm_up(dying, 1)
    assert _call(tier) == {"from": "gateway"}
    assert _backed_off(dying)
    scene.warm = scene.after(None, JobLost("exited with code -9"))
    first = scene.pool()
    first.grow(1)
    _settled(first)
    assert _backed_off(first)
    first.close()
    second = scene.pool()
    assert (second._failures, second._down_until) == (first._failures, first._down_until)
    failing = scene.pool("member-fails")
    entered, resume = scene.hold(rp2._budget, "give")
    failing.grow(1)
    assert entered.wait(FALLBACK_TIMEOUT_SECS)
    failing.close()  # the start failed on its own; its failure is not yet recorded
    resume.set()
    _settled(failing)
    assert _backed_off(failing)


def test_a_hung_child_backs_off_when_a_close_overtakes_its_release(scene) -> None:
    pool = scene.pool(ceiling=1)
    scene.warm_up(pool, 1)
    scene.recall = scene.after(None, JobLost("job exceeded its time"))
    child, release = pool.acquire(), pool.release
    scene.mp.setattr(pool, "release", lambda *a, **k: (pool.close(), release(*a, **k))[1])
    with pytest.raises(JobLost):
        pool.run(child, {"kind": "recall_v2"}, {})
    assert _backed_off(pool)


def test_a_live_warm_up_failure_backs_off_when_a_close_overtakes_it(scene) -> None:
    fail = scene.event()
    scene.warm, pool = scene.after(fail, JobLost("job exceeded its time")), scene.pool(ceiling=1)
    [conn] = scene.warming(pool)
    closing, hold = scene.hold(conn.proc, "poll")
    stopping, proceed = scene.hold(conn, "close")
    closer = scene.run(pool.close, "closer")
    assert closing.wait(FALLBACK_TIMEOUT_SECS)
    fail.set()
    # The failed start has judged itself and waits to stop the child; the close runs.
    assert stopping.wait(FALLBACK_TIMEOUT_SECS)
    hold.set()
    scene.join(closer)
    proceed.set()
    _settled(pool)
    assert _backed_off(pool)


def test_a_warming_child_dead_when_the_pool_closed_backs_off(scene) -> None:
    resume = scene.event()
    scene.warm, pool = scene.after(resume, {"ok": False}), scene.pool(ceiling=1)
    scene.warming(pool)[0].die(-9)  # a kill not the pool's
    pool.close()
    resume.set()
    _settled(pool)
    assert _backed_off(pool)


def test_a_warm_up_the_child_refused_backs_off_though_the_close_killed_it(scene) -> None:
    resume = scene.event()
    scene.warm, pool = scene.after(resume, {"ok": False}), scene.pool(ceiling=1)
    scene.warming(pool)
    pool.close()  # marks the live child and kills it before its refusal is read
    resume.set()
    _settled(pool)
    assert _backed_off(pool)


def test_a_busy_child_that_ends_by_itself_after_the_close_read_it_backs_off(scene) -> None:
    pool, answers, _calls = _closed_with_recalls_in_flight(scene, ends=1)
    assert answers == [{"from": "gateway"}] * _COUNT
    assert (_backed_off(pool), rp2._budget.used) == (True, 0)


def test_a_warming_child_that_ends_by_itself_after_the_close_read_it_backs_off(scene) -> None:
    scene.warm, pool = _hang, scene.pool(ceiling=1)
    scene.warming(pool)[0].ends_after_read()
    pool.close()
    _settled(pool)
    assert (_backed_off(pool), rp2._budget.used) == (True, 0)


def test_a_closed_connection_is_killed_before_its_stdin_closes(monkeypatch) -> None:
    # A child that read EOF first could exit 0 by itself, which reads as a lost recall.
    from kiro_crew import consolidation_write_child as cwc

    order: list[str] = []
    conn = object.__new__(cwc._Conn)
    conn.proc = object()
    conn.outbox = type("_Outbox", (), {"put": lambda _self, item: order.append("stdin")})()
    monkeypatch.setattr(cwc, "_kill", lambda _proc: order.append("kill"))
    conn.close()
    assert order == ["kill", "stdin"]
