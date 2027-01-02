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
:func:`kiro_crew.kas_registry_loopback.resolve`). The pid the lookup names is
taken for that engine only while its start id is the one recorded for the
engine (:func:`_engine_behind`): a pid is a number the host reuses. Every
request is attested, not only ``initialize``, and an MCP session stays bound to
the pid that opened it. Everything else is answered 403 with no detail: another
local process, a later process that was given an engine's pid, a child the
engine spawned (a shell tool has its own pid), a request relayed by a local
proxy or tunnel (its peer is the proxy), a shared engine process, a session
already torn down.

The port is bound only where ``agent.mcp_registry_mode`` or the security policy's
``mcp_registry_mode`` declares registry mode (:func:`start`), and sessions are marked
only while it is held. A child started here is the gateway's
own, put in the sandbox of Crew's that the engine runs in, if it runs in one
(:attr:`reg.Launch.sandbox`), so it reads and writes the files the
engine's own child would; gatewayd is told which session it
serves by a claim for the child's pid (:meth:`_Bridge.claim`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import socket
import weakref
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web

from kiro_crew import kas_registry_loopback as reg
from kiro_crew import platform_compat, shutdown_event
from kiro_crew.dashboard.listener_guard import ListenerGuard
from kiro_crew.executors import subprocess_executor
from kiro_crew.mcp_gateway.claim import send_claim
from kiro_crew.mcp_gateway.hashing import expand_stub_flags
from kiro_crew.session_token_sig import verify_session_token

logger = logging.getLogger(__name__)

