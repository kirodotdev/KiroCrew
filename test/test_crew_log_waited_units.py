"""A unit whose entry somebody waits for is written before the rest of a writer pass."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from types import SimpleNamespace

import pytest

from kiro_crew import edition_locks
from kiro_crew.crew_log import waited_units_fabric as waited
from kiro_crew.crew_log.writer import CrewLogWriter, WriteJob
from kiro_crew.testing.wait import default_timeout

#: How long the waiters here wait: on a stopped clock, or never reached.
WAITS = default_timeout()
UNITS = [f"unit-{n}" for n in range(6)]


@pytest.fixture(autouse=True)
def _nobody_waits() -> Iterator[None]:
    waited._waited.clear()
    yield
    waited._waited.clear()


def _written_order(enter_wait_at: str, waits_for: str) -> list[str]:
    """One pass over every unit; a wait for *waits_for* starts inside *enter_wait_at*'s write."""
    order: list[str] = []
    writer = CrewLogWriter(lambda _unit: None, executor=None)

    def job(unit: str, step: int) -> None:
        order.append(f"{unit}/{step}")
        if unit == enter_wait_at and step == 0:
            waited.note_waited(waits_for, WAITS)

    async def fill() -> None:  # on a loop, so every entry is queued and none written inline
        for step in range(2):
            for unit in UNITS:
                writer.submit(
                    unit, WriteJob.append(lambda u=unit, s=step: job(u, s), "a test entry")
                )

    asyncio.run(fill())
    assert writer.flush(timeout=default_timeout())
    return order


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_waited_unit_goes_next_in_a_walk_already_under_way() -> None:
    order = _written_order("unit-1", "unit-4")
    ahead = ["unit-0", "unit-1", "unit-4", "unit-2", "unit-3", "unit-5"]
    assert order == [f"{unit}/{step}" for unit in ahead for step in range(2)]


def test_off_the_walk_keeps_its_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(edition_locks, "runtime_fabric_on", lambda: False)
    order = _written_order("unit-1", "unit-4")
    assert order == [f"{unit}/{step}" for unit in UNITS for step in range(2)]


def test_waiters_that_never_stop_at_most_double_the_walk() -> None:
    """Three units always owe a waited entry; every other unit is still reached in turn."""
    for unit in ("busy-0", "busy-1", "busy-2"):
        waited.note_waited(unit, WAITS)
    others = [f"unit-{n}" for n in range(9)]
    walk = list(waited.waited_first(others, {"busy-0", "busy-1", "busy-2"}))
    assert [unit for unit in walk if unit.startswith("unit")] == others
    assert len(walk) == 2 * len(others)
    for n, unit in enumerate(others):
        assert walk.index(unit) == 2 * n + 1
    # And the waiters take turns, so none of them waits for another's next entries.
    assert [unit for unit in walk if unit.startswith("busy")] == ["busy-0", "busy-1", "busy-2"] * 3


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_waited_units_failed_write_keeps_its_own_order() -> None:
    """The retained batch goes ahead of what the unit owes since, as for any unit."""
    order: list[str] = []
    failures = [OSError(5, "input/output error")]
    now = [0.0]

    def sleep(secs: float) -> None:
        now[0] += max(secs, 0.01)

    writer = CrewLogWriter(lambda _unit: None, executor=None, clock=lambda: now[0], sleep=sleep)

    def job(unit: str, step: int) -> None:
        if unit == "unit-4" and step == 1 and failures:
            raise failures.pop()
        order.append(f"{unit}/{step}")

    async def fill() -> None:
        for step in range(4):
            for unit in UNITS:
                writer.submit(
                    unit, WriteJob.append(lambda u=unit, s=step: job(u, s), "a test entry")
                )

    waited.note_waited("unit-4", WAITS)
    asyncio.run(fill())
    assert writer.flush(timeout=default_timeout())
    for unit in UNITS:
        assert [o for o in order if o.startswith(unit)] == [f"{unit}/{step}" for step in range(4)]


def test_a_waiter_that_gave_up_is_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    monkeypatch.setattr(waited, "time", SimpleNamespace(monotonic=lambda: now[0]))
    waited.note_waited("unit-4", WAITS)
    assert list(waited.waited_first(["unit-0"], {"unit-4"})) == ["unit-4", "unit-0"]
    now[0] += WAITS
    assert list(waited.waited_first(["unit-0"], {"unit-4"})) == ["unit-0"]
    assert waited._waited == {}


@pytest.mark.parametrize("fabric", [True, False])
def test_a_work_record_says_it_waits_only_with_the_fabric_on(
    monkeypatch: pytest.MonkeyPatch, fabric: bool
) -> None:
    from kiro_crew.crew_log import emit, emit_surfaces

    monkeypatch.setattr(edition_locks, "runtime_fabric_on", lambda: fabric)
    # Through the facade: the mirror carries each patch to every module that binds it.
    monkeypatch.setattr(emit, "enabled", lambda: True)
    monkeypatch.setattr(emit, "_submit", lambda *_a, after, **_k: after())
    assert emit_surfaces.on_work_recorded("sess-1", {"by": "w"}, timeout=default_timeout()) is False
    assert list(waited._waited) == (["sess-1"] if fabric else [])
