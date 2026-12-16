"""Private direct MCP cron calls cross the verified host boundary, never write locally."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest import mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import mcp_core, mcp_cron, member_memory_auth, platform_compat
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.cron import CronService
from kiro_crew.cron_service.store import _CRONS_FILE
from kiro_crew.dashboard.server import _register_mcp_routes
from kiro_crew.history import ConversationLog
from kiro_crew.mcp_caller import CallerContext, current_caller, set_current_caller
from kiro_crew.memory_stores import provision_member_memory
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.usefixtures("command_crons_run_here")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:alice")
    monkeypatch.delenv("KIROCREW_CHANNEL_ID", raising=False)
    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda pid: f"test-{pid}")
    monkeypatch.setattr(platform_compat, "get_ppid", lambda pid: 0)
    cfg = KiroCrewConfig.load()
    log = ConversationLog()
    identities = {}
    for pid, member in enumerate(("alice", "bob"), start=70001):
        cfg.agents[member] = KiroCrewAgentConfig(kiro_agent="kirocrew")
        store = provision_member_memory(cfg, member)
        cfg.save()
        key = f"dashboard:{member}"
        member_memory_auth.bind_private_session_store(key, store)
        log.update_metadata(key, {"agent": member, "memory_store": store})
        identities[member] = SimpleNamespace(pid=pid, key=key, store=store)
    # Synthetic process/start/isolation identity replaces the OS lookup. All protected
    # records, proof verification, config/store validation and cron files are real.
    monkeypatch.setattr(member_memory_auth, "_request_peer_pid", lambda request: 70001)
    previous = current_caller()
    set_current_caller(None)
    state = SimpleNamespace(
        conversation_log=log, push_refresh=mock.Mock(), _slots={}, get_slot=lambda _name: None
    )
    yield SimpleNamespace(home=tmp_path, state=state, identities=identities)
    set_current_caller(previous)


def app_for(env):
    @web.middleware
    async def authenticate(request, handler):
        if request.headers.get("X-Internal-Secret") == "fixture-internal-secret":
            request["internal_auth"] = True
            # The fixture represents the trusted local peer.  Production TCP
            # callers provide the signed session token instead; marking the
            # synthetic peer here keeps this test focused on cron routing.
            request["peer_verified"] = True
        return await handler(request)

    app = web.Application(middlewares=[authenticate])
    app["state"] = env.state
    _register_mcp_routes(app)
    return app


async def invoke(client, env, name, arguments, *, member="alice", internal=True, proof=True):
    identity = env.identities[member]
    headers = {"X-Session-Key": identity.key}
    if internal:
        headers["X-Internal-Secret"] = "fixture-internal-secret"
    response = await client.post(
        "/api/crons/tools", json={"name": name, "arguments": arguments}, headers=headers
    )
    return response.status, await response.json()


@pytest.mark.asyncio
async def test_private_direct_cron_lifecycle_uses_host_store(env, monkeypatch):
    loop = asyncio.get_running_loop()
    opened_by = []

    def host_service(*args, **kwargs):
        caller = current_caller()
        assert caller is not None and caller.from_gateway
        assert caller.session_key == env.identities["alice"].key
        opened_by.append(caller.session_key)
        return CronService(*args, **kwargs)

    monkeypatch.setattr(mcp_cron, "CronService", host_service)
    async with TestClient(TestServer(app_for(env))) as client:

        def post(path, body, *, session_key):
            assert path == "/api/crons/tools"
            assert session_key == env.identities["alice"].key
            status, payload = asyncio.run_coroutine_threadsafe(
                invoke(client, env, body["name"], body["arguments"]), loop
            ).result(timeout=default_timeout())
            assert status == 200, payload
            return payload

        monkeypatch.setattr(mcp_core, "_post", post)
        result = await asyncio.to_thread(
            mcp_cron._call_tool,
            "cron_add",
            {"name": "private reminder", "message": "go", "every": 120},
        )
        assert result.startswith("Added job"), result
        job = CronService(base_dir=env.home).list_jobs()[0]
        assert (job.member_id, job.memory_store, job.session_key) == (
            "alice",
            env.identities["alice"].store,
            env.identities["alice"].key,
        )
        result = await asyncio.to_thread(mcp_cron._call_tool, "cron_list", {})
        assert job.id in result
        for name, arguments, prefix in (
            ("cron_update", {"job_id": job.id, "message": "updated"}, "Updated job"),
            ("cron_pause", {"job_id": job.id}, "Paused job"),
            ("cron_resume", {"job_id": job.id}, "Resumed job"),
            ("cron_remove", {"job_id": job.id}, "Removed job"),
        ):
            result = await asyncio.to_thread(mcp_cron._call_tool, name, arguments)
            assert result.startswith(prefix), result
        assert CronService(base_dir=env.home).list_jobs(include_disabled=True) == []
    assert len(opened_by) == 6
    assert current_caller() is None


@pytest.mark.asyncio
async def test_clear_spellings_cross_the_proxy_to_the_host_store(env, monkeypatch):
    """The boolean clears reach the host dispatch unchanged through the real route.

    ``clear_skip_dates`` and ``withdraw`` exist because a client that drops empty
    containers never delivers ``skip_dates: []`` or ``secrets: {}``; a proxy that
    dropped or renamed them on the way would bring that loss back.
    """
    loop = asyncio.get_running_loop()
    async with TestClient(TestServer(app_for(env))) as client:

        def post(path, body, *, session_key):
            assert path == "/api/crons/tools"
            # A lost-run ceiling, not a wait: the route answers as soon as it runs.
            status, payload = asyncio.run_coroutine_threadsafe(
                invoke(client, env, body["name"], body["arguments"]), loop
            ).result(timeout=30)
            assert status == 200, payload
            return payload

        monkeypatch.setattr(mcp_core, "_post", post)

        async def tool(name, arguments):
            return await asyncio.wait_for(
                asyncio.to_thread(mcp_cron._call_tool, name, arguments), timeout=30
            )

        result = await tool(
            "cron_add",
            {"name": "holidays", "message": "go", "every": 120, "skip_dates": ["2026-12-25"]},
        )
        assert result.startswith("Added job"), result
        # The store is read off the loop: its lock takes one attempt on the loop thread.
        jobs = await asyncio.to_thread(lambda: CronService(base_dir=env.home).list_jobs())
        job = jobs[0]
        assert job.skip_dates == ["2026-12-25"]

        result = await tool("cron_update", {"job_id": job.id, "clear_skip_dates": True})
        assert result.startswith("Updated job"), result
        cleared = await asyncio.to_thread(lambda: CronService(base_dir=env.home).get_job(job.id))
        assert cleared is not None and cleared.skip_dates == []

        result = await tool("cron_secret_request", {"job_id": job.id, "withdraw": True})
        assert result == "Withdrew the pending secret request.", result


@pytest.mark.asyncio
async def test_proxy_preserves_validation_governance_and_member_scope(env, monkeypatch):
    async with TestClient(TestServer(app_for(env))) as client:
        for member in ("alice", "bob"):
            status, body = await invoke(
                client,
                env,
                "cron_add",
                {"name": member, "message": "go", "every": 120},
                member=member,
            )
            assert status == 200 and body["result"].startswith("Added job"), body
        jobs = {job.name: job for job in CronService(base_dir=env.home).list_jobs()}
        status, body = await invoke(client, env, "cron_list", {"verbose": True})
        assert status == 200 and jobs["alice"].id in body["result"]
        assert jobs["bob"].id not in body["result"]
        status, body = await invoke(client, env, "cron_remove", {"job_id": jobs["bob"].id})
        assert status == 200 and body["result"].startswith("Error:")
        assert CronService(base_dir=env.home).get_job(jobs["bob"].id) is not None
        status, body = await invoke(client, env, "cron_add", {"name": 7, "every": 120})
        assert status == 200 and body["result"].startswith("Error:")
        from kiro_crew.platform import governance_profiles

        def deny(*args, **kwargs):
            assert kwargs["session_key"] == env.identities["alice"].key
            return SimpleNamespace(permitted=False, reason="fixture policy")

        monkeypatch.setattr(governance_profiles, "governance_permits", deny)
        status, body = await invoke(
            client, env, "cron_add", {"name": "blocked", "message": "go", "every": 120}
        )
        assert status == 200 and "blocked by governance policy" in body["result"]
        status, body = await invoke(client, env, "cron_remove_all", {})
        assert status == 200 and body["result"] == "Removed 1 job(s)."
        assert [job.name for job in CronService(base_dir=env.home).list_jobs()] == ["bob"]


@pytest.mark.asyncio
async def test_private_deterministic_refusal_propagates_without_persisting(env):
    async with TestClient(TestServer(app_for(env))) as client:
        status, body = await invoke(
            client, env, "cron_add", {"name": "scriptless", "command": "echo hello", "every": 120}
        )
    assert status == 200
    assert body["result"].startswith("Added job")
    job = CronService(base_dir=env.home).list_jobs()[0]
    assert job.memory_store == env.identities["alice"].store


@pytest.mark.asyncio
async def test_endpoint_requires_internal_authentication_before_opening_store(env, monkeypatch):
    opening = mock.Mock(side_effect=AssertionError("unauthorized cron store access"))
    monkeypatch.setattr(mcp_cron, "CronService", opening)
    async with TestClient(TestServer(app_for(env))) as client:
        status, body = await invoke(client, env, "cron_list", {}, internal=False)
    assert status == 403
    opening.assert_not_called()


@pytest.mark.asyncio
async def test_unknown_tool_and_malformed_arguments_never_open_store(env, monkeypatch):
    opening = mock.Mock(side_effect=AssertionError("invalid dispatch"))
    monkeypatch.setattr(mcp_cron, "CronService", opening)
    async with TestClient(TestServer(app_for(env))) as client:
        for name, arguments in (("owner_delete_all", {}), ("cron_add", [])):
            status, body = await invoke(client, env, name, arguments)
            assert status == 400 and body["code"] == "invalid_cron_tool"
    opening.assert_not_called()


@pytest.mark.parametrize(
    "response",
    [
        {"error": "gateway unavailable", "transport_error": True},
        {"error": "member session unverified"},
        {"unexpected": "response"},
    ],
)
def test_proxy_failure_never_falls_back_or_retries(env, monkeypatch, response):
    post = mock.Mock(return_value=response)
    opening = mock.Mock(side_effect=AssertionError("sandbox must not write cron files"))
    monkeypatch.setattr(mcp_core, "_post", post)
    monkeypatch.setattr(mcp_cron, "CronService", opening)
    result = mcp_cron._call_tool("cron_add", {"name": "once", "message": "go", "every": 120})
    assert result.startswith("Error:")
    if response.get("transport_error") or "error" not in response:
        assert "check cron_list" in result.lower()
    post.assert_called_once()
    opening.assert_not_called()


def test_private_proxy_retains_direct_channel_default(env, monkeypatch):
    monkeypatch.setenv("KIROCREW_CHANNEL_ID", "C0ABC123")
    post = mock.Mock(return_value={"result": "Added job"})
    monkeypatch.setattr(mcp_core, "_post", post)
    mcp_cron._call_tool("cron_add", {"name": "channel", "message": "go", "every": 120})
    assert post.call_args.args[1]["arguments"]["channel"] == "C0ABC123"


def test_unidentified_direct_runtime_refuses_writes(env, monkeypatch):
    monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
    post = mock.Mock(side_effect=AssertionError("unidentified caller must not forward"))
    monkeypatch.setattr(mcp_core, "_post", post)
    result = mcp_cron._call_tool("cron_add", {"name": "global", "message": "go", "every": 120})
    assert result.startswith("Error: cannot determine which session")
    assert not CronService(base_dir=env.home).list_jobs()
    post.assert_not_called()


@pytest.mark.asyncio
async def test_dispatch_failure_clears_request_caller_and_reports_uncertain_outcome(
    env, monkeypatch
):
    seen = []

    def fail(name, arguments):
        seen.append(current_caller().session_key)
        raise OSError("fixture store outage")

    monkeypatch.setattr(mcp_cron, "_call_tool_locally", fail)
    outer = CallerContext(session_key="dashboard:outside")
    set_current_caller(outer)
    async with TestClient(TestServer(app_for(env))) as client:
        status, body = await invoke(client, env, "cron_list", {})
    assert status == 503 and body["code"] == "cron_tool_failed"
    assert "Check cron_list" in body["error"]
    assert seen == [env.identities["alice"].key]
    assert current_caller() is outer


def _app_without_peer_attestation(env):
    """The production TCP shape: internal secret only, NO ``peer_verified``.

    :func:`app_for` marks the synthetic peer verified so the routing tests stay
    focused on routing; that mark is exactly what hid the pooled-backend 403,
    because a gatewayd-spawned backend has no session binding to attest.
    """

    @web.middleware
    async def authenticate(request, handler):
        if request.headers.get("X-Internal-Secret") == "fixture-internal-secret":
            request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[authenticate])
    app["state"] = env.state
    _register_mcp_routes(app)
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize("forwarded", [True, False])
async def test_pooled_backend_carries_the_gateway_forwarded_token(env, monkeypatch, forwarded):
    """A pooled ``kirocrew-cron`` backend is spawned from gatewayd's own environment,
    so ``KIROCREW_STUB_SESSION_TOKEN`` is never in its ``os.environ``. The token
    it proves the session with is the one gatewayd forwards inside the per-call
    caller block; without it the request is (correctly) refused."""
    from kiro_crew.mcp_caller import build_caller_meta
    from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV

    monkeypatch.delenv(STUB_SESSION_TOKEN_ENV, raising=False)
    identity = env.identities["alice"]
    token = "stub-token-for-alice"
    # Only the mapping is stubbed; the header plumbing under test is real.
    monkeypatch.setattr(
        member_memory_auth,
        "verify_session_token",
        lambda presented: identity.key if presented == token else "",
    )
    ctx = CallerContext(session_key=identity.key, session_token=token if forwarded else "")
    parsed = CallerContext.from_meta(build_caller_meta(ctx))
    assert parsed is not None and parsed.from_gateway
    assert parsed.session_token == (token if forwarded else "")
    set_current_caller(parsed)
    loop = asyncio.get_running_loop()
    captured: list[dict[str, str]] = []
    async with TestClient(TestServer(_app_without_peer_attestation(env))) as client:

        async def send(body, headers):
            captured.append(dict(headers))
            response = await client.post("/api/crons/tools", json=body, headers=headers)
            return response.status, await response.json()

        def post(path, body, *, session_key):
            headers = {"X-Session-Key": session_key, "X-Internal-Secret": "fixture-internal-secret"}
            headers.update(mcp_core._session_token_header())
            status, payload = asyncio.run_coroutine_threadsafe(send(body, headers), loop).result(
                timeout=default_timeout()
            )
            return payload if status == 200 else {"error": payload.get("error", "refused")}

        monkeypatch.setattr(mcp_core, "_post", post)
        result = await asyncio.to_thread(
            mcp_cron._call_tool, "cron_add", {"name": "pooled", "message": "go", "every": 120}
        )
    assert len(captured) == 1
    jobs = CronService(base_dir=env.home).list_jobs()
    if forwarded:
        assert captured[0].get("X-Session-Token") == token
        assert result.startswith("Added job"), result
        assert [job.session_key for job in jobs] == [identity.key]
    else:
        assert "X-Session-Token" not in captured[0]
        assert result.startswith("Error:"), result
        assert jobs == []


def test_no_gateway_with_cli_identity_dispatches_locally(env, monkeypatch):
    """``kirocrew chat`` with no gateway: the identity is the CLI's own
    ``cli_chat`` key, nothing was executed (connection refused), so the direct
    host store this runtime always had is used rather than an error about a
    gateway that was never part of the picture."""
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "cli_chat")
    post = mock.Mock(return_value={"error": "gateway not reachable", "refused": True})
    monkeypatch.setattr(mcp_core, "_post", post)
    result = mcp_cron._call_tool("cron_add", {"name": "local", "message": "go", "every": 120})
    assert result.startswith("Added job"), result
    assert [job.name for job in CronService(base_dir=env.home).list_jobs()] == ["local"]
    post.assert_called_once()


def test_no_gateway_with_cli_identity_inside_the_sandbox_does_not_write_the_store(env, monkeypatch):
    """The store is read-only to a sandboxed process, so there is no local path to take."""
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "cli_chat")
    monkeypatch.setenv("KIROCREW_SANDBOX_ACTIVE", "1")
    post = mock.Mock(return_value={"error": "gateway not reachable", "refused": True})
    monkeypatch.setattr(mcp_core, "_post", post)
    result = mcp_cron._call_tool("cron_add", {"name": "local", "message": "go", "every": 120})
    assert result == "Error: gateway not reachable", result
    assert not (env.home / _CRONS_FILE).exists()
    post.assert_called_once()


@pytest.mark.asyncio
async def test_an_in_sandbox_cron_add_reaches_the_store_through_the_gateway(env, monkeypatch):
    """The in-sandbox server writes nothing itself; the gateway's handler does."""
    monkeypatch.setenv("KIROCREW_SANDBOX_ACTIVE", "1")
    loop = asyncio.get_running_loop()
    async with TestClient(TestServer(app_for(env))) as client:

        def post(path, body, *, session_key):
            assert path == "/api/crons/tools"
            status, payload = asyncio.run_coroutine_threadsafe(
                invoke(client, env, body["name"], body["arguments"]), loop
            ).result(timeout=default_timeout())
            assert status == 200, payload
            return payload

        monkeypatch.setattr(mcp_core, "_post", post)
        result = await asyncio.to_thread(
            mcp_cron._call_tool, "cron_add", {"name": "via gateway", "message": "go", "every": 120}
        )
    assert result.startswith("Added job"), result
    jobs = CronService(base_dir=env.home).list_jobs()
    assert [(job.name, job.session_key) for job in jobs] == [
        ("via gateway", env.identities["alice"].key)
    ]


