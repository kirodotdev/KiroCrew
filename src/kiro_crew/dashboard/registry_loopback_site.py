"""The loopback MCP site an account's MCP registry points Crew's servers at.

Why it exists and what the engine does with it: :mod:`kiro_crew.kas_registry_loopback`.

``http://127.0.0.1:<LOOPBACK_PORT>/mcp/<server>`` speaks MCP streamable HTTP and
relays each MCP session to its own stdio child: the exact launch, session token
included, that the calling session's element named. It is a separate listener,
not a dashboard route: no dashboard cookie, CSRF or tailnet rule applies to it,
and none of the dashboard's routes are reachable through it.

A web entry (``kas_registry_loopback.web_entries``) reaches the same routes on
a second listener, bound to any free port of ``127.0.0.1`` on first use
(:func:`web_port`). The caller must be an engine process as below; the token
its request carries then names which of that engine's sessions is calling.

Who gets in. A request is served only when the kernel says its TCP peer socket
belongs to a KAS engine process this gateway spawned and recorded, and that
process hosts exactly one session (``platform_compat.get_tcp_peer_pid``,
:func:`kiro_crew.kas_registry_loopback.resolve`). Every request is attested,
not only ``initialize``, and an MCP session stays bound to the pid that opened
it. Everything else is answered 403 with no detail: another local process, a
child the engine spawned (a shell tool has its own pid), a request relayed by a
local proxy or tunnel (its peer is the proxy), a shared engine process, a
session already torn down.

The port is bound only where ``agent.mcp_registry_mode`` or the security policy's
``mcp_registry_mode`` declares registry mode (:func:`start`), and sessions are marked
only while it is held. A child started here is the gateway's
own, outside the sandbox the engine would have started it in; gatewayd is told which
session it serves by a claim for the child's pid (:meth:`_Bridge.claim`).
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

from kiro_crew import kas_registry_loopback as reg
from kiro_crew import platform_compat
from kiro_crew.executors import subprocess_executor
from kiro_crew.mcp_gateway.claim import send_claim
from kiro_crew.mcp_gateway.hashing import expand_stub_flags
from kiro_crew.session_token_sig import verify_session_token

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

    def unread(self) -> bool:
        """Whether nothing reads the child any more, so a request would never be answered."""
        return self.reader is None or self.reader.done()

    async def claim(self) -> None:
        """Tell gatewayd which session this child's connection serves.

        gatewayd takes a session token only from a process under the runtime
        that session's claim named, and this child is under the gateway, not the
        engine. The gateway has already attested the engine, so it names the
        child itself: a claim for the child's own pid, with no token, reaches
        this child's connection and no other. Sent before every call, because
        it lands only once the stub has registered, a restarted daemon forgets
        it, and a claim that changes nothing costs one socket round trip.
        """
        try:
            # The rewriter carries the stub's flags in one encoded envelope.
            args = expand_stub_flags(self.launch.args)
        except ValueError:
            return
        socket_path = args[args.index("--socket") + 1] if "--socket" in args[:-1] else ""
        if not isinstance(socket_path, str) or not socket_path or self.proc is None:
            return
        session_key = await asyncio.to_thread(verify_session_token, self.launch.token)
        if session_key:
            # The channel too: a claim replaces the caller whole, and cron's thread
            # inheritance compares the caller's channel. From the session's own
            # claim (``name_channel``): a shared runtime's launch carries none.
            channel = reg.channel_of(self.launch.token) or None
            await send_claim(socket_path, self.proc.pid, session_key, channel)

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
#: The web entries' listener and the port the kernel gave it; 0 until bound.
_WEB_RUNNER: web.AppRunner | None = None
_WEB_PORT = 0


def _forbidden() -> web.Response:
    return web.Response(status=403, text="forbidden")


def _launch(pid: int, server: str, token: str) -> reg.Launch | None:
    """The launch for *server*: the session *token* names, else the engine's one session."""
    return reg.resolve_token(pid, token, server) if token else reg.resolve(pid, server)


def _engine_behind(server: tuple[str, int], peer: tuple[str, int]) -> int | None:
    """The recorded engine that owns the connection *peer* -> *server*, else None."""
    engines = reg.candidate_pids()
    if not engines:
        return None
    owner = platform_compat.get_tcp_peer_pid(server, peer)
    return owner if owner in engines else None


