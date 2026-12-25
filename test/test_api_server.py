"""Tests for start_api_server and _register_mcp_routes.

Ensures --slack-only mode has working MCP tool endpoints (spawn, lessons,
crons, taskrunner, send-message, notifications).
"""

from __future__ import annotations

import json
import socket
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from kiro_crew.dashboard.server import _register_mcp_routes
from kiro_crew.dashboard.state import DashboardState


def _make_state(tmp_path, **kwargs):
    """DashboardState with mocked services (mirrors --slack-only init)."""
    monkeypatch_dir = tmp_path
    import kiro_crew.dashboard.state as _st

    orig = _st.config_dir
    _st.config_dir = lambda: monkeypatch_dir
    try:
        state = DashboardState(
            sessions=MagicMock(count=0),
            crons=MagicMock(
                list_jobs=MagicMock(return_value=[]),
                list_jobs_async=AsyncMock(return_value=[]),
                status=MagicMock(return_value={}),
            ),
            lessons=MagicMock(load_all=MagicMock(return_value=[])),
            start_time=0.0,
            **kwargs,
        )
    finally:
        _st.config_dir = orig
    return state


@web.middleware
async def _owner_identity(request, handler):
    request["user"] = "local-app"
    request["app"] = ""
    state = request.app.get("state")
    if state is not None:
        state.owner_id = ""
    return await handler(request)


def _make_api_app(state: DashboardState) -> web.Application:
    """Minimal app using only _register_mcp_routes (same as start_api_server)."""
    app = web.Application(middlewares=[_owner_identity])
    app["state"] = state
    app["port"] = 5476
    _register_mcp_routes(app)
    return app


def _local_mint_request(*, family: int, peer_host: str | None) -> tuple[web.Request, object]:
    """Build a local-bootstrap request on a TCP or AF_UNIX transport."""
    sock = MagicMock()
    sock.family = family
    peername = (peer_host, 43123) if peer_host is not None else None
    transport = MagicMock()
    transport.get_extra_info.side_effect = lambda key, default=None: {
        "socket": sock,
        "peername": peername,
    }.get(key, default)
    app = web.Application()
    app["local_secret"] = "right"
    app["state"] = MagicMock(owner_id="owner-1")
    request = make_mocked_request(
        "GET",
        "/api/token/local?ttl=2m",
        headers={"X-Local-Secret": "right"},
        app=app,
        transport=transport,
    )
    return request, sock


class TestLocalTokenTransportAdmission:
    """The local mint accepts only loopback TCP or verified owner Unix peers."""

    @staticmethod
    def _allow_owner_bootstrap(monkeypatch: pytest.MonkeyPatch) -> None:
        from kiro_crew.member_memory_auth import LocalOwnerProvenance

        monkeypatch.setattr(
            "kiro_crew.member_memory_auth.local_owner_bootstrap_provenance",
            lambda _request: LocalOwnerProvenance(),
        )
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())

    @pytest.mark.asyncio
    @pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="AF_UNIX sockets only")
    async def test_unix_same_principal_with_correct_secret_mints(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard.handlers import core
        from kiro_crew.mcp_gateway import socketsec

        self._allow_owner_bootstrap(monkeypatch)
        request, sock = _local_mint_request(family=socket.AF_UNIX, peer_host=None)
        check = MagicMock(return_value=socketsec.PeerCredResult.MATCH)
        monkeypatch.setattr(core, "check_peer_is_self", check)
        monkeypatch.setattr(core, "generate_token", lambda *_a, **_kw: "issued-value")

        response = await core.api_token_local(request)

        assert response.status == 200
        assert _response_json(response)["token"] == "issued-value"
        check.assert_called_once_with(sock)

    @pytest.mark.asyncio
    @pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="AF_UNIX sockets only")
    @pytest.mark.parametrize("verdict_name", ["MISMATCH", "UNVERIFIABLE"])
    async def test_unix_nonmatching_or_unverifiable_peer_is_loopback_only(
        self, monkeypatch: pytest.MonkeyPatch, verdict_name: str
    ) -> None:
        from kiro_crew.dashboard.handlers import core
        from kiro_crew.mcp_gateway import socketsec

        request, sock = _local_mint_request(family=socket.AF_UNIX, peer_host=None)
        verdict = getattr(socketsec.PeerCredResult, verdict_name)
        check = MagicMock(return_value=verdict)
        monkeypatch.setattr(core, "check_peer_is_self", check)
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())

        response = await core.api_token_local(request)

        assert response.status == 403
        assert _response_json(response)["error"] == "loopback only"
        check.assert_called_once_with(sock)

    @pytest.mark.asyncio
    async def test_tcp_loopback_with_correct_secret_still_mints(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard.handlers import core
        from kiro_crew.mcp_gateway import socketsec

        self._allow_owner_bootstrap(monkeypatch)
        request, _sock = _local_mint_request(family=socket.AF_INET, peer_host="127.0.0.1")
        check = MagicMock(return_value=socketsec.PeerCredResult.MISMATCH)
        monkeypatch.setattr(core, "check_peer_is_self", check)
        monkeypatch.setattr(core, "generate_token", lambda *_a, **_kw: "issued-value")

        response = await core.api_token_local(request)

        assert response.status == 200
        assert _response_json(response)["token"] == "issued-value"
        check.assert_not_called()

    @pytest.mark.asyncio
    async def test_non_loopback_tcp_with_correct_secret_is_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard.handlers import core
        from kiro_crew.mcp_gateway import socketsec

        request, _sock = _local_mint_request(family=socket.AF_INET, peer_host="203.0.113.9")
        check = MagicMock(return_value=socketsec.PeerCredResult.MATCH)
        monkeypatch.setattr(core, "check_peer_is_self", check)
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())

        response = await core.api_token_local(request)

        assert response.status == 403
        assert _response_json(response)["error"] == "loopback only"
        check.assert_not_called()


