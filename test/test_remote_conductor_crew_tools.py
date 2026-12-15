"""A conductor or worker on a session environment keeps the Crew tools.

On a remote session only the built-in file and shell tools move to the
workspace; the engine and the Crew MCP servers stay on the gateway
(``set_remote_workspace``). So the shipped ``kirocrew-conductor`` and
``kirocrew-worker`` specs, put through the same rewrite a remote start applies
(``_remote_session_servers`` / ``_remote_workspace_agents``), must still mount
and grant ``kirocrew-work`` (work_brief, work_report, accept_eval) and
``kirocrew-dashboard`` (session_create/send/read), and carry no shell or file
rule that refuses a remote start.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import agent, agent_state
from kiro_crew.acp.kas_agents import to_client_custom_agent
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.runtime_remote_workspace import (
    _carries_spec_allowlist,
    _restricts_replaced_builtins,
)
from kiro_crew.agent_files import AGENT_FILENAME, CONDUCTOR_AGENT_FILENAME, WORKER_AGENT_FILENAME
from kiro_crew.config import loader
from kiro_crew.session_environment import LOCAL_ONLY_SERVERS

WORKSPACE = {"name": "workspace", "command": "bridge"}


@pytest.fixture
def shipped_specs(tmp_path, monkeypatch):
    """The conductor and worker specs as a host installs them, from the real default."""
    home = tmp_path / "home"
    specs = home / "agents"
    specs.mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("KIRO_HOME", str(home / "kiro"))
    monkeypatch.setattr(agent, "KIRO_AGENTS_DIR", specs)
    monkeypatch.setattr(agent_state, "_state_path", lambda: home / "agent_model_state.json")
    monkeypatch.setattr(agent, "_kirocrew_mcp_invocation", lambda sub: ("/r/kirocrew", [sub]))
    monkeypatch.setattr(agent, "_may_auto_approve", lambda ref: True)
    loader._invalidate_config_cache()
    (specs / AGENT_FILENAME).write_text(json.dumps(agent.build_agent_config()), encoding="utf-8")
    agent._install_conductor_agent()
    agent._install_worker_agent()
    return {
        name: json.loads((specs / filename).read_text(encoding="utf-8"))
        for name, filename in (
            ("kirocrew-conductor", CONDUCTOR_AGENT_FILENAME),
            ("kirocrew-worker", WORKER_AGENT_FILENAME),
        )
    }


def _remote_runtime() -> AcpRuntime:
    runtime = object.__new__(AcpRuntime)
    runtime._remote_workspace = {"server": WORKSPACE, "workdir": "/workspace/app"}
    return runtime


#: The Crew servers each shipped spec must keep remotely: the conductor's own
#: mount, and the worker's ledger half (``kirocrew-dashboard`` reaches a worker only
#: when the default agent mounts it, the same as on this machine).
REQUIRED = {
    "kirocrew-conductor": {"kirocrew-core", "kirocrew-work", "kirocrew-dashboard"},
    "kirocrew-worker": {"kirocrew-core", "kirocrew-work"},
}


def _granted(tools: list[str], server: str) -> bool:
    return any(t == f"@{server}" or t.startswith(f"@{server}/") for t in tools)


@pytest.mark.parametrize("name", sorted(REQUIRED))
def test_a_remote_session_keeps_every_crew_server_its_spec_mounts(shipped_specs, name):
    spec = shipped_specs[name]
    runtime = _remote_runtime()
    servers = [{"name": n, "command": "x"} for n in spec["mcpServers"]]
    projected = to_client_custom_agent(name, spec, "p")

    wire = runtime._remote_session_servers(servers)
    # No refusal: the spec carries no shell or file rule a workspace cannot enforce.
    [remote] = runtime._remote_workspace_agents([projected], wire, active_agent=projected["id"])

    sent = {s["name"] for s in wire}
    assert REQUIRED[name] <= set(spec["mcpServers"])
    assert sent == (set(spec["mcpServers"]) - LOCAL_ONLY_SERVERS) | {"workspace"}
    for server in sent - {"workspace"}:
        assert _granted(remote["tools"], server), server
    assert _granted(remote["tools"], "workspace")
    for tool in ("work_brief", "work_report"):
        assert "@kirocrew-work" in remote["tools"] or f"@kirocrew-work/{tool}" in remote["tools"]
    if name == "kirocrew-conductor":
        assert _granted(remote["tools"], "kirocrew-dashboard")
    # Local file and shell tools are gone; the workspace stands in for them.
    assert not {"fs_read", "fs_write", "execute_bash"} & set(remote["tools"])


@pytest.mark.parametrize("name", sorted(REQUIRED))
def test_the_shipped_spec_has_no_rule_that_refuses_a_remote_start(shipped_specs, name):
    projected = to_client_custom_agent(name, shipped_specs[name], "p")

    assert not _restricts_replaced_builtins(projected.get("permissions"))
    assert not _carries_spec_allowlist(projected)
