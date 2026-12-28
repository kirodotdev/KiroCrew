"""One runner, one listener, one set of connections; the application behind them changes once.

Every test drives :class:`kiro_crew.dashboard.staged_runner.StagedRunner` over a real
loopback listener, bound as the gateway binds its own: what a staged start promises is about
connections that were opened before the application that serves them existed.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
from aiohttp import web

from kiro_crew.dashboard.listener_guard import ListenerGuard
from kiro_crew.dashboard.server import _bind_once
from kiro_crew.dashboard.slowloris import SlowlorisServer
from kiro_crew.dashboard.staged_runner import NotYet, StagedRunner
from kiro_crew.testing.wait import (
    async_wait_until,
    await_until,
    default_timeout,
    finished,
    until_parked,
)

pytestmark = pytest.mark.asyncio

_LIMIT = 60 * 1024 * 1024
_UPLOAD = b"y" * 5_000_000
_FIRST_PATHS = ("/", "/list", "/api/live")


def _first() -> web.Application:
    """The small application: a page, and a list it always leaves to the whole one."""

    @web.middleware
    async def note_the_caller(request: web.Request, handler: Any) -> web.StreamResponse:
        request["user"] = "from-first"
        return await handler(request)

    async def page(_request: web.Request) -> web.Response:
        return web.Response(text="page")

    async def not_yet(_request: web.Request) -> web.Response:
        raise NotYet

    app = web.Application(client_max_size=_LIMIT, middlewares=[note_the_caller])
    app.router.add_get("/", page)
    app.router.add_get("/api/live", page)
    app.router.add_get("/list", not_yet)
    return app


def _whole(log: list[str], *, fails: bool = False) -> web.Application:
    """The whole application: it says what it was asked, and logs each of its signals."""
    sockets: list[web.WebSocketResponse] = []

    async def echo(request: web.Request) -> web.Response:
        body = await request.read()
        log.append(f"{request.method} {request.path}")
        return web.Response(text=f"whole {request.path} {request.get('user')} {len(body)}")

    async def websocket(request: web.Request) -> web.WebSocketResponse:
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        sockets.append(socket)
        async for message in socket:
            await socket.send_str(f"echo {message.data}")
        return socket

    async def on_startup(_app: web.Application) -> None:
        log.append("startup")
        if fails:
            raise RuntimeError("the entry port is in use")

    async def on_shutdown(_app: web.Application) -> None:
        log.append("shutdown")
        for socket in sockets:
            await socket.close(code=1001)

    async def on_cleanup(_app: web.Application) -> None:
        log.append("cleanup")

    app = web.Application(client_max_size=_LIMIT)
    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)
    app.on_cleanup.append(on_cleanup)
    app.router.add_get("/ws", websocket)
    app.router.add_route("*", "/{path:.*}", echo)
    return app


class _Start:
    """A staged start that has just begun to accept, with a client on its listener."""

    async def __aenter__(self) -> "_Start":
        self.runner = StagedRunner(
            _first(), mine=lambda r: r.method == "GET" and r.path in _FIRST_PATHS
        )
        await self.runner.setup()
        self.site = web.SockSite(self.runner, _bind_once("127.0.0.1", 0))
        await self.site.start()
        self.port = self.runner.addresses[0][1]
        self.client = aiohttp.ClientSession(f"http://127.0.0.1:{self.port}")
        #: One connection, kept alive, for everything asked through it.
        self.one = aiohttp.ClientSession(
            f"http://127.0.0.1:{self.port}", connector=aiohttp.TCPConnector(limit=1)
        )
        self.asked: list[asyncio.Task[Any]] = []
        return self

    async def __aexit__(self, *_exc: object) -> None:
        for task in self.asked:
            task.cancel()
        await finished(asyncio.gather(*self.asked, return_exceptions=True), "the requests")
        await self.client.close()
        await self.one.close()
        await finished(self.runner.cleanup(), "the stop")

    def ask(self, path: str, *, method: str = "GET", **kwargs: Any) -> asyncio.Task[Any]:
        """Ask in a task: status, body and headers, or a websocket for ``/ws``."""

        async def answer() -> Any:
            async with self.client.request(method, path, **kwargs) as response:
                body = await response.text()
                return SimpleNamespace(status=response.status, text=body, headers=response.headers)

        task = asyncio.ensure_future(self.client.ws_connect(path) if path == "/ws" else answer())
        self.asked.append(task)
        return task

    async def waiting(self, count: int) -> None:
        """Until *count* requests wait for the whole application."""
        await until_parked(self.runner._moved, count=count)

    async def text(self, path: str, session: aiohttp.ClientSession | None = None, **kw: Any) -> str:
        async def answer() -> str:
            method = "POST" if kw else "GET"
            async with (session or self.client).request(method, path, **kw) as response:
                return await response.text()

        return await finished(answer(), f"the answer to {path}")


async def test_what_waits_is_served_by_the_whole_application() -> None:
    log: list[str] = []
    async with _Start() as start:
        assert await start.text("/") == "page"
        read, write = start.ask("/api/x"), start.ask("/write", method="POST", data=b"hello")
        handed_on, socket = start.ask("/list"), start.ask("/ws")
        await start.waiting(4)
        await start.runner.set_up_whole(_whole(log))
        # Set up, it answers nothing: the first application still does, the rest still wait.
        assert await start.text("/") == "page"
        await start.waiting(4)
        assert log == ["startup"]
        start.runner.answer_from_whole()
        assert (await await_until(read)).text == "whole /api/x None 0"
        assert (await await_until(write)).text == "whole /write None 5"
        # What the first application noted about a caller does not reach the whole one.
        assert (await await_until(handed_on)).text == "whole /list None 0"
        opened = await await_until(socket)
        await opened.send_str("hi")
        assert (await finished(opened.receive(), "the echo")).data == "echo hi"
        assert await start.text("/") == "whole / None 0"


async def test_a_connection_of_the_first_stage_crosses_the_takeover() -> None:
    async with _Start() as start:
        assert await start.text("/", start.one) == "page"
        accepted = start.runner.server.connections
        await start.runner.set_up_whole(_whole([]))
        start.runner.answer_from_whole()
        # The upload limit is the whole application's on it, and on a new one.
        old = await start.text("/up", start.one, data=_UPLOAD)
        assert old == f"whole /up None {len(_UPLOAD)}"
        assert start.runner.server.connections == accepted
        assert await start.text("/up", data=_UPLOAD) == old


async def test_another_upload_limit_stops_the_start() -> None:
    async with _Start() as start:
        with pytest.raises(RuntimeError, match="upload limit"):
            await start.runner.set_up_whole(web.Application())
        assert await start.text("/") == "page"


async def test_the_takeover_needs_an_application_that_was_set_up() -> None:
    async with _Start() as start:
        with pytest.raises(RuntimeError, match="not set up"):
            start.runner.answer_from_whole()
        read = start.ask("/api/x")
        await start.waiting(1)
        assert not read.done()


async def test_a_start_that_hangs_says_so_and_may_still_finish() -> None:
    async with _Start() as start:
        read, handed_on = start.ask("/api/x"), start.ask("/list")
        await start.waiting(2)
        start.runner.refuse_rest("start_stalled")
        for answer in (await await_until(read), await await_until(handed_on)):
            assert answer.status == 503 and '"code": "start_stalled"' in answer.text
            assert answer.headers["Retry-After"] == "2"
            assert answer.headers["Cache-Control"] == "no-store"
            assert answer.headers["Connection"] == "close"
        # A new request is told at once, and the page goes on.
        assert (await await_until(start.ask("/api/y"))).status == 503
        assert await start.text("/") == "page"
        await start.runner.set_up_whole(_whole([]))
        start.runner.answer_from_whole()
        assert await start.text("/api/x") == "whole /api/x None 0"


async def test_another_gateways_question_is_not_answered_by_a_start_that_hangs() -> None:
    """It asks over HTTP/1.0 whether this one serves, and any answer would say that it does."""
    async with _Start() as start:
        reader, writer = await asyncio.open_connection("127.0.0.1", start.port)
        try:
            writer.write(b"GET /api/x HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
            await writer.drain()
            await start.waiting(1)
            start.runner.refuse_rest("start_stalled")
            assert (await await_until(start.ask("/api/y"))).status == 503
            await start.waiting(1)
            # A stop answers it too: the connection does not outlive the process.
            await finished(start.runner.cleanup(), "the stop")
            assert b" 503 " in await finished(reader.readline(), "the answer at the stop")
        finally:
            writer.close()


async def test_the_socket_of_a_page_waits_out_a_start_that_hangs() -> None:
    """A page whose socket is refused says that its gateway is gone, and covers its list."""
    async with _Start() as start:
        early = start.ask("/ws")
        await start.waiting(1)
        start.runner.refuse_rest("start_stalled")
        assert (await await_until(start.ask("/api/y"))).status == 503
        late = start.ask("/ws")
        await start.waiting(2)
        assert not early.done()
        await start.runner.set_up_whole(_whole([]))
        start.runner.answer_from_whole()
        for socket in (await await_until(early), await await_until(late)):
            await socket.close()


async def test_a_write_whose_client_gave_up_does_not_run() -> None:
    """The client may have sent it again: run at the takeover, it would run twice."""
    log: list[str] = []
    async with _Start() as start:
        given_up, kept = (start.ask(p, method="POST", data=b"x") for p in ("/gone", "/kept"))
        await start.waiting(2)
        given_up.cancel()
        # Until the server has seen it leave. Its handler still waits.
        await async_wait_until(
            lambda: sum(c.transport is not None for c in start.runner.server.connections) == 1
        )
        await start.runner.set_up_whole(_whole(log))
        start.runner.answer_from_whole()
        assert (await await_until(kept)).text == "whole /kept None 1"
        await start.text("/after")
        assert log == ["startup", "POST /kept", "GET /after"]


async def test_a_stop_before_the_takeover_answers_what_waits() -> None:
    async with _Start() as start:
        reads = [start.ask(f"/api/{i}") for i in range(3)]
        await start.waiting(3)
        await finished(start.runner.cleanup(), "the stop")
        answers = [await await_until(read) for read in reads]
        assert [a.status for a in answers] == [503] * 3
        assert all('"code": "start_stopped"' in a.text for a in answers)


async def test_a_stop_after_the_takeover_is_the_whole_applications() -> None:
    log: list[str] = []
    async with _Start() as start:
        await start.runner.set_up_whole(_whole(log))
        start.runner.answer_from_whole()
        opened = await await_until(start.ask("/ws"))
        stop = asyncio.ensure_future(start.runner.cleanup())
        closed = await finished(opened.receive(), "the websocket's close")
        assert closed.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
        await await_until(stop)
        assert log == ["startup", "shutdown", "cleanup"]


async def test_a_whole_application_that_fails_to_start_answers_nothing() -> None:
    log: list[str] = []
    async with _Start() as start:
        read = start.ask("/api/x")
        await start.waiting(1)
        with pytest.raises(RuntimeError, match="entry port is in use"):
            await start.runner.set_up_whole(_whole(log, fails=True))
        with pytest.raises(RuntimeError, match="not set up"):
            start.runner.answer_from_whole()
        await start.waiting(1)
        # The stop that follows cleans up what the failed start had begun.
        await finished(start.runner.cleanup(), "the stop")
        assert (await await_until(read)).status == 503
        assert log == ["startup", "shutdown", "cleanup"]


async def test_the_listener_keeps_the_gateways_own_limits() -> None:
    async with _Start() as start:
        assert isinstance(start.runner.server, SlowlorisServer)
        assert start.runner._kwargs["auto_decompress"] is False


async def _rebound(start: _Start, guard: ListenerGuard) -> None:
    """Close the listener as a failed accept on Windows does, and let *guard* rebind it."""
    before = guard.site
    guard.listener_open = lambda: guard.site is not before  # type: ignore[method-assign]
    assert await guard.check_now("test")
    assert guard.site is not before and guard.port == start.port


async def test_a_lost_listener_is_rebound_before_and_after_the_takeover() -> None:
    """The guard is armed on this runner at the first accept. What waited keeps waiting
    across a rebind, and the new listener serves whichever application answers."""
    async with _Start() as start:
        guard = ListenerGuard(
            start.runner, start.site, asyncio.Event(), interval=3600, bind_factory=_bind_once
        )
        guard.arm()
        try:
            read = start.ask("/api/x")
            await start.waiting(1)
            await _rebound(start, guard)
            assert await start.text("/", start.one) == "page"
            await start.runner.set_up_whole(_whole([]))
            start.runner.answer_from_whole()
            assert (await await_until(read)).text == "whole /api/x None 0"
            await _rebound(start, guard)
            async with aiohttp.ClientSession() as fresh:
                url = f"http://127.0.0.1:{start.port}/"
                assert await start.text(url, fresh) == "whole / None 0"
            assert guard.recoveries == 2
        finally:
            guard.stop()


_CLIENT = """\
import socket, sys
held = [socket.create_connection(("127.0.0.1", int(sys.argv[1]))) for _ in range(3)]
print("connected", flush=True)
sys.stdin.read()
"""


@pytest.mark.skipif(sys.platform != "win32", reason="only the proactor loop loses its listener")
async def test_the_page_survives_clients_killed_while_the_loop_imports(tmp_path) -> None:
    """A client process killed while its connections wait makes Windows fail the accept, and
    the loop then closes the listener for good. The start holds the loop in long imports, so
    each client here connects and dies while the loop stands still."""

    def killed_client() -> None:
        with subprocess.Popen(
            [sys.executable, "-c", _CLIENT, str(start.port)],
            cwd=tmp_path,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as client:
            assert client.stdout is not None and client.stdout.readline()
            client.kill()
            client.wait(default_timeout())

    async def page() -> str:
        async with aiohttp.ClientSession() as fresh:
            async with fresh.get(f"http://127.0.0.1:{start.port}/") as response:
                return await response.text()

    async with _Start() as start:
        guard = ListenerGuard(
            start.runner, start.site, asyncio.Event(), interval=3600, bind_factory=_bind_once
        )
        guard.arm()
        gone = (aiohttp.ClientConnectionError,)
        try:
            read = start.ask("/api/x")
            await start.waiting(1)
            killed_client()  # on the loop's own thread, on purpose
            assert await async_wait_until(page, ignoring=gone) == "page"
            await start.runner.set_up_whole(_whole([]))
            start.runner.answer_from_whole()
            assert (await await_until(read)).text == "whole /api/x None 0"
            killed_client()
            assert await async_wait_until(page, ignoring=gone) == "whole / None 0"
            assert guard.recoveries >= 1 and guard.exit_code == 0
        finally:
            guard.stop()
