"""How the loopback MCP front ends things: a grant, a closed session's socket, the front.

A grant ends on the gateway's revoke, when its KAS process is gone (the sweep) or to
make room in a full table. A closed session's socket is drained to its end, within a
bound. The front stops in two steps: :func:`begin_stop` takes no new work while the
daemon drains the calls in flight, then :func:`stop` ends every grant and the listener.

Split out of :mod:`kiro_crew.mcp_gateway.http_front`, which stays the import path
(``http_front.stop``) and owns the grants, the state and the bounds these read, each
looked up on that module at call time so a test's patch there reaches this code.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.mcp_gateway import live_bound
from kiro_crew.mcp_gateway.stub_connect_fabric import CONNECT_METHODS

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.http_front import _Grant

logger = logging.getLogger("kiro_crew.mcp_gateway.http_front")


def apply_revoke(frame: dict[str, Any], peer_pid: Optional[int], owner_pid: int) -> dict[str, Any]:
    """End grants: the one *token* names, or every grant of a session's stub token.

    The gateway revokes by ``stub_session_token`` when the session ends
    (``acp.runtime_session_registry.unregister_session``): it never holds the
    HTTP token itself, which only rides the session's MCP element. A stub token's
    revoke also releases what the session left in the daemon's identity tables
    (``identity_fabric.release_session``).
    """
    from kiro_crew.mcp_gateway import http_front as front

    if owner_pid <= 0 or peer_pid != owner_pid:
        return {"type": "http-refused", "reason": "not the owner"}
    token = frame.get("token")
    if isinstance(token, str) and token:
        front._drop(front.token_digest(token), "revoked")
    stub = frame.get("stub_session_token")
    if isinstance(stub, str) and stub:
        front._REVOKED_STUBS[stub] = None
        if len(front._REVOKED_STUBS) > front._MAX_GRANTS:
            del front._REVOKED_STUBS[next(iter(front._REVOKED_STUBS))]
        ended = [d for d, g in front._GRANTS.items() if g.stub_session_token == stub]
        keys = {front._GRANTS[d].caller.session_key for d in ended}
        for digest in ended:
            front._drop(digest, "revoked")
        from kiro_crew.mcp_gateway.identity_fabric import release_session  # noqa: PLC0415

        release_session(stub, keys)
    return {"type": "http-revoked"}


def _runtime_gone(grant: _Grant) -> bool:
    """Whether *grant*'s KAS process exited, or its pid now names another process."""
    return live_bound.runtime_gone(grant.pid, grant.pid_start_id)


def _make_room() -> bool:
    """Free one place under :data:`_MAX_GRANTS`; ``False`` when every grant is live.

    First every grant whose process is gone, then the oldest grant whose MCP
    sessions were opened and have all closed. A grant not opened yet, or with an
    open session, belongs to a live session and is never dropped.
    """
    from kiro_crew.mcp_gateway import http_front as front

    front.sweep_gone()
    if len(front._GRANTS) < front._MAX_GRANTS:
        return True
    for digest, grant in list(front._GRANTS.items()):
        if grant.opened and not grant.sessions and not grant.opening:
            front._drop(digest, "idle, room needed")
            if len(front._GRANTS) < front._MAX_GRANTS:
                return True
    return len(front._GRANTS) < front._MAX_GRANTS


def _runtimes() -> dict[str, tuple[int, Optional[str]]]:
    """Each grant's KAS process, as (pid, start id), by the grant's digest."""
    from kiro_crew.mcp_gateway import http_front as front

    return {digest: (g.pid, g.pid_start_id) for digest, g in front._GRANTS.items()}


def _drop_gone(
    seen: dict[str, tuple[int, Optional[str]]], gone: set[tuple[int, Optional[str]]]
) -> int:
    """Drop the grants of *seen* whose process is in *gone*. Returns how many.

    A grant given again since *seen* was taken, to another process, is kept.
    """
    from kiro_crew.mcp_gateway import http_front as front

    dropped = 0
    for digest, runtime in seen.items():
        grant = front._GRANTS.get(digest)
        if runtime in gone and grant and (grant.pid, grant.pid_start_id) == runtime:
            front._drop(digest, "runtime gone")
            dropped += 1
    return dropped


