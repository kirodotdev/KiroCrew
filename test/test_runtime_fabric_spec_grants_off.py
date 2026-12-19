"""With the Runtime Fabric off, a conductor's spec grants what main's grants.

``work_grant_mcp`` is the fabric's tool: off it is an unknown tool, so its grant is
left out of every spec that holds the conductor's dashboard verbs (the conductor, the
team lead, a Bot's conducting worker and a member's KAS DM session), and those
``allowedTools`` are main's.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import agent

GRANT = "@kirocrew-dashboard/work_grant_mcp"


@pytest.fixture(params=[False, True], ids=["off", "on"])
def fabric(request) -> bool:
    if request.param:
        request.getfixturevalue("runtime_fabric_on")
    else:
        request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
    return request.param


def test_the_installed_conductor_specs_grant_work_grant_mcp_only_on(fabric, tmp_path, monkeypatch):
    from kiro_crew.agent_files import CONDUCTOR_AGENT_FILENAME, TEAM_LEAD_AGENT_FILENAME
    from kiro_crew.agent_materialization import service_agents

    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: tmp_path)
    agent._install_conductor_agent()
    service_agents._install_team_lead_agent()
    for filename in (CONDUCTOR_AGENT_FILENAME, TEAM_LEAD_AGENT_FILENAME):
        allowed = json.loads((tmp_path / filename).read_text())["allowedTools"]
        assert (GRANT in allowed) is fabric, filename


def test_a_conducting_workers_kit_grants_work_grant_mcp_only_on(fabric):
    from kiro_crew.mate_worker_conducts import conducting_worker_kit

    spec = conducting_worker_kit({"name": "w", "tools": ["*"], "allowedTools": []})
    assert (GRANT in spec["allowedTools"]) is fabric


def test_a_members_kas_dm_session_is_granted_work_grant_mcp_only_on(fabric):
    from test_member_dispatch_mount import MEMBER_KEY

    from kiro_crew.acp.kas_agents import to_client_custom_agent

    spec = {"tools": ["@kirocrew-core"], "allowedTools": ["@kirocrew-core"]}
    out = to_client_custom_agent("a", spec, "p", member_dispatch=True, session_key=MEMBER_KEY)
    rendered = str(out.get("permissions") or {})
    assert "session_create" in rendered
    assert ("work_grant_mcp" in rendered) is fabric
