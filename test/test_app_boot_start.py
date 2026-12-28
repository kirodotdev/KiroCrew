"""An enabled app starts when somebody needs it, and what waits for it.

A request, an event or a tool call for an app that has not started since the gateway did
starts that app alone and waits for it; one that is refused starts nothing; and an enable
or a disable that comes first takes the start's place. The apps nobody asks for are in
``test_app_boot_line.py``, what waits for a backend to answer in
``test_app_boot_backend_wait.py``, and a stop in the middle in ``test_app_boot_stop.py``.
No process is started here.
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from app_boot_helpers import APP, Start, current, nothing, row, silent_backend, start_over

from kiro_crew.apps import backend, boot_start, hook_reconcile, hooks_integration, teardown
from kiro_crew.apps.manager import app_lifecycle_lock
from kiro_crew.apps.route_registry import AppRoute, RouteRegistry, _RegisteredRoute
from kiro_crew.testing.wait import async_wait_until, await_until, until_parked, wait_until

# ── what a request meets ─────────────────────────────────────────────────────


def _registry_app() -> tuple[web.Application, RouteRegistry]:
    app = web.Application()
    registry = RouteRegistry(app)
    registry.ensure_catch_all()
    return app, registry


def _load_ping(registry: RouteRegistry, name: str) -> None:
    async def _ping(_request: web.Request, _ctx: Any) -> web.Response:
        return web.json_response({"pong": name})

    route = AppRoute(method="GET", path="/ping", handler=_ping)
    registry._routes[name] = [
        _RegisteredRoute(route.method, route.path, route.handler, has_params=False)
    ]
    registry._contexts[name] = MagicMock()


@pytest.mark.asyncio
async def test_a_request_starts_its_app_alone_and_waits_for_its_routes() -> None:
    """Its routes do not exist yet, so without the wait it would read as not installed.
    A request for an app that has started is answered meanwhile."""
    app, registry = _registry_app()
    _load_ping(registry, "ready-app")
    start = Start().begin(APP, "nobody-asks")
    async with TestClient(TestServer(app)) as client:
        waiting = asyncio.create_task(client.get(f"/api/apps/{APP}/ping"))
        await until_parked(start_over())
        other = await client.get("/api/apps/ready-app/ping")
        assert (other.status, await other.json()) == (200, {"pong": "ready-app"})
        assert not waiting.done()
        _load_ping(registry, APP)
        start.let_go()
        resp = await await_until(waiting, what="the request")
        assert (resp.status, await resp.json()) == (200, {"pong": APP})
    assert (start.spawns, start.loads) == ([APP], [APP])
    assert boot_start.is_starting("nobody-asks", backend=False)


@pytest.mark.asyncio
async def test_ten_requests_at_once_start_the_app_once() -> None:
    app, registry = _registry_app()
    _load_ping(registry, APP)
    start = Start().begin(APP)
    async with TestClient(TestServer(app)) as client:
        asked = [asyncio.create_task(client.get(f"/api/apps/{APP}/ping")) for _ in range(10)]
        await until_parked(start_over(), count=10)
        start.let_go()
        assert {(await await_until(one)).status for one in asked} == {200}
    assert (start.spawns, start.loads) == ([APP], [APP])


@pytest.mark.asyncio
async def test_a_request_before_the_starts_begin_is_kept() -> None:
    """The listener accepts a moment before the gateway's own work lets apps start."""
    boot_start.arm([row()])
    asked = asyncio.create_task(boot_start.bring_up(APP, backend=False))
    await until_parked(start_over())
    start = Start()
    start.let_go()
    boot_start.begin(start.spawn, start.load)
    assert await await_until(asked) is True
    assert start.loads == [APP]


