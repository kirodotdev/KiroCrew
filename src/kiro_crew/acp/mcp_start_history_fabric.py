"""Which MCP servers run, as this gateway's sessions found them: Runtime Fabric only.

Two questions are answered from it.

Whether a failed start may succeed if it is tried again (:func:`may_recover`). A server
that ends before its handshake (``backend gone: exit rc=1``) reads the same when the host
had no process left for it and when it is not signed in or not installed. The first passes
and is worth another try; the second fails every time, and each try is a process and one
more connect on an engine whose other chats wait behind it. So such a failure counts as
passing only for a server that connected before in this gateway and began to fail less than
:data:`RECENT_SECS` ago.

Whether a server a chat has not connected yet is starting, or runs already and the chat is
only joining it (:func:`turn_states`). Chats share their servers, so a new one joins those
that run in a fraction of a second, and its model answers after that. Told that such a
server is still starting, the model spends a whole request on a wait for tools it already
has.
"""

from __future__ import annotations

import logging
import time
import weakref
from typing import TYPE_CHECKING, Any, Final

from kiro_crew.acp.types import METHOD_KAS_MCP_STATUS, JsonRpcMessage
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_HTTP_CREW_MCP
from kiro_crew.agent_sdk.mcp_problems import session_mcp_states
from kiro_crew.context_mcp_servers_fabric import JOINING
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS
from kiro_crew.mcp_gateway import http_session

if TYPE_CHECKING:
    from kiro_crew.acp.mcp_session_report import McpSessionReport

logger = logging.getLogger(__name__)

#: How long a server that connected before may fail and still be taken for one short of
#: resources. The tries a shortage gets spread over about as long
#: (``mcp_reattempt.SHORTAGE_TRIES``); past it the server itself changed, as an expired
#: sign-in does.
RECENT_SECS: Final = 900.0

#: Server names each table keeps, the ones longest without a connect forgotten first.
MAX_SERVERS: Final = 1024

#: Each server that connected in this gateway: when it began to fail since, or None.
_FAILING_SINCE: "dict[str, float | None]" = {}

#: Each server taken to be running: when a session last connected to it
#: (:func:`fold_frame_on`). A connect that fails in any session ends that, and so does a
#: start that finds its shared process down (:func:`note_down`).
_RUNNING: "dict[str, float]" = {}

#: Per session, the servers its last status frame showed connected. A frame repeats every
#: server, and one that stays up says nothing about whether it would start now.
_UP: "weakref.WeakKeyDictionary[Any, set[str]]" = weakref.WeakKeyDictionary()


def _put(table: "dict[str, Any]", server: str, value: float | None) -> None:
    """Make *server* the newest of *table*, whose oldest go past :data:`MAX_SERVERS`."""
    table.pop(server, None)
    table[server] = value
    while len(table) > MAX_SERVERS:
        del table[next(iter(table))]


def note_status(handle: Any, server: str, status: object) -> None:
    """Record what a status frame of *handle*'s session says about *server*."""
    up = _UP.setdefault(handle, set())
    if status != "connected":
        up.discard(server)
        return
    if server in up:
        return
    up.add(server)
    _put(_FAILING_SINCE, server, None)


def fold_frame_on(report: McpSessionReport, msg: JsonRpcMessage) -> None:
    """``report.fold_frame(msg)``, and a note of each server that connected or failed in it.

    As the frame arrives, not when its chat reads it: a server often connects once the chat's
    turn is over, and another chat asks about it before that one's next turn. A frame repeats
    every server; one that stays as it was in this chat is not noted again.
    """
    up, down = {*report._ready}, {*report._failed, *report._awaiting_auth}
    report.fold_frame(msg)
    if not msg.is_method(METHOD_KAS_MCP_STATUS):
        return
    for server in report._ready:
        if server not in up:
            _put(_RUNNING, server, msg.received_at)
    for server in (*report._failed, *report._awaiting_auth):
        if server not in down:
            _RUNNING.pop(server, None)


def note_down(servers: "list[str]") -> None:
    """gatewayd told a start that no shared process of *servers* is up: its stubs start them."""
    for server in servers:
        _RUNNING.pop(server, None)


def may_recover(server: str) -> bool:
    """Whether *server*, which just failed to start, may have met a shortage that passes.

    Crew's own servers ship with it and need no sign-in, so they always may.
    """
    if server in KIROCREW_BIN_MCP_SERVERS:
        return True
    if server not in _FAILING_SINCE:
        return False
    now = time.monotonic()
    since = _FAILING_SINCE[server]
    if since is None:
        _FAILING_SINCE[server] = since = now
    return now - since < RECENT_SECS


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
        joining = tuple(name for name in starting if _joins_running(handle, name))
    except Exception:  # noqa: BLE001 - read off the event loop, while a session may end
        logger.debug("which MCP servers run already is unreadable", exc_info=True)
        return states
    if not states or not joining:
        return states
    others = tuple(name for name in starting if name not in joining)
    return {**states, "connecting": others, JOINING: joining}


def _joins_running(handle: Any, server: str) -> bool:
    """Whether *server*, not connected in *handle*'s session yet, runs and is only joined.

    A remote server, or one gatewayd shares with other chats, that connected to some session
    and did not fail since. Not one that gatewayd runs a copy of for each chat, whose first
    connect may start it, and not one whose gatewayd went away after that connect. One that
    was up, or failed, in this session before is being started again.
    """
    last_up = _RUNNING.get(server)
    if (
        last_up is None
        or handle is None
        or handle._runtime.acp_backend not in ACP_BACKENDS_HTTP_CREW_MCP
        or server in handle._mcp_report.settled_at
    ):
        return False
    if server in handle._mcp_network_servers:
        return True
    grant = http_session.granted_frame(handle.stub_session_token)
    if server not in grant.get("servers", ()) or server in grant.get("per_chat_names", ()):
        return False
    return server not in http_session.servers_cut_lately(
        handle._runtime, handle._session_id, time.monotonic() - last_up
    )
