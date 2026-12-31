"""A conductor's worker on claude runs only the servers Crew sends it.

A ``kirocrew-worker`` session gets ``strictMcpConfig``, so the user's own
``~/.claude.json`` servers, the work folder's ``.mcp.json`` and plugins' servers stay
out. The key is the agent name, not the session key: a warm-pool child starts with
none. A chat a person opens on another agent keeps the adapter's default.
"""

from __future__ import annotations

import pytest
from acp_session_mcp_helpers import _installed_claude_adapter_version  # noqa: F401
from acp_session_mcp_helpers import _no_ambient_pin_setting  # noqa: F401
from acp_session_mcp_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401
from acp_session_mcp_helpers import _adapter_transport, _by_name, _write_spec

from kiro_crew import members
from kiro_crew.acp import session_mcp
from kiro_crew.acp.client import ClaudeAcpClient
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE

_WORKER = "kirocrew-worker"
_DASHBOARD_KEY = "dashboard_chat-worker-1"


def _options(client: ClaudeAcpClient) -> dict:
    return client._claude_session_meta()["claudeCode"]["options"]


@pytest.mark.parametrize("session_key", [_DASHBOARD_KEY, None], ids=["dashboard", "pooled"])
def test_a_conductors_worker_keeps_the_harness_own_servers_out(tmp_path, session_key) -> None:
    client = ClaudeAcpClient(
        work_dir=tmp_path, agent=_WORKER, acp_backend=ACP_BACKEND_CLAUDE, session_key=session_key
    )

    assert _options(client).get("strictMcpConfig") is True


@pytest.mark.parametrize("agent", ["kirocrew", "kirocrew-team-lead"])
def test_a_chat_a_person_opens_on_another_agent_keeps_its_own_servers(tmp_path, agent) -> None:
    client = ClaudeAcpClient(
        work_dir=tmp_path, agent=agent, acp_backend=ACP_BACKEND_CLAUDE, session_key=_DASHBOARD_KEY
    )

    assert "strictMcpConfig" not in _options(client)


def test_a_bots_worker_session_is_unchanged(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(members, "is_crewmate_worker_session", lambda key: key == _DASHBOARD_KEY)
    client = ClaudeAcpClient(
        work_dir=tmp_path,
        agent="kirocrew",
        acp_backend=ACP_BACKEND_CLAUDE,
        session_key=_DASHBOARD_KEY,
    )

    assert _options(client).get("strictMcpConfig") is True


def test_a_spawned_sub_agent_session_is_unchanged(tmp_path) -> None:
    client = ClaudeAcpClient(
        work_dir=tmp_path,
        agent="kirocrew",
        acp_backend=ACP_BACKEND_CLAUDE,
        session_key="subagent:abc123",
    )

    assert _options(client).get("strictMcpConfig") is True


@pytest.mark.asyncio
async def test_the_workers_spec_and_crew_servers_still_mount(
    tmp_path, agents_dir, monkeypatch
) -> None:
    """The servers Crew sends ride the wire array, which strict mode keeps."""
    # The worker mirror's freshness gate is not under test: the spec is read as written.
    monkeypatch.setattr(session_mcp, "require_fresh_derived_spec", lambda _a, _w: None)
    _write_spec(
        agents_dir,
        name=_WORKER,
        servers={
            "kirocrew-core": {"command": "/opt/kirocrew", "args": ["mcp-core"]},
            "kirocrew-work": {"command": "/opt/kirocrew", "args": ["mcp-work"]},
            "foo": {"command": "/bin/foo"},
        },
        tools=["@kirocrew-core", "@kirocrew-work", "@foo"],
    )
    client = ClaudeAcpClient(
        work_dir=tmp_path, agent=_WORKER, acp_backend=ACP_BACKEND_CLAUDE, session_key=_DASHBOARD_KEY
    )
    client._write_claude_local_settings()
    sent, killed = _adapter_transport(client, monkeypatch, started_mode="default")

    await client._initialize_session()

    params = dict(sent)["session/new"]
    mounted = _by_name(params["mcpServers"])
    assert {"kirocrew-core", "kirocrew-work", "foo"} <= set(mounted)
    assert killed == []
