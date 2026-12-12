"""The HTTP MCP re-grant and restart replay a ``GatewayManager`` runs for its daemon.

``GatewayManager._reconcile_http_grants`` and ``_replay_bindings_when_ready`` are
bound to :func:`reconcile_http_grants` and :func:`replay_bindings_when_ready` in the
class body; this owner holds the bodies.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.manager import GatewayManager

# The manager's own logger, so the line reads as the manager's.
logger = logging.getLogger("kiro_crew.mcp_gateway.manager")


async def reconcile_http_grants(self: GatewayManager, pong: dict) -> None:
    """Grant live HTTP MCP sessions again when another gatewayd answers.

    A restarted daemon has no grant (it serves the same held socket), while each
    KAS session keeps the URL and token it was given; only the daemon spawned with
    that socket is granted again (``http_session.regrant_after_restart``).
    """
    from kiro_crew.mcp_gateway.http_session import regrant_after_restart

    try:
        await regrant_after_restart(str(self._spec.socket_path), pong.get("pid"))
    except Exception:  # noqa: BLE001 - a failed re-grant is retried on the next pong
        logger.debug("mcp-gateway: http MCP re-grant failed", exc_info=True)


async def replay_bindings_when_ready(self: GatewayManager) -> None:
    """Replay a spawned daemon's session claims, agent bindings and HTTP re-grants, once it serves.

    Bound as ``GatewayManager._replay_bindings_when_ready``; scheduled by
    ``_schedule_binding_replay``.
    """
    # Deferred: this module is imported by ``manager`` (the cycle), and the tests patch
    # ``claim``, ``http_session`` and ``manager`` module attributes these read.
    from kiro_crew.mcp_gateway import claim as _claim
    from kiro_crew.mcp_gateway import manager as _manager
    from kiro_crew.mcp_gateway.http_session import claim_may_wait, regrant_after_restart

    async def claims_then_bindings(path: str, tokens: set[str], failed: Exception | None) -> None:
        if failed is not None:
            raise failed  # the first claims' failure ends this lane, as it ended the replay
        if tokens:
            await _claim.replay_claims(path, tokens)
        await _claim.replay_agent_bindings(path)

    try:
        # The startup path's own window: a daemon slower than the 5s fast
        # poll is still starting, and its live stubs need these bindings.
        if await self._wait_for_socket(
            self._spec.socket_path, _manager._SOCKET_READY_SLOW_START_SECS
        ):
            # Every claim a call may read before its session's grant lands goes first,
            # whole (``claim_may_wait``); then, side by side, the re-grants (a held front
            # request waits only for them) and the rest of the claims, then the bindings.
            path = str(self._spec.socket_path)
            waits = {
                token
                for token, frame in _claim._SENT_CLAIMS.items()
                if claim_may_wait(token) and frame.get("confined") is not True
            }
            failed: Exception | None = None
            try:
                await _claim.replay_claims(path, set(_claim._SENT_CLAIMS) - waits)
            except Exception as exc:  # noqa: BLE001 - logged by its lane below
                failed = exc
            regrant = regrant_after_restart(path, _manager.http_listener.serving_daemon(path))
            chain = claims_then_bindings(path, waits, failed)
            for lane in await asyncio.gather(regrant, chain, return_exceptions=True):
                if isinstance(lane, Exception):
                    logger.debug("mcp-gateway: restart replay failed", exc_info=lane)
    except Exception:
        logger.debug("mcp-gateway: claim and agent-binding replay failed", exc_info=True)