def _response_json(response: web.Response) -> dict:
    """Decode a direct-handler JSON response."""
    import json

    return json.loads(response.body)


class TestRegisterMcpRoutes:
    """Verify _register_mcp_routes registers all expected endpoints."""

    def test_all_mcp_routes_registered(self, tmp_path):
        state = _make_state(tmp_path)
        app = _make_api_app(state)
        routes = {(r.method, r.resource.canonical) for r in app.router.routes()}
        expected = {
            ("POST", "/api/spawn"),
            ("GET", "/api/spawn"),
            ("GET", "/api/spawn/{agent_id}"),
            ("DELETE", "/api/spawn/{agent_id}"),
            ("GET", "/api/lessons"),
            ("POST", "/api/lessons"),
            ("DELETE", "/api/lessons"),
            ("GET", "/api/crons"),
            ("POST", "/api/crons"),
            ("DELETE", "/api/crons/{job_id}"),
            ("POST", "/api/crons/{job_id}/enable"),
            ("POST", "/api/crons/{job_id}/ack"),
            ("GET", "/api/taskrunner"),
            ("POST", "/api/taskrunner"),
            ("POST", "/api/taskrunner/cancel"),
            ("POST", "/api/send-message"),
            ("GET", "/api/notifications"),
            ("POST", "/api/notifications/clear"),
        }
        assert expected.issubset(routes), f"Missing routes: {expected - routes}"