async def _attest(request: web.Request) -> int | None:
    """The engine pid behind *request*, or None (refuse).

    Off the event loop: the lookup reads the process table and, on macOS, runs ``lsof``.
    """
    peer = request.transport.get_extra_info("peername") if request.transport else None
    sock = request.transport.get_extra_info("sockname") if request.transport else None
    if not peer or not sock or peer[0] != reg.LOOPBACK_HOST:
        return None
    return await asyncio.get_running_loop().run_in_executor(
        subprocess_executor(),
        _engine_behind,
        (str(sock[0]), int(sock[1])),
        (str(peer[0]), int(peer[1])),
    )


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
    token = request.headers.get(reg.TOKEN_HEADER, "")
    pid = await _attest(request)
    if pid is None:
        return _forbidden()
    sid = request.headers.get(SESSION_HEADER)
    bridge = _BRIDGES.get(sid) if sid else None
    if bridge is not None and bridge.unread():
        await _drop(sid)
        bridge = None
    if sid and (bridge is None or bridge.pid != pid or bridge.server != server):
        # Unknown, expired, or another engine's session: the spec's 404 makes a
        # client start over with initialize, which is attested afresh.
        return web.Response(status=404 if bridge is None else 403)
    if bridge is not None:
        current = _launch(pid, server, token)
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

    started_here = bridge is None
    if bridge is None:
        if not any(m.get("method") == "initialize" for m in messages):
            return web.Response(status=400, text="missing session")
        launch = _launch(pid, server, token)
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
    if request_ids and not started_here:
        # Not on the request that started the child: it has not registered yet.
        await bridge.claim()
    if bridge.unread():
        # Asked again here, with no await before the queue below is registered:
        # the reader wakes only the queues it knew when it ended.
        await _drop(sid)
        return web.Response(status=404)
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
        live = await asyncio.get_running_loop().run_in_executor(
            subprocess_executor(), reg.candidate_pids
        )
        for sid, bridge in list(_BRIDGES.items()):
            gone = bridge.pid not in live or not reg.token_live(bridge.pid, bridge.launch.token)
            if gone or (bridge.proc is not None and bridge.proc.returncode is not None):
                await _drop(sid)


def build_app() -> web.Application:
    app = web.Application(client_max_size=_LINE_LIMIT)
    app.router.add_route("*", reg.PATH_PREFIX + "{server}", _handle)
    return app


async def start() -> bool:
    """Bind the site on ``127.0.0.1:LOOPBACK_PORT``. False, logged, when the port is held.

    The gateway calls this at start only where ``agent.mcp_registry_mode`` or the
    security policy's ``mcp_registry_mode`` declares registry mode. Sessions are
    marked only while the port is held
    (``kas_registry_loopback.marks_pointers``).
    """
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
    if _SWEEPER is None:  # the web entries' listener may have started it
        _SWEEPER = asyncio.create_task(_sweep(), name="registry-loopback-sweep")
    reg.set_listening(True)
    return True


async def web_port() -> int:
    """The port of the web entries' listener, bound on first use; 0 when it cannot bind.

    ``127.0.0.1`` and any free port: only a session's own request names it, so
    it need not be the fixed port a catalog names, and no other process can hold
    it first. A web entry is sent only with the port this returns.
    """
    global _WEB_RUNNER, _WEB_PORT, _SWEEPER
    if _WEB_PORT:
        return _WEB_PORT
    runner = web.AppRunner(build_app(), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, reg.LOOPBACK_HOST, 0).start()
    except OSError as exc:
        await runner.cleanup()
        logger.warning("loopback site: no port to bind for web entries (%s)", type(exc).__name__)
        return 0
    if _WEB_PORT:
        # Another start bound it while this one waited.
        await runner.cleanup()
        return _WEB_PORT
    _WEB_RUNNER, _WEB_PORT = runner, int(runner.addresses[0][1])
    if _SWEEPER is None:
        _SWEEPER = asyncio.create_task(_sweep(), name="registry-loopback-sweep")
    return _WEB_PORT


async def stop(_app: web.Application | None = None) -> None:
    """Close both listeners and every child. Also the dashboard app's cleanup hook."""
    global _RUNNER, _SWEEPER, _WEB_RUNNER, _WEB_PORT
    reg.set_listening(False)
    if _SWEEPER is not None:
        _SWEEPER.cancel()
        _SWEEPER = None
    for sid in list(_BRIDGES):
        await _drop(sid)
    for runner in (_RUNNER, _WEB_RUNNER):
        if runner is not None:
            await runner.cleanup()
    _RUNNER = _WEB_RUNNER = None
    _WEB_PORT = 0