def sweep_gone() -> int:
    """Drop every grant whose KAS process is gone, closing its sessions. Returns how many.

    A virtual session is an in-process socket pair, which a write never fails on,
    so nothing else notices a KAS that died without closing its sessions: each one
    would keep its pooled backend attached for the daemon's life.
    """
    seen = _runtimes()
    return _drop_gone(seen, live_bound.gone_among(seen.values()))


async def sweep_gone_off_loop() -> int:
    """:func:`sweep_gone` with the process probes on a worker thread."""
    seen = _runtimes()
    if not seen:
        return 0
    return _drop_gone(seen, await asyncio.to_thread(live_bound.gone_among, set(seen.values())))


async def _sweep_loop() -> None:
    from kiro_crew.mcp_gateway import http_front as front

    while True:
        await asyncio.sleep(front._SWEEP_SECS)
        try:
            from kiro_crew.mcp_gateway import gatewayd as facade

            facade.flush_front_refusals()
            dropped = await sweep_gone_off_loop()
        except Exception:  # noqa: BLE001 - one failed pass leaves the next to run
            logger.debug("http MCP grant sweep failed", exc_info=True)
            continue
        if dropped:
            logger.info("http MCP dropped %d grant(s) of exited processes", dropped)


def _drop(digest: str, why: str = "") -> None:
    """End *digest*'s grant; *why* writes its SEL row (``""``: the caller writes one)."""
    from kiro_crew.mcp_gateway import gatewayd as facade
    from kiro_crew.mcp_gateway import http_front as front

    grant = front._GRANTS.pop(digest, None)
    if grant is None:
        return
    if why:
        facade._audit_front("mcp-gateway.http-grant", "revoked", grant.caller.session_key, why)
    grant.rule_known.set()  # a request waiting for its verdict is refused now
    for session in list(grant.sessions.values()):
        session.close()
    grant.sessions.clear()
    # One still opening hangs up, as a stub that hangs up mid-acquire does: it may wait at
    # the spawn gate holding the server's spawn lock, and a stub of another chat for that
    # server would wait behind it with no frame until the gate admits it.
    opening, grant.opening = grant.opening or set(), None
    for session in list(opening):
        session.close()
    grant.ahead.clear()
    if grant.per_chat:
        # Revoked, or its engine is gone (``sweep_gone``): the chat's copy ends
        # with the last grant that may use it.
        from kiro_crew.mcp_gateway import http_per_chat

        for copy_key, _record_key, _launch in grant.per_chat.values():
            http_per_chat.release(copy_key, digest)


async def _read_to_eof(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, pump: asyncio.Task[Any]
) -> None:
    """Drop what the daemon sends to its EOF or the bound, then close (a close with unread bytes resets)."""
    from kiro_crew.mcp_gateway import http_front as front

    async def drop() -> None:
        await asyncio.wait([pump])  # it holds the reader until it ends
        pump.cancelled() or pump.exception()  # retrieved: the close stands for it
        while await reader.read(65536):
            pass

    try:
        with contextlib.suppress(Exception):  # the bound, or the socket gone
            await asyncio.wait_for(drop(), front._SERVE_END_SECS)
    finally:
        with contextlib.suppress(RuntimeError):  # the loop is going away: nothing left to flush
            writer.close()


def _end_serve(serve: asyncio.Task[Any], writer: asyncio.StreamWriter) -> None:
    """The close's bound passed with serve still running: end it, and drop the socket.

    A serve that stopped reading leaves bytes *writer*'s close waits to flush for ever,
    and every drain waiting on that writer with them; the abort wakes each one.
    """
    serve.cancel()
    writer.transport.abort()


def stopping() -> bool:
    """Whether :func:`begin_stop` ran and no front started since."""
    from kiro_crew.mcp_gateway import http_front as front

    return bool(front._STATE.get("stopping"))


def leaves_to_next_daemon(method: Any) -> bool:
    """Whether this daemon is stopping and *method* is one an engine's connect sends.

    Such a request is left unanswered: its connection then closes, and the stub
    (``stub_connect_fabric``) or the engine (``acp.mcp_reattempt``) sends it again to the
    next daemon. An error would end the connect, and the engine never starts that server
    again for the session.
    """
    return stopping() and method in CONNECT_METHODS


