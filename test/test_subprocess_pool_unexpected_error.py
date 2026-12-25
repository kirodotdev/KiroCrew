"""An error no arm of a request names never leaves its child in service.

A request that raises midway (a ``ValueError`` from a descriptor wait, a struct
error) leaves the child's pipe mid-frame: the answer it wrote was never read. Reused,
the slot reads that stale answer for the next request, or raises the same way on
every request, so the child is destroyed and the reaper starts a fresh one.
"""

from __future__ import annotations

import pathlib

import pytest

from kiro_crew import platform_compat_fdwait as fdwait_mod
from kiro_crew.subprocess_pool import executor as executor_mod
from kiro_crew.subprocess_pool.executor import SubprocessPoolExecutor, SubprocessPoolUnavailable
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until


@pytest.fixture
def pool():
    executor = SubprocessPoolExecutor(workers=1)
    try:
        yield executor
    finally:
        executor.shutdown(wait=False)


# The error is raised from the descriptor wait, which ``_read_exactly`` arms only where
# ``_CAN_SELECT_PIPES``: on Windows a request with a deadline blocks on a thread instead.
@pytest.mark.skipif(
    not executor_mod._CAN_SELECT_PIPES, reason="the per-read deadline needs select on a pipe"
)
@pytest.mark.usefixtures("runtime_fabric_on")  # main keeps the child (below)
def test_an_unexpected_error_kills_the_child_and_the_next_request_answers(
    pool, tmp_path: pathlib.Path, monkeypatch
) -> None:
    target = tmp_path / "real"
    target.mkdir()
    assert pool.realpath_spellings(str(target))  # spawns the one child
    (first,) = [child.proc for child in pool._children]
    assert first is not None and first.poll() is None

    def broken_wait(waits, timeout):
        raise ValueError("filedescriptor out of range in select()")

    with monkeypatch.context() as mp, pytest.raises(ValueError):
        mp.setattr(fdwait_mod, "wait_readable", broken_wait)
        pool.realpath_spellings(str(target), timeout=FALLBACK_TIMEOUT_SECS)

    # Destroyed, not handed back with an unread answer in its pipe.
    first.wait(FALLBACK_TIMEOUT_SECS)
    answer = wait_until(
        lambda: pool.realpath_spellings(str(target), timeout=FALLBACK_TIMEOUT_SECS),
        describe=lambda: "the reaper never replaced the child",
        ignoring=(SubprocessPoolUnavailable,),
    )
    assert str(target.resolve()) in answer
    assert all(child.proc is not first for child in pool._children)


@pytest.mark.skipif(
    not executor_mod._CAN_SELECT_PIPES, reason="the per-read deadline needs select on a pipe"
)
def test_with_the_fabric_off_an_unexpected_error_keeps_the_child(
    pool, tmp_path: pathlib.Path, monkeypatch
) -> None:
    """Off, main's request: the error reaches the caller and the child stays in service."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    target = tmp_path / "real"
    target.mkdir()
    assert pool.realpath_spellings(str(target))  # spawns the one child
    (first,) = [child.proc for child in pool._children]

    def broken_select(rlist, wlist, xlist, timeout=None):
        raise ValueError("filedescriptor out of range in select()")

    with monkeypatch.context() as mp, pytest.raises(ValueError):
        mp.setattr(executor_mod.select, "select", broken_select)
        pool.realpath_spellings(str(target), timeout=FALLBACK_TIMEOUT_SECS)

    assert first is not None and first.poll() is None
    assert [child.proc for child in pool._children] == [first]
