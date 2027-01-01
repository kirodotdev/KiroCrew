"""The quiet-end grant judged on the specs Kiro Crew itself writes, with no stub.

``test_gate_tiers`` stubs ``hooks._quiet_end_is_crews`` for every gate-level test.
Here the real function reads the plain agent, the Bot conductor and the Bot worker
specs the installers write, so a rule Crew adds to one of them that is not
``allow``, or a ``kirocrew-core`` entry that is not Crew's own launch, turns this red.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from kiro_crew import agent, hooks
from kiro_crew.agent_materialization import service_agents
from kiro_crew.mate_worker import MATE_WORKER_AGENT


def _install_plain() -> None:
    path = agent.kiro_agents_dir_path() / "kirocrew.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(agent.build_agent_config()), encoding="utf-8")


@pytest.mark.parametrize(
    ("name", "install"),
    [
        ("kirocrew", _install_plain),
        ("kirocrew-mate-conductor", service_agents._install_mate_conductor_agent),
        (MATE_WORKER_AGENT, service_agents._install_mate_worker_agent),
    ],
    ids=["plain-agent", "bot", "worker"],
)
def test_crews_own_specs_get_the_quiet_end(name, install, monkeypatch) -> None:
    """Each spec Crew writes passes the check as written, the Bot worker on its layers."""
    install()
    import kiro_crew.execution_context as execution

    monkeypatch.setattr(
        execution, "read_session_execution", lambda key: SimpleNamespace(member_id="m-quiet")
    )
    assert hooks._quiet_end_is_crews(name, "chat-quiet") is True
    # The same file with an authored ``ask`` keeps the card: the check read this file.
    path = agent.session_agent_spec_path(name)
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec["permissions"] = {"rules": [{"effect": "ask", "capability": "mcp", "match": ["*"]}]}
    path.write_text(json.dumps(spec), encoding="utf-8")
    assert hooks._quiet_end_is_crews(name, "chat-quiet") is False
