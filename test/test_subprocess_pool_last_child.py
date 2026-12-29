"""The resolver pool keeps its last idle live child when a lost child might not come back.

A pool that has lost every child resolves in-process, where a wedged mount pins a thread
for good. ``_lease`` decides under the queue lock whether a lease would spend the last
idle live child, so overlapping probes at the killed-children bound, a first probe of a
new wedged mount, misses read as load and probes after fork starts failing all leave one
child. Every pool here is built from stand-in slots, so no interpreter starts, nothing
sleeps and no lease waits on an empty queue.
"""

from __future__ import annotations

import errno
import logging
import queue
import threading
import time
import types
from collections.abc import Callable
from pathlib import Path

import pytest

from kiro_crew.security import paths, paths_resolver
from kiro_crew.security.paths_resolver import StallCause
from kiro_crew.subprocess_pool import executor as executor_mod
from kiro_crew.subprocess_pool.executor import (
    SubprocessPoolExecutor,
    SubprocessPoolTimeout,
    SubprocessPoolUnavailable,
    _Child,
    _Unreaped,
)
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _live_proc() -> types.SimpleNamespace:
    return types.SimpleNamespace(poll=lambda: None, pid=UNALLOCATABLE_PID, kill=lambda: None)


class _FakeChild(_Child):
    """A slot holding a stand-in process; a request runs *answer* on the slot."""

    def __init__(self, unreaped: _Unreaped, answer: Callable[[_FakeChild], bytes]) -> None:
        super().__init__("", unreaped)
        self.proc = _live_proc()  # type: ignore[assignment]
        self.answer = answer
        self.requests = 0

    def request(self, op: int, payload: bytes, deadline: float | None = None) -> bytes:
        self.requests += 1
        return self.answer(self)


def _held() -> pytest.RaisesExc[SubprocessPoolUnavailable]:
    """The refusal a held lease raises, matched on the base class and its message."""
    return pytest.raises(SubprocessPoolUnavailable, match="kept in reserve")


def _answers(child: _FakeChild) -> bytes:
    return b"ok"


def _missed(sample: bytes) -> Callable[[_FakeChild], bytes]:
    """A request that misses its deadline: the child is killed and has not exited."""

    def run(child: _FakeChild) -> bytes:
        proc, child.proc = child.proc, None
        child._unreaped.add(proc)  # type: ignore[union-attr, arg-type]
        raise SubprocessPoolTimeout("missed", child_syscall=sample)

    return run


def _pool(
    workers: int,
    *,
    killed: int = 0,
    failed_spawns: int = 0,
    answer: Callable[[_FakeChild], bytes] = _answers,
) -> SubprocessPoolExecutor:
    """A pool of *workers* stand-in slots, every live one on the ready queue.

    *killed* killed children have not exited; *failed_spawns* slots are empty because
    their last spawn raised, as on a host where fork fails.
    """
    pool = SubprocessPoolExecutor.__new__(SubprocessPoolExecutor)
    pool._unreaped = _Unreaped(capacity=2 * workers)
    for _ in range(killed):
        pool._unreaped.add(_live_proc())  # type: ignore[arg-type]
    pool._children = [_FakeChild(pool._unreaped, answer) for _ in range(workers)]
    pool._free = queue.Queue()
    pool._qlock = threading.Lock()
    pool._leased = 0
    pool._stall_noted_at = float("-inf")
    pool._kill_seen = float("-inf")
    pool._hold_warned = False
    pool._last_used = time.monotonic()
    pool._dormant = False
    pool._spawn_error = None
    pool._failed_queued = False
    pool._shutdown = threading.Event()
    pool._wake = threading.Event()
    live = workers - failed_spawns
    for child in pool._children[live:]:
        child.proc = None
        child.spawn_error = OSError(errno.EAGAIN, "fork failed")
    for child in pool._children[:live]:
        child.queued = True
        pool._free.put(child)
    return pool


def _deadline() -> float:
    return time.monotonic() + 30.0


def _kept(pool: SubprocessPoolExecutor) -> list[_FakeChild]:
    """The live children still idle on the ready queue, none of them asked anything."""
    slots = [c for c in pool._children if isinstance(c, _FakeChild)]
    assert len(slots) == len(pool._children)
    return [
        c
        for c in slots
        if c.queued and c.proc is not None and c.proc.poll() is None and not c.requests
    ]


