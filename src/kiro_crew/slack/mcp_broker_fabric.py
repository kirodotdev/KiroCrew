"""The runtime fabric's half of the sharing switch's broker restart
(:func:`kiro_crew.slack.gateway_runtime.mcp_broker._apply_mcp_gateway_enabled`): loaded
only with the switch on.

With the fabric on the sharing switch itself stubs Kiro Crew's own control plane, so
those servers join or leave the served set with the restart; and when nothing is served
any more, every open KAS chat is marked to re-send its MCP projection and every other
session leaves the stubs it runs (:func:`leave_ended_stubs`).
"""

from __future__ import annotations

import logging
from typing import Any, NamedTuple

logger = logging.getLogger("kiro_crew.slack.gateway_runtime.mcp_broker")


class Before(NamedTuple):
    """What the switch found: the stub set served, and whether a broker, or a start still
    retried, is stopped for the restart."""

    started: frozenset[str]
    stopped: bool


async def keep_handshakes(manager: Any, *, restarting: bool) -> None:
    """Ask *manager*'s daemon, which stops now, for each engine's handshake: the re-grant to
    the next daemon carries it (``http_session.keep_handshakes``). Only the HTTP front holds
    any, and it runs only with the fabric on. The stop is noted for the turns that wait for
    a server it cuts (``acp.mcp_front_hold_fabric``). With no next daemon (not *restarting*)
    a call that a running turn still makes is refused (``http_listener.refuse``)."""
    if manager is not None:
        from kiro_crew.mcp_gateway import http_listener, http_session

        if not restarting:
            http_listener.refuse(str(manager.socket_path))
            return
        await http_session.keep_handshakes(str(manager.socket_path))
        http_listener.note_cut(str(manager.socket_path))


def serving_after_switch(
    orchestrator: Any, configured: frozenset[str]
) -> tuple[frozenset[str], Before]:
    """The stub set the restart serves, and what it found: what was served, with Kiro Crew's
    own servers following the switch now; every other server keeps waiting for the next
    start."""
    from kiro_crew.config.integration_sections import MANAGED_STUB_FOLLOWERS, MANAGED_STUB_LEADER

    started = orchestrator._mcp_stub_servers_started
    stopped = (
        orchestrator._mcp_gateway_manager is not None
        or orchestrator._mcp_gateway_pending is not None
    )
    control_plane = frozenset({MANAGED_STUB_LEADER, *MANAGED_STUB_FOLLOWERS})
    serving = (started - control_plane) | (configured & control_plane)
    return serving, Before(started, stopped)


async def settle_sessions(
    sessions: Any, configured: frozenset[str], serving: frozenset[str], before: Before
) -> None:
    """After the restart, which serves *serving* now: what starts next, and the sessions
    open on a server nothing serves any more."""
    if sessions is not None and configured and serving and configured != serving:
        # The switch may have started the broker with this very call, and both sets
        # give the factory an overlay, which holds the served servers only.
        await sessions.refresh_defaults()
    ended = before.started - serving
    if ended or (before.stopped and not serving):
        mark_open_chats(sessions)
    if ended:
        await leave_ended_stubs(sessions)


def mark_open_chats(sessions: Any) -> None:
    """gatewayd is gone for good, or serves fewer servers. An open KAS chat may hold http
    elements its front served, which nothing answers now; re-sent at its next turn, its
    projection carries what is served then."""
    if sessions is None:
        return
    from kiro_crew.mcp_hot_reload import mark_reinjecting_providers, provider_reinjects_mcp

    try:
        providers = sessions.active_providers()
        mark_reinjecting_providers(p for p in providers if provider_reinjects_mcp(p))
    except Exception:  # noqa: BLE001 -- the stop already happened
        logger.warning("mcp-gateway: could not mark open chats", exc_info=True)


async def leave_ended_stubs(sessions: Any) -> None:
    """Servers gatewayd served are not stubbed any more.

    A stub of one that an open session still runs waits for a daemon that never comes, or is
    refused by one that does not know the server, then fails each call. :func:`mark_open_chats` moved the chats that re-send their servers. A session
    that relaunches its process for an MCP change is marked too, and any other is reset, a
    busy one when its turn ends. Asked after the provider factory was refreshed, so what
    starts next has no such stub."""
    if sessions is None:
        return
    from kiro_crew.mcp_hot_reload import (
        mark_reinjecting_providers,
        provider_reinjects_mcp,
        provider_relaunches_for_mcp,
    )

    try:
        left = {
            key: session.provider
            for key, session in list(sessions._sessions.items())
            if not provider_reinjects_mcp(session.provider)
        }
        mark_reinjecting_providers(left.values())
        reset = [key for key, p in left.items() if not provider_relaunches_for_mcp(p)]
        if reset:
            await sessions.reset_after_turns(reset)
    except Exception:  # noqa: BLE001 -- the stop already happened
        logger.warning("mcp-gateway: could not move open sessions off", exc_info=True)
