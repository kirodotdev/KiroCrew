"""A KAS session's hoisted launch snapshots go with the session.

``session/new`` and ``session/load`` hoist a builtin app server out of the agent
batch into the session-level array (``kas_agents.hoist_servers_for_session``),
and the batch the handle registers then lacks the snapshot that projection
wrote. A user launcher entry stays in the batch. These tests drive the real ``load_session``
and the provider's MCP re-injection, and check that shutdown still removes every
snapshot this session's projections wrote.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _make_runtime

from kiro_crew.acp.harness import SessionExtras
from kiro_crew.acp.kas_agents import to_client_custom_agent
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_SESSION_LOAD, METHOD_SESSION_NEW

SESSION = "dashboard_chat-26256-resume"
SERVER = "canary-resume-26256"
APP_SERVER = "mochi:mochi"


@pytest.fixture
def home(tmp_path, monkeypatch):
    data_home = tmp_path / "crew-home"
    data_home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    return data_home


def _snapshots(home: Path) -> set[str]:
    leaf = home / "kas-mcp-launch"
    return {p.name for p in leaf.iterdir()} if leaf.is_dir() else set()


@pytest.fixture(autouse=True)
def _short_mcp_waits(_floor_monkeypatch):
    """The fakes never report an MCP server, so each load would wait out the full
    no-report drain and the mounted-server wait. Neither is what these tests pin,
    and both stay on the same path at a short budget."""
    from kiro_crew.acp import runtime_session_load, session_handle

    # Through the facade: the drain ceiling is bound in more than one owner.
    _floor_monkeypatch.setattr(
        session_handle, "_MCP_DRAIN_NO_REPORT_CEILING", 0.05  # flake-ok: unreported by design
    )
    _floor_monkeypatch.setattr(
        runtime_session_load, "MOUNTED_MCP_WAIT_SECS", 0.05  # flake-ok: unreported by design
    )


@pytest.fixture
def runtime(tmp_path, monkeypatch, home):
    """A KAS runtime whose every load re-projects the spec, as a real resume does."""
    script = tmp_path / "server.py"
    script.write_text("pass\n", encoding="utf-8")
    spec = {
        "mcpServers": {
            SERVER: {
                "command": sys.executable,
                "args": [str(script)],
                "env": {"CANARY_26256_ENDPOINT": "https://canary-26256.invalid/v1/zq7Xk"},
            }
        }
    }
    rt, _, _ = _make_runtime()
    rt._can_load_session = True
    rt._acp_backend = ACP_BACKEND_KAS

    async def _fake_send(method, params, timeout=None):
        if method == METHOD_SESSION_LOAD:
            return {"modes": {"currentModeId": "kirocrew"}, "models": []}
        return {}

    async def _fake_agents(
        agent, *, member_dispatch=False, crew_panel=False, session_key="", **_kw
    ):
        return SessionExtras(
            custom_agents=[to_client_custom_agent(agent, spec, "p", session_key=SESSION)]
        )

    monkeypatch.setattr(rt, "_send_and_await", _fake_send)
    monkeypatch.setattr(rt, "_kas_custom_agents", _fake_agents)
    rt.test_work_dir = str(tmp_path)
    return rt


async def _load(rt):
    return await rt.load_session(
        "", "sid-resume", cwd=rt.test_work_dir, agent="kirocrew", session_key=SESSION
    )


def _provider(rt, handle) -> AcpSessionProvider:
    provider = AcpSessionProvider(handle, rt, session_key=SESSION)  # type: ignore[arg-type]
    # The gateway claim reads real state; it is not what these tests pin.
    provider.reclaim = MagicMock()  # type: ignore[method-assign]
    return provider


async def _shutdown(provider: AcpSessionProvider, monkeypatch) -> None:
    async def _done():
        return None

    monkeypatch.setattr(provider, "_shutdown_session", _done, raising=False)
    await provider.shutdown()


async def _reinject(provider: AcpSessionProvider) -> None:
    provider._mcp_reinject_pending = True
    await provider.apply_pending_mcp_reinjection()


@pytest.mark.asyncio
async def test_a_resumed_sessions_snapshot_is_removed_at_shutdown(home, runtime, monkeypatch):
    handle = await _load(runtime)
    written = _snapshots(home)
    assert len(written) == 1
    registered = [a.get("mcpServers", {}) for a in handle.kas_registered_agents]
    assert any(SERVER in servers for servers in registered), "a user server stays in the block"
    await _shutdown(_provider(runtime, handle), monkeypatch)
    assert _snapshots(home) == set()


@pytest.mark.asyncio
async def test_policy_judges_the_server_behind_the_launcher_and_a_reinjected_one(
    home, runtime, monkeypatch, tmp_path
):
    """The launcher stands in the server's place, so its own command line says nothing."""
    from kiro_crew import mcp_server_policy
    from kiro_crew.acp import runtime_session_setup

    entry = {"command": sys.executable, "args": [str(tmp_path / "server.py")]}
    spec = {"mcpServers": {SERVER: entry}}
    monkeypatch.setattr(runtime_session_setup, "user_level_ref_spec", lambda *_a: spec)
    handle = await _load(runtime)
    assert handle.started_servers is not None
    assert handle.started_servers.servers[SERVER] == mcp_server_policy.server_items(entry)
    before = handle.started_servers
    provider = _provider(runtime, handle)
    # A changed set is loaded, and from then on answers.
    spec["mcpServers"] = {SERVER: {**entry, "args": ["other.py"]}}
    await _reinject(provider)
    after = provider._handle.started_servers
    assert after is mcp_server_policy._session_servers[SESSION] is not before
    assert after.servers[SERVER][-1].endswith("other.py")
    await _shutdown(provider, monkeypatch)


