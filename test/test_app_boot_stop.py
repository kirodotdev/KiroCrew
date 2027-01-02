"""A gateway stop that lands while enabled apps start, or before they have.

Nothing more begins, everyone who waits for a starting app is answered, the hook in
progress gets its grace, and every lifecycle lock is free again, all before the web
server waits for its requests in flight. The backends' own half, a spawn that ends its
child, is in ``test_app_backend_launch_stop.py``.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from app_boot_helpers import APP, Start, current, nothing, row, start_over

from kiro_crew import pre_exec_stops, shutdown_event
from kiro_crew.apps import boot_start, hook_reconcile, hooks_integration, starting_servers
from kiro_crew.apps.manager import app_lifecycle_lock
from kiro_crew.apps.route_registry import RouteRegistry
from kiro_crew.dashboard import server
from kiro_crew.dashboard.slowloris import build_hardened_runner
from kiro_crew.testing.wait import async_wait_until, await_until, until_parked


@pytest.mark.asyncio
async def test_a_stop_in_the_middle_starts_nothing_more_and_frees_the_locks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The app whose hooks began is shut down like any other; the one that was still
    spawning and the one nobody had asked for have run nothing, so their shutdown hook must
    not be what starts their code."""
    names = ("began", "spawning", "owed")
    start = Start()
    start.held = {"spawning": asyncio.Event()}
    start.spawn_may_end.set()
    start.begin(*names)
    boot_start.ask("began")
    boot_start.ask("spawning")
    await until_parked(start.hooks_may_end)
    await until_parked(start.held["spawning"])

    stopped = asyncio.create_task(boot_start.stop())
    await async_wait_until(boot_start.stopping)
    start.let_go()
    await await_until(stopped)
    boot_start.ask("owed")
    assert (start.loads, current()._tasks) == (["began"], {})
    assert not any(app_lifecycle_lock(name).locked() for name in names)

    dispatcher = MagicMock(dispatch_shutdown=AsyncMock(return_value=[]))
    monkeypatch.setattr(hooks_integration, "_lifecycle_dispatcher", dispatcher)
    monkeypatch.setattr(
        hooks_integration,
        "list_apps",
        lambda: [{"name": n, "enabled": True} for n in names],
    )
    monkeypatch.setattr(hooks_integration, "_stop_spawned_backends", nothing)
    monkeypatch.setattr(hooks_integration, "_stop_sandboxed_children", nothing)
    await hooks_integration.on_gateway_shutdown()
    (asked,) = dispatcher.dispatch_shutdown.await_args.args
    assert [row["name"] for row in asked] == ["began"]


def _hook_app(name: str) -> dict[str, Any]:
    hooks = {"on_startup": "backend.hooks:on_startup", "on_shutdown": "backend.hooks:on_shutdown"}
    return {"name": name, "enabled": True, "manifest": {"backend": {"hooks": hooks}}}


@pytest.fixture
def stop_signal() -> Any:
    """The process-wide stop signal, which ``run`` has long before the web server stops."""
    yield shutdown_event
    shutdown_event.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["shutdown", "restart"])
async def test_the_reconciler_loads_no_app_whose_lock_a_stop_freed(
    monkeypatch: pytest.MonkeyPatch, stop_signal: Any, ending: str
) -> None:
    """Its tick waits on the lock of an app that starts. A stop frees that lock with the app
    enabled and nothing of it loaded, which is what the tick loads. The same goes for an app
    that was enabled since the gateway started."""
    loaded: list[str] = []

    async def _enable(name: str, *_a: Any, **_kw: Any) -> None:
        loaded.append(name)

    monkeypatch.setattr(hook_reconcile, "on_app_enable", _enable)
    monkeypatch.setattr(hook_reconcile, "get_app", _hook_app)
    monkeypatch.setattr(hook_reconcile, "hook_enable_denied", lambda _n: "")
    start = Start().begin(APP)
    boot_start.ask(APP)
    await until_parked(start.spawn_may_end)
    async with app_lifecycle_lock("enabled-since"):
        tick = asyncio.create_task(
            hook_reconcile.reconcile_once([_hook_app(APP), _hook_app("enabled-since")])
        )
        await until_parked(app_lifecycle_lock(APP))
        await until_parked(app_lifecycle_lock("enabled-since"))
        if ending == "shutdown":
            stop_signal.set()
            start.let_go()
        else:
            await await_until(asyncio.create_task(boot_start.stop_before_exec()))
    await await_until(tick)
    assert loaded == []
    assert not app_lifecycle_lock(APP).locked()
    await boot_start.stop()


