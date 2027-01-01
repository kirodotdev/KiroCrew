"""What the loopback MCP front asks and opens at a grant, before any request reaches it.

Whether a server's backend is already up, whether gatewayd keeps it one copy per
chat, and the sessions opened ahead for KAS's first ``initialize``, with taking them.

Split out of :mod:`kiro_crew.mcp_gateway.http_front`, which stays the import path
(``http_front._open_ahead``) and owns the grants, the state and the session class
these read, each looked up on that module at call time so a test's patch there
reaches this code.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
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
    answered by a backend already starting. A person's server waits here for the
    session's verdict under the organization's rule, as its first request does.

    Every server a grant names is opened, so the sender leaves out one its session will
    not declare (``acp.fabric_runtime_session_create.placed_pooled_servers``).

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
    except (ConnectionError, OSError, ValueError) as exc:
        # The first initialize opens one of its own and reports what fails then.
        logger.debug("http MCP session for %s not opened ahead: %s", server, exc)
        return None
    return session


async def _take_ahead(grant: _Grant, server: str) -> Optional[_VirtualSession]:
    """The session :func:`_open_ahead` opened for *server*, once; ``None`` if none is usable.

    Taken by the one ``initialize`` that finds it. The session stays the grant's
    (``_Grant.opening``) until that request keeps it, so a grant that ends meanwhile ends
    the wait here, and the server's spawn lock with it.
    """
    future = grant.ahead.pop(server, None)
    if future is None:
        return None
    try:
        session = await future
    except asyncio.CancelledError:
        # The request hung up: nobody else takes this one, opened or still opening.
        if future.done() and not future.cancelled() and (opened := future.result()) is not None:
            opened.close()
        raise
    return session if session is not None and not session.closed else None


async def _own_servers(built: Mapping[str, Optional[dict[str, Any]]]) -> frozenset[str]:
    """The servers in *built* that are Kiro Crew's own: the name and the launch both are.

    The launch is judged as at a spawn (``control_plane._spawns_own_control_plane``). With
    no probe installed (a front no daemon started) the name decides.
    """
    from kiro_crew.mcp_gateway import http_front as front
    from kiro_crew.mcp_gateway import http_rule

    named = {n: r for n, r in built.items() if n in http_rule.CREW_NAMES and r is not None}
    probe = front._STATE.get("attested")
    if probe is None:
        return frozenset(named)
    answers = await asyncio.gather(*(probe(r) for r in named.values()), return_exceptions=True)
    for name, answer in zip(named, answers):
        if answer is not True:
            logger.warning(
                "http MCP server %s is not Kiro Crew's own (%s); kept as another server",
                name,
                answer if isinstance(answer, BaseException) else "its launch differs",
            )
    return frozenset(n for n, answer in zip(named, answers) if answer is True)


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


def _vault_declared(names: list[str]) -> set[str]:
    """Those of *names* whose env may hold ``secret://``, all from one read. BLOCKING.

    Each name answers as in ``backend_wire._declares_vault_reference``.
    """
    from kiro_crew.config.paths import kiro_agents_dir, mate_agents_dir
    from kiro_crew.mcp_gateway.folder_use import read_declarations, roots_observed

    read = read_declarations(kiro_agents_dir(), mate_agents_dir())
    if not read.complete or read.some_unparsed:
        return set(names)
    return {name for name in names if roots_observed(name, read.vault)}


async def _ask_edition(
    built: dict[str, Optional[dict[str, Any]]], frame: Mapping[str, Any]
) -> dict[str, Optional[dict[str, Any]]]:
    """*built*, with each server the edition runs per chat now (``mcp_share_now``) not poolable.

    The daemon asks the edition at a stub's first attach, and a refused stub runs the
    server in its chat. A front session has nothing to fall back to, so its grant asks and
    the session never does: such a server gets the chat's own copy, or its stub where no
    copy can be made (:func:`_kept_per_chat`). A re-grant is not asked, since its chat is
    attached already, and Kiro Crew's own servers are always shared here. A server that may
    declare ``secret://`` stays shared, as at the attach.
    """
    from kiro_crew.mcp_gateway import backend_wire, http_rule

    if frame.get("regrant") is True:
        return built
    refused = {
        name: register
        for name, register in built.items()
        if register is not None
        and name not in http_rule.CREW_NAMES
        and register.get("poolable") is True
        and not backend_wire._edition_shares_now(name)
    }
    vault = await asyncio.to_thread(_vault_declared, list(refused)) if refused else set()
    for name, register in refused.items():
        if name not in vault:
            register.update(poolable=False, runs_per_chat=True)
    return built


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


#: The longest a grant waits for a person's backend another session is starting. Under
#: the gateway's own wait for the grant's answer (``http_session._GRANT_TIMEOUT_SECS``).
START_WAIT_SECS = 5.0
#: How long the next grants expect the start a session's kept stub makes.
_EXPECT_SECS = 10.0
#: How long no grant waits again for a backend that did not come up within one's wait.
_GIVE_UP_SECS = 60.0
_POLL_SECS = 0.05


class _Start:
    """A backend a session's stub is starting; no grant waits for it once *late*."""

    def __init__(self, until: float) -> None:
        self.until = until
        self.late = False


