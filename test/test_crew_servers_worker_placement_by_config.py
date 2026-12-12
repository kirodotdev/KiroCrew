"""A confined codex or pi worker takes Kiro Crew's own servers exactly as main does.

The overlay and the placement come from ONE config: ``config.json`` is loaded, its
resolved ``stub_servers`` is handed to the rewriter as the gateway start does
(``mcp_broker``, with ``LaunchApprovals(auto=True)``), and the session array is
then taken the way each host builds it. codex and pi are enforced harnesses, so on
a host where the credential mask applies every session of theirs is confined by its
own tier (``session_confinement.uses_shared_backends``). The expected cells are what
main gives for the same config.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import codex_session_mcp_helpers
import pytest

from kiro_crew import mate_config, mate_worker
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp_backends import ACP_BACKEND_CODEX, ACP_BACKEND_PI
from kiro_crew.config import paths
from kiro_crew.config.loader import KiroCrewConfig, config_path
from kiro_crew.mate_worker import MATE_WORKER_AGENT
from kiro_crew.mcp_gateway import crew_placement
from kiro_crew.mcp_gateway.hashing import expand_stub_flags
from kiro_crew.mcp_gateway.launch_approval import LaunchApprovals
from kiro_crew.mcp_gateway.rewriter import rewrite_agents
from kiro_crew.members_parts import member_sessions

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

agents_dir = codex_session_mcp_helpers.agents_dir
KEY = "worker:own"
WORK, CORE = "kirocrew-work", "kirocrew-core"
CONFIGS = {
    "default": {},
    "roster-core": {"mcp_gateway": {"stub_servers": [CORE]}},
    "override-work": {"mcp_gateway": {"stub_overrides": {WORK: True}}},
}
#: config -> (kirocrew-work, kirocrew-core), the same for every codex and pi worker.
#: On codex and pi an identity-bound server other than core/cron is never mounted
#: from the spec, so with nothing routed kirocrew-work is on neither side, as on main.
MAIN = {
    "default": ("neither", "spec"),
    "roster-core": ("stub", "stub"),
    "override-work": ("stub", "spec"),
}
SESSIONS = ["codex-runtime", "codex-client", "pi"]


@pytest.fixture
def confining_host(monkeypatch):
    """A host whose sandbox applies the credential mask, as CI's does."""
    from kiro_crew import sandbox_spawn

    monkeypatch.setattr(sandbox_spawn, "credential_mask_applies", lambda mode: True)


def _install(agents_dir, tmp_path, monkeypatch, config):
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config), encoding="utf-8")
    mates = tmp_path / "mates"
    mates.mkdir()
    base = {
        "name": MATE_WORKER_AGENT,
        "prompt": "Worker",
        "tools": [f"@{WORK}", f"@{CORE}"],
        "mcpServers": {
            WORK: {"command": "/opt/kirocrew", "args": ["mcp-work"]},
            CORE: dict(codex_session_mcp_helpers._CORE),
        },
    }
    (mates / f"{MATE_WORKER_AGENT}.json").write_text(json.dumps(base), encoding="utf-8")
    monkeypatch.setattr(paths, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr(mate_worker, "mate_file_for_member", lambda member, config=None: None)
    monkeypatch.setattr(mate_config, "crewmate_file_on_record", lambda mate_id: False)
    monkeypatch.setattr(mate_worker, "globally_disabled_refs", lambda names: [])
    record = SimpleNamespace(
        selection_kind="template", template_id=MATE_WORKER_AGENT, member_id="bot"
    )
    monkeypatch.setattr("kiro_crew.execution_context.read_session_execution", {KEY: record}.get)
    monkeypatch.setattr(member_sessions, "_CREWMATE_WORKER_SLOTS", {KEY})
    overlay = tmp_path / "overlay"
    rewrite_agents(
        source_dir=agents_dir,
        overlay_dir=overlay,
        socket_path=tmp_path / "gateway.sock",
        work_dir=tmp_path,
        stub_servers=frozenset(KiroCrewConfig.load().mcp_gateway.stub_servers),
        mate_source_dir=mates,
        approvals=LaunchApprovals(auto=True),
    )
    return overlay


def _side(servers: list[dict], name: str) -> str:
    """``stub``, ``spec`` or ``neither``; ``spec+stub`` when both sides carry *name*."""
    kinds = sorted(
        "stub" if "--server" in expand_stub_flags(e.get("args") or []) else "spec"
        for e in servers
        if e.get("name") == name
    )
    return "+".join(kinds) or "neither"


def _array(kind: str, overlay, tmp_path) -> list[dict]:
    if kind == "codex-runtime":
        runtime = AcpRuntime(work_dir=str(tmp_path), acp_backend=ACP_BACKEND_CODEX)
        runtime._mcp_gateway_overlay = str(overlay)
        assert crew_placement.session_confined(runtime)
        return asyncio.run(
            runtime._mirrored_session_mcp(
                MATE_WORKER_AGENT, work_dir=tmp_path, session_key=KEY, channel_id="c-1"
            )
        ).servers
    backend = ACP_BACKEND_PI if kind == "pi" else ACP_BACKEND_CODEX
    client = AcpClient(work_dir=tmp_path, agent=MATE_WORKER_AGENT, acp_backend=backend)
    client._session_key = KEY
    client._mcp_gateway_overlay = str(overlay)
    assert crew_placement.session_confined(client)
    try:
        if kind == "pi":
            client.member_context = True
            client._session_mcp_cache = client._resolve_session_mcp_servers()
            return [*client._session_mcp_servers(), *client._pooled_mcp_servers()]
        return client._resolve_session_mcp_servers()
    finally:
        client._reset_state()


@pytest.mark.parametrize("kind", SESSIONS)
@pytest.mark.parametrize("config", list(CONFIGS))
def test_a_confined_codex_or_pi_worker_places_crew_servers_as_main(
    agents_dir, tmp_path, monkeypatch, confining_host, config, kind
):
    overlay = _install(agents_dir, tmp_path, monkeypatch, CONFIGS[config])
    servers = _array(kind, overlay, tmp_path)
    assert (_side(servers, WORK), _side(servers, CORE)) == MAIN[config]


@pytest.mark.parametrize("kind", ["codex-runtime", "codex-client"])
def test_default_config_confined_codex_worker_has_no_work_stub_as_main(
    agents_dir, tmp_path, monkeypatch, confining_host, kind
):
    """The sharing default routes kirocrew-work in the overlay; main's rule does not."""
    overlay = _install(agents_dir, tmp_path, monkeypatch, {})
    assert WORK in KiroCrewConfig.load().mcp_gateway.stub_servers
    assert _side(_array(kind, overlay, tmp_path), WORK) == "neither"
