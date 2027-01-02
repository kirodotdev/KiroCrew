"""The sub-agent spawn gate with the runtime fabric on and the memory gate lifted.

With the switch on, a gateway whose chats share processes lifts the spawn floor and the
macOS pressure hold by default (``limits_off.MEMORY_GATE``). The lift takes no reading
away from the gate's policy checks: a row ``spawn_async`` already committed still stops at
the memory read, so the read's re-entry vets it again after the commit's awaits
(subagent.md, *the policy gates re-run after the memory read*). And a start's pressure
hold is judged for one backend at the gate, the pick and the release: the one its process
runs on (its parent's, for a start that shares it), which the gate keeps on the queued
row. The gateway's own read (the chat pre-warm's) is lifted, and leaves a row held for
another backend as it is. Most cases here are main's scene, truly on with the lift in
force.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from admission_gate_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _close_managers,
    _TestSpawnAdmissionGateHarness,
)

import kiro_crew.subagent as subagent_mod
from kiro_crew import limits_off
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS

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


@pytest.fixture
def kas_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    """A gateway whose chats share on KAS: the pressure hold's lift is in force for a
    start on KAS and taken away for one on any other backend (``limits_off.arriving``)."""
    monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_backend_shares", lambda _backend: True)
    assert limits_off.gateway_lifted(limits_off.MEMORY_GATE), "fixture: the hold is lifted"


def _pressure_scenes():
    """Main's pressure-hold scenes, imported where a case runs one so that this module
    collects none of them."""
    from test_admission_gate_pressure_hold import TestSpawnAdmissionGatePressureHold

    return TestSpawnAdmissionGatePressureHold()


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
    monkeypatch: pytest.MonkeyPatch,
    floor_lifted: None,
    reading_lands: None,
    mode: str,
    vets: int,
) -> None:
    """Main's census (``test_the_memory_read_re_entry_is_not_a_second_submission``) on
    the lifted floor. A committed row (persistent) still stops at the read and is vetted
    again after it, still one batch submission. A spawn with no row to commit runs the
    whole gate in one pass with nothing awaited between its vet and its start, so the
    lifted floor reads nothing for it and it is vetted once. The budget has a young reading,
    as a gateway with work has: without one the gate stops for it."""
    from kiro_crew.agent_budget import AGENT_BUDGET

    monkeypatch.setattr(AGENT_BUDGET, "_measure", lambda: (100, 50, False))
    await AGENT_BUDGET.fresh_reading()
    assert not AGENT_BUDGET.below_danger_line(), "fixture: the host is above the danger line"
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


def test_a_shared_wave_held_at_the_gate_is_passed_over_at_the_pick(
    monkeypatch: pytest.MonkeyPatch, kas_gateway: None
) -> None:
    """Main's scene (``test_the_held_wave_starts_as_soon_as_our_runtime_ends``): starts
    that share a parent whose process is not known to run on KAS are held at the gate.
    The pick judges each on the backend the gate kept on its row, so it passes over them
    without re-entering the gate, and they start once our runtime ends."""
    _pressure_scenes().test_the_held_wave_starts_as_soon_as_our_runtime_ends(monkeypatch)


def test_a_shared_row_first_held_at_the_pick_is_relabelled(
    monkeypatch: pytest.MonkeyPatch, kas_gateway: None
) -> None:
    """Main's scene (``test_a_row_first_held_at_the_pick_is_relabelled``): the pick holds
    a shared row queued for capacity before the pressure began, on the gate's backend, so
    the label says why it waits and the audit carries no figure the pump never read."""
    _pressure_scenes().test_a_row_first_held_at_the_pick_is_relabelled(monkeypatch)


def test_a_shared_root_is_held_at_its_release_off_kas(
    monkeypatch: pytest.MonkeyPatch, kas_gateway: None
) -> None:
    """Main's scene (``test_a_dedicated_release_behind_a_held_shared_root_is_still_spaced``):
    the release judges a root admitted to share its parent's process on that process's
    backend, as the gate did, so it holds the root and spaces the dedicated start behind
    it."""
    _pressure_scenes().test_a_dedicated_release_behind_a_held_shared_root_is_still_spaced(
        monkeypatch
    )


def test_a_shared_root_on_a_kas_parent_is_released_under_the_lift(
    monkeypatch: pytest.MonkeyPatch, kas_gateway: None
) -> None:
    """The other side of the release: a root sharing a parent whose process runs on KAS
    takes the lift there, so the pressure hold does not keep it."""
    from kiro_crew import platform_compat
    from kiro_crew.subagent import SubagentInfo

    mgr = _TestSpawnAdmissionGateHarness()._mgr()
    mgr._agents["busy"] = SubagentInfo(id="busy", task="w", parent_session_key="sess-0", _pid=4242)
    monkeypatch.setattr(platform_compat, "memory_pressure_level", lambda: 2)
    kas = SimpleNamespace(acp_backend=ACP_BACKEND_KAS)
    monkeypatch.setattr(mgr, "_get_parent_runtime", lambda key: kas if key == "sess-1" else None)

    async def run() -> tuple[str, bool]:
        root = SubagentInfo(id="root", task="t", parent_session_key="sess-1")
        root._admitted_shared = True
        root._start_release = asyncio.get_running_loop().create_future()
        mgr._queue.append(
            {
                "_resume_id": root.id,
                "_startup_release": True,
                "_start_info": root,
                "parent_session_key": root.parent_session_key,
            }
        )
        outcome = mgr._admission._release_admitted_start_impl()
        return outcome, root._start_release.done()

    outcome, released = asyncio.run(run())
    assert (outcome, released) == ("released", True)


def test_the_pre_warm_read_leaves_a_row_held_for_another_backend(
    monkeypatch: pytest.MonkeyPatch, kas_gateway: None
) -> None:
    """A start judged on a backend that keeps the hold (Claude here) is held under
    pressure. The chat pre-warm's read is the gateway's, so it is lifted: it answers that
    no hold applies to the chat, and leaves that row's label, the hold's state and its
    episode as they are, so the pick still holds it."""
    from kiro_crew import platform_compat
    from kiro_crew.subagent import SubagentInfo
    from kiro_crew.subagent_manager.admission import fairness_fabric

    harness = _TestSpawnAdmissionGateHarness()
    mgr = harness._mgr()
    mgr._agents["busy"] = SubagentInfo(id="busy", task="w", parent_session_key="sess-0", _pid=4242)
    monkeypatch.setattr(platform_compat, "memory_pressure_level", lambda: 2)
    monkeypatch.setattr(fairness_fabric, "spawn_backend", lambda *_a, **_k: ACP_BACKEND_CLAUDE)
    info, _events, _sel = harness._spawn_capturing_queued(mgr, memory=(True, 8.0))
    assert info is not None and info.queued_reason == "memory_pressure"
    since = mgr._pressure_episode_since
    assert since is not None and mgr._pressure_hold_on

    assert mgr.memory_pressure_hold_active() is False
    assert mgr._queue_wait["sess-1"] == {"reason": "memory_pressure"}
    assert mgr._pressure_hold_on and mgr._pressure_episode_since == since