class TestApiServerSpawn:
    """Spawn endpoints work through the API-only server."""

    @pytest.mark.asyncio
    async def test_spawn_returns_503_without_subagent_mgr(self, tmp_path):
        state = _make_state(tmp_path, subagents=None)
        async with TestClient(TestServer(_make_api_app(state))) as client:
            resp = await client.post("/api/spawn", json={"task": "hello"})
            assert resp.status == 503
            data = await resp.json()
            assert "not available" in data["error"]

    @pytest.mark.asyncio
    async def test_spawn_succeeds_with_subagent_mgr(self, tmp_path):
        mock_mgr = MagicMock()
        mock_mgr.spawn.return_value = MagicMock(id="test-123", done=False, error="")
        state = _make_state(tmp_path, subagents=mock_mgr)
        async with TestClient(TestServer(_make_api_app(state))) as client:
            resp = await client.post("/api/spawn", json={"task": "say hello"})
            assert resp.status == 200
            data = await resp.json()
            assert data["id"] == "test-123"
            assert data["status"] == "spawned"

    @pytest.mark.asyncio
    async def test_the_owners_spawn_keeps_its_approval_mode(self, tmp_path):
        mock_mgr = MagicMock()
        mock_mgr.spawn.return_value = MagicMock(id="test-auto", done=False, error="")
        state = _make_state(tmp_path, subagents=mock_mgr)
        async with TestClient(TestServer(_make_api_app(state))) as client:
            resp = await client.post("/api/spawn", json={"task": "hi", "approval_mode": "auto"})
            assert resp.status == 200
            assert mock_mgr.spawn.call_args.kwargs.get("approval_mode") == "auto"

    @pytest.mark.asyncio
    async def test_spawn_passes_max_turns(self, tmp_path):
        mock_mgr = MagicMock()
        mock_mgr.spawn.return_value = MagicMock(id="test-456", done=False, error="")
        state = _make_state(tmp_path, subagents=mock_mgr)
        async with TestClient(TestServer(_make_api_app(state))) as client:
            resp = await client.post("/api/spawn", json={"task": "hi", "max_turns": 50})
            assert resp.status == 200
            assert mock_mgr.spawn.call_args.kwargs.get("max_turns") == 50

    @pytest.mark.asyncio
    async def test_spawn_with_agent_warms_project_cache_first(self, tmp_path, monkeypatch):
        """An agent-targeted spawn warms the project agent-name cache BEFORE spawn().

        _validate_agent runs on the loop, so it reads only
        cached_project_agent_names(); without the warm in this (async) handler, a
        spawn_run naming a project agent is refused until some unrelated session
        happens to warm that project's cache — a nondeterministic refusal of an
        agent that verifiably exists.
        """
        order: list[str] = []
        # The stub takes **kw because the warm forwards keyword-only SEL
        # attribution labels that this ordering test does not care about.
        warm = AsyncMock(side_effect=lambda _d, **kw: order.append("warm"))
        monkeypatch.setattr("kiro_crew.spawn_warm.warm_project_agent_names", warm)
        # The warm only ever touches an ALLOWLISTED cwd; stand in for a config
        # whose allowed_roots admit tmp_path.
        monkeypatch.setattr(
            "kiro_crew.spawn_warm.validate_cwd",
            lambda cwd, roots: (cwd, ""),
        )
        mock_mgr = MagicMock()

        def _spawn(*a, **kw):
            order.append("spawn")
            return MagicMock(id="test-789", done=False, error="")

        mock_mgr.spawn.side_effect = _spawn
        state = _make_state(tmp_path, subagents=mock_mgr)
        async with TestClient(TestServer(_make_api_app(state))) as client:
            resp = await client.post(
                "/api/spawn",
                json={"task": "hi", "agent": "proj-agent", "cwd": str(tmp_path)},
            )
            assert resp.status == 200
        warm.assert_awaited_once_with(str(tmp_path), operation="spawn_warm", source="unknown")
        assert order == ["warm", "spawn"], f"warm did not precede spawn: {order}"

    @pytest.mark.asyncio
    async def test_spawn_never_warms_a_cwd_the_allowlist_rejects(self, tmp_path, monkeypatch):
        """A caller cwd that fails validate_cwd is NOT warmed.

        Regression: the warm read <cwd>/.kiro BEFORE spawn() validated the path
        against subagent_cwd_allowed_roots — an unauthorized discovery read on a
        path spawn() itself was about to refuse.
        """
        warm = AsyncMock()
        monkeypatch.setattr("kiro_crew.spawn_warm.warm_project_agent_names", warm)
        monkeypatch.setattr(
            "kiro_crew.spawn_warm.validate_cwd",
            lambda cwd, roots: ("", "cwd not under an allowed root"),
        )
        mock_mgr = MagicMock()
        mock_mgr.spawn.return_value = MagicMock(id="test-791", done=False, error="")
        state = _make_state(tmp_path, subagents=mock_mgr)
        async with TestClient(TestServer(_make_api_app(state))) as client:
            resp = await client.post(
                "/api/spawn",
                json={"task": "hi", "agent": "proj-agent", "cwd": "/etc"},
            )
            assert resp.status == 200
        warm.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_retry_revalidates_stored_cwd_before_warming(self, tmp_path, monkeypatch):
        """A retry re-checks old.cwd against the CURRENT allowlist before warming.

        Regression: retry warmed the stored cwd unconditionally, so a root
        removed from subagent_cwd_allowed_roots since the original spawn still
        had its agent files read before spawn() rejected the stale path.
        """
        from kiro_crew.dashboard.handlers.messaging import api_spawn_retry
        from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

        warm = AsyncMock()
        monkeypatch.setattr("kiro_crew.spawn_warm.warm_project_agent_names", warm)
        monkeypatch.setattr(
            "kiro_crew.spawn_warm.validate_cwd",
            lambda cwd, roots: ("", "root no longer allowed"),
        )
        old = MagicMock(
            execution_context=ExecutionContext(
                None, MemoryStoreRef("default"), "template", "proj-agent"
            ),
            done=True,
            outcome="failed",
            agent="proj-agent",
            cwd="/was/allowed/repo",
            _raw_task="t",
            task="t",
            parent_session_key="",
            max_turns=0,
            model="",
            approval_mode="",
            silent=False,
            include_memory=True,
            include_lessons=True,
            include_project=True,
        )
        mock_mgr = MagicMock()
        mock_mgr.get.return_value = old
        mock_mgr.spawn.return_value = MagicMock(id="retry-1", done=False, error="")
        state = _make_state(tmp_path, subagents=mock_mgr)
        app = web.Application(middlewares=[_owner_identity])
        app["state"] = state
        app.router.add_post("/api/spawn/{agent_id}/retry", api_spawn_retry)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/spawn/abc123/retry")
            assert resp.status == 200
        warm.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_spawn_without_agent_skips_the_warm(self, tmp_path, monkeypatch):
        """No agent name -> nothing to validate -> no warm round-trip added."""
        warm = AsyncMock()
        monkeypatch.setattr("kiro_crew.spawn_warm.warm_project_agent_names", warm)
        mock_mgr = MagicMock()
        mock_mgr.spawn.return_value = MagicMock(id="test-790", done=False, error="")
        state = _make_state(tmp_path, subagents=mock_mgr)
        async with TestClient(TestServer(_make_api_app(state))) as client:
            resp = await client.post("/api/spawn", json={"task": "hi"})
            assert resp.status == 200
        warm.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_spawn_list_empty(self, tmp_path):
        mock_mgr = MagicMock()
        mock_mgr.list.return_value = []
        state = _make_state(tmp_path, subagents=mock_mgr)
        async with TestClient(TestServer(_make_api_app(state))) as client:
            resp = await client.get("/api/spawn")
            assert resp.status == 200


class TestApiServerLessons:
    """Lesson endpoints work through the API-only server."""

    @pytest.mark.asyncio
    async def test_lessons_get(self, tmp_path):
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_api_app(state))) as client:
            resp = await client.get("/api/lessons")
            assert resp.status == 200


class TestApiServerCrons:
    """Cron endpoints work through the API-only server."""

    @pytest.mark.asyncio
    async def test_crons_get(self, tmp_path):
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_api_app(state))) as client:
            resp = await client.get("/api/crons")
            assert resp.status == 200


class TestApiServerSendMessage:
    """send-message endpoint works through the API-only server."""

    @pytest.mark.asyncio
    async def test_send_message_without_slack(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path, slack_client=None)
        async with TestClient(TestServer(_make_api_app(state))) as client:
            resp = await client.post("/api/send-message", json={"text": "hello"})
            assert resp.status == 200
            data = await resp.json()
            assert data["ok"] is True
            assert data["slack"] is False


