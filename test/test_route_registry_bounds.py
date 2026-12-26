"""Bounds on an in-gateway app route handler.

An app's own route handler runs on the gateway's loop, so a handler that waits on
slow work holds the request, its threads and its connection for as long as it waits.
A remote tunnel gives up on such a request after about 100 seconds and the client
leaves, but the handler keeps running. Three bounds apply now:

* A handler that has not started its response at its limit is cancelled and the
  client gets a 504. A response whose first bytes are already out (a stream, a long
  download) is not cut. A route raises its own limit with ``timeout_secs``, and a
  core caller that waits longer raises it with ``APP_ROUTE_BOUND_KEY``.
* A GET handler is cancelled when its client disconnects. Other methods run on,
  since their work can change state that must not be left half done.
* ``asyncio.to_thread`` and ``run_in_executor(None, ...)`` calls made by a route
  handler run on the ``mc-app`` pool, so app work does not queue the gateway's own
  blocking calls behind it.

No test waits on the real limit: the limit is lifted to ``FALLBACK_TIMEOUT_SECS``
and a test that needs the deadline fires the recorded watch's deadline itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

import kiro_crew.apps.route_registry as route_registry_module
from kiro_crew import executors
from kiro_crew.apps.context import AppContext
from kiro_crew.apps.route_registry import RouteRegistry, _RegisteredRoute
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

APP = "demo"


@pytest.fixture(autouse=True)
def _quiet_sel_and_lift_the_limit(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(route_registry_module, "sel", lambda: MagicMock())
    # raising=False: on a host without the bound the attribute does not exist yet,
    # and the test must then fail on behaviour, not on the patch.
    _floor_monkeypatch.setattr(
        route_registry_module, "_APP_ROUTE_TIMEOUT_SECS", FALLBACK_TIMEOUT_SECS, raising=False
    )


@pytest.fixture
def watches(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every handler watch the registry builds, with the limit it was given."""
    built: list[Any] = []
    real = getattr(route_registry_module, "_HandlerWatch", None)
    if real is None:
        return built

    class _Recording(real):  # type: ignore[misc, valid-type]
        def __init__(self, request: Any, bound: Any, limit: float, **kw: Any) -> None:
            super().__init__(request, bound, limit, **kw)
            self.limit = limit
            built.append(self)

    monkeypatch.setattr(route_registry_module, "_HandlerWatch", _Recording)
    return built


def _app_with(handler: Any, *, method: str = "GET") -> web.Application:
    app = web.Application()
    registry = RouteRegistry(app)
    registry._routes[APP] = [
        _RegisteredRoute(method=method, path="/r", handler=handler, has_params=False)
    ]
    registry._contexts[APP] = MagicMock()
    registry.ensure_catch_all()
    return app


@contextlib.asynccontextmanager
async def _served(app: web.Application) -> AsyncIterator[tuple[str, int]]:
    """Serve *app* on loopback as the gateway does, with handler cancellation off.

    aiohttp's ``TestServer`` turns handler cancellation on, which would cancel every
    handler on disconnect and hide what the gateway's own server does.
    """
    runner = web.AppRunner(app, handler_cancellation=False)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        host, port = runner.addresses[0][:2]
        yield host, port
    finally:
        await runner.cleanup()


async def _send_then_drop(address: tuple[str, int], method: str, parked: asyncio.Event) -> None:
    """Send one request on a raw connection and close it once the handler is parked."""
    _reader, writer = await asyncio.open_connection(*address)
    writer.write(
        f"{method} /api/apps/{APP}/r HTTP/1.1\r\nHost: test\r\nContent-Length: 0\r\n\r\n".encode()
    )
    await writer.drain()
    await asyncio.wait_for(parked.wait(), FALLBACK_TIMEOUT_SECS)
    writer.close()
    await writer.wait_closed()


