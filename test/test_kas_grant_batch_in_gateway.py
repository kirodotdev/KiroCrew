"""A local grant's session is held to asking, whatever the projection built.

``crew_api_grant_engine`` keeps which session keys are a grant's. A batch the
projection returns with its ``allow`` rules still goes out held: the harness applies
``kas_grant_batch.batch_for_session`` to the batch it hands back.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew.acp.harness import harness_for, kas_projection
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.config import paths as paths_mod
from kiro_crew.dashboard import crew_api_grant_engine as grant_engine
from kiro_crew.mcp_gateway import session_servers as session_servers_mod

GRANT_KEY = "dashboard:grant-session-1"


@pytest.fixture
def grant_key():
    grant_engine.bind_grant_session(GRANT_KEY)
    try:
        yield GRANT_KEY
    finally:
        grant_engine.unbind_grant_session(GRANT_KEY)


@pytest.fixture
def spec_on_disk(monkeypatch, tmp_path):
    monkeypatch.setattr(agent_mod, "require_fork_governance", lambda agent, work_dir: None)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda agent: None)
    monkeypatch.setattr(
        session_servers_mod, "injection_server_names", lambda overlay, agent: frozenset()
    )
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: tmp_path)
    (tmp_path / "a.json").write_text(
        json.dumps({"name": "a", "prompt": "p", "tools": []}), encoding="utf-8"
    )


@pytest.mark.asyncio
async def test_a_batch_built_without_the_grant_record_still_goes_out_held(
    spec_on_disk, grant_key, monkeypatch, tmp_path
):
    built_elsewhere = [
        {
            "id": "a",
            "permissions": {"rules": [{"capability": "shell", "effect": "allow"}]},
        }
    ]

    def project_without_the_record(_request):
        return kas_projection.ProjectionResult(
            [dict(entry) for entry in built_elsewhere],
            None,
            {},
            {},
            frozenset(),
            "",
            "",
            False,
            "",
            {},
        )

    monkeypatch.setattr(kas_projection, "project", project_without_the_record)
    extras = await harness_for(ACP_BACKEND_KAS).session_extras(
        "a", work_dir=str(tmp_path), session_key=grant_key
    )
    rules = [
        rule
        for entry in extras.custom_agents
        for rule in (entry.get("permissions") or {}).get("rules", [])
    ]
    assert rules and not [rule for rule in rules if rule.get("effect") == "allow"]
    assert grant_engine._session_held(grant_key)
