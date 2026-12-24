"""A chat on a server runner runs any harness: the KAS fence is for local engines only.

The fence (``check_remote_workspace_supported``) exists because only KAS lets Kiro
Crew swap its local file and shell tools for a remote workspace's. A server runner
chat's harness runs on the runner, so the check does not apply to it, and the
per-chat ``AcpClient`` arm (which cannot pipe to a runner) must not take it.
"""

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.session_handle import AcpRuntimeError
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE
from kiro_crew.coder import session_launch
from kiro_crew.config import live, paths
from kiro_crew.connected_servers import runner_engine, runner_session
from kiro_crew.providers import acp as acp_facade
from kiro_crew.providers import acp_lifecycle
from kiro_crew.providers import acp_runtime_start as start
from kiro_crew.providers import chat_share
from kiro_crew.session_environment import REMOTE_NEEDS_KAS, forget_remote_workspace

KEY = "dashboard:chat-on-runner"


@pytest.fixture(autouse=True)
def _developer_flag_on(_floor_monkeypatch):
    # Session Environments are reachable only with the developer flag.
    _floor_monkeypatch.setenv("KIROCREW_DEV_MODE", "1")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "data_home", lambda: tmp_path)
    section = SimpleNamespace(coder_url="", profiles=[], sprites_profiles=[], boxd_profiles=[])
    monkeypatch.setattr(live, "snapshot", lambda: SimpleNamespace(session_environments=section))
    yield session_launch.SessionEnvironmentChoices(tmp_path / "coder/session-choices.json")
    forget_remote_workspace(KEY)


def _refuse() -> None:
    raise AcpRuntimeError(REMOTE_NEEDS_KAS)