SESSION_HEADER = "Mcp-Session-Id"
#: Peer lookups that may run at once, and how long one may take (macOS runs lsof).
_ATTEST_CONCURRENCY = 4
_ATTEST_TIMEOUT_SECS = 3.0
_ATTEST_SLOTS = asyncio.Semaphore(_ATTEST_CONCURRENCY)
#: TCP connection -> the engine its one lookup found, as pid and start id; dropped
#: with the connection.
_ATTESTED: weakref.WeakKeyDictionary[Any, tuple[int, str]] = weakref.WeakKeyDictionary()
#: Largest single JSON-RPC line read from a child (tool results can be large).
_LINE_LIMIT = 32 * 1024 * 1024
#: Server-initiated messages kept for a GET stream that is not open yet.
_BACKLOG_CAP = 256
_SWEEP_SECS = 30.0
#: How often a request that waits for a new server's first message looks for its client.
_CLIENT_CHECK_SECS = 1.0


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
    #: This child's own sandbox file (``SandboxCommand.around``), removed at its end.
    sandbox_file: str | None = None
    #: Whether a client was sent this session's id. Until then only the request that
    #: started the child can end it; from then on the client may still use it.
    known: bool = False

    async def start(self) -> None:
        if self.launch.sandbox is None:
            raise PermissionError("the engine's sandbox is not known")
        argv, self.sandbox_file = await self.launch.sandbox.around(
            [self.launch.command, *self.launch.args]
        )
        env = dict(os.environ)
        env.update(dict(self.launch.env))
        self.proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            cwd=self.launch.cwd or None,
            limit=_LINE_LIMIT,
            # Its own group: the sandbox launcher waits on the server as its child,
            # and ``close`` has to end both.
            start_new_session=platform_compat.IS_POSIX,
        )
        self.reader = asyncio.create_task(self._read(), name=f"registry-loopback:{self.server}")

    async def _read(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        spoke = False
        try:
            while line := await self.proc.stdout.readline():
                spoke = True
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                self._route(msg)
            if not spoke:
                logger.warning("registry loopback: %s ended before it answered", self.server)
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
        if self.reader is not None:
            self.reader.cancel()
        try:
            if self.proc is not None and self.proc.returncode is None:
                await platform_compat.terminate_and_reap(self.proc, grace=5)
        finally:
            if self.sandbox_file is not None:
                with contextlib.suppress(OSError):
                    await asyncio.to_thread(os.unlink, self.sandbox_file)


_BRIDGES: dict[str, _Bridge] = {}
_RUNNER: web.AppRunner | None = None
_SWEEPER: asyncio.Task[None] | None = None
#: The web entries' listener and the port the kernel gave it; 0 until bound.
_WEB_RUNNER: web.AppRunner | None = None
_WEB_PORT = 0
#: Windows only: the rebind that waits out a port the kernel still refuses after
#: the previous gateway's connections closed (no live holder). None otherwise.
_REBIND: asyncio.Task[None] | None = None
_REBIND_EVERY_SECS = 5.0
#: Windows only: the guard over the bound fixed-port listener (:func:`_guard`).
_GUARD: ListenerGuard | None = None


def _bind(host: str, port: int) -> socket.socket:
    """The dashboard's exclusive listener bind (``server._bind_once``). Blocking.

    ``SO_REUSEADDR`` on POSIX (a live listener still refuses a second bind),
    ``SO_EXCLUSIVEADDRUSE`` on Windows. Imported here: the site loads only on a
    governed host, and the facade is the one import an owner module allows.
    """
    from kiro_crew.dashboard import server  # noqa: PLC0415

    return server._bind_once(host, port)


def _forbidden() -> web.Response:
    return web.Response(status=403, text="forbidden")


def _launch(engine: tuple[int, str], server: str, token: str) -> reg.Launch | None:
    """The launch for *server*: the session *token* names, else the engine's one session.

    *engine* is the attested pid and start id. The table is asked for both, so a
    pid recorded for a later process since the attest gets no launch.
    """
    pid, started = engine
    if token:
        return reg.resolve_token(pid, token, server, started)
    return reg.resolve(pid, server, started)


def _engine_behind(server: tuple[str, int], peer: tuple[str, int]) -> tuple[int, str] | None:
    """The recorded engine that owns the connection *peer* -> *server*, else None.

    Answered as its pid and start id. The lookup reads the process table after
    the engines were checked, and by then the pid it names may belong to another
    process: the host hands a pid on once its process ends. So the owner counts
    only while its start id, read after the lookup, is the one recorded for
    that engine. A process keeps its start id for life, so equal ids after the
    lookup mean the pid named that engine throughout. A start id that cannot be
    read, recorded or live, refuses.
    """
    engines = reg.candidate_pids()
    if not engines:
        return None
    owner = platform_compat.get_tcp_peer_pid(server, peer)
    if owner is None:
        return None
    started = engines.get(owner)
    if started is None or platform_compat.get_process_start_id(owner) != started:
        return None
    return owner, started


async def _lookup(server: tuple[str, int], peer: tuple[str, int]) -> tuple[int, str] | None:
    """:func:`_engine_behind` off the loop."""
    return await asyncio.get_running_loop().run_in_executor(
        subprocess_executor(), _engine_behind, server, peer
    )


async def _attest(request: web.Request) -> tuple[int, str] | None:
    """The engine behind *request* as its pid and start id, or None (refuse).

    Off the event loop: the lookup reads the process table and, on macOS, runs
    ``lsof``. Bounded so a local process that opens connections cannot stall the
    gateway or its shared executor: one lookup per TCP connection (the peer of
    a connection never changes; the one-session rule is still asked on every
    request), at most :data:`_ATTEST_CONCURRENCY` at once, each given
    :data:`_ATTEST_TIMEOUT_SECS` to get a slot and as much again to answer. A
    connection that gets no slot in time, or a lookup that does not answer in
    time, is refused; one session's servers connecting together wait their turn.
    """
    transport = request.transport
    peer = transport.get_extra_info("peername") if transport else None
    sock = transport.get_extra_info("sockname") if transport else None
    if not peer or not sock or peer[0] != reg.LOOPBACK_HOST:
        return None
    if transport in _ATTESTED:
        pid, started = _ATTESTED[transport]
        # The engine may have ended or been pruned since, and its pid recorded
        # again for a later process: still the recorded engine it was?
        return (pid, started) if reg.recorded_engines().get(pid) == started else None
    try:
        await asyncio.wait_for(_ATTEST_SLOTS.acquire(), _ATTEST_TIMEOUT_SECS)
    except asyncio.TimeoutError:
        logger.warning("registry loopback: no peer lookup slot came free in time; refusing")
        return None
    # The slot is held until the executor work ends, not until this request
    # gives up on it: a lookup past its time still occupies a worker.
    work = asyncio.ensure_future(
        _lookup((str(sock[0]), int(sock[1])), (str(peer[0]), int(peer[1])))
    )
    work.add_done_callback(lambda _done: _ATTEST_SLOTS.release())
    try:
        engine = await asyncio.wait_for(asyncio.shield(work), _ATTEST_TIMEOUT_SECS)
    except asyncio.TimeoutError:
        logger.warning("registry loopback: the peer lookup did not answer in time; refusing")
        return None
    if engine is None:
        return None
    _ATTESTED[transport] = engine
    return engine


async def _sse(
    request: web.Request,
    queue: asyncio.Queue[dict[str, Any] | None],
    until: set[Any] | None,
    sid: str | None,
    bridge: _Bridge,
    msg: dict[str, Any] | None = None,
) -> web.StreamResponse:
    """Stream *queue*, after *msg* when the caller already took that one off it."""
    resp = web.StreamResponse(
        headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"}
    )
    if sid:
        resp.headers[SESSION_HEADER] = sid
    await resp.prepare(request)  # Sends the headers, or raises when the client has gone.
    bridge.known = True
    while until is None or until:
        if msg is None:
            msg = await queue.get()
        if msg is None:
            break
        if until is not None and "id" in msg and ("result" in msg or "error" in msg):
            until.discard(msg["id"])
        await resp.write(b"event: message\ndata: " + json.dumps(msg).encode() + b"\n\n")
        msg = None
    return resp


async def _first(
    request: web.Request, queue: asyncio.Queue[dict[str, Any] | None]
) -> dict[str, Any] | None:
    """A new server's first message, or None once it has ended or its client has gone."""
    getting = asyncio.ensure_future(queue.get())
    try:
        while not getting.done():
            if request.transport is None:
                return None
            await asyncio.wait({getting}, timeout=_CLIENT_CHECK_SECS)
        return getting.result()
    finally:
        getting.cancel()


async def _handle(request: web.Request) -> web.StreamResponse:
    server = request.match_info["server"]
    token = request.headers.get(reg.TOKEN_HEADER, "")
    engine = await _attest(request)
    if engine is None:
        return _forbidden()
    pid = engine[0]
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
        current = _launch(engine, server, token)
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
            return await _sse(request, queue, None, sid, bridge)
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

    try:
        request_ids = {m["id"] for m in messages if "id" in m and "method" in m}
    except TypeError:  # An id that is a list or an object.
        return web.Response(status=400)

    started_here = bridge is None
    if bridge is None:
        if not any(m.get("method") == "initialize" for m in messages):
            return web.Response(status=400, text="missing session")
        launch = _launch(engine, server, token)
        if launch is None:
            return _forbidden()
        bridge = _Bridge(server=server, pid=pid, launch=launch)
        try:
            await bridge.start()
        except BaseException as exc:
            await bridge.close()
            if not isinstance(exc, Exception):
                raise
            logger.warning("registry loopback: %s did not start (%s)", server, type(exc).__name__)
            return web.Response(status=502)
        sid = secrets.token_urlsafe(24)
        _BRIDGES[sid] = bridge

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
    try:
        try:
            for msg in messages:
                await bridge.send(msg)
        except ConnectionError:
            if not started_here:
                raise
            return web.Response(status=502)
        if not request_ids:
            return web.Response(status=202)
        bridge.open_streams.append(queue)
        first = None
        if started_here:
            first = await _first(request, queue)
            if first is None:
                return web.Response(status=502)
        return await _sse(request, queue, set(request_ids), sid, bridge, first)
    finally:
        with contextlib.suppress(ValueError):
            bridge.open_streams.remove(queue)
        if not bridge.known:
            await _drop(sid)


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
        sock = await asyncio.to_thread(_bind, reg.LOOPBACK_HOST, reg.LOOPBACK_PORT)
        site = web.SockSite(runner, sock)
        await site.start()
    except OSError as exc:
        await runner.cleanup()
        pids = await _holders(reg.LOOPBACK_PORT)
        holder = f"process {', '.join(str(p) for p in pids)}" if pids else "another process"
        refusal = f"is held by {holder} ({type(exc).__name__})"
        if platform_compat.IS_WINDOWS and not pids:
            # No live holder: on Windows the exclusive bind is refused while the
            # previous gateway's closed connections linger, so retry until they expire.
            refusal = f"is not free yet ({type(exc).__name__}); Kiro Crew retries it"
            _rebind_later()
        # Loud: Crew's servers are not marked, so a governed KAS session starts
        # without them and names this (kas_withheld_notice.started_without_own_notice).
        logger.error(
            "registry loopback site: %s:%s %s; KAS sessions under an MCP registry "
            "start without Crew's own servers until a restart binds it",
            reg.LOOPBACK_HOST,
            reg.LOOPBACK_PORT,
            refusal,
        )
        reg.set_listening(False, refusal)
        return False
    _RUNNER = runner
    if _SWEEPER is None:  # the web entries' listener may have started it
        _SWEEPER = asyncio.create_task(_sweep(), name="registry-loopback-sweep")
    reg.set_listening(True)
    _guard(runner, site)
    return True


def _guard(runner: web.AppRunner, site: web.SockSite) -> None:
    """Windows: rebind the listener when the loop closes it, and mark nothing meanwhile.

    One failed accept makes the proactor loop close a LISTEN socket for good
    (:mod:`kiro_crew.dashboard.listener_guard`), which would leave the port free
    while sessions are still marked. A guard that gives up leaves the site
    unmarked, as a refused bind does, and the gateway running.
    """
    global _GUARD
    if not platform_compat.IS_WINDOWS:
        return
    _GUARD = ListenerGuard(
        runner,
        site,
        shutdown_event,
        probe=_answers,
        bind_factory=_bind,
        on_listener_lost=lambda: reg.set_listening(
            False, "was closed after a failed connection; Kiro Crew retries it"
        ),
        on_listener_restored=lambda: reg.set_listening(True),
        on_give_up=_given_up,
    )
    _GUARD.arm()


async def _answers(_host: str, _port: int, *, timeout: float) -> bool:
    """Always True: a missed probe would make the guard close a working listener to rebind it."""
    return True


def _given_up(reason: str) -> None:
    refusal = "was closed after a failed connection and could not be bound again"
    logger.error(
        "registry loopback site: %s:%s %s (%s); KAS sessions under an MCP registry "
        "start without Crew's own servers until a restart binds it",
        reg.LOOPBACK_HOST,
        reg.LOOPBACK_PORT,
        refusal,
        reason,
    )
    reg.set_listening(False, refusal)


async def _holders(port: int) -> list[int]:
    """The pids listening on *port*, ``[]`` when none or they cannot be read."""
    try:
        return list(
            await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(
                    subprocess_executor(), platform_compat.find_listening_pids, port
                ),
                _ATTEST_TIMEOUT_SECS,
            )
        )
    except Exception:  # noqa: BLE001 - only the wording and the retry depend on it
        return []


