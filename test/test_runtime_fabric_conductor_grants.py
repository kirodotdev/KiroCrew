"""``work_grant_mcp`` is granted only with the runtime fabric on.

Off, the goal conductor's, the team lead's and a member's dashboard grants are main's
tuples, and the shipped-grant history is main's. On, the goal conductor's and the
member's tuples gain the grant after ``worker_capabilities``; the pipeline and security
conductors' never do.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import agent, fabric_fields
from kiro_crew.agent_files import TEAM_LEAD_AGENT_FILENAME
from kiro_crew.agent_materialization import conductor_agents, service_agents
from kiro_crew.agent_parts import spec_grants

GRANT = "@kirocrew-dashboard/work_grant_mcp"


def _mains(refs: tuple[str, ...]) -> tuple[str, ...]:
    """*refs* as main ships them (this branch's tuple may still carry the grant)."""
    return tuple(ref for ref in refs if ref != GRANT)


def _team_lead_grants(tmp_path, monkeypatch) -> list[str]:
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: tmp_path)
    service_agents._install_team_lead_agent()
    spec = json.loads((tmp_path / TEAM_LEAD_AGENT_FILENAME).read_text(encoding="utf-8"))
    return spec["allowedTools"]


@pytest.mark.parametrize("fabric", ["0", "1"])
def test_the_conductor_member_and_team_lead_grants(monkeypatch, tmp_path, fabric):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    on = fabric == "1"
    for refs in (spec_grants._CONDUCTOR_DASHBOARD_GRANTS, spec_grants._MEMBER_DASHBOARD_GRANTS):
        got = fabric_fields.granted(refs)
        main = _mains(refs)
        if on:
            assert GRANT in got
            at = got.index("@kirocrew-dashboard/worker_capabilities")
            assert got[at + 1] == GRANT
            assert tuple(r for r in got if r != GRANT) == main
        else:
            assert got == main
    assert (GRANT in conductor_agents._conductor_shipped_grants()) is on
    assert (GRANT in _team_lead_grants(tmp_path, monkeypatch)) is on


@pytest.mark.parametrize(
    "name", ["_PIPELINE_CONDUCTOR_DASHBOARD_GRANTS", "_SECURITY_CONDUCTOR_DASHBOARD_GRANTS"]
)
def test_the_pipeline_and_security_conductors_never_gain_it(monkeypatch, name):
    refs = getattr(spec_grants, name, None)
    if refs is None:
        pytest.skip(f"{name} is not defined here")
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    assert GRANT not in fabric_fields.granted(refs)


def test_the_shipped_history_is_mains_off_and_names_the_grant_on(monkeypatch):
    """Off the history is main's table; on, an install reads the grant as Crew's."""
    for name in ("kirocrew-conductor", "kirocrew-ledger-conductor"):
        assert GRANT not in conductor_agents._SHIPPED_GRANT_HISTORY[name]
    from kiro_crew.fabric_fields_on import SHIPPED_GRANTS

    assert all(
        GRANT in SHIPPED_GRANTS[n] for n in ("kirocrew-conductor", "kirocrew-ledger-conductor")
    )