@pytest.mark.asyncio
async def test_a_hook_route_does_not_wait_for_the_app_s_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It answers in the gateway, so it is up once its app is loaded, whatever a backend
    beside it is still doing."""
    silent_backend(monkeypatch)
    app, registry = _registry_app()
    await Start().begin(APP).finish()
    _load_ping(registry, APP)
    assert boot_start.is_starting(APP, backend=True)
    async with TestClient(TestServer(app)) as client:
        assert (await client.get(f"/api/apps/{APP}/ping")).status == 200


@pytest.mark.asyncio
async def test_a_wait_that_runs_out_is_a_retryable_503(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(boot_start, "START_WAIT_SECS", 0.0)
    app, _registry = _registry_app()
    start = Start().begin(APP)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(f"/api/apps/{APP}/ping")
        assert resp.status == 503
        assert resp.headers["Retry-After"] == str(boot_start.RETRY_AFTER_SECS)
        body = await resp.json()
        assert (body["code"], body["retryable"], body["app"]) == ("app_starting", True, APP)
    await start.finish()


@pytest.mark.asyncio
async def test_no_signed_request_leaves_for_an_app_that_is_still_starting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fixed port is dialled from the manifest alone, and until the app's own backend
    holds it the listener there can be anyone's."""
    from kiro_crew.apps import routes, routes_proxy

    monkeypatch.setattr(boot_start, "START_WAIT_SECS", 0.0)
    monkeypatch.setattr(routes, "is_app_enabled", lambda _n: True)
    monkeypatch.setattr(routes, "get_app_manifest", lambda _n: None)
    resolved: list[str] = []
    monkeypatch.setattr(
        routes_proxy, "_resolve_app_backend_url", lambda n: resolved.append(n) or None
    )
    request = make_mocked_request(
        "GET", f"/apps/{APP}/api/items", match_info={"name": APP, "path": "items"}
    )
    start = Start().begin(APP)
    refused = await routes_proxy.handle_app_api_proxy(request)
    assert (refused.status, resolved) == (503, [])
    await start.finish()
    answered = await routes_proxy.handle_app_api_proxy(request)
    assert (answered.status, resolved) == (502, [APP])


@pytest.mark.asyncio
async def test_a_tool_call_does_not_guess_where_a_starting_app_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``registry.serves`` is False until the app's routes load, which would send a tool
    the app answers in the gateway to a backend it does not have."""
    from kiro_crew.dashboard.handlers import app_agent_tools as handler

    monkeypatch.setattr(boot_start, "START_WAIT_SECS", 0.0)
    tool = SimpleNamespace(
        app=APP, route="tools/x", third_party=False, decl=SimpleNamespace(strict_session=False)
    )
    monkeypatch.setattr(handler, "_resolve", lambda _n: (tool, True, True))
    monkeypatch.setattr(handler.app_agent_tools, "build_tool_schema", lambda _t: {})
    monkeypatch.setattr(handler, "validate_tool_args", lambda args, _schema: args)
    request = make_mocked_request("POST", "/api/app-tools/call")
    request["internal_auth"] = True
    monkeypatch.setattr(
        type(request), "json", AsyncMock(return_value={"tool": "x", "arguments": {}})
    )
    start = Start().begin(APP)
    resp = await handler.api_app_agent_tool_call(request)
    assert isinstance(resp, web.Response) and resp.text is not None
    assert (resp.status, json.loads(resp.text)["code"]) == (503, "app_starting")
    await start.finish()


@pytest.mark.asyncio
async def test_an_app_web_origin_starts_its_app(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.apps import app_web_origin, manager

    monkeypatch.setattr(
        manager,
        "get_app_manifest",
        lambda _n: SimpleNamespace(backend=SimpleNamespace(webOrigin=1)),
    )
    monkeypatch.setattr(manager, "is_app_enabled", lambda _n: True)
    ports: dict[str, int] = {}
    monkeypatch.setattr(backend, "get_app_backend_port", ports.get)
    start = Start().begin(APP)
    asked = asyncio.create_task(app_web_origin._backend_port(APP))
    await until_parked(start_over())
    ports[APP] = 9123
    start.let_go()
    assert await await_until(asked, what="the port") == 9123


@pytest.mark.asyncio
async def test_an_event_starts_its_app_and_is_delivered_once_it_is_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatcher = MagicMock()
    dispatcher.start_event = AsyncMock(return_value=MagicMock())
    dispatcher.finish_event = AsyncMock(return_value=True)
    monkeypatch.setattr(hooks_integration, "_lifecycle_dispatcher", dispatcher)
    loaded: dict[str, tuple[Any, ...]] = {}
    monkeypatch.setattr(hooks_integration, "_loaded_hook_signatures", loaded)
    monkeypatch.setattr(hooks_integration, "hook_enable_denied", lambda _n: None)
    monkeypatch.setattr(hooks_integration, "get_app", lambda n: {"name": n, "enabled": True})
    start = Start().begin(APP)
    with monkeypatch.context() as no_time:  # neither for a request nor for a change of the app
        no_time.setattr(boot_start, "START_WAIT_SECS", 0.0)
        no_time.setattr(hooks_integration, "_EVENT_ADMIT_TIMEOUT_SEC", 0.0)
        sent = asyncio.create_task(hooks_integration.dispatch_app_event(APP, "on_x", {}))
        await until_parked(start_over())
    loaded[APP] = ("sig",)
    start.let_go()
    assert await await_until(sent, what="the event") is True


@pytest.mark.asyncio
async def test_a_call_with_the_apps_own_token_starts_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its page or a process of its own is in use, wherever the call goes. A path outside
    the token's scope is refused and starts nothing."""
    from kiro_crew.dashboard import token_auth_app_scope as scope

    monkeypatch.setattr(scope, "_app_api_allowlist", lambda _n: ("/api/crons",))
    start = Start().begin(APP)
    refused = make_mocked_request("GET", "/api/settings")
    assert scope._enforce_app_scope(refused, APP, "/api/settings") is not None
    assert not current()._tasks
    admitted = make_mocked_request("GET", "/api/crons")
    assert scope._enforce_app_scope(admitted, APP, "/api/crons") is None
    start.let_go()
    await async_wait_until(lambda: start.loads == [APP])


