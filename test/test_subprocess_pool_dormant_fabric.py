"""With the runtime fabric on, the reaper of a dormant child pool stands still.

An idle pool has stopped its children, so its reaper has nothing to kill, collect or spawn.
It waits for the next request, or for the shutdown, and its half-second tick is back with the
first of them. Off, the tick runs for the life of the process.
"""

from __future__ import annotations

import pathlib
import threading
from collections.abc import Iterator

import pytest

from kiro_crew.security.paths import _resolved_spellings_inline as _resolved_spellings
from kiro_crew.subprocess_pool import executor as executor_mod
from kiro_crew.subprocess_pool.executor import SubprocessPoolExecutor
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

TICK = 0.5


class _Wake:
    """The pool's wake event, with a note of how long each of the reaper's waits may last."""

    def __init__(self, event: threading.Event) -> None:
        self._event = event
        self.limits: list[float | None] = []

    def wait(self, timeout: float | None = None) -> bool:
        self.limits.append(timeout)
        return self._event.wait(timeout)

    def set(self) -> None:
        self._event.set()

    def clear(self) -> None:
        self._event.clear()


class _Pool:
    """A pool of one child whose idle period runs on a clock the test moves."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.clock = ManualClock()
        self.clock.install(monkeypatch, executor_mod)
        self.executor = SubprocessPoolExecutor(workers=1)
        self.wake = _Wake(self.executor._wake)
        self.executor._wake = self.wake  # type: ignore[assignment]

    def go_dormant(self) -> None:
        # Live and on the ready queue: the only children an idle stop takes.
        wait_until(
            lambda: self.executor.live_children() == 1
            and all(child.queued for child in self.executor._children)
        )
        self.clock.advance(executor_mod._IDLE_STOP_SECS)
        wait_until(lambda: self.executor._dormant and self.executor.live_children() == 0)

    def stands_still(self) -> bool:
        return bool(self.wake.limits) and self.wake.limits[-1] is None

    def describe(self) -> str:
        return f"dormant {self.executor._dormant}, last waits {self.wake.limits[-3:]}"


@pytest.fixture
def pool(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Pool]:
    made = _Pool(monkeypatch)
    try:
        yield made
    finally:
        made.executor.shutdown(wait=False)


def test_a_dormant_pool_waits_for_the_next_request_which_brings_the_tick_back(
    runtime_fabric_on: None, pool: _Pool, tmp_path: pathlib.Path
) -> None:
    pool.go_dormant()
    wait_until(pool.stands_still, describe=pool.describe)
    assert set(pool.wake.limits[:-1]) <= {TICK}, "a pool with children ticks"
    target = tmp_path / "real"
    target.mkdir()

    answer = pool.executor.realpath_spellings(str(target), timeout=FALLBACK_TIMEOUT_SECS)

    assert answer == _resolved_spellings(str(target))
    wait_until(lambda: pool.wake.limits[-1] == TICK, describe=pool.describe)
    assert pool.executor.live_children() == 1


def test_a_shutdown_ends_a_dormant_pools_wait(runtime_fabric_on: None, pool: _Pool) -> None:
    pool.go_dormant()
    wait_until(pool.stands_still, describe=pool.describe)

    pool.executor.shutdown(wait=False)

    assert not pool.executor._reaper.is_alive()


def test_off_a_dormant_pool_keeps_its_half_second_tick(
    runtime_fabric_off: None, pool: _Pool
) -> None:
    pool.go_dormant()
    seen = len(pool.wake.limits)

    wait_until(lambda: len(pool.wake.limits) >= seen + 2, describe=pool.describe)

    assert set(pool.wake.limits) == {TICK}