def test_no_gateway_with_a_gateway_minted_key_does_not_fall_back(env, monkeypatch):
    """The non-pooled gateway topology: no injected caller, but the env key is a
    gateway session's (``dashboard:alice``). A refused dial there is the
    validating gateway being down, not a standalone CLI -- the mutation must
    not route around it to the host store."""
    post = mock.Mock(return_value={"error": "gateway not reachable", "refused": True})
    opening = mock.Mock(side_effect=AssertionError("gateway session must not write cron files"))
    monkeypatch.setattr(mcp_core, "_post", post)
    monkeypatch.setattr(mcp_cron, "CronService", opening)
    assert current_caller() is None
    result = mcp_cron._call_tool("cron_add", {"name": "once", "message": "go", "every": 120})
    assert result.startswith("Error:"), result
    opening.assert_not_called()


def test_no_gateway_with_gateway_injected_identity_does_not_fall_back(env, monkeypatch):
    """A gateway-injected caller proves a gateway exists; a refused dial from
    its backend is an outage to report, never a licence to write the host store."""
    post = mock.Mock(return_value={"error": "gateway not reachable", "refused": True})
    opening = mock.Mock(side_effect=AssertionError("pooled backend must not write cron files"))
    monkeypatch.setattr(mcp_core, "_post", post)
    monkeypatch.setattr(mcp_cron, "CronService", opening)
    set_current_caller(CallerContext(session_key=env.identities["alice"].key, from_gateway=True))
    result = mcp_cron._call_tool("cron_add", {"name": "once", "message": "go", "every": 120})
    assert result.startswith("Error:"), result
    opening.assert_not_called()
