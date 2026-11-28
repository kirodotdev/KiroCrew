"""The loopback MCP site an account's MCP registry points Crew's servers at.

Why it exists and what the engine does with it: :mod:`kiro_crew.acp.kas_registry_loopback`.

``http://127.0.0.1:<LOOPBACK_PORT>/mcp/<server>`` speaks MCP streamable HTTP and
relays each MCP session to its own stdio child: the exact launch, session token
included, that the calling session's element named. It is a separate listener,
not a dashboard route: no dashboard cookie, CSRF or tailnet rule applies to it,
and none of the dashboard's routes are reachable through it.

Who gets in. A request is served only when the kernel says its TCP peer socket
belongs to a KAS engine process this gateway spawned and recorded, and that
process hosts exactly one session (:func:`kiro_crew.acp.loopback_peer.peer_pid`,
:func:`kiro_crew.acp.kas_registry_loopback.resolve`). Every request is attested,
not only ``initialize``, and an MCP session stays bound to the pid that opened
it. Everything else is answered 403 with no detail: another local process, a
child the engine spawned (a shell tool has its own pid), a request relayed by a
local proxy or tunnel (its peer is the proxy), a shared engine process, a
session already torn down.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web

from kiro_crew.acp import kas_registry_loopback as reg
from kiro_crew.acp.loopback_peer import peer_pid

logger = logging.getLogger(__name__)

SESSION_HEADER = "Mcp-Session-Id"
#: Largest single JSON-RPC line read from a child (tool results can be large).
_LINE_LIMIT = 32 * 1024 * 1024
#: Server-initiated messages kept for a GET stream that is not open yet.
_BACKLOG_CAP = 256
_SWEEP_SECS = 30.0


@dataclass
class _Bridge:
    """One MCP session: a stdio child and the HTTP streams waiting on it."""

    server: str
    pid: int
    launch: reg.Launch
    proc: asyncio.subprocess.Process | None = None
    waiting: dict[Any, asyncio.Queue[dict[str, Any] | None]] = field(default_factory=dict)
    open_streams: list[asyncio.Queue[dict[str, Any] | None]] = field(default_factory=list)
    backlog: list[dict[str, Any]] = field(default_factory=list)
    reader: asyncio.Task[None] | None = None

    async def start(self) -> None:
        env = dict(os.environ)
        env.update(dict(self.launch.env))
        self.proc = await asyncio.create_subprocess_exec(
            self.launch.command,
            *self.launch.args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            cwd=self.launch.cwd or None,
            limit=_LINE_LIMIT,
        )
        self.reader = asyncio.create_task(self._read(), name=f"registry-loopback:{self.server}")

    async def _read(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        try:
            while line := await self.proc.stdout.readline():
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                self._route(msg)
        finally:
            for queue in [*self.waiting.values(), *self.open_streams]:
                queue.put_nowait(None)
            self.waiting.clear()

    def _route(self, msg: dict[str, Any]) -> None:
        is_response = "id" in msg and ("result" in msg or "error" in msg) and "method" not in msg
        if is_response and msg["id"] in self.waiting:
            self.waiting.pop(msg["id"]).put_nowait(msg)
            return
        # A notification or a server request: to the newest open stream, else held
        # for the GET stream.
        if self.open_streams:
            self.open_streams[-1].put_nowait(msg)
        elif len(self.backlog) < _BACKLOG_CAP:
            self.backlog.append(msg)

    async def send(self, msg: Any) -> None:
        assert self.proc is not None and self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(msg, separators=(",", ":")).encode() + b"\n")
        await self.proc.stdin.drain()

    async def close(self) -> None:
        if self.proc is not None and self.proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    self.proc.kill()
        if self.reader is not None:
            self.reader.cancel()


_BRIDGES: dict[str, _Bridge] = {}
_RUNNER: web.AppRunner | None = None
_SWEEPER: asyncio.Task[None] | None = None


def _forbidden() -> web.Response:
    return web.Response(status=403, text="forbidden")


def _attest(request: web.Request) -> int | None:
    """The engine pid behind *request*, or None (refuse)."""
    peer = request.transport.get_extra_info("peername") if request.transport else None
    sock = request.transport.get_extra_info("sockname") if request.transport else None
    if not peer or not sock or peer[0] != reg.LOOPBACK_HOST:
        return None
    return peer_pid(int(sock[1]), int(peer[1]), reg.candidate_pids())


async def _sse(
    request: web.Request,
    queue: asyncio.Queue[dict[str, Any] | None],
    until: set[Any] | None,
    sid: str | None,
) -> web.StreamResponse:
    resp = web.StreamResponse(
        headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"}
    )
    if sid:
        resp.headers[SESSION_HEADER] = sid
    await resp.prepare(request)
    while until is None or until:
        msg = await queue.get()
        if msg is None:
            break
        if until is not None and "id" in msg and ("result" in msg or "error" in msg):
            until.discard(msg["id"])
        await resp.write(b"event: message\ndata: " + json.dumps(msg).encode() + b"\n\n")
    return resp


async def _handle(request: web.Request) -> web.StreamResponse:
    server = request.match_info["server"]
    pid = _attest(request)
    if pid is None:
        return _forbidden()
    sid = request.headers.get(SESSION_HEADER)
    bridge = _BRIDGES.get(sid) if sid else None
    if sid and (bridge is None or bridge.pid != pid or bridge.server != server):
        # Unknown, expired, or another engine's session: the spec's 404 makes a
        # client start over with initialize, which is attested afresh.
        return web.Response(status=404 if bridge is None else 403)
    if bridge is not None:
        current = reg.resolve(pid, server)
        if current is None or current.token != bridge.launch.token:
            # The session is gone, or the engine now hosts more than one: every
            # request is attested against the one-session rule, not only initialize.
            if not reg.token_live(pid, bridge.launch.token):
                await _drop(sid)
                return web.Response(status=404)
            return _forbidden()

    if request.method == "DELETE":
        if sid:
            await _drop(sid)
        return web.Response(status=200)

    if request.method == "GET":
        if bridge is None:
            return web.Response(status=405)
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        for msg in bridge.backlog:
            queue.put_nowait(msg)
        bridge.backlog.clear()
        bridge.open_streams.insert(0, queue)
        try:
            return await _sse(request, queue, None, sid)
        finally:
            with contextlib.suppress(ValueError):
                bridge.open_streams.remove(queue)

    try:
        body = await request.json()
    except ValueError:
        return web.Response(status=400)
    messages = body if isinstance(body, list) else [body]
    if not all(isinstance(m, dict) for m in messages):
        return web.Response(status=400)

    if bridge is None:
        if not any(m.get("method") == "initialize" for m in messages):
            return web.Response(status=400, text="missing session")
        launch = reg.resolve(pid, server)
        if launch is None:
            return _forbidden()
        bridge = _Bridge(server=server, pid=pid, launch=launch)
        try:
            await bridge.start()
        except OSError as exc:
            logger.warning("registry loopback: %s did not start (%s)", server, type(exc).__name__)
            return web.Response(status=502)
        sid = secrets.token_urlsafe(24)
        _BRIDGES[sid] = bridge

    request_ids = {m["id"] for m in messages if "id" in m and "method" in m}
    queue = asyncio.Queue[dict[str, Any] | None]()
    for rid in request_ids:
        bridge.waiting[rid] = queue
    for msg in messages:
        await bridge.send(msg)
    if not request_ids:
        return web.Response(status=202)
    bridge.open_streams.append(queue)
    try:
        return await _sse(request, queue, set(request_ids), sid)
    finally:
        with contextlib.suppress(ValueError):
            bridge.open_streams.remove(queue)


async def _drop(sid: str | None) -> None:
    bridge = _BRIDGES.pop(sid, None) if sid else None
    if bridge is not None:
        await bridge.close()


async def _sweep() -> None:
    """Close bridges whose session or engine is gone."""
    while True:
        await asyncio.sleep(_SWEEP_SECS)
        live = reg.candidate_pids()
        for sid, bridge in list(_BRIDGES.items()):
            gone = bridge.pid not in live or not reg.token_live(bridge.pid, bridge.launch.token)
            if gone or (bridge.proc is not None and bridge.proc.returncode is not None):
                await _drop(sid)


def build_app() -> web.Application:
    app = web.Application(client_max_size=_LINE_LIMIT)
    app.router.add_route("*", reg.PATH_PREFIX + "{server}", _handle)
    return app


async def start() -> bool:
    """Bind the site on ``127.0.0.1:LOOPBACK_PORT``. False, logged, when the port is held."""
    global _RUNNER, _SWEEPER
    if _RUNNER is not None:
        return True
    runner = web.AppRunner(build_app(), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, reg.LOOPBACK_HOST, reg.LOOPBACK_PORT).start()
    except OSError as exc:
        await runner.cleanup()
        logger.warning(
            "registry loopback site: %s:%s is not free (%s); on an MCP-registry account "
            "KAS sessions start without Crew's servers",
            reg.LOOPBACK_HOST,
            reg.LOOPBACK_PORT,
            type(exc).__name__,
        )
        return False
    _RUNNER = runner
    _SWEEPER = asyncio.create_task(_sweep(), name="registry-loopback-sweep")
    return True


async def stop() -> None:
    global _RUNNER, _SWEEPER
    if _SWEEPER is not None:
        _SWEEPER.cancel()
        _SWEEPER = None
    for sid in list(_BRIDGES):
        await _drop(sid)
    if _RUNNER is not None:
        await _RUNNER.cleanup()
        _RUNNER = None