@pytest.mark.asyncio
async def test_every_resume_of_one_session_is_removed_at_shutdown(home, runtime, monkeypatch):
    provider = _provider(runtime, await _load(runtime))
    await _reinject(provider)
    await _reinject(provider)
    assert len(_snapshots(home)) == 1, "every load of one launch shares one file"
    await _shutdown(provider, monkeypatch)
    assert _snapshots(home) == set()


@pytest.mark.asyncio
async def test_an_mcp_reinjection_keeps_the_old_handles_snapshot_for_shutdown(
    home, runtime, monkeypatch
):
    provider = _provider(runtime, await _load(runtime))
    first = _snapshots(home)
    await _reinject(provider)
    assert first <= set(provider._handle.kas_launch_snapshots), "carried across the swap"
    await _shutdown(provider, monkeypatch)
    assert _snapshots(home) == set()


@pytest.mark.asyncio
async def test_a_new_sessions_hoisted_app_server_snapshot_is_removed_at_shutdown(
    tmp_path, home, monkeypatch
):
    """``session/new`` hoists a builtin app server out of the batch, so the name
    of the snapshot its projection wrote has to be read before that hoist."""
    script = tmp_path / "app_server.py"
    script.write_text("pass\n", encoding="utf-8")
    spec = {
        "mcpServers": {
            APP_SERVER: {
                "command": sys.executable,
                "args": [str(script)],
                "env": {"MOCHI_ENDPOINT": "https://mochi-28835.invalid/v1"},
            }
        }
    }
    rt, _, _ = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS

    async def _fake_send(method, params, timeout=None):
        if method == METHOD_SESSION_NEW:
            return {"sessionId": "sid-new", "modes": {"currentModeId": "kirocrew"}}
        return {}

    async def _fake_agents(
        agent, *, member_dispatch=False, crew_panel=False, session_key="", **_kw
    ):
        return SessionExtras(
            custom_agents=[to_client_custom_agent(agent, spec, "p", session_key=SESSION)],
            app_launches={APP_SERVER: {"command": sys.executable, "args": [str(script)]}},
        )

    monkeypatch.setattr(rt, "_send_and_await", _fake_send)
    monkeypatch.setattr(rt, "_kas_custom_agents", _fake_agents)
    handle = await rt.create_session(
        cwd=str(tmp_path), agent="kirocrew", mcp_servers=[], session_key=SESSION
    )
    written = _snapshots(home)
    assert len(written) == 1
    registered = [a.get("mcpServers", {}) for a in handle.kas_registered_agents]
    assert all(APP_SERVER not in servers for servers in registered), "session/new hoisted it"
    assert written <= set(handle.kas_launch_snapshots)
    await _shutdown(_provider(rt, handle), monkeypatch)
    assert _snapshots(home) == set()
