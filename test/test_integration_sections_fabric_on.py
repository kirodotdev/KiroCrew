"""``integration_sections_fabric``: the stub base and the stub-set re-resolution, fabric on.

- With sharing on, the control plane joins the stub set unless the operator turned
  its leader off: that one decision keeps the roster as written.
- When the load adopts ``mcp_gateway.enabled``'s live default in memory
  (``migration._adopt_in_memory``), the stub set is resolved again with the fabric
  on, because sharing decides whether the control plane is in it; off it is left
  as the load resolved it, as on main.
"""

from __future__ import annotations

import pytest
from config_loader_helpers import _load_from_dict

from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.integration_sections import MANAGED_STUB_FOLLOWERS, MANAGED_STUB_LEADER
from kiro_crew.config.integration_sections_fabric import stub_base_on
from kiro_crew.config.migration import _adopt_in_memory

_CONTROL_PLANE = [MANAGED_STUB_LEADER, *MANAGED_STUB_FOLLOWERS]


def test_an_operator_who_turned_the_leader_off_keeps_the_roster_as_written() -> None:
    data = {
        "enabled": True,
        "stub_servers": ["browser"],
        "stub_overrides": {MANAGED_STUB_LEADER: False},
    }
    assert stub_base_on(data) == ["browser"]


def test_sharing_on_puts_the_control_plane_after_the_roster() -> None:
    assert stub_base_on({"enabled": True, "stub_servers": ["browser"]}) == [
        "browser",
        *_CONTROL_PLANE,
    ]


def _loaded_with_enabled_off(**overrides: bool) -> KiroCrewConfig:
    gateway = {"enabled": False, "stub_servers": ["browser"], "stub_overrides": overrides}
    cfg = _load_from_dict({"mcp_gateway": gateway})
    assert cfg.mcp_gateway.stub_servers == ["browser"]  # no sharing: the roster only
    return cfg


def test_adopting_enabled_on_resolves_the_stub_set_again(runtime_fabric_on) -> None:
    cfg = _loaded_with_enabled_off()

    _adopt_in_memory(cfg, "mcp_gateway.enabled", False)

    assert cfg.mcp_gateway.enabled is True
    assert cfg.mcp_gateway.stub_servers == ["browser", *_CONTROL_PLANE]


def test_the_operator_s_leader_decision_survives_the_re_resolution(runtime_fabric_on) -> None:
    cfg = _loaded_with_enabled_off(**{MANAGED_STUB_LEADER: False})

    _adopt_in_memory(cfg, "mcp_gateway.enabled", False)

    assert cfg.mcp_gateway.stub_servers == ["browser"]


def test_off_adopting_enabled_leaves_the_stub_set_as_loaded(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    cfg = _loaded_with_enabled_off()

    _adopt_in_memory(cfg, "mcp_gateway.enabled", False)

    assert cfg.mcp_gateway.enabled is True
    assert cfg.mcp_gateway.stub_servers == ["browser"]


@pytest.mark.parametrize("leader_in_roster", [True, False])
def test_the_leader_is_listed_once(leader_in_roster: bool) -> None:
    roster = [MANAGED_STUB_LEADER, "browser"] if leader_in_roster else ["browser"]
    base = stub_base_on({"enabled": True, "stub_servers": roster})
    assert base.count(MANAGED_STUB_LEADER) == 1