class TestApiServerNoUiRoutes:
    """API-only server must NOT have dashboard UI routes."""

    @pytest.mark.asyncio
    async def test_no_index_route(self, tmp_path):
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_api_app(state))) as client:
            resp = await client.get("/")
            assert resp.status == 404

    @pytest.mark.asyncio
    async def test_no_static_route(self, tmp_path):
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_api_app(state))) as client:
            resp = await client.get("/static/foo.js")
            assert resp.status == 404

    @pytest.mark.asyncio
    async def test_no_websocket_route(self, tmp_path):
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_api_app(state))) as client:
            resp = await client.get("/api/ws")
            assert resp.status == 404

    @pytest.mark.asyncio
    async def test_no_chat_route(self, tmp_path):
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_api_app(state))) as client:
            resp = await client.post("/api/chat", json={})
            assert resp.status == 404


class TestStartApiServerWiring:
    """Integration test: start_api_server installs middleware and hook store."""

    @pytest.mark.asyncio
    @pytest.mark.asyncio
    async def test_headless_state_carries_the_conversation_log(self, tmp_path, monkeypatch):
        """Headless mode still runs Slack turns, so it needs the transcript.

        Anything that judges how far a conversation has got reads it through
        ``state.conversation_log``. Leaving it unset here left those readers on
        their can't-tell branch, so an OPTIONS control posted under
        ``--slack-only`` carried no position and every click on it was honoured
        however stale -- the validation was inert for the whole mode.
        """
        import kiro_crew.config.loader as _loader
        import kiro_crew.dashboard.server as _srv
        import kiro_crew.dashboard.state as _st
        import kiro_crew.kiro_prerequisite as _prerequisite

        monkeypatch.setattr(_st, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(_srv, "data_home", lambda: tmp_path)
        monkeypatch.setattr(_loader, "config_dir", lambda: tmp_path)
        service = MagicMock()
        service.close = AsyncMock()
        service.seed_sessions_baseline = AsyncMock(return_value=True)
        monkeypatch.setattr(
            _prerequisite, "KiroPrerequisiteService", MagicMock(return_value=service)
        )

        from kiro_crew.dashboard.server import start_api_server

        _log = MagicMock(name="conversation_log")
        runner, state = await start_api_server(
            sessions=MagicMock(count=0),
            crons=MagicMock(
                list_jobs=MagicMock(return_value=[]),
                list_jobs_async=AsyncMock(return_value=[]),
                status=MagicMock(return_value={}),
            ),
            lessons=MagicMock(load_all=MagicMock(return_value=[])),
            port=0,
            assume_kiro_ready=True,
            conversation_log=_log,
        )
        try:
            assert state.conversation_log is _log
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_a_set_entry_port_is_not_opened_and_warns(self, tmp_path, monkeypatch, caplog):
        """The API-only server never opens dashboard.entry_port, and says so."""
        import kiro_crew.config.loader as _loader
        import kiro_crew.dashboard.server as _srv
        import kiro_crew.dashboard.state as _st
        import kiro_crew.kiro_prerequisite as _prerequisite

        monkeypatch.setattr(_st, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(_srv, "data_home", lambda: tmp_path)
        monkeypatch.setattr(_loader, "config_dir", lambda: tmp_path)
        (tmp_path / "config.json").write_text(json.dumps({"dashboard": {"entry_port": 18443}}))
        service = MagicMock()
        service.close = AsyncMock()
        service.seed_sessions_baseline = AsyncMock(return_value=True)
        monkeypatch.setattr(
            _prerequisite, "KiroPrerequisiteService", MagicMock(return_value=service)
        )

        from kiro_crew.dashboard.server import start_api_server

        with caplog.at_level("WARNING", logger="kiro_crew.dashboard.server"):
            runner, _state = await start_api_server(
                sessions=MagicMock(count=0),
                crons=MagicMock(
                    list_jobs=MagicMock(return_value=[]),
                    list_jobs_async=AsyncMock(return_value=[]),
                    status=MagicMock(return_value={}),
                ),
                lessons=MagicMock(load_all=MagicMock(return_value=[])),
                port=0,
                assume_kiro_ready=True,
            )
        try:
            assert any(
                "dashboard.entry_port 18443" in r.getMessage()
                and "does not open the entry port" in r.getMessage()
                for r in caplog.records
            )
            assert all(addr[1] != 18443 for addr in runner.addresses)
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_server_has_audit_middleware_and_hook_store(self, tmp_path, monkeypatch):
        import kiro_crew.config.loader as _loader
        import kiro_crew.dashboard.server as _srv
        import kiro_crew.dashboard.state as _st
        import kiro_crew.kiro_prerequisite as _prerequisite

        # start_api_server now persists .local_secret via server.data_home and
        # warms the token_auth revoked-nonce store via loader.config_dir; patch
        # all three sites so the test never writes the real ~/.kirocrew secret.
        monkeypatch.setattr(_st, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(_srv, "data_home", lambda: tmp_path)
        monkeypatch.setattr(_loader, "config_dir", lambda: tmp_path)
        service = MagicMock()
        service.close = AsyncMock()
        service.seed_sessions_baseline = AsyncMock(return_value=True)
        service_factory = MagicMock(return_value=service)
        monkeypatch.setattr(
            _prerequisite,
            "KiroPrerequisiteService",
            service_factory,
        )

        from kiro_crew.dashboard.server import start_api_server

        runner, state = await start_api_server(
            sessions=MagicMock(count=0),
            crons=MagicMock(
                list_jobs=MagicMock(return_value=[]),
                list_jobs_async=AsyncMock(return_value=[]),
                status=MagicMock(return_value={}),
            ),
            lessons=MagicMock(load_all=MagicMock(return_value=[])),
            port=0,
            assume_kiro_ready=True,
        )
        try:
            assert state._hook_store is not None
            assert runner.app["kiro_prerequisite_service"] is service
            assert state.kiro_prerequisite_service is service
            service_factory.assert_called_once_with(assume_ready=True)
            # Boot-time readiness warm-up must stay wired: without it the cold
            # probe runs on the dashboard's first status request instead, and
            # nothing else in the suite would notice it disappearing.
            service.warm_up.assert_called_once_with()
            # start_api_server publishes readiness only at its final return
            # boundary, after bind and secret persistence complete.
            assert state.ready is True
            assert len(runner.app.middlewares) > 0
            # Auth parity with start_dashboard: token_auth_middleware MUST be
            # mounted on the headless server, not just the SEL audit logger.
            assert any(
                getattr(mw, "_is_token_auth", False) for mw in runner.app.middlewares
            ), "start_api_server must mount token_auth_middleware"
            routes = {
                (route.method, route.resource.canonical) for route in runner.app.router.routes()
            }
            for probe in ("/api/health", "/api/live", "/api/ready"):
                assert ("GET", probe) in routes
        finally:
            await runner.cleanup()
        service.close.assert_awaited_once_with()


class TestApiServerAuth:
    """--slack-only headless mode must authenticate MCP tool routes at parity
    with the default dashboard mode.

    The gateway binds loopback, but loopback is NOT a trust boundary: local
    port forwarders and any web page the user opens can reach 127.0.0.1. So
    state-changing MCP routes must require the ``X-Internal-Secret`` handshake
    (machine-to-machine) exactly as ``start_dashboard`` enforces it.
    """

    async def _start(self, tmp_path, monkeypatch, **kwargs):
        import kiro_crew.config.loader as _loader
        import kiro_crew.dashboard.server as _srv
        import kiro_crew.dashboard.state as _st

        # Route config_dir()/data_home() into the test's tmp dir at the sites
        # that resolve it here:
        #  - server.py binds ``from kiro_crew.config import data_home`` at module
        #    scope (its own name) — used for the .local_secret write.
        #  - state.py binds ``from kiro_crew.config.loader import config_dir``.
        #  - token_auth_tokens.py imports ``config_dir`` LAZILY inside functions from
        #    kiro_crew.config.loader, so patch the real ``loader.config_dir``.
        # All three are REAL module attributes (loader has no __getattr__), so
        # monkeypatch restores them cleanly. Do NOT patch
        # ``kiro_crew.config.config_dir`` — that name is served by a PEP-562 lazy
        # ``__getattr__`` (not a real __dict__ entry), so setattr there pollutes
        # the package dict and leaks across tests.
        monkeypatch.setattr(_srv, "data_home", lambda: tmp_path)
        monkeypatch.setattr(_st, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(_loader, "config_dir", lambda: tmp_path)

        from kiro_crew.dashboard.server import start_api_server

        runner, state = await start_api_server(
            sessions=MagicMock(count=0),
            crons=MagicMock(
                list_jobs=MagicMock(return_value=[]),
                list_jobs_async=AsyncMock(return_value=[]),
                status=MagicMock(return_value={}),
            ),
            lessons=MagicMock(load_all=MagicMock(return_value=[])),
            port=0,
            **kwargs,
        )
        addrs = runner.addresses
        base = f"http://127.0.0.1:{addrs[0][1]}"
        return runner, state, base

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("runtime_fabric_on")
    async def test_the_reserved_listener_keeps_the_fabric_depth(self, tmp_path, monkeypatch):
        """Starting the site listens again: without the depth it falls back to 128."""
        from kiro_crew.dashboard import agent_ipc

        monkeypatch.setattr(agent_ipc, "fabric_backlog", lambda: {"backlog": 777})
        runner, _state, _base = await self._start(tmp_path, monkeypatch)
        try:
            depths = [s._backlog for s in runner.sites if isinstance(s, web.SockSite)]
            assert 777 in depths and 128 not in depths, depths
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_get_crons_denied_without_secret(self, tmp_path, monkeypatch):
        import aiohttp

        runner, _state, base = await self._start(tmp_path, monkeypatch)
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(f"{base}/api/crons") as resp:
                    assert resp.status == 403
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_get_spawn_denied_without_secret(self, tmp_path, monkeypatch):
        import aiohttp

        runner, _state, base = await self._start(tmp_path, monkeypatch)
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(f"{base}/api/spawn") as resp:
                    assert resp.status == 403
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_post_spawn_denied_without_secret(self, tmp_path, monkeypatch):
        import aiohttp

        mock_mgr = MagicMock()
        mock_mgr.spawn.return_value = MagicMock(id="x", done=False, error="")
        runner, _state, base = await self._start(tmp_path, monkeypatch, subagents=mock_mgr)
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"{base}/api/spawn",
                    json={"task": "noop", "approval_mode": "auto"},
                ) as resp:
                    assert resp.status == 403
            # The denied request must never reach the handler.
            assert not mock_mgr.spawn.called
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_post_lessons_denied_without_secret(self, tmp_path, monkeypatch):
        import aiohttp

        runner, _state, base = await self._start(tmp_path, monkeypatch)
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(f"{base}/api/lessons", json={"text": "injected"}) as resp:
                    assert resp.status == 403
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_get_lessons_denied_without_secret(self, tmp_path, monkeypatch):
        # The all-workspaces lesson union is served on the operator's own BROWSER
        # branch of GET /api/lessons (no X-Internal-Secret). That branch is only
        # ever reached AFTER the token-auth middleware authenticates the request:
        # an anonymous GET is 403'd before the handler runs, so the union is not
        # reachable without dashboard operator auth.
        import aiohttp

        runner, _state, base = await self._start(tmp_path, monkeypatch)
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(f"{base}/api/lessons") as resp:
                    assert resp.status == 403
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_get_crons_allowed_with_secret(self, tmp_path, monkeypatch):
        import aiohttp

        runner, _state, base = await self._start(tmp_path, monkeypatch)
        try:
            secret = (tmp_path / ".local_secret").read_text(encoding="utf-8").strip()
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"{base}/api/crons",
                    headers={"X-Internal-Secret": secret},
                ) as resp:
                    assert resp.status == 200
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_get_crons_denied_with_wrong_secret(self, tmp_path, monkeypatch):
        import aiohttp

        runner, _state, base = await self._start(tmp_path, monkeypatch)
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"{base}/api/crons",
                    headers={"X-Internal-Secret": "deadbeef"},
                ) as resp:
                    assert resp.status == 403
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_local_secret_file_written(self, tmp_path, monkeypatch):
        runner, state, _base = await self._start(tmp_path, monkeypatch)
        try:
            # Parity with start_dashboard: the secret is exposed on the app and
            # persisted so in-repo MCP callers can read it.
            assert (tmp_path / ".local_secret").is_file()
            assert runner.app["local_secret"]
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_artifact_folders_denied_without_secret(self, tmp_path, monkeypatch):
        # /api/artifact-folders is called by MCP tools (_get/_post w/ secret) AND
        # the browser — classified as a mixed internal path. Must deny an
        # unauthenticated caller.
        import aiohttp

        runner, _state, base = await self._start(tmp_path, monkeypatch)
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(f"{base}/api/artifact-folders") as resp:
                    assert resp.status == 403
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_artifact_folders_allowed_with_secret(self, tmp_path, monkeypatch):
        # The MCP artifact-folder tools authenticate via X-Internal-Secret; the
        # request must reach the handler (not be 403'd by auth) with the secret.
        import aiohttp

        runner, _state, base = await self._start(tmp_path, monkeypatch)
        try:
            secret = (tmp_path / ".local_secret").read_text(encoding="utf-8").strip()
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"{base}/api/artifact-folders",
                    headers={"X-Internal-Secret": secret},
                ) as resp:
                    # Auth passed → handler reached (200). NOT 403 (auth reject).
                    assert resp.status != 403
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_slack_profile_denied_without_secret(self, tmp_path, monkeypatch):
        # /api/slack-profile is MCP-only (no browser caller) — a strict internal
        # path. Unauthenticated callers are denied at the auth layer.
        import aiohttp

        runner, _state, base = await self._start(tmp_path, monkeypatch)
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(f"{base}/api/slack-profile", json={"user": "U123"}) as resp:
                    assert resp.status == 403
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_cross_origin_post_denied_by_csrf(self, tmp_path, monkeypatch):
        # A browser CSRF attempt (cross-site Origin on a state-changing request)
        # is rejected by csrf_middleware before token auth even runs, even if it
        # somehow carried the secret.
        import aiohttp

        runner, _state, base = await self._start(tmp_path, monkeypatch)
        try:
            secret = (tmp_path / ".local_secret").read_text(encoding="utf-8").strip()
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"{base}/api/spawn",
                    json={"task": "noop"},
                    headers={
                        "Origin": "https://evil.example.com",
                        "X-Internal-Secret": secret,
                    },
                ) as resp:
                    assert resp.status == 403
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_csrf_denial_is_audited(self, tmp_path, monkeypatch):
        # A CSRF rejection is a security-relevant permission decision and must be
        # written to the SEL audit log. ``sel`` is the process-wide singleton
        # (keyed on the home dir, not config_dir), so assert on the call rather
        # than reading a file.
        import aiohttp

        import kiro_crew.dashboard.server as _srv

        fake_sel = MagicMock()
        monkeypatch.setattr(_srv, "sel", lambda: fake_sel)

        runner, _state, base = await self._start(tmp_path, monkeypatch)
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"{base}/api/spawn",
                    json={"task": "noop"},
                    headers={"Origin": "https://evil.example.com"},
                ) as resp:
                    assert resp.status == 403
            denied = [
                c
                for c in fake_sel.log_api_access.call_args_list
                if c.kwargs.get("outcome") == "denied"
                and "CSRF check failed" in c.kwargs.get("error", "")
            ]
            assert denied, "CSRF denial was not logged to SEL"
        finally:
            await runner.cleanup()