# ── who starts nothing ───────────────────────────────────────────────────────


def _nothing_was_asked_for() -> bool:
    return not current()._asked and not current()._tasks


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["another app's token", "memory provider route", "turned off"])
async def test_a_refused_proxy_request_starts_nothing(
    monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    from kiro_crew.apps import routes, routes_proxy

    monkeypatch.setattr(routes, "is_app_enabled", lambda _n: why != "turned off")
    monkeypatch.setattr(
        routes_proxy, "_is_memory_provider_route", lambda *_a: why == "memory provider route"
    )
    request = make_mocked_request(
        "GET", f"/apps/{APP}/api/items", match_info={"name": APP, "path": "items"}
    )
    request["app"] = "another-app" if why == "another app's token" else ""
    Start().begin(APP)
    assert (await routes_proxy.handle_app_api_proxy(request)).status == 403
    assert _nothing_was_asked_for()


@pytest.mark.asyncio
async def test_a_teammate_refused_an_app_s_jobs_starts_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.apps import job_routes
    from kiro_crew.dashboard.handlers import source_providers

    monkeypatch.setattr(job_routes, "_enabled_and_permitted", lambda _n: (True, True))
    monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda _r: False)
    request = make_mocked_request("GET", f"/api/apps/{APP}/_jobs/active", match_info={"app": APP})
    Start().begin(APP)
    assert (await job_routes._guarded(AsyncMock())(request)).status in (401, 403)
    assert _nothing_was_asked_for()


@pytest.mark.asyncio
async def test_a_refused_tool_call_starts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.dashboard.handlers import app_agent_tools as handler

    tool = SimpleNamespace(
        app=APP, route="tools/x", third_party=True, decl=SimpleNamespace(strict_session=False)
    )
    monkeypatch.setattr(handler, "_resolve", lambda _n: (tool, True, True))
    monkeypatch.setattr(handler.app_agent_tools, "build_tool_schema", lambda _t: {})
    monkeypatch.setattr(handler, "validate_tool_args", lambda args, _schema: args)
    request = make_mocked_request("POST", "/api/app-tools/call")
    request["internal_auth"], request["app"] = True, "another-app"
    monkeypatch.setattr(
        type(request), "json", AsyncMock(return_value={"tool": "x", "arguments": {}})
    )
    Start().begin(APP)
    assert (await handler.api_app_agent_tool_call(request)).status == 403
    assert _nothing_was_asked_for()


# ── what changes the app ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_lifecycle_change_waits_for_an_app_that_starts_and_for_no_other() -> None:
    """Every enable, disable, update, uninstall and trust change takes this lock, so none
    can interleave with a start, and an app nobody has asked for can be changed at once."""
    start = Start().begin("owed", "starting")
    boot_start.ask("starting")
    await until_parked(start.spawn_may_end)

    async def _change(name: str) -> str:
        async with app_lifecycle_lock(name):
            return name

    assert await await_until(asyncio.create_task(_change("owed"))) == "owed"
    waits = asyncio.create_task(_change("starting"))
    await until_parked(app_lifecycle_lock("starting"))
    start.let_go()
    assert await await_until(waits) == "starting"
    assert not boot_start.is_starting("starting", backend=False)


