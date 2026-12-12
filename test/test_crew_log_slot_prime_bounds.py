"""``slot_prime._primes_run`` is bounded by the same limit as ``_state``.

Both are keyed on the cells a prime has run for. ``_state`` drops a cell once its
prime succeeds, so only ``_primes_run`` would remember every cell the gateway has
ever primed; it must stop at ``_STATE_LIMIT`` like ``_state`` does.

The teardown floor also waits a running prime out, whatever state ``eager`` is in.
"""

from __future__ import annotations

import sys
import threading
import types
from typing import Any

import pytest

from kiro_crew.crew_log import eager, projection, slot_prime


@pytest.fixture
def quiet_prime(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Run ``_run`` inline with the fold and the eager bookkeeping stubbed."""
    monkeypatch.setattr(slot_prime, "_STATE_LIMIT", 2)
    monkeypatch.setattr(eager, "_claim_thread_for_metrics", lambda: None)
    monkeypatch.setattr(eager, "_begin_pass", lambda: 0.0)
    monkeypatch.setattr(eager, "_close_pass", lambda **_kwargs: None)
    monkeypatch.setattr(eager, "_publish_fold", lambda *_args: None)
    monkeypatch.setattr(projection, "read_slot_projection", lambda slot, name: {"slot": slot})
    slot_prime.reset_for_tests()
    yield
    slot_prime.reset_for_tests()


def _prime(slot: str) -> None:
    key = ("home", slot, "work")
    with slot_prime._lock:
        slot_prime._state[key] = slot_prime._Prime(running=True)
    slot_prime._run(key, slot, "work")


def test_completed_counts_stop_at_the_state_limit(quiet_prime: None) -> None:
    for index in range(5):
        _prime(f"slot-{index}")

    assert len(slot_prime._primes_run) == 2
    # The newest cells are the ones kept; the oldest counts are forgotten first.
    assert set(slot_prime._primes_run) == {("home", "slot-3", "work"), ("home", "slot-4", "work")}


def test_a_cell_under_the_limit_keeps_counting(quiet_prime: None) -> None:
    _prime("slot-a")
    _prime("slot-a")

    assert slot_prime._primes_run[("home", "slot-a", "work")] == 2


def test_the_teardown_floor_waits_out_a_prime_while_eager_is_half_imported(
    quiet_prime: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The floor drains the primes itself, not only through ``eager.retire_for_tests``.

    A prime imports ``eager`` as its first step, on the prime thread, so while a worker's
    first prime runs, ``sys.modules`` holds that module half built, with no
    ``retire_for_tests`` yet. A drain reached only through it is skipped: the prime folds
    on after the test's pins lift, and the cache floor reads ``eager._published`` before
    the import binds it.
    """
    from conftest_floor_restores import _retire_crew_log_eager_fold

    released = threading.Event()
    drained: "list[bool]" = []
    real_run, real_drain = slot_prime._run, slot_prime.drain

    def held_run(*args: Any) -> None:
        if released.wait(30.0):
            real_run(*args)

    def releasing_drain(timeout: float = 30.0) -> bool:
        released.set()
        idle = real_drain(timeout)
        drained.append(idle)
        return idle

    monkeypatch.setattr(slot_prime, "_run", held_run)
    monkeypatch.setattr(slot_prime, "drain", releasing_drain)
    assert slot_prime.schedule("slot-half", "work"), "the prime was not scheduled"
    whole = sys.modules[eager.__name__]
    # What the import machinery files under the name before the module body runs.
    sys.modules[eager.__name__] = types.ModuleType(eager.__name__)
    try:
        _retire_crew_log_eager_fold()
        floor_drained = list(drained)
    finally:
        sys.modules[eager.__name__] = whole
        released.set()

    assert floor_drained == [True], (
        "the floor returned with the prime still running; it would fold after this test's "
        "pins lift"
    )