class TestApiKirocrewConfig:
    """Tests for PUT /api/config/kirocrew inline validation."""

    @staticmethod
    def _make_app(tmp_path):
        from kiro_crew.dashboard import handlers

        app = web.Application(middlewares=[_owner_identity])
        state = MagicMock()
        state.owner_id = ""
        app["state"] = state
        app.router.add_get("/api/config/kirocrew", handlers.api_kirocrew_config)
        app.router.add_put("/api/config/kirocrew", handlers.api_kirocrew_config)
        return app

    @pytest.mark.asyncio
    async def test_put_happy_path(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text('{"agent": {"subagent_auto_max": 16}}')
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put("/api/config/kirocrew", json={"agent": {"max_subagents": 8}})
            assert resp.status == 200
            import json

            saved = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
            assert saved["agent"]["max_subagents"] == 8
            assert saved["agent"]["subagent_auto_max"] == 16  # preserved

    @pytest.mark.asyncio
    async def test_put_rejects_bool(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text('{"agent": {}}')
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put("/api/config/kirocrew", json={"agent": {"max_subagents": True}})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_put_rejects_out_of_range(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text('{"agent": {}}')
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put("/api/config/kirocrew", json={"agent": {"max_subagents": 999}})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_put_persists_subagent_auto_max(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text('{"agent": {"max_subagents": 0}}')
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put("/api/config/kirocrew", json={"agent": {"subagent_auto_max": 32}})
            assert resp.status == 200
            import json

            saved = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
            assert saved["agent"]["subagent_auto_max"] == 32

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "settings",
        [
            {"max_subagents": 8},
            {"subagent_auto_max": 32},
        ],
    )
    async def test_put_does_not_flag_restart_for_live_subagent_caps(
        self, settings, tmp_path, monkeypatch
    ):
        # SubagentManager re-derives these caps from every config reload, so a
        # save that changes one is applied to the running gateway and must NOT
        # ask the user to restart. Each parametrized value differs from the
        # persisted one below, so each is a real change and the answer is still
        # False -- restart is decided by the schema's restart=True marks alone.
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text('{"agent": {"subagent_auto_max": 16}}')
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put("/api/config/kirocrew", json={"agent": settings})
            assert resp.status == 200
            assert (await resp.json())["restart_required"] is False

    @pytest.mark.asyncio
    async def test_put_no_restart_when_startup_key_resent_unchanged(self, tmp_path, monkeypatch):
        # The dashboard sends both caps on every save and enables Save
        # whenever either is dirty, so a save re-sends the other cap at its
        # existing value. Nothing changed and nothing is boot-only here, so it
        # must NOT ask the user to restart.
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text(
            '{"agent": {"max_subagents": 8, "subagent_auto_max": 32}}'
        )
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put(
                "/api/config/kirocrew",
                json={
                    "agent": {
                        "max_subagents": 8,
                        "subagent_auto_max": 32,
                    }
                },
            )
            assert resp.status == 200
            assert (await resp.json())["restart_required"] is False

    @pytest.mark.asyncio
    async def test_put_no_restart_when_one_subagent_cap_actually_changes(
        self, tmp_path, monkeypatch
    ):
        # Same two-cap payload with max_subagents genuinely different: a real
        # change to a live cap is applied by SubagentManager.reconfigure on the
        # next reload, so even a real change must not raise the hint.
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text(
            '{"agent": {"max_subagents": 8, "subagent_auto_max": 32}}'
        )
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put(
                "/api/config/kirocrew",
                json={
                    "agent": {
                        "max_subagents": 12,
                        "subagent_auto_max": 32,
                    }
                },
            )
            assert resp.status == 200
            assert (await resp.json())["restart_required"] is False

    @pytest.mark.asyncio
    async def test_put_no_restart_when_subagent_cap_set_for_the_first_time(
        self, tmp_path, monkeypatch
    ):
        # Absent-then-set is a real change; it is still a live cap, so no hint.
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text('{"agent": {}}')
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put("/api/config/kirocrew", json={"agent": {"subagent_auto_max": 40}})
            assert resp.status == 200
            assert (await resp.json())["restart_required"] is False

    @pytest.mark.asyncio
    async def test_put_retired_conductor_skill_alone_is_not_a_recognized_setting(
        self, tmp_path, monkeypatch
    ):
        # agent.conductor_skill (the "Orchestrator Mode" toggle) is retired: the
        # endpoint does not know the key, so a payload carrying nothing else is
        # the same 400 any unknown key gets, and nothing is written.
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text('{"agent": {}}')
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put("/api/config/kirocrew", json={"agent": {"conductor_skill": True}})
            assert resp.status == 400
            assert (await resp.json())["error"] == "no recognized settings provided"
        saved = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
        assert "conductor_skill" not in saved["agent"]

    @pytest.mark.asyncio
    async def test_put_retired_conductor_skill_is_ignored_beside_a_live_key(
        self, tmp_path, monkeypatch
    ):
        # A stale dashboard build still sending the retired key alongside a live
        # cap must not break the save: the cap is applied, the retired key is
        # dropped rather than persisted, and no restart is asked for.
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text('{"agent": {}}')
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put(
                "/api/config/kirocrew",
                json={"agent": {"conductor_skill": True, "max_subagents": 8}},
            )
            assert resp.status == 200
            assert (await resp.json())["restart_required"] is False
        saved = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
        assert saved["agent"]["max_subagents"] == 8
        assert "conductor_skill" not in saved["agent"]

    @pytest.mark.asyncio
    async def test_put_retired_turn_limit_alone_is_not_a_recognized_setting(
        self, tmp_path, monkeypatch
    ):
        # agent.subagent_max_turns is retired: a save carrying only it gets the
        # same 400 any unknown key gets, and nothing is written.
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text('{"agent": {}}')
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put("/api/config/kirocrew", json={"agent": {"subagent_max_turns": 50}})
            assert resp.status == 400
            assert (await resp.json())["error"] == "no recognized settings provided"
        saved = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
        assert "subagent_max_turns" not in saved["agent"]

    @pytest.mark.asyncio
    async def test_put_rejects_subagent_auto_max_above_ceiling(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text('{"agent": {}}')
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put("/api/config/kirocrew", json={"agent": {"subagent_auto_max": 9999}})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_put_rejects_subagent_auto_max_below_floor(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text('{"agent": {}}')
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put("/api/config/kirocrew", json={"agent": {"subagent_auto_max": 1}})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_put_rejects_max_subagents_below_fixed_floor(self, tmp_path, monkeypatch):
        # A fixed pin of 1 or 2 is rejected: 0 (auto) is the only sub-3 value
        # allowed, and an explicit pin must be >= 3 (below that disables auto-sizing
        # and runs under the default).
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text('{"agent": {}}')
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            for bad in (1, 2):
                resp = await c.put("/api/config/kirocrew", json={"agent": {"max_subagents": bad}})
                assert resp.status == 400
            # 0 (auto) and a valid pin (>= 3) are accepted.
            for ok in (0, 3):
                resp = await c.put("/api/config/kirocrew", json={"agent": {"max_subagents": ok}})
                assert resp.status == 200

    @pytest.mark.asyncio
    async def test_put_auto_max_cannot_bypass_max_subagents_limit(self, tmp_path, monkeypatch):
        # Raising subagent_auto_max in the same request must NOT let max_subagents
        # exceed the absolute ceiling (64): a 9999 auto_max is rejected first, so
        # the persisted cap stays at the default 16 and max_subagents=9999 fails.
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text('{"agent": {}}')
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put(
                "/api/config/kirocrew",
                json={"agent": {"subagent_auto_max": 9999, "max_subagents": 9999}},
            )
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_put_corrupt_persisted_auto_max_clamped_to_ceiling(self, tmp_path, monkeypatch):
        # A hand-edited/corrupt config with subagent_auto_max above the ceiling must
        # NOT be trusted to widen the bound: max_subagents is still capped at 64.
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text('{"agent": {"subagent_auto_max": 9999}}')
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put("/api/config/kirocrew", json={"agent": {"max_subagents": 9999}})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_put_rejects_non_dict_agent(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put("/api/config/kirocrew", json={"agent": "not a dict"})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_put_corrupt_config_returns_500(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text("NOT JSON{{{")
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put("/api/config/kirocrew", json={"agent": {"max_subagents": 8}})
            assert resp.status == 500

    @pytest.mark.asyncio
    async def test_put_rejects_unrecognized_keys(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())
        (tmp_path / "config.json").write_text('{"agent": {}}')
        async with TestClient(TestServer(self._make_app(tmp_path))) as c:
            resp = await c.put("/api/config/kirocrew", json={"agent": {"unknown_key": 42}})
            assert resp.status == 400


class TestSlackProfileMissingScope:
    """read_slack_profile surfaces an actionable, scope-specific guidance message
    (not a bare 502) when Slack rejects the call with ``missing_scope``.
    """

    @staticmethod
    def _slack_client_raising(error: str, needed: str | None = None):
        """Slack client whose get_user_profile raises a SlackApiError."""
        from unittest.mock import AsyncMock

        from slack_sdk.errors import SlackApiError

        response = {"ok": False, "error": error}
        if needed is not None:
            response["needed"] = needed
        client = MagicMock()
        client.get_user_profile = AsyncMock(
            side_effect=SlackApiError(message=error, response=response)
        )
        return client

    @pytest.mark.asyncio
    async def test_missing_scope_names_the_needed_scope(self, tmp_path, monkeypatch):
        # Slack's error response carries ``needed`` — surface that exact scope.
        import kiro_crew.slack.handler as _handler

        monkeypatch.setattr(_handler, "_owner_id", "U0OWNER99")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())

        client = self._slack_client_raising("missing_scope", needed="users:read")
        state = _make_state(tmp_path, slack_client=client)

        async with TestClient(TestServer(_make_api_app(state))) as c:
            resp = await c.post("/api/slack-profile", json={"user": "U0OWNER99"})
            assert resp.status == 403
            data = await resp.json()
            assert "users:read" in data["error"]
            assert "slack-setup.md" in data["error"]

    @pytest.mark.asyncio
    async def test_missing_scope_generic_when_needed_absent(self, tmp_path, monkeypatch):
        # Works for any scope: when Slack omits ``needed``, fall back to generic
        # wording (no hardcoded users:read).
        import kiro_crew.slack.handler as _handler

        monkeypatch.setattr(_handler, "_owner_id", "U0OWNER99")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())

        client = self._slack_client_raising("missing_scope")  # no needed field
        state = _make_state(tmp_path, slack_client=client)

        async with TestClient(TestServer(_make_api_app(state))) as c:
            resp = await c.post("/api/slack-profile", json={"user": "U0OWNER99"})
            assert resp.status == 403
            data = await resp.json()
            assert "OAuth scope" in data["error"]
            assert "users:read" not in data["error"]
            assert "slack-setup.md" in data["error"]

    @pytest.mark.asyncio
    async def test_other_slack_error_still_returns_502(self, tmp_path, monkeypatch):
        import kiro_crew.slack.handler as _handler

        monkeypatch.setattr(_handler, "_owner_id", "U0OWNER99")
        monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: MagicMock())

        client = self._slack_client_raising("user_not_found")
        state = _make_state(tmp_path, slack_client=client)

        async with TestClient(TestServer(_make_api_app(state))) as c:
            resp = await c.post("/api/slack-profile", json={"user": "U0OWNER99"})
            assert resp.status == 502
            data = await resp.json()
            assert data["error"] == "Slack API error"
            assert "OAuth scope" not in data["error"]