def _hook_app(name: str = APP) -> dict[str, Any]:
    hooks = {"on_startup": "backend.hooks:on_startup", "on_shutdown": "backend.hooks:on_shutdown"}
    return row(name, backend={"hooks": hooks})


@pytest.fixture
def dispatcher(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """The hook dispatcher: every hook phase an app was asked to run, and nothing else."""
    dispatcher = MagicMock(
        _cron_service=None,
        _invoke=AsyncMock(return_value=True),
        _prepare_context=AsyncMock(),
        cache_shutdown_for=AsyncMock(),
        stop_detached_startup_hooks=AsyncMock(return_value=True),
    )
    dispatcher.phases = lambda: [c.kwargs["phase"] for c in dispatcher._invoke.await_args_list]
    monkeypatch.setattr(hooks_integration, "_lifecycle_dispatcher", dispatcher)
    monkeypatch.setattr(hooks_integration, "app_execution_denied", lambda *_a, **_kw: "")
    monkeypatch.setattr(hooks_integration, "_prepare_app_context_from_info", AsyncMock())
    monkeypatch.setattr(hooks_integration, "_publish_hook_health", lambda *_a: None)
    monkeypatch.setattr(hooks_integration, "_loaded_hook_signatures", {})
    monkeypatch.setattr(hooks_integration, "_loaded_hook_manifests", {})
    monkeypatch.setattr(teardown, "stop_sandboxed_children", AsyncMock(return_value=None))
    return dispatcher


@pytest.mark.asyncio
async def test_an_enable_takes_the_start_s_place(dispatcher: MagicMock) -> None:
    """A person turned the app off and on, or updated it, before its turn: the enable ran
    its on_startup, and neither a request nor the background runs it again."""
    start = Start().begin(APP)
    async with app_lifecycle_lock(APP):
        await hooks_integration.on_app_enable(APP, _hook_app())
    assert await boot_start.bring_up(APP, backend=False)
    await start.finish()
    assert (start.loads, dispatcher.phases()) == ([], ["startup"])


@pytest.mark.asyncio
async def test_a_disable_before_the_start_runs_none_of_the_app(dispatcher: MagicMock) -> None:
    """It ran nothing here, so there is nothing to shut down and its shutdown hook must not
    be what starts its code. Afterwards it is not started, and an enable is in charge."""
    start = Start().begin(APP)
    async with app_lifecycle_lock(APP):
        await hooks_integration.on_app_disable(APP, _hook_app())
    await start.finish()
    assert (start.loads, dispatcher.phases()) == ([], [])
    async with app_lifecycle_lock(APP):
        await hooks_integration.on_app_enable(APP, _hook_app())
        await hooks_integration.on_app_disable(APP, _hook_app())
    assert dispatcher.phases() == ["startup", "shutdown"]


@pytest.mark.asyncio
async def test_a_change_that_holds_the_lock_goes_before_a_request(dispatcher: MagicMock) -> None:
    """The person turns the app off while its page asks for it."""
    start = Start().begin(APP)
    async with app_lifecycle_lock(APP):
        asked = asyncio.create_task(boot_start.bring_up(APP, backend=False))
        await until_parked(app_lifecycle_lock(APP))
        await hooks_integration.on_app_disable(APP, _hook_app())
    assert await await_until(asked) is True
    await start.finish()
    assert (start.spawns, start.loads) == ([], [])


@pytest.mark.asyncio
async def test_the_reconciler_leaves_an_app_that_is_owed_its_start_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It is enabled with none of its hooks loaded, which is what a tick loads. The app that
    was enabled since is the tick's."""
    loaded: list[str] = []

    async def _enable(name: str, *_a: Any, **_kw: Any) -> None:
        loaded.append(name)

    monkeypatch.setattr(hook_reconcile, "on_app_enable", _enable)
    monkeypatch.setattr(hook_reconcile, "get_app", _hook_app)
    monkeypatch.setattr(hook_reconcile, "hook_enable_denied", lambda _n: "")
    Start().begin(APP)
    await hook_reconcile.reconcile_once([_hook_app(APP), _hook_app("enabled-since")])
    assert loaded == ["enabled-since"]


@pytest.mark.asyncio
async def test_what_loads_is_the_app_as_it_is_when_its_start_comes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``kirocrew app disable`` in another process holds no lock here, and an app can be
    minutes from its start. An update made meanwhile is the one that runs."""
    loaded: list[tuple[str, str]] = []

    async def _load(name: str, info: dict[str, Any], **_kw: Any) -> None:
        loaded.append((name, info["version"]))

    now = {
        "off": {"name": "off", "enabled": False, "version": "1"},
        "updated": {"name": "updated", "enabled": True, "version": "2"},
    }
    monkeypatch.setattr(hooks_integration, "_lifecycle_dispatcher", MagicMock())
    monkeypatch.setattr(hooks_integration, "_start_app_hooks", _load)
    monkeypatch.setattr(hooks_integration, "get_app", now.get)
    boot_start.arm([row(name) for name in ("gone", "off", "updated")])
    boot_start.begin(nothing, hooks_integration.on_gateway_startup)
    await boot_start.start_the_rest(lambda: False)
    assert loaded == [("updated", "2")]


@pytest.fixture
def close_hooks(monkeypatch: pytest.MonkeyPatch) -> None:
    for registry in ("_SLOT_CLOSE_HOOKS", "_SLOT_CLOSE_UNDO_HOOKS", "_UNTOLD_CLOSES"):
        monkeypatch.setattr(teardown, registry, {})


@pytest.mark.asyncio
async def test_an_app_hears_of_a_tab_that_was_closed_before_it_started(close_hooks: None) -> None:
    """It drives nothing yet, so the close waits for nothing; but untold, it would go on
    with a tab the person closed. A close that failed after all never happened."""
    closed: list[str] = []

    async def _closed(key: str) -> None:
        closed.append(key)

    start = Start().begin(APP)
    for key in ("tab-1", "tab-2", "tab-3"):
        assert await teardown.notify_slot_closed(APP, key) is True
    assert await teardown.notify_slot_close_undone(APP, "tab-2") is True
    assert start.spawns == [], "a closed tab is no use of the app"
    # An app may register from a thread of its own.
    await asyncio.to_thread(teardown.register_slot_close_hook, APP, _closed)
    await async_wait_until(lambda: len(closed) == 2)
    assert closed == ["tab-1", "tab-3"]
    teardown.register_slot_close_hook(APP, _closed)
    assert await teardown.notify_slot_closed(APP, "tab-4") is True
    assert closed == ["tab-1", "tab-3", "tab-4"]


@pytest.mark.asyncio
async def test_an_app_that_is_uninstalled_is_told_of_no_tab(close_hooks: None) -> None:
    Start().begin(APP)
    assert await teardown.notify_slot_closed(APP, "tab-1") is True
    teardown.forget_app_hooks(APP)
    assert teardown._UNTOLD_CLOSES == {}


# ── what the app's own code asks for as it starts ────────────────────────────


@pytest.mark.asyncio
async def test_an_app_may_ask_under_its_own_lock_from_its_on_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The start holds the app's lifecycle lock around the hook, which would wait there for
    the start that waits for it. A task the hook leaves behind holds the start's end up until
    it is done, and takes the lock itself after that."""
    from kiro_crew.apps import agent_refresh_sdk, manager
    from kiro_crew.apps.lifecycle_sdk import AppLifecycleSDK

    monkeypatch.setattr(manager, "is_app_enabled", lambda _n: True)
    rewritten = agent_refresh_sdk.AgentRefresh(refreshed=(f"{APP}/a",), declared=1)
    monkeypatch.setattr(agent_refresh_sdk, "_refresh_while_enabled", lambda _n: rewritten)
    answers: list[Any] = []
    checking, may_end = threading.Event(), threading.Event()
    left: list[asyncio.Task[Any]] = []

    def _slow_check() -> None:
        checking.set()
        wait_until(may_end.is_set)

    async def _on_startup(_name: str) -> None:
        answers.append(await agent_refresh_sdk.refresh_own_agents(APP))
        answers.append((await AppLifecycleSDK(APP).admit()).admitted)
        left.append(asyncio.create_task(AppLifecycleSDK(APP).admit(_slow_check)))
        await async_wait_until(checking.is_set)

    boot_start.arm([row()])
    boot_start.begin(nothing, _on_startup)
    up = asyncio.create_task(boot_start.bring_up(APP, backend=False))
    await async_wait_until(lambda: APP not in current()._lent and checking.is_set())
    assert answers == [rewritten, True]
    assert app_lifecycle_lock(APP).locked() and not up.done()
    may_end.set()
    assert await await_until(up) is True
    assert (await await_until(left[0])).admitted is True
    assert boot_start.own_lock(APP) is app_lifecycle_lock(APP)


@pytest.mark.asyncio
async def test_nobody_else_gets_the_lock_a_start_lends(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another app's code, or a request, waits for the start."""
    start = Start().begin(APP)
    boot_start.ask(APP)
    await until_parked(start.spawn_may_end)
    assert boot_start.own_lock(APP) is app_lifecycle_lock(APP)
    monkeypatch.setattr(boot_start, "_started_by", MagicMock(get=lambda: "another-app"))
    assert boot_start.own_lock(APP) is app_lifecycle_lock(APP)
    await start.finish()


# ── failures ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_failed_spawn_or_load_costs_that_app_alone(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Hooks still load without a backend, whoever waits is answered, and the lock is free
    for the owner to turn the app off and on."""
    loaded: list[str] = []

    async def _spawn(name: str) -> None:
        if name == "no-backend":
            raise RuntimeError("no worker thread")

    async def _load(name: str) -> None:
        if name == "no-hooks":
            raise OSError("data dir unwritable")
        loaded.append(name)

    names = ("no-backend", "no-hooks", "ok")
    boot_start.arm([row(name) for name in names])
    boot_start.begin(_spawn, _load)
    asked = asyncio.create_task(boot_start.bring_up("no-hooks", backend=False))
    await boot_start.start_the_rest(lambda: False)
    assert await await_until(asked) is True
    assert sorted(loaded) == ["no-backend", "ok"]
    assert await boot_start.wait_until_all_started()
    assert not any(app_lifecycle_lock(name).locked() for name in names)
    assert "the backend of no-backend was not started" in caplog.text
    assert "loading no-hooks failed" in caplog.text


# ── crons ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_cron_timer_waits_for_no_app() -> None:
    """A job of an app waits for its app itself (``test_cron_app_wait.py``)."""
    from kiro_crew.slack.gateway import GatewayOrchestrator

    gateway = SimpleNamespace(
        _no_crons=False,
        _cron_reconciled=True,
        _cron_armed=False,
        cron_svc=SimpleNamespace(start=AsyncMock(), start_reaper=MagicMock()),
        sessions=object(),
    )
    Start().begin(APP)
    await GatewayOrchestrator._start_cron_after_memory_ready(gateway)
    gateway.cron_svc.start.assert_awaited_once()
    assert gateway._cron_armed is True


@pytest.mark.asyncio
async def test_run_now_on_an_app_job_starts_the_app_and_reads_the_job_again() -> None:
    """The app's start matches its stored jobs to its current manifest, so the job the
    person clicked can be gone by the time the app is up: that is a missing job, and
    never a run of the old entry."""
    from kiro_crew.dashboard.handlers import cron_runs

    stored = SimpleNamespace(id="j1", name="sync", created_by=f"app:{APP}")
    crons = SimpleNamespace(
        get_job_async=AsyncMock(side_effect=[stored, None]),
        raise_if_store_unreadable=lambda: None,
        trigger_run=MagicMock(side_effect=AssertionError("ran a job that is gone")),
        get_history=lambda: SimpleNamespace(get_job_history=AsyncMock(return_value=([], 0))),
    )
    app = web.Application()
    app["state"] = SimpleNamespace(crons=crons)
    app.router.add_post("/api/crons/{job_id}/run", cron_runs.api_cron_run)
    start = Start().begin(APP)
    async with TestClient(TestServer(app)) as client:
        asked = asyncio.create_task(client.post("/api/crons/j1/run"))
        await until_parked(start_over())
        start.let_go()
        assert (await await_until(asked, what="the run")).status == 404
    assert crons.get_job_async.await_count == 2


@pytest.mark.asyncio
async def test_the_boot_is_not_marked_healthy_while_apps_still_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The marker tells the next boot that the whole startup battery got away, and the
    apps' backends are part of it."""
    from kiro_crew.dashboard import server

    written: list[str] = []
    monkeypatch.setattr(server, "record_healthy_boot", lambda: written.append("healthy"))
    state = SimpleNamespace(_background_tasks=set())
    start = Start().begin(APP)
    server._dispatch_healthy_boot_marker(state)
    (marker,) = state._background_tasks
    await until_parked(start_over())
    assert written == []
    await start.finish()
    await await_until(marker)
    assert written == ["healthy"]
