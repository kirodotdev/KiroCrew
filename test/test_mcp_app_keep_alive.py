"""An enabled app's shared MCP backend is not drained for being idle.

Every chat mounts an enabled app's servers. With the default idle drain, a chat
that started after the backend had sat unused for ``idle_timeout_secs`` waited for
the app's server to start again before its first turn could use it. The broker
start now adds the stubbed servers an enabled app mounts to the daemon's
keep-alive set, beside the ones the operator names in
``mcp_gateway.keep_alive_servers``. A user's own server keeps the idle drain.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_subagent_memory_bounds_concurrency import host_gb  # noqa: F401 -- fixture by import

from kiro_crew.agent_files import AGENT_FILENAME
from kiro_crew.agent_materialization import mcp_sources
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.mcp_gateway import auto_share
from kiro_crew.mcp_provenance import SOURCE_KEY

pytestmark = pytest.mark.xdist_group("mcp_gateway")

_APP_SERVER = "notes:notes"


@pytest.fixture(name="agents_dir")
def agents_dir_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    import kiro_crew.agent as agent_mod

    d = tmp_path / "agents"
    d.mkdir()
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", d)
    return d


def _installed(monkeypatch: pytest.MonkeyPatch, *sources: str) -> None:
    """The enabled apps' ``{app}:{server}`` declarations the stamp is checked against."""
    monkeypatch.setattr(
        mcp_sources,
        "_collect_app_mcp_servers",
        lambda audit=True: {s: {"command": "cat"} for s in sources},
    )


def _write_spec(agents_dir: Path, servers: dict[str, Any]) -> None:
    (agents_dir / AGENT_FILENAME).write_text(
        json.dumps({"name": "kirocrew", "mcpServers": servers}), encoding="utf-8"
    )


def test_only_stubbed_servers_an_enabled_app_mounts_are_kept(
    agents_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed(monkeypatch, _APP_SERVER, "quiet:quiet")
    _write_spec(
        agents_dir,
        {
            _APP_SERVER: {"command": "python3", SOURCE_KEY: _APP_SERVER},
            # The user's own server, whatever its name, carries no stamp.
            "mine": {"command": "node"},
            "lookalike:lookalike": {"command": "node"},
            # A stamp naming an app that is not installed or not enabled.
            "gone:gone": {"command": "python3", SOURCE_KEY: "gone:gone"},
            # An enabled app's server that runs per chat has no shared backend.
            "quiet:quiet": {"command": "python3", SOURCE_KEY: "quiet:quiet"},
        },
    )

    kept = auto_share.app_servers_kept_alive(
        {_APP_SERVER, "mine", "lookalike:lookalike", "gone:gone"}
    )

    assert kept == frozenset({_APP_SERVER})


def test_no_agent_spec_keeps_nothing(agents_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _installed(monkeypatch, _APP_SERVER)

    assert auto_share.app_servers_kept_alive({_APP_SERVER}) == frozenset()


async def _start_broker(cfg: KiroCrewConfig, tmp_path: Path) -> MagicMock:
    from kiro_crew.slack import gateway as gw

    with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": "U_OWNER"}):
        orch = gw.GatewayOrchestrator(cfg, no_dashboard=True, no_crons=True, no_open=True)
    manager = MagicMock()
    manager.start = AsyncMock(return_value=False)
    with (
        patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
        patch(
            "kiro_crew.slack.gateway.rewrite_kwargs",
            side_effect=lambda _cfg, stubs: {
                "socket_path": tmp_path / "gw.sock",
                "stub_servers": stubs,
            },
        ),
        patch("kiro_crew.slack.gateway.rewrite_agents", return_value=(None, {})),
        patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager) as mgr_cls,
    ):
        await orch._init_mcp_gateway()
    # The False start leaves a start retry and the background tasks behind.
    leftover = [orch._mcp_resolve_prefetch, orch._mcp_gateway_start_retry]
    leftover.extend(orch._background_tasks)
    for task in leftover:
        task.cancel()
    await asyncio.gather(*leftover, return_exceptions=True)
    return mgr_cls.call_args.args[0]


@pytest.mark.asyncio
async def test_the_daemon_keeps_app_servers_beside_the_named_ones(
    tmp_path: Path, host_gb, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    host_gb(40.0)
    cfg = KiroCrewConfig()
    cfg.mcp_gateway.stub_servers = ["signin", "mine", _APP_SERVER]
    cfg.mcp_gateway.keep_alive_servers = ["signin"]
    seen: list[frozenset[str]] = []

    def _app_kept(stubs: frozenset[str]) -> frozenset[str]:
        seen.append(frozenset(stubs))
        return frozenset({_APP_SERVER})

    monkeypatch.setattr(auto_share, "app_servers_kept_alive", _app_kept)

    spec = await _start_broker(cfg, tmp_path)

    assert seen == [frozenset({"signin", "mine", _APP_SERVER})]
    assert spec.keep_alive_servers == ("signin", _APP_SERVER)


@pytest.mark.asyncio
async def test_a_failed_app_read_keeps_only_the_named_servers(
    tmp_path: Path, host_gb, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    host_gb(40.0)
    cfg = KiroCrewConfig()
    cfg.mcp_gateway.stub_servers = ["signin", _APP_SERVER]
    cfg.mcp_gateway.keep_alive_servers = ["signin"]

    def _unreadable(_stubs: frozenset[str]) -> frozenset[str]:
        raise OSError("registry unreadable")

    monkeypatch.setattr(auto_share, "app_servers_kept_alive", _unreadable)

    spec = await _start_broker(cfg, tmp_path)

    assert spec.keep_alive_servers == ("signin",)
