"""Close a chat's own browser tabs once the chat has left a shared browser server.

Fabric-only. ``tab_tenancy`` gives each chat of a shared browser an isolated context of its
own. On main those stay open until the browser ends, so a browser every chat of a gateway
shares keeps a context, with its pages, for each chat that ever used it.

A chat's connection also ends and comes back while the chat goes on (its MCP set is sent
again, it moves to another engine), so the tabs are closed only when none of its
connections has been attached for :data:`CLOSE_AFTER_SECS`. The close is the chat's own
close call: one turn at the gate, governed and audited as the gateway's other tab calls,
and it closes the tabs of that chat's context and no other's.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from kiro_crew.mcp_gateway import backend_caller_scope as scope

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.backend import Backend

logger = logging.getLogger("kiro_crew.mcp_gateway.backend")

#: How long a chat may be without a connection before its tabs are closed.
CLOSE_AFTER_SECS = 120.0
_TIMERS_ATTR = "_tab_close_timers"
#: The stub a close is made for: no connection's, so its answer goes nowhere.
_CLOSING_STUB = "__tab_close__"


def session_left(self: Backend, session_key: str) -> None:
    """One of *session_key*'s connections detached: close its tabs if none comes back."""
    if not session_key or not scope.tab_tenancy_on(self) or not scope.state(self).tab_active:
        return  # no chat has a tab here, and a listing would start the browser
    timers = self.__dict__.setdefault(_TIMERS_ATTR, {})
    if (earlier := timers.pop(session_key, None)) is not None:
        earlier.cancel()
    timers[session_key] = asyncio.get_running_loop().call_later(
        CLOSE_AFTER_SECS, _close_tabs, self, session_key
    )


def _close_tabs(self: Backend, session_key: str) -> None:
    from kiro_crew.mcp_gateway.backend_wire import _PendingRequest

    self.__dict__.get(_TIMERS_ATTR, {}).pop(session_key, None)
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