async def begin_stop() -> None:
    """Take no new work while the daemon's stop drains the calls in flight.

    No new grant (the answer is ``no listener``, as once the front stopped), no new
    connection (the handed socket stays the gateway's, so a client's next one waits
    for the next daemon, as after a stop), and every idle keep-alive connection
    closes; a busy one closes once its request is answered. Sessions, their event
    streams and their calls run on until :func:`stop`.

    A call that waits for its client's answer (an elicitation) can end only when that
    answer gets in, on a connection of its own. So while a server's question is open
    the front listens, and takes that answer, a call's cancel or the stream that brings
    the question to its client, and nothing else (``http_front._drains``,
    ``http_front_stream._brings_question``): :func:`follow_questions`.
    """
    from kiro_crew.mcp_gateway import http_front as front

    front._STATE.update(port=0, stopping=True, drain_port=front.http_port())
    # Held requests are let go now, unanswered (:func:`_refuse`), not drained.
    front._wake_held()
    runner = front._STATE.get("runner")
    if runner is None:
        return
    sock = front._STATE.pop("sock", None)
    if sock is not None:
        with contextlib.suppress(OSError):
            front._STATE["drain_sock"] = sock.dup()
    if runner.server is not None:
        for handler in runner.server.connections:
            if getattr(handler, "_waiter", None) is not None and handler.transport is not None:
                # Idle: closed now, so its client's next request takes a new connection.
                handler.transport.close()
        runner.server.pre_shutdown()
    await _follow()


def follow_questions() -> None:
    """A question opened or closed on a stopping front: listen, or stop listening."""
    from kiro_crew.mcp_gateway import http_front as front

    task = front._STATE.get("follow")
    if task is not None and not task.done():
        front._STATE["follow_again"] = True
        return
    front._STATE["follow"] = asyncio.ensure_future(_follow())


async def _follow() -> None:
    from aiohttp import web

    from kiro_crew.mcp_gateway import http_front as front
    from kiro_crew.mcp_gateway.http_front_events import questions_open
    from kiro_crew.mcp_gateway.http_listener import BACKLOG

    again = True
    while again:
        front._STATE["follow_again"] = False
        runner, sock = front._STATE.get("runner"), front._STATE.get("drain_sock")
        if runner is None:
            return
        if not questions_open(front._GRANTS.values()):
            for site in list(runner.sites):
                with contextlib.suppress(Exception):
                    await site.stop()
        elif not runner.sites and sock is not None:
            try:
                await web.SockSite(runner, sock.dup(), backlog=BACKLOG).start()
            except (OSError, RuntimeError):
                logger.warning("http MCP front: an open question's answer has no way in")
        again = front._STATE.get("follow_again", False)


async def stop() -> None:
    from kiro_crew.mcp_gateway import http_front as front

    sweep = front._STATE.pop("sweep", None)
    if sweep is not None:
        sweep.cancel()
    from kiro_crew.mcp_gateway import gatewayd as facade

    ended = len(front._GRANTS)
    for digest in list(front._GRANTS):
        front._drop(digest)
    if ended:
        # One row for the stop: a row a grant would add about 0.09 ms each to it.
        facade._audit_front(
            "mcp-gateway.http-grant", "revoked", "gatewayd", "front stopped", f"grants={ended}"
        )
    # The refusals counted in the windows still open: the sweep that writes them is gone.
    facade.flush_front_refusals(force=True)
    # A closed session's drain ends with the listener, not after the loop.
    drains = [t for t in asyncio.all_tasks() if t.get_name() == front._DRAIN_TASK]
    for drain in drains:
        drain.cancel()
    await asyncio.gather(*drains, return_exceptions=True)
    follow, drain_sock = front._STATE.pop("follow", None), front._STATE.pop("drain_sock", None)
    if follow is not None:
        follow.cancel()
        await asyncio.gather(follow, return_exceptions=True)
    if drain_sock is not None:
        drain_sock.close()
    runner = front._STATE.get("runner")
    front._STATE.pop("sock", None)
    front._STATE.update(
        port=0,
        drain_port=0,
        runner=None,
        serve=None,
        backend_up=None,
        retreated=None,
        attested=None,
    )
    if runner is not None:
        with contextlib.suppress(Exception):
            await runner.cleanup()