@pytest.mark.asyncio
async def test_an_app_loaded_outside_its_start_is_shut_down_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An enable that ran its hooks after the start gave up on it: its code runs, so its
    shutdown hook is owed."""
    Start().begin(APP)
    await boot_start.stop()
    assert boot_start.never_began(APP)
    monkeypatch.setattr(hooks_integration, "app_execution_denied", lambda *_a, **_kw: "")
    monkeypatch.setattr(hooks_integration, "_prepare_app_context_from_info", AsyncMock())
    dispatcher = MagicMock(
        _invoke=AsyncMock(return_value=True),
        cache_shutdown_for=AsyncMock(),
        dispatch_shutdown=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(hooks_integration, "_lifecycle_dispatcher", dispatcher)
    monkeypatch.setattr(hooks_integration, "_publish_hook_health", lambda *_a: None)
    monkeypatch.setattr(hooks_integration, "list_apps", lambda: [_hook_app(APP)])
    monkeypatch.setattr(hooks_integration, "_stop_spawned_backends", nothing)
    monkeypatch.setattr(hooks_integration, "_stop_sandboxed_children", nothing)
    await hooks_integration.on_app_enable(APP, _hook_app(APP))
    await hooks_integration.on_gateway_shutdown()
    (asked,) = dispatcher.dispatch_shutdown.await_args.args
    assert [row["name"] for row in asked] == [APP]


@pytest.mark.asyncio
async def test_a_hook_that_outlives_its_grace_is_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(boot_start, "_STOP_WAIT_SECS", 0.0)
    start = Start().begin(APP)
    start.spawn_may_end.set()
    boot_start.ask(APP)
    await until_parked(start.hooks_may_end)
    hook = current()._tasks[APP]
    await await_until(asyncio.create_task(boot_start.stop()))
    assert hook.cancelled()
    assert not app_lifecycle_lock(APP).locked()


@pytest.mark.asyncio
async def test_a_stop_does_not_wait_for_an_app_that_is_still_installing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its spawn can take minutes more and has no child to end, so only a hook in progress
    is worth a wait. An hour of grace makes any other wait fail the test."""
    monkeypatch.setattr(boot_start, "_STOP_WAIT_SECS", 3600.0)  # flake-ok: never waited out
    start = Start().begin(APP)
    boot_start.ask(APP)
    await until_parked(start.spawn_may_end)
    await await_until(asyncio.create_task(boot_start.stop()))
    assert start.loads == []
    assert not app_lifecycle_lock(APP).locked()


@pytest.mark.asyncio
async def test_a_start_that_failed_before_the_accept_starts_no_app() -> None:
    boot_start.arm([row()])
    await boot_start.stop()
    assert await boot_start.bring_up(APP, backend=False) is False


@pytest.mark.asyncio
async def test_an_app_the_stop_cut_off_is_never_reached(monkeypatch: pytest.MonkeyPatch) -> None:
    """A request still in flight after the stop would otherwise be signed and sent to a
    fixed port the app's backend never took."""
    from kiro_crew.apps import routes, routes_proxy

    monkeypatch.setattr(routes, "is_app_enabled", lambda _n: True)
    monkeypatch.setattr(routes, "get_app_manifest", lambda _n: None)
    monkeypatch.setattr(
        routes_proxy, "_resolve_app_backend_url", lambda _n: pytest.fail("resolved a port")
    )
    start = Start().begin(APP)
    boot_start.ask(APP)
    await until_parked(start.spawn_may_end)
    await await_until(asyncio.create_task(boot_start.stop()))
    request = make_mocked_request(
        "GET", f"/apps/{APP}/api/items", match_info={"name": APP, "path": "items"}
    )
    refused = await routes_proxy.handle_app_api_proxy(request)
    assert isinstance(refused, web.Response) and refused.text is not None
    assert (refused.status, json.loads(refused.text)["code"]) == (503, "app_starting")


@pytest.mark.asyncio
async def test_a_stop_answers_what_waits_for_an_app_without_a_bound() -> None:
    """A run of the app's job, and what follows once every app has started."""
    Start().begin(APP)
    waits = [
        asyncio.create_task(boot_start.bring_up_for_job(APP)),
        asyncio.create_task(boot_start.wait_until_all_started()),
    ]
    await until_parked(start_over(), count=2)
    boot_start.request_stop()
    assert [await await_until(wait) for wait in waits] == [False, False]
    await boot_start.stop()


