"""Close a chat's own browser tabs once the chat has left a shared browser server.

Fabric-only. ``tab_tenancy`` gives each chat of a shared browser an isolated context of its
own, and the first chat the browser's default one. On main their tabs stay open until the
browser ends, so a browser every chat of a gateway shares keeps the pages of each chat that
ever used it.

A chat has a tab from its first call on, whoever opened it: the gateway lists the tabs
before the call, and playwright-mcp answers a listing by opening a first tab in the default
context, so the first chat needs none opened for it. That is why the chats with tabs are
counted here (:func:`browsing`) and not read off ``CallerScopeState.tab_active``, which
holds a chat only once the browser moved off its tab.

A chat's connection also ends and comes back while the chat goes on (its MCP set is sent
again, it moves to another engine), so the tabs are closed only when none of its
connections has been attached for :data:`CLOSE_AFTER_SECS`. The close is the chat's own
close call: one turn at the gate, governed and audited as the gateway's other tab calls,
and it closes the tabs of that chat's context and no other's. A chat that comes back later
is told with its next answer that its page is gone (:func:`tell_closed`).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kiro_crew.mcp_gateway import backend_caller_scope as scope
from kiro_crew.mcp_gateway import tab_tenancy

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.backend import Backend
    from kiro_crew.mcp_gateway.backend_wire import _PendingRequest

logger = logging.getLogger("kiro_crew.mcp_gateway.backend")

#: How long a chat may be without a connection before its tabs are closed.
CLOSE_AFTER_SECS = 120.0
_STATE_ATTR = "_tab_close_state"
#: The stub a close is made for: no connection's, so its answer goes nowhere.
_CLOSING_STUB = "__tab_close__"
CLOSED_NOTE = (
    "Note from Kiro Crew: this chat had no connection to this browser for over "
    f"{CLOSE_AFTER_SECS / 60:.0f} minutes, so the browser tabs it had open were closed. "
    "Open the page again if you still need it."
)


@dataclass
class _TabClosing:
    """Of one browser server: the sessions that may have a tab open, the close timer of
    each that left, and those whose tabs were closed and who have not been told."""

    browsing: set[str] = field(default_factory=set)
    timers: dict[str, asyncio.TimerHandle] = field(default_factory=dict)
    untold: set[str] = field(default_factory=set)


def _closing(self: Backend) -> _TabClosing:
    held: _TabClosing = self.__dict__.setdefault(_STATE_ATTR, _TabClosing())
    return held


def browsing(self: Backend, pending: _PendingRequest) -> None:
    """The gateway is about to list the tabs for *pending*'s call: its chat has one from now."""
    if pending.stub_uuid != _CLOSING_STUB:
        _closing(self).browsing.add(pending.session_key)


def tabs_to_close(
    self: Backend,
    pending: _PendingRequest,
    listing: list[tab_tenancy.Tab],
    mine: list[tab_tenancy.Tab],
) -> list[tab_tenancy.Tab]:
    """What a close for *pending* closes: its chat's tabs, *mine*.

    When its chat left, also a tab of the default context nobody uses: the one a listing
    opened in a browser with no tab, after that context's own chat had left.
    """
    owner = scope.state(self).default_tab_owner
    if pending.stub_uuid != _CLOSING_STUB or owner in _closing(self).browsing:
        return mine
    return mine + [tab for tab in tab_tenancy.own_tabs(listing, "") if tab not in mine]


def closed(self: Backend, pending: _PendingRequest, mine: list[tab_tenancy.Tab]) -> None:
    """The tabs *mine* were closed: by the chat's own call, or because it left."""
    held = _closing(self)
    had = tab_tenancy.own_tabs(mine, scope._tab_context(self, pending.session_key))
    held.browsing.discard(pending.session_key)
    held.untold.discard(pending.session_key)
    if had and pending.stub_uuid == _CLOSING_STUB:
        held.untold.add(pending.session_key)


def tell_closed(self: Backend, pending: _PendingRequest, msg: dict[str, Any]) -> dict[str, Any]:
    """*msg*, saying once that the tabs its chat had open were closed while it was away."""
    result = msg.get("result")
    untold = _closing(self).untold
    if pending.session_key not in untold or not isinstance(result, dict):
        return msg
    content = result.get("content")
    if not isinstance(content, list):
        return msg
    untold.discard(pending.session_key)
    told = [*content, {"type": "text", "text": CLOSED_NOTE}]
    return {**msg, "result": {**result, "content": told}}


def session_left(self: Backend, session_key: str) -> None:
    """One of *session_key*'s connections detached: close its tabs if none comes back."""
    if not session_key or not scope.tab_tenancy_on(self):
        return
    held = _closing(self)
    if session_key not in held.browsing:
        return  # it has no tab here, and a listing would start the browser
    if (earlier := held.timers.pop(session_key, None)) is not None:
        earlier.cancel()
    held.timers[session_key] = asyncio.get_running_loop().call_later(
        CLOSE_AFTER_SECS, _close_tabs, self, session_key
    )


def _close_tabs(self: Backend, session_key: str) -> None:
    from kiro_crew.mcp_gateway.backend_wire import _PendingRequest

    _closing(self).timers.pop(session_key, None)
    st = scope.state(self)
    if not self.is_alive or st.call_gate is None or st.tab_tools is None:
        return
    close_tool = st.tab_tools[1]
    attached = (st.stub_sessions.get(stub) for stub in scope._real_stubs(self))
    if not close_tool or session_key in attached:
        return
    fid = self._next_forward_id()
    self._pending_requests[fid] = _PendingRequest(
        stub_uuid=_CLOSING_STUB,
        original_id=None,
        method="tools/call",
        t_start_ms=time.monotonic() * 1000.0,
        session_key=session_key,
        tool_name=close_tool,
        tool_arguments={},
    )
    logger.info("backend pid=%s: closing the tabs of a chat that left", self.pid)
    params = {"name": close_tool, "arguments": {}}
    st.call_gate.submit(
        fid, {"jsonrpc": "2.0", "id": fid, "method": "tools/call", "params": params}
    )