def _rebind_later() -> None:
    """Start the Windows rebind once; it ends when the site binds or the budget runs out."""
    global _REBIND
    if _REBIND is None or _REBIND.done():
        _REBIND = asyncio.create_task(_rebind(), name="registry-loopback-rebind")


async def _rebind() -> None:
    from kiro_crew.dashboard import server  # noqa: PLC0415

    # shortcut: the dashboard's own TIME_WAIT budget (4 min); a host with a longer
    # TcpTimedWaitDelay still needs a restart after it.
    tries = max(1, int(server._TIME_WAIT_BUDGET_SECS / _REBIND_EVERY_SECS))
    for _ in range(tries):
        await asyncio.sleep(_REBIND_EVERY_SECS)
        if _RUNNER is not None or await start():
            return
    reg.set_listening(False, f"was still not free after {tries * _REBIND_EVERY_SECS:.0f}s")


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
        sock = await asyncio.to_thread(_bind, reg.LOOPBACK_HOST, 0)
        await web.SockSite(runner, sock).start()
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
    global _RUNNER, _SWEEPER, _WEB_RUNNER, _WEB_PORT, _REBIND, _GUARD
    reg.set_listening(False)
    if _GUARD is not None:  # before the listener closes, so it is not read as lost
        _GUARD.stop()
        _GUARD = None
    if _REBIND is not None and _REBIND is not asyncio.current_task():
        _REBIND.cancel()
    _REBIND = None
    if _SWEEPER is not None:
        _SWEEPER.cancel()
        _SWEEPER = None
    for sid in list(_BRIDGES):
        await _drop(sid)
    for runner in (_RUNNER, _WEB_RUNNER):
        if runner is not None:
            await runner.cleanup()
    # A request that was still starting its server when the ones above were closed.
    for sid in list(_BRIDGES):
        await _drop(sid)
    _RUNNER = _WEB_RUNNER = None
    _WEB_PORT = 0
