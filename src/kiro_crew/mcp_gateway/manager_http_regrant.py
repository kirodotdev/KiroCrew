"""The HTTP MCP re-grant and restart replay a ``GatewayManager`` runs for its daemon.

``GatewayManager._reconcile_http_grants`` and ``_replay_bindings_when_ready`` are
bound to :func:`reconcile_http_grants` and :func:`replay_bindings_when_ready` in the
class body; this owner holds the bodies. With the runtime fabric off the replay is
main's body and nothing here loads an HTTP front module; on, the replay and the
spawn carry the loopback front (``http_session``, ``http_listener``). The ACP
session starts take :func:`revoked_on_failed_start` and :func:`note_http_start` from
here, under the same switch, and ``GatewayManager._repair_or_adopt`` its last answer
from :func:`adopt_or_restart`. Both elections read who holds the socket from
:func:`incumbent`.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.code_fingerprint import take_code_fingerprint, warm_code_fingerprint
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
    from kiro_crew.mcp_gateway.http_session import (  # noqa: PLC0415
        regrant_after_restart,
        send_listener_again,
    )

    try:
        if pong.get("front_missing") is True:
            await send_listener_again(str(self._spec.socket_path), pong.get("pid"))
        await regrant_after_restart(str(self._spec.socket_path), pong.get("pid"))
    except Exception:  # noqa: BLE001 - a failed re-grant is retried on the next pong
        logger.debug("mcp-gateway: http MCP re-grant failed", exc_info=True)


async def wait_between_pings(self: GatewayManager, secs: float) -> str:
    """Wait *secs*, then ``""``. With the fabric on, watch meanwhile for a stopped daemon,
    and answer why it is dead (``manager_stopped_fabric``)."""
    if not runtime_fabric_on():
        await asyncio.sleep(secs)
        return ""
    from kiro_crew.mcp_gateway.manager_stopped_fabric import wait_watching  # noqa: PLC0415

    return await wait_watching(self, secs)


def zombie_grace_secs(pid: int, secs: float) -> float:
    """How long a dead daemon gets between SIGTERM and SIGKILL: *secs*, or with the fabric
    on none for a stopped one, which cannot act on the SIGTERM."""
    if not runtime_fabric_on():
        return secs
    from kiro_crew.platform_compat_stopped import process_is_stopped  # noqa: PLC0415

    return 0.0 if process_is_stopped(pid) else secs


async def replay_bindings_when_ready(self: GatewayManager) -> None:
    """Replay a spawned daemon's session claims, agent bindings and HTTP re-grants, once it serves.

    Bound as ``GatewayManager._replay_bindings_when_ready``; scheduled by
    ``_schedule_binding_replay``. Off, main's replay: claims, then agent bindings.
    """
    from kiro_crew.mcp_gateway import claim_replay  # noqa: PLC0415
    from kiro_crew.mcp_gateway import manager as _manager  # noqa: PLC0415

    try:
        # The startup path's own window: a daemon slower than the 5s fast
        # poll is still starting, and its live stubs need these bindings.
        if await self._wait_for_socket(
            self._spec.socket_path, _manager._SOCKET_READY_SLOW_START_SECS
        ):
            if runtime_fabric_on():
                await _replay_on(str(self._spec.socket_path))
            else:
                await claim_replay.until_delivered(str(self._spec.socket_path))
    except Exception:
        logger.debug("mcp-gateway: claim and agent-binding replay failed", exc_info=True)


async def _replay_on(path: str) -> None:
    """Send the re-grants and the claims side by side, so no session's re-grant waits for
    another's claim.

    Each re-grant (a held front request waits only for it) goes right behind its own
    session's claim where a call may read that one (``claim_may_wait``). The other lane
    sends every claim, those first, then the bindings; once the daemon refuses a frame or
    does not answer one, main's passes send them all until it takes them. With no session
    on the front that lane is main's from the start.
    """
    if not runtime_fabric_on():  # the caller read it on; a flip since reads off
        return
    # Deferred: this module is imported by ``manager`` (the cycle), and the tests patch
    # the attributes of these modules.
    from kiro_crew.mcp_gateway import claim as _claim
    from kiro_crew.mcp_gateway import claim_replay
    from kiro_crew.mcp_gateway.http_session import claim_may_wait, grants_of, regrant_until_taken

    claimed: dict[str, asyncio.Future[int]] = {}
    failed: set[str] = set()

    def claim_once(token: str) -> asyncio.Future[int]:
        # One replay per token, whichever lane asks first; the other waits for the same.
        if token not in claimed:
            claimed[token] = asyncio.ensure_future(_claim.replay_claims(path, {token}, failed))
        return claimed[token]

    async def claims_then_bindings(first: list[str], rest: set[str]) -> None:
        if not grants_of(path):
            await claim_replay.until_delivered(path)
            return
        sent = bound = 0
        for token in first:
            sent += await claim_once(token)
            if failed:
                break
        else:
            if rest:
                sent += await _claim.replay_claims(path, rest, failed)
        if not failed:
            bound = await _claim.replay_agent_bindings(path, None, failed)
        if failed:
            await claim_replay.until_delivered(path)
        else:
            logger.info(
                "mcp-gateway: replayed %d claims and %d agent bindings to %s", sent, bound, path
            )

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

    regrants = regrant_until_taken(path, before=claim_before)
    lanes = await asyncio.gather(
        regrants, claims_then_bindings(first, waits), return_exceptions=True
    )
    for lane in lanes:
        if isinstance(lane, Exception):
            logger.debug("mcp-gateway: restart replay failed", exc_info=lane)


def spawn_args(socket_path: str) -> "tuple[list[str], tuple[int, ...]]":
    """The daemon argv and fds for the loopback MCP front's held socket.

    ``([], ())`` off, so the spawn is main's (``pass_fds=()`` is Popen's default).
    """
    if not runtime_fabric_on():
        return [], ()
    from kiro_crew.mcp_gateway import http_listener  # noqa: PLC0415 -- on only

    return http_listener.spawn_args(socket_path)


def launch(argv: list[str], http_argv: list[str], env: dict[str, str]) -> "tuple[list[str], int]":
    """The daemon's command line and stdin with *http_argv*'s socket; main's without one."""
    if not runtime_fabric_on() or not http_argv:
        return argv, asyncio.subprocess.DEVNULL
    from kiro_crew.mcp_gateway import http_listener  # noqa: PLC0415 -- on only

    return http_listener.launch(argv, http_argv, env)


