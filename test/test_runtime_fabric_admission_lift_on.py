"""The sub-agent spawn gate with the runtime fabric on and the memory floor lifted.

With the switch on, a gateway whose chats share processes lifts the spawn floor by
default (``limits_off.MEMORY_GATE``). The lift takes no reading away from the gate's
policy checks: a row ``spawn_async`` already committed still stops at the memory read,
so the read's re-entry vets it again after the commit's awaits (subagent.md, *the
policy gates re-run after the memory read*). Each case here is main's scene, truly on
with the lift in force.
"""

from __future__ import annotations

import pytest

import kiro_crew.subagent as subagent_mod
from kiro_crew import limits_off

pytestmark = [
    pytest.mark.usefixtures("runtime_fabric_on", "healthy_host_memory"),
    pytest.mark.xdist_group("runtime_fabric_admission_lift_on"),
]


@pytest.fixture
def floor_lifted(monkeypatch: pytest.MonkeyPatch) -> None:
    """A gateway whose chats share, so the floor's default lift is in force."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.subagent_manager.admission import gate_execution

    monkeypatch.setattr(limits_off, "_shares", lambda: True)
    floor = KiroCrewConfig().agent.spawn_min_memory_gb
    assert gate_execution.floor_lifted(None, floor), "fixture: the floor is lifted"  # type: ignore[arg-type]


def _count_reads(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record each off-loop host reading the gate asks for (read off the facade)."""
    reads: list[float] = []
    real = subagent_mod._host_memory_reading_off_loop

    async def counted(min_gb: float) -> tuple[float, str]:
        reads.append(min_gb)
        return await real(min_gb)

    monkeypatch.setattr(subagent_mod, "_host_memory_reading_off_loop", counted)
    return reads


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_committed_row_is_re_vetted_after_its_awaits_with_the_floor_lifted(
    monkeypatch: pytest.MonkeyPatch, floor_lifted: None
) -> None:
    """Main's scene (``test_store_accepted_row_is_re_vetted_after_its_awaits``): the
    governance flips during the commit. The lifted floor still stops the committed row
    at the read, once, and the re-entry refuses it and fails the row."""
    from test_overload_integration_glue_spawn_queue import (
        test_store_accepted_row_is_re_vetted_after_its_awaits as mains_scene,
    )

    reads = _count_reads(monkeypatch)
    await mains_scene(monkeypatch)
    assert len(reads) == 1, reads


@pytest.mark.asyncio
@pytest.mark.timeout(60)
@pytest.mark.parametrize(("mode", "vets"), [("persistent", 2), ("incognito", 1), ("no-store", 1)])
async def test_only_a_committed_row_reads_for_its_re_vet_with_the_floor_lifted(
    monkeypatch: pytest.MonkeyPatch, floor_lifted: None, mode: str, vets: int
) -> None:
    """Main's census (``test_the_memory_read_re_entry_is_not_a_second_submission``) on
    the lifted floor. A committed row (persistent) still stops at the read and is vetted
    again after it, still one batch submission. A spawn with no row to commit runs the
    whole gate in one pass with nothing awaited between its vet and its start, so the
    lifted floor reads nothing for it and it is vetted once."""
    from test_spawn_admission_verdict_census import _PARENT, _manager, _teardown, _until

    mgr, started = await _manager(monkeypatch)
    store = mgr._taskq
    if mode == "no-store":
        mgr._taskq = None
    vetted: list[str] = []
    real_vet = subagent_mod._vet_spawn_governance

    def _vet(parent_session_key, agent, app=""):
        vetted.append(parent_session_key)
        return real_vet(parent_session_key, agent, app=app)

    monkeypatch.setattr(subagent_mod, "_vet_spawn_governance", _vet)
    reads = _count_reads(monkeypatch)
    try:
        info = await mgr.spawn_async(
            "census",
            parent_session_key=_PARENT,
            batch_id="wave",
            batch_total=2,
            _memory_mode="persistent" if mode == "no-store" else mode,
        )
        await _until(lambda: info.id in started, "the healthy start never ran")
        assert mgr._batch_submitted["wave"][0] == 1, mgr._batch_submitted
        assert vetted == [_PARENT] * vets
        assert len(reads) == vets - 1, reads
    finally:
        mgr._taskq = store
        await _teardown(mgr)
