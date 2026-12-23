"""A unit whose entry somebody waits for is written before the rest of a writer pass."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kiro_crew import edition_locks
from kiro_crew.crew_log import waited_units_fabric as waited
from kiro_crew.crew_log.writer import CrewLogWriter, WriteJob

UNITS = [f"unit-{n}" for n in range(6)]


@pytest.fixture(autouse=True)
def _nobody_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(waited, "_waited", {})


def _written_order(enter_wait_at: str, waits_for: str) -> list[str]:
    """One pass over every unit; a wait for *waits_for* starts inside *enter_wait_at*'s write."""
    order: list[str] = []
    writer = CrewLogWriter(lambda _unit: None, executor=None)

    def job(unit: str, step: int) -> None:
        order.append(f"{unit}/{step}")
        if unit == enter_wait_at and step == 0:
            waited.note_waited(waits_for, 60.0)

    async def fill() -> None:  # on a loop, so every entry is queued and none written inline
        for step in range(2):
            for unit in UNITS:
                writer.submit(
                    unit, WriteJob.append(lambda u=unit, s=step: job(u, s), "a test entry")
                )

    asyncio.run(fill())
    assert writer.flush(timeout=10.0)
    return order


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_waited_unit_goes_next_in_a_walk_already_under_way() -> None:
    order = _written_order("unit-1", "unit-4")
    ahead = ["unit-0", "unit-1", "unit-4", "unit-2", "unit-3", "unit-5"]
    assert order == [f"{unit}/{step}" for unit in ahead for step in range(2)]


def test_off_the_walk_keeps_its_order() -> None:
    order = _written_order("unit-1", "unit-4")
    assert order == [f"{unit}/{step}" for unit in UNITS for step in range(2)]


def test_a_waiter_that_gave_up_is_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    monkeypatch.setattr(waited, "time", SimpleNamespace(monotonic=lambda: now[0]))
    waited.note_waited("unit-4", 5.0)
    assert list(waited.waited_first(["unit-0"], {"unit-4"})) == ["unit-4", "unit-0"]
    now[0] += 5.0
    assert list(waited.waited_first(["unit-0"], {"unit-4"})) == ["unit-0"]
    assert waited._waited == {}


@pytest.mark.parametrize("fabric", [True, False])
def test_a_work_record_says_it_waits_only_with_the_fabric_on(
    monkeypatch: pytest.MonkeyPatch, fabric: bool
) -> None:
    from kiro_crew.crew_log import emit_surfaces

    monkeypatch.setattr(edition_locks, "runtime_fabric_on", lambda: fabric)
    monkeypatch.setattr(emit_surfaces, "enabled", lambda: True)
    monkeypatch.setattr(emit_surfaces, "_submit", lambda *_a, after, **_k: after())
    assert emit_surfaces.on_work_recorded("sess-1", {"by": "w"}, timeout=60.0) is False
    assert list(waited._waited) == (["sess-1"] if fabric else [])
