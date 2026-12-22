"""What the loopback MCP front asks and opens at a grant, before any request reaches it.

Whether a server's backend is already up, whether gatewayd keeps it one copy per
chat, and the sessions opened ahead for KAS's first ``initialize``, with taking and
discarding them.

Split out of :mod:`kiro_crew.mcp_gateway.http_front`, which stays the import path
(``http_front._open_ahead``) and owns the grants, the state and the session class
these read, each looked up on that module at call time so a test's patch there
reaches this code.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.http_front import ServeVirtual, _Grant, _VirtualSession

logger = logging.getLogger("kiro_crew.mcp_gateway.http_front")


def _open_ahead(grant: _Grant) -> None:
    """Open one session per granted server now, for KAS's first ``initialize``.

    The grant is sent before ``session/new``, and KAS asks for its servers only
    after that answers: about 0.5 s later on a test host. A backend not
    running yet takes about 0.7 s to start, and the session start waits for every
    Crew server to connect. Opened here, the register and ``ensure_backend`` (which
    starts the backend) overlap ``session/new``, and the first ``initialize`` is
    answered by a backend already starting. On a first grant KAS connects every
    server its session declares, so nothing starts that would not have started
    anyway.

    A re-grant (after a gatewayd restart) opens none: the engine connected the
    session's servers before the restart and may never initialize one again, so a
    session opened ahead would wait at the spawn gate with nobody to take it,
    holding a gate place and that server's spawn lock against every other chat's
    stub. Each session then opens at the engine's own ``initialize``.
    """
    from kiro_crew.mcp_gateway import http_front as front

    serve = front._STATE.get("serve")
    if serve is None:
        return
    for server in grant.registers:
        if server in grant.per_chat:
            # A per-chat server starts nothing until the chat's first call.
            continue
        grant.ahead[server] = asyncio.ensure_future(front._open_one_ahead(grant, server, serve))


async def _open_one_ahead(
    grant: _Grant, server: str, serve: ServeVirtual
) -> Optional[_VirtualSession]:
    from kiro_crew.mcp_gateway import http_front as front

    session = front._VirtualSession(grant, server)
    try:
        await session.open(serve)
    except asyncio.CancelledError:
        # Dropped with its grant before it opened (:func:`_discard_ahead`). Hanging
        # up is what frees its handler, as for a stub that hangs up mid-acquire: the
        # acquire it waits in, holding the server's spawn lock and a gate place, ends.
        if session.writer is not None:
            session.writer.close()
        raise
    except (ConnectionError, OSError, ValueError) as exc:
        # The first initialize opens one of its own and reports what fails then.
        logger.debug("http MCP session for %s not opened ahead: %s", server, exc)
        return None
    return session


async def _take_ahead(grant: _Grant, server: str) -> Optional[_VirtualSession]:
    """The session :func:`_open_ahead` opened for *server*, once; ``None`` if none is usable."""
    future = grant.ahead.pop(server, None)
    if future is None:
        return None
    session = await future
    return session if session is not None and not session.closed else None


def _discard_ahead(grant: _Grant) -> None:
    """Close at once every session opened ahead that no ``initialize`` took.

    One still opening is cancelled: its handler may wait at the spawn gate holding
    the server's spawn lock, and a stub of another chat for that server would wait
    behind it with no frame until the gate admits it or its budget ends.
    """
    from kiro_crew.mcp_gateway import http_front as front

    for future in grant.ahead.values():
        if future.done():
            front._close_unclaimed(future)
        else:
            future.cancel()
    grant.ahead.clear()


def _close_unclaimed(future: asyncio.Future[Optional[_VirtualSession]]) -> None:
    session = None if future.cancelled() or future.exception() else future.result()
    if session is not None:
        session.close()


def _kept_per_chat(register: dict[str, Any]) -> bool:
    """Whether gatewayd keeps this launch one copy per chat.

    Either its stub does not ask to pool (sharing switched off while the server
    stays stubbed: each connection gets its own backend, ``rewriter_spec``'s
    ``poolable=pooling_enabled and not private``), or a hazard retreat is on
    record for its exact launch, or whether one is cannot be told. A copy of its
    own costs a chat one process; a shared one could mix chats a hazard was seen in.
    """
    from kiro_crew.mcp_gateway import http_front as front

    return register.get("poolable") is not True or front._retreated(register) is not False


def _retreated(register: dict[str, Any]) -> Optional[bool]:
    """Whether a hazard retreat is on record for the launch *register* names, without IO.

    ``None`` when it cannot be told: no probe is installed, or the probe failed.
    """
    from kiro_crew.mcp_gateway import http_front as front

    probe = front._STATE.get("retreated")
    if probe is None:
        return None
    try:
        return bool(probe(register))
    except Exception:  # noqa: BLE001 - an unknown answer keeps the server per chat
        logger.warning(
            "http MCP retreat probe failed for %s: kept per chat",
            register.get("server_name"),
            exc_info=True,
        )
        return None


def _per_chat_keys(
    name: str, register: dict[str, Any], launch: Any
) -> Optional[tuple[str, str, Any]]:
    """``(copy key, record key, launch)`` for per-chat server *name* of this grant.

    ``None`` when *register* names no launch a key can be built from: the server
    is then not served per chat over HTTP, and the rest of the grant stands.
    """
    from kiro_crew.mcp_gateway import hazards, per_chat_copy, per_chat_record
    from kiro_crew.mcp_gateway.pool import PoolKey

    try:
        key = PoolKey.from_register(register)
    except ValueError as exc:
        logger.warning("http MCP server %s not served per chat: %s", name, exc)
        return None
    identity = hazards.launch_identity(
        key.command_args_hash, key.effective_env_hash, key.binary_version
    )
    agent = str(register.get("agent_name") or "")  # its declared env, secrets included
    return (
        per_chat_copy.copy_key(launch.scope_owner, name, identity, launch, agent),
        per_chat_record.record_key(
            name,
            f"{identity}:{launch.agent_env_digest}:{agent}",
            launch.work_dir,
            f"{launch.wrap_kwargs['mode']}:{launch.wrapped_by_crew}",
        ),
        launch,
    )


def _backend_up(register: dict[str, Any]) -> bool:
    """Whether the backend *register* would attach to is already up, asked without waiting.

    False when no probe is installed or the probe cannot tell: the session then
    keeps that server's stub, as it would with no front at all.
    """
    from kiro_crew.mcp_gateway import http_front as front

    probe = front._STATE.get("backend_up")
    if probe is None:
        return False
    try:
        return bool(probe(register))
    except Exception:  # noqa: BLE001 - an unknown answer keeps the stub
        logger.debug("http MCP backend probe failed", exc_info=True)
        return False