#: launch digest -> its expected start.
_STARTS: dict[str, _Start] = {}


async def _await_starting(register: dict[str, Any]) -> None:
    """Wait, at most :data:`START_WAIT_SECS`, for the backend another session is starting.

    The first session that finds a person's backend down keeps its stub, and that stub
    starts it. The sessions behind it wait here for that start, so each is served on the
    front instead of running a stub for its whole life. Nothing is started from here: a
    start belongs to a session the organization's rule was asked for.
    """
    from kiro_crew.mcp_gateway import http_front as front
    from kiro_crew.mcp_gateway.pool import PoolKey

    if front._backend_up(register) or front._kept_per_chat(register):
        return
    try:
        digest = PoolKey.from_register(register).stable_hash()
    except (ValueError, KeyError, TypeError):
        return
    now = time.monotonic()
    start = _STARTS.get(digest)
    if start is None or now >= start.until:
        for old in [d for d, s in _STARTS.items() if now >= s.until]:
            del _STARTS[old]
        _STARTS[digest] = _Start(now + _EXPECT_SECS)
        return
    deadline = now + START_WAIT_SECS
    while not start.late:
        if front._backend_up(register):
            return
        if time.monotonic() >= deadline:
            start.late, start.until = True, time.monotonic() + _GIVE_UP_SECS
            return
        await asyncio.sleep(_POLL_SECS)


async def _await_starts(built: Mapping[str, Optional[dict[str, Any]]]) -> None:
    """:func:`_await_starting` for every server in *built* that is not under a Crew name."""
    from kiro_crew.mcp_gateway import http_rule

    await asyncio.gather(
        *(_await_starting(r) for n, r in built.items() if r and n not in http_rule.CREW_NAMES)
    )


def _ready(own: frozenset[str], built: Mapping[str, Optional[dict[str, Any]]]) -> dict[str, Any]:
    """The answer to a grant frame that only asks (``ready``): what a grant would serve now.

    Another server under one of Kiro Crew's own names is never in it: a grant leaves that
    one on its stub whether or not its backend is up (``http_front.apply_grant``).
    """
    from kiro_crew.mcp_gateway import http_front as front
    from kiro_crew.mcp_gateway import http_rule

    names = [
        n
        for n, r in built.items()
        if r and (n in own or (n not in http_rule.CREW_NAMES and front._backend_up(r)))
    ]
    return {
        "type": "http-ready",
        "ready": names if front.room_for_pairs(len(names), background=True) else [],
    }


def _past_handshake(grant: _Grant) -> list[str]:
    """Those of *grant*'s servers whose shared process has answered its ``initialize``.

    The gateway tells a new chat that it only joins these, and that any other is still
    starting (``acp.mcp_joining_fabric``). A copy of the chat's own is one of the
    others: its first call starts it.
    """
    from kiro_crew.mcp_gateway import http_front as front

    ready = front._STATE.get("backend_ready")
    if ready is None:
        return []
    shared = [(n, r) for n, r in grant.registers.items() if n not in grant.per_chat]
    return sorted(n for n, r in shared if front._backend_up(r) and ready(r))


def _backend_up(register: dict[str, Any]) -> bool:
    """Whether the backend *register* would attach to is already up, asked without waiting.

    False when no probe is installed or the probe cannot tell: the session then
    keeps that server's stub, as it would with no front at all. False too for a server
    the edition runs per chat now (:func:`_ask_edition`), whose shared backend may be up.
    """
    from kiro_crew.mcp_gateway import http_front as front

    probe = front._STATE.get("backend_up")
    if probe is None or register.get("runs_per_chat") is True:
        return False
    try:
        return bool(probe(register))
    except Exception:  # noqa: BLE001 - an unknown answer keeps the stub
        logger.debug("http MCP backend probe failed", exc_info=True)
        return False