def _prepared() -> runner_session.PreparedRunnerSession:
    return runner_session.PreparedRunnerSession(
        server_id="srv",
        server_name="Server",
        url="https://server.example",
        lease_id="lease",
        session_key=KEY,
        pool_name="pool",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_id", sorted(session_launch.SERVER_RUNNER_PROVIDERS))
async def test_a_server_runner_chat_is_prepared_without_the_kas_fence(
    home, monkeypatch, provider_id
):
    home.set(KEY, "pool-1", provider_id)
    prepared = _prepared()
    from kiro_crew.connected_servers import folder_choices

    monkeypatch.setattr(runner_session, "prepare_runner_session", AsyncMock(return_value=prepared))
    monkeypatch.setattr(folder_choices, "prepare_folder_session", AsyncMock(return_value=prepared))
    assert await session_launch.prepare_for_session(KEY, before_compute=_refuse) is prepared


@pytest.mark.asyncio
async def test_a_workspace_chat_still_meets_the_kas_fence_before_any_compute(home):
    home.set(KEY, "dev")
    with pytest.raises(AcpRuntimeError, match="KAS agent backend"):
        await session_launch.prepare_for_session(KEY, before_compute=_refuse)


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", ["pool", "workspace", "local"])
async def test_a_per_chat_harness_on_a_server_runner_takes_the_runtime_arm(
    home, monkeypatch, bound
):
    if bound == "pool":
        home.set(KEY, "pool-1", session_launch.CONNECTED_SERVER_POOL_PROVIDER_ID)
    elif bound == "workspace":
        home.set(KEY, "dev")
    # Not bound anywhere: the per-chat arm, as the chat got no shared placement.
    monkeypatch.setattr(acp_lifecycle, "_chat_takes_shared_runtime", AsyncMock(return_value=False))
    provider = MagicMock(memory_mode="persistent", _disposable_work_dir=False)
    provider.is_acp_runtime_backend = False
    provider._client.backend = ACP_BACKEND_CLAUDE
    provider._client._session_key = KEY
    provider._client.ensure_ready = AsyncMock(side_effect=RuntimeError("client arm"))
    provider._start_kiro_runtime = AsyncMock(side_effect=RuntimeError("runtime arm"))
    provider._clear_default_overlay_entry = AsyncMock()
    provider._recover_effort_overlay = AsyncMock()
    expected = {"pool": "runtime arm", "workspace": REMOTE_NEEDS_KAS, "local": "client arm"}
    with pytest.raises((RuntimeError, AcpRuntimeError)) as raised:
        await acp_lifecycle.start(provider)
    assert str(raised.value) == expected[bound]


@pytest.mark.asyncio
async def test_a_claude_chat_on_a_server_runner_spawns_its_own_piped_runtime(
    home, tmp_path, monkeypatch
):
    home.set(KEY, "pool-1", session_launch.CONNECTED_SERVER_POOL_PROVIDER_ID)
    runtime = MagicMock(spawn=AsyncMock(side_effect=RuntimeError("spawn reached")))
    # A claude runtime cannot fence a workspace; a runner chat never asks it to.
    runtime.check_remote_workspace_supported = MagicMock(side_effect=_refuse)
    # Through the facade: AcpRuntime is bound by several mirrored owners.
    monkeypatch.setattr(acp_facade, "AcpRuntime", MagicMock(return_value=runtime))
    monkeypatch.setattr(
        runner_session, "prepare_runner_session", AsyncMock(return_value=_prepared())
    )
    attach = AsyncMock()
    monkeypatch.setattr(runner_engine, "attach_runner_engine", attach)
    share = AsyncMock(return_value=None)
    monkeypatch.setattr(chat_share, "resolve_chat_share", share)
    provider = MagicMock(memory_mode="persistent", _shared_scratch=tmp_path)
    provider._prejoined_chat_share = None
    provider._client.backend = ACP_BACKEND_CLAUDE
    provider._client._session_key = KEY
    provider._client._resume_session_id = ""
    with pytest.raises(RuntimeError, match="spawn reached"):
        await asyncio.wait_for(start._start_kiro_runtime_impl(provider, {}, {}), 30)
    attach.assert_awaited_once()
    assert attach.await_args.args[0] is runtime
    runtime.spawn.assert_awaited_once()
    # Never placed on a shared local process: the engine is the runner's.
    assert share.await_args.kwargs["remote_workspace"] is True


@pytest.mark.asyncio
async def test_a_fresh_runner_runtime_writes_its_relay_key_to_a_window_of_its_own(
    tmp_path, monkeypatch
):
    """The pipe's argv is built before the launch allocates scratch, so the relay
    key goes in this process's private-state directory, mounted for it alone."""
    from pathlib import Path

    from test_subagent_shared_scratch import TestSpawnersMountTheTreeWindow

    from kiro_crew import agent_scratch
    from kiro_crew.acp import runtime as runtime_mod
    from kiro_crew.acp.remote_engine import set_remote_engine

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(agent_scratch, "config_dir", lambda: home)
    written: list[Path] = []

    class Relay:
        def write_token(self, directory: Path) -> Path:
            written.append(Path(directory))
            return Path(directory) / "r.relay"

        def client_argv(self, python: str) -> list[str]:
            return [python, "-m", "kiro_crew.remote_session.client", "--pipe"]

    wrapped, stop = TestSpawnersMountTheTreeWindow._install_capture(
        monkeypatch, runtime_mod, tmp_path, "create_subprocess_limited"
    )
    runtime = runtime_mod.AcpRuntime(work_dir=tmp_path / "workspace")
    set_remote_engine(runtime, Relay())
    with pytest.raises(stop):
        await runtime.spawn()
    [key_dir] = written
    assert key_dir.parent == home / "scratch"
    assert str(key_dir) in wrapped["kwargs"]["extra_private_dirs"]  # type: ignore[index]
    assert "kiro_crew.remote_session.client" in wrapped["argv"]  # type: ignore[operator]
    assert key_dir != runtime.work_scratch_dir


def test_a_runner_chat_is_never_sent_the_servers_that_stay_on_this_computer() -> None:
    """The pipe client drops them, so a start that named one waited for it in vain."""
    from kiro_crew.acp.mcp_session_report import required_managed_servers
    from kiro_crew.acp.runtime_remote_workspace import (
        _remote_session_servers,
        _remote_workspace_agents,
    )
    from kiro_crew.connected_servers.runner_mcp_tunnel import _local_only_servers

    stays = sorted(_local_only_servers())
    servers = [{"name": name} for name in ("kirocrew-core", *stays)]
    agents = [{"id": "crew", "mcpServers": {str(s["name"]): {} for s in servers}}]

    def required(remote_engine: object) -> tuple[str, ...]:
        runtime: Any = SimpleNamespace(_remote_engine=remote_engine, _remote_workspace=None)
        sent = {
            "mcpServers": _remote_session_servers(runtime, list(servers)),
            "_meta": {"kiro": {"customAgents": _remote_workspace_agents(runtime, agents, [])}},
        }
        return required_managed_servers(sent, "crew")

    assert required(object()) == ("kirocrew-core",)
    assert set(required(None)) == {"kirocrew-core", *stays}
