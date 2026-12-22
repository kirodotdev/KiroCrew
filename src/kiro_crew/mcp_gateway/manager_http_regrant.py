"""The HTTP MCP re-grant and restart replay a ``GatewayManager`` runs for its daemon.

``GatewayManager._reconcile_http_grants`` and ``_replay_bindings_when_ready`` are
bound to :func:`reconcile_http_grants` and :func:`replay_bindings_when_ready` in the
class body; this owner holds the bodies. With the runtime fabric off the replay is
main's body and nothing here loads an HTTP front module; on, the replay and the
spawn carry the loopback front (``http_session``, ``http_listener``). The ACP
session starts take :func:`revoked_on_failed_start` and :func:`note_http_start` from
here, under the same switch, and ``GatewayManager._repair_or_adopt`` its last answer
from :func:`adopt_or_restart`.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from typing import TYPE_CHECKING, Any

from kiro_crew import platform_compat
from kiro_crew.edition_locks import runtime_fabric_on

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.manager import GatewayManager

# The manager's own logger, so the line reads as the manager's.
logger = logging.getLogger("kiro_crew.mcp_gateway.manager")


async def reconcile_http_grants(self: GatewayManager, pong: dict) -> None:
    """Grant live HTTP MCP sessions again when another gatewayd answers.

    A restarted daemon has no grant (it serves the same held socket), while each
    KAS session keeps the URL and token it was given; only the daemon spawned with
    that socket is granted again (``http_session.regrant_after_restart``). Off,
    nothing: main has no HTTP front.
    """
    if not runtime_fabric_on():
        return
    from kiro_crew.mcp_gateway.http_session import regrant_after_restart  # noqa: PLC0415

    try:
        await regrant_after_restart(str(self._spec.socket_path), pong.get("pid"))
    except Exception:  # noqa: BLE001 - a failed re-grant is retried on the next pong
        logger.debug("mcp-gateway: http MCP re-grant failed", exc_info=True)


async def replay_bindings_when_ready(self: GatewayManager) -> None:
    """Replay a spawned daemon's session claims, agent bindings and HTTP re-grants, once it serves.

    Bound as ``GatewayManager._replay_bindings_when_ready``; scheduled by
    ``_schedule_binding_replay``. Off, main's replay: claims, then agent bindings.
    """
    if runtime_fabric_on():
        await _replay_on(self)
        return
    from kiro_crew.mcp_gateway import claim as _claim  # noqa: PLC0415
    from kiro_crew.mcp_gateway import manager as _manager  # noqa: PLC0415

    try:
        # The startup path's own window: a daemon slower than the 5s fast
        # poll is still starting, and its live stubs need these bindings.
        if await self._wait_for_socket(
            self._spec.socket_path, _manager._SOCKET_READY_SLOW_START_SECS
        ):
            # Claims first, as a turn's own re-push sends them: a stub that
            # reconnects is refused until a claim names its token.
            await _claim.replay_claims(str(self._spec.socket_path))
            await _claim.replay_agent_bindings(str(self._spec.socket_path))
    except Exception:
        logger.debug("mcp-gateway: claim and agent-binding replay failed", exc_info=True)


async def _replay_on(self: GatewayManager) -> None:
    if not runtime_fabric_on():  # the caller read it on; a flip since reads off
        return
    # Deferred: this module is imported by ``manager`` (the cycle), and the tests patch
    # ``claim``, ``http_session`` and ``manager`` module attributes these read.
    from kiro_crew.mcp_gateway import claim as _claim
    from kiro_crew.mcp_gateway import http_listener
    from kiro_crew.mcp_gateway import manager as _manager
    from kiro_crew.mcp_gateway.http_session import claim_may_wait, regrant_after_restart

    path = str(self._spec.socket_path)
    claimed: dict[str, asyncio.Future[int]] = {}

    def claim_once(token: str) -> asyncio.Future[int]:
        # One replay per token, whichever lane asks first; the other waits for the same.
        if token not in claimed:
            claimed[token] = asyncio.ensure_future(_claim.replay_claims(path, {token}))
        return claimed[token]

    async def claims_then_bindings(first: list[str], rest: set[str]) -> None:
        clock = asyncio.get_running_loop().time
        for token in first:
            asked = clock()
            await claim_once(token)
            if clock() - asked >= _claim._CLAIM_TIMEOUT_SECS:
                break  # the daemon did not answer: no further claim waits out its timeout
        else:
            if rest:
                await _claim.replay_claims(path, rest)
        await _claim.replay_agent_bindings(path)

    try:
        # The startup path's own window: a daemon slower than the 5s fast
        # poll is still starting, and its live stubs need these bindings.
        if await self._wait_for_socket(
            self._spec.socket_path, _manager._SOCKET_READY_SLOW_START_SECS
        ):
            # Side by side, so no session's re-grant waits for another's claim: the
            # re-grants (a held front request waits only for them), each right behind its
            # own session's claim where a call may read that one (``claim_may_wait``); and
            # every claim, those first, then the bindings.
            waits = {
                token
                for token, frame in _claim._SENT_CLAIMS.items()
                if claim_may_wait(token) and frame.get("confined") is not True
            }
            first = [token for token in _claim._SENT_CLAIMS if token not in waits]

            before_grant = frozenset(first)

            async def claim_before(token: str) -> None:
                if token in before_grant:
                    await claim_once(token)

            regrant = regrant_after_restart(
                path, http_listener.serving_daemon(path), before=claim_before
            )
            chain = claims_then_bindings(first, waits)
            for lane in await asyncio.gather(regrant, chain, return_exceptions=True):
                if isinstance(lane, Exception):
                    logger.debug("mcp-gateway: restart replay failed", exc_info=lane)
    except Exception:
        logger.debug("mcp-gateway: claim and agent-binding replay failed", exc_info=True)


def spawn_args(socket_path: str) -> "tuple[list[str], tuple[int, ...]]":
    """The daemon argv and fds for the loopback MCP front's held socket.

    ``([], ())`` off, so the spawn is main's (``pass_fds=()`` is Popen's default).
    """
    if not runtime_fabric_on():
        return [], ()
    from kiro_crew.mcp_gateway import http_listener  # noqa: PLC0415 -- on only

    return http_listener.spawn_args(socket_path)


def note_spawned(socket_path: str, process: Any) -> None:
    """Record which daemon (*process*'s pid) holds the front's socket; nothing off."""
    if runtime_fabric_on():
        from kiro_crew.mcp_gateway import http_listener  # noqa: PLC0415 -- on only

        http_listener.note_spawned(socket_path, process.pid)


def note_http_start(runtime: Any, handle: Any, stub_token: str) -> None:
    """With the switch on, note the started session's stub token for its grant's
    revoke (``http_session.note_http_session``); off, nothing, as main has no grant."""
    if runtime_fabric_on():
        from kiro_crew.mcp_gateway.http_session import note_http_session  # noqa: PLC0415

        note_http_session(runtime, getattr(handle, "session_id", ""), stub_token)


def revoked_on_failed_start(start: Any) -> Any:
    """*start* as it is, or with the switch on inside the fabric's grant revoke.

    The HTTP front's grants exist only with the runtime fabric on
    (``mcp_gateway.http_session.revoke_on_failed_start``); off, the start runs as on
    main. Read per call, so a start never chooses at import.
    """

    @functools.wraps(start)
    async def wrapper(runtime: Any, *args: Any, **kwargs: Any) -> Any:
        if runtime_fabric_on():
            from kiro_crew.mcp_gateway.http_session import (  # noqa: PLC0415 -- on only
                revoke_on_failed_start,
            )

            return await revoke_on_failed_start(start)(runtime, *args, **kwargs)
        return await start(runtime, *args, **kwargs)

    # Name the wrapper's code after the method, as the start's other wrappers do
    # (``mcp_reattempt.retried_over_loopback``): a coroutine's repr prints it.
    code = wrapper.__code__  # type: ignore[attr-defined]
    if hasattr(code, "co_qualname"):
        wrapper.__code__ = code.replace(  # type: ignore[attr-defined]
            co_name=start.__name__, co_qualname=start.__code__.co_qualname
        )
    return wrapper


def _stop_checked(path: Any, pong: dict[str, Any]) -> str:
    """``daemon_control.stop_daemon`` for the daemon *pong* came from, and no other.

    The caller read that pong's owner, so a daemon that took the socket since (another
    gateway's) is not signalled: ``absent``, and the spawn's own election meets it. The
    signal is pinned on the checked process itself; Windows, whose stop also reaps the
    backends its terminate leaves, goes through main's after the same check.
    """
    from kiro_crew.mcp_gateway import daemon_control  # noqa: PLC0415 -- on only

    pid, start = pong.get("pid"), str(pong.get("start_time") or "")
    if platform_compat.IS_WINDOWS:
        info = daemon_control.describe_daemon_detailed(path).info
        if info is not None and (info.pid, info.start_time) != (pid, start):
            return "absent"
        return daemon_control.stop_daemon(path)
    if type(pid) is not int or not start or not daemon_control._is_daemon_process(pid):
        return "unverified"
    try:
        if platform_compat.process_start_time(pid) != start:
            return "absent"
        if not platform_compat.kill_pid_pinned(pid, start, platform_compat.SIGTERM):
            return "absent"
    except ProcessLookupError:
        return "absent"
    except PermissionError:
        return "denied"
    deadline = time.monotonic() + daemon_control.TOTAL_SHUTDOWN_BUDGET_SECS
    while platform_compat.pid_exists(pid):
        if time.monotonic() >= deadline:
            return "draining"
        time.sleep(0.1)
    return "stopped"


async def adopt_or_restart(self: GatewayManager) -> str:
    """The answer to a drifted daemon that would not stand down: adopt it, or replace it.

    Off, main's answer: adopt (``_repair_or_adopt``, the deliberate fail-open). On, a
    daemon is adopted only when its pong says it runs with the switch on and its HTTP
    front holds the organization rule's gate (``http_rule.FRONT_RULE_VERSION``). Any
    other is stopped (``daemon_control.stop_daemon``: SIGTERM pinned on the process that
    answered, after its command line is checked) and a daemon of this gateway's is
    spawned. One that cannot be stopped is adopted, as main does; a daemon another live
    gateway owns is never stopped.
    """
    from kiro_crew.mcp_gateway import manager as _manager  # noqa: PLC0415

    if not runtime_fabric_on():
        return _manager._ADOPT
    from kiro_crew.mcp_gateway.http_rule import FRONT_RULE_VERSION  # noqa: PLC0415

    pong = await self._ping_payload()
    if pong is None or self._owned_by_a_live_other(pong):
        return _manager._ADOPT
    if pong.get("runtime_fabric") is True and pong.get("front_rule") == FRONT_RULE_VERSION:
        return _manager._ADOPT
    path = self._spec.socket_path
    outcome = await asyncio.to_thread(_stop_checked, path, pong)
    if outcome == "draining":
        # Signalled and shutting down: it takes no session, and its lock is still held.
        return _manager._ABORT
    if outcome in ("stopped", "absent"):
        logger.warning(
            "mcp-gateway: the daemon on %s (pid %s) does not hold this gateway's HTTP front "
            "rule gate in the same Runtime Fabric mode and would not stand down; it was "
            "stopped (%s) and a daemon of this gateway's is started",
            path,
            pong.get("pid"),
            outcome,
        )
        return _manager._SPAWN
    logger.error(
        "mcp-gateway: the daemon on %s (pid %s) does not hold this gateway's HTTP front "
        "rule gate in the same Runtime Fabric mode and could not be stopped (%s); adopting "
        "it, so no session is served over its HTTP front. Run `kirocrew restart`.",
        path,
        pong.get("pid"),
        outcome,
    )
    return _manager._ADOPT