class TestTimeBound:
    @pytest.mark.asyncio
    async def test_handler_past_its_limit_gets_504_and_is_cancelled(
        self, watches: list[Any], caplog: pytest.LogCaptureFixture
    ) -> None:
        parked = asyncio.Event()
        cancelled = asyncio.Event()
        release = asyncio.Event()

        async def handler(request: web.Request, ctx: Any) -> web.Response:
            parked.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return web.json_response({"ok": True})

        try:
            async with TestClient(TestServer(_app_with(handler))) as client:
                pending = asyncio.ensure_future(client.get(f"/api/apps/{APP}/r"))
                await asyncio.wait_for(parked.wait(), FALLBACK_TIMEOUT_SECS)
                [watch] = watches
                with caplog.at_level(logging.WARNING, logger="kiro_crew.apps.route_registry"):
                    watch._at_deadline()
                    resp = await asyncio.wait_for(pending, FALLBACK_TIMEOUT_SECS)
                assert resp.status == 504
                assert await resp.json() == {
                    "error": "app route timed out",
                    "code": "app_route_timeout",
                    "app": APP,
                    "route": "GET /r",
                }
        finally:
            release.set()
        assert cancelled.is_set()
        warnings = [
            r.getMessage()
            for r in caplog.records
            if r.name == "kiro_crew.apps.route_registry" and r.levelno >= logging.WARNING
        ]
        assert len(warnings) == 1 and APP in warnings[0] and "GET /r" in warnings[0]

    @pytest.mark.asyncio
    async def test_handler_own_timeout_error_stays_the_502_path(self) -> None:
        async def handler(request: web.Request, ctx: Any) -> web.Response:
            raise TimeoutError("the app's own upstream timed out")

        async with TestClient(TestServer(_app_with(handler))) as client:
            resp = await client.get(f"/api/apps/{APP}/r")
            assert resp.status == 502
            assert (await resp.json())["code"] == "app_route_failed"

    @pytest.mark.asyncio
    async def test_started_response_is_not_cut_at_the_deadline(self, watches: list[Any]) -> None:
        parked = asyncio.Event()
        go = asyncio.Event()

        async def handler(request: web.Request, ctx: Any) -> web.StreamResponse:
            resp = web.StreamResponse()
            await resp.prepare(request)
            await resp.write(b"first;")
            parked.set()
            await go.wait()
            await resp.write(b"second")
            await resp.write_eof()
            return resp

        try:
            async with TestClient(TestServer(_app_with(handler))) as client:
                pending = asyncio.ensure_future(client.get(f"/api/apps/{APP}/r"))
                await asyncio.wait_for(parked.wait(), FALLBACK_TIMEOUT_SECS)
                [watch] = watches
                watch._at_deadline()
                go.set()
                resp = await asyncio.wait_for(pending, FALLBACK_TIMEOUT_SECS)
                assert resp.status == 200
                assert await resp.text() == "first;second"
        finally:
            go.set()


@dataclass
class OwnRoute:
    """An app's own route class, with the optional bound, as an installed app writes it."""

    method: str
    path: str
    handler: Any
    timeout_secs: Any = None


async def _ok(request: web.Request, ctx: Any) -> web.Response:
    return web.json_response({"ok": True})


async def _registry_for(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, route: Any
) -> RouteRegistry:
    monkeypatch.setattr(
        route_registry_module, "load_app_module", lambda *_a, **_k: lambda _ctx: [route]
    )
    registry = RouteRegistry(MagicMock())
    ctx = AppContext(name=APP, data_dir=tmp_path)
    await registry.register_app_routes(APP, tmp_path, "backend/routes.py", ctx)
    return registry


def _mocked(path: str = "x", method: str = "GET") -> web.Request:
    return make_mocked_request(
        method, f"/api/apps/{APP}/{path}", match_info={"app_name": APP, "path": path}
    )


class TestLimit:
    @pytest.mark.asyncio
    async def test_own_route_timeout_secs_sets_the_limit(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, watches: list[Any]
    ) -> None:
        registry = await _registry_for(monkeypatch, tmp_path, OwnRoute("POST", "/x", _ok, 600))
        assert registry._routes[APP][0].timeout_secs == 600
        assert (await registry.dispatch(_mocked(method="POST"))).status == 200
        assert [w.limit for w in watches] == [600]

    @pytest.mark.asyncio
    async def test_route_without_timeout_secs_keeps_the_default(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, watches: list[Any]
    ) -> None:
        registry = await _registry_for(monkeypatch, tmp_path, OwnRoute("GET", "/x", _ok))
        assert registry._routes[APP][0].timeout_secs is None
        assert (await registry.dispatch(_mocked())).status == 200
        assert [w.limit for w in watches] == [FALLBACK_TIMEOUT_SECS]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("value", [0, -1, 3601, True, 1.5, "60"])
    async def test_out_of_range_timeout_secs_keeps_the_default_with_a_warning(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
        value: Any,
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="kiro_crew.apps.route_registry"):
            registry = await _registry_for(monkeypatch, tmp_path, OwnRoute("GET", "/x", _ok, value))
        assert registry._routes[APP][0].timeout_secs is None
        assert any(
            r.name == "kiro_crew.apps.route_registry" and "timeout_secs" in r.getMessage()
            for r in caplog.records
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("caller_waits", "limit"), [(600, 600), (1, FALLBACK_TIMEOUT_SECS)])
    async def test_a_core_caller_wait_lifts_the_limit_and_never_lowers_it(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        watches: list[Any],
        caller_waits: int,
        limit: float,
    ) -> None:
        from kiro_crew.apps.route_registry import APP_ROUTE_BOUND_KEY

        registry = await _registry_for(monkeypatch, tmp_path, OwnRoute("POST", "/x", _ok))
        request = _mocked(method="POST")
        request[APP_ROUTE_BOUND_KEY] = caller_waits
        assert (await registry.dispatch(request)).status == 200
        assert [w.limit for w in watches] == [limit]