@pytest.fixture(autouse=True)
def _direct_requests(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    # A deadline bounds every lease; the request itself goes straight to the stand-in.
    _floor_monkeypatch.setattr(executor_mod, "_CAN_SELECT_PIPES", True)


@pytest.mark.parametrize("killed", [4, 2], ids=["killed-list-full", "at-the-bound-with-leases"])
def test_two_overlapping_probes_cannot_take_the_last_two_children(killed: int) -> None:
    # Full, or full once the two leased children are lost: either way the second
    # overlapping lease is refused at once and its slot goes back on the queue.
    pool = _pool(2, killed=killed)
    first = pool._lease(_deadline())
    with _held():
        pool._lease(_deadline())
    assert first not in _kept(pool)
    assert len(_kept(pool)) == 1
    assert pool._free.qsize() == 1


def test_misses_read_as_load_do_not_spend_the_last_child() -> None:
    # A miss on the CPU charges no prefix, so the resolver's history guard never fires.
    pool = _pool(2, killed=3, answer=_missed(b"running"))
    with pytest.raises(SubprocessPoolTimeout):
        pool.call_op(1, b"", 30.0)
    with _held():
        pool.call_op(1, b"", 30.0)
    assert len(_kept(pool)) == 1
    assert pool._leased == 0


def test_a_failing_fork_does_not_cost_the_last_child() -> None:
    # Respawn has failed, so a child lost now stays lost: the last one is kept.
    pool = _pool(3, failed_spawns=1, answer=_missed(b"6"))
    with pytest.raises(SubprocessPoolTimeout):
        pool.call_op(1, b"", 30.0)
    with _held():
        pool.call_op(1, b"", 30.0)
    assert len(_kept(pool)) == 1
    assert pool._exhausted() is None, "a live child is left, so the pool is not exhausted"


def test_a_pool_that_can_replace_its_children_leases_every_one() -> None:
    # The control: nothing killed, no spawn failing, so no child is held back.
    pool = _pool(2)
    pool._lease(_deadline())
    pool._lease(_deadline())
    assert pool._leased == 2
    assert pool._free.qsize() == 0
    assert _pool(2).call_op(1, b"", 30.0) == b"ok"


def test_a_first_probe_of_an_unseen_prefix_is_refused_and_never_resolved_in_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A new wedged mount has no stall history, so only the lease can keep the last
    # child. Each refusal is fail-closed and none counts toward the fault streak that
    # would switch resolution into this interpreter.
    pool = _pool(2, killed=4, answer=_missed(b"6"))
    pool._lease(_deadline())  # the other child is wedged on the first mount
    inline: list[object] = []
    pool._fallback = types.SimpleNamespace(  # type: ignore[assignment]
        submit=lambda *a, **k: inline.append(a)
    )
    monkeypatch.setattr(paths, "path_resolve_executor", lambda: pool)
    monkeypatch.setattr(paths, "_path_resolve_degraded", {})
    monkeypatch.setattr(paths, "_child_fault_streak", 0)
    monkeypatch.setattr(paths, "_child_fault_warned", False)
    target = tmp_path / "second-mount" / "notes.md"

    for _ in range(paths._CHILD_FAULT_WARN_STREAK + 1):
        with pytest.raises(paths.PathResolutionStalled) as raised:
            paths._resolved_forms_bounded(str(target))
        assert raised.value.cause == StallCause.CHILD_FAULT

    assert inline == [], "a held child must never send resolution in-process"
    assert paths_resolver._child_fault_streak == 0
    assert len(_kept(pool)) == 1
    assert paths._stall_prefix(str(target)) not in paths._path_resolve_degraded


def test_a_failing_fork_with_no_stall_evidence_serves_from_the_live_child() -> None:
    # Fork fails on healthy disks: nothing was killed and no stall was charged, so the
    # live child serves as on main rather than every check being refused.
    pool = _pool(2, failed_spawns=1)
    assert pool.call_op(1, b"", 30.0) == b"ok"
    pool.note_filesystem_stall()
    with _held():
        pool.call_op(1, b"", 30.0)


def test_two_threads_racing_for_the_last_two_children_leave_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Both threads pop a slot before either takes the queue lock, so only the decision
    # made under that lock can keep one child back.
    pool = _pool(2, killed=4)
    popped = threading.Barrier(2, timeout=FALLBACK_TIMEOUT_SECS)
    real_get = pool._free.get

    def _get_then_meet(*args: object, **kwargs: object) -> object:
        item = real_get(*args, **kwargs)  # type: ignore[arg-type]
        popped.wait()
        return item

    monkeypatch.setattr(pool._free, "get", _get_then_meet)
    outcomes: list[object] = []

    def _lease() -> None:
        try:
            outcomes.append(pool._lease(_deadline()))
        except SubprocessPoolUnavailable as exc:
            outcomes.append(exc)

    threads = [threading.Thread(target=_lease) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=FALLBACK_TIMEOUT_SECS)
    assert not any(thread.is_alive() for thread in threads)
    assert sum(isinstance(o, SubprocessPoolUnavailable) for o in outcomes) == 1
    assert sum(isinstance(o, _Child) for o in outcomes) == 1
    assert pool._leased == 1
    assert len(_kept(pool)) == 1


def test_a_deadline_kill_that_already_exited_still_holds_the_last_child() -> None:
    # The issue's repro: stopped children die at once when killed at their deadline,
    # so nothing stays unexited and no prefix is charged, while fork keeps failing.
    pool = _pool(3, failed_spawns=1, answer=_missed(b"running"))
    with pytest.raises(SubprocessPoolTimeout):
        pool.call_op(1, b"", 30.0)
    pool._unreaped._procs = []  # the killed child has exited and been collected
    assert len(pool._unreaped) == 0 and pool._stall_noted_at == float("-inf")
    with _held():
        pool.call_op(1, b"", 30.0)
    assert len(_kept(pool)) == 1


def test_a_held_pool_releases_once_it_can_refill_and_warns_once_per_episode(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pool = _pool(3, failed_spawns=1, answer=_missed(b"running"))
    with pytest.raises(SubprocessPoolTimeout):
        pool.call_op(1, b"", 30.0)
    pool._unreaped._procs = []
    with caplog.at_level(logging.WARNING, logger=executor_mod.__name__):
        for _ in range(3):
            with _held():
                pool.call_op(1, b"", 30.0)
    held_warnings = [r for r in caplog.records if "in reserve" in r.getMessage()]
    assert len(held_warnings) == 1
    assert "killed at its deadline" in held_warnings[0].getMessage()

    # The failing slot spawns again and nothing killed is left: the hold releases.
    pool._children[2].spawn_error = None
    (kept,) = _kept(pool)
    kept.answer = _answers
    assert pool.call_op(1, b"", 30.0) == b"ok"
    assert pool._stall_noted_at == float("-inf")
    assert pool._kill_seen == pool._unreaped.last_kill
    assert pool._hold_warned is False
    assert pool._leased == 0


@pytest.mark.parametrize("evidence", ["exited-kill", "stuck-kills-at-the-bound", "charged-stall"])
def test_stale_stall_evidence_lets_the_last_child_serve_again(evidence: str) -> None:
    # The pool cannot refill (fork fails, or stuck killed children fill the respawn
    # bound), so only age clears the evidence: inside the window the last child is held,
    # past it the child serves again instead of every request being refused for as long
    # as that lasts.
    if evidence == "exited-kill":
        pool = _pool(3, failed_spawns=1, answer=_missed(b"running"))
        with pytest.raises(SubprocessPoolTimeout):
            pool.call_op(1, b"", 30.0)
        pool._unreaped._procs = []  # a load-shaped miss: the killed child exited at once
    elif evidence == "stuck-kills-at-the-bound":
        pool = _pool(2, killed=3, answer=_missed(b"6"))
        with pytest.raises(SubprocessPoolTimeout):
            pool.call_op(1, b"", 30.0)
        assert len(pool._unreaped) == pool._unreaped.capacity  # none of them ever exits
    else:
        pool = _pool(2, failed_spawns=1)
        pool.note_filesystem_stall()
    with _held():
        pool.call_op(1, b"", 30.0)
    (kept,) = _kept(pool)
    kept.answer = _answers

    pool._unreaped.last_kill -= executor_mod._HOLD_EVIDENCE_SECS
    pool._stall_noted_at -= executor_mod._HOLD_EVIDENCE_SECS
    assert pool.call_op(1, b"", 30.0) == b"ok"
    assert kept.requests == 1
    assert pool._hold_warned is False
