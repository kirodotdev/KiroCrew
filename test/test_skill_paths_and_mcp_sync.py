
from __future__ import annotations

import asyncio
import json
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web

# ---------------------------------------------------------------------------
# api_sessions_restart: syncs MCP servers before restarting
# ---------------------------------------------------------------------------


def _make_restart_request():
    """Build a minimal request for api_sessions_restart."""
    state = MagicMock()
    state.sessions = MagicMock()
    state.sessions.count = 0
    state.sessions._lock = asyncio.Lock()
    state.sessions._sessions = {}
    state.sessions._pool_started = False
    state.sessions.drain_all_providers = AsyncMock(return_value=[])
    state.sessions.start_pool = AsyncMock()
    state.broadcast_ws = MagicMock()
    state.push_refresh = MagicMock()
    state.push_slots_update = MagicMock()
    state._background_tasks = set()
    state._mcp_gateway_manager = None
    request = MagicMock(spec=web.Request)
    request.app = {"state": state}
    return request


class TestApiSessionsRestartMcpBroker:
    """Apply & Restart restarts a running MCP broker before the sessions reset."""

    @pytest.fixture(autouse=True)
    def _owner_caller(self, _floor_monkeypatch):
        # The broker restarts for the owner's dashboard only; these requests are doubles.
        _floor_monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
            lambda _request: True,
        )

    @staticmethod
    def _with_broker(apply):
        request = _make_restart_request()
        state = request.app["state"]
        state._mcp_gateway_manager = MagicMock()
        state._mcp_gateway_apply = apply
        return request

    @staticmethod
    def _patches(order: list[str]):
        cfg = MagicMock()
        cfg.mcp_gateway.enabled = True
        cfg.mcp_gateway.stub_servers = ["echo", "alpha"]

        async def _reset(_request, *, wait=False):
            order.append(f"reset:wait={wait}")
            return 3

        return (
            patch("kiro_crew.dashboard.handlers.sessions._reset_all_sessions", side_effect=_reset),
            patch("kiro_crew.dashboard.handlers.sessions.sync_discovered_servers", return_value=[]),
            patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=cfg),
        )

    @pytest.mark.asyncio
    async def test_broker_restarts_before_sessions_reset(self):
        from kiro_crew.dashboard.handlers.mcp_gateway_routes import _MCP_GATEWAY_APPLY_LOCK
        from kiro_crew.dashboard.handlers.sessions import api_sessions_restart

        order: list[str] = []

        async def _apply(enabled: bool) -> dict:
            assert _MCP_GATEWAY_APPLY_LOCK.locked()
            order.append(f"broker:{enabled}")
            return {"enabled": enabled, "running": True, "ping_ok": True}

        request = self._with_broker(_apply)
        p_reset, p_sync, p_load = self._patches(order)
        with p_reset, p_sync, p_load:
            resp = await api_sessions_restart(request)

        body = json.loads(resp.body)
        assert order == ["broker:True", "reset:wait=True"]
        assert body["mcp_broker_restarted"] is True
        assert body["mcp_not_restarted"] == []
        assert body["sessions_reset"] == 3

    @pytest.mark.asyncio
    async def test_sharing_config_is_read_under_the_apply_lock(self):
        from kiro_crew.dashboard.handlers.mcp_gateway_routes import _MCP_GATEWAY_APPLY_LOCK
        from kiro_crew.dashboard.handlers.sessions import api_sessions_restart

        order: list[str] = []
        cfg = MagicMock()
        cfg.mcp_gateway.enabled = False
        cfg.mcp_gateway.stub_servers = []

        def _load():
            order.append(f"load:locked={_MCP_GATEWAY_APPLY_LOCK.locked()}")
            return cfg

        async def _apply(enabled: bool) -> dict:
            order.append(f"broker:{enabled}")
            return {"running": True, "ping_ok": True}

        request = self._with_broker(_apply)
        p_reset, p_sync, _ = self._patches(order)
        with (
            p_reset,
            p_sync,
            patch("kiro_crew.config.loader.KiroCrewConfig.load", side_effect=_load),
        ):
            await api_sessions_restart(request)

        assert order == ["load:locked=True", "broker:False", "reset:wait=True"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("result", [{"running": False}, {"running": True, "ping_ok": False}])
    async def test_broker_not_running_again_is_reported(self, result):
        from kiro_crew.dashboard.handlers.sessions import api_sessions_restart

        order: list[str] = []
        request = self._with_broker(AsyncMock(return_value=result))
        p_reset, p_sync, p_load = self._patches(order)
        with p_reset, p_sync, p_load:
            resp = await api_sessions_restart(request)

        body = json.loads(resp.body)
        assert body["mcp_broker_restarted"] is False
        assert body["mcp_not_restarted"] == ["alpha", "echo"]
        assert order == ["reset:wait=True"]

    @pytest.mark.asyncio
    async def test_broker_restart_failure_still_resets_sessions(self):
        from kiro_crew.dashboard.handlers.sessions import api_sessions_restart

        order: list[str] = []
        request = self._with_broker(AsyncMock(side_effect=RuntimeError("boom")))
        p_reset, p_sync, p_load = self._patches(order)
        with p_reset, p_sync, p_load:
            resp = await api_sessions_restart(request)

        body = json.loads(resp.body)
        assert body["mcp_broker_restarted"] is False
        assert body["mcp_not_restarted"] == ["alpha", "echo"]
        assert body["sessions_reset"] == 3
        assert order == ["reset:wait=True"]

    @pytest.mark.asyncio
    async def test_a_config_that_does_not_load_still_resets_sessions(self):
        from kiro_crew.dashboard.handlers.sessions import api_sessions_restart

        order: list[str] = []
        apply = AsyncMock()
        request = self._with_broker(apply)
        p_reset, p_sync, _ = self._patches(order)
        p_load = patch("kiro_crew.config.loader.KiroCrewConfig.load", side_effect=ValueError("bad"))
        with p_reset, p_sync, p_load:
            resp = await api_sessions_restart(request)

        body = json.loads(resp.body)
        assert body["mcp_broker_restarted"] is False
        assert body["sessions_reset"] == 3
        assert order == ["reset:wait=True"]
        apply.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_broker_leaves_it_alone(self):
        from kiro_crew.dashboard.handlers.sessions import api_sessions_restart

        order: list[str] = []
        apply = AsyncMock()
        request = self._with_broker(apply)
        request.app["state"]._mcp_gateway_manager = None
        p_reset, p_sync, p_load = self._patches(order)
        with p_reset, p_sync, p_load:
            resp = await api_sessions_restart(request)

        assert json.loads(resp.body)["mcp_broker_restarted"] is None
        apply.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_broker_that_failed_to_start_is_restarted_and_still_reported_down(self):
        """A broker that failed to start leaves no manager up, whether its start
        is retried or the rewriter gave up. The next press still goes through the
        apply, which starts it again, and says it is down."""
        from kiro_crew.dashboard.handlers.sessions import api_sessions_restart

        order: list[str] = []

        async def _apply(enabled: bool) -> dict:
            order.append(f"broker:{enabled}")
            # What the orchestrator publishes when the new start fails too.
            state._mcp_gateway_manager = None
            state._mcp_gateway_down = True
            return {"enabled": enabled, "running": False, "ping_ok": False}

        request = self._with_broker(_apply)
        state = request.app["state"]
        p_reset, p_sync, p_load = self._patches(order)
        with p_reset, p_sync, p_load:
            first = json.loads((await api_sessions_restart(request)).body)
            second = json.loads((await api_sessions_restart(request)).body)

        assert order == ["broker:True", "reset:wait=True"] * 2
        for body in (first, second):
            assert body["mcp_broker_restarted"] is False
            assert body["mcp_not_restarted"] == ["alpha", "echo"]

    def test_a_broker_start_writes_the_saved_env_not_the_old_one(self, tmp_path, monkeypatch):
        """The restart is enough only because each broker start rewrites the env
        sidecar from the spec it reads then: FOO=bar, then FOO=baz, reads baz."""
        from kiro_crew.mcp_gateway.rewriter import rewrite_agents

        monkeypatch.setattr(
            "kiro_crew.mcp_gateway.rewriter.forward_declared_env_enabled", lambda: True
        )
        source_dir = tmp_path / "agents"
        source_dir.mkdir()
        for value in ("bar", "baz"):
            server = {"command": sys.executable, "args": ["x"], "env": {"FOO": value}}
            spec = {"name": "a", "tools": ["*"], "mcpServers": {"echo": server}}
            (source_dir / "a.json").write_text(json.dumps(spec), encoding="utf-8")
            rewrite_agents(
                source_dir=source_dir,
                overlay_dir=tmp_path / "gw" / "agents",
                socket_path=tmp_path / "gw.sock",
                work_dir=tmp_path / "wd",
                sandbox_mode="auto",
                approval_mode="interactive",
                stub_servers=frozenset(["echo"]),
            )

        sidecars = list((tmp_path / "gw" / "stubs" / "env").glob("*.json"))
        assert len(sidecars) == 1
        assert json.loads(sidecars[0].read_text(encoding="utf-8"))["FOO"] == "baz"

    @pytest.mark.asyncio
    async def test_reset_waits_for_the_relaunch_when_asked(self):
        from kiro_crew.dashboard.handlers.sessions import reset_sessions

        state = _make_restart_request().app["state"]
        state.sessions.reload_provider_factory = AsyncMock()
        state.sessions.drain_warm_pool = AsyncMock(return_value=[])

        await reset_sessions(state, wait=True)

        state.sessions.start_pool.assert_awaited_once_with(blocking=False)
        state.broadcast_ws.assert_called_with("sessions_restarting", {"status": "ready"})


class TestApiSessionsRestartMcpSync:
    """Verify MCP sync runs before session restart."""

    @pytest.mark.asyncio
    async def test_syncs_new_servers_before_restart(self):
        """The serialized sync should run and the count appear in the response."""
        from kiro_crew.dashboard.handlers.sessions import api_sessions_restart

        fake_server = MagicMock()
        request = _make_restart_request()

        with (
            patch("kiro_crew.dashboard.handlers.sessions._reset_all_sessions", new_callable=AsyncMock, return_value=2),
            patch("kiro_crew.dashboard.handlers.sessions.sync_discovered_servers", return_value=[fake_server]),
        ):
            resp = await api_sessions_restart(request)

        body = json.loads(resp.body)
        assert body["mcp_synced"] == 1
        assert body["sessions_reset"] == 2

    @pytest.mark.asyncio
    async def test_sync_failure_does_not_block_restart(self):
        """If MCP sync raises, restart must still proceed — but the reset must
        NOT be marked as applied (the on-disk config may still be stale, so
        clearing the staleness banner would acknowledge a change never applied)."""
        from kiro_crew.dashboard.handlers.sessions import api_sessions_restart

        request = _make_restart_request()

        with (
            patch("kiro_crew.dashboard.handlers.sessions._reset_all_sessions", new_callable=AsyncMock, return_value=1) as reset,
            patch("kiro_crew.dashboard.handlers.sessions.sync_discovered_servers", side_effect=RuntimeError("boom")),
        ):
            resp = await api_sessions_restart(request)

        body = json.loads(resp.body)
        assert body["sessions_reset"] == 1
        assert body["mcp_synced"] == 0
        assert body["mcp_sync_ok"] is False
        reset.assert_awaited_once_with(request, wait=True)

    @pytest.mark.asyncio
    async def test_no_servers_to_sync(self):
        """When nothing needed syncing, synced count is 0 (and restart still runs)."""
        from kiro_crew.dashboard.handlers.sessions import api_sessions_restart

        request = _make_restart_request()

        with (
            patch("kiro_crew.dashboard.handlers.sessions._reset_all_sessions", new_callable=AsyncMock, return_value=0),
            patch("kiro_crew.dashboard.handlers.sessions.sync_discovered_servers", return_value=[]) as mock_sync,
        ):
            resp = await api_sessions_restart(request)

        body = json.loads(resp.body)
        assert body["mcp_synced"] == 0
        mock_sync.assert_called_once()

    @pytest.mark.asyncio
    async def test_multiple_servers_synced(self):
        """Multiple discovered servers should all be counted."""
        from kiro_crew.dashboard.handlers.sessions import api_sessions_restart

        request = _make_restart_request()
        servers = [MagicMock(), MagicMock(), MagicMock()]

        with (
            patch("kiro_crew.dashboard.handlers.sessions._reset_all_sessions", new_callable=AsyncMock, return_value=1),
            patch("kiro_crew.dashboard.handlers.sessions.sync_discovered_servers", return_value=servers),
        ):
            resp = await api_sessions_restart(request)

        body = json.loads(resp.body)
        assert body["mcp_synced"] == 3


# ---------------------------------------------------------------------------
# NOTE: The former TestInjectSkillPathsPreservesFlagValues class was removed.
# It covered builder-mcp flag injection (--include-tool-tags / --exclude-tools
# for @builder-mcp) and AIM skill-path injection via the agent.py helpers
# _inject_skill_paths / _ensure_flag_values / _inject_builder_mcp_flags. That
# machinery is Amazon-internal and was removed from the public fork: the default
# agent config does not inject @builder-mcp or AIM skill paths, so the helpers
# and their tests do not apply.
# ---------------------------------------------------------------------------