def note_spawned(socket_path: str, process: Any) -> None:
    """Hand the front's socket to *process* and record that it holds it; nothing off."""
    if runtime_fabric_on():
        from kiro_crew.mcp_gateway import http_listener  # noqa: PLC0415 -- on only

        http_listener.hand_over(socket_path, process)
        http_listener.note_spawned(socket_path, process.pid)


def note_http_start(
    runtime: Any, handle: Any, stub_token: str, sent_at: float | None = None
) -> None:
    """With the switch on, note the started session's stub token for its grant's
    revoke (``http_session.note_http_session``); off, nothing, as main has no grant."""
    if runtime_fabric_on():
        from kiro_crew.mcp_gateway.http_session import note_http_session  # noqa: PLC0415

        session_id = getattr(handle, "session_id", "")
        note_http_session(runtime, session_id, stub_token, handle, sent_at)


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
    gateway's) is not signalled: ``absent``, and the spawn's own election meets it.
    """
    from kiro_crew.mcp_gateway import daemon_control  # noqa: PLC0415 -- on only

    pid, start = pong.get("pid"), str(pong.get("start_time") or "")
    return daemon_control.stop_daemon(
        path,
        wait_secs=daemon_control.TOTAL_SHUTDOWN_BUDGET_SECS,
        expect=(pid if type(pid) is int else 0, start),
    )


async def incumbent(self: GatewayManager) -> dict[str, Any] | None:
    """The pong of the daemon on the socket, or ``None`` when a new one is to be spawned.

    Off, main's ping. On, a daemon of this gateway's own that serves another listener than
    the one held here is stopped first. A restart in place keeps the pid and loses the held
    socket, so a daemon it left behind passes every check of an adoption, and no chat would
    share a server over its front until it exits (``http_session`` grants only on a held
    listener). One that cannot be stopped is adopted, as main does.
    """
    pong = await self._ping_payload()
    if runtime_fabric_on() and pong is not None:
        await warm_code_fingerprint()  # the caller compares it with this pong's
    if not runtime_fabric_on() or pong is None or pong.get("runtime_fabric") is not True:
        return pong
    from kiro_crew.mcp_gateway import http_listener  # noqa: PLC0415 -- on only

    path, owner = self._spec.socket_path, pong.get("owner_pid")
    if (
        not http_listener.SUPPORTED
        or type(owner) is not int
        or owner <= 0
        or self._owned_by_a_live_other(pong)
        or self._orphaned(pong)
        or http_listener.serving_daemon(str(path)) == pong.get("pid")
    ):
        return pong
    outcome = await asyncio.to_thread(_stop_checked, path, pong)
    logger.warning(
        "mcp-gateway: the daemon on %s (pid %s) is left from before this gateway restarted "
        "and serves none of its HTTP listener: %s",
        path,
        pong.get("pid"),
        outcome,
    )
    return None if outcome in ("stopped", "absent") else pong


async def spawn_and_confirm(self: GatewayManager) -> dict[str, Any] | None:
    """``GatewayManager._spawn_and_confirm``, and then this process knows its code fingerprint.

    The election compares it with the pong's next. Off, main has read it before. On, the
    process started here has just read it for both: in this one the walk of the whole package
    takes its turn with the boot's other threads, file by file, and slows them all. Whoever
    else answers is compared with what this process reads itself.
    """
    pong = await self._spawn_and_confirm()
    if runtime_fabric_on():
        if pong is not None and self._process is not None and self._process.pid == pong.get("pid"):
            take_code_fingerprint(pong.get("code_origin"), pong.get("fingerprint"))
        await warm_code_fingerprint()
    return pong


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