@pytest.fixture
def settled_app(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """What ``_settle_apps`` wires around the start, with the rest of the app platform off."""
    from kiro_crew.apps import dev_mode
    from kiro_crew.shared_crew import wiring

    order: list[str] = []

    async def _sweep() -> None:
        order.append("backends")

    monkeypatch.setattr(wiring, "install", lambda _state: None)
    monkeypatch.setattr(server, "init_hooks_system", lambda *_a, **_kw: None)
    monkeypatch.setattr(server, "init_hook_reconciler", lambda **_kw: None)
    monkeypatch.setattr(server, "vet_enabled_apps", lambda: [{"name": APP, "enabled": True}])
    monkeypatch.setattr(server, "stop_hook_reconciler", nothing)
    monkeypatch.setattr(server, "on_gateway_shutdown", _sweep)
    monkeypatch.setattr(dev_mode, "stop_dev_mode_watcher", nothing)
    return SimpleNamespace(order=order)


@pytest.mark.asyncio
async def test_what_waits_for_a_starting_app_does_not_hold_up_the_shutdown(
    monkeypatch: pytest.MonkeyPatch, settled_app: SimpleNamespace
) -> None:
    """The web server drains its requests in flight before any cleanup hook runs, and the
    whole graceful shutdown has ten seconds. Neither a request that waits for the app nor
    a change that waits for its lifecycle lock may spend them. Both waits are an hour long
    here, so a shutdown that sits one out fails the test."""
    monkeypatch.setattr(boot_start, "START_WAIT_SECS", 3600.0)  # flake-ok: never waited out
    app = web.Application()
    RouteRegistry(app).ensure_catch_all()

    async def _disable(_request: web.Request) -> web.Response:
        async with app_lifecycle_lock(APP):
            return web.json_response({"locked": True})

    app.router.add_post("/disable", _disable)
    await server._settle_apps(app, MagicMock())
    runner = build_hardened_runner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    host, port = runner.addresses[0][:2]
    start = Start()
    boot_start.begin(start.spawn, start.load)

    async def _ask(session: aiohttp.ClientSession, method: str, path: str) -> tuple[int, Any]:
        async with session.request(method, f"http://{host}:{port}{path}") as resp:
            return resp.status, await resp.json()

    async with aiohttp.ClientSession() as session:
        held = asyncio.create_task(_ask(session, "GET", f"/api/apps/{APP}/ping"))
        await until_parked(start_over())
        change = asyncio.create_task(_ask(session, "POST", "/disable"))
        await until_parked(app_lifecycle_lock(APP))
        await await_until(asyncio.create_task(runner.cleanup()))
        assert settled_app.order == ["backends"]
        status, body = await await_until(held)
        assert (status, body["code"]) == (503, "app_starting")
        assert await await_until(change) == (200, {"locked": True})


@pytest.mark.asyncio
async def test_an_in_place_restart_ends_the_start(
    monkeypatch: pytest.MonkeyPatch, settled_app: SimpleNamespace
) -> None:
    """It runs no cleanup hook and gives no stop signal, so the start has a stop of its own
    before the exec. A session start held for an app's server must not go on to launch a
    process then: nobody is left to stop it."""
    manifest = {
        "backend": {"entryPoint": "server.py"},
        "mcpServers": {"api": {"url": "http://localhost:9100/mcp"}},
    }
    monkeypatch.setattr(server, "vet_enabled_apps", lambda: [row(APP, **manifest)])
    app = web.Application()
    await server._settle_apps(app, MagicMock())
    start = Start()
    boot_start.begin(start.spawn, start.load)
    boot_start.ask(APP)
    await until_parked(start.spawn_may_end)
    held = asyncio.create_task(starting_servers.wait_for_starting_app_servers())

    await await_until(asyncio.create_task(pre_exec_stops.run_pre_exec_stops()))
    assert boot_start.stopping()
    assert (start.loads, current()._tasks) == ([], {})
    assert not app_lifecycle_lock(APP).locked()
    assert starting_servers._pending() and not held.done()
    held.cancel()


@pytest.mark.asyncio
async def test_a_shutdown_leaves_no_stop_of_the_start_behind(settled_app: SimpleNamespace) -> None:
    """The exit runs what is still registered, and the cleanup hook has done this one."""
    app = web.Application()
    await server._settle_apps(app, MagicMock())
    assert "App start" in pre_exec_stops._stops
    for hook in app.on_cleanup:
        await hook(app)
    assert "App start" not in pre_exec_stops._stops
    assert settled_app.order == ["backends"]
