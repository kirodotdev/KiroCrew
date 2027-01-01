"""Which MCP servers a chat is only joining, because they run already: Runtime Fabric only.

Chats share their servers, so a new one needs but a moment to connect to those that run. Its
first prompt is often written inside that moment, and its model answers after it. Told that
such a server is still starting, the model spends a whole request on a wait for tools that
very request had. :func:`turn_states` therefore sorts these out of the ones still starting,
and ``context_mcp_servers_fabric`` has the words for them.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.agent_sdk.backends import ACP_BACKENDS_HTTP_CREW_MCP
from kiro_crew.agent_sdk.mcp_problems import session_mcp_states
from kiro_crew.context_mcp_servers_fabric import JOINING
from kiro_crew.mcp_gateway import http_session

logger = logging.getLogger(__name__)


def turn_states(provider: Any) -> "dict[str, tuple[str, ...]] | None":
    """``session_mcp_states`` for a turn's prompt: the servers *provider*'s chat is only
    joining are under ``JOINING``, not ``connecting``.

    The wait tool reads the other answer, so a wait for one of them lasts until it has
    connected. A reading that fails leaves every server named as starting.
    """
    states = session_mcp_states(provider)
    starting = states.get("connecting", ()) if states else ()
    handle = getattr(getattr(provider, "_client", provider), "_handle", None)
    try:
        joining = tuple(name for name in starting if _runs(handle, name))
    except Exception:  # noqa: BLE001 - read off the event loop, while a session may end
        logger.debug("which MCP servers run already is unreadable", exc_info=True)
        return states
    if not states or not joining:
        return states
    others = tuple(name for name in starting if name not in joining)
    return {**states, "connecting": others, JOINING: joining}


def _runs(handle: Any, server: str) -> bool:
    """Whether *server*, which *handle*'s session has not connected to yet, runs already.

    gatewayd says it of the servers it shares, when it grants them. Of one with a URL only
    the engine's other chats can: the newest that heard from that URL decides, since an older
    one goes on showing how its own connect ended. A server that was up, or failed, in this
    session before is being started again.
    """
    if (
        handle is None
        or handle._runtime.acp_backend not in ACP_BACKENDS_HTTP_CREW_MCP
        or server in handle._mcp_report.settled_at
    ):
        return False
    url = handle._mcp_network_urls.get(server)
    if not url:
        return http_session.found_running(handle.stub_session_token, server)
    others = (
        other._mcp_report
        for other in http_session.handles_on(handle._runtime)
        if other._mcp_network_urls.get(server) == url
    )
    heard = [
        (report.began_at, server in report._ready)
        for report in others
        if server in report.settled_at or server in report._awaiting_auth
    ]
    return max(heard, default=(0.0, False))[1]