class TestDisconnect:
    @pytest.fixture(autouse=True)
    def _poll_every_turn(self, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
        # 0: the watch checks the connection on every loop turn, so no test waits
        # out a poll interval.
        _floor_monkeypatch.setattr(route_registry_module, "_DISCONNECT_POLL_SECS", 0, raising=False)

    @pytest.mark.asyncio
    async def test_get_handler_is_cancelled_when_its_client_disconnects(self) -> None:
        parked = asyncio.Event()
        cancelled = asyncio.Event()
        release = asyncio.Event()

        async def handler(request: web.Request, ctx: Any) -> web.Response:
            parked.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return web.json_response({"ok": True})

        try:
            async with _served(_app_with(handler)) as address:
                await _send_then_drop(address, "GET", parked)
                await asyncio.wait_for(cancelled.wait(), FALLBACK_TIMEOUT_SECS)
        finally:
            release.set()

    @pytest.mark.asyncio
    async def test_post_handler_runs_on_after_its_client_disconnects(self) -> None:
        parked = asyncio.Event()
        go = asyncio.Event()
        finished = asyncio.Event()
        cancelled = asyncio.Event()
        seen: list[web.Request] = []

        async def handler(request: web.Request, ctx: Any) -> web.Response:
            seen.append(request)
            parked.set()
            try:
                await go.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            finished.set()
            return web.json_response({"ok": True})

        try:
            async with _served(_app_with(handler, method="POST")) as address:
                await _send_then_drop(address, "POST", parked)
                # The server has seen the close: a GET's watch would cancel on this turn.
                await async_wait_until(lambda: seen[0].transport is None)
                assert not cancelled.is_set()
                go.set()
                await asyncio.wait_for(finished.wait(), FALLBACK_TIMEOUT_SECS)
        finally:
            go.set()
        assert not cancelled.is_set()


class TestAppPool:
    @pytest.mark.asyncio
    async def test_route_handler_blocking_calls_run_on_the_app_pool(self) -> None:
        executors.configure_default_executor(app_pool=True)

        def thread_name() -> str:
            return threading.current_thread().name

        async def handler(request: web.Request, ctx: Any) -> web.Response:
            loop = asyncio.get_running_loop()
            return web.json_response(
                {
                    "to_thread": await asyncio.to_thread(thread_name),
                    "run_in_executor": await loop.run_in_executor(None, thread_name),
                }
            )

        async with TestClient(TestServer(_app_with(handler))) as client:
            body = await (await client.get(f"/api/apps/{APP}/r")).json()
        assert body["to_thread"].startswith("mc-app")
        assert body["run_in_executor"].startswith("mc-app")
        assert (await asyncio.to_thread(thread_name)).startswith("mc-default")

    @pytest.mark.asyncio
    async def test_startup_builds_no_app_pool_until_the_first_dispatch(self) -> None:
        # The boot path takes no new work: the mc-app threads start off the loop,
        # on the first app-route dispatch, not in configure_default_executor.
        executors.configure_default_executor(app_pool=True)
        router = executors._app_routers[asyncio.get_running_loop()]
        assert router._app_pool is None
        await executors.prepare_app_pool()
        built = router._app_pool
        assert built is not None
        await executors.prepare_app_pool()
        assert router._app_pool is built

    @pytest.mark.asyncio
    async def test_a_pool_that_cannot_start_leaves_app_calls_on_the_default_pool(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        executors.configure_default_executor(app_pool=True)
        router = executors._app_routers[asyncio.get_running_loop()]

        def refuse() -> None:
            raise RuntimeError("can't start new thread")

        monkeypatch.setattr(router, "build_app_pool", refuse)

        def thread_name() -> str:
            return threading.current_thread().name

        async def handler(request: web.Request, ctx: Any) -> web.Response:
            return web.json_response({"to_thread": await asyncio.to_thread(thread_name)})

        async with TestClient(TestServer(_app_with(handler))) as client:
            response = await client.get(f"/api/apps/{APP}/r")
            body = await response.json()
        assert response.status == 200
        assert body["to_thread"].startswith("mc-default")

    def test_a_shut_down_router_builds_no_app_pool(self) -> None:
        router = executors._AppRoutingExecutor(max_workers=1, thread_name_prefix="mc-default")
        router.shutdown(wait=True)
        router.build_app_pool()
        assert router._app_pool is None
