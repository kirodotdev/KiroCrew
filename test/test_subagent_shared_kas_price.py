"""A sub-agent that joins its parent's KAS process is priced at one more session.

The spawn gate priced a start that shares its parent's runtime at the dedicated
projection less the kiro-cli process it skips (about 0.65 GiB unlearned), while one
more session on a live KAS engine costs the agent budget's measured figure. On a
host with 16 GiB or less that bar never cleared and shared sub-agents starved
(a test host), and the two gates counted the same session two ways. With the runtime
fabric off the gate keeps main's price.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from admission_gate_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _close_managers,
    _TestSpawnAdmissionGateHarness,
)

import kiro_crew.subagent as subagent_mod
from kiro_crew.agent_budget import SESSION_COST_MB


def test_a_shared_start_on_a_kas_parent_costs_one_session():
    from kiro_crew.agent_budget import shared_session_price_gb

    kas = SimpleNamespace(acp_backend="kas")
    assert shared_session_price_gb(kas) == pytest.approx(SESSION_COST_MB / 1024)
    # kiro-cli starts every declared server again per session: its price stands.
    assert shared_session_price_gb(SimpleNamespace(acp_backend="kiro")) is None
    assert shared_session_price_gb(None) is None


def _gate_on(host: object) -> SimpleNamespace:
    return SimpleNamespace(_manager=SimpleNamespace(_get_parent_runtime=lambda _key: host))


def test_with_the_fabric_off_a_shared_start_on_a_kas_parent_keeps_mains_price(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.subagent_manager.admission.gate_execution import lean_price

    kas = SimpleNamespace(acp_backend="kas")
    assert lean_price(_gate_on(kas), "p", 2.0) == subagent_mod._shared_start_price_gb(2.0)


@pytest.mark.usefixtures("runtime_fabric_on")
def test_with_the_fabric_on_a_shared_start_on_a_kas_parent_costs_one_session():
    from kiro_crew.subagent_manager.admission.gate_execution import lean_price

    kas = SimpleNamespace(acp_backend="kas")
    assert lean_price(_gate_on(kas), "p", 2.0) == pytest.approx(SESSION_COST_MB / 1024)
    kiro = SimpleNamespace(acp_backend="kiro")
    assert lean_price(_gate_on(kiro), "p", 2.0) == subagent_mod._shared_start_price_gb(2.0)


#: The runtime fabric's price (``conftest_limits_on``); with it off the gate keeps main's.
@pytest.mark.usefixtures("runtime_fabric_on")
class TestSharedKasStartClearsTheFloor(_TestSpawnAdmissionGateHarness):
    @pytest.mark.parametrize("backend,admitted", [("kas", True), ("kiro", False)])
    def test_a_shared_start_clears_a_floor_a_dedicated_price_would_not(
        self, monkeypatch: pytest.MonkeyPatch, backend: str, admitted: bool
    ) -> None:
        available = 2.5  # floor 2.0: clears 2.0 + one session, not 2.0 + 0.65
        monkeypatch.setattr(subagent_mod, "session_mcp_roster_gb", lambda: 0.0)
        monkeypatch.setattr(
            subagent_mod,
            "check_memory_available",
            lambda min_gb=0.0, **_k: (available >= min_gb, available),
        )
        mgr = self._mgr()
        monkeypatch.setattr(mgr, "_sharing_plan", lambda *_a, **_k: SimpleNamespace(shared=True))
        monkeypatch.setattr(
            mgr, "_get_parent_runtime", lambda _key: SimpleNamespace(acp_backend=backend)
        )

        info, _events, _sel = self._spawn_capturing_queued(mgr, floor_gb=2.0)

        assert info is not None
        assert (info.queued_reason == "low_memory") is not admitted


class TestSharedStartOffKeepsMainsFloor(_TestSpawnAdmissionGateHarness):
    @pytest.mark.parametrize("backend", ["kas", "kiro", "claude", "codex", None])
    def test_with_the_fabric_off_a_shared_start_keeps_mains_floor(self, monkeypatch, backend):
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
        available = 2.5  # floor 2.0: main's shared price is 0.65, so this start waits
        monkeypatch.setattr(subagent_mod, "session_mcp_roster_gb", lambda: 0.0)
        monkeypatch.setattr(
            subagent_mod,
            "check_memory_available",
            lambda min_gb=0.0, **_k: (available >= min_gb, available),
        )
        mgr = self._mgr()
        monkeypatch.setattr(mgr, "_sharing_plan", lambda *_a, **_k: SimpleNamespace(shared=True))
        host = None if backend is None else SimpleNamespace(acp_backend=backend)
        monkeypatch.setattr(mgr, "_get_parent_runtime", lambda _key: host)
        info, _events, _sel = self._spawn_capturing_queued(mgr, floor_gb=2.0)
        assert info is not None and info.queued_reason == "low_memory"


#: The same judgement for the macOS pressure hold: a shared start runs on its parent's
#: process, so a Kiro CLI parent's shared start is held on a KAS gateway.
@pytest.mark.usefixtures("runtime_fabric_on")
class TestSharedStartPressureFollowsTheParent(_TestSpawnAdmissionGateHarness):
    @pytest.mark.parametrize("backend,held", [("kas", False), ("kiro", True)])
    def test_a_shared_start_is_held_by_pressure_on_a_kiro_parent(
        self, monkeypatch: pytest.MonkeyPatch, backend: str, held: bool
    ) -> None:
        from kiro_crew import platform_compat
        from kiro_crew.subagent import SubagentInfo

        monkeypatch.setattr(platform_compat, "memory_pressure_level", lambda: 2)
        monkeypatch.setattr(subagent_mod, "session_mcp_roster_gb", lambda: 0.0)
        mgr = self._mgr()
        mgr._agents["busy"] = SubagentInfo(
            id="busy", task="w", parent_session_key="sess-0", _pid=4242
        )
        monkeypatch.setattr(mgr, "_sharing_plan", lambda *_a, **_k: SimpleNamespace(shared=True))
        monkeypatch.setattr(
            mgr, "_get_parent_runtime", lambda _key: SimpleNamespace(acp_backend=backend)
        )

        info, _events, _sel = self._spawn_capturing_queued(mgr, memory=(True, 64.0), floor_gb=2.0)

        assert info is not None
        assert (info.queued_reason == "memory_pressure") is held
